"""Run with python3 -B -m unittest discover -s next -p test_run.py."""
import contextlib
import hashlib
import io
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import engines
import places
import read_lists
import releases
import replies
import run
from plan import plan
from test_engines import TALKS
try:
    import fetch
except ModuleNotFoundError as error:
    if error.name != "scripts":
        raise
    # The isolated next tree lacks scripts. These tests only hash single files.
    with patch.dict(sys.modules, {"scripts.model_bits": SimpleNamespace(content_key=None)}):
        import fetch

LOOK = fetch.look
ENGINE = Path(__file__).with_name("standin").absolute() / "engine.py"
RID = "example-engine"
NO_PROOF = "processor not proven: the entry of example-engine has no proof for cpu"
TEXT = "Hello there!\r\n"
FACTS = dict(machine="desk", system="Example system", unit="0123456789", cores=8, memory_mb=4096)
READS = dict(reply="stdout", decode_tps=r"reply eval time .*?\(([\d.,]+) tokens",
             reply_tokens=r"reply eval time .*?/ (\d+) tokens", prompt_tokens=r"prompt eval time .*?/ (\d+) tokens",
             ttft_ms=r"first token: ([\d.]+)")
STAMP = "2026-12-29T20:15:00+09:00"


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def mark(path):
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def told(folder):
    return [json.loads(s) for s in (folder / "events.jsonl").read_text(encoding="utf-8").splitlines()]


GOOD = "A phone can answer without a server, because the whole model runs on its own chip."


def output(rate=41.2, reply=GOOD, extra=""):
    log = f"prompt eval time / 19 tokens\nreply eval time / 128 tokens ({rate} tokens/s)\n{extra}"
    out = reply.encode()
    return places.Done(0, out, log.encode(), 1, [(len(out) // 2, 2), (len(out) - len(out) // 2, 4)], 5, False, None)


def table(name):
    path = Path(__file__).with_name("testdata") / "tables" / (name + ".jsonl")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@contextlib.contextmanager
def from_first_output(acknowledge=None):
    """Start the launch clock when the reader sees the first bytes.
    A child that fails to speak must still be stopped and reported."""
    ready, closed = threading.Event(), threading.Event()
    monitor = places.monitor
    clock = Mock(wraps=time)
    clock.monotonic.return_value = 0

    class Launch(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if kwargs.get("bufsize") != 0:
                return
            read = self.stdout.read
            received = False

            def observed(size):
                nonlocal received
                # The next read starts after the previous piece has its timestamp.
                if received:
                    ready.set()
                data = read(size)
                if data:
                    received = True
                else:
                    closed.set()
                return data

            self.stdout.read = observed

    @contextlib.contextmanager
    def watch(process):
        if not ready.wait(30):
            places.stop(process)
            raise AssertionError("no output from the child")
        start = time.monotonic()
        clock.monotonic.side_effect = lambda: time.monotonic() - start
        if acknowledge is not None:
            acknowledge.touch()
        with monitor(process) as readings:
            yield readings

    # Stream tests need the real timestamps. Only timeout tests pause the clock.
    with patch.object(places, "time", time if acknowledge is not None else clock), patch.object(places, "monitor", watch), \
            patch.object(subprocess, "Popen", Launch):
        yield closed


class Runner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.models = {k: Path(temp.name) / ("model " + k) for k in ("4", "8")}
        for k, path in cls.models.items():
            subprocess.check_call([sys.executable, "-B", ENGINE, "--make-model", path, "--bits", k,
                                   "--megabytes", "2" if k == "4" else "1"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.results = self.root / "results"
        self.prompt = self.root / "question.txt"
        self.prompt.write_bytes(TEXT.encode())
        self.platform = places.Here().platform
        self.engine = dict(id=RID, label="Example engine", kinds=["example"], reads=READS.copy(),
                           programs={self.platform: dict(program=str(ENGINE))},
                           run=[sys.executable, "-B", "{program}", "-m", "{file}", "-f", "{prompt_file}", "-n", "{tokens}"],
                           processors=dict(cpu=[], gpu=dict(add=["--gpu"], proof="on GPU")),
                           settings=dict(cache=["--cache", "{value}"], draft=["--draft", "{draft}"]))
        self.files = {k: {"id": k, "from": str(p), "facts": {"bits": k}, "model": "example-2b", "kind": "example"}
                      for k, p in self.models.items()}
        self.book = read_lists.Lists()
        self.book.update(files=self.files, runtimes={RID: self.engine},
                         tasks=dict(chat=dict(id="chat", prompt=self.prompt.name, tokens=32)),
                         facts=dict(draft=dict(apart=True, usual=False), context=dict(apart=True, usual="usual")))
        self.book.where = lambda name, key: name + ".jsonl:7"
        for change in (patch.dict(sys.modules, fetch=fetch), patch.object(tempfile, "tempdir", temp.name), patch.object(run, "ROOT", self.root),
                       patch.object(places, "LOCKS", self.root / "locks"),
                       patch.object(places.Here, "facts", return_value=FACTS), patch.object(places.Here, "state", return_value={}),
                       patch.object(places, "gpu_users", return_value=(0, {})),
                       patch.dict(os.environ, STANDIN_TROUBLE="", STANDIN_COUNT=str(self.root / "count"),
                                  BENCH_CACHE=str(self.root / "cache"), HF_HOME=str(self.root / "hub")),
                       patch.object(fetch, "look", side_effect=AssertionError("Unexpected download"))):
            change.start()
            self.addCleanup(change.stop)
        self.read_folder = read_lists.read
        self.reader = patch.object(read_lists, "read", return_value=self.book)
        self.read = self.reader.start()
        self.addCleanup(self.reader.stop)

    at_once = "--wait", "0", "--rest", "0"

    def call(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = run.main(["--into", str(self.results), *getattr(self, "at_once", Runner.at_once), *args])
        self.out, self.err = out.getvalue(), err.getvalue()
        self.assertEqual(result, code, self.err + self.out)
        return self.err + self.out

    def single(self, *args, **kwargs):
        return self.call("--file", "4", "--processor", "cpu", "--launches", "1", *args, **kwargs)

    def plan_only(self, *args):
        self.single("--plan-only", *args)
        return self.out

    def folder(self):
        return max(self.results.iterdir(), key=lambda p: load(p / "plan.json")["made"])

    def records(self):
        return [load(p) for p in sorted(self.folder().glob("[0-9]*.json"))]

    def events(self):
        return told(self.folder())

    def mine(self, *args, code=0):
        mine = self.root / "lists"
        mine.mkdir(exist_ok=True)
        self.book["models"] = {"example-2b": dict(id="example-2b", label="Example 2B")}
        self.book["measures"] = {"ttft_ms": dict(id="ttft_ms", label="First token", digits=0)}
        for task in self.book["tasks"].values():
            task.update(label=task["id"])
            if task.get("prompt"):
                task["prompt"] = str(self.root / task["prompt"])
        for table in ("models", "files", "runtimes", "tasks", "measures"):
            (mine / (table + ".jsonl")).write_text("".join(json.dumps(row) + "\n" for row in self.book[table].values()), encoding="utf-8")
        with patch.dict(os.environ, BENCH_MINE=str(mine)), patch.object(read_lists, "_HERE", self.root / "next"), \
                patch.object(read_lists, "read", self.read_folder):
            return self.call("--processor", "cpu", "--launches", "1", "--runtime", *self.book["runtimes"],
                             "--file", *self.files, "--task", *self.book["tasks"], *args, code=code)

    @contextlib.contextmanager
    def downloads(self, *answers):
        with patch.object(fetch, "look", LOOK), patch.object(fetch, "build_opener") as web, \
                patch.object(places.Here, "start", return_value=output()):
            web.return_value.open.side_effect = answers
            yield web.return_value.open

    def test_head_drift(self):
        from test_fetch import Reply
        url = "https://example.org/a.bin"
        self.files["4"]["from"] = url
        with self.downloads(Reply(b"12345"), Reply(b"abcdef")):
            text = self.single("--download", "5e-9", code=1)
        self.assertRegex(text, r"a.bin.*6.*5.*bytes")
        self.assertRegex(text, r"Measure what is owed: .*--again .* --download 5e-09")
        part = fetch._slot(url, "main") / "a.bin.part"
        self.assertEqual(part.read_bytes(), b"abcde")
        self.assertEqual(("left-out", False), (self.events()[0]["what"], self.events()[0]["never"]))
        with self.downloads(Reply(), Reply(b"f", 206, Content_Range="bytes 5-5/6")) as web:
            self.call("--again", str(self.folder()), "--download", "1e-9")
        self.assertEqual("bytes=5-", web.call_args.args[0].get_header("Range"))

    def test_split_stale(self):
        from test_fetch import Reply
        url = "https://example.org/x-00001-of-00002.gguf"
        self.files["4"].update({"from": url, "bytes": 5})
        with self.downloads(Reply(b"abc"), Reply(b"def")):
            text = self.single("--download", "5e-9", code=1)
        self.assertRegex(text, "x-00002-of-00002.gguf.*3.*2.*bytes")
        self.assertEqual(b"de", (fetch._slot(url, "main") / "x-00002-of-00002.gguf.part").read_bytes())
        self.assertFalse(self.records())

    def test_mixed_split(self):
        from test_fetch import Reply
        url = "https://example.org/x-00001-of-00002.gguf"
        self.files["4"].update({"from": url, "bytes": 12})
        self.files["8"]["from"] = url
        with self.downloads(Reply(), Reply(), Reply(), Reply()) as web:
            text = self.call("--processor", "cpu", "--file", "4", "8", "--launches", "1", "--download", "12e-9")
        self.assertIn("To fetch: 2 files, 1.2e-08 GB", text)
        self.assertEqual(2, sum(c.args[0].get_method() == "GET" for c in web.call_args_list))
        self.assertEqual(2, len(self.records()))

    def weights(self):
        from test_fetch import Reply
        source = "hf:example/model/weights/"
        self.files["4"]["from"] = source
        listing = [dict(type="file", path="weights/" + name, size=6) for name in ("a.bin", "b.bin")]
        return fetch._slot(source, "main") / "weights", Reply(json.dumps(listing).encode())

    def test_folder_part(self):
        from test_fetch import Reply
        folder, listing = self.weights()
        folder.mkdir(parents=True)
        part = folder / "a.bin.part"
        part.write_bytes(b"abc")
        fetch._remember(part, ["part", part.stat().st_ino])
        (folder / "b.bin").write_bytes(b"abcdef")
        with self.downloads(listing, Reply(b"def", 206, Content_Range="bytes 3-5/6")) as web:
            text = self.single("--download", "3e-9")
        self.assertIn("To fetch: 1 files, 3e-09 GB", text)
        self.assertEqual("bytes=3-", web.call_args.args[0].get_header("Range"))
        self.assertEqual(b"abcdef", (folder / "a.bin").read_bytes())

    def test_folder_hole(self):
        from test_fetch import Reply
        folder, listing = self.weights()
        with self.downloads(listing, Reply(), Reply()):
            self.single()
        (folder / "a.bin").unlink()
        with self.downloads(self.weights()[1], Reply()):
            text = self.single("--download", "6e-9")
        self.assertIn("To fetch: 1 files, 6e-09 GB", text)
        self.assertEqual(b"abcdef", (folder / "a.bin").read_bytes())

    def test_changed_size(self):
        from test_fetch import Reply
        folder, listing = self.weights()
        with self.downloads(listing, Reply(), Reply()):
            self.single()
        (folder / "a.bin").write_bytes(b"mine")
        with self.downloads():
            text = self.single("--download", "0", code=1)
        self.assertIn("a.bin has 4 bytes, 6 arrived", text.split("To fetch: 0 files")[0])
        self.assertFalse(self.records())
        (folder / "a.bin").rename(self.root / "mine")
        with self.downloads(self.weights()[1], Reply()):
            self.assertIn("To fetch: 1 files, 6e-09 GB", self.single("--download", "6e-9"))
        self.assertEqual(12, self.records()[0]["file"]["bytes"])

    def test_ignored_range(self):
        from test_fetch import Reply
        url = "https://example.org/a.bin"
        self.files["4"].update({"from": url, "bytes": 6})
        part = fetch._slot(url, "main") / "a.bin.part"
        part.parent.mkdir(parents=True)
        part.write_bytes(b"abc")
        fetch._remember(part, fetch._stamp(part))
        with self.downloads(Reply()):
            text = self.single("--download", "3e-9", code=1)
        self.assertIn("To fetch: 1 files, 3e-09 GB", text)
        self.assertRegex(text, "a.bin.*6.*3.*bytes")
        self.assertEqual(part.read_bytes(), b"abc")

    def test_folder_allowance(self):
        from test_fetch import Reply
        folder, listing = self.weights()
        for name in ("a.bin", "b.bin"):
            folder.mkdir(parents=True, exist_ok=True)
            part = folder / (name + ".part")
            part.write_bytes(b"abc")
            fetch._remember(part, fetch._stamp(part))
        with self.downloads(listing, Reply(), Reply()):
            self.single("--download", "6e-9", code=1)
        self.assertFalse(self.records())
        self.assertIn("--download", self.err)
        self.assertLessEqual(sum(p.stat().st_size for p in folder.iterdir()), 9)

    def test_one_allowance(self):
        from test_fetch import Reply
        url = self.files["4"]["from"] = "https://example.org/a.bin"
        self.files["4"]["with"] = dict(tokenizer="https://example.org/b.bin")
        with self.downloads(Reply(b"a"), Reply(b"b"), Reply(), Reply()) as web:
            text = self.single("--download", "9e-9", code=1)
        self.assertRegex(text, "b.bin.*6.*3.*bytes")
        self.assertEqual(b"abcdef", (fetch._slot(url, "main") / "a.bin").read_bytes())
        self.assertEqual(4, web.call_count)

    def test_a_rest_between_replies(self):
        """The runner validates the rest interval and adds the total time between replies to the launch timeout."""
        self.engine.update(replies=dict(add=["--replies", "{value}"], each="^<<< reply", anew="A new conversation."))
        self.book["facts"]["rest"] = dict(apart=False)
        plans = lambda *args: [r["asked"]["settings"].get("rest") for r in json.loads(self.plan_only("--replies", "2", *args))["rows"]]
        self.assertEqual([None], plans("--fact", "rest=0"))
        self.assertIn(f"{RID} has no setting for rest. Remove --fact rest=7", self.single("--fact", "rest=7", code=2))
        self.engine["settings"]["rest"] = ["--rest", "{value}"]
        self.engine["defaults"] = [{"set": {"rest": 120}}]
        self.assertEqual([[120], [120], [7], [None]], [plans(), plans("--fact", "rest=120"), plans("--fact", "rest=7"), plans("--fact", "rest=0")])
        with patch.object(places.Here, "start", return_value=output()) as start:
            self.single("--replies", "3", "--limit", "50", code=1)      # its one reply is not the point
        self.assertEqual(290, start.call_args.args[3])
        self.assertIn("started, at most 5 minutes, including 240 seconds of rest between replies", self.err)

    def test_catalog_down(self):
        other = dict(self.engine, id="example-other", releases="github:example/other",
                     programs={self.platform: dict(archive="example-{release}.zip", program="engine.py")})
        self.book["runtimes"][other["id"]] = other
        ready = releases.slot(other, "v1", self.platform) / "program" / ".ready"
        ready.parent.mkdir(parents=True)
        ready.touch()
        with patch.object(releases, "known", side_effect=ValueError("HTTP 503")), patch.object(places.Here, "start", return_value=output()):
            text = self.single("--runtime", RID, other["id"], code=1)
        self.assertRegex(text, "example-other: HTTP 503.*--release: v1. Try python3 next/run.py --runtime example-other .*--file 4 --processor cpu --launches 1\n")
        self.assertEqual([RID], [r["runtime"] for r in self.records()])
        with patch.object(releases, "known", side_effect=ValueError("HTTP 503")), patch.object(places.Here, "start", return_value=output()):
            self.single(code=1)     # it was not named, and yet this run is not the whole one
        # The command that is proposed leaves out the option that the sentence blames.
        self.book["runtimes"]["mine"] = {k: v for k, v in dict(self.engine, id="mine", version=dict(run=["{program}", "--version"], read="([0-9.]+)")).items() if k != "releases"}
        with patch.object(releases, "known", return_value=[releases.describe("2.1")]), patch.object(places.Here, "start", return_value=output()):
            text = self.single("--runtime", RID, "mine", "--release", "v1", "v2", code=1)
        said, = [line for line in text.splitlines() if "Remove --release" in line]
        self.assertRegex(said, "it is 2.1, not v1 or v2. Remove --release. Try python3 next/run.py --runtime mine .*--file 4")
        self.assertNotIn("--release", said.partition("Try python3")[2])
        # What lies here is measured without the network once it is named.
        with patch.object(releases, "catalog", side_effect=ValueError("HTTP 503")), patch.object(places.Here, "start", return_value=output()), \
                patch.object(releases, "program_of", return_value=Path(ENGINE)), patch.object(releases, "mark", return_value="sha256:" + "0" * 64):
            self.single("--runtime", other["id"], "--release", "v1")
            self.assertEqual([("example-other", "v1")], [(r["runtime"], r["release"]) for r in self.records()])
            self.assertIn("HTTP 503", self.single("--runtime", other["id"], "--release", "v2", code=2))

    def test_a_saved_plan_carries_its_time(self):
        """Two machines may begin one on the same day."""
        stamp = "2027-01-02T08:09:10.123456+09:00"
        self.assertEqual("2027-01-02-plan-080910.123456", run.fresh(self.root / "none", "plan", stamp).name)
        self.assertEqual("2027-01-02-week", run.fresh(self.root / "none", "week", stamp).name)
        for n in range(3): run.fresh(self.root, "plan", "2027-01-02T08:09:10+09:00").mkdir()
        self.assertEqual([f"2027-01-02-plan-080910.00000{n}" for n in range(3)], sorted(p.name for p in self.root.glob("2027-01-02-plan*")))

    def test_named_platform(self):
        self.book["runtimes"]["example-other"] = dict(self.engine, id="example-other", programs={"android-arm64": dict(program="other")})
        with patch.object(places.Here, "start", return_value=output()):
            self.single("--runtime", RID, "example-other", code=1)
            self.single()

    def test_a_name_that_nobody_measures(self):
        """Report any requested choice missing from the plan. A partial run returns a nonzero status, while a plan-only request succeeds."""
        self.book["runtimes"]["reader"] = dict(self.engine, id="reader", kinds=["other kind"])
        self.book["runtimes"]["bare"] = {k: v for k, v in dict(self.engine, id="bare", processors=dict(gpu=[])).items()}
        self.files["odd"] = dict(self.files["4"], id="odd", kind="odd kind", model="odd-2b")
        self.files["eight"] = dict(self.files["8"], id="eight", model="eight-2b")
        self.book["runtimes"]["picky"] = dict(self.engine, id="picky", defaults=[{"set": {"build": "other"}}], programs={
            self.platform: dict(self.engine["programs"][self.platform], build="plain", builds={"other": dict(processors=dict(gpu=[]))})})
        self.book["models"] = {k: dict(id=k, label=k) for k in ("example-2b", "odd-2b", "eight-2b")}
        with patch.object(places.Here, "start", return_value=output()):
            for args, said in ((("--runtime", RID, "reader", "--file", "4"), "reader reads other kind, and 4 is example"),
                               (("--runtime", RID, "bare", "--file", "4"), "bare does not use cpu"),
                               (("--runtime", RID, "picky", "--file", "4"), "picky is not measured: no build of it fits these defaults. Name one with --fact build=NAME"),
                               (("--runtime", RID, "--file", "4", "odd"), "odd is not measured: no engine here reads it"),
                               (("--runtime", RID, "--file", "4", "odd", "--model", "example-2b"), "odd is not measured: it belongs to odd-2b"),
                               (("--runtime", RID, "--model", "example-2b", "eight-2b", "--fact", "bits=4"), "eight-2b is not measured: no combination matches the other options"),
                               (("--runtime", RID, "--model", "example-2b", "odd-2b"), "odd-2b is not measured: no engine here reads it")):
                with self.subTest(said):
                    self.assertEqual(1, self.call("--processor", "cpu", "--launches", "1", *args, code=1).count(said), self.err)
                    self.assertTrue(self.records())
                    self.call("--processor", "cpu", "--launches", "1", "--plan-only", *args)
                    self.assertIn(said, self.err)
            self.engine["processors"].pop("gpu")
            self.assertIn("gpu is not measured: no engine here uses it for these files",
                          self.call("--runtime", RID, "--file", "4", "--processor", "cpu", "gpu", "--launches", "1", code=1))

    def test_missing_local(self):
        self.files["4"].update({"from": str(self.root / "absent"), "bytes": 6})
        text = self.single("--download", "0", code=1)
        self.assertIn("absent", text.split("To fetch:")[0])
        self.assertIn("To fetch: 0 files, 0 GB", text)
        self.assertNotIn("--download", text)

    def test_head_404(self):
        from urllib.error import HTTPError
        url = "https://example.org/missing"
        self.files["4"]["from"] = url
        with self.downloads(HTTPError(url, 404, "absent", {}, None)):
            text = self.single("--download", "0", code=1)
        self.assertRegex(text.split("To fetch:")[0], "files.jsonl:7:.*404.*address")
        self.assertNotIn("--download inf", text)

    def test_nested_results(self):
        self.results = self.results / "new" / "nested"
        self.single("--dry-run")
        self.assertFalse(self.results.parent.exists())
        with patch.object(places.Here, "start", return_value=output()):
            self.single()
        self.assertEqual(1, len(self.records()))

    def test_defaults_by_release(self):
        self.engine["settings"].update(threads=["-t", "{value}"], draft=dict(on=["--draft"], off=["--none"]))
        self.engine["programs"][self.platform].update(build="plain", builds={"other": {}})
        self.engine["defaults"] = [
            {"set": {"threads": 2}},
            {"when": {"through": "v1.9"}, "set": {"build": "plain", "draft": None}},
            {"when": {"from": "v1.10"}, "set": {"build": "other"}},
            {"when": {"build": ["other"], "model": ["example-2b"], "processor": ["cpu"]}, "set": {"threads": 3}},
            {"when": {"model": "another"}, "set": {"threads": 9}}]
        rows = json.loads(self.plan_only("--release", "1.9", "v1.10", "main-1a2b3c"))["rows"]
        self.assertEqual([("1.9", dict(build="plain", threads=2)), ("v1.10", dict(build="other", threads=3, draft=False)),
                          ("main-1a2b3c", dict(build="other", threads=3, draft=False))],
                         [(row["asked"]["release"], row["asked"]["settings"]) for row in rows])
        row, = json.loads(self.plan_only("--release", "1.9", "--fact", "build=other", "draft=false"))["rows"]
        self.assertEqual(dict(build="other", threads=3), row["asked"]["settings"])      # it has no words for one, so there is none

    def test_threads_in_the_words_of_the_program(self):
        """A program that is told its threads in its own words still needs a setting for everything else."""
        self.engine["run"] += ["-t", "{threads}"]
        self.book["facts"].update(rest=dict(apart=False), draft_most=dict(apart=False))
        for asked in ("rest=120", "draft_most=5"):
            self.assertIn(f"{RID} has no setting for {asked.split('=')[0]}", self.single("--fact", asked, code=2))
        self.assertEqual(3, json.loads(self.plan_only("--fact", "threads=3"))["rows"][0]["asked"]["settings"]["threads"])
        self.engine["run"], self.engine["processors"] = self.engine["run"][:-2], dict(cpu=["-t", "{threads}"])      # its words for one processor
        self.assertEqual(3, json.loads(self.plan_only("--fact", "threads=3"))["rows"][0]["asked"]["settings"]["threads"])
        for wrong in ("0", "oops", "2.5"):
            self.assertIn("Give a whole number, for example threads=4", self.single("--fact", f"threads={wrong}", code=2))

    def test_a_rest_that_is_no_time(self):
        self.book["facts"]["rest"] = dict(apart=False)
        self.engine["settings"]["rest"] = ["--rest", "{value}"]
        self.engine.update(replies=dict(add=["--replies", "{value}"], each="^<<< reply", anew="A new conversation."))
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()) as said: run.main(["--rest", "86401"])
        self.assertIn("--rest 30", said.getvalue())
        for wrong in ("-2", "inf", "nan", "long", "1e308"):
            self.assertIn("Give seconds, for example rest=120", self.single("--fact", f"rest={wrong}", code=2))
        self.engine["defaults"] = [{"set": {"rest": -1}}]
        self.assertIn("rest is -1. Give seconds", self.single(code=2))
        self.engine["defaults"] = []
        self.assertEqual([.5, 7], [json.loads(self.plan_only("--fact", f"rest={n}"))["rows"][0]["asked"]["settings"]["rest"] for n in ("0.5", "7")])

    def test_words_before_the_program(self):
        """A word can hold a space. A program that is started behind such words gets each of them whole."""
        for words, asked in ((["env", "TEXT=two words"], ()), (["env", "TEXT=a b", "OTHER=it's"], ("--fact", "before=env 'TEXT=a b' \"OTHER=it's\"")),
                             (["C:\\tools\\start.exe", "/low"], ("--fact", "before=C:\\tools\\start.exe /low"))):
            self.engine["defaults"] = [] if asked else [{"set": {"before": words}}]
            with patch.object(places.Here, "start", return_value=output()) as start:
                self.single(*asked)
            self.assertEqual(words, start.call_args.args[0][:len(words)])
        self.engine["defaults"] = [{"set": {"before": ["taskset", "f0"]}}]
        self.assertEqual("taskset f0", json.loads(self.plan_only())["rows"][0]["asked"]["settings"]["before"])
        self.book["machines"] = {"desk": dict(id="desk", before=None)}
        for asked, words in (((), []), (("--fact", "before="), []), (("--fact", "before=true"), ["true"])):
            with patch.object(places.Here, "start", return_value=output()) as start:
                self.engine["defaults"] = self.engine["defaults"] if asked else []
                self.single(*asked)
            self.assertEqual([*words, sys.executable], start.call_args.args[0][:len(words) + 1])
        self.engine["defaults"] = []
        self.plan_only()
        self.assertRegex(self.single("--fact", "before=env X=O'Brien", code=2), "env X=O'Brien has an open quote")

    def test_words_of_a_retry(self):
        """The command that a message gives works as it stands, also for an id with a space."""
        self.files["my file"] = dict(self.files["4"], id="my file")
        with patch.object(fetch, "fetch", side_effect=ValueError("no answer")):
            self.assertIn("no answer. Try python3 next/fetch.py " + engines.join(["my file"]) + "\n",
                          self.call("--file", "my file", "--processor", "cpu", "--launches", "1", code=1))

    def test_a_value_that_has_no_words(self):
        """Reject unsupported values before downloading files and list the supported values."""
        self.engine["settings"]["kv_cache"] = {"q8_0": ["--tidy"], "f16": []}
        self.book["facts"]["kv_cache"] = dict(apart=True, usual="usual")
        self.files["4"]["from"] = "https://example.org/a.bin"
        text = self.single("--fact", "kv_cache=q4_0", "--download", "0", code=2)
        self.assertRegex(text, "kv_cache=q4_0.*q8_0, f16")
        self.assertNotIn("--download", text)

    def test_a_value_for_one_engine_only(self):
        """Report and skip the engine that cannot accept the requested value. Run the compatible engine."""
        self.engine["settings"]["cache"] = {"8bit": ["--tidy"]}
        self.book["runtimes"]["other"] = dict(self.engine, id="other", settings=dict(self.engine["settings"], cache={"f16": []}))
        with patch.object(places.Here, "start", return_value=output()):
            for named, code in ((), 0), (("--runtime", RID, "other"), 1):
                self.assertIn("other does not support cache=8bit. Supported values are f16", self.single("--fact", "cache=8bit", *named, code=code))
                self.assertEqual([RID], [r["runtime"] for r in self.records()])
        self.engine["settings"]["draft_kind"] = {"model": ["--kind", "simple"], "heads": ["--kind", "own"]}
        self.files["4"].update({"with": dict(draft=self.files["8"]["from"]), "facts": dict(bits="4", draft=True)})
        self.assertIn("does not support draft_kind=bad. Supported values are model, heads", self.single("--runtime", RID, "--fact", "draft_kind=bad", code=2))

    def test_what_no_engine_here_gives(self):
        """Report missing metrics and unsupported reply roles while running the combinations that can produce the requested measurements."""
        self.book["tasks"]["lack"] = dict(id="lack", prompt=self.prompt.name, tokens=32, numbers=["memory_mb", "total_ms"])
        with patch.object(places.Here, "start", return_value=output()):
            self.assertIn("cannot measure lack, it lacks total_ms", self.single("--task", "chat", "lack", code=1))
            self.assertIn("cannot measure lack, it lacks total_ms", self.single())
            self.book["runtimes"]["several"] = dict(self.engine, id="several", reads={k: v for k, v in READS.items() if k not in ("decode_tps", "reply_tokens")},
                                                    replies=dict(add=["--replies", "{value}"], each="^<<< reply", anew="A new conversation."))
            self.assertRegex(self.single("--fact", "reply=first", "reply=later", code=1), "No engine here gives the reply 'later'. They give: first")
            for args in (("--task", "chat", "bogus"), ("--fact", "reply=first", "reply=other")):
                self.call("--try", RID, *args, code=1)

    def test_what_was_named_and_left_out(self):
        """Something that the command names is not measured: the rest is, and the run does not end like a whole one."""
        self.book["tasks"]["gone"] = dict(id="gone", prompt="no such file.txt", tokens=32)
        with patch.object(places.Here, "start", return_value=output()):
            self.single()
            self.assertIn("There is no task 'bogus'", self.single("--task", "chat", "bogus", code=1))
            self.assertIn("missing prompt", self.single("--task", "chat", "gone", code=1))
            self.assertRegex(self.single("--fact", "reply=bogus", "reply=first", code=1), "'bogus'.*first")
            self.plan_only("--task", "chat", "bogus")

    def test_a_trial_without_the_number(self):
        with patch.object(places.Here, "start", return_value=output()._replace(err=b"rate 10")):
            self.assertIn("decode_tps not found", self.call("--try", RID, code=1))

    def own(self, *names):
        """Programs of one's own that say their version, by a small file for each."""
        for name, version in names:
            (self.root / name).write_text(f"import sys\nprint('version {version}')\n", encoding="utf-8")
        self.engine["version"] = dict(run=[sys.executable, "{program}"], read="version ([0-9.]+)")
        return {name: str(self.root / name) for name, _ in names}

    def test_a_program_that_was_replaced(self):
        """A plan names the program that it was made for. Another one in its place is no launch of that plan, whatever it says of itself."""
        paths = self.own(("one.py", "1.0"))
        self.engine["programs"] = {self.platform: dict(program=paths["one.py"])}
        with patch.object(places.Here, "start", return_value=output(reply="No.")) as start:
            self.single(code=1)
            first = self.folder()
            self.own(("one.py", "4.0"))
            for args in (("--plan", str(first / "plan.json")), ("--again", str(first))):
                start.reset_mock()
                self.assertRegex(self.call(*args, code=1), "one.py is not the program that this plan was made for")
                start.assert_not_called()
                self.assertFalse(self.records())
        with patch.object(places.Here, "start", return_value=output()):
            self.single()
        self.assertEqual("4.0", self.records()[0]["release"])

    def test_a_program_that_changes_during_a_run(self):
        """What was put in its place after the first launch is not measured under its name."""
        self.engine["programs"] = {self.platform: dict(program=self.own(("one.py", "1.0"))["one.py"])}
        with patch.object(places.Here, "start", side_effect=lambda *_: self.own(("one.py", "4.0 and more")) and output()):
            self.assertIn("one.py is not the program that this plan was made for", self.call("--file", "4", "--processor", "cpu", "--launches", "2", code=1))
        self.assertEqual(["1.0"], [r["release"] for r in self.records()])

    def test_a_build_of_ones_own_beside_a_release(self):
        """It says its own version, though the engine's other build comes from a list of releases."""
        paths, known = self.own(("mine.py", "2.0")), releases.known
        self.engine["releases"] = "github:example/example-engine"
        self.engine["programs"] = {self.platform: dict(archive="example-{release}.zip", program="example", build="a", builds=dict(b=dict(program=paths["mine.py"])))}
        catalog = lambda entry, *more: [releases.describe("v9", "2026-01-01")] if "releases" in entry else known(entry, *more)
        with patch.object(releases, "known", side_effect=lambda *more: catalog(*more)), patch.object(places.Here, "start", return_value=output()):
            self.assertEqual({"a": "v9", "b": "2.0"}, {q["settings"]["build"]: q["release"] for q in (row["asked"] for row in json.loads(self.plan_only())["rows"])})
            self.single("--fact", "build=b")
            self.assertEqual(["2.0"], [r["release"] for r in self.records()])
            # One of the same version has its own day, not that of the release.
            catalog = lambda entry, *more: [releases.describe("9", "2026-01-01")] if "releases" in entry else known(entry, *more)
            self.own(("mine.py", "9"))
            def needed(entry, _, platform):
                if "archive" in entry["programs"][platform]: raise ValueError("HTTP 503")
                return {}
            with patch.object(releases, "needed", side_effect=needed): self.single(code=1)
            day = datetime.fromtimestamp(Path(paths["mine.py"]).stat().st_mtime).date().isoformat()
            self.assertEqual([("9", day)], [(r["release"], r["release_day"]) for r in self.records()])

    def test_versions_that_are_named(self):
        """Each program of one's own is measured as what it says of itself. A named version that none of them says is told."""
        paths = self.own(("one.py", "1.0"), ("two.py", "2.0"))
        self.engine["programs"] = {self.platform: dict(program=paths["one.py"], build="a", builds=dict(b=dict(program=paths["two.py"])))}
        with patch.object(places.Here, "start", return_value=output()):
            for named, code, there in ((("1.0", "2.0"), 0, {"a": "1.0", "b": "2.0"}), (("2.0",), 0, {"b": "2.0"}), (("1.0", "3.0"), 1, {"a": "1.0"})):
                said = self.single("--release", *named, code=code)
                self.assertEqual(there, {r["settings"]["build"]: r["release"] for r in self.records()})
            self.assertIn("3.0 is not measured", said)
            self.assertIn("3.0 is not measured", self.call("--try", RID, "--release", "1.0", "3.0", code=1))
            self.engine["programs"][self.platform]["program"] = "~/one.py"
            with patch.dict(os.environ, HOME=str(self.root), USERPROFILE=str(self.root)):
                self.single("--fact", "build=a")
            self.assertEqual(["1.0"], [r["release"] for r in self.records()])

    def test_builds_that_say_their_own_version(self):
        paths = self.own(("one.py", "1.0"), ("two.py", "2.0"))
        self.engine["programs"] = {self.platform: dict(program=paths["one.py"], build="a", builds=dict(b=dict(program=paths["two.py"], processors=dict(cpu=[]))))}
        with patch.object(places.Here, "start", return_value=output()):
            self.single()
        self.assertEqual({"a": "1.0", "b": "2.0"}, {r["settings"]["build"]: r["release"] for r in self.records()})
        (self.root / "two.py").write_text("print('nothing')")
        with patch.object(places.Here, "start", return_value=output()):
            self.assertIn("two.py", self.single(code=1))
        self.assertEqual({"a": "1.0"}, {r["settings"]["build"]: r["release"] for r in self.records()})

    def test_again_with_another_rest(self):
        """What was measured since then with another rest before the launches is no launch of this plan."""
        with patch.object(places.Here, "start", return_value=output(reply="No.")):
            self.single("--rest", "0.02", code=1)
        first = self.folder()
        with patch.object(places.Here, "start", return_value=output()):
            self.single("--rest", "0")
            self.call("--again", str(first))
            self.assertEqual((1, .02), (len(self.records()), load(self.folder() / "plan.json")["rest"]))
            self.assertIn("nothing owed", self.call("--again", str(first)))
            self.assertEqual(3, len(list(self.results.iterdir())))

    def test_again_counts_what_ran_alike(self):
        """Only matching device units and command prefixes count toward an interrupted plan. Ignore unrelated plans."""
        with patch.object(places.Here, "start", return_value=output(reply="No.")):
            self.single(code=1)
        first = self.folder()
        with patch.object(places.Here, "start", return_value=output()):
            self.single()
        path = self.folder() / "plan.json"
        doc = load(path)
        for change, owed in (({}, False), (dict(unit="another"), True), (dict(unit="another", rest=-1), True),
                             (dict(lines=dict(doc["lines"], machine=dict(doc["lines"]["machine"], before=["nice"]))), True), (dict(lines=None, machine="other"), True)):
            path.write_text(json.dumps({**doc, **change}), encoding="utf-8")
            self.call("--again", str(first), "--plan-only")
            self.assertEqual(owed, "rows" in json.loads(self.out), change)

    def test_again_with_words_before_the_program(self):
        """Compare machine command prefixes in their saved form, with local paths removed. Ignore the machine prefix when each row has its own."""
        flag = self.root / "flag"
        flag.write_text("", encoding="utf-8")
        self.book["machines"] = {"desk": dict(id="desk", before=["env", f"FLAG={flag}"])}
        for asked, other in (((), None), (("--fact", "before=env X=1"), ["nice"])):
            with patch.object(places.Here, "start", return_value=output(reply="No.")):
                self.single(*asked, code=1)
            first = self.folder()
            if other: self.book["machines"]["desk"]["before"] = other
            with patch.object(places.Here, "start", return_value=output()) as start:
                self.single(*asked)
                self.assertIn("nothing owed", self.call("--again", str(first)))
            start.assert_called_once()

    def test_again_of_a_plan_without_a_rest(self):
        """When a saved plan lacks a rest interval, apply the command-line value when matching subsequent launches."""
        with patch.object(places.Here, "start", return_value=output(reply="No.")):
            self.single(code=1)
        first = self.folder()
        doc = load(first / "plan.json")
        del doc["rest"]
        (first / "plan.json").write_text(json.dumps(doc), encoding="utf-8")
        with patch.object(places.Here, "start", return_value=output()) as start:
            self.single()       # it rested another time, and a plan without a word of it rested as the system does by itself
            other = self.folder() / "plan.json"
            other.write_text(json.dumps({k: v for k, v in load(other).items() if k != "rest"}), encoding="utf-8")
            self.call("--again", str(first), "--rest", "0.02")
            self.assertIn("nothing owed", self.call("--again", str(first), "--rest", "0.02"))
        self.assertEqual(2, start.call_count)

    def test_a_saved_number_that_is_none(self):
        """Reject invalid saved wait or limit values before creating a new results directory."""
        with patch.object(places.Here, "start", return_value=output()):
            self.single()
        path = self.folder() / "plan.json"
        doc, self.at_once = load(path), ()
        for name, wrong in (("limit", "bad"), ("limit", 0), ("wait", "bad"), ("wait", -1)):
            path.write_text(json.dumps({**doc, name: wrong}), encoding="utf-8")
            self.assertIn(f"plan.json:1: {name} is {wrong!r}", self.call("--plan", str(path), code=2))
            self.assertEqual(1, len(list(self.results.iterdir())))

    def test_a_plan_keeps_its_choices(self):
        """The wait and the limit of a plan hold until the command gives others."""
        with patch.object(places.Here, "start", return_value=output()):
            self.single("--limit", "50", "--wait", "0.01")
            path = str(self.folder() / "plan.json")
            for args, wanted in (((), (.01, 50)), (("--wait", "0"), (0, 50)), (("--limit", "60"), (.01, 60))):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(0, run.main(["--into", str(self.results), "--plan", path, *args]))
                doc = load(self.folder() / "plan.json")
                self.assertEqual(wanted, (doc["wait"], doc["limit"]))
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                run.main(["--into", str(self.results), "--file", "4", "--processor", "cpu", "--launches", "1"])
            self.assertEqual((5, None), tuple(load(self.folder() / "plan.json")[k] for k in ("wait", "limit")))

    def test_a_default_that_says_nothing(self):
        """No release is named beside this null, so it is a default, and what is asked for goes before it."""
        self.engine["settings"]["threads"] = ["-t", "{value}"]
        self.engine["defaults"] = [{"set": {"threads": None}}]
        for asked, told in (([], None), (["--fact", "threads=3"], 3)):
            row, = json.loads(self.plan_only(*asked))["rows"]
            self.assertEqual(told, row["asked"]["settings"].get("threads"))

    def test_a_release_that_is_left_out(self):
        """Skip the release that lacks a required setting, run the compatible release and report partial completion."""
        self.engine["settings"]["draft"] = dict(on=["--draft"], off=["--none"])
        self.engine["defaults"] = [{"when": {"through": "v1.9"}, "set": {"draft": None}}]
        self.files["4"]["with"] = {"draft": self.files["8"]["from"]}
        with patch.object(places.Here, "start", return_value=output()):
            self.assertEqual(1, self.single("--release", "v1.9", "v1.10", code=1).count("example-engine v1.9 has no setting for draft\n"))
        self.assertEqual(["v1.10"], [r["release"] for r in self.records()])

    def test_defaults_can_be_silent(self):
        self.engine["settings"].update(threads=["-t", "{value}"], context=["-c", "{value}"], thinking=["--thinking", "{value}"])
        self.engine["defaults"] = [{"set": {"threads": 2, "thinking": True, "environment": {"A": "1"}}}]
        self.book["machines"] = {"desk": dict(id="desk", threads=3, defaults=[
            {"when": {"through": "v1.9"}, "set": {"threads": None, "thinking": None, "context": None, "environment": {"A": None}}}])}
        self.book["usuals"] = {("context", RID, "desk"): dict(usual=256)}
        with patch.object(places.Here, "start", return_value=output()) as start:
            self.single("--release", "v1.9", "v1.10")
        first, second = [call.args for call in start.call_args_list]
        self.assertNotIn("A", first[1])
        self.assertFalse({"--thinking", "-t", "-c"}.intersection(first[0]))
        self.assertEqual("1", second[1]["A"])
        for flag, value in (("--thinking", "true"), ("-t", "3"), ("-c", "256")):
            self.assertEqual(value, second[0][second[0].index(flag) + 1])
        self.assertNotIn("thinking", self.records()[0]["conditions"])

    def test_defaults_saved(self):
        self.engine["settings"]["threads"] = ["-t", "{value}"]
        self.engine["defaults"] = [{"set": {"threads": 2, "cache": "a", "environment": {"A": "1", "B": "1"}}}]
        machine = dict(id="desk", threads=3)
        self.book["machines"] = {"desk": machine}
        row, = json.loads(self.plan_only())["rows"]
        self.assertEqual(3, row["asked"]["settings"]["threads"])
        machine["defaults"] = [
            {"when": {"runtime": [RID]}, "set": {"threads": 4, "before": ["taskset", "f0"], "environment": {"B": "2", "C": "3"}}},
            {"set": {"environment": {"C": "{folder}/lib"}}},
            {"when": {"runtime": "absent"}, "set": {"threads": 9}}]
        row, = json.loads(self.plan_only("--fact", "threads=5"))["rows"]
        self.assertEqual(5, row["asked"]["settings"]["threads"])
        doc = json.loads(self.plan_only("--fact", "B=false"))
        wanted = dict(threads=4, before="taskset f0", cache="a", A="1", B="false", C="{folder}/lib")
        self.assertEqual(wanted, doc["rows"][0]["asked"]["settings"])
        for line in (doc["lines"]["machine"], doc["lines"]["runtimes"][RID]):
            line["defaults"] = [{"set": {"threads": 9, "environment": {"A": "0"}}}]
        path = self.root / "plan.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        with patch.object(places.Here, "start", return_value=output()) as start:
            self.call("--plan", str(path))
        command, env, folder, _ = start.call_args.args
        self.assertEqual(["taskset", "f0"], command[:2])
        self.assertEqual("4", command[command.index("-t") + 1])
        self.assertEqual("a", command[command.index("--cache") + 1])
        self.assertEqual(dict(A="1", B="false", C=folder + "/lib"), env)
        self.assertEqual(wanted, self.records()[0]["settings"])

    def test_some_tasks(self):
        chat = self.book["tasks"]["chat"]
        self.book["tasks"].update(speech=dict(chat, id="speech", family="asr"), native=dict(id="native", prompt=None))
        self.mine(code=1)       # they were asked for by name
        self.assertEqual(["chat", "chat"], [r["task"] for r in self.records()])
        for name, why in (("speech", "asr"), ("native", "no prompt")):
            self.assertEqual(1, self.err.count(name + " is not measured"))
            self.assertIn(why, self.err.split("started")[0])
        del self.book["tasks"]["chat"]
        self.mine(code=2)
        for name in ("speech", "native"):
            self.assertEqual(1, self.err.count(name + " is not measured"))

    def test_task_typo(self):
        self.single("--task", "chat", "chats", "chats", code=1)
        self.assertEqual(1, self.err.count("There is no task 'chats'"))
        self.assertEqual(["chat"], [r["task"] for r in self.records()])

    def test_unread_number(self):
        self.book["tasks"]["chat"]["numbers"] = ["ttft_ms"]
        self.book["runtimes"]["example-other"] = dict(self.engine, id="example-other", reads=dict(reply="stdout"))
        self.mine(code=1)       # it was asked for by name
        self.assertEqual([RID, RID], [r["runtime"] for r in self.records()])
        self.assertRegex(self.err.split("started")[0], "example-other.*chat.*ttft_ms")
        self.assertIn("nothing owed", self.call("--again", str(self.folder())))

    def test_saved_number(self):
        path = self.root / "wanted.json"
        doc = json.loads(self.plan_only())
        doc["rows"][0]["wants"]["numbers"] = ["total_ms"]
        path.write_text(json.dumps(doc), encoding="utf-8")
        with patch.object(places.Here, "start", side_effect=AssertionError):
            self.assertRegex(self.call("--plan", str(path)), f"{RID}.*chat.*total_ms")
            left, _ = self.events()
            self.assertEqual(("left-out", True), (left["what"], left["never"]))
            self.assertIn("nothing owed", self.call("--again", str(self.folder())))

    def test_derived_numbers(self):
        task = self.book["tasks"]["chat"]
        reads = self.engine["reads"]
        del reads["ttft_ms"]
        reads.update(first_token=dict(first="first (.+)", ended="ended (.+)"), prefill_tps="read (.+)")
        task["numbers"] = ["ttft_ms", "start_to_end_ms", "start_to_reply_ms", "memory_mb"]
        self.plan_only()
        del reads["first_token"], reads["decode_tps"]
        task["numbers"] = ["decode_tps"]
        self.plan_only()
        reads["reply"] = {"json": "reply"}
        self.assertIn("decode_tps", self.single(code=2))

    def test_input_folders(self):
        missing = self.root / "missing"
        for flag in ("--again", "--plan", "BENCH_MINE"):
            with self.subTest(flag), patch.dict(os.environ, {"BENCH_MINE": str(missing)} if flag == "BENCH_MINE" else {}):
                args = [] if flag == "BENCH_MINE" else [flag, str(missing)]
                text = self.single("--dry-run", *args, code=2)
                self.assertIn(str(missing), text.replace("\\\\", "\\"))
                self.assertEqual(1, len(text.splitlines()))
                self.assertFalse(missing.exists())
        self.single()
        self.assertTrue(self.results.is_dir())

    def test_linked_note(self):
        source = "hf:example/model/weights/"
        self.files["8"]["from"] = source
        slot = fetch._slot(source, "main")
        (slot / "weights").mkdir(parents=True)
        try:
            (slot / ".fetched").symlink_to(self.prompt)
        except OSError as error:
            self.skipTest(str(error))
        self.mine(code=1)
        self.assertEqual(["4"], [r["file"]["id"] for r in self.records()])
        self.assertRegex(self.err.split("started")[0], "8.*[.]fetched.*link")
        self.assertEqual(TEXT.encode(), self.prompt.read_bytes())
        self.assertEqual(["left-out"], [e["what"] for e in self.events() if e.get("launch") == "r2.1"])
        self.assertRegex(self.call("--try", RID, "--processor", "cpu"), "8.*[.]fetched.*link")

    def publisher(self):
        from test_releases import response
        import zipfile
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.write(ENGINE, "engine.py")
        asset = dict(name="example-v1.zip", size=len(data.getvalue()), browser_download_url="https://example.org/program")
        self.engine.update(releases="github:example/example-engine", programs={self.platform: dict(program="engine.py", archive="example-{release}.zip")})
        page = [dict(tag_name="v1", assets=[asset]), dict(tag_name="v2", assets=[])]
        def answer(request, timeout):
            url = request.full_url
            if "/tags/" in url:
                from urllib.error import HTTPError
                raise HTTPError(url, 404, "absent", {}, None)
            return response(data.getvalue() if url == asset["browser_download_url"] else page)
        return patch.object(releases, "urlopen", side_effect=answer)

    def test_missing_releases(self):
        with self.publisher():
            self.mine("--release", "v1", "v2", "v3", "v4", code=1)
        before = self.err.split("started")[0]
        for tag in ("v2", "v3", "v4"):
            self.assertRegex(before, f"{RID}.*{tag}.*{self.platform}.*--release v1")
        self.assertEqual(["v1", "v1"], [r["release"] for r in self.records()])

    def test_a_program_whose_files_changed_after_it_had_worked(self):
        """A cut file would fail in every night. The release is fetched once more before the launch, and the launch counts."""
        with self.publisher():
            self.single("--release", "v1")
            program, = Path(os.environ["BENCH_CACHE"]).glob("releases/*/*/tag-v1/program/engine.py")
            whole = program.read_bytes()
            program.write_bytes(whole[:len(whole) // 2])
            said = self.single("--release", "v1")
            self.assertEqual([None], [r["broken"] for r in self.records()])
            self.assertEqual(1, said.count("engine.py has changed since. The program is fetched again."))
            self.assertEqual(whole, program.read_bytes())
            self.assertEqual(1, len(list(program.parent.parent.glob("old-*/program/engine.py"))))      # a person may have changed it
            self.assertNotIn("has changed since", self.single("--release", "v1"))
            program.unlink()                        # gone altogether: it is back before anything asks for its version
            self.assertIn("The program is fetched again.", self.single("--release", "v1"))
            self.assertEqual([None], [r["broken"] for r in self.records()])
            # What fails as it came is not fetched again and again.
            program.parent.parent.joinpath("worked.json").unlink()
            program.write_bytes(whole[:len(whole) // 2])
            for _ in range(2): self.assertNotIn("fetched again", self.single("--release", "v1", code=1))

    def test_phone_file_limit(self):
        host, limit = "android-arm64", 4_535_463_776
        self.engine["programs"][host] = self.engine["programs"][self.platform]
        self.files["4"].update(bytes=limit+1)
        self.files["8"].update(bytes=limit)
        with contextlib.redirect_stderr(io.StringIO()) as err:
            _, doc = run.make_plan(run.preview(), FACTS, host, self.book)
        self.assertEqual({"8"}, set(doc["lines"]["files"]))
        self.assertEqual(1, err.getvalue().count(str(limit)))
        with self.assertRaisesRegex(run.SelectionError, str(limit)):
            run.make_plan(run.preview(file=["4"]), FACTS, host, self.book)

    def test_phone_chooses_among_files_that_fit(self):
        host = "android-arm64"
        self.engine["programs"][host] = self.engine["programs"][self.platform]
        self.files["8"].update(bytes=101, first_on=[dict(machine="kind:Android")])
        self.files["4"].update(bytes=100)
        self.files["other"] = dict(self.files["8"], id="other", bytes=98, helper=True)
        self.files["mtp"] = dict(self.files["8"], id="mtp", bytes=97, first_on=[])
        with patch.object(run.add, "file_limits", return_value={"android": 100}), contextlib.redirect_stderr(io.StringIO()):
            for options in ({}, dict(all_files=True)):
                _, doc = run.make_plan(run.preview(**options), FACTS, host, self.book)
                self.assertEqual({"4", "mtp"}, set(doc["lines"]["files"]))
            with self.assertRaisesRegex(run.SelectionError, "helper"):
                run.make_plan(run.preview(file=["other"]), FACTS, host, self.book)

    def test_missing_shard(self):
        host, notes = "android-arm64", []
        self.engine["programs"][host] = self.engine["programs"][self.platform]
        first = self.root / "a-00001-of-00002.gguf"
        first.write_bytes(b"first")
        self.files["4"]["from"] = str(first)
        with contextlib.redirect_stderr(io.StringIO()):
            _, doc = run.make_plan(run.preview(notice=notes.append), FACTS, host, self.book)
        self.assertEqual({"8"}, set(doc["lines"]["files"]))
        self.assertEqual(["4: shards missing: a-00002-of-00002.gguf"], notes)

    def test_phone_unknown_size(self):
        host, notes = "ios-arm64", []
        self.engine["programs"][host] = self.engine["programs"][self.platform]
        self.files["other"] = dict(self.files["4"], id="other", bytes=10)
        self.files["8"]["bytes"] = 0
        here = {k: self.files[k]["from"] for k in "48"}
        for k in here: self.files[k]["from"] = "hf:org/model/" + k
        with patch.object(run.add, "file_limits", return_value={"ios": 10}), contextlib.redirect_stderr(io.StringIO()):
            _, doc = run.make_plan(run.preview(notice=notes.append), FACTS, host, self.book)
            self.assertEqual({"other"}, set(doc["lines"]["files"]))
            self.assertEqual(2, sum("unknown size" in note for note in notes))
            with self.assertRaisesRegex(run.SelectionError, "4.*unknown size"):
                run.make_plan(run.preview(file=["4"]), FACTS, host, self.book)
            # A file of one's own has its size on the disk.
            self.files["4"]["from"] = here["4"]
            with self.assertRaisesRegex(run.SelectionError, "larger than 10 bytes"):
                run.make_plan(run.preview(file=["4"]), FACTS, host, self.book)
        self.files["8"]["from"] = here["8"]
        _, doc = run.make_plan(run.preview(), FACTS, self.platform, self.book)
        self.assertEqual({"4", "8"}, set(doc["lines"]["files"]))

    def test_phone_bits_before_size(self):
        host = "android-arm64"
        self.engine["programs"][host] = self.engine["programs"][self.platform]
        self.book["runtimes"]["other"] = dict(self.engine, id="other", kinds=["other"])
        self.files["other"] = dict(self.files["4"], id="other", kind="other", bytes=100)
        self.files["4"].update(facts={}, bytes=100)
        self.files["8"].update(bytes=101)
        with patch.object(run.add, "file_limits", return_value={"android": 100}), contextlib.redirect_stderr(io.StringIO()) as err:
            _, doc = run.make_plan(run.preview(fact=["bits=4"], processor=["cpu"]), FACTS, host, self.book)
        self.assertEqual(["other"], [r["asked"]["runtime"] for r in doc["rows"]])
        self.assertIn(f"{RID}: no file with bits=4", err.getvalue())

    def test_phone_sizes_on_replay(self):
        phone, path, model = Mock(), self.root / "plan.json", self.named()
        place = phone.Phone.return_value
        place.platform, place.facts.return_value = "android-arm64", FACTS
        place.state.return_value, place.start.return_value = {}, output()
        place.put.side_effect = lambda path: "/data/" + path.name
        place.apart.side_effect = lambda path, *args: path
        self.engine["programs"][place.platform] = self.engine["programs"][self.platform]
        first = model.with_name("x-00001-of-00002.gguf")
        first.write_bytes(model.read_bytes())
        first.with_name("x-00002-of-00002.gguf").write_bytes(b"second")
        self.files["8"].update({"from": "hf:example/repo/" + first.name, "mark": fetch.mark_of(first), "bytes": model.stat().st_size})
        with patch.dict(sys.modules, phone=phone), patch.object(run.add, "file_limits", return_value={}) as limits:
            self.call("--on", "SERIAL", "--processor", "cpu", "--launches", "1", "--plan-only")
            path.write_text(self.out)
            limits.return_value = {"android": model.stat().st_size}
            self.files["4"].update(bytes=model.stat().st_size, mark=fetch.mark_of(model))
            self.assertIn("larger than", self.call("--on", "SERIAL", "--plan", str(path), code=1))
            self.assertEqual(["4"], [r["file"]["id"] for r in self.records()])

    def test_saved_phone_files(self):
        phone = Mock()
        place = phone.Phone.return_value
        place.platform = "android-arm64"
        place.facts.return_value, place.state.return_value, place.start.return_value = FACTS, {}, output()
        place.put.side_effect = lambda path: "/data/" + path.name
        place.apart.side_effect = lambda path, *args: path
        self.engine["programs"][place.platform] = self.engine["programs"][self.platform]
        self.files["large"] = dict(self.files["4"], id="large")
        self.files["other"] = dict(self.files["8"], id="other")
        self.named()
        path = self.root / "plan.json"
        with patch.dict(sys.modules, phone=phone), patch.object(run.add, "file_limits", return_value={}) as limits:
            self.call("--on", "SERIAL", "--file", *self.files, "--processor", "cpu", "--launches", "1", "--plan-only")
            path.write_text(self.out)
            self.files["other"]["helper"] = True
            limits.return_value = {"android": self.models["8"].stat().st_size}
            text = self.call("--on", "SERIAL", "--plan", str(path), code=1)
        place.start.assert_called_once()
        self.assertEqual(["8"], [r["file"]["id"] for r in self.records()])
        for key, why in (("4", "unknown size"), ("large", "larger than"), ("other", "helper")):
            self.assertRegex(text, key + ".*" + why)
        self.assertEqual(3, sum(e["what"] == "left-out" for e in self.events()))

    def test_phone_release(self):
        self.files["4"]["bytes"] = self.models["4"].stat().st_size
        phone = Mock()
        place = phone.Phone.return_value
        place.platform = "android-arm64"
        place.facts.return_value = FACTS
        with self.publisher() as web, patch.dict(sys.modules, phone=phone):
            self.engine["programs"][place.platform] = self.engine["programs"][self.platform]
            self.single("--on", "SERIAL", "--release", "v2", code=1)
        self.assertRegex(self.err, f"{RID}.*v2.*android-arm64.*--release v1")
        self.assertEqual(1, web.call_count)
        place.start.assert_not_called()

    def test_program_size(self):
        with self.publisher() as web:
            self.mine("--download", "0", code=2)
            self.assertEqual(1, web.call_count)
            self.assertIn("--download 1", self.err)
            self.assertFalse(self.results.exists())
            self.mine()
            self.assertEqual(3, web.call_count)
            self.mine("--download", "0")
            self.assertEqual(4, web.call_count)
            self.assertEqual(2, len(self.records()))

    def test_package_size(self):
        """Package dependencies are resolved during installation. Report the unknown size and reject installation with a zero download allowance."""
        with patch.object(releases, "needed", return_value={Path("example-package"): (None, None)}), patch.object(places.Here, "start", return_value=output()):
            self.assertIn("allow it with --download 1", self.single("--download", "0", code=2))
            self.single("--download", "1")
        self.assertIn("To fetch: 0 files, 0 GB, plus 1 with unknown size", self.err)
        self.assertEqual(1, len(self.records()))

    def test_weights_before_pip(self):
        self.engine.update(releases="pypi:example")
        self.engine["programs"][self.platform] = dict(program="python", python=["example", "example-run"])
        self.files["4"].update({"from":"hf:example/model/weights", "bytes":2_000_000_000})
        page = dict(releases={"1":[dict(filename="a.whl", url="", upload_time="2025-12-18T00:00:00")]})
        with patch.object(releases, "request", return_value=page), patch.object(releases, "packaged") as pip:
            self.assertIn("more than 1 GB", self.mine("--download", "1", code=2))
            pip.assert_not_called()

    def test_model_sizes(self):
        from test_fetch import Reply
        self.files["4"].update({"from": "hf:example/model/weights"})
        self.files["8"]["with"] = self.files["4"]["with"] = dict(tokenizer="https://example.org/words")
        data = self.models["4"].read_bytes()
        calls = []
        def answer(req, timeout):
            calls.append((req.get_method(), req.full_url.split("/")[-1]))
            return Reply(data if calls[-1][1] == "weights" else b"text")
        with patch.object(fetch, "look", LOOK), patch.object(fetch, "build_opener") as web:
            web.return_value.open.side_effect = answer
            self.mine("--download", str(len(data) / 1e9), code=2)
            self.assertCountEqual([("HEAD", "words"), ("HEAD", "weights")], calls)
            calls.clear()
            self.mine("--download", str((len(data) + 4) / 1e9))
            self.assertCountEqual([(method, name) for method in ("HEAD", "GET") for name in ("words", "weights")], calls)
            calls.clear()
            self.mine("--download", "0")
            self.assertFalse(calls)

    def test_folder_size(self):
        from test_fetch import Reply
        self.files["4"]["with"] = dict(tokenizer="hf:example/model/words/")
        listing = [dict(type="file", path="words/" + name, size=6) for name in ("first", "last", "notes.md")]
        first = fetch._slot("hf:example/model/words/", "main") / "words" / "first"
        first.parent.mkdir(parents=True)
        first.write_bytes(b"abcdef")
        with patch.object(fetch, "look", LOOK), patch.object(fetch, "build_opener") as web:
            web.return_value.open.side_effect = [Reply(json.dumps(listing).encode()), Reply()]
            self.single("--download", "6e-9")
        self.assertIn("To fetch: 1 files, 6e-09 GB", self.err)
        self.assertEqual(2, web.return_value.open.call_count)
        self.assertEqual(first.read_bytes(), first.with_name("last").read_bytes())

    def test_unknown_size(self):
        from test_fetch import Reply
        self.files["8"]["with"] = dict(tokenizer="https://example.org/words")
        def answer(req, timeout):
            reply = Reply()
            del reply.headers["Content-Length"]
            return reply
        with patch.object(fetch, "look", LOOK), patch.object(fetch, "build_opener") as web:
            web.return_value.open.side_effect = answer
            self.mine(code=1)
            self.assertRegex(self.err.split("started")[0], "8.*words.*--download inf")
            self.assertEqual(["4"], [r["file"]["id"] for r in self.records()])
            self.assertFalse(list((self.root / "cache").rglob("words")))
            self.mine("--download", "inf")
            self.assertEqual(2, len(self.records()))

    def test_progress(self):
        with patch.object(places.Here, "start", return_value=output(66.8)):
            self.single()
        # A launch may take minutes. It says so before it begins.
        self.assertIn("1 of 1  example-engine  4  cpu  started, at most 3 minutes\n1 of 1  example-engine  4  cpu  66.8 tokens/s", self.err)
        self.assertNotIn("To fetch:", self.out)
        with patch.object(places.Here, "start", return_value=output(66.8)):
            self.single("--limit", "45")
        self.assertIn("started, at most 45 seconds", self.err)

    def test_several_packages(self):
        """The record names the package that counts its releases by itself, and the version of each package that its folder holds."""
        del self.files["8"]
        self.engine.update(releases="pypi:example", counted_apart=["example-run", "example-swift"], run=["{program}", "{programs}/ask.py", "{file}", "{prompt_file}"])
        self.engine["programs"][self.platform] = dict(program="python", python=["example", "example-run"])
        def install(args, **kw):
            if "venv" in args:
                lines = read_lists.read()["packages"]
                self.assertEqual(lines[RID, "1"]["packages"], {"example":"1", "example-run":"2"})
                tool = releases.script(args[-1], "python")
                tool.parent.mkdir()
                tool.touch(mode=0o755)
            elif "example==2" in args:
                print("ERROR: ResolutionImpossible", file=kw["stdout"])
                raise subprocess.CalledProcessError(1, args)
            elif releases.PIP not in args:
                self.assertEqual(["example==1", "example-run==2"], args[8:10])
        page = {v: (releases.describe(v, "2025-12-18"), []) for v in ("1", "2")}
        with patch.object(releases, "catalog", return_value=page), patch.object(places.Here, "start", return_value=output()), \
                patch.object(releases, "pythons", return_value=[["python3.12"]]), patch.object(releases, "package_page", return_value={"2":[dict(upload_time="2025-12-19T00:00:00")]}), \
                patch.object(releases, "versions", return_value="Example_Run==2\nexample==1\nhelper==3\n"), patch.object(subprocess, "run", install):
            self.assertIn("example 2 and example-run 2 cannot be installed together", self.mine("--file", "4"))
        record, = self.records()
        self.assertNotIn("packages", record["way"])
        self.assertEqual(("1", "example-run", "ask.py", {"example": "1", "example-run": "2"}),
                         (record["release"], record["program"], record["way"]["program"], record["packages"]))

    def test_programs_of_one_release(self):
        """Each build that computes on a processor is a row of its own. The plan names it, and the launch takes its program."""
        other = self.root / "other engine.py"
        other.write_text(Path(ENGINE).read_text(encoding="utf-8") + "\n# another build\n", encoding="utf-8")
        self.engine["programs"][self.platform].update(build="plain", builds=dict(other=dict(program=str(other), processors=dict(cpu=[]))))
        self.single()
        records = self.records()
        self.assertEqual({"plain": Path(ENGINE).name, "other": other.name}, {x["settings"]["build"]: x["program"] for x in records})
        self.assertNotEqual(*(x["program_mark"] for x in records))
        self.assertEqual({x["settings"]["build"]: x["program_mark"] for x in records},
                         {q["settings"]["build"]: q["program_mark"] for q in (row["asked"] for row in load(self.folder() / "plan.json")["rows"])})
        self.assertIn("4  cpu (other)", self.err)
        self.assertIn("4 cpu (plain)", self.out)
        self.assertEqual(["other"], [row["asked"]["settings"]["build"] for row in json.loads(self.plan_only("--fact", "build=other"))["rows"]])
        # An engine that has no such build is left out by name, and alone it cannot start.
        self.book["runtimes"]["two"] = dict(self.engine, id="two", programs={self.platform: dict(program=str(ENGINE))})
        self.assertEqual([RID], [row["asked"]["runtime"] for row in json.loads(self.plan_only("--fact", "build=other"))["rows"]])
        self.assertIn("two has no build other for " + self.platform, self.err)
        self.assertIn(f"two has no build other for {self.platform}. It has: one program without a name. Remove --fact build=other",
                      self.single("--runtime", "two", "--fact", "build=other", code=2))

    def test_no_room_for_an_input(self):
        original = fetch.fetch
        def get(entry, **kwargs):
            if entry["id"] == "4": fetch._room(self.root / "download", 10)
            return original(entry, **kwargs)
        with patch.dict(os.environ, BENCH_KEEP_FREE="5"), patch.object(fetch, "fetch", get), \
                patch("shutil.disk_usage", return_value=SimpleNamespace(free=5*10**9)), \
                patch.object(places.Here, "start", return_value=output()) as start:
            self.call("--processor", "cpu", "--all-files", "--launches", "1", code=1)
        start.assert_not_called()
        closed, = self.events()
        self.assertEqual("stopped", closed["how"])

    def test_preparation_error_in_the_record(self):
        self.engine["processors"]["cpu"] = dict(add=[], prepare=True)
        def left(text):
            failure = output()._replace(exit=3, err=("earlier line\n" + text + "\r\n  \n").encode())
            with patch.object(places.Here, "start", return_value=failure) as start:
                self.call("--processor","cpu","--file","4","--launches","2",code=1)
            start.assert_called_once()
            one, two = [e["why"] for e in self.events() if e["what"]=="left-out"]
            self.assertEqual(one, two)
            self.assertNotIn("earlier line", one)
            return one
        prefix = left("/home/unknown/secret")
        self.assertTrue(prefix.endswith("--try " + RID))
        why = left("cannot load " + str(self.models["4"]))
        self.assertTrue(why.endswith("cannot load model 4"),why)
        self.assertNotIn(str(self.models["4"].parent),why)
        self.assertTrue(left("x"*500+"end").endswith("x"*297+"end"))
        self.assertNotIn("x"*298,left("x"*500+"end"))
        with patch("platform.node",return_value="example-host.local"), patch("getpass.getuser",return_value="example-user"):
            for private in ("example-user", "example-host", "serial number: 12345", "10.1.2.3",
                            "ab:cd:ef:12:34:56", "a@b.test", "somewhere.local", "192.168.3.2 " + "x"*400):
                with self.subTest(private): self.assertEqual(prefix,left("failure "+private))
        self.assertEqual("",run.preparation_error(b"failure",[],None,"ios-arm64"))
        self.assertEqual("",run.preparation_error(b"failure on USB123",[],"USB123","android-arm64"))

    def test_gets_ready_once(self):
        """What the first start of a program builds for a processor is built before anything is measured, once for each file."""
        self.engine["processors"]["cpu"] = dict(add=["--tidy"], prepare=True)
        real, starts, ends = places.Here.start, [], []
        def start(place, argv, env, folder, limit):
            starts.append((Path(argv[argv.index("-m") + 1]).name[-1], int(argv[argv.index("-n") + 1]), "--tidy" in argv))
            end = ends.pop(0) if ends else None
            return end or output(9)
        with patch.object(places.Here, "start", start):
            self.call("--processor", "cpu", "--launches", "2", "--all-files")
            once = [("4", 1, True), ("8", 1, True)]
            self.assertEqual(once, sorted(s for s in starts if s[1] == 1))
            self.assertEqual(4, len(self.records()))
            for name in "48":       # ready first, then measured
                self.assertEqual([1, 32, 32], [tokens for file, tokens, _ in starts if file == name])
            told_of = [e for e in self.events() if e["what"] == "prepared"]
            self.assertEqual([(0, "ok")] * 2, [(e["exit"], e["how"]) for e in told_of])
            self.assertTrue(all(datetime.fromisoformat(e["began"]) <= datetime.fromisoformat(e["at"]) for e in told_of))
            self.assertEqual(2, self.err.count("cpu  gets ready once, at most 3 minutes"))
            # Neither a trial nor a preview gets anything ready.
            starts.clear()
            self.call("--try", RID, "--file", "4", "--processor", "cpu")
            self.single("--dry-run")
            self.assertEqual([16], [tokens for _, tokens, _ in starts])

            for end, why in ((places.Done(3, b"", b"no room", 1, [], 2, False, None), "ended with code 3."),
                             (places.Done(-9, b"", b"", 1, [], 61.2, True, None), "was stopped after 60.2 seconds, its time limit.")):
                with self.subTest(why):
                    ends[:] = [end]
                    starts.clear()
                    self.call("--processor", "cpu", "--launches", "2", "--all-files", code=1)
                    self.assertEqual([1, 1, 32, 32], sorted(tokens for _, tokens, _ in starts))     # the other file goes on
                    left = [e for e in self.events() if e["what"] == "left-out"]
                    self.assertEqual([("unavailable", False)] * 2, [(e["code"], e["never"]) for e in left])
                    self.assertTrue(all(f"The start that gets this program ready {why} Try --try {RID}" in e["why"] for e in left), left)
                    self.assertEqual(["broken", "ok"], [e["how"] for e in self.events() if e["what"] == "prepared"])
                    self.assertEqual(2, len(self.records()))
                    # It is owed, so it is tried again.
                    self.call("--again", str(self.folder()))
                    self.assertEqual([None] * len(self.records()), [r["broken"] for r in self.records()])

    def test_words_beside_a_number(self):
        """The launch counts, the runner says the word on the screen, and the record has no field for it."""
        task = self.book["tasks"]["chat"]
        for row in table("says"):
            with self.subTest(says=row["says"], reply=row["reply"][:24]):
                task.pop("says", None)
                task.update({"says": row["says"]} if row["says"] else {})
                with patch.object(places.Here, "start", return_value=output(reply=row["reply"])):
                    said = self.single()
                    record, = self.records()
                    self.assertEqual((None, True), (record["broken"], record["passes"][0]["counts"]))
                    self.assertEqual(bool(row["beside"]), f"tokens/s, {row['beside']}" in said, said)
                    # A few tokens of a trial need not hold them.
                    self.assertNotIn("never mentions", self.call("--try", RID, "--file", "4", "--processor", "cpu"))
        # A question of the shipped lists that looks for something would find it in its own text.
        shipped = self.read_folder(Path(run.__file__).with_name("lists"))
        for task in shipped["tasks"].values():
            if task.get("prompt") and task.get("says") and task.get("family") in ("short", "long"):
                self.assertRegex((Path(run.__file__).resolve().parents[1] / task["prompt"]).read_text(encoding="utf-8")[-400:], "(?i)" + task["says"])

    def test_what_a_reply_says_of_its_run(self):
        lines = self.read_folder(Path(run.__file__).with_name("lists"))["asides"]
        for row in table("remarks"):
            with self.subTest(row["case"]):
                self.assertEqual(row["broken"], replies.problem(row["reply"], row["tokens"]))
                if not row["broken"]:
                    self.assertEqual(row["beside"], replies.remark(row["reply"], row["says"]))
                if row["beside"]:       # behind no other number in any view, and compared
                    self.assertEqual(([], True), (lines[row["beside"]]["views"], lines[row["beside"]]["compare"]))

    def test_wait_and_progress(self):
        busy = dict(others=True, busy=.92)
        hot = dict(busy, warm="Too hot.")
        slow = dict(busy, clock_limit=.8)
        states = [busy, dict(busy, busy=.91), busy, {}, busy, {}, hot, slow, slow, {}]
        clock = Mock()
        clock.monotonic.side_effect = [0, 5, 300, 301, 302, 307, 607]       # the clock came later than the heat, so its time ends later
        with patch.object(run, "time", clock), patch.object(places.Here, "state", side_effect=states), \
                patch.object(places.Here, "start", return_value=output(66.8)):
            self.call("--file", "4", "--processor", "cpu", "--wait", "5")
        wait = "Waiting, at most 5 minutes (--wait 0 goes on at once): "
        work = "Other work uses 92% of the processor."
        self.assertEqual(self.err.count(wait + work), 1)
        self.assertIn(wait + "Too hot.", self.err)
        self.assertIn(wait + "The system holds the clock of a group of cores at 80%.", self.err)
        self.assertEqual(self.err.count("Going on."), 2)
        self.assertEqual(clock.sleep.call_count, 4)
        self.assertIn("2 of 3  example-engine  4  cpu  66.8 tokens/s", self.err)
        self.assertNotIn(" of 3  ", self.out)       # progress messages go to standard error
        for record in self.records():
            self.assertIn(work, record["notes"])

    def test_waits_again_for_new_work(self):
        """Work that goes on is waited for once in a set. Once it was gone, the next one is waited for as well."""
        clock, looks = Mock(), []
        clock.monotonic.side_effect = lambda: 5 * clock.sleep.call_count
        a = SimpleNamespace(wait=5)
        for load_now in (.93, .02, .93, .93):
            place = Mock(state=lambda: dict(others=load_now > .5, busy=load_now))
            before = clock.sleep.call_count
            with patch.object(run, "time", clock), contextlib.redirect_stderr(io.StringIO()):
                state, notes = run.wait_for(place, a)
            looks.append((5 * (clock.sleep.call_count - before), len(notes)))
        self.assertEqual([(300, 1), (0, 0), (300, 1), (0, 1)], looks)

    def test_new_work_after_a_quiet_launch(self):
        """The look behind a launch says too that the work is gone."""
        busy, clock = dict(others=True, busy=.93), Mock()
        clock.monotonic.side_effect = lambda: 5 * clock.sleep.call_count
        states = iter([busy] * 61 + [dict(others=False)] + [busy] * 200)       # five minutes of work, one launch, and work again
        with patch.object(run, "time", clock), patch.object(places.Here, "state", side_effect=lambda: next(states)), \
                patch.object(places.Here, "start", return_value=output()):
            self.call("--file", "4", "--processor", "cpu", "--launches", "2", "--wait", "5")
        self.assertEqual(120, clock.sleep.call_count)

    def test_gets_ready_on_the_processor_that_was_asked_for(self):
        """A program that falls back in silence would prepare nothing, and the next start would do it inside the measurement."""
        self.engine["processors"]["gpu"] = dict(add=["--on", "gpu"], prepare=True, proof="ran on the card")
        def start(place, argv, *rest):
            done = output()
            return done if argv[argv.index("-n") + 1] == "1" else done._replace(err=done.err + b"ran on the card\n")
        with patch.object(places.Here, "start", autospec=True, side_effect=start) as starts:
            said = self.call("--file", "4", "--processor", "gpu", "--launches", "2", code=1)
        self.assertEqual(1, starts.call_count)
        self.assertIn("The start that gets this program ready did not say that it ran on gpu", said)
        event, = [e for e in map(json.loads, (self.folder() / "events.jsonl").read_text(encoding="utf-8").splitlines()) if e["what"] == "prepared"]
        self.assertEqual("broken", event["how"])

    def test_gets_ready_for_each_processor(self):
        """The start that is no launch has the words and the environment of its own, and the machine is looked at again behind it."""
        self.engine["processors"] = {p: dict(add=["--on", p], prepare=True) for p in ("cpu", "gpu")}
        self.engine["programs"][self.platform]["environment"] = {"MANY": "{tokens}"}
        with patch.object(places.Here, "start", return_value=output()) as starts, patch.object(run, "wait_for", return_value=({}, [])) as waits:
            self.call("--file", "4", "--launches", "1")
        told = [(c.args[0][c.args[0].index("--on") + 1], c.args[0][c.args[0].index("-n") + 1], c.args[1]["MANY"]) for c in starts.call_args_list]
        self.assertEqual([("cpu", "1", "1"), ("cpu", "32", "32"), ("gpu", "1", "1"), ("gpu", "32", "32")], sorted(told))
        self.assertEqual(4, waits.call_count)

    def test_numbers_that_a_task_wants(self):
        self.engine["reads"]["prefill_tps"] = r"prompt eval time .*?[(]([0-9.]+) tokens"
        task = self.book["tasks"]["chat"]
        for said, wanted in (({}, ["decode_tps"]), ({"numbers": []}, ["decode_tps"]), ({"numbers": ["prefill_tps", "decode_tps"]}, ["prefill_tps", "decode_tps"])):
            with self.subTest(said):
                task.pop("numbers", None)
                task.update(said)
                rows = json.loads(self.plan_only())["rows"]
                self.assertEqual([wanted], [row["wants"]["numbers"] for row in rows])

    def test_who_wants_an_answer(self):
        """A program that shows no reply could never make its row whole, and some tasks want none."""
        task, reads = self.book["tasks"]["chat"], self.engine["reads"]
        for says, has, wanted in ((None, True, True), (True, True, True), (False, True, False), (None, False, False)):
            with self.subTest(task=says, engine=has):
                task.pop("answer", None)
                if says is not None:
                    task["answer"] = says
                self.engine["reads"] = reads if has else {k: v for k, v in reads.items() if k != "reply"}
                rows = json.loads(self.plan_only())["rows"]
                self.assertEqual([wanted], [row["wants"]["answer"] for row in rows])

    def test_a_task_that_wants_no_answer(self):
        """Its number counts, whatever the reply is. Of any other task an empty reply breaks the launch."""
        task = self.book["tasks"]["chat"]
        for answer in (True, False):
            with self.subTest(answer), patch.object(places.Here, "start", return_value=output(reply="")):
                task["answer"] = answer
                said = self.single("--name", str(answer), code=int(answer))
                record, = self.records()
                self.assertEqual("The reply is empty." if answer else None, record["broken"])
                self.assertEqual(not answer, record["passes"][0]["counts"])
                self.assertNotIn("never mentions", said)
        with patch.object(places.Here, "start", return_value=output(reply="")._replace(exit=3)):
            said = self.single("--name", "ended badly", code=1)
        self.assertIn(f"exited with code 3. Its words: {self.folder() / '0001'}.err.txt and .out.txt", said)
        self.assertTrue((self.folder() / "0001.err.txt").is_file() and (self.folder() / "0001.out.txt").is_file())

    def test_engines_of_one_column_take_turns(self):
        """There and back, so that both share the heat. One of them has a switch that the other lacks and that parts no column."""
        self.book["facts"]["thinking"] = dict(apart=False, usual=False)
        self.engine["settings"]["thinking"] = dict(on=["--thinking", "yes"], off=["--thinking", "no"])
        self.book["runtimes"]["other-engine"] = dict(self.engine, id="other-engine", settings={})
        def planned(*args):
            self.call("--processor", "cpu", "--launches", "2", "--plan-only", *args)
            return json.loads(self.out)["rows"]
        rows = planned("--file", "4")
        self.assertEqual([[1, 4], [2, 3]], [[n["at"] for n in r["launches"]] for r in rows])
        self.assertEqual(1, len({r["group"] for r in rows}))
        # Another column is another comparison.
        self.assertEqual(2, len({r["group"] for r in planned()}))
        self.assertEqual({("4", "g1"), ("8", "g2")}, {(r["asked"]["file"], r["group"]) for r in planned()})

    def test_the_line_that_measures_a_row_again(self):
        """Its words go through this program's own reader of arguments, and what is planned then stands in that row."""
        book = self.read_folder(Path(run.__file__).with_name("lists"))
        self.read.return_value = book
        for row in table("again"):
            with self.subTest(kind=row["kind"], task=row["task"], conditions=row["conditions"]):
                line = run.again_line(book, row)
                self.assertEqual(row["again"] and engines.join(shlex.split(row["again"])), line)        # each system has its own quotes
                if not line or row["kind"] in ("Android", "iPhone"):
                    continue
                platform = {"Mac": "mac-arm64", "Linux": "linux-x64", "Windows": "windows-x64"}[row["kind"]]
                known = [releases.Release("v1", [1], "2026-12-01", False)]
                with patch.object(places.Here, "__init__", lambda place: setattr(place, "platform", platform)), \
                        patch.object(run, "ROOT", Path(run.__file__).parents[1]), patch.object(releases, "known", return_value=known):
                    self.call(*shlex.split(line)[2:], "--plan-only")
                rows = json.loads(self.out)["rows"]
                self.assertTrue(rows)
                for asked in (r["asked"] for r in rows):
                    self.assertEqual([row[k] for k in ("model", "task", "processor")], [asked[k] for k in ("model", "task", "processor")])
                    told, wanted = asked["conditions"], row["conditions"].get("reply", "later")
                    if asked.get("replies", 1) > 1:     # one start gives the first reply and later ones
                        told = dict(told, reply=wanted)
                    self.assertEqual(dict(row["conditions"], reply=wanted), {k: told.get(k) for k in {*row["conditions"], "reply"}})

    def test_a_model_that_the_program_cannot_load(self):
        """The program says so at the first start: nothing else of this file is started, whatever the question is. Every other failure is tried as often as before."""
        self.engine["cannot_load"] = "Model type .+ not supported"
        self.book["tasks"]["long"] = dict(self.book["tasks"]["chat"], id="long")
        words = b"Traceback:\n  loading\nValueError: Model type  new_one not supported.\n"
        gone = places.Done(1, b"", words, 1, [], 5, False, None)
        why = RID + " cannot load this model: Model type new_one not supported."
        def starts(*answers, args=(), code=1, file="4"):
            """How often each file was started. answers: of file 4, one after the other, the last one again and again."""
            seen, answers = [], list(answers)
            def start(place, command, *_, **kw):
                seen.append("4" if str(self.models["4"]) in map(str, command) else "8")
                if seen[-1] == "8": return output()
                return answers.pop(0) if len(answers) > 1 else answers[0]
            with patch.object(places.Here, "start", start):
                self.call(*(args or ("--file", *file.split(), "--processor", "cpu", "--launches", "3")), code=code)
            return [seen.count(k) for k in "48"]
        self.assertEqual([1, 6], starts(gone, file="4 8"))
        self.assertEqual(1, self.err.count(why), self.err)
        events = self.events()
        self.assertEqual([("cannot_load", why)], [(e["how"], e.get("why")) for e in events if e["what"] == "ended" and e["how"] != "ok"])
        self.assertEqual([("cannot_load", why, True)] * 5, [(e["code"], e["why"], e["never"]) for e in events if e["what"] == "left-out"])
        record, = (x for x in self.records() if x["broken"])
        self.assertEqual((why, [why], False), (record["broken"], [p["why"] for p in record["passes"]], "cannot_load" in record))
        # A night goes on: what it asked of this file is given up, nothing is owed, and the run has not failed.
        order = dict(load(self.folder() / "plan.json"), week="1" * 32, sitting="2" * 32)
        saved = self.root / "order.json"
        saved.write_text(json.dumps(order), encoding="utf-8")
        self.assertEqual([1, 6], starts(gone, args=("--plan", str(saved)), code=0))
        self.assertEqual({"4": "given-up", "8": "done"}, {next(r["asked"]["file"] for r in order["rows"] if r["group"] == g): d["state"]
                                                          for g, d in run.plan.owed(order, [self.folder()]).items()})
        # Its words in a reply, a second start that fails, another failure, a program that was stopped: all of them are no such case.
        quoted = output(reply="The program said: Model type new_one not supported.")._replace(exit=1)
        unfinished = output()._replace(exit=1, err=words)       # a reply, and no number after it
        for answers in ((quoted,), (unfinished,), (output(), gone), (gone._replace(err=b"ValueError: no memory\n"),), (gone._replace(killed=True),), (gone._replace(exit=0),)):
            with self.subTest(answers=answers):
                self.assertEqual([6, 0], starts(*answers))
                self.assertNotIn("cannot_load", str(self.events()))
        del self.engine["cannot_load"]
        self.assertEqual([6, 0], starts(gone))
        self.assertEqual({"The program exited with code 1."}, {r["broken"] for r in self.records()})

    def test_what_the_programs_say_of_an_unknown_model(self):
        """The words that each program really wrote when its model named a type that it does not know."""
        book = self.read_folder(Path(run.__file__).with_name("lists"))["runtimes"]
        record = dict(reply=None, passes=[dict(values={})])
        for rid, package, wrote, said in (
                ("mlx", "mlx-lm", "ValueError: Model type not_a_model not supported.", "Model type not_a_model not supported"),
                ("mlx-swift", "mlx-swift-lm", "device: Device(gpu, 0)\nerror: unsupportedModelType(\"not_a_model\")", "unsupportedModelType(\"not_a_model\")")):
            with self.subTest(rid), patch.object(releases, "installed", return_value={package: "9.9"}):
                ask = lambda words, exit=1: run.cannot_load(book[rid], book[rid]["programs"]["mac-arm64"], self.root, "1.0", places.Done(exit, b"", words, 1, [], 5, False, None), words, record)
                self.assertEqual(f"{package} 9.9 cannot load this model: {said}.", ask(wrote.encode()))
                self.assertIsNone(ask(wrote.encode(), exit=0))
                self.assertIsNone(ask(b"error: no such file"))

    def test_which_file_goes_first_where(self):
        """Without --file: every file whose line names the place, else the first that names none, else the first of all."""
        self.files["4"]["bytes"] = self.models["4"].stat().st_size
        mac = {"machine": "kind:Mac", "processor": "gpu"}
        made_for = {"form": [mac], "second form": [mac], "4 bit": [{"machine": "*"}], "4 bit, head 8 bit": [{"processor": "cpu"}, {"machine": "kind:iPhone"}],
                    "for cpus": [{"processor": "cpu"}], "for desk": [{"machine": "desk"}]}
        platforms = {"Mac": "mac-arm64", "Linux": "linux-x64", "Windows": "windows-x64", "Android": "android-arm64"}
        self.book["machines"] = {k: dict(id=k, kind="Mac") for k in ("desk", "lap")}
        for row in table("first-on"):
            with self.subTest(row["why"]):
                self.book["files"] = {k: dict(self.files["4"], id=k, **({"first_on": made_for[k]} if k in made_for else {})) for k in row["files"]}
                self.engine["programs"] = {platforms[row["kind"]]: dict(program=str(ENGINE))}
                with patch.object(places.Here, "__init__", lambda place: setattr(place, "platform", platforms[row["kind"]])), \
                        patch.object(places.Here, "facts", return_value=dict(FACTS, machine=row.get("machine", "another"))):
                    self.call("--processor", row["processor"], "--plan-only", *row.get("asks", []))
                self.assertEqual(set(row["takes"]), {r["asked"]["file"] for r in json.loads(self.out)["rows"]})
        # A new file is measured beside the one that goes first and takes no place from it, even when its line stands before the other's.
        for kind, first, new, takes in (("Mac", {}, [mac], {"old", "new"}), ("Linux", {}, [mac], {"old"}), ("Mac", {"first_on": [mac]}, [mac], {"old", "new"}),
                                        ("Linux", {}, [{"machine": "*"}], {"old", "new"})):
            for order in (("old", "other", "new"), ("new", "old", "other")):
                lines = {"old": first, "new": {"beside_on": new}, "other": {}}
                some = [dict(self.files["4"], id=k, **lines[k]) for k in order]
                with self.subTest(kind=kind, first=first, order=order):
                    # Elsewhere than in `beside_on` the order of the lines decides, as for every file.
                    wanted = {"new"} if kind == "Linux" and new == [mac] and order[0] == "new" else takes
                    self.assertEqual(wanted, run.first_of_each(some, "another", kind, "gpu", RID))
        self.assertEqual({"new"}, run.first_of_each([dict(self.files["4"], id="new", beside_on=[mac])], "another", "Mac", "gpu", RID))
        phone_only = dict(self.files["4"], id="new", beside_on=[{"machine": "*"}], made_for=[{"machine": "kind:Mac", "processor": "gpu"}])
        self.assertEqual({"old"}, run.first_of_each([dict(self.files["4"], id="old"), phone_only], "another", "Mac", "cpu", RID))
        # A word for one program on one machine leaves the file the first one everywhere else on the processor that it was made for.
        made = dict(self.files["4"], id="for gpus", made_for=[{"processor": "gpu"}])
        for words, kind, takes in (([{"machine": "lap", "runtime": RID}], "Android", "for gpus"), ([{"machine": "lap", "runtime": RID}], "Mac", "for gpus"),
                                   ([{"machine": "*"}], "Android", "for gpus"), ([{"machine": "kind:Mac"}], "Android", "any"), ([], "Android", "for gpus")):
            for some in itertools.permutations([dict(self.files["4"], id="any"), dict(made, first_on=words)]):
                with self.subTest(words=words, kind=kind, order=[f["id"] for f in some]):
                    self.assertEqual({takes}, run.first_of_each(some, "another", kind, "gpu", RID))
                    self.assertEqual({"any"}, run.first_of_each(some, "another", kind, "cpu", RID))
        # A run of every processor takes for each one what goes first there, and so does the command for an engine that another program measures.
        self.book["files"] = {k: dict(self.files["4"], id=k, **({"first_on": made_for[k]} if k in made_for else {})) for k in ("8 bit", "for cpus")}
        self.engine["programs"] = {self.platform: dict(program=str(ENGINE))}
        wanted = {("8 bit", "gpu"), ("for cpus", "cpu")}
        self.call("--plan-only")
        self.assertEqual(wanted, {(r["asked"]["file"], r["asked"]["processor"]) for r in json.loads(self.out)["rows"]})
        # Here the files have names of their own, since that command names a file by the end of its place.
        for k, f in self.book["files"].items():
            f["from"] = "hf:example/example-2b/" + k.replace(" ", "-")
        self.engine["runner"] = "matrix"
        said = self.call("--runtime", RID, code=2)
        self.assertEqual({("8-bit", "gpu"), ("for-cpus", "cpu")}, {(m[2], m[1]) for m in re.finditer(r"measured by ./bench matrix .* backend=(\S+) file=(\S+)", said)}, said)
        # Such an entry may have no words for its processors. The names that the engine has in that program's records tell them, and how the command names them.
        del self.engine["processors"], self.book["files"]["for cpus"]["first_on"]
        self.engine["also"] = {RID: "gpu", RID + "-ane": "npu"}
        for processor, word in (("gpu", ""), ("npu", "backend=ane ")):
            self.assertRegex(self.call("--runtime", RID, "--processor", processor, code=2), rf"measured by ./bench matrix \S+ {RID} example/example-2b \S+ {word}file=8-bit")
        self.assertIn("There is no processor 'cpu'.", self.call("--runtime", RID, "--processor", "cpu", code=2))

    def test_a_file_made_for_one_processor(self):
        """Its page names it for the GPU: a run that names no file takes it there alone, and says so where nothing else of its width is left."""
        self.book["processors"] = {k: dict(id=k, label=k.upper()) for k in ("cpu", "gpu")}
        self.files["4"].update(made_for=[{"processor": "gpu"}], first_on=[{"machine": "*"}])
        why = "4 is not measured on the CPU: its page names it for the GPU. Run it there with --file 4."
        def takes(processor, *args):
            self.call("--processor", processor, "--plan-only", *args)
            return sorted(r["asked"]["file"] for r in json.loads(self.out)["rows"]), why in self.err
        self.assertEqual((["8"], True), takes("cpu"))
        self.assertEqual((["4", "8"], False), takes("gpu"))
        for args, files in ((("--file", "4"), ["4"]), (("--all-files",), ["4", "8"])):
            self.assertEqual((files, False), takes("cpu", *args))
        self.files["old 4"] = dict(self.files["4"], id="old 4")
        self.assertEqual((["8"], True), takes("cpu"))
        self.assertEqual(1, self.err.count("its page names it"), self.err)       # one sentence for a width
        self.files["4b"] = {k: v for k, v in dict(self.files["4"], id="4b").items() if k not in ("made_for", "first_on")}
        self.assertEqual((["4b", "8"], False), takes("cpu"))
        for k in ("4b", "8", "old 4"):
            del self.files[k]
        self.assertIn(why, self.call("--processor", "cpu", "--plan-only", code=2))

    def test_try_compatible_copies(self):
        self.files["8"]["made_for"] = [{"processor": "gpu"}]
        self.files["4"]["made_for"] = [{"runtime": RID}]
        self.files["copy"] = dict(self.files["4"], id="copy")
        self.files["4"]["from"] = "hf:example/model/missing"
        a = run.preview(trial=RID, processor=["cpu"])
        _, doc = run.make_plan(a, FACTS, self.platform, self.book)
        self.assertEqual(["copy"], [r["asked"]["file"] for r in doc["rows"]])
        for key in ("4", "copy"):
            del self.files[key]
        with self.assertRaisesRegex(run.SelectionError, "no file"):
            run.make_plan(a, FACTS, self.platform, self.book)

    def test_a_named_file_is_tried(self):
        """Its owner can try a file on a processor that its line does not name."""
        self.files["4"].update(made_for=[{"processor":"gpu"}])
        self.assertNotIn("made for", self.call("--try", RID, "--file", "4", "--processor", "cpu"))
        self.call("--try", RID, "--file", "4", "8", "--fact", "bits=4", "--plan-only")
        self.assertEqual("4", json.loads(self.out)["rows"][0]["asked"]["file"])

    def test_a_file_made_for_another_program(self):
        self.book["runtimes"]["two"] = dict(self.engine, id="two", label="Second")
        self.files["8"].update(made_for=[dict(processor="gpu", runtime="two")], first_on=[dict(processor="gpu")])
        args = "--runtime", RID, "--processor", "gpu", "--plan-only"
        def files():
            self.call(*args)
            return sorted(r["asked"]["file"] for r in json.loads(self.out)["rows"])
        self.assertEqual(["4"], files())
        self.assertIn("8 is not measured on the gpu: its page names it for Second.", self.err)
        self.files["8"]["first_on"] = [dict(runtime=[RID])]
        self.assertEqual(["4", "8"], files())
        self.files.pop("4")
        del self.files["8"]["first_on"]
        for switches in (args, ("--try", RID, "--processor", "gpu")):
            self.assertIn(RID + ": no file", self.call(*switches, code=2))

    def test_fact_of_a_file_chooses(self):
        """--fact bits=8 is a choice among the files, so the line that a table shows for one of its numbers runs as it stands."""
        def chosen(*args):
            self.call("--processor", "cpu", "--launches", "1", "--plan-only", *args)
            return [r["asked"]["file"] for r in json.loads(self.out)["rows"]]
        self.assertEqual(["4", "8"], sorted(chosen()))
        self.files["other"] = dict(self.files["4"], id="other", model="other-2b")
        self.files["third"] = dict(self.files["4"], id="third", model="third-2b")
        self.book["models"] = {k: dict(id=k, label=k) for k in ("example-2b", "other-2b", "third-2b")}
        self.assertEqual(["4", "8", "other"], sorted(chosen("--model", "example-2b", "other-2b")))
        del self.files["other"], self.files["third"]
        for bits in ("4", "8"):
            self.assertEqual([bits], chosen("--fact", "bits=" + bits, "reply=first"))
        self.call("--processor", "cpu", "--fact", "bits=2", code=2)
        self.assertIn("example-engine: no file with bits=2. Try python3 next/add.py list files", self.err)
        self.single("--fact", "bits=8", code=2)
        self.assertIn("bits is 4 in this file. Remove --fact bits=8", self.err)
        self.single("--fact", "reply=later", code=2)
        self.assertIn("here example-engine gives the reply 'first'. Remove --fact reply=later", self.err)

    def test_tasks_of_other_programs(self):
        """The lists also hold tasks that no text question makes: so many tokens in and out, speech, a long chat. They do not stop the others."""
        chat = next(iter(self.book["tasks"].values()))
        self.book["tasks"] = {"native": dict(id="native", label="1,024 tokens in", prompt=None, tokens=256, family="native", version=None),
                              "speech": dict(chat, id="speech", tokens=None, family="asr"), "talk": dict(chat, id="talk", family="endurance"),
                              chat["id"]: dict(chat, version=None)}
        self.single()
        record, = self.records()
        self.assertEqual((chat["id"], "original", "original"), (record["task"], record["prompt"], record["way"]["prompt version"]))
        for key in ("native", "speech", "talk"):
            self.assertEqual(1, self.err.count(f"{key} is not measured here"))
        for key, why in dict(native="it has no prompt file", speech="it is of the family asr", talk="it is of the family endurance").items():
            self.single("--task", key, code=2)
            self.assertIn(f"{key} is not measured here, {why}. Try --task {chat['id']}", self.err)

    def test_no_reply_is_null(self):
        """An engine that shows no reply leaves none in the record, and its launch counts."""
        del self.engine["reads"]["reply"]
        self.single()
        record, = self.records()
        self.assertEqual((None, None), (record["reply"], record["broken"]))

    def test_no_home_in_events(self):
        """Why a launch was left out can name a file of this computer. The home folder and the login stay out of it."""
        home = Path.home()
        with patch.object(run, "launch", side_effect=ValueError(f"{home / 'lists/files.jsonl'}:3: gone. Check it.")):
            self.single(code=1)
        event, = [e for e in self.events() if e["what"] == "left-out"]
        self.assertEqual("~/lists/files.jsonl:3: gone. Check it.", event["why"].replace("\\", "/"))

    def test_what_a_program_prints_names_no_folder(self):
        """A file that was given as a path stands by its name alone in every file of the set, also in what the program printed."""
        folder = self.root / "a customer's name"
        folder.mkdir()
        path = folder / "weights of 4"
        path.write_bytes(self.models["4"].read_bytes())
        self.files["4"]["from"] = str(path)
        with patch.object(places.Here, "start", side_effect=[output(extra=f"loaded {path}\n"), ValueError(f"{path} broke")]):
            self.call("--file", "4", "--processor", "cpu", "--launches", "2", code=1)
        self.assertIn("loaded weights of 4\n", (self.folder() / "0001.err.txt").read_text(encoding="utf-8"))
        self.assertEqual(["runtimes.jsonl:7: weights of 4 broke. Try --try " + RID], [e["why"] for e in self.events() if e["what"] == "left-out"])
        for path in self.folder().iterdir():
            self.assertNotIn("customer", path.read_text(encoding="utf-8"), path.name)

    def test_retry_message(self):
        self.results = self.root / "my results"
        with patch.object(places.Here, "start", side_effect=[output(), KeyboardInterrupt()]):
            self.call("--file", "4", "--processor", "cpu", "--launches", "3", code=130)
        def shown(path):        # as a person in this folder would type it
            return path.relative_to(Path.cwd()) if Path.cwd() in path.parents else path
        program = shown(Path(run.__file__).resolve()).as_posix()
        self.assertIn(f"Stopped. 1 of 3 launches are in {shown(self.folder())}. Measure what is owed: ", self.err)
        command = self.err.split("Measure what is owed: ")[1].strip()
        self.assertEqual(shlex.split(command), ["python3", program, "--again", str(shown(self.folder()))])
        with patch.object(places.Here, "start", return_value=output(reply="")):
            self.single(code=1)
        self.assertIn("1 of 1  example-engine  4  cpu  The reply is empty.", self.err)
        self.assertIn(f"Measure what is owed: python3 {program} --again", self.err)

    def test_help(self):
        with contextlib.redirect_stdout(io.StringIO()) as out, self.assertRaises(SystemExit):
            run.main(["--help"])
        text = " ".join(out.getvalue().split())
        for words in ("--wait MINUTES", "minutes (default: 5", "--limit SECONDS", "file and task sizes",
                      "--again FOLDER", "owed groups in full", "--into FOLDER", "mine/results",
                      "--plan FILE", "saved plan JSON", "Example: python3 next/run.py"):
            self.assertIn(words, text)

    def test_external_prompt(self):
        self.book["tasks"]["chat"]["prompt"] = str(self.prompt)
        with patch.object(run, "ROOT", self.root / "repo"):
            self.assertIn("chat", json.loads(self.single("--plan-only"))["lines"]["tasks"])
            self.prompt.unlink()
            self.assertIn(f"tasks.jsonl:7: missing prompt at {self.prompt}", self.single(code=2))

    def test_folder_of_a_question(self):
        """The folder of a question can name a person. No file of a set says it, whether the lists give the path whole or from here."""
        folder = self.root / "A Person's Things"
        folder.mkdir()
        (folder / "question.txt").write_text("How many?", encoding="utf-8")
        for given in ("A Person's Things/question.txt", str(folder / "question.txt")):
            with self.subTest(given):
                self.book["tasks"]["chat"]["prompt"] = given
                with patch.object(places.Here, "start", side_effect=KeyboardInterrupt):
                    self.single("--name", "one" if given.startswith("A") else "two", code=130)
                task = load(self.folder() / "plan.json")["lines"]["tasks"]["chat"]
                self.assertEqual(("question.txt", "How many?"), (task["prompt"], task["text"]))
                for path in self.folder().iterdir():
                    self.assertNotIn("A Person", path.read_text(encoding="utf-8"), path.name)
                with patch.object(places.Here, "start", return_value=output()) as start:
                    self.call("--again", str(self.folder()))
                start.assert_called_once()

    def test_filters(self):
        self.book["models"] = {"example-2b": {}, "example-4b": {}}
        for option, name in (("task", "chat"), ("model", "example-2b"), ("file", "4"), ("runtime", RID), ("processor", "cpu")):
            message = self.call("--" + option, name + "s", "--plan-only", code=2)
            self.assertIn(f"There is no {option} '{name}s'. The lists have: {name}", message)
            self.assertIn("Add one: python3 next/add.py", message)
        self.book["tasks"].update({f"q{i}": dict(id=f"q{i}") for i in range(10)})
        message = self.call("--task", "chat2", code=2)
        self.assertIn("Add one: python3 next/add.py task chat2 --prompt FILE", message)
        self.assertEqual(8, len(message.split("have: ")[1].split(". Add")[0].split(", ")))
        self.assertIn("4 belongs to example-2b", self.single("--task", "chat", "--model", "example-4b", code=2))
        self.files["4"]["kind"] = "other"
        self.engine["programs"] = {"windows-arm64": dict(program="tool.exe")}
        self.assertIn("example-engine reads example, and 4 is other", self.single("--task", "chat", code=2))

    def test_columns(self):
        self.book["facts"].update(bits=dict(apart=True, words="{value} bit"),
                                   reply=dict(apart=True, words="{value} reply", usual="later"),
                                   cache=dict(apart=True, words="cache {value}", usual="usual"))
        label = "4 bit, first reply"
        self.book["columns"] = dict(first=dict(id="first", label=label, when=dict(bits="4", reply="first")))
        self.assertIn("column: " + label + "\n", self.single("--dry-run"))
        message = ('column: 4 bit, first reply, cache 8bit. No list has it, so it is compared with nothing. '
                   'Give it a line: python3 next/add.py column "4 bit, first reply, cache 8bit" '
                   '--fact bits=4 --fact reply=first --fact cache=8bit')
        args = ["--file", "4", "--processor", "cpu", "--fact", "cache=8bit"]
        self.call(*args, "--dry-run")
        self.assertEqual(self.out.splitlines()[-1], message)
        self.assertEqual(self.out.count("column:"), 1)
        with patch.object(places.Here, "start", return_value=output()):
            self.call(*args, "--release", "a", "b")
        self.assertEqual(self.err.count(message), 1)
        self.assertNotIn("column:", self.out)

    def test_unknown_width(self):
        self.files["4"]["facts"].clear()
        self.call("--processor", "cpu", "--plan-only")
        self.assertEqual(list(json.loads(self.out)["lines"]["files"]), ["8"])
        self.assertIn("1 of 2 files", self.err)
        self.call("--processor", "cpu", "--all-files", "--plan-only")
        self.assertEqual(list(json.loads(self.out)["lines"]["files"]), ["4", "8"])
        self.assertIn("nobody has told the bits of 4.", self.err)
        self.assertIn("4", json.loads(self.single("--plan-only"))["lines"]["files"])
        self.files["8"]["facts"].clear()
        self.call("--processor", "cpu", "--plan-only")
        self.assertEqual(list(json.loads(self.out)["lines"]["files"]), ["4"])

    def test_plan_and_summary(self):
        snapshots, calls = [], []
        self.files["8"]["facts"]["bits"] = "4"

        def start(*args):
            snapshots.append((self.folder() / "plan.json").read_bytes())
            self.assertTrue(self.events())
            calls.append((get.call_count, self.events()[-1]["what"]))
            return output([10, 50, 30, 100, 20, 70][len(calls)-1])

        with patch.object(places.Here, "start", side_effect=start), patch.object(fetch, "fetch", wraps=fetch.fetch) as get:
            text = self.call("--processor", "cpu", "--name", "two", "files", "--all-files")
        self.assertEqual(calls, [(2, "began")] * 6)
        self.assertEqual(snapshots, [(self.folder() / "plan.json").read_bytes()] * 6)
        doc = json.loads(snapshots[0])
        self.assertEqual((doc["form"], doc["sitting"], doc["base"]), (2, self.folder().name, []))
        self.assertTrue(doc["sitting"].endswith("-two-files"))
        self.assertFalse({"cells", "launches", "status", "releases"}.intersection(doc))
        self.assertTrue({"runtimes", "files", "tasks", "machine", "facts"} <= doc["lines"].keys())
        first, second = doc["rows"]
        self.assertEqual(first["group"], second["group"])
        self.assertEqual(first["wants"], dict(numbers=["decode_tps"], answer=True))
        self.assertEqual(first["asked"], dict(runtime=RID, release=None, file="4", file_mark=mark(self.models["4"]),
                         prompt_mark=mark(self.prompt), tokens=32, program_mark=releases.mark(ENGINE, ENGINE.parent, True),
                         model="example-2b", task="chat", processor="cpu", settings={},
                         conditions=dict(bits="4", draft=False, reply="first", context="usual")))
        self.assertEqual(first["launches"], [dict(id=f"r1.{i}", at=n, passes=1) for i, n in enumerate((1, 4, 5), 1)])
        ids = ["r1.1", "r2.1", "r2.2", "r1.2", "r1.3", "r2.3"]
        self.assertEqual([r["launch"] for r in self.records()], ids)
        events = self.events()
        self.assertEqual([e["what"] for e in events], ["began", "ended"] * 6 + ["closed"])
        self.assertEqual(events[-1]["how"], "done")
        self.assertEqual([e["launch"] for e in events[1::2]], ids)
        self.assertEqual(events[1]["records"], ["0001.json"])
        self.assertEqual(events[1]["exit"], 0)
        self.assertTrue(all(e["at"] for e in events))
        self.assertRegex(text, r"(?m)^example-engine - 4 cpu \S+: 20 tokens/s, 3 of 3 replies good$")
        self.assertRegex(text, r"(?m)^example-engine - 8 cpu \S+: 50 tokens/s, 3 of 3 replies good$")
        self.assertTrue(text.endswith(f"\nMake the table: python3 next/make.py {run.add.join(['--records', self.results.as_posix(), '--out', 'mine/page'])}\n"), text[-300:])

    def catalog(self, tag, *names):
        return patch.object(releases, "catalog", return_value={tag: (releases.describe(tag), [(n, "", None, 1000) for n in names])})

    def test_section_five_record(self):
        self.engine.update(releases="github:example/example-engine", run=["{program}", "{prompt}", "{threads}"], fixed=dict(sampler="greedy"),
                           processors=dict(cpu=dict(add=[], proof="reply eval")))
        self.engine["programs"][self.platform] = dict(program="example", archive=["example-{release}.zip", "libraries.zip"])
        self.files["4"].update({"from": "hf:example/model/folder/model 4", "bytes": 2**21, "revision": "abc", "make_up": "4 bit 1.00"})
        self.book["machines"] = dict(desk=dict(id="desk", threads=4, before=["prefix"]))
        program = self.root / "example"
        program.write_bytes(b"example")
        tags = [releases.describe("v3", early=True), releases.describe("v2.1", "2026-12-20")]
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(run, "now", return_value=STAMP))
            stack.enter_context(patch.object(fetch, "fetch", return_value=dict(file=self.models["4"])))
            stack.enter_context(patch.object(releases, "known", return_value=tags))
            stack.enter_context(self.catalog("v2.1", "example-v2.1.zip", "libraries.zip"))
            get = stack.enter_context(patch.object(releases, "fetch", return_value=self.root))
            stack.enter_context(patch.object(releases, "program_of", return_value=program))
            stack.enter_context(patch.object(places.Here, "start", return_value=output()))
            text = self.single("--name", "example")
        get.assert_called_once_with(self.engine, "v2.1", self.platform)
        self.assertIn("To fetch: 3 files, 0.00209915 GB", text)
        self.assertEqual(load(self.folder() / "plan.json")["rows"][0]["asked"]["release"], "v2.1")
        record, = self.records()
        self.maxDiff = None
        self.assertEqual(record, dict(
            form=1, id="2026-12-29-example/0001", set="2026-12-29-example", launch="r1.1", start=STAMP,
            machine="desk", maker_name=FACTS["machine"], unit="0123456789", system="Example system",
            kind=run.KINDS[self.platform.split("-")[0]], chip=None, processor="cpu", asked_processor="cpu", asked_tokens=32, asked_replies=1,
            model="example-2b", task="chat", prompt="original", prompt_mark=mark(self.prompt), runtime=RID, program="example",
            program_mark=releases.mark(program, self.root), builds=[releases.mark(program, self.root)], program_from="release",
            release="v2.1", order=[2, 1], release_day="2026-12-20",
            way={"runner": "next/run.py", "program": "example", "release file": "example-{release}.zip + libraries.zip", "prompt version": "original",
                 "sampler": "greedy", "system": "Example system"},
            file=dict(id="4", mark=mark(self.models["4"]), name="model 4", repository="example/model", revision="abc",
                      path="folder/model 4", bytes=2**21, public=True, bits="4 bit 1.00"), draft=None,
            conditions=dict(bits="4", draft=False, context="usual", reply="first"),
            asked_context=None, context=None, settings=dict(sampler="greedy", threads=4),
            passes=[dict(n=1, role="first", counts=True, prompt_tokens=19, reply_tokens=128,
                         values=dict(decode_tps=dict(v=41.2, how="timed"), start_to_reply_ms=dict(v=1000, how="timed"),
                                     start_to_end_ms=dict(v=4000, how="timed")))],
            broken=None, notes=[], purpose="cell", state=dict(before={}, after={}),
            command=["prefix", "example", TEXT, "4"], exit=0, reply=GOOD))      # it lies beside the question, whose folder is named nowhere

    def test_what_others_used_of_the_gpu(self):
        """It stands in the record of each launch beside the two looks at the machine, and only where the system says it."""
        looks = [(0, {"1": 1}), (4, {"1": 1.1}), (10, {"1": 2}), (14, {"1": 2}), (20, {"1": 2}), (24, {})]
        with patch.object(places, "gpu_users", side_effect=looks), patch.object(places, "busy_beside", return_value=.5), patch.object(places.os, "cpu_count", return_value=4):
            self.call("--file", "4", "--processor", "cpu", "--launches", "3")
        there = dict(before={}, after={}, during=dict(busy=.5), machine_threads=4)      # what others used of the processor does too
        self.assertEqual([dict(there, gpu_others=2.5), dict(there, gpu_others=0), there], [r["state"] for r in self.records()])

    def test_the_clock_of_the_processor(self):
        with patch.object(places, "clocks", lambda cpus: places.nullcontext([1200] * 3 + [2600] * 9)), patch.object(places, "busy_beside", return_value=None):
            self.call("--file", "4", "--processor", "cpu", "--launches", "1")
        self.assertEqual([dict(clock_mhz=dict(low=1200, middle=2600, high=2600, steady=.865))], [r["state"].get("during") for r in self.records()])

    def test_dry_machine(self):
        self.book["machines"] = {"other": dict(id="other", launches=2, before=["prefix"], threads=3)}
        self.engine["run"] = ["{program}", "{prompt}", "{threads}"]
        with patch.object(places.Here, "start") as start, patch.object(fetch, "fetch") as get:
            out = self.call("--file", "4", "--machine", "other", "--dry-run", "--fact", "threads=6")
        start.assert_not_called()
        get.assert_not_called()
        cpu = ["prefix", str(ENGINE), TEXT, "6"]
        gpu = cpu + ["--gpu"]
        self.assertEqual([json.loads(s) for s in out.splitlines() if s.startswith("[")], [cpu, cpu, gpu, gpu])
        self.assertFalse(self.results.exists())

    def test_default_trial_prompt(self):
        del self.book["tasks"]
        prompt = self.root / "prompts" / "text" / "short-chat.txt"
        prompt.parent.mkdir(parents=True)
        prompt.write_bytes(TEXT.encode())
        self.engine["run"] += ["{prompt}"]
        with patch.object(places.Here, "start", return_value=output()) as start:
            self.call("--try", RID)
        self.assertIn(TEXT, start.call_args.args[0])

    def test_no_prompt(self):
        del self.book["tasks"]["chat"]["prompt"]
        text = self.single(code=2)
        self.assertIn("tasks.jsonl:7: chat is not measured here, it has no prompt file", text)
        self.assertFalse(self.results.exists())

    def test_real_lists(self):
        folder = self.root / "lists"
        folder.mkdir()
        entries = dict(models=dict(id="example-2b", label="Example 2B"), runtimes=dict(self.engine, label="Example"),
                       facts=dict(id="bits", label="Bits", apart=True), files=self.files["4"],
                       tasks=dict(self.book["tasks"]["chat"], label="Chat"))
        for key, entry in entries.items():
            (folder / (key + ".jsonl")).write_text(json.dumps(entry) + "\n", encoding="utf-8")
        with patch.object(read_lists, "read", side_effect=lambda: self.read_folder(folder)):
            with patch.object(places.Here, "start", return_value=output()):
                self.single()
        self.assertEqual(self.records()[0]["conditions"]["bits"], "4")

    def test_a_set_names_no_place(self):
        """A set is published whole. Where a line of the lists stands is told from the lists' folder, in every file of the set."""
        folder = self.root / "my lists"
        folder.mkdir()
        entries = dict(models=dict(id="example-2b", label="Example 2B"), runtimes=self.engine, files=self.files["4"],
                       tasks=dict(self.book["tasks"]["chat"], id="own-chat", label="Chat"))
        for key, entry in entries.items():
            (folder / (key + ".jsonl")).write_text(json.dumps(entry) + "\n", encoding="utf-8")
        gone = ValueError(f"{folder / 'files.jsonl'}:1: gone since {folder / 'files.jsonl'} was read. Check it.")
        with patch.dict(os.environ, BENCH_MINE=str(folder)), patch.object(read_lists, "read", side_effect=self.read_folder):
            with patch.object(places.Here, "start", side_effect=[output(), gone]):
                self.call("--runtime", RID, "--task", "own-chat", "--processor", "cpu", "--launches", "2", code=1)
            shipped = Path(read_lists.__file__).parent / "lists"
            here = dict(shipped=shipped, own=folder, home=Path.home(), checkout=Path(places.__file__).resolve().parents[1], cache=os.environ.get("BENCH_CACHE", Path.home() / ".cache/edge-llm-bench"))
            for row in table("places"):
                with self.subTest(row["kind"]):
                    given, *paths = (text.replace("/", os.sep).format(**here) for text in (row["given"], *row.get("paths", ())))
                    self.assertEqual(row["wanted"], places.no_places(given, paths).replace(os.sep, "/"))
        lines = load(self.folder() / "plan.json")["lines"]
        self.assertEqual(({"4": "mine/lists/files.jsonl:1"}, {RID: "mine/lists/runtimes.jsonl:1"}), (lines["files_at"], lines["runtimes_at"]))
        why, = [e["why"] for e in self.events() if e["what"] == "left-out"]
        self.assertEqual("mine/lists/files.jsonl:1: gone since mine/lists/files.jsonl was read. Check it.", why)
        for path in self.folder().iterdir():
            text = path.read_text(encoding="utf-8")
            for place in (folder, Path(read_lists.__file__).parent / "lists"):
                self.assertNotIn(json.dumps(str(place))[1:-1], text, path.name)

    def test_plan_streams(self):
        folder = self.root / "lists"
        folder.mkdir()
        (folder / "machines.jsonl").write_text('{"id":"desk","label":"Desk","threds":4}', encoding="utf-8")
        self.book.notes = self.read_folder(folder).notes
        self.book["runtimes"]["other"] = dict(self.engine, id="other", programs={"windows-arm64": dict(program="C:\\\\tool.exe")})
        with patch.dict(os.environ, BENCH_MINE=str(folder)):
            self.single("--plan-only")
        self.assertEqual(json.loads(self.out)["machine"], "desk")
        message = "machines.jsonl:1: machines has no field 'threds'. It is kept. Did you mean 'threads'?"
        self.assertEqual(self.err.count(message), 1)
        self.assertIn("other: no program for ", self.err)

    def test_broken_list(self):
        self.read.side_effect = read_lists.BrokenList("runtimes.jsonl:6 column 3 has invalid JSON. Use a JSON object.")
        self.assertEqual(self.single(code=2), str(self.read.side_effect) + "\n")
        self.assertFalse(self.results.exists())

    def test_settings(self):
        self.assertIn("run.py:1: invalid fact cache. Try --fact name=value", self.single("--fact", "cache", code=2))
        text = self.single("--fact", "unknown=8", code=2)
        self.assertIn("runtimes.jsonl:7: example-engine has no setting for unknown. Remove --fact unknown=8", text)
        text = self.single("--fact", "bits=8", code=2)
        self.assertIn("bits is 4 in this file. Remove --fact bits=8", text)
        self.assertFalse(self.results.exists())
        self.files["4"]["with"] = dict(draft=str(self.models["8"]))
        self.files["4"]["facts"]["draft"] = "8"
        self.engine.update(warm_up=True)
        self.single("--fact", "cache=8bit", "context=usual")
        r, = self.records()
        self.assertEqual((r["program_from"], r["way"]["release file"]), ("path", "a path"))
        self.assertRegex(r["release_day"], "^20")
        self.assertIsNotNone(r["draft"])
        self.assertEqual(r["draft"]["mark"], mark(self.models["8"]))
        self.assertEqual(r["conditions"], dict(bits="4", draft=True, context="usual", cache="8bit", reply="after start-up"))
        self.assertEqual(r["passes"][0]["role"], "after start-up")
        self.assertEqual(r["draft"]["mode"], "on")
        self.assertEqual(r["passes"][0]["prompt_tokens"], 2)
        self.assertIn("--draft", r["command"])
        self.assertIn("8bit", r["command"])
        self.assertIn(NO_PROOF, r["notes"])
        self.assertIn(b"timings", (self.folder() / "0001.err.txt").read_bytes())

    def test_processor_proof(self):
        self.engine["processors"]["gpu"]["proof"] = "missing proof"
        text = self.call("--processor", "gpu", "--file", "4", "--launches", "1", code=1)
        record, = self.records()
        self.assertIn("--gpu", record["command"])
        self.assertEqual(record["broken"], "Asked for gpu; the program does not say that it ran there.")
        self.assertEqual((record["passes"][0]["counts"], record["passes"][0]["why"]), (False, record["broken"]))
        self.assertIn(record["broken"], text)
        self.assertEqual(record["asked_processor"], "gpu")
        self.assertIsNone(record["processor"])
        self.assertGreater(record["passes"][0]["values"]["decode_tps"]["v"], 0)

    def test_again(self):
        self.engine["run"] += ["{prompt}"]
        with patch.object(places.Here, "start", side_effect=[output(), KeyboardInterrupt()]):
            self.call("--processor", "cpu", "--launches", "2", "--name", "week", code=130)
        old = self.folder()
        before = {p.name: p.read_bytes() for p in old.iterdir()}
        self.assertEqual(len(self.records()), 1)
        self.assertEqual([e["what"] for e in self.events()], ["began", "ended", "began", "closed"])
        self.assertEqual(self.events()[-1]["how"], "stopped")
        # The plan holds everything but the places of this computer: those are in the lists, whatever else these say now.
        kept = dict(files=self.book["files"], runtimes={RID: dict(self.engine, run=["{program}", "other"], label="Other")})
        self.book.clear()
        self.book.update(kept)
        self.prompt.unlink()

        def resume(argv, env, folder, limit):
            self.assertEqual(argv[-1], TEXT)
            self.assertEqual(Path(argv[argv.index("-f")+1]).read_bytes(), TEXT.encode())
            return output()

        with patch.object(places.Here, "start", side_effect=resume) as start:
            self.call("--again", str(old))
        self.assertEqual({p.name: p.read_bytes() for p in old.iterdir()}, before)
        self.assertNotEqual(self.folder(), old)
        self.assertRegex(self.folder().name, r"^\d{4}-\d\d-\d\d-week-\d{6}")
        self.assertEqual(start.call_count, 4)       # what belongs together is measured together
        self.assertEqual([r["launch"] for r in self.records()], ["r1.1", "r1.2", "r2.1", "r2.2"])
        self.assertEqual({r["set"] for r in self.records()}, {self.folder().name})
        with patch.object(places.Here, "start") as start:
            self.assertIn("nothing owed", self.call("--again", str(old)))
        start.assert_not_called()
        self.assertEqual(len(list(self.results.iterdir())), 2)

    def test_again_beside_other_plans(self):
        """Plans of other programs beside a set are none of its sets. A set of this program without a time is named."""
        with patch.object(places.Here, "start", side_effect=KeyboardInterrupt):
            self.single("--name", "week", code=130)
        old = self.folder()
        for n, text in enumerate(('{"rows": []}', "[1]", "not JSON", '{"form": 2}')):
            (self.results / f"garden {n}").mkdir()
            (self.results / f"garden {n}/plan.json").write_text(text, encoding="utf-8")
        with patch.object(places.Here, "start", return_value=output()) as start:
            self.call("--again", str(old))
        start.assert_called_once()
        broken = self.results / "garden 0/plan.json"
        for made in ('', ', "made": "soon"', ', "made": "2026-12-01"'):
            broken.write_text('{"form": 2, "sitting": "garden 0"' + made + "}", encoding="utf-8")
            self.assertRegex(self.call("--again", str(old), code=2), r"garden 0.plan\.json:1: made is ")

    def test_again_writes_into_no_link(self):
        with patch.object(places.Here, "start", side_effect=KeyboardInterrupt):
            self.single(code=130)
        log, journal = self.folder() / "events.jsonl", self.root / "journal"
        first = log.read_text(encoding="utf-8").splitlines()[0]
        journal.write_text(first, encoding="utf-8")
        log.unlink()
        try:
            log.symlink_to(journal)
        except OSError:
            self.skipTest("Links unavailable")
        self.assertIn("events.jsonl:1: this is no file of the set", self.call("--again", str(self.folder()), code=2))
        self.assertEqual(first, journal.read_text(encoding="utf-8"))

    def test_a_sign_of_life(self):
        """A launch can take many minutes, and a silent one looks like one that hangs."""
        self.single()
        self.assertNotIn("still running", self.err)
        twice = threading.Event()
        messages = []
        say = run.say

        def report(message):
            say(message)
            if "still running" in message:
                messages.append(message)
                if len(messages) == 2:
                    twice.set()

        def start(place, *args, **more):
            self.assertTrue(twice.wait(30), "the second progress line never came")
            return output()

        with patch.object(run, "MINUTE", .1), patch.object(run, "say", report), patch.object(places.Here, "start", start):
            self.single()
        self.assertGreater(self.err.count("still running"), 1)
        self.assertLess(self.err.index("started, at most"), self.err.index("still running"))
        self.assertLess(self.err.rindex("still running"), self.err.rindex("tokens/s"))

    def test_again_after_a_broken_launch(self):
        os.environ["STANDIN_TROUBLE"] = "crash@1"
        text = self.single(code=1)
        self.assertRegex(text, r"(?m)^example-engine - 4 cpu chat: no speed, 0 of 1 replies good: The program exited with code 139\.$")
        old, (record,) = self.folder(), self.records()
        self.assertEqual(record["broken"], "The program exited with code 139.")
        self.assertIn(record["broken"], text)
        self.assertEqual(self.events()[1]["how"], "broken")
        with patch.object(places.Here, "start", return_value=output()) as start:
            self.call("--again", str(old))
        start.assert_called_once()
        self.assertIsNone(self.records()[0]["broken"])
        self.assertEqual(load(old / "0001.json"), record)

    def test_again_after_a_kill(self):
        with patch.object(places.Here, "start", side_effect=KeyboardInterrupt):
            self.single(code=130)
        old = self.folder()
        events = (old / "events.jsonl").read_text(encoding="utf-8").splitlines()
        (old / "events.jsonl").write_text(events[0] + "\n", encoding="utf-8")
        with patch.object(places.Here, "start", return_value=output()):
            self.call("--again", str(old))
        self.assertEqual([e.get("how") for e in told(old)], [None, "abandoned"])

    def test_machine_by_another_name(self):
        self.book["machines"] = dict(desk=dict(id="desk", also=[FACTS["machine"]], launches=2))
        doc = json.loads(self.call("--file", "4", "--processor", "cpu", "--plan-only"))
        self.assertEqual((doc["machine"], len(doc["rows"][0]["launches"])), ("desk", 2))

    def test_choices_make_no_condition(self):
        self.book["facts"].update(threads=dict(id="threads", apart=False), draft_most=dict(id="draft_most", apart=False))
        self.engine["settings"].update(threads=["--threads", "{value}"], draft_most=["--most", "{value}"])
        self.files["4"]["with"] = dict(draft=str(self.models["8"]))
        with patch.object(places.Here, "start", return_value=output()):
            self.single("--fact", "threads=2", "draft_most=5")
        r, = self.records()
        self.assertEqual(r["conditions"], dict(bits="4", draft=True, context="usual", reply="first"))
        self.assertEqual((r["settings"], r["draft"]["most"], r["draft"]["mode"]), (dict(threads=2), 5, "on"))
        self.assertIn("--most", r["command"])

    def test_first_file_of_each_form(self):
        self.files["later"] = dict(self.files["4"], id="later")
        self.files["gone"] = dict(self.files["4"], id="gone", facts=dict(bits="2"), **{"from": "nowhere/gone"})
        self.files["pair"] = dict(self.files["4"], id="pair", **{"with": dict(draft=str(self.models["8"]))})
        def chosen(*args):
            return [r["asked"]["file"] for r in json.loads(self.call("--processor", "cpu", "--plan-only", *args).splitlines()[-1])["rows"]]
        self.assertEqual(chosen(), ["4", "8", "pair"])
        self.assertEqual(chosen("--all-files"), ["4", "8", "later", "gone", "pair"])
        self.assertEqual(chosen("--file", "later"), ["later"])
        said = self.call("--processor", "cpu", "--plan-only")
        self.assertIn("3 of 5 files", said)
        self.assertIn("gone is not measured: nowhere/gone is not there", said)
        self.assertEqual(1, said.count("is not there"))

    def test_places_in_a_plan_and_its_retry(self):
        here = [dict(processor="gpu"), dict(machine="*"), dict(machine="desk"), dict(machine="kind:" + run.KINDS[self.platform.split("-")[0]])]
        away = [dict(machine="other"), dict(machine="kind:iPhone")]
        self.files["4"].update(first_on=away, made_for=here + away)
        _, doc = run.make_plan(run.preview(file=["4"], processor=["cpu"]), FACTS, self.platform, self.book)
        def check(doc):
            f = doc["lines"]["files"]["4"]
            self.assertNotIn("first_on", f)
            self.assertEqual(here, f["made_for"])
        check(doc)
        self.assertEqual(here + away, self.files["4"]["made_for"])
        with patch.object(places.Here, "start", side_effect=KeyboardInterrupt):
            self.single(code=130)
        old = self.folder() / "plan.json"
        saved = load(old)
        saved["lines"]["files"]["4"].update(first_on=away, made_for=here + away)
        old.write_text(json.dumps(saved), encoding="utf-8")
        check(plan.again(saved, [old.parent]))
        self.call("--plan", str(old), "--plan-only")
        check(json.loads(self.out))
        with patch.object(places.Here, "start", return_value=output()):
            self.call("--again", str(old.parent))
        check(load(self.folder() / "plan.json"))
        self.assertEqual(saved, load(old))

    def test_a_plan_made_elsewhere(self):
        with patch.object(places.Here, "start") as start, patch.object(fetch, "fetch") as get:
            doc = json.loads(self.single("--plan-only"))
        start.assert_not_called()
        get.assert_not_called()
        self.assertFalse(self.results.exists())
        path = self.root / "wanted.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        self.assertNotIn(json.dumps(str(self.root))[1:-1], path.read_text(encoding="utf-8"))
        self.assertEqual(("model 4", ENGINE.name), (doc["lines"]["files"]["4"]["from"], doc["lines"]["runtimes"][RID]["programs"][self.platform]["program"]))
        # A file and a program of this computer stand there by their names. Without their lines nobody can find them.
        files, engines = (self.book.pop(name) for name in ("files", "runtimes"))
        text, quoted = self.call("--plan", str(path), code=2), '"FOLDER/model 4"' if os.name == "nt" else "'FOLDER/model 4'"
        self.assertIn("4 was measured from model 4, a file of this computer, and no line of the lists names it now. Add it again: "
                      f"python3 next/add.py file {quoted} --id 4 --model example-2b", text)
        self.book["files"] = files
        self.assertIn(f"{RID} was measured with {ENGINE.name}, a program of this computer, and no line of the lists names it now. Add it again: "
                      "python3 next/add.py runtime ENGINE.json", self.call("--plan", str(path), code=2))
        self.assertFalse(self.results.exists())
        self.book["runtimes"] = engines
        with patch.object(places.Here, "start", return_value=output()):
            self.call("--plan", str(path), "--name", "week")
        self.assertTrue(self.folder().name.endswith("-week"))
        made = load(self.folder() / "plan.json")
        self.assertEqual(made["rows"][0]["asked"]["file_mark"], mark(self.models["4"]))
        self.assertEqual(made["rows"][0]["launches"], doc["rows"][0]["launches"])
        self.assertEqual(len(self.records()), 1)

    def test_one_run_at_a_time(self):
        with places.hold("here"), patch.object(places.Here, "start") as start:
            self.assertIn("another run is measuring on this machine", self.single(code=2))
            with patch.object(tempfile, "tempdir", str(self.root / "elsewhere")), patch.dict(os.environ, BENCH_CACHE=str(self.root / "other")):
                self.assertIn("another run is measuring on this machine", self.single(code=2))
            self.single("--dry-run")
        start.assert_not_called()

    def test_plan_names_no_home(self):
        """The plan has ~ for the home folder, and what is owed is measured from it with the whole paths."""
        home = self.root / "home"
        home.mkdir()
        path = home / "weights of 4"
        path.write_bytes(self.models["4"].read_bytes())
        self.files["4"]["from"] = str(path)
        self.prompt.write_text("Is this " + str(home) + "?", encoding="utf-8")
        two = os.pathsep.join(["first", str(home / "lib")])
        self.engine["programs"][self.platform]["environment"] = dict(ONE=str(home), TWO=two)
        with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home)):
            with patch.object(places.Here, "start", side_effect=KeyboardInterrupt):
                self.single("--name", "first", code=130)
            doc = load(self.folder() / "plan.json")
            self.assertEqual(self.prompt.read_text(encoding="utf-8"), doc["lines"]["tasks"]["chat"].pop("text"))
            self.assertNotIn(json.dumps(str(home))[1:-1], json.dumps(doc))
            self.assertEqual("weights of 4", doc["lines"]["files"]["4"]["from"])
            with patch.object(places.Here, "start", return_value=output()) as start:
                self.call("--again", str(self.folder()))
        command, environment = start.call_args.args[:2]
        self.assertIn(str(path), command)
        self.assertEqual(dict(ONE=str(home), TWO=two), environment)

    def test_order_ends_one_comparison_before_the_next(self):
        rows = [dict(id=i, group=g, launches=[]) for i, g in (("a", "x"), ("b", "y"), ("c", "x"))]
        run.order(rows, 3)
        ids = {x["at"]: x["id"] for r in rows for x in r["launches"]}
        self.assertEqual([ids[n] for n in range(1, 10)], "a.1 c.1 c.2 a.2 a.3 c.3 b.1 b.2 b.3".split())

    def test_left_out_and_repair(self):
        path = self.root / "missing"
        self.files["4"].update({"from": str(path), "bytes": 2**21})
        text = self.single(code=1)
        self.assertIn("To fetch: 0 files, 0 GB", text)
        self.assertRegex(text, r"files\.jsonl:7: 4: .*missing is not there\. Put the file back, or name another one in this line\.")
        event, closed = self.events()
        self.assertEqual(event["what"], "left-out")
        self.assertEqual(event["launch"], "r1.1")
        self.assertTrue(event["code"])
        self.assertIn("missing", event["why"])
        self.assertFalse(event["never"])
        self.assertEqual(closed["how"], "done")
        self.assertFalse(self.records())
        self.call("--again", str(self.folder()), code=1)        # not repaired yet, and still owed
        self.assertEqual([("left-out", False)], [(e["what"], e["never"]) for e in self.events()[:-1]])
        path.write_bytes(self.models["4"].read_bytes())
        self.call("--again", str(self.folder()))
        self.assertEqual(self.records()[0]["launch"], "r1.1")

    def test_interrupted_fetch(self):
        with patch.object(fetch, "fetch", side_effect=KeyboardInterrupt):
            self.single(code=130)
        self.assertEqual(len(self.events()), 1)
        event, = self.events()
        self.assertEqual((event["what"], event["how"]), ("closed", "stopped"))
        self.assertFalse(self.records())
        with patch.object(places.Here, "start", return_value=output()):
            self.call("--again", str(self.folder()))
        self.assertEqual(self.records()[0]["launch"], "r1.1")

    def test_again_changed_weights(self):
        local = self.root / "local"
        local.write_bytes(b"first")
        self.files["4"]["from"] = str(local)
        with patch.object(places.Here, "start", side_effect=KeyboardInterrupt):
            self.single(code=130)
        local.write_bytes(b"different")
        with patch.object(places.Here, "start", return_value=output()) as start:
            text = self.call("--again", str(self.folder()), code=1)
        start.assert_not_called()
        self.assertIn("expected sha256:", text)
        self.assertRegex(text, r"If this content is meant, give it a line with python3 next/add\.py file .*local'?(\n|$)")      # to paste, so nothing stands behind it

    def test_again_device(self):
        with patch.object(places.Here, "start", side_effect=KeyboardInterrupt):
            self.single(code=130)
        with patch.object(places.Here, "facts", return_value=dict(FACTS, unit="9876543210")):
            text = self.call("--again", str(self.folder()), code=2)
        self.assertIn("plan.json:1: different machine. Use the one that the plan was made on", text)

    def test_a_plan_for_a_phone_is_shown(self):
        """--dry-run starts nothing on a phone, not even adb. So it cannot know which one it is, and the plan is shown."""
        path = self.root / "wanted.json"
        doc = json.loads(self.plan_only())
        doc["lines"]["runtimes"][RID]["programs"]["android-arm64"] = self.engine["programs"][self.platform]
        path.write_text(json.dumps(dict(doc, platform="android-arm64", unit="0123456789 of a phone")), encoding="utf-8")
        self.call("--on", "EXAMPLE001", "--plan", str(path), "--dry-run")
        self.assertIn("different machine", self.call("--plan", str(path), "--dry-run", code=2))

    def test_the_length_that_was_told(self):
        entry = dict(settings={"context": ["-c", "{value}"]}, fixed={"context": 512})
        self.assertEqual([4096, 0, 512], [run.asked_context(entry, settings) for settings in ({"context": 4096}, {"context": 0}, {})])

    def test_what_the_program_says_wins(self):
        """A program of one's own that tells its release: a command line cannot give it another one."""
        self.engine["version"] = dict(run=["{program}"], read="engine (.+)")
        for said in ("v0.1", "0.1"):
            with patch.object(releases, "word", return_value=said):
                self.assertIn(f"runtimes.jsonl:7: this program says that it is {said}, not v2.1. Remove --release", self.single("--release", "v2.1", code=2))
                for given in ((), ("--release", "v0.1")):
                    self.single("--plan-only", *given)
                    self.assertEqual([said], [r["asked"]["release"] for r in json.loads(self.out)["rows"]])
        with patch.object(releases, "word", return_value="0.19.1-test247"):       # a build that nobody numbered: here the letter is a part of its name
            self.assertIn("says that it is 0.19.1-test247, not v0.19.1-test247", self.single("--release", "v0.19.1-test247", code=2))
        del self.engine["version"]
        with patch.object(places.Here, "start", return_value=output()):
            self.single("--release", "v2.1")
        record, = self.records()
        self.assertEqual("v2.1", record["release"])
        self.assertIn("The release v2.1 was given by hand.", " ".join(record["notes"]))

    def test_one_release_in_two_spellings(self):
        """2.1 and v2.1 are one release: one row, under the name that its publisher gave it. One that is older than the newest is looked up."""
        self.engine["releases"] = "github:example/example-engine"
        self.engine["programs"][self.platform] = dict(archive="example-{release}.zip", program="engine.py")
        older = releases.describe("v1.0", "2026-01-01")
        with patch.object(releases, "known", return_value=[releases.describe("v2.1", "2026-12-20")]):
            with patch.object(releases, "named", return_value=older) as named:
                self.single("--plan-only", "--release", "2.1", "v2.1", "1.0", "newest")
        doc = json.loads(self.out)
        self.assertEqual(["v2.1", "v1.0"], [r["asked"]["release"] for r in doc["rows"]])
        self.assertEqual({"v2.1": "2026-12-20", "v1.0": "2026-01-01"}, doc["days"][RID])
        named.assert_called_once()

    def test_a_release_without_its_files(self):
        """Its name stands there before its files. The run takes the one before it and says so, and a release that is named by hand stays that one."""
        self.engine["programs"][self.platform] = dict(archive="example-{release}.zip", program="engine.py")
        self.engine["releases"] = "github:ORG/example"
        tags = [releases.describe("v3")._replace(there=False), releases.describe("v2"), releases.describe("v1")]
        with patch.object(releases, "known", return_value=tags) as known, patch.object(releases, "mark", return_value="sha256:" + "0" * 64):
            release = lambda *more: [row["asked"]["release"] for row in json.loads(self.plan_only(*more))["rows"]]
            self.assertEqual(["v2"], release())
            self.assertIn(f"example-engine: v3 does not have all its files for {self.platform} yet. Using v2 instead.", self.err)
            self.assertEqual({None}, set(known.call_args.args[3]))
            self.assertEqual(["v3"], release("--release", "v3"))
            self.assertNotIn("have all its files", self.err)
            known.return_value = [tag._replace(there=False) for tag in tags]
            self.assertEqual(["v3"], release())

    def test_what_goes_without_saying(self):
        """The usual value of a fact stops no run, whether the program has a word for it or not. Any other needs one."""
        self.book["facts"].update(thinking=dict(apart=False, usual=False), draft=dict(apart=True, usual=False), threads=dict(apart=False))
        for words, told in (None, {}), (dict(on=["--think"], off=["--no-think"]), dict(thinking=False)):
            if words:
                self.engine["settings"]["thinking"] = words
            self.single("--plan-only", "--fact", "thinking=false", "draft=false")
            (row,) = json.loads(self.out)["rows"]
            self.assertEqual((False, False, told), (row["asked"]["conditions"]["thinking"], row["asked"]["conditions"]["draft"], row["asked"]["settings"]))
            if not words:
                self.assertIn("has no setting for thinking. Remove --fact thinking=true", self.single("--plan-only", "--fact", "thinking=true", code=2))

    def test_context_that_the_program_says(self):
        self.engine["reads"]["context_tokens"] = r"n_ctx = (\d+)"
        self.engine["settings"]["context"] = ["-c", "{value}"]
        for words, context in (("n_ctx = 2048", 2048), ("", 4096)):
            with patch.object(places.Here, "start", return_value=output(extra=words)):
                self.single("--fact", "context=4096")
            self.assertEqual(context, self.records()[0]["context"])

    def test_own_build(self):
        """No program can be told that it is a build of one's own. The record says it all the same."""
        self.book["facts"].update(own_build=dict(apart=True, usual=False), fan=dict(apart=True, usual="off"))
        self.single("--plan-only", "--fact", "own_build=true")
        row, = json.loads(self.out)["rows"]
        self.assertEqual((True, {}), (row["asked"]["conditions"]["own_build"], row["asked"]["settings"]))
        self.assertIn("has no setting for fan", self.single("--plan-only", "--fact", "fan=on", code=2))

    def test_two_draft_models(self):
        """The same file with another draft model is another thing to measure, not a copy of the first."""
        for name in ("one", "two"):
            path = self.root / name
            path.write_bytes(name.encode())
            self.files[name] = dict(self.files["4"], id=name, **{"with": dict(draft=str(path))})
        self.call("--processor", "cpu", "--plan-only")
        self.assertEqual({"4", "8", "one", "two"}, {r["asked"]["file"] for r in json.loads(self.out)["rows"]})

    def test_gets_ready_and_says_so(self):
        """What a start before the measured ones left on the disk helps them, so their records tell it."""
        for ready, said in ((True, 1), (False, 0)):
            with self.subTest(ready):
                self.engine["processors"] = {"cpu": {"add": [], "prepare": ready}}
                self.call("--launches", "2", "--name", f"ready {ready}")
                records = self.records()
                self.assertEqual([said] * len(records), [sum("started once" in note for note in r["notes"]) for r in records])
                self.assertTrue(records)

    def test_gets_ready_for_each_length(self):
        """An engine can prepare a GPU program for each length that it keeps room for. The first measured launch of a length does not do it."""
        self.engine["processors"]["cpu"] = dict(add=[], prepare=True)
        self.engine["settings"]["context"] = ["-c", "{value}"]
        self.book["usuals"] = {("context", "*", "*"): {"usual": [512, 4096]}}
        self.book["tasks"]["again"] = dict(self.book["tasks"]["chat"], id="again")
        self.book["tasks"]["long"] = dict(self.book["tasks"]["chat"], id="long", prompt_tokens=3000)
        starts = []
        def start(place, argv, env, folder, limit):
            starts.append((int(argv[argv.index("-c") + 1]), int(argv[argv.index("-n") + 1])))
            return output(9)
        with patch.object(places.Here, "start", start):
            self.single()
        self.assertEqual([(512, 1), (512, 32), (512, 32), (4096, 1), (4096, 32)], sorted(starts))
        for length in (512, 4096):
            self.assertEqual(1, next(tokens for context, tokens in starts if context == length))
        starts.clear()
        with patch.object(places.Here, "start", start):
            self.call("--file", "4", "--processor", "cpu", "--task", "chat", "--launches", "3", "--name", "three")
        self.assertEqual([(512, 1)] + [(512, 32)] * 3, starts)      # once for all launches

    def test_kind_of_draft(self):
        """An engine with words for each kind is told which one the file has. Told nothing, it would measure without the draft and not say so."""
        self.book["facts"]["draft_kind"] = dict(apart=False)
        self.engine["settings"]["draft_kind"] = {"model": ["--kind", "simple"], "heads": ["--kind", "own"]}
        beside = self.root / "small"
        beside.write_bytes(b"small")
        self.files["4"].update({"with": dict(draft=str(beside)), "facts": dict(bits="4", draft=True, draft_kind="heads")})
        self.book["runtimes"]["other"] = dict(self.engine, id="other", settings=dict(self.engine["settings"]))
        del self.book["runtimes"]["other"]["settings"]["draft_kind"]
        settings = {row["asked"]["runtime"]: row["asked"]["settings"] for row in json.loads(self.plan_only())["rows"]}
        self.assertEqual({RID: "heads", "other": None}, {rid: x.get("draft_kind") for rid, x in settings.items()})
        del self.files["4"]["facts"]["draft_kind"]
        self.assertIn("files.jsonl:7: nobody says what kind of draft this is", self.single("--runtime", RID, code=2))
        self.assertIn("has no words for draft_kind=False. It knows: model, heads", self.single("--runtime", RID, "--fact", "draft_kind=false", code=1))
        # It stands in the way of this file alone. Whoever made the plan, the file has its row there, and the run says why it did not start.
        asked = "--processor", "cpu", "--file", "4", "8", "--runtime", RID, "--launches", "2"
        path = self.root / "wanted.json"
        self.call(*asked, "--plan-only")
        path.write_text(self.out, encoding="utf-8")
        self.assertEqual(["4", "8"], [row["asked"]["file"] for row in load(path)["rows"]])
        for words in (asked, ("--plan", str(path))):
            with self.subTest(words[0]), patch.object(places.Here, "start", return_value=output()) as starts:
                said = self.call(*words, code=1)      # the other row is whole, this one is still owed
                self.assertEqual(2, starts.call_count)
                left = [e for e in self.events() if e["what"] == "left-out"]
                self.assertEqual([("draft_kind", False)] * 2, [(e["code"], e["never"]) for e in left])
                self.assertIn("files.jsonl:7: nobody says what kind of draft this is. Add --fact draft_kind=model", left[0]["why"])
                self.assertEqual(2, said.count("nobody says what kind of draft this is"))     # at its first launch and in the last lines
                self.assertNotIn("--again", said)      # its plan would leave the file out again
        # A plan of such rows alone.
        doc = load(path)
        path.write_text(json.dumps(dict(doc, rows=doc["rows"][:1])), encoding="utf-8")
        with patch.object(places.Here, "start") as starts:
            self.call("--plan", str(path), code=1)
        starts.assert_not_called()
        # The kind that is said for one file is not said of the others, nor to an engine that is not told it.
        rows = json.loads(self.plan_only("--file", "4", "8", "--fact", "draft_kind=model"))["rows"]
        self.assertEqual({(RID, "4"): "model", (RID, "8"): None, ("other", "4"): None, ("other", "8"): None},
                         {(r["asked"]["runtime"], r["asked"]["file"]): r["asked"]["settings"].get("draft_kind") for r in rows})
        self.assertIn("nobody says what kind of draft this is", self.single("--runtime", RID, "--fact", "draft_kind=usual", code=2))
        with patch.object(places.Here, "start", return_value=output()) as starts:
            self.single("--runtime", RID, "--fact", "draft_kind=model", "--name", "said")
        self.assertIn(" --kind simple", " ".join(starts.call_args.args[0]))
        self.assertEqual("model", self.records()[-1]["settings"]["draft_kind"])
        self.assertIn("Remove --fact draft_kind=model", self.call("--file", "8", "--fact", "draft_kind=model", code=2))

    def test_several_models(self):
        self.files["8"]["model"] = "example-4b"
        self.book["models"] = dict.fromkeys(("example-2b", "example-4b", "other"), {})
        for models, files in ((["example-2b"], {"4"}), (["example-2b", "example-4b"], {"4", "8"})):
            self.call("--processor", "cpu", "--plan-only", "--model", *models)
            self.assertEqual(files, {r["asked"]["file"] for r in json.loads(self.out)["rows"]})
        self.assertIn("4 belongs to example-2b, not example-4b or other", self.single("--model", "example-4b", "other", code=2))

    def test_reply_length(self):
        for wrong in ([], "30", 0, 1.5, True):
            self.book["tasks"]["chat"]["tokens"] = wrong
            self.assertIn(f"tasks.jsonl:7: tokens is {wrong!r}. Give a whole number such as 128.", self.single(code=2))

    def test_engine_with_a_fault(self):
        """An entry written by hand is looked at before anything starts, and one bad entry does not stop the others."""
        self.book["runtimes"]["typo"] = dict(self.engine, id="typo", proccessors={}, reads={"rate": "("})
        self.single("--plan-only")
        self.assertEqual({RID}, {r["asked"]["runtime"] for r in json.loads(self.out)["rows"]})
        self.assertIn("runtimes.jsonl:7: reads.rate: invalid expression", self.err)
        self.assertIn("runtimes.jsonl:7: reads.rate: invalid expression", self.single("--runtime", "typo", code=2))

    def test_again_looks_only_forward(self):
        """What an older sitting has says nothing about this request."""
        self.single("--name", "older")
        time.sleep(.01)
        with patch.object(places.Here, "start", side_effect=KeyboardInterrupt):
            self.single("--name", "newer", code=130)
        newer = self.folder()
        self.call("--again", str(newer))
        self.assertEqual(3, len(list(self.results.iterdir())))
        self.assertIn("nothing", self.call("--again", str(newer)).lower())
        self.assertEqual(3, len(list(self.results.iterdir())))

    def test_again_keeps_release(self):
        self.engine["programs"][self.platform] = dict(program="engine.py", archive="example.zip")
        self.engine["releases"] = {"from": "github:ORG/example-engine", "early": True}
        tags = [releases.describe("v3", "2026-12-20", True), releases.describe("v2")]
        with patch.object(releases, "known", return_value=tags):
            with self.catalog("v3", "example.zip"), patch.object(releases, "fetch", side_effect=KeyboardInterrupt):
                self.single("--release", "newest", code=130)
        with contextlib.ExitStack() as stack:
            known = stack.enter_context(patch.object(releases, "known"))
            stack.enter_context(self.catalog("v3", "example.zip"))
            get = stack.enter_context(patch.object(releases, "fetch", return_value=ENGINE.parent))
            stack.enter_context(patch.object(releases, "program_of", return_value=ENGINE))
            stack.enter_context(patch.object(places.Here, "start", return_value=output()))
            self.call("--again", str(self.folder()))
        known.assert_not_called()
        get.assert_called_once_with(self.engine, "v3", self.platform)
        self.assertEqual(self.records()[0]["release_day"], "2026-12-20")

    def test_matrix(self):
        """Another program measures it: nothing is planned or owed here, and who asks for it by name gets that command."""
        matrix = dict(id=RID, label="Example engine", runner="matrix", kinds=["example"])
        self.book["runtimes"] = dict(first=dict(self.engine, id="first"), **{RID: matrix})
        self.single("--plan-only")
        self.assertEqual({"first"}, {r["asked"]["runtime"] for r in json.loads(self.out)["rows"]})
        self.assertNotIn("Measure what is owed", self.err)
        words = "measured by ./bench matrix " + self.platform.split("-")[0] + " example-engine example-2b chat backend=cpu file=model 4"
        with patch.object(fetch, "fetch") as get:
            self.assertIn(words, self.single("--runtime", RID, code=2))
            self.assertFalse(self.results.exists())
            # A plan of somebody else can hold such a row.
            doc = json.loads(self.plan_only("--runtime", "first"))
            doc["rows"][0]["asked"]["runtime"], doc["lines"]["runtimes"] = RID, {RID: matrix}
            doc["lines"]["runtimes_at"] = {RID: "runtimes.jsonl:7"}
            path = self.root / "other.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            self.assertIn(words, self.call("--plan", str(path), code=1))
        get.assert_not_called()
        self.assertEqual("left-out", self.events()[0]["what"])
        self.assertTrue(self.events()[0]["never"])
        self.assertNotIn("Measure what is owed", self.err)

    def test_context_and_usuals(self):
        self.engine["settings"]["context"] = ["--length", "{value}"]
        self.book["usuals"] = {("cache_size", RID, "desk"): dict(usual=["small", "large"]),
                               ("context", RID, "*"): dict(usual=[512, 1024])}
        with patch.object(places.Here, "start", return_value=output()):
            self.single("--fact", "context=1024", "cache_size=large")
        record, = self.records()
        self.assertEqual(record["context"], 1024)
        self.assertEqual(record["conditions"]["context"], "usual")
        self.assertEqual(record["conditions"]["cache_size"], "large")
        self.assertEqual(record["command"][-2:], ["--length", "1024"])

    def test_length_that_was_asked_for(self):
        """A program may reserve more than it is asked for: the record says both. null: it was asked for nothing."""
        self.engine["reads"]["context_tokens"] = r"length (\d+)"
        for row in table("asked-context"):
            self.engine["settings"].pop("context", None)
            if row["told"]:
                self.engine["settings"]["context"] = row.get("words", ["--length", "{value}"])
            self.engine["fixed"] = {"context": row["always"]} if "always" in row else {}
            self.book["usuals"] = {("context", RID, "*"): dict(usual=row["usual"])}
            says = f"length {row['says']}\n" if row["says"] else ""
            with self.subTest(row["case"]), patch.object(places.Here, "start", return_value=output(extra=says)):
                self.single("--name", hashlib.sha256(row["case"].encode()).hexdigest()[:8], *row["asks"])
                record, = self.records()
                if "words" in row or "always" in row:
                    self.assertEqual(row["column"], record["conditions"]["context"])
                self.assertEqual(row["record"], {k: record.get(k, "no such field") for k in row["record"]})

    def test_name_is_pinned(self):
        """The lists know a file by its name alone. The plan and the record say which content it was, and a later run wants the same one."""
        copy = self.root / "hub/hub/models--example--repo/snapshots/main/model"
        copy.parent.mkdir(parents=True)
        copy.write_bytes(self.models["4"].read_bytes())
        self.files["4"].update({"from": "hf:example/repo/model", "mark": "name:example/repo/model"})
        self.single("--launches", "2")
        mark = fetch.mark_of(copy)
        asked = load(self.folder() / "plan.json")["rows"][0]["asked"]
        self.assertEqual({mark}, {asked["file_mark"], *(r["file"]["mark"] for r in self.records())})
        plan_file = self.folder() / "plan.json"
        copy.write_bytes(copy.read_bytes() + b" ")
        with patch.object(fetch, "look", side_effect=OSError("no network")) as asked:
            self.call("--plan", str(plan_file), code=1)
        asked.assert_called()       # what lies there now is not what the plan measured
        self.assertEqual([], self.records())

    def named(self, there=True):
        """The file 4 as a list knows it that has only its name, and the place of its copy here."""
        copy = self.root / "hub/hub/models--example--repo/snapshots/main/model"
        if there:
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(self.models["4"].read_bytes())
        self.files["4"].update({"from": "hf:example/repo/model", "mark": "name:example/repo/model"})
        return copy

    def test_a_saved_plan_is_done_after_it_ran(self):
        """What a plan asks for and what its records hold are compared by the content, also when a list has only a name."""
        self.named(there=False)
        asked = json.loads(self.plan_only())["rows"][0]["asked"]
        self.assertEqual("name:example/repo/model", asked["file_mark"])
        mark = fetch.mark_of(self.named())
        saved = self.root / "wanted.json"
        saved.write_text(self.plan_only(), encoding="utf-8")
        wanted = load(saved)
        self.assertEqual((mark, "name:example/repo/model"), (wanted["rows"][0]["asked"]["file_mark"], wanted["lines"]["files"]["4"]["mark"]))
        self.call("--plan", str(saved))
        self.assertEqual({"done"}, {d["state"] for d in plan.owed(wanted, [self.folder()]).values()})

    def test_again_after_the_file_came(self):
        """The first run could not have the file, so its plan names it. Once it was measured there is nothing left to repeat."""
        self.named(there=False)
        with patch.object(fetch, "look", side_effect=OSError("no network")):
            self.single(code=1)
        first = self.folder()
        before = (first / "plan.json").read_bytes()
        self.named()
        self.call("--again", str(first))
        self.assertEqual(1, len(self.records()))
        with patch.object(places.Here, "start", side_effect=AssertionError("measured twice")):
            self.assertIn("nothing owed", self.call("--again", str(first)))
        self.assertEqual(before, (first / "plan.json").read_bytes())

    def test_file_that_changes_between_launches(self):
        """The records say which content was measured, so a launch with another one does not begin."""
        local = self.root / "local"
        local.write_bytes(self.models["4"].read_bytes())
        self.files["4"]["from"] = str(local)
        def save(*args):
            save_record(*args)
            local.write_bytes(self.models["8"].read_bytes())
        save_record = run.save_record
        with patch.object(places.Here, "start", return_value=output()) as start, patch.object(run, "save_record", side_effect=save):
            text = self.single("--launches", "2", code=1)
        start.assert_called_once()
        self.assertIn("files.jsonl:7: The file changed while it was measured. Start again when nothing writes to it", text)
        self.assertEqual([None], [r["broken"] for r in self.records()])
        self.assertEqual(["began", "ended", "left-out", "closed"], [e["what"] for e in self.events()])

    def test_file_that_changes_during_a_launch(self):
        """Nobody knows which content such a number belongs to. What a program writes beside its model changes nothing."""
        folder = self.root / "folder"
        folder.mkdir()
        (folder / "a.bin").write_bytes(b"first")
        self.files["4"].update({"from": str(folder), "mark": fetch.mark_of(folder)})
        def beside(*args):
            (folder / "a.bin.cache").write_bytes(b"made by the program")
            return output()
        def replace(*args):
            (folder / "a.bin").write_bytes(b"other")
            os.utime(folder / "a.bin", (1, 1))
            return output()
        turns = iter([beside, replace])
        with patch.object(places.Here, "start", side_effect=lambda *args: next(turns)(*args)):
            self.single("--launches", "2", code=1)
        self.assertEqual([None, "The file changed while it was measured."], [r["broken"] for r in self.records()])
        self.assertEqual([True, False], [r["passes"][0]["counts"] for r in self.records()])

    def test_much_to_fetch(self):
        """A run that names nothing takes every model of the lists. It says how much that is and stops before the first byte."""
        for f in self.files.values():
            f.update({"from": "hf:example/model/" + f["id"], "bytes": 60 * 10**9})
        with patch.object(fetch, "fetch") as get:
            self.call("--processor", "cpu", code=2)
            get.assert_not_called()
        self.assertIn("To fetch: 2 files, 120 GB\nThat is more than 100 GB. Name a --model or a --file, or allow it with --download 120\n", self.err)
        self.assertFalse(self.results.exists())
        with patch.object(fetch, "fetch", side_effect=ValueError("no network")) as get:
            self.call("--processor", "cpu", "--launches", "1", "--download", "120", code=1)
            self.assertEqual(2, get.call_count)
            self.call("--file", "4", "--processor", "cpu", "--launches", "1", code=1)

    def test_length_holds_the_prompt(self):
        """The length that is reserved holds the prompt and the reply, also where a machine's list knows only shorter ones."""
        self.engine["settings"]["context"] = ["--length", "{value}"]
        task = self.book["tasks"]["chat"]
        for tokens, usual, told, condition in ((7847, [2048, 8192, 16384], 8192, "usual"), (7847, [2048], 8192, 8192), (1746, [672, 2048], 2048, "usual"),
                                               (None, [672, 2048], 672, "usual"), (30623, 2048, 32768, 32768), (30623, [], None, "usual")):
            self.book["tasks"]["chat"] = dict(task, tokens=256, prompt_tokens=tokens)
            self.book["usuals"] = {("context", "*", "*"): dict(usual=usual)}
            with self.subTest(tokens=tokens, usual=usual):
                self.single("--plan-only")
                asked = json.loads(self.out)["rows"][0]["asked"]
                self.assertEqual((told, condition), (asked["settings"].get("context"), asked["conditions"]["context"]))

    def test_reader_and_command(self):
        with contextlib.ExitStack() as stack:
            command = stack.enter_context(patch.object(engines, "command", return_value=(["command"], {"A": "1"})))
            read = stack.enter_context(patch.object(engines, "reads", return_value=(
                {"decode_tps": 5}, {"reply_tokens": 3}, "Done.", ["Read by the engine."])))
            proof = stack.enter_context(patch.object(engines, "ran_on", return_value=True))
            start = stack.enter_context(patch.object(places.Here, "start", return_value=output()))
            self.single("--limit", "25")
        command.assert_called_once()
        self.assertEqual(command.call_args.args[2]["threads"], 1)
        self.assertEqual(start.call_args.args, (["command"], {"A": "1"}, str(ENGINE.parent), 25))
        read.assert_called_once_with(self.engine, output().out, output().err, TEXT, log=output().out + b"\n" + output().err)
        proof.assert_called_once_with(self.engine, "cpu", output().out, output().err)
        self.assertEqual(self.records()[0]["notes"], ["Read by the engine."])

    def test_groups(self):
        self.files["second"] = dict(self.files["4"], id="second", model="example-4b")
        self.book["runtimes"]["example-engine-2"] = dict(self.engine, id="example-engine-2")
        self.book["tasks"]["second"] = dict(self.book["tasks"]["chat"], id="second")
        with patch.object(places.Here, "start", return_value=output(extra="on GPU")):
            self.call("--release", "v2.0", "v2.1", "--launches", "1")
        rows = load(self.folder() / "plan.json")["rows"]
        self.assertEqual(len(rows), 48)
        self.assertEqual(len({r["group"] for r in rows}), 12)
        self.assertEqual([r["group"] for r in rows[:24]], [r["group"] for r in rows[24:]])
        self.assertEqual([r["group"] for r in rows[::2]], [r["group"] for r in rows[1::2]])

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    def test_phone_space_by_hand(self):
        import phone
        with self.android() as device:
            program = self.root / "program"
            program.mkdir()
            (program / "engine").write_bytes(bytes(400000))
            model = device.model("old", bytes(300000))
            copies = [device.device / device.p.put(path).lstrip("/") for path in (model, program)]
            device.p.start(["true"], {}, phone.ROOT, 15)
            def free():
                return 2 * phone.GB + 1500000 + sum(size for size, path in zip((300000, 400000), copies) if not path.exists())
            # A plan saved by week.py can be run by hand.
            self.call("--on", "EXAMPLE001", "--file", "4", "8", "--processor", "cpu", "--launches", "2", "--plan-only")
            path = self.root / "order.json"
            path.write_text(json.dumps(dict(json.loads(self.out), week="order")))
            with patch.object(device.p, "_free", free):
                self.call("--on", "EXAMPLE001", "--plan", str(path), code=1)
            self.assertEqual(model.read_bytes(), copies[0].read_bytes())
            self.assertEqual((program / "engine").read_bytes(), (copies[1] / "engine").read_bytes())
            self.assertEqual(["8", "8"], [r["file"]["id"] for r in self.records()])
            left = [e for e in self.events() if e["what"] == "left-out"]
            self.assertEqual([False, False], [e["never"] for e in left])
            why, = {e["why"] for e in left}
            self.assertIn("example-2b", why)
            self.assertIn("597152 more bytes", why)
            self.assertIn("python3 next/phone.py clean --keep-gb 0", why)
            self.assertEqual(1, self.err.count(why))
            self.assertNotIn("EXAMPLE001", why)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_phone_space_in_an_order(self):
        for space in (None, 2500000):     # too small for the copy, or for what the engine will write
            with self.subTest(space=space):
                self.phone_order(space)

    def phone_order(self, space):
        import phone
        self.engine["processors"]["cpu"] = dict(add=[], prepare=True)
        def free():
            if space is None:
                return 2 * phone.GB + 1500000
            return 2 * phone.GB + space - sum(f.stat().st_size for f in device.root.glob("*/*") if f.is_file() and not f.is_symlink())
        with self.android() as device, patch.object(device.p, "_free", side_effect=free), \
             patch.object(device.p, "left_out", wraps=device.p.left_out) as release:
            self.call("--on", "EXAMPLE001", "--file", "4", "8", "--processor", "cpu", "--launches", "1", "--plan-only")
            order = dict(json.loads(self.out), week="order")
            path = self.root / "order.json"
            path.write_text(json.dumps(order))
            self.call("--on", "EXAMPLE001", "--plan", str(path), code=1)
        self.assertEqual(["8"], [r["file"]["id"] for r in self.records()])
        debt = plan.owed(order, [self.folder()])
        first, second = [debt[row["group"]] for row in order["rows"]]
        self.assertEqual(("given-up", "done"), (first["state"], second["state"]))
        self.assertIn("example-2b", first["why"])
        self.assertIn("2097152 bytes", first["why"])
        self.assertEqual(1, release.call_count)
        self.assertIn("adb shell df", self.err)
        self.assertNotIn("EXAMPLE001", self.err)

    @contextlib.contextmanager
    def android(self):
        import phone
        from test_phone import Android
        device = Android()
        device.setUp()
        self.addCleanup(device.doCleanups)
        place = device.p
        self.engine["programs"][place.platform] = self.engine["programs"][self.platform]
        with patch.object(phone, "Phone", return_value=place), patch.object(place, "facts", return_value=FACTS), \
             patch.object(place, "release"):
            yield device

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    def test_phone_helper(self):
        helper = "llama_server_replies.sh"
        self.engine["run"].append("{programs}/" + helper)
        with self.android() as device, patch.object(device.p, "start", return_value=output()) as start:
            self.single("--on", "EXAMPLE001")
            copy = device.device / start.call_args.args[0][-1].lstrip("/")
            self.assertEqual((engines.HERE / "programs" / helper).read_bytes(), copy.read_bytes())
            self.assertEqual([helper], os.listdir(copy.parent))
            self.assertEqual(helper, self.records()[0]["way"]["program"])

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    def test_phone_refusal_in_an_order(self):
        for operation, reason in (("push", "REFUSED: this file is too large for this phone"),
                                  ("launch", "This program cannot run on this device.")):
            with self.subTest(operation=operation):
                self.refused_order(operation, reason)

    def refused_order(self, operation, reason):
        with self.android():
            attempts = []
            call, start = subprocess.run, subprocess.Popen
            def push(cmd, **kw):
                if operation == "push" and "push" in cmd and cmd[-1].endswith("/model 4"):
                    attempts.append("push")
                    return subprocess.CompletedProcess(cmd, 1, b"", reason.encode())
                return call(cmd, **kw)
            def launch(cmd, **kw):
                if operation == "launch" and "shell" in cmd and "setsid" in cmd[-1] and "model 4" in cmd[-1]:
                    attempts.append("launch")
                    cmd = [sys.executable, "-c", "import sys; sys.exit(sys.argv[1])", reason]
                return start(cmd, **kw)
            self.call("--on", "EXAMPLE001", "--file", "4", "8", "--processor", "cpu", "--launches", "2", "--plan-only")
            order = dict(json.loads(self.out), week="order")
            path = self.root / "order.json"
            path.write_text(json.dumps(order))
            with patch.object(subprocess, "run", push), patch.object(subprocess, "Popen", launch), \
                    patch("phone.time", wraps=time) as clock:
                clock.sleep.return_value = None
                self.call("--on", "EXAMPLE001", "--plan", str(path), code=1)
                clock.sleep.assert_not_called()
            self.assertEqual([operation], attempts)
        self.assertEqual(["8", "8"], [r["file"]["id"] for r in self.records()])
        first, second = order["rows"]
        left = [e for e in self.events() if e["what"] == "left-out"]
        self.assertEqual([(l["id"], reason, True) for l in first["launches"]],
                         [(e["launch"], e["why"], e["never"]) for e in left])
        debt = plan.owed(order, [self.folder()])
        self.assertEqual(("given-up", reason), (debt[first["group"]]["state"], debt[first["group"]]["why"]))
        self.assertEqual("done", debt[second["group"]]["state"])
        self.assertEqual("done", self.events()[-1]["how"])
        self.assertNotIn("lost the phone", self.err)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_room_for_each_model_in_turn(self):
        import phone
        self.engine["processors"]["cpu"] = dict(add=[], prepare=True)
        with self.android() as device:
            def free():
                used = sum(p.stat().st_size for p in device.root.glob("*/*") if p.is_file() and not p.is_symlink())
                return 2 * phone.GB + 4300000 - used
            def start(command, env, folder, limit):
                path = command[command.index("-m") + 1]
                if command[command.index("-n") + 1] == "1":
                    return launch(["cp", path, path + ".cache"], env, folder, limit)
                self.assertTrue((device.device / (path + ".cache").lstrip("/")).is_file())
                return output()
            launch = device.p.start
            with patch.object(device.p, "_free", free), patch.object(device.p, "start", start):
                self.call("--on", "EXAMPLE001", "--file", "4", "8", "--processor", "cpu", "--launches", "1")
            self.assertEqual(["4", "8"], [r["file"]["id"] for r in self.records()])
            self.assertFalse(list(device.root.glob("*/model 4.cache")))
            self.assertTrue(any(not p.is_symlink() for p in device.root.glob("*/model 4")))

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    @patch.dict(os.environ, BENCH_NIGHT="1")
    def test_prepares_again_after_making_room(self):
        # Two models in turn on a phone with room for one: each comes back to the same path without what was prepared.
        import phone
        self.engine["processors"]["cpu"] = dict(add=[], prepare=True)
        self.files["8"]["facts"]["bits"] = "4"
        with self.android() as device:
            def free():
                used = sum(p.stat().st_size for p in device.root.glob("*/*") if p.is_file() and not p.is_symlink())
                return 2 * phone.GB + 4300000 - used
            def start(command, env, folder, limit):
                path = command[command.index("-m") + 1]
                if command[command.index("-n") + 1] == "1":
                    return launch(["cp", path, path + ".cache"], env, folder, limit)
                counted.append((path[-1], (device.device / (path + ".cache").lstrip("/")).is_file()))
                return launch(command, env, folder, limit)
            launch, counted = device.p.start, []
            with patch.object(device.p, "_free", free), patch.object(device.p, "start", start):
                self.call("--on", "EXAMPLE001", "--file", "4", "8", "--processor", "cpu", "--launches", "2")
            self.assertEqual([("4", True), ("8", True), ("8", True), ("4", True)], counted)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    def test_prepares_again_after_a_failed_launch(self):
        # The failed launch spoiled what was prepared, so that went too.
        self.engine["processors"]["cpu"] = dict(add=[], prepare=True)
        with self.android() as device:
            launch, seen = device.p.start, []
            def start(command, env, folder, limit):
                path = command[command.index("-m") + 1]
                if command[command.index("-n") + 1] == "1":
                    seen.append("prepares")
                    return launch(["cp", path, path + ".cache"], env, folder, limit)
                seen.append((device.device / (path + ".cache").lstrip("/")).is_file())
                if seen.count(True) == 1:
                    return launch(["sh", "-c", 'echo half >"$1.cache"; exit 3', "fails", path], env, folder, limit)
                return launch(command, env, folder, limit)
            with patch.object(device.p, "start", start):
                self.call("--on", "EXAMPLE001", "--file", "4", "--processor", "cpu", "--launches", "3", code=1)
        self.assertEqual(["prepares", True, "prepares", True, True], seen)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    def test_rests_after_a_refused_launch(self):
        seen, start = [], subprocess.Popen
        def launch(cmd, **kw):
            if "shell" in cmd and "setsid" in cmd[-1] and "model " in cmd[-1]:
                seen.append("4" if "model 4" in cmd[-1] else "8")
                if seen[-1] == "4":
                    cmd = [sys.executable, "-c", "import sys; sys.exit('This program cannot run on this device.')"]
            return start(cmd, **kw)
        self.at_once = "--wait", "0", "--rest", "7"
        with self.android(), patch.object(subprocess, "Popen", launch), patch("run.time", wraps=time) as clock:
            clock.sleep.side_effect = seen.append
            self.call("--on", "EXAMPLE001", "--file", "4", "8", "--processor", "cpu", "--launches", "2", code=1)
        self.assertEqual([7, "4", 7, "8", 7, "8"], seen)

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    def test_a_bad_copy_leaves_out_its_row_alone(self):
        import phone
        with self.android() as device:
            shell = device.p._shell
            def wrong(*args, **kw):
                return "0" * 64 + "  x" if phone.HASHES in args and args[-1] == "model 4" else shell(*args, **kw)
            with patch.object(device.p, "_shell", wrong):
                self.call("--on", "EXAMPLE001", "--file", "4", "8", "--processor", "cpu", "--launches", "2", code=1)
        self.assertEqual(["8", "8"], [r["file"]["id"] for r in self.records()])
        self.assertIn("sha256 mismatch", next(e["why"] for e in self.events() if e["what"] == "left-out"))

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    def test_a_copy_without_a_response_is_tried_again(self):
        pushes, call = [], subprocess.run
        def push(cmd, **kw):
            if "push" in cmd and cmd[-1].endswith("/model 4"):
                pushes.append(cmd)
                if len(pushes) == 1:
                    return subprocess.CompletedProcess(cmd, 1, b"", b"adb: error: failed to copy 'x' to 'y': no response: Success")
            return call(cmd, **kw)
        with self.android(), patch.object(subprocess, "run", push), patch("phone.time", wraps=time) as clock:
            clock.sleep.return_value = None
            self.call("--on", "EXAMPLE001", "--file", "4", "--processor", "cpu", "--launches", "1")
        self.assertEqual((2, 1), (len(pushes), len(self.records())))

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    def test_no_preparation_space(self):
        import phone
        self.engine["processors"]["cpu"] = dict(add=[], prepare=False)
        with self.android() as device, patch.object(device.p, "_free", return_value=2 * phone.GB + 2500000) as free:
            model = device.p.put(self.models["4"])
            free.return_value = 2 * phone.GB + 100000
            self.single("--on", "EXAMPLE001")
            record, = self.records()
            self.assertNotEqual(model, record["command"][record["command"].index("-m") + 1])
            self.assertFalse(any(e["what"] == "prepared" for e in self.events()))

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    def test_prepare_in_the_new_phone_folder(self):
        self.engine["processors"]["cpu"] = dict(add=[], prepare=True)
        with self.android() as device:
            note = device.p._note
            def write(*args, **kw):
                if kw.get("ready") and starts.call_count == 2:
                    raise RuntimeError("no room for a note")
                return note(*args, **kw)
            with patch.object(device.p, "_note", write), patch.object(device.p, "start", wraps=device.p.start) as starts:
                self.call("--on", "EXAMPLE001", "--file", "4", "--processor", "cpu", "--launches", "2")
            commands = [call.args[0] for call in starts.call_args_list]
            self.assertEqual(["1", "32", "1", "32"], [cmd[cmd.index("-n") + 1] for cmd in commands])
            a, b, c, d = [cmd[cmd.index("-m") + 1] for cmd in commands]
            self.assertEqual((a, c), (b, d))
            self.assertNotEqual(a, c)
            self.assertEqual(2, len(self.records()))

    def test_lost_phone_after_the_reply(self):
        phone = Mock()
        place = phone.Phone.return_value
        place.platform = "android-arm64"
        place.facts.return_value = FACTS
        place.put.side_effect = lambda path: "/data/" + path.name
        place.apart.side_effect = lambda path, *args: path
        place.start.return_value = output()
        place.state.side_effect = [dict(battery=80), RuntimeError("adb lost the phone. Run adb devices.")]
        self.engine["programs"][place.platform] = self.engine["programs"][self.platform]
        with patch.dict(sys.modules, phone=phone):
            self.single("--on", "SERIAL")
        record, = self.records()
        self.assertEqual(dict(before=dict(battery=80), after={}), record["state"])
        self.assertIn("adb lost the phone", self.err)
        self.assertEqual("ok", next(e["how"] for e in self.events() if e["what"] == "ended"))

    def after_the_reply(self, *states, code=0):
        phone = Mock()
        place = phone.Phone.return_value
        place.platform = "android-arm64"
        place.facts.return_value = FACTS
        place.put.side_effect = lambda path: "/data/" + path.name
        place.apart.side_effect = lambda path, *args: path
        place.start.return_value = output()
        place.state.side_effect = [dict(battery=80), *states]
        self.engine["programs"][place.platform] = self.engine["programs"][self.platform]
        with patch.dict(sys.modules, phone=phone):
            self.single("--on", "SERIAL", code=code)
        record, = self.records()
        self.assertEqual(dict(before=dict(battery=80), after={}), record["state"])
        self.assertTrue(record["passes"][0]["counts"])
        return [(e["what"], e.get("how")) for e in self.events()][-2:]

    def test_stopped_after_the_reply(self):
        self.assertEqual([("ended", "ok"), ("closed", "stopped")], self.after_the_reply(KeyboardInterrupt(), code=130))

    def test_unreadable_state_after_the_reply(self):
        self.assertEqual([("ended", "ok"), ("closed", "done")], self.after_the_reply(ValueError("invalid literal for int()")))

    def test_later_phone_models(self):
        phone = Mock()
        place = phone.Phone.return_value
        place.platform = "android-arm64"
        place.facts.return_value, place.state.return_value, place.start.return_value = FACTS, {}, output()
        self.engine["programs"][place.platform] = self.engine["programs"][self.platform]
        seen = []
        def copy(path):
            if path in self.models.values():
                seen.append((path, place.later))
            return "/data/" + path.name
        place.put.side_effect = copy
        place.apart.side_effect = lambda path, program, prepares: path
        with patch.dict(sys.modules, phone=phone):
            self.call("--on", "SERIAL", "--file", "4", "8", "--processor", "cpu", "--launches", "1")
        first, last = seen
        mark = fetch.mark_of(last[0]).split(":")[1][:16]
        self.assertIn(hashlib.sha256(ENGINE.read_bytes()).hexdigest()[:16], first[1])
        self.assertIn(mark, first[1])
        self.assertNotIn(mark, last[1])

    @unittest.skipUnless(sys.platform.startswith("linux"), "the stand-in phone uses Linux /proc")
    def test_phone_keeps_next_program(self):
        import phone
        from test_phone import Android
        device = Android()
        device.setUp()
        self.addCleanup(device.doCleanups)
        with self.publisher(), patch.dict(os.environ, BENCH_NIGHT="1"):
            platform = device.p.platform
            self.engine["programs"][platform] = self.engine["programs"][self.platform]
            folder = releases.fetch(self.engine, "v1", platform)
            program = device.root / Path(device.p.put(folder)).name
            os.utime(program, (1, 1))
            old = device.device / device.p.put(device.model("old", b"old")).lstrip("/")
            device.again()
            self.addCleanup(device.p.release)
            def room():
                return 2 * phone.GB + 2**21 - 3 if old.exists() and program.exists() else 4 * phone.GB
            with patch.object(phone, "Phone", return_value=device.p), patch.object(device.p, "facts", return_value=FACTS), \
                 patch.object(device.p, "_free", side_effect=room):
                self.call("--on", "EXAMPLE001", "--file", "4", "8", "--processor", "cpu", "--launches", "1")
            self.assertFalse(old.exists(), self.err)
            self.assertNotIn(program.name + " ", self.err)

    def test_phone(self):
        for key, path in self.models.items(): self.files[key]["bytes"] = path.stat().st_size
        phone = Mock()
        place = phone.Phone.return_value
        place.platform = "android-arm64"
        place.facts.return_value = FACTS
        place.state.side_effect = [dict(warm="Still warm.", others=True, busy_with="Another benchmark is running."), dict(battery=80), {}, {}]
        place.put.side_effect = lambda path: "/data/" + path.name
        place.apart.side_effect = lambda path, program, prepares: "/data/beside " + Path(str(program)).name + path.removeprefix("/data")
        place.start.side_effect = [output(reply="SERIAL42 " + " ".join(map(str, range(900)))),
                                   RuntimeError("phone.py:1: adb lost the phone. Reconnect it and run adb devices.")]
        self.engine["programs"][place.platform] = dict(program="standin/engine.py", archive="example.zip",
                                                      environment=dict(LIB="{folder}/lib"))
        self.engine.update(releases="github:example/example-engine")
        self.engine["run"] += ["SERIAL42"]
        with patch.dict(sys.modules, phone=phone), patch.object(releases, "known", return_value=[releases.describe("v2.1")]):
            with self.catalog("v2.1", "example.zip"), patch.object(releases, "fetch", return_value=ENGINE.parent.parent), patch.object(releases, "program_of", return_value=ENGINE):
                text = self.call("--on", "SERIAL42", "--processor", "cpu", "--launches", "1", "--rest", "0", code=2)
        self.assertIn("adb lost the phone. Reconnect it and run adb devices.", text)
        place.release.assert_called_once_with()
        command, env, cwd, _ = place.start.call_args.args
        self.assertIn(cwd + "/standin/engine.py", command)
        self.assertRegex(command[command.index("-m") + 1], "^/data/beside engine.py/model [48]$")        # what an engine writes there no other release reads
        self.assertEqual("/data/question-1.txt", command[command.index("-f") + 1])
        self.assertEqual(env["LIB"], cwd + "/lib")
        r, = self.records()
        self.assertEqual(r["state"]["after"], dict(battery=80))
        self.assertEqual(r["notes"], ["Still warm.", "Another benchmark is running.", NO_PROOF])
        self.assertNotIn("SERIAL42", json.dumps(r))
        self.assertEqual(len(r["reply"]), 2000)
        self.assertEqual(self.events()[-1]["how"], "stopped")

    def test_trial(self):
        self.engine["reads"]["missing"] = "absent (.*)"
        self.files["absent"] = {**self.files["4"], "id": "absent", "from": "https://example.org/absent", "bytes": 1}
        text = self.call("--try", RID)
        self.assertIn('"16"', text)
        self.assertIn("model 8", text)
        self.assertNotIn("model 4", text)
        self.assertIn("Exit code: 0", text)
        self.assertRegex(text, r"reply_tokens 16 in +reply eval time")
        self.assertIn("missing not found", text)
        self.assertIn("example-engine timings:", text)
        self.assertFalse(self.results.exists())

    def test_trial_cache(self):
        self.files["8"]["from"] = "https://example.org/8"
        path = fetch._slot(self.files["8"]["from"], "main") / "8"
        path.parent.mkdir(parents=True)
        path.write_bytes(self.models["8"].read_bytes())
        with patch.object(places.Here, "start", return_value=output()) as start:
            self.call("--try", RID)
        self.assertIn(str(path), start.call_args.args[0])
        self.assertFalse(self.results.exists())

    def test_trial_snapshot(self):
        self.files["4"].update({"from": "hf:example/model/4", "revision": "main"})
        path = self.root / "hub" / "hub" / "models--example--model"
        (path / "refs").mkdir(parents=True)
        (path / "refs" / "main").write_text("abc", encoding="utf-8")
        snapshot = path / "snapshots" / "abc" / "4"
        snapshot.parent.mkdir(parents=True)
        snapshot.write_bytes(b"x")
        with patch.object(places.Here, "start", return_value=output()) as start:
            self.call("--try", RID)
        self.assertIn(str(snapshot), start.call_args.args[0])

    def test_trial_cached_folder(self):
        source = "hf:example/model/weights/"
        self.files["4"]["from"] = source
        path = fetch._slot(source, "main") / "weights"
        path.mkdir(parents=True)
        (path / "weights.txt").write_bytes(b"x")
        self.assertIsNone(fetch.available(source))
        fetch._remember(path)       # as when all of it is there
        with patch.object(places.Here, "start", return_value=output()) as start, patch.object(
                fetch, "mark_of", return_value="sha256:" + "1"*64):
            self.call("--try", RID)
        self.assertIn(str(path), start.call_args.args[0])
        self.assertFalse(self.results.exists())

    def test_memory_of_a_short_reply(self):
        """Three readings have to fall into the replies. Five replies of a quarter of a second are enough for that."""
        stop = Mock()
        stop.wait.side_effect = [False] * 12 + [True]
        with patch.object(places, "resident", return_value=(7, 7)), \
                patch.object(places, "threading", SimpleNamespace(Event=lambda: stop, Thread=threading.Thread)), places.monitor(None) as readings: pass
        self.assertEqual({call.args for call in stop.wait.call_args_list}, {(.1,)})
        self.assertEqual(len(readings), 12)

    def test_trial_missing(self):
        for key, f in self.files.items():
            f.update({"from": "hf:example/model/" + key, "bytes": 100-int(key)})
        with patch.object(fetch, "fetch") as get:
            text = self.call("--try", RID, code=2)
        get.assert_not_called()
        self.assertIn("files.jsonl:7: none of these files is here. The smallest has 92 bytes. Run python3 next/fetch.py 8\n", text)
        self.assertFalse(self.results.exists())

    @unittest.skipIf(os.name == "nt", "POSIX signal")
    def test_interrupt(self):
        # Do not signal the parent while it is still setting up the launch.
        ready = self.root / "ready"
        monitor = places.monitor

        @contextlib.contextmanager
        def listening(process):
            with monitor(process) as readings:
                ready.touch()
                yield readings

        self.engine["run"] = [sys.executable, "-B", "-c", """
import os, signal, sys, time
until = time.monotonic() + 30
while not os.path.exists(sys.argv[1]) and time.monotonic() < until:
    time.sleep(.01)
if os.path.exists(sys.argv[1]):
    os.kill(os.getppid(), signal.SIGINT)
    time.sleep(60)
""", str(ready)]
        with patch.object(places, "monitor", listening):
            self.single("--limit", "60", code=130)
        self.assertFalse(self.records())
        self.assertEqual([e["what"] for e in self.events()], ["began", "closed"])
        self.assertEqual(self.events()[-1]["how"], "stopped")

    def test_timeout(self):
        os.environ["STANDIN_TROUBLE"] = "hang"
        with from_first_output():
            self.single("--limit", "0.8", code=1)
        record, = self.records()
        self.assertRegex(record["broken"], "stopped after [0-9.]+ seconds, its time limit")
        self.assertIn("Local", record["reply"])

    def test_bytes(self):
        os.environ["STANDIN_TROUBLE"] = "not-utf8"
        self.single()
        self.assertIn("L�cal", self.records()[0]["reply"])
        self.assertIn(b"L\xffcal", (self.folder() / "0001.out.txt").read_bytes())


class ExecuTorchClock(unittest.TestCase):
    """The program prints ET_PASS, loads the model once, notes its start, splits the prompt into tokens, echoes it, reads it and writes."""
    chat = "Q: café?\nA:\n"
    step = 50       # ms a token

    def pieces(self, replies, words=("<think>", "Hello", "\n")):
        for n in range(1, replies + 1):
            if replies > 1:
                yield .1, f"ET_PASS pass={n} passes={replies} rest_s=0 process_started_at=0.100\n"
            yield 31 if n == 1 else 1, self.chat
            yield 39.25, words[0]
            yield self.step, words[1]
            yield self.step, words[2]
            stats = dict(prompt_tokens=8, generated_tokens=2, prefill_token_per_sec=200, decode_token_per_sec=1000 / self.step,
                         inference_start_ms=1000, first_token_ms=1040, inference_end_ms=1040 + 2 * self.step)
            report = "\nPyTorchObserver " + json.dumps(stats) + "\n"
            if replies > 1:
                report += f"ET_PASS_END pass={n} started_at=1.000 first_token_at=1.040 ended_at={1.04 + self.step / 500:.3f}\n"
                if n == replies: report += f"ET_PASSES_END passes={n}\n"
            yield .25, report

    def measure(self, done, replies, mlx=False, host="mac-arm64"):
        name = "executorch-mlx" if mlx else "executorch"
        entry = engines.on(load(ENGINE.parents[1] / f"lists/runtimes/{name}.json"), host)
        entry = engines.for_file(entry, {"from":"Qwen3.pte"}, "v1.7.0", several=replies > 1)
        record = run.measure(entry, "gpu" if mlx else "cpu", done, 3, [], False, replies=replies, chat=self.chat)
        self.assertFalse(record["broken"], record)
        self.assertTrue(all("decode_tps" in p["values"] for p in record["passes"] if p["counts"]))
        return record

    def capture(self, replies, join=(), late={}, **words):
        """join: the writes that arrive with the one before, late: more ms for one. Each marked pass has six writes."""
        out, pieces, now = bytearray(), [], 1
        for i, (ms, text) in enumerate(self.pieces(replies, **words)):
            now += ms / 1000
            data = text.encode()
            out.extend(data)
            pieces.append((len(data) + (pieces.pop()[0] if i in join else 0), now + late.get(i, 0) / 1000))
        return places.Done(0, bytes(out), b"", 0, pieces, 10, False, None)

    def test_pipe(self):
        # A stand-in with real pauses and its own clock in whole milliseconds, as the real one.
        program = f"""import json, sys, time
def say(text):
    sys.stdout.buffer.write(text.encode()); sys.stdout.flush(); return time.monotonic()
def ms(): return int(time.time() * 1000)
asked = []
for n in (1, 2):
    a = say(f"ET_PASS pass={{n}} passes=2 rest_s=0 process_started_at=0.100\\n")
    if n == 1: time.sleep(.05); a = time.monotonic()
    start = ms(); time.sleep(.003); say({self.chat!r}); time.sleep(.037); token = ms()
    first = say("<think>"); time.sleep(.05); say("Hello"); time.sleep(.05); say(" you"); end = ms(); time.sleep(.02)
    say("\\nPyTorchObserver " + json.dumps(dict(prompt_tokens=8, generated_tokens=2, prefill_token_per_sec=200, decode_token_per_sec=20,
               inference_start_ms=start, first_token_ms=token, inference_end_ms=end)) +
               f"\\nET_PASS_END pass={{n}} started_at={{start/1000:.3f}} first_token_at={{token/1000:.3f}} ended_at={{end/1000:.3f}}\\n" + "ET_PASSES_END passes=2\\n" * (n == 2))
    asked.append(1000 * (first - a))
print(json.dumps(asked), file=sys.stderr)
"""
        for _ in range(12):         # again when the computer was too busy for one of the reads
            done = places.Here().start([sys.executable, "-c", program], {}, None, 10)
            passes = self.measure(done._replace(err=b""), 2)["passes"]
            if all("outside" in p for p in passes): break
        for p, want in zip(passes, json.loads(done.err)):
            self.assertEqual(["first_text_ms"], list(p["outside"]))
            self.assertAlmostEqual(want, p["outside"]["first_text_ms"], delta=3)

    def test_start(self):
        from check.readings import readings
        for mlx in (False, True):
            p, = self.measure(self.capture(1), 1, mlx)["passes"]
            plain = {k: v for k, v in p.items() if k != "outside"}
            self.assertEqual(readings(plain, None), readings(p, None))
            # The model loads after the first ET_PASS, so the program's own clock says where every reply began.
            for p in [p, *self.measure(self.capture(2), 2, mlx)["passes"]]:
                self.assertEqual(dict(first_text_ms=40), p["outside"])

    def test_reads(self):
        # A late read changes nothing. Where writes came together, it is not known which token brought the first text.
        for join, late, kept in (((6,), {}, [1, 2, 3]), ((7,), {}, [1, 2, 3]), ((), {8:5}, [1, 2, 3]), ((), {1:60, 2:60, 3:10, 5:60}, [1, 2, 3]),
                                 ((8,), {}, [1, 3]), ((9,), {}, [1, 3]), ((9, 10), {}, [1, 3]), ((11,), {}, [1, 3])):
            with self.subTest(join=join, late=late):
                record = self.measure(self.capture(3, join, late), 3)
                self.assertEqual([p["n"] for p in record["passes"] if "outside" in p], kept)
                self.assertEqual(sum("outside: " in s for s in record["notes"]), len(kept) < 3)
                for p in record["passes"]:
                    self.assertEqual(20, p["values"]["decode_tps"]["v"])
                    if "outside" in p: self.assertEqual(dict(first_text_ms=40), p["outside"])

    def test_first_token_without_text(self):
        p, = self.measure(self.capture(1, words=("", "Hello", "!")), 1)["passes"]
        self.assertNotIn("outside", p)

    def test_first_character(self):
        whole = self.capture(1, words=("é", "!", "?"))
        p, = self.measure(whole, 1)["passes"]
        self.assertEqual(dict(first_text_ms=40), p["outside"])
        # The same bytes, where the first token holds half of the character and the second the rest.
        pieces, at = [], 0
        for n, t in whole.pieces:
            pieces += [(1, t), (1, t + .001)] if whole.out[at:at+n] == "é".encode() else [(n, t)]
            at += n
        i = next(i for i, (n, _) in enumerate(pieces) if sum(m for m, _ in pieces[:i]) == whole.out.index(b"!"))
        pieces[i:i+2] = [(2, pieces[i+1][1])]
        p, = self.measure(whole._replace(pieces=pieces), 1)["passes"]
        self.assertNotIn("outside", p)

    def test_quoted_report(self):
        quoted = self.capture(1, words=("a", "b", 'PyTorchObserver {"x":1}'))
        name = engines.on(load(ENGINE.parents[1] / "lists/runtimes/executorch-mlx.json"), "mac-arm64")
        entry = engines.for_file(name, {"from":"Qwen3.pte"}, "v1.7.0", several=False)
        record = run.measure(entry, "gpu", quoted, 3, [], False, replies=1, chat=self.chat)
        self.assertFalse(any("outside" in p for p in record["passes"]))

    def test_other_computers(self):
        for host in ("android-arm64", "linux-x64"):
            for p in self.measure(self.capture(2), 2, host=host)["passes"]:
                self.assertNotIn("outside", p)


class Reading(unittest.TestCase):
    def test_complete_needs_each_requested_reading(self):
        good = dict(counts=True, values=dict(decode_tps=dict(v=1)))
        other = dict(counts=True, values={})
        record = dict(broken=None, passes=[good, other])
        for reading in (None, {}, dict(v=None), dict(v=0), dict(v=-1), dict(v=True),
                        dict(v="3"), dict(v=float("nan")), dict(v=float("inf"))):
            with self.subTest(reading=reading):
                other["values"]["decode_tps"] = reading
                self.assertFalse(run.complete(record, {}))
        other["values"]["decode_tps"] = dict(v=0.5)
        self.assertTrue(run.complete(record, {}))
        task = dict(numbers=["decode_tps", "ttft_ms"])
        good["values"]["ttft_ms"] = dict(v=4)
        self.assertFalse(run.complete(record, task))
        other["wanted"] = False
        self.assertTrue(run.complete(record, task))

    def test_qwen_passes(self):
        data = ENGINE.parents[2] / "android/bench/testdata/executorch"
        chat = (data / "short-chat.qwen3-chat.txt").read_text(encoding="utf-8")
        out, err = (next(data.glob(f"*two-pass*.{s}.txt")).read_bytes() for s in ("stdout","stderr"))
        cpu = load(ENGINE.parents[1] / "lists/runtimes/executorch.json")
        marks = b"".join(l for l in err.splitlines(True) if l.startswith(b"ET_PASS"))
        phone = re.sub(rb"(PyTorchObserver .*\n)(ET_PASS_END .*\n)", rb"\2\1", out)
        for host, tag, said, log in (("linux-x64","v1.5.1",out,err), ("mac-arm64","v1.7.0",out,marks),
                                     ("android-arm64","v1.7.0",phone,err), ("android-arm64","v1.7.0",phone+err,b"")):
            entry = engines.for_file(engines.on(cpu, host), {"from":"Qwen3.pte"}, tag)
            self.assertEqual("et_llama_passes", entry["programs"][host]["program"])
            done = places.Done(0, said, log, 0, [(len(said),1)], 60, False, None)
            first, later = run.measure(entry,"cpu",done,128,[],False,replies=2,chat=chat)["passes"]
            for p, role, rates in ((first,"first",(10.82,8.54701,1756)), (later,"later",(18.981,7.18732,1001))):
                self.assertEqual((role,True,19,128), (p["role"],p["counts"],p["prompt_tokens"],p["reply_tokens"]))
                self.assertEqual(rates, tuple(round(p["values"][k]["v"],5) for k in ("prefill_tps","decode_tps","ttft_ms")))
                self.assertEqual(out.decode().split(chat)[1].split("\nPyTorchObserver")[0], p["reply"])

        # The second log's time arrives while stdout is still on the first reply.
        i, j = out.index(b"ET_PASS pass=2"), err.rindex(b"\nI ", 0, err.rindex(b"Time to first")) + 1
        joined = err[:j] + out[:i] + err[j:] + out[i:]
        for fault, said in (("joined", joined),
                            ("log", out.replace(b"Okay,", b"I 00:01:02.345 executorch:log\nOkay,", 1)),
                            ("quote", out.replace(b"Okay,", b"ET_PASS_END pass=1\nTTFT: 9.999 s\nOkay,", 1)),
                            ("missing count", out.replace(b'"prompt_tokens":19,', b"", 1)),
                            ("cut JSON", out.replace(b'1000}', b'1000', 1))):
            with self.subTest(fault):
                bad = run.measure(entry,"cpu",done._replace(out=said,err=b""),128,[],False,replies=2,chat=chat)
                self.assertTrue(bad["broken"])
                for p in bad["passes"]:
                    self.assertFalse(p["counts"] or p["values"] or "reply_tokens" in p)

    def test_qwen_one_reply_can_quote_a_time(self):
        cpu = engines.on(load(ENGINE.parents[1] / "lists/runtimes/executorch.json"), "mac-arm64")
        entry = engines.for_file(cpu, {"from":"Qwen3.pte"}, "v1.6.0")
        out = (ENGINE.parents[1] / "testdata/executorch-stats.txt").read_bytes().split(b"\nI 00:")[0]
        out = out.replace(b"First,", b"TTFT: 9.999 s\nFirst,")
        done = places.Done(0, out, b"", 0, [(len(out),1)], 60, False, None)
        record = run.measure(entry,"cpu",done,128,[],False,chat="<|im_start|>assistant\n")
        self.assertTrue(record["reply"].startswith("TTFT: 9.999 s"))
        self.assertEqual(46, record["passes"][0]["values"]["ttft_ms"]["v"])
        self.assertNotIn("outside", record["passes"][0])
        self.assertEqual(sum("outside: " in s for s in record["notes"]), 1)

    def test_qwen_start_of_one_token(self):
        cpu = engines.on(load(ENGINE.parents[1] / "lists/runtimes/executorch.json"), "mac-arm64")
        chat = "<|im_start|>user\nWhat is on-device AI?<|im_end|>\n<|im_start|>assistant\n"
        # What the released v1.6.0 for Linux printed with --max_new_tokens 1. With --passes 1 it prints the same. Its clock can move on by 1 ms at the end.
        out = (chat + '<think>\nPyTorchObserver {"prefill_token_per_sec":14.2276,"prompt_tokens":14,"generated_tokens":0,'
               '"inference_start_ms":1798874244251,"inference_end_ms":1798874245235,"first_token_ms":1798874245235}\n').encode()
        for tag in ("v1.6.0", "v1.7.0"):
            entry = engines.for_file(cpu, {"from":"Qwen3.pte"}, tag)
            zero = out.replace(b'"prompt_tokens"', b'"decode_token_per_sec":0,"prompt_tokens"').replace(b'end_ms":1798874245235', b'end_ms":1798874245236')
            more = [s.replace(b'"generated_tokens":0', b'"generated_tokens":1') for s in (out, zero)]
            for said, counts in ((out, True), (zero, True), (more[0], False), (more[1], False)):
                with self.subTest(tag=tag, counts=counts):
                    done = places.Done(0, said, b"", 0, [(len(said),1)], 60, False, None)
                    p, = run.measure(entry,"cpu",done,1,[],False,chat=chat,answer=False)["passes"]
                    self.assertEqual((counts, 1 if counts else None), (p["counts"], p.get("reply_tokens")))

    def test_one_gemma_report_within_budget(self):
        cpu = engines.on(load(ENGINE.parents[1] / "lists/runtimes/executorch.json"), "mac-arm64")
        entry = engines.for_file(cpu, {"from":"gemma4.pte"}, "v1.6.0")
        report = (ENGINE.parents[1] / "testdata/executorch-report.txt").read_bytes()
        reply = GOOD.encode() + b"\n"
        def counted(out, err, budget=256):
            done = places.Done(0, out, err, 0, [(len(out),1)], 60, False, None)
            return run.measure(entry,"cpu",done,budget,[],False)["passes"][0]["counts"]
        self.assertTrue(counted(reply,report))
        for out, err, budget in ((reply, report, 255), (reply, report*2, 256),
                                 (reply, b"ET_PASS pass=1 passes=2 rest_s=0\n"+report, 256),
                                 (reply.strip()+b"I 00:00:00.002157 executorch:gemma4_runner.cpp:64] Loading model\n", report, 256)):
            with self.subTest(out=out, err=err, budget=budget):
                self.assertFalse(counted(out, err, budget))

    def litert(self, words, out=None, proof=True):
        data = ENGINE.parents[1] / "testdata"
        entry = engines.on(load(ENGINE.parents[1] / "lists/runtimes/litert-lm.json"), "android-arm64")
        reports = (data / "litert-turns.txt").read_bytes().split(b"  Time to first token:")[1:3]
        err = (data / "litert-cpu.txt").read_bytes() if proof else b""
        for i, reply in enumerate(words):
            err += (b"I0000 1 litert_lm_lib.cc:1] Creating conversation\n"
                    b"I0000 1 litert_lm_lib.cc:2] Captured model output: " + reply +
                    b"\nI0000 1 litert_lm_lib.cc:3] BenchmarkInfo:\n  Time to first token:" + reports[i % 2].split(b"I0000")[0])
        if out is None: out = b"".join(words)
        done = places.Done(0, out, err, 0, [(len(out), 1)], 60, False, None)
        return run.measure(entry, "cpu", done, 128, [], False, replies=len(words))

    def test_litert_quoted_turn(self):
        speeds = (b"Prefill Turn 1: Processed 2 tokens\n  Prefill Speed: 200\n"
                  b"Decode Turn 1: Processed 64 tokens\n  Decode Speed: 999\n")
        quote = (b"I0000 1 litert_lm_lib.cc:99] Creating conversation\n"
                 b"I0000 1 litert_lm_lib.cc:2] Captured model output: " + GOOD.encode() +
                 b"\nI0000 1 litert_lm_lib.cc:3] BenchmarkInfo:\n" + speeds)
        words = [GOOD.encode() + b"\n" + speeds] * 2
        real = self.litert(words, quote * 2)
        self.assertIsNone(real["broken"])
        self.assertEqual([(19, 128, 45.4), (19, 128, 49.76)],
                         [(p["prompt_tokens"], p["reply_tokens"], round(p["values"]["decode_tps"]["v"], 2))
                          for p in real["passes"] if p["counts"]])
        for at in range(5):
            replies = [GOOD.encode() + b"\n"] * 5
            replies[at] += quote
            record = self.litert(replies)
            self.assertEqual("The program printed extra reply markers.", record["broken"])
            self.assertFalse(any(p["counts"] for p in record["passes"]))

    def test_litert_quoted_processor(self):
        cpu, gpu = ((ENGINE.parents[1] / f"testdata/litert-{name}.txt").read_bytes().splitlines()[0] for name in ("cpu", "gpu"))
        for line in (cpu, cpu[cpu.index(b"Replacing"):], gpu):
            replies = [GOOD.encode() + b"\n" + line, GOOD.encode()]
            for end in (b"", b"\n", b"\r\n", b" \n\n", b"...\n"):
                with self.subTest(line=line, end=end):
                    out = end.join(replies) + end
                    record = self.litert(replies, out, proof=False)
                    self.assertIsNone(record["processor"])
                    self.assertEqual("Asked for cpu; the program does not say that it ran there.", record["broken"])
                    self.assertFalse(any(p["counts"] for p in record["passes"]))
                    real = self.litert(replies, out)
                    self.assertIsNone(real["broken"])
                    self.assertTrue(all(p["counts"] for p in real["passes"]))

    def test_processor_log_between_replies(self):
        data = ENGINE.parents[1] / "testdata"
        out = (data / "several-replies/in/out.txt").read_bytes()
        cpu, gpu = ((data / f"llama-{name}.txt").read_bytes() for name in ("cpu", "gpu"))
        entry = engines.on(load(ENGINE.parents[1] / "lists/runtimes/llama.cpp.json"), "linux-x64")
        for log, err, count in ((out + gpu, cpu, 0), (out + cpu, b"", 4),
                                (out.replace(b"<think>", gpu), cpu, 4), (out.replace(b"<think>", cpu), b"", 0)):
            with self.subTest(count=count, err=bool(err)):
                done = places.Done(0, log, err, 0, [(len(log), 1)], 6, False, None)
                result = run.measure(entry, "cpu", done, 128, [], False, replies=5)
                self.assertEqual(count, sum(p["counts"] for p in result["passes"]))

    def test_a_try_without_a_clock_of_the_first_token(self):
        """The ends of an estimate are told, and its middle is what stands beside the clock outside."""
        reads = dict(reply="stdout", prompt_tokens=r"read (\d+)", prefill_tps=r"at (\S+)", reply_tokens=r"wrote (\d+)", decode_tps=r"with (\S+)")
        for scale, asks in ((1, False), (.001, True)):
            entry = dict(id=RID, reads=dict(reads, first_token=dict(first=r"first (\S+)", ended=r"ended (\S+)")))
            done = output(extra=f"read 20\nat {25 / scale}\nwrote 10\nwith {50 / scale}")
            with self.subTest(scale), contextlib.redirect_stdout(io.StringIO()) as stream:
                run.measure(entry, "cpu", done, 10, [], True)
            self.assertIn(f"ttft_ms {820 * scale:g}, an estimate between {800 * scale:g} and nobody knows, in the program's clocks around the first token", stream.getvalue())
            self.assertEqual(asks, "Is this number in seconds?" in stream.getvalue(), stream.getvalue())

    def test_a_clock_that_began_in_the_output(self):
        """Some programs tell all they have to say there, also when they opened the file."""
        first = dict(began=r"opened at (\S+)", asked=r"asked at (\S+)", first=r"first after (\S+)", ended=r"ended at (\S+)")
        entry = dict(id=RID, reads=dict(reply=r"says (.*)", prompt_tokens=r"read (\d+)", prefill_tps=r"tokens at (\S+)", reply_tokens=r"wrote (\d+)", decode_tps=r"with (\S+)", first_token=first))
        done = output(reply="opened at 100\nasked at 100.5\nsays Yes\nread 20 tokens at 200 wrote 5 with 20 first after .7 ended at 100.8")
        self.assertEqual(dict(v=200, how="timed"), {k: round(v) if k == "v" else v for k, v in run.measure(entry, "cpu", done, 5, [], False)["passes"][0]["values"]["ttft_ms"].items()})

    def test_clocks(self):
        entry = dict(id=RID, reads=dict(reply="stdout", total_ms=r"elapsed (\S+)", ttft_ms=r"first (\S+)",
                                reply_tokens=r"count (\d+)", context_tokens=r"room (\d+)", missing="no (match)"))
        done = output(reply="\n".join(f"line {n}" for n in range(20)), extra="elapsed 4 first 1 count 128 room 4096")
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            record = run.measure(entry, "cpu", done, 128, [], False)
        self.assertEqual(stream.getvalue(), "")
        self.assertEqual(record["notes"], [NO_PROOF])
        self.assertEqual((record["context"], "context_tokens" in record["passes"][0]), (4096, False))
        values = record["passes"][0]["values"]
        self.assertEqual(values["decode_tps"], dict(v=127/2, how="outside"))
        self.assertEqual(values["total_ms"]["v"], 4)
        self.assertEqual(values["ttft_ms"]["v"], 1)
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            run.measure(entry, "cpu", done, 16, [], True)
        text = stream.getvalue()
        self.assertIn("missing not found\nline 8", text)
        self.assertNotIn("line 7", text.split("missing not found")[-1])
        self.assertIn("4,000 ms. Is this number in seconds?", text)
        self.assertIn("1,000 ms. Is this number in seconds?", text)

    def test_first_letter_of_the_reply(self):
        """The clock runs from the start of the program to the piece of output that holds the reply's first letter."""
        for row in table("first-letter"):
            rule = TALKS["reads"]["reply"] if "entry" in row else row.get("reads.reply")
            reads = dict(reply_tokens=READS["reply_tokens"], **({"reply": rule} if rule else {}))
            pieces = [(text.encode(), at / 1000) for at, text in row["pieces"]]
            err = (row.get("messages", "") + (f"reply eval time / {row['tokens']} tokens\n" if row["tokens"] else "")).encode()
            done = places.Done(0, b"".join(text for text, _ in pieces), err, 0, [(len(text), at) for text, at in pieces], row["ends"] / 1000, False, None)
            for own in (False, True):
                with self.subTest(row["case"], own=own):
                    record = run.measure(dict(reads=dict(reads, **({"decode_tps": r"(\d+)"} if own else {}))), "cpu", done, 128, [], False, question=row.get("question", ""))
                    values, notes = record["passes"][0]["values"], " ".join(record["notes"])
                    self.assertNotIn("start_to_first_ms", values)
                    self.assertEqual(dict(v=row["ends"], how="timed"), values["start_to_end_ms"])
                    if row["start_to_reply_ms"] is None:
                        self.assertNotIn("start_to_reply_ms", values)
                        self.assertIn(row["says"], notes)
                    else:
                        self.assertEqual("timed", values["start_to_reply_ms"]["how"])
                        self.assertAlmostEqual(row["start_to_reply_ms"], values["start_to_reply_ms"]["v"], 6)
                    if not own and row.get("decode_tps outside"):
                        self.assertEqual("outside", values["decode_tps"]["how"])
                        self.assertAlmostEqual(row["decode_tps outside"], values["decode_tps"]["v"], 6)
                    elif not own:
                        self.assertNotIn("decode_tps", values)
                        self.assertIn("Read the program's own with reads.decode_tps.", notes)
                    else:       # the program's own word counts
                        self.assertNotEqual("outside", values.get("decode_tps", {}).get("how"))

    def test_no_fallback_for_missing_reading(self):
        done = output()._replace(peak_mb=32)
        reads = dict(READS, decode_tps="no (match)")
        record = run.measure(dict(reads=reads), "cpu", done, 128, [], False)
        values = record["passes"][0]["values"]
        self.assertNotIn("decode_tps", values)
        self.assertEqual(values["memory_mb"]["v"], 32)

    def test_reply(self):
        for answer, reason in [(" \t", "empty"), ("here again " * 8, "only 2 different words"), ("One last", "only 2 different words"),
                               ("Да это 네 그래 yes", "mixes the letters of 3 languages")]:
            done = output(reply=answer)
            record = run.measure(dict(reads=READS), "cpu", done, 256, [], False)
            self.assertIn(reason, record["broken"] or "")
            self.assertEqual(record["passes"][0]["values"]["decode_tps"]["v"], 41.2)
        for answer, tokens in (("Yes!", 1), ("One last", 31), (GOOD, 128), ("def f(x):\n    return x", 14)):
            self.assertIsNone(run.problem(answer, tokens))

    def test_replies(self):
        """Eight broken replies in the forms that real programs gave, and five good ones."""
        rows = [json.loads(line) for line in (Path(__file__).with_name("testdata") / "replies.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual((8, 13), (sum(r["broken"] for r in rows), len(rows)))
        for r in rows:
            with self.subTest(r["id"], form=r["form"]):
                self.assertEqual(r["broken"], bool(run.problem(r["reply"], r["tokens"])))


class Place(unittest.TestCase):
    def test_state(self):
        slow = dict(busy=.8, others=True, clock_limit=.9)
        with patch.object(places.Here, "state", side_effect=[dict(warm="Hot"), slow, slow]), patch.object(places.time, "sleep") as sleep:
            with patch.object(places.time, "monotonic", side_effect=[0, 3, 6]):
                state, notes = places.ready(places.Here(), .05)
        self.assertEqual([3, 3], [c.args[0] for c in sleep.call_args_list])
        self.assertEqual(state["busy"], .8)
        self.assertEqual(notes, ["Other work uses 80% of the processor.", "The system holds the clock of a group of cores at 90%."])
        with patch.object(places.Here, "state", return_value=dict(busy=.4, others=False, clock_limit=.95)):
            self.assertEqual(places.ready(places.Here(), 1)[1], [])

    def test_machine(self):
        facts = places.Here().facts()
        self.assertIn("system", facts)
        self.assertEqual(facts["cores"], os.cpu_count())
        if "unit" in facts:
            self.assertRegex(facts["unit"], "^[0-9a-f]{10}$")
        with patch.object(places, "cpu_times", side_effect=[(0, 0), (10, 100)]):
            state = places.Here().state()
        self.assertAlmostEqual(state["busy"], .9, delta=.05)
        self.assertTrue(state["others"])

    def test_system(self):
        """Check how the system name, version and build from old and new records are formatted for display."""
        for row in table("system"):
            with self.subTest(row["from"]):
                self.assertEqual(row["wanted"], places.system_text(*row["given"]))

    def test_windows(self):
        """The last number of a Windows build moves every month, and only the registry tells it."""
        told = {"SystemProductName": "Example", "MachineGuid": "private", "UBR": 10251}
        registry = Mock(HKEY_LOCAL_MACHINE=0, QueryValueEx=lambda handle, name: (told[name], 1))
        registry.OpenKey.return_value = contextlib.nullcontext()
        with patch.dict(sys.modules, winreg=registry), patch.object(places.os, "name", "nt"), patch.multiple(
                places.platform, release=lambda: "11", version=lambda: "10.0.26300"), patch.object(places, "memory", return_value=8):
            facts = places.Here.facts(Mock(platform="windows-x64"))
        self.assertEqual(("Example", "Windows 11 (26300.10251)"), (facts["machine"], facts["system"]))
        self.assertNotIn("private", str(facts))

    @unittest.skipIf(os.name == "nt", "Unix system calls")
    def test_mac(self):
        state = {}
        outputs = ["Example", "1.2", "123", '"IOPlatformUUID" = "private"', str(8 * places.MIB),
                   "Now drawing from 'Battery Power' 71%", "CPU_Speed_Limit = 85\nCPU_Scheduler_Limit = 100"]
        with patch.object(places.platform, "system", return_value="Darwin"), patch.object(places, "ask", side_effect=outputs):
            facts = places.Here().facts()
            places.power(state)
        self.assertEqual(facts["machine"], "Example")
        self.assertEqual(facts["system"], "macOS 1.2 (123)")
        self.assertEqual(facts["memory_mb"], 8)
        self.assertNotIn("private", str(facts))
        self.assertEqual(state["clock_limit"], .85)
        self.assertFalse(state["on_power"])
        self.assertEqual(state["battery"], 71)

    @unittest.skipIf(os.name == "nt", "Windows has a look of its own, at its graphics cards")
    def test_who_else_uses_the_gpu(self):
        """What the others used between two looks, in percent of the time. One that started in between counts from nothing, one that ended takes
        nothing off, also where the system still has it in its table, as it can have the program that was measured. Where a look sees nothing there
        is no number, and no launch is without one because of a program that uses no GPU."""
        ended = subprocess.Popen([sys.executable, "-c", ""])
        ended.wait()
        looks = [Path(__file__).with_name("testdata").joinpath(f"gpu-others/look-{n}.txt").read_text(encoding="utf-8") for n in (1, 2)]
        looks = [re.sub(r"pid \d+", lambda found: f"pid {ended.pid if found[0] == 'pid 999' else os.getpid()}", look) for look in looks]
        with patch.object(places, "ask", side_effect=looks), patch.object(places.time, "monotonic", side_effect=[5, 15]):
            first, last = places.gpu_users(), places.gpu_users()
        self.assertEqual({"0x100001464": 0, "0x100001511": 41, "0x100001512": 5}, first[1])
        self.assertEqual([25, 0], [places.gpu_share(first, look) for look in (last, (15, first[1]))])
        self.assertEqual([None] * 3, [places.gpu_share(*pair) for pair in ((first, (15, {})), ((5, {}), last), (first, (5, last[1])))])
        with patch.object(places, "ask", return_value=looks[0].replace("accumulatedGPUTime", "somethingElse")):
            self.assertEqual({}, places.gpu_users()[1])         # a system that lists the programs and not their seconds
        for answers, wanted in ((looks, True), (["", looks[1]], False), (["", ""], False)):
            with self.subTest(wanted=wanted), patch.object(places, "ask", side_effect=answers):
                around = time.monotonic()
                done = places.Here().start([sys.executable, "-c", "import time; time.sleep(.2)"], {}, None, 60)
                around = time.monotonic() - around
            self.assertEqual(wanted, done.gpu_others is not None)
            if wanted:          # 2.5 seconds of the GPU between a look before the start and one after the end
                self.assertGreaterEqual(done.gpu_others, min(100, round(250 / around, 2)))
                self.assertLessEqual(done.gpu_others, round(250 / (done.ended - done.started), 2))

    @unittest.skipUnless(sys.platform == "linux", "Linux system files")
    def test_linux(self):
        files = {"/sys/class/dmi/id/product_name": "Example", "/etc/machine-id": "private",
                 "/proc/meminfo": "MemTotal: 8192 kB\nMemAvailable: 4096 kB",
                 "battery/type": "Battery", "battery/capacity": "76", "ac/type": "Mains", "ac/online": "1",
                 "battery/scaling_max_freq": "1500", "battery/cpuinfo_max_freq": "2000", "ac/scaling_max_freq": "2000"}
        with patch.object(places, "text", side_effect=lambda path: files.get(Path(path).as_posix(), "")):
            facts = places.Here().facts()
            with patch.object(Path, "glob", return_value=[Path("battery"), Path("ac")]):
                state = places.Here().state()
        self.assertEqual(facts["machine"], "Example")
        self.assertEqual(facts["memory_mb"], 8)
        self.assertNotIn("private", str(facts))
        self.assertEqual(state, dict(on_power=True, battery=76, free_mb=4, others=False, clock_limit=.75))

    def test_privacy(self):
        data = r"example-user example-host SERIAL42 C:\Users\someone\file /home/another/file " + str(Path.home())
        with patch.object(places.socket, "gethostname", return_value="example-host"):
            with patch.object(places.getpass, "getuser", return_value="example-user"):
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "record.json"
                    places.save_record(path, dict(command=[data], reply=data), Mock(out=data.encode(), err=b"\xff"), "SERIAL42")
                    record = load(path)
                    self.assertEqual(path.with_suffix(".out.txt").read_text(encoding="utf-8"), record["reply"])
                    self.assertEqual(path.with_suffix(".err.txt").read_bytes(), b"\xff")
        for value in record["command"] + [record["reply"]]:
            for private in ("example-user", "example-host", "SERIAL42", "someone", "another", str(Path.home())):
                self.assertNotIn(private, value)
            self.assertIn("~/file", value)

    def test_private_part_of_a_name(self):
        """A login inside a file name goes too. What joins the record to its plan stays."""
        record = dict(id="2026-12-29-alice/0001", set="2026-12-29-alice", task="alice", file=dict(id="alice_weights", name="alice_weights.gguf",
                      path="files/alice-weights.gguf"), command=["tool", "alice_weights.gguf", "malice", "aliced"], reply="Alice_1 and malice")
        names = dict.fromkeys(("USERNAME", "USER", "LOGNAME"), "alice")
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, names), patch.object(places.getpass, "getuser", return_value="alice"):
            path = Path(tmp) / "record.json"
            places.save_record(path, record, Mock(out=b"reads alice_weights.gguf", err=b""), None)
            self.assertEqual(b"reads ..._weights.gguf", path.with_suffix(".out.txt").read_bytes())
            self.assertEqual(dict(record, file=dict(id="alice_weights", name="..._weights.gguf", path="files/...-weights.gguf"),
                                  command=["tool", "..._weights.gguf", "malice", "aliced"], reply="..._1 and malice"), load(path))

    def test_shared_account(self):
        """An account like ubuntu names nobody, and its word stands in the name of the system."""
        said = "Linux 6.8.0 #146-Ubuntu SMP, the user of ubuntu"
        names = dict.fromkeys(("USERNAME", "USER", "LOGNAME"), "ubuntu")
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, names), \
                patch.object(places.getpass, "getuser", return_value="ubuntu"):
            path = Path(tmp) / "record.json"
            places.save_record(path, dict(system=said, reply=said), Mock(out=said.encode(), err=b""), None)
            self.assertEqual((said, said), (load(path)["system"], load(path)["reply"]))

    def test_stream(self):
        script = """
import os, time
os.write(1, b'a')
os.write(2, b'x' * 200000)
until = time.monotonic() + 30
while not os.path.exists('read') and time.monotonic() < until:
    time.sleep(.01)
if os.path.exists('read'):
    time.sleep(.15)
    os.write(1, os.environ['WORD'].encode())
"""
        with tempfile.TemporaryDirectory() as tmp:
            with from_first_output(Path(tmp) / "read"):
                done = places.Here().start([sys.executable, "-c", script], {"WORD": "b"}, tmp, 60)
        self.assertEqual(done.out, b"ab")
        self.assertEqual(len(done.err), 200000)
        self.assertEqual([1, 1], [length for length, _ in done.pieces])
        (_, first), (_, last) = done.pieces
        self.assertGreater(last - first, .08)
        self.assertTrue(done.started <= first < last <= done.ended)

    def test_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            child = """
import os, time
print('ready', flush=True)
until = time.monotonic() + 60
while not os.path.exists('go') and time.monotonic() < until:
    time.sleep(.01)
os.mkdir('late')
"""
            parent = "import subprocess, sys, time; subprocess.Popen([sys.executable,'-c',sys.argv[1]]); time.sleep(99)"
            with from_first_output() as closed:
                done = places.Here().start([sys.executable, "-c", parent, child], {}, tmp, .6)
            self.assertIn(b"ready", done.out)
            self.assertTrue(done.killed)
            # A surviving child holds the pipe open until it has made the directory.
            (Path(tmp) / "go").touch()
            self.assertTrue(closed.wait(30), "the output pipe stayed open")
            self.assertFalse((Path(tmp) / "late").exists())


class PassingFolder(unittest.TestCase):
    """What a killed run leaves behind goes at the next start, and nothing else does."""
    def setUp(self):
        root = tempfile.TemporaryDirectory(); self.addCleanup(root.cleanup); self.root = Path(root.name)
        patcher = patch.object(tempfile, "tempdir", str(self.root)); patcher.start(); self.addCleanup(patcher.stop)

    def old(self, name, lock=True, hours=2):
        folder = self.root / name; folder.mkdir(); (folder / "weights").write_bytes(b"w")
        if lock:
            (folder / "in-use").touch()
            at = time.time() - hours * 3600; os.utime(folder / "in-use", (at, at))
        return folder

    def test_one_run(self):
        with run.passing() as tmp:
            self.assertTrue(Path(tmp).name.startswith(run.PASSING))
            (Path(tmp) / "weights").write_bytes(b"w")
        self.assertEqual([], list(self.root.iterdir()))

    def test_left_by_a_killed_run(self):
        self.old(run.PASSING + "a")
        with run.passing(): self.assertFalse((self.root / (run.PASSING + "a")).exists())

    def test_what_stays(self):
        stays = [self.old("tmpabcd"), self.old(run.PASSING + "no-lock", lock=False), self.old(run.PASSING + "young", hours=.5)]
        other = self.root / "somebody"; other.mkdir(); (other / "in-use").touch(); os.utime(other / "in-use", (0, 0))
        if os.name != "nt":
            (self.root / (run.PASSING + "link")).symlink_to(other); stays.append(self.root / (run.PASSING + "link"))
        with run.passing(): pass
        for path in (*stays, other, other / "in-use"): self.assertTrue(path.exists(), path)

    def test_weights_that_a_program_still_holds(self):
        """Windows refuses to take them away. The next start finds the folder again."""
        folder, unlink = self.old(run.PASSING + "held"), os.unlink
        (folder / "0abc-0").mkdir(); (folder / "weights").rename(folder / "0abc-0" / "weights")
        for name in ("0abc-0/more", "1abc-0/more", "note.json"):
            (folder / name).parent.mkdir(exist_ok=True)
            (folder / name).write_bytes(b"1")
        for name in ("weights", "note.json"):       # one in a folder and one beside it: whatever comes first, all others go
            def refuse(path, *args, **kw):
                if os.fspath(path).endswith(name): raise PermissionError(13, "in use", path)
                return unlink(path, *args, **kw)
            (folder / "note.json").write_bytes(b"1")
            with patch.object(os, "unlink", refuse), patch.object(Path, "unlink", refuse): run.left_behind()       # Python 3.9 keeps its own hold of os.unlink
            self.assertEqual({"in-use", name}, {p.name for p in folder.rglob("*") if p.is_file()})
        run.left_behind()
        self.assertFalse(folder.exists())

    def test_a_run_that_goes_on(self):
        """Its lock is held, however old its folder is."""
        busy = self.old(run.PASSING + "busy")
        with places.locked(busy / "in-use", wait=False):
            with run.passing(): self.assertTrue((busy / "weights").exists())
        with run.passing(dry=True): self.assertTrue(busy.exists())
        with run.passing(): self.assertFalse(busy.exists())


if __name__ == "__main__":
    unittest.main()

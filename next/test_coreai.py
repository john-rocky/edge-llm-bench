"""Offline Mac builds, launches and the page, with a stand-in for Xcode and the Swift executable."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import engines
import fetch
import places
import read_lists
import releases
import run
import week
from next import choose, for_page, read
from next.read import new

HERE = Path(__file__).resolve().parent
MAC, ENGINE = "mac-arm64", "core-ai"
TAG = "1.0.0-10-gbd3c539"
GPU = "qwen3-0.6b/coreai/qwen3_0_6b_4bit_dynamic.aimodel"
NPU = "gemma-4-e2b-it/coreai/gemma_4_e2b_it_4bit_palettized_static.aimodel"
PROGRAM = r'''
import json, sys
from pathlib import Path
if sys.argv[1:] == ["--version"]:
    print("core-ai", version)
    sys.exit()
folder = Path(sys.argv[1])
meta = json.loads((folder / "metadata.json").read_bytes())
print("device:", meta["engine"], file=sys.stderr)
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
tokens = int(args["--tokens"])
if "--prompt-file" in args: tokens = min(tokens, 40)
for n in range(1, int(args.get("--replies", 1)) + 1):
    print("<<< reply", n, ">>>")
    clock = dict(end_ms=100 + (tokens - 1) * 10)
    if "--prompt-file" in args:
        assert Path(args["--prompt-file"]).read_text()
        print('On-device AI works offline.\n{"context_tokens": 8192}\n{"prompt_tokens": 2}\nCafé', n)
        clock.update(first_text_ms=100, last_text_ms=clock["end_ms"], texts=tokens)
    count = int(args.get("--prompt-tokens", 20))
    facts = dict(prompt_tokens=count, reply_tokens=tokens, prefill_tps=count * 10,
                 decode_tps=100 if tokens > 1 else None, ttft_ms=100, outside=clock)
    if meta["engine"] == "StaticShapeEngine": facts["context_tokens"] = 2048
    print(json.dumps(facts, sort_keys=True))
'''


class Listed(unittest.TestCase):
    def test_the_mark_of_a_whole_folder_leads_to_the_listed_file(self):
        # A timing writes the mark of the folder, and a count of right answers stands under the mark of the graph.
        lists = read_lists.read(HERE / "lists")
        aliases = choose.Table(lists, {}, None).aliases
        for graph, folder in (("9752caf7", "7a4c0dea"), ("4125adce", "d411e264"), ("61e2cc9d", "7a37aa17"), ("03b3a18b", "35bd3a64")):
            line, = [f for f in lists["files"].values() if f["mark"].startswith("sha256:" + graph)]
            mark, = [a for a in line["also"] if a.startswith("sha256:")]
            self.assertTrue(mark.startswith("sha256:" + folder))
            self.assertEqual(line["mark"], aliases[mark])


class CoreAI(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.results = self.root / "results"
        self.read = read_lists.read
        # The shared line has a lock. These tests begin where a new set begins, without one.
        self.lists = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "lists"
        shutil.copytree(HERE / "lists", self.lists)
        lines = [json.loads(line) for line in (self.lists / "packages.jsonl").read_text().splitlines()]
        for line in lines:
            if line["runtime"] == ENGINE: del line["Package.resolved"]
        (self.lists / "packages.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
        self.book = self.read(self.lists)
        self.book["platforms"] = {}      # the stand-in for the program does not wait
        self.entry = self.book["runtimes"][ENGINE]
        self.pair = self.book["packages"][ENGINE, TAG]
        self.compiles = []
        stack.enter_context(patch.dict(os.environ, BENCH_CACHE=str(self.root / "cache"), HF_HOME=str(self.root / "hub"),
                                       BENCH_MINE=str(self.root), BENCH_SWIFT_RESOLVE="1"))
        place = places.Here()
        place.platform = MAC
        self.system = "macOS 27.0 (26A428)"
        place.facts = lambda: dict(machine="Mac16,9", cores=8, chip="Apple M4 Max", unit="0123456789",
                                   system=self.system)
        place.state = lambda: {}
        for module, name, value in (
                (run, "Here", lambda: place), (run, "wait_for", lambda *args: ({}, [])),
                (places, "LOCKS", self.root / "locks"), (places, "gpu_users", lambda: (0, {})),
                (read_lists, "read", lambda: self.book), (releases, "run_builder", self.build),
                (releases, "platform_here", lambda: MAC), (releases, "macos_target", lambda path: "27.0"),
                (releases.platform, "mac_ver", lambda: ("27.0", (), ""))):
            stack.enter_context(patch.object(module, name, value))
        for module, name in ((releases, "request"), (fetch, "look")):
            stack.enter_context(patch.object(module, name, side_effect=AssertionError("unexpected network")))

    def build(self, argv, output):
        if argv[-1] == "--check": return 0, b"Xcode 27"
        path, out, target, pair = argv[-4:]
        pair = json.loads(pair)
        self.assertEqual(self.pair["commits"], pair["commits"])
        self.assertEqual("27.0", target)
        def xcode(command, cwd, stdin):
            self.compiles.append(command[-1])
            self.assertIn("platform=macOS,arch=arm64", command)
            self.assertIn("MACOSX_DEPLOYMENT_TARGET=27.0", command)
            manifest = (cwd / "Package.swift").read_text()
            self.assertIn(pair["commits"]["coreai-models"], manifest)
            self.assertIn('name: "CoreAILM"', manifest)
            self.assertIn('exact: "1.4.0"', manifest)
            self.assertIn(TAG, (cwd / "Sources/Version.swift").read_text())
            pin = cwd / "Package.resolved"
            if command[-1] == "build":
                dest = command[command.index("-derivedDataPath") + 1] / "Build/Products/Release"
                dest.mkdir(parents=True)
                program = dest / "replies"
                program.write_text(f"#!{sys.executable}\nversion = {TAG!r}\n" + PROGRAM, encoding="utf-8")
                program.chmod(0o755)
            elif pin.exists():
                self.assertIn("-onlyUsePackageVersionsFromResolvedFile", command)
            else:
                pin.write_text(json.dumps({"pins": [dict(identity=k, state=dict(revision=v))
                                                     for k,v in pair["commits"].items()]}))
            return subprocess.CompletedProcess(command, 0)
        with patch.object(subprocess, "run", xcode):
            runpy.run_path(str(path))["make"](Path(out), target, pair)
        return 0, None

    def bundle(self, key, main="test.aimodel"):
        row = self.book["files"][key]
        if key == GPU:
            owner, repo, path = row["from"][3:].split("/", 2)
            folder = self.root / "hub" / f"models--{owner}--{repo}" / "snapshots" / row["revision"] / path
        else:
            folder = self.root / "static model"
            row["from"] = str(folder) + "/"
        asset = folder / main
        asset.mkdir(parents=True)
        graph = asset / "main.mlirb"
        graph.write_bytes(b"graph")
        metadata = dict(assets=dict(main=main), engine="CoreAIPipelinedEngine")
        if key == NPU:
            metadata.update(engine="StaticShapeEngine", auxiliary_assets={"per_layer_embeddings": "table.safetensors"})
            (folder / "table.safetensors").write_bytes(b"auxiliary")
        (folder / "metadata.json").write_text(json.dumps(metadata))
        row.update(mark="sha256:" + hashlib.sha256(graph.read_bytes()).hexdigest())
        return folder

    def call(self, *args, expected=0):
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            code = run.main(["--into", str(self.results), "--launches", "1", "--rest", "0", *args])
        self.assertEqual(expected, code, err.getvalue() + out.getvalue())
        return err.getvalue() + out.getvalue()

    def test_lists(self):
        self.assertEqual([], engines.faults_of(self.entry, "here"))
        self.assertEqual([MAC], list(self.entry["programs"]))
        self.assertEqual({"core-ai": "gpu", "core-ai-ane": "npu"}, self.entry["also"])
        self.assertEqual([TAG], [r.name for r in releases.known(self.entry)])
        self.assertFalse(read_lists.swift_line(dict(self.pair, release="1.0.0"), list(self.pair["packages"]), True))
        files = [f for f in self.book["files"].values() if f["kind"] == "coreai"]
        self.assertEqual(13, len(files))
        for f in files:
            self.assertEqual("main.mlirb", f["mark_of"])
            self.assertTrue(f["from"].endswith("/") and ".aimodel/" not in f["from"])
            if f["from"].startswith("hf:"):
                self.assertEqual(f["mark"], fetch.pin(f))
                self.assertIsNone(fetch.whole_pin(f))
                self.assertEqual(40, len(f["revision"]))
            else:
                self.assertIs(f["public"], False)
        stock = [f for f in files if "stock_" in f["from"]]
        self.assertEqual(5, len(stock))
        self.assertTrue(all(f["made_for"] == [{"processor":"npu"}] for f in stock))
        self.assertEqual({GPU}, run.first_of_each([f for f in files if f["model"] == "qwen3-0.6b" and "facts" in f], "Mac16,9", "Mac", "gpu"))

    def test_asset_and_whole_bundle(self):
        root = self.bundle(NPU, "assets/test.aimodel")
        f = self.book["files"][NPU]
        self.assertEqual({"file":root}, fetch.fetch(f, lambda s: None))
        mark = fetch.mark_of(root)
        (root / "metadata.json").write_text((root / "metadata.json").read_text() + "\n")
        self.assertNotEqual(mark, fetch.mark_of(root))
        with self.assertRaisesRegex(ValueError, "expected sha256"):
            fetch.fetch(fetch.planned(f, mark))
        table = root / "table.safetensors"
        table.rename(root / "moved")
        with self.assertRaisesRegex(ValueError, "per-layer embeddings"):
            fetch.fetch(f)
        (root / "moved").rename(table)
        (root / "assets/test.aimodel/main.mlirb").write_bytes(b"different graph")
        with self.assertRaisesRegex(ValueError, "main hash"):
            fetch.fetch(f)

    def test_weekly_release(self):
        earlier = dict(self.pair, release="1.0.0", day="2026-09-01",
                       packages={**self.pair["packages"], "coreai-models":"1.0.0"},
                       commits={**self.pair["commits"], "coreai-models":"1"*40})
        self.book["packages"][ENGINE, earlier["release"]] = earlier
        newest = releases.known(self.entry)[0]
        with patch.object(week, "planned", return_value=({"rows":[]}, [], [])) as plan:
            week.discover(ENGINE, self.entry, None, [], 0, [], self.book, [], SimpleNamespace(dry_run=True), MAC, [], [None], None, [])
        self.assertEqual(TAG, newest.name)
        self.assertEqual(["--release", newest.name], plan.call_args.args[0][-2:])

    def test_same_day_pins(self):
        tag = "1.0.0-11-g1122334"
        self.book["packages"][ENGINE, tag] = dict(self.pair, release=tag,
            packages={**self.pair["packages"], "coreai-models":tag},
            commits={**self.pair["commits"], "coreai-models":"1122334"+"1"*33})
        for n, release in enumerate((TAG, tag), 10):
            self.book["releases"][ENGINE, release] = dict(runtime=ENGINE, release=release, order=[n])
        for baseline in (None, TAG):
            with self.subTest(baseline=baseline), patch.object(week, "planned", return_value=({"rows":[]}, [], [])) as plan:
                week.discover(ENGINE, self.entry, None, [], 0, [], self.book, [], SimpleNamespace(dry_run=True), MAC,
                              [], [None], None, [], baseline)
                plan.assert_called_once()
                self.assertEqual(tag, plan.call_args.args[0][-1])
            self.book["packages"] = dict(reversed(list(self.book["packages"].items())))

    def test_weekly_cached_bundle(self):
        self.bundle(GPU)
        (self.results / "orders").mkdir(parents=True)
        args = SimpleNamespace(on=None, results=self.results, page=self.root / "page", runtime=[ENGINE],
                               processor=["gpu"], model=["qwen3-0.6b"], task=["short-chat"], fact=[], dry_run=False, end=None)
        answer = dict(orders=dict(done=0, open=0, given_up=0), measured=[], waiting=[], given_up=[], errors=[], moved=None)
        def call(script, *words, **options):
            if script.name == "make.py": return
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(0, run.main(list(map(str, words))))
            return out.getvalue(), 0
        with patch.object(week, "call", call), patch.object(week, "machine"), patch.object(sys, "platform", "darwin"), \
                patch.object(week.platform, "machine", return_value="arm64"), contextlib.ExitStack() as stack:
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            self.assertEqual(0, week.tick(args, answer, [], [], [], stack), answer)
        self.assertEqual(1, answer["orders"]["done"], answer)
        self.assertTrue(answer["measured"])

    def test_locked_build(self):
        with patch.dict(os.environ, BENCH_SWIFT_RESOLVE=""):
            with self.assertRaisesRegex(ValueError, "Package.resolved"):
                releases.fetch(self.entry, TAG, MAC)
        folder = releases.fetch(self.entry, TAG, MAC)
        saved = self.read(self.lists, self.root)
        self.assertEqual([], saved.faults)
        pins = saved["packages"][ENGINE, TAG]["Package.resolved"]
        self.assertEqual(pins, (folder / "Package.resolved").read_text())
        (folder / "Package.resolved").write_text(pins.replace(self.pair["commits"]["coreai-models"], "0"*40))
        with patch.dict(os.environ, BENCH_SWIFT_RESOLVE=""):
            releases.fetch(self.entry, TAG, MAC)
        self.assertEqual(2, self.compiles.count("build"))
        self.assertEqual(pins, (folder / "Package.resolved").read_text())

    def test_proof_and_short_native(self):
        gpu, npu = b"device: CoreAIPipelinedEngine\n", b"device: StaticShapeEngine\n"
        for err in (b"", npu, gpu+npu, gpu+gpu):
            self.assertFalse(engines.ran_on(self.entry, "gpu", gpu, err))
        self.assertTrue(engines.ran_on(self.entry, "npu", gpu, npu))
        facts = dict(prompt_tokens=20, reply_tokens=15, prefill_tps=200, decode_tps=100,
                     ttft_ms=100, outside=dict(end_ms=240))
        data = b"<<< reply 1 >>>\n" + json.dumps(facts).encode()
        result = run.measure(self.entry, "gpu", places.Done(0, data, gpu, 0, [], 1, False, None),
                             16, [], False, answer=False, prompt_tokens=20)
        self.assertIn("requested token counts", result["broken"])

    def test_trial_and_launch(self):
        folder = self.bundle(GPU)
        options = ["--file", GPU, "--processor", "gpu", "--task", "short-chat"]
        preview = self.call("--runtime", ENGINE, *options, "--dry-run", "--fact", "thinking=false")
        self.assertIn("--thinking", preview)
        self.assertFalse(self.compiles)
        trial = self.call("--try", ENGINE, *options)
        self.assertIn("Exit code: 0", trial)
        self.assertIn('"--tokens", "16"', trial)
        self.assertIn("decode_tps 100", trial)
        self.assertFalse(list(self.results.glob("*/0001.json")))
        measured = ["--runtime", ENGINE, "--model", "qwen3-0.6b", "--processor", "gpu", "--task", "short-chat",
                    "--replies", "4", "--fact", "thinking=false"]
        self.call(*measured)
        self.assertEqual(["-resolvePackageDependencies", "build"], self.compiles)
        self.assertIn("Package.resolved", json.loads((self.root / "packages.jsonl").read_text()))
        record = json.loads(next(self.results.glob("*/0001.json")).read_bytes())
        self.assertEqual(record["release"], TAG)
        self.assertEqual(record["commits"], self.pair["commits"])
        self.assertEqual(record["file"]["mark"], fetch.mark_of(folder))
        self.assertEqual(record["settings"]["sampler"], "greedy")
        self.assertIsNone(record["context"])
        self.assertEqual([True]*4, [p["counts"] for p in record["passes"]])
        self.assertIn('{"prompt_tokens": 2}\nCafé 4', record["passes"][-1]["reply"])
        self.assertEqual(20, record["passes"][0]["prompt_tokens"])
        self.system = "macOS 27.0 (26A429)"
        self.call(*measured)
        launches, ledger = read.read(self.results, self.book)
        self.assertTrue(launches, str(ledger)[:1000])
        view, pairs, _ = choose.choose(launches, self.book)
        placed = for_page.place(view, self.book, pairs)
        self.assertEqual({TAG + " + macOS 27.0 (26A428)", TAG + " + macOS 27.0 (26A429)"},
                         {n["release"] for n in placed["numbers"].values()})

    def test_native(self):
        self.bundle(NPU)
        self.call("--runtime", ENGINE, "--file", NPU, "--processor", "npu",
                  "--task", "native-benchmark-1024x256", "--replies", "2")
        record = json.loads(next(self.results.glob("*/0001.json")).read_bytes())
        self.assertEqual(2048, record["context"])
        self.assertEqual("npu", record["processor"])
        self.assertNotIn("--thinking", record["command"])
        for p in record["passes"]:
            self.assertTrue(p["counts"])
            self.assertEqual((1024, 256), (p["prompt_tokens"], p["reply_tokens"]))
            self.assertEqual({"end_ms":2650}, p["outside"])
        path = next(self.results.glob("*/0001.json"))
        launches, ledger = read.read(self.results, self.book)
        self.assertTrue(launches, str(ledger)[:1000])
        self.assertEqual(record["repeat"], launches[0]["command"])
        for p in record["passes"]:
            p["reply_tokens"] = 255
        path.write_text(json.dumps(record))
        launches, _ = read.read(self.results, self.book)
        self.assertFalse(any(p["counts"] for a in launches for p in a["passes"]))
        record["commits"]["coreai-models"] = "0"*40
        path.write_text(json.dumps(record))
        launches, ledger = read.read(self.results, self.book)
        self.assertFalse(launches)
        self.assertIn("commits do not match", str(ledger))

    def test_version(self):
        def version(tag, system):
            a = dict(release=tag, system=system)
            new.system_release(a)
            return a["release"], a["order"]
        first = version(TAG, "macOS 27.0 (26A428)")
        for other in (version(TAG, "macOS 27.0 (26A429)"), version(TAG, "macOS 27.1 (26B1)"),
                      version("1.0.0-11-g1122334", "macOS 27.0 (26A428)")):
            self.assertNotEqual(first[0], other[0])
            self.assertLess(first[1], other[1])


if __name__ == "__main__":
    unittest.main()

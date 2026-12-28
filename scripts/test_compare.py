"""Offline comparison CLI tests, using real model-bit and leaderboard readers."""
import contextlib
import csv
import datetime
import errno
import fcntl
import hashlib
import io
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import tempfile
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
import urllib.error
from unittest.mock import MagicMock, Mock, patch

import compare
import compare_screen
import compare_starts
import build_summary
import dashboard_job
import model_bits
import model_files
import model_list
import render_leaderboard
import row_colours
import run_mac_matrix
import run_linux_cpu as linux
import linux_engines
import validate_cells
from model_list_selftest import gguf, mlx as fixture_mlx


def mlx(folder, bits, group, overrides, model_type="qwen3"):
    fixture_mlx(folder, bits, group, overrides)
    config = folder / "config.json"
    config.write_text(json.dumps({**json.loads(config.read_text()), "model_type": model_type}))


LOOP = "The phone answers without a network. " * 40  # a reply that repeats itself


def order_lines(case, *report):
    """The two lines under each ratio of a report, {the ratio's two names: [...]}, where the order function says only what it was asked."""
    with patch.object(render_leaderboard, "order_words", lambda plat, task, one, other, metric, names=(): f"{one[0]} against {other[0]}, {metric}"), \
            patch.object(compare_screen, "SPREAD_FLAG", 100):
        _, output, error = case.cli("--report", *report)
    case.assertEqual(error, "")
    lines = output.splitlines()
    return {line.split(": ")[0].split(" (")[0]: lines[n + 1:n + 3] for n, line in enumerate(lines)
            if re.match(r"(litert-lm\S*|LiteRT-LM) / ", line)}


# What LFM2.5-230M at 8 bits (LFM2.5-230M-Q8_0.gguf, llama.cpp b13368) answers to the long text on a CPU: 224 tokens, then it stops. A
# good answer, in other words than the question's; only the blanks at the ends of its lines are left out. ./bench compare --list names
# this model first.
OTHER_WORDS = """1. AI-powered chatbots for customer support
2. Personalized content recommendations
3. Real-time translation tools
4. Voice assistant integration
5. Automated document editing
6. Smart home automation systems
7. Predictive analytics for business insights
8. Virtual assistant for daily tasks
9. AI-driven content generation
10. Smart billing and payment systems
11. Language translation services
12. Smart home control systems
13. Medical diagnosis and treatment recommendations
14. Smart home security systems
15. Personalized workout plans
16. Smart home lighting systems
17. Smart home maintenance alerts
18. AI-powered language translation for international communication
19. Smart home security cameras
20. AI-driven energy consumption monitoring
21. Smart home security cameras with motion detection
22. AI-powered home maintenance scheduling
23. Smart home security cameras with camera alerts
24. AI-powered home energy management
25. Smart home security system with AI monitoring

These items are designed to enhance user experience by providing intelligent, context-aware assistance across various devices and services."""


compare.fastest_forms.TABLE = "none"      # the records here are made up, and the repository's own table says nothing of them


def faster_forms(folder):
    """methodology/fastest-forms.tsv with one made-up line for llama.cpp on each kind of machine: a release newer than any pinned one."""
    forms = compare.fastest_forms
    path = Path(folder, "fastest-forms.tsv")
    lines = [(f"x-{platform}", platform, "all", processor, "llama.cpp", "fastest", "b99999, a made-up file", "measured in turns", "x", "x", "any: prefill_tps 2", "replaces", "-",
              "b99999", "always", "2026-12-01", "github:maker/engine", "-") for platform, processor in (("mac", "GPU"), ("linux", "CPU"), ("android", "CPU"))]
    path.write_text("\n".join("\t".join(line) for line in (forms.COLUMNS, *lines)) + "\n")
    return patch.object(forms, "TABLE", str(path))


FASTER = "A faster public form of llama.cpp is known; "


class NativePromptRows(unittest.TestCase):
    def test_native_prompt_rows(self):
        from cloud_week import mac_list

        for name in ("Gemma-26B-A4B-it", "qwen-35b_a3b", "Inkling-2-Mini", "Some-MoE"):
            self.assertEqual(model_list.native_prompt("litert-lm", compare.TASKS[1], name), ["native-prompt=text"])
        for text in (mac_list.text(), *[s for path, s in model_list.generated(model_list.load()).items() if path.suffix == ".cells"]):
            for line in text.splitlines():
                if not line or line.startswith("#"):
                    continue
                platform, runtime, model, task, *opts = line.split()
                applies = runtime == "litert-lm" and task.startswith("native-benchmark-")
                name = model + "/" + next((x[5:] for x in opts if x.startswith("file=")), "")
                self.assertEqual(opts.count("native-prompt=text"), int(applies and render_leaderboard.mixture_of_experts(name)), line)
                self.assertEqual(compare.native_prompt_row(line, None), line)
                forced = compare.native_prompt_row(line, "text")
                self.assertEqual(forced.count("native-prompt=text"), int(applies))
                self.assertNotIn("native-prompt=", compare.native_prompt_row(forced, "fill"))


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        lane_patch = patch.dict(os.environ, {"WEEKLY_MAC_QUEUE_LANE": "m4max"})
        lane_patch.start()
        self.addCleanup(lane_patch.stop)
        self.work = Path(self.temp.name).resolve()  # macOS: /var is a link to /private/var
        self.repo = self.work / "checkout"
        self.repo.mkdir()
        # A stand-in yardstick in the fixture checkout's own build place (compare refuses without one).
        stand_in = self.repo / ".build" / "dd-mac" / "Build" / "Products" / "Release" / "yardstick"
        stand_in.parent.mkdir(parents=True)
        stand_in.write_text("")
        self.stand_in = stand_in
        self.home = self.work / "home"
        self.home.mkdir()
        # A stand-in timing queue; no_local_tools() takes it away, as on a machine with the public repository only.
        self.queue = self.work / "tools/band_queue.py"
        self.queue.parent.mkdir()
        self.queue.write_text("")
        env_patch = patch.dict(os.environ, {"BENCH_QUIET_TOOLS": str(self.queue.parent), "HOME": str(self.home),
                                           "HF_HOME": str(self.home / ".cache/huggingface"),
                                           "HF_HUB_CACHE": str(self.home / ".cache/huggingface/hub"),
                                           "BENCH_MODELS_DIR": str(self.home / "Documents/models"),
                                           "BASE_COOLDOWN": "30"})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        memory_patch = patch.object(compare, "memory_bytes", return_value=64_000_000_000)
        memory_patch.start()
        self.addCleanup(memory_patch.stop)
        # These tests are about a Mac, wherever they run. on_linux() makes this machine a Linux one.
        computer_patch = patch.object(compare, "this_computer", return_value=compare.DEVICE)
        computer_patch.start()
        self.addCleanup(computer_patch.stop)
        # A missing input must never accidentally reach the network in this suite.
        for name in ("hub_files", "open_hub"):
            network_patch = patch.object(model_bits, name, side_effect=AssertionError("unexpected Hub access"))
            network_patch.start()
            self.addCleanup(network_patch.stop)
        home_patch = patch.object(Path, "home", return_value=self.home)
        home_patch.start()
        self.addCleanup(home_patch.stop)
        self.private = self.home / ".cache/edge-llm-bench/compare"
        self.path = self.work / "misleading-w4.gguf"
        self.tensors = [("token_embd.weight", [1024, 512], 8),
                        ("blk.0.ffn_up.weight", [2048, 512], 8)]
        gguf(self.path, self.tensors)
        self.bits = model_bits.read_model(str(self.path))
        known = {}
        files = []
        for runtime, repo, filename in (
            ("litert-lm", "test/toy-litert", "toy.litertlm"),
            ("llama.cpp", "test/toy-gguf", "toy.gguf"),
        ):
            staged = self.home / "Documents/models" / runtime / repo.replace("/", "__") / filename
            staged.parent.mkdir(parents=True)
            staged.write_bytes(runtime.encode())
            key = hashlib.sha256(staged.read_bytes()).hexdigest()
            known[key] = {**self.bits, "format": model_files.FORMATS[runtime]}
            files.append({"runtime": runtime, "repo": repo, "file": filename, "sha256": key,
                          "revision": "a" * 40, "bytes": 2_100_000_000 if runtime == "litert-lm" else 1000, "shards": 1,
                          "answers": {"cpu": {"result": "pass"}}, "set": "w8"})
        self.model = {"id": "toy", "base": "test/toy", "name": "Toy", "params_b": 1,
                      "mac_row_minutes": 2, "thinking": False, "skip": {},
                      "files": files, "sets": model_files.sets_of(files, known)}
        self.model["sets"]["w8"]["mlx-swift"] = {
            "missing": "fixture has no MLX file", "other_files": ["test/toy-mlx-4bit (body 4)"]}
        self.list_file = self.repo / "list.json"
        self.bits_file = self.repo / "bits.json"
        anchor_repo = model_list.MAC_ANCHOR.split()[2]
        self.anchor_repo_dir = compare.hub_cache() / ("models--" + anchor_repo.replace("/", "--"))
        anchor_dir = self.anchor_repo_dir / "snapshots" / ("b" * 40)
        anchor_dir.parent.mkdir(parents=True)
        mlx(anchor_dir, 4, 64, {})
        self.anchor_dir = anchor_dir
        (anchor_dir / "tokenizer.json").write_text("{}")
        (anchor_dir / "tokenizer_config.json").write_text("{}")
        (self.anchor_repo_dir / "refs").mkdir()
        (self.anchor_repo_dir / "refs/main").write_text("b" * 40)
        anchor = {"id": "qwen3-0.6b", "base": "Qwen/Qwen3-0.6B", "files": [{
            "runtime": "mlx-swift", "repo": anchor_repo, "file": "", "revision": "b" * 40,
            "sha256": compare.answer_check.content_key(anchor_dir)}]}
        self.list_file.write_text(json.dumps({"models": [self.model, anchor], "devices": {
            "m4max": {"platform": "mac", "max_file_bytes": 40_000_000_000}}}))
        self.bits_file.write_text(json.dumps(known))
        self.compiled = self.repo / "ios/BenchmarkApp/Sources/Models/ModelCatalog.swift"
        self.compiled.parent.mkdir(parents=True)
        self.compiled.write_text('''ModelInfo(
            id: "test/toy-litert/compiled-int8",
            hfRepoId: "test/toy-litert",
            primaryFile: "toy.litertlm"
        )
''')
        for obj, name, value in [(compare, "ROOT", self.repo), (model_list, "ROOT", self.repo),
                                 (model_list, "LIST", self.list_file), (model_files, "BITS_FILE", self.bits_file)]:
            p = patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(model_list.compiled_ids.cache_clear)
        model_list.compiled_ids.cache_clear()
        self.addCleanup(model_list.records.cache_clear)
        model_list.records.cache_clear()

    def no_local_tools(self):
        """A fresh clone: no local tool is configured."""
        for patched in (patch.dict(os.environ, {"BENCH_QUIET_TOOLS": "", "BENCH_PHONE_SIZE_LINE": ""}),
                        patch.object(dashboard_job, "LOCAL_PATHS", str(self.work / "no-local-paths.json"))):
            patched.start()
            self.addCleanup(patched.stop)

    def private_campaign(self):
        root, = self.private.iterdir()
        return root

    def private_record_dir(self):
        root = self.private_campaign()
        return root / "raw" / root.name

    def assert_read_again(self, folder, output, code):
        """--report ends as the measurement did: the same last line and the same exit code."""
        rc, again, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error, again.splitlines()[-1]), (code, "", output.splitlines()[-1]))
        return again

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = compare.main(list(args))
        return rc, out.getvalue(), err.getvalue()

    def test_dry_run(self):
        before = self.list_file.read_bytes(), self.bits_file.read_bytes()
        with patch.object(compare, "submit_queue") as submit:
            rc, output, error = self.cli("TEST/TOY", "--set", "w8", "--dry-run")
        self.assertEqual(rc, 0, error)
        submit.assert_not_called()
        self.assertIn("fixture has no MLX file", output)
        self.assertIn("test/toy-mlx-4bit (body 4)", output)
        self.assertIn("Thinking: False", output)
        cells = [line for line in output.splitlines() if line.startswith("mac ")]
        self.assertEqual(cells[0], model_list.MAC_ANCHOR)
        self.assertEqual(len(cells), 13)
        self.assertEqual([row.split()[1] for row in cells[1:]], ["litert-lm", "llama.cpp", "llama.cpp", "litert-lm", "litert-lm", "llama.cpp"] * 2)
        self.assertEqual(cells[1:], compare_starts.turn_rows([line for task in compare.TASKS for line in (
            f"mac litert-lm test/toy-litert/compiled-int8 {task} runs=4 cooldown=60 context-tokens=2048",
            f"mac llama.cpp test/toy-gguf/toy {task} runs=4 cooldown=60 context-tokens=2048")], 3), "one file is over 2 GB: both rest alike")
        matrix = self.work / "test.cells"
        matrix.write_text("\n".join(cells) + "\n")
        self.assertEqual(validate_cells.validate_file(matrix, require_anchor=True)[0], [])
        self.assertIn("--lane m4max --kind bench --label compare-toy-w8 --hold-max", output)
        self.assertEqual(before, (self.list_file.read_bytes(), self.bits_file.read_bytes()))
        self.assertFalse((self.repo / "results").exists())

    def test_discovery_is_read_only(self):
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (self.list_file, self.bits_file)}
        found = {"files": self.model["files"], "sets": self.model["sets"], "unread": []}
        hub = {"id": "test/discovered", "sha": "a" * 40, "createdAt": "2026-12-01",
               "safetensors": {"total": 1_000_000_000}}
        licence = {"texts": {}, "file": None, "tag": None}
        with patch.object(model_bits, "hub_json", return_value=hub), \
                patch.object(model_files, "line_up", return_value=found) as discover, \
                patch.object(model_list, "read_licence", return_value=licence), \
                patch.object(model_list, "add", wraps=model_list.add) as add, \
                patch.object(model_list, "write_if_changed", wraps=model_list.write_if_changed) as write:
            rc, _, error = self.cli("test/discovered", "--dry-run")
        self.assertEqual(rc, 0, error)
        self.assertIn("known", add.call_args.kwargs)
        self.assertEqual(add.call_args.args[1], "test/discovered")
        discover.assert_called_once()
        self.assertEqual(discover.call_args.args[-1], model_files.RUNTIMES)
        write.assert_not_called()
        self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before}, before)

    def test_only_the_files_a_comparison_can_use_are_read(self):
        """An ExecuTorch export can have dozens of files, and none of them is compared here."""
        found = {"litert-lm": [("a/m", "m.litertlm")], "llama.cpp": [], "mlx-swift": [], "executorch": [("a/m-ExecuTorch", "m.pte")] * 40,
                 "core-ai": [("a/m-coreai", "m")]}
        said = []
        with patch.object(model_files, "candidates", return_value=found), \
                patch.object(model_files, "read_candidate", side_effect=ValueError("a fixture")) as read, \
                patch.object(model_files, "coreai_bundle", side_effect=ValueError("a fixture")) as bundle:
            entry = model_files.line_up("a/m", {}, said.append, runtimes=model_files.RUNTIMES)
            self.assertEqual((read.call_count, bundle.call_count, said), (1, 0, ["reading a/m/m.litertlm"]))
            self.assertEqual([one["ref"] for one in entry["unread"]], ["a/m/m.litertlm"])
            model_files.line_up("a/m", {}, said.append)
            self.assertEqual((read.call_count, bundle.call_count), (42, 1))

    def test_a_file_behind_a_sign_in(self):
        """The Hub shows it to nobody who has not accepted its licence: that is not "no file in the list", and there is a way on."""
        ref = "test/toy-litert/gated.litertlm"
        self.model["files"] = [f for f in self.model["files"] if f["runtime"] != "litert-lm"]
        self.model["sets"]["w8"]["litert-lm"] = {"missing": model_files.NO_FILE}
        self.model["unread"] = [{"runtime": "litert-lm", "ref": ref, "error": "HTTPError: HTTP Error 401: Unauthorized"}]
        listed = json.loads(self.list_file.read_text())
        listed["models"][0] = self.model
        self.list_file.write_text(json.dumps(listed))
        way = (f"{ref} can be read only after a sign-in, so its bits are not known. Accept its licence on "
               "https://huggingface.co/test/toy-litert, get it with `hf auth login` and `hf download test/toy-litert gated.litertlm`, "
               "then add --file litert-lm=PATH")
        self.assertEqual(dict(compare.left_out(self.model, "w8", []))["litert-lm"], way)
        for device in ("m4max", "linux-cpu"):
            with self.subTest(device=device):
                rc, output, error = self.cli("test/toy", "--device", device, "--dry-run")
                self.assertEqual(rc, 2)
                self.assertIn(f"has fewer with these bits. What can be compared: ./bench compare --list\nLiteRT-LM: {way}\n", error)
                self.assertIn(f"litert-lm: missing from w8: {ref} can be read only after a sign-in\n", output)
                self.assertNotIn(model_files.NO_FILE, output + error)
                self.assertNotIn("To measure", output)
        # A file that is gone, or that cannot be read for another reason, needs no sign-in.
        for error in ("HTTPError: HTTP Error 404: Not Found", "ValueError: no decoder weight"):
            self.model["unread"][0]["error"] = error
            self.assertEqual(dict(compare.left_out(self.model, "w8", []))["litert-lm"], model_files.NO_FILE)

    def test_one_engine_alone_is_no_comparison(self):
        """Only LiteRT-LM, or only llama.cpp, has a file at these bits: refused in the dry run too, on every computer."""
        listed = json.loads(self.list_file.read_text())
        files, sets = self.model["files"], self.model["sets"]["w8"]
        for alone in ("litert-lm", "llama.cpp"):
            listed["models"][0] = dict(self.model, files=[f for f in files if f["runtime"] == alone], sets=dict(
                self.model["sets"], w8={rt: refs if rt == alone else {"missing": model_files.NO_FILE} for rt, refs in sets.items()}))
            self.list_file.write_text(json.dumps(listed))
            for device in ("m4max", "linux-cpu"):
                for mode in (["--dry-run"], ["--fetch"], []):
                    with self.subTest(alone=alone, device=device, mode=mode):
                        rc, output, error = self.cli("test/toy", "--device", device, *mode)
                        self.assertEqual(rc, 2)
                        self.assertIn("w8: at least two runtime files are needed for a comparison, and test/toy has fewer", error)
                        # what one can do: a file for the engine that has none, and how to make it
                        need = "llama.cpp" if alone == "litert-lm" else "litert-lm"
                        self.assertIn(f"\nWith a file of your own it works: ./bench compare test/toy --set w8 --file {need}=PATH.", error)
                        self.assertEqual("makes a GGUF with these bits: llama-quantize MODEL-f16.gguf MODEL-Q8_0.gguf Q8_0" in error, need == "llama.cpp")
                        self.assertNotIn("To measure", output)

    def test_a_file_that_nobody_has_asked_yet_is_not_asked_for(self):
        """Every file of a model that is not in the model list is like that."""
        words = "--file litert-lm=PATH --file llama.cpp=PATH"
        for answers, need in (({"cpu": {"result": "pass", "right": 4, "usable": True}}, "--file llama.cpp=PATH"), ({}, "--file llama.cpp=PATH"),
                              ({"cpu": {"result": "fail", "right": 0, "usable": False}}, words)):
            with self.subTest(answers=answers):
                model = dict(self.model, files=[dict(f, answers=answers) for f in self.model["files"] if f["runtime"] == "litert-lm"])
                self.assertIn(f" ./bench compare test/toy --set w8 {need}. llama.cpp's own tool makes a GGUF",
                              compare.own_files(model, "w8", model_files.RUNTIMES))

    def test_the_command_for_a_gguf_keeps_to_the_set(self):
        """The bits of each group are in the two options of llama.cpp's tool, or in the type of the whole file. The guide has the same commands."""
        guide = (Path(compare.__file__).resolve().parents[1] / "docs/compare.md").read_text(encoding="utf-8")
        self.assertEqual(set(compare.GGUF), {"w4", "w8", "w4h8", "w4e8"})
        for name, command in compare.GGUF.items():
            with self.subTest(name):
                command = command.split(" (")[0]
                kept = dict(zip(("embedding", "head"), re.findall(r"-type q(\d)_0", command)))
                body = command.rsplit(" Q", 1)[1][0]
                bits = [int(kept.get(group, body)) for group in ("embedding", "body", "head")]
                self.assertEqual(bits, {"w4": [4, 4, 4], "w8": [8, 8, 8], "w4h8": [8, 4, 8], "w4e8": [8, 4, 4]}[name])
                self.assertRegex(guide, re.escape(command) + rf" +# --set {name}\n")

    def test_default_public_submission(self):
        home = self.home
        with patch.object(compare, "submit_queue", return_value="queued") as submit:
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 0, error)
        submit.assert_called_once()
        raw = self.repo / "results/raw"
        self.assertTrue(raw.is_dir())
        campaign, = raw.iterdir()
        plan = home / ".cache/edge-llm-bench/compare" / campaign.name
        self.assertTrue((campaign / "compare.json").is_file())
        self.assertTrue((plan / "compare.cells").is_file())
        command = submit.call_args.args[0]
        self.assertIn(f"BENCH_RAW_ROOT={raw}", command)
        # The repository's summaries are rebuilt from the git index only (CLAUDE.md).
        self.assertEqual(command[command.index("--summary-dir") + 1], str(plan / "summary"))
        self.assertTrue((plan / "summary").is_dir())
        self.assertFalse((self.repo / "results/summary").exists())
        self.assertEqual(command[command.index("--campaign") + 1], campaign.name)

    def public_capture(self):
        with patch.object(compare, "submit_queue", return_value="queued") as submit:
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 0, error)
        command = submit.call_args.args[0]
        env = dict(part.split("=", 1) for part in command[command.index("env") + 1:]
                   if part.startswith(("BENCH_", "HF_", "ROUNDS=")))
        runner = command[command.index(sys.executable, command.index("--")) + 1]
        args = command[command.index(runner) + 1:] + ["--executor", "fixture"]
        return env, args

    def test_public_comparison_never_writes_repository_summary(self):
        env, args = self.public_capture()
        raw = self.repo / "results/raw"
        campaign, = raw.iterdir()
        ordinary = raw / "ordinary"
        ordinary.mkdir()
        (ordinary / "ordinary.jsonl").write_text(json.dumps({
            "id": "ordinary", "runtime": "llama.cpp", "task": compare.TASKS[0], "model": {"id": "other/model"},
            "device": {"systemName": "macOS", "modelIdentifier": "MacFixture"},
            "metrics": {"coldRun": False, "promptTokensPerSecond": 1, "decodeTokensPerSecond": 1}}) + "\n")
        public = self.repo / "results/summary"
        public.mkdir(parents=True)
        (public / "device-runs.csv").write_text("committed\n")
        summary = Path(args[args.index("--summary-dir") + 1])
        self.assertEqual(summary, self.private / campaign.name / "summary")
        execute = Mock(return_value=0)
        with patch.dict(os.environ, env), patch.object(run_mac_matrix, "REPO", self.repo), \
                patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}), \
                patch.object(run_mac_matrix, "screen_campaign"), \
                contextlib.redirect_stderr(io.StringIO()) as error, contextlib.redirect_stdout(io.StringIO()):
            other = self.private / "2026-12-01-compare-other-mac/summary"
            other.mkdir(parents=True)
            (other / "device-runs.csv").write_text("other\n")
            for target in (public, other):
                elsewhere = list(args)
                elsewhere[elsewhere.index("--summary-dir") + 1] = str(target)
                self.assertEqual(run_mac_matrix.main(elsewhere), 2)
                execute.assert_not_called()
            self.assertEqual(error.getvalue().count("comparison summary must be in the campaign's own folder"), 2)
            self.assertEqual((other / "device-runs.csv").read_text(), "other\n")
            # No records: the capture is incomplete, and its summary covers only its own campaign.
            self.assertEqual(run_mac_matrix.main(args), 2)
            execute.assert_called_once()
        self.assertIn("no speed for ", error.getvalue())
        self.assertEqual((public / "device-runs.csv").read_text(), "committed\n")
        with (summary / "device-runs.csv").open() as stream:
            self.assertEqual(list(csv.DictReader(stream)), [])

    def test_comparison_cells_repeating_a_cell_are_refused(self):
        env, args = self.queued_capture()
        cells = Path(args[0])
        original = cells.read_text()
        row = next(line for line in original.splitlines()
                   if line.startswith("mac ") and "anchor=1" not in line)
        execute = Mock(return_value=0)
        # A second row of a selected arm's task, plain or marked as an anchor, at another allocation.
        for extra in ("", " anchor=1"):
            with self.subTest(extra=extra):
                cells.write_text(original + row.replace("context-tokens=2048", "context-tokens=4096") + extra + "\n")
                with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}), \
                        contextlib.redirect_stderr(io.StringIO()) as error:
                    self.assertEqual(run_mac_matrix.main(args), 2)
                self.assertIn("comparison cells repeat " + " ".join(row.split()[1:4]), error.getvalue())
                execute.assert_not_called()

    def published_mlx(self, model_type="qwen3"):
        repo = "test/toy-mlx"
        revision = "c" * 40
        hub = compare.hub_cache() / "models--test--toy-mlx"
        folder = hub / "snapshots" / revision
        folder.parent.mkdir(parents=True)
        mlx(folder, 8, 64, {}, model_type)
        (folder / "tokenizer.json").write_text("{}")
        (folder / "tokenizer_config.json").write_text("{}")
        (folder / "extra.safetensors").write_bytes(b"second shard")
        (folder / "model.safetensors.index.json").write_text(json.dumps({
            "weight_map": {"weight1": "model.safetensors", "weight2": "extra.safetensors"}}))
        (hub / "refs").mkdir()
        (hub / "refs/main").write_text(revision)
        file = {"runtime": "mlx-swift", "repo": repo, "file": "", "revision": revision,
                "sha256": compare.answer_check.content_key(folder), "bytes": 1000, "shards": 2,
                "answers": {"cpu": {"result": "pass"}}, "set": "w8"}
        data = json.loads(self.list_file.read_text())
        data["models"][0]["files"].append(file)
        data["models"][0]["sets"]["w8"]["mlx-swift"] = [repo]
        self.list_file.write_text(json.dumps(data))
        known = json.loads(self.bits_file.read_text())
        known[file["sha256"]] = {**self.bits, "format": "mlx"}
        self.bits_file.write_text(json.dumps(known))
        return folder, file

    def test_queue_requires_all_published_inputs_and_fetch_repairs_them(self):
        folder, file = self.published_mlx()
        # A complete Documents model is insufficient for a repository-ID lookup.
        local = self.home / "Documents/models/mlx-swift/test__toy-mlx"
        shutil.copytree(folder, local)
        # Remove the ordinary files and a shard from the Hub snapshot.
        files = self.model["files"]
        downloads = {}
        for entry in files:
            path = self.home / "Documents/models" / entry["runtime"] / entry["repo"].replace("/", "__") / entry["file"]
            downloads[entry["repo"]] = (entry["revision"], {entry["file"]: path.read_bytes()})
            path.unlink()
        (folder / "extra.safetensors").unlink()
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy")
            self.assertEqual(rc, 2)
            for entry in [*files, file]:
                self.assertIn(entry["repo"], error)
            self.assertIn("--fetch", error)
            submit.assert_not_called()
            self.assertFalse(self.private.exists())

        # Fetch uses local bytes for the MLX snapshot and mocked Hub bytes for
        # the file-based runtimes. It must not submit or require a built runner.
        self.stand_in.unlink()

        def metadata(repo, revision):
            expected, blobs = downloads[repo]
            self.assertEqual(revision, expected)
            return revision, {name: {"size": len(blob), "sha256": hashlib.sha256(blob).hexdigest()}
                              for name, blob in blobs.items()}

        def download(url):
            repo = next(repo for repo in downloads if f"/{repo}/resolve/" in url)
            return io.BytesIO(downloads[repo][1][url.rsplit("/", 1)[1]])

        with patch.object(model_bits, "hub_files", side_effect=metadata) as info, \
                patch.object(model_bits, "open_hub", side_effect=download) as get, \
                patch.object(compare, "submit_queue") as submit:
            rc, out, error = self.cli("test/toy", "--fetch")
            self.assertEqual(rc, 0, error)
            self.assertEqual(info.call_count, 2)
            self.assertEqual(get.call_count, 2)
            self.assertIn("All model inputs are local", out)
            self.assertIn("Disk: the model files are linked, not copied. LiteRT-LM writes up to", out)
            submit.assert_not_called()
            self.assertFalse(self.private.exists())
        self.assertTrue(compare.mlx_complete(folder))
        self.stand_in.touch()
        with patch.object(compare, "submit_queue", return_value="queued") as submit:
            rc, _, error = self.cli("test/toy")
            self.assertEqual(rc, 0, error)
            submit.assert_called_once()

    def test_mlx_cache_completeness_and_cache_environment(self):
        with patch.dict(os.environ, {"HF_HOME": str(self.work / "other-hf"), "HF_HUB_CACHE": ""}):
            self.assertEqual(compare.hub_cache(), self.work / "other-hf/hub")
        with patch.dict(os.environ, {"HF_HOME": str(self.work / "other-hf")}):
            self.assertEqual(compare.hub_cache(), self.home / ".cache/huggingface/hub")
        folder, _ = self.published_mlx()
        self.assertTrue(compare.mlx_complete(folder))
        # A non-numbered shard is discoverable only through the index.
        extra = folder / "extra.safetensors"
        data = extra.read_bytes()
        extra.unlink()
        self.assertFalse(compare.mlx_complete(folder))
        extra.write_bytes(data)
        for name in ("config.json", "tokenizer.json", "tokenizer_config.json", "extra.safetensors"):
            with self.subTest(name=name):
                path = folder / name
                data = path.read_bytes()
                path.unlink()
                path.symlink_to(folder / "missing-blob")
                self.assertFalse(compare.mlx_complete(folder))
                with patch.object(compare, "submit_queue") as submit:
                    rc, _, error = self.cli("test/toy")
                self.assertEqual(rc, 2)
                self.assertIn("test/toy-mlx", error)
                self.assertIn("--fetch", error)
                submit.assert_not_called()
                path.unlink()
                path.write_bytes(data)

    def test_fetch_keeps_main_reference_and_stages_selected_revision(self):
        ref = self.anchor_repo_dir / "refs/main"
        ref.write_text("a" * 40)
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--fetch")
            self.assertEqual(rc, 0, error)
            submit.assert_not_called()
        self.assertEqual(ref.read_text(), "a" * 40)
        env, _ = self.queued_capture()
        repo = Path(env["HF_HUB_CACHE"]) / self.anchor_repo_dir.name
        self.assertEqual((repo / "refs/main").read_text().strip(), "b" * 40)
        self.assertEqual((repo / "snapshots" / ("b" * 40)).resolve(),
                         run_mac_matrix.artifact_path(Path(env["BENCH_MODELS_DIR"]),
                             json.loads((self.private_record_dir() / "compare.json").read_text())["anchor"]))
        self.assertEqual(ref.read_text(), "a" * 40)

    def test_anchor_alone_prevents_queue_and_fetches_missing_tokenizer(self):
        path = self.anchor_dir / "tokenizer.json"
        blob = path.read_bytes()
        path.unlink()
        repo = model_list.MAC_ANCHOR.split()[2]
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy")
            self.assertEqual(rc, 2)
            self.assertIn(repo, error)
            self.assertIn("--fetch", error)
            submit.assert_not_called()
            self.assertFalse(self.private.exists())
        available = {p.name: {"size": p.stat().st_size} for p in self.anchor_dir.iterdir()}
        available[path.name] = {"size": len(blob)}
        with patch.object(model_bits, "hub_files", return_value=("b" * 40, available)) as info, \
                patch.object(model_bits, "open_hub", return_value=io.BytesIO(blob)) as get, \
                patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--fetch")
            self.assertEqual(rc, 0, error)
            info.assert_called_once_with(repo, "b" * 40)
            get.assert_called_once()
            self.assertTrue(get.call_args.args[0].endswith("/tokenizer.json"))
            submit.assert_not_called()
        self.assertEqual(path.read_bytes(), blob)
        with patch.object(compare, "submit_queue", return_value="queued") as submit:
            rc, _, error = self.cli("test/toy")
            self.assertEqual(rc, 0, error)
            submit.assert_called_once()

    def test_hold_max_uses_mac_runtime_task_history_runs_anchor_and_cooldowns(self):
        task, native = compare.TASKS
        rows = [
            ("mlx-swift", "short-chat", {"totalGenerationTimeSeconds": 6, "loadTimeSeconds": 4}),
            ("litert-lm", task, {"totalGenerationTimeSeconds": 75, "loadTimeSeconds": 5}),
            ("litert-lm", native, {"wallSeconds": 15, "loadTimeSeconds": 5}),
            ("llama.cpp", task, {"totalGenerationTimeSeconds": 40}),
        ]
        raw = self.repo / "results/raw/previous-mac"
        raw.mkdir(parents=True)
        records = [{"runtime": runtime, "task": name, "metrics": metrics,
                    "device": {"systemName": "macOS"}, "id": str(i)}
                   for i, (runtime, name, metrics) in enumerate(rows)]
        records.append({"runtime": "llama.cpp", "task": native, "metrics": {"wallSeconds": 5000},
                        "device": {"systemName": "Android"}, "id": "android"})
        (raw / "runs.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n")
        with patch.object(compare, "submit_queue", return_value="queued") as submit:
            rc, output, error = self.cli("test/toy")
        self.assertEqual(rc, 0, error)
        # One reference (54 s) and three rounds of 1,028 s each, then the margin and setup.
        self.assertEqual(submit.call_args.args[0][submit.call_args.args[0].index("--hold-max") + 1], "4103")
        self.assertIn("3 x (10s + 8s) (history)", output)
        self.assertIn("4 x (80s + 8s) (history)", output)
        self.assertIn("4 x (15s + 8s) (history)", output)
        self.assertIn("4 x (30s + 8s) (default)", output)
        self.assertIn("Hold-max: 4103s", output)

    def test_hold_estimate_from_real_qwen3_sitting(self):
        # real-run2/2026-12-22-compare-qwen3-0.6b-w4-8fc20f4c-mac:
        # first (cold) record of each of the seven cells, with only timing
        # metrics retained. sitting.log reports 235s including six 30s waits.
        task, native = compare.TASKS
        litert = "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32"
        llama = "ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0"
        mlx_id = "Qwen/Qwen3-0.6B-MLX-4bit"
        anchor = model_list.MAC_ANCHOR.split()[2]
        rows = [
            ("mlx-swift", anchor, "short-chat", {
                "loadTimeSeconds": 0.34284496307373047,
                "totalGenerationTimeSeconds": 0.8954249620437622,
                "firstTokenLatencyMS": 645, "generatedTokenCount": 128,
                "decodeTokensPerSecondWallClock": 509.72301600478073,
            }),
            ("litert-lm", litert, task, {
                "loadTimeSeconds": 1.0779929161071777,
                "totalGenerationTimeSeconds": 0.9935669898986816,
                "firstTokenLatencyMS": 342, "generatedTokenCount": 256,
                "decodeTokensPerSecondWallClock": 389.1726851956272,
            }),
            ("llama.cpp", llama, task, {
                "loadTimeSeconds": 0.5280699729919434,
                "totalGenerationTimeSeconds": 0.854106068611145,
                "firstTokenLatencyMS": 182, "generatedTokenCount": 256,
                "decodeTokensPerSecondWallClock": 379.58175817155836,
            }),
            ("mlx-swift", mlx_id, task, {
                "loadTimeSeconds": 0.340035080909729,
                "totalGenerationTimeSeconds": 1.5462310314178467,
                "firstTokenLatencyMS": 853, "generatedTokenCount": 256,
                "decodeTokensPerSecondWallClock": 369.08483967263163,
            }),
            ("litert-lm", litert, native, {
                "loadTimeSeconds": 0.746697416, "wallSeconds": 1.8090519905090332,
            }),
            ("llama.cpp", llama, native, {
                "loadTimeSeconds": 0.48214805126190186, "wallSeconds": 0.7678020000457764,
            }),
            ("mlx-swift", mlx_id, native, {
                "loadTimeSeconds": 0.3224259614944458, "wallSeconds": 1.3919529914855957,
            }),
        ]
        raw = self.repo / "results/raw/qwen3-sitting"
        raw.mkdir(parents=True)
        records = [{"runtime": runtime, "task": name, "model": {"id": mid},
                    "metrics": metrics, "device": {"systemName": "macOS"}, "id": str(i)}
                   for i, (runtime, mid, name, metrics) in enumerate(rows)]
        (raw / "runs.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n")
        cells = "\n".join([model_list.MAC_ANCHOR, *(
            f"mac {runtime} {mid} {name} runs=4 context-tokens=2048"
            for runtime, mid, name, _ in rows[1:])]) + "\n"
        output = io.StringIO()
        with patch.dict(os.environ, {"BASE_COOLDOWN": "30"}), contextlib.redirect_stdout(output):
            hold = compare.hold_seconds(cells)
        # The hold is a limit: the estimate plus 25 % and 180 s of setup. It must cover the real
        # 235 s and stay within the ratio the 4B sitting (464 s real) needs, not run to hours.
        self.assertGreaterEqual(hold, 235)
        self.assertLessEqual(hold, 235 * 3.5)
        self.assertEqual(output.getvalue().count("(history)"), 7)
        self.assertIn("3 x (1.238", output.getvalue())

        # Exercise the historical unit mismatch independently of the clean
        # records: the same phase measurements with generation in milliseconds.
        for _, _, _, metrics in rows[:4]:
            expected = metrics["loadTimeSeconds"] + metrics["totalGenerationTimeSeconds"]
            legacy = {**metrics, "totalGenerationTimeSeconds": metrics["totalGenerationTimeSeconds"] * 1000}
            self.assertAlmostEqual(compare.run_seconds(legacy), expected, delta=0.01)

    def test_matching_local_bits_ignore_name(self):
        rc, output, error = self.cli("test/toy", "--file", f"llama.cpp={self.path}", "--dry-run")
        self.assertEqual(rc, 0, error)
        self.assertIn(f"{self.path} (w8; body 8, head 8, embedding 8", output)
        self.assertIn("local=1", output)
        self.assertNotIn("llama.cpp: test/toy-gguf", output)

    def test_local_symlink_keeps_given_filename(self):
        blob = self.work / "cache-blob"
        self.path.rename(blob)
        self.path.symlink_to(blob)
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, error = self.cli("test/toy", "--private",
                                    "--file", f"llama.cpp={self.path}")
        self.assertEqual(rc, 0, error)
        plan = self.private_campaign() / "plans"
        staged, = (plan / "models/llama.cpp").glob(f"*/{self.path.name}")
        self.assertEqual(staged.read_bytes(), blob.read_bytes())
        self.assertFalse(staged.is_symlink())

    def test_invalid_split_name_cannot_substitute_sibling(self):
        requested = self.work / "net-00002-of-00001.gguf"
        sibling = self.work / "net-00001-of-00001.gguf"
        gguf(requested, [(name, dims, 2) for name, dims, _ in self.tensors])
        gguf(sibling, self.tensors)
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private",
                                    "--file", f"llama.cpp={requested}")
        self.assertEqual(rc, 2)
        self.assertIn("requested file is not a member", error)
        submit.assert_not_called()

    def split_gguf(self, stem="net"):
        paths = [self.work / f"{stem}-{i:05d}-of-00002.gguf" for i in (1, 2)]
        for path, tensor in zip(paths, self.tensors):
            gguf(path, [tensor], {"split.count": 2, "split.tensors.count": 2})
        return paths

    def test_split_local_stages_all_named_parts(self):
        paths = self.split_gguf("net-00001-of-experiment")
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, error = self.cli("test/toy", "--private",
                                    "--file", f"llama.cpp={paths[1]}")
        self.assertEqual(rc, 0, error)
        plan = self.private_campaign() / "plans"
        campaign = self.private_record_dir()
        manifest = json.loads((campaign / "compare.json").read_text())
        file = next(f for f in manifest["files"] if f["runtime"] == "llama.cpp")
        self.assertEqual((file["file"], file["shards"]), (paths[0].name, 2))
        catalog = json.loads((plan / "catalog.json").read_text())
        self.assertEqual(catalog["llama.cpp"][0]["hfFilePatterns"], [p.name for p in paths])
        staged = plan / "models/llama.cpp" / file["repo"].replace("/", "__")
        self.assertEqual(sorted(p.name for p in staged.iterdir()), [p.name for p in paths])
        for path in paths:
            self.assertEqual((staged / path.name).read_bytes(), path.read_bytes())
        hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
        self.assertEqual(file["sha256"], model_bits.content_key(hashes))

    def test_staged_bits_are_verified(self):
        actual_link = compare.link_file

        def written_meanwhile(src, dst):  # the caller's converter still writes the file
            result = actual_link(src, dst)
            if Path(src) == self.path:
                gguf(self.path, [(name, dims, 2) for name, dims, _ in self.tensors])
            return result

        with patch.object(compare, "link_file", side_effect=written_meanwhile), \
                patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private",
                                    "--file", f"llama.cpp={self.path}")
        self.assertEqual(rc, 2)
        self.assertIn("bits changed while staging", error)
        submit.assert_not_called()

    def test_staged_second_part_content_is_verified(self):
        paths = self.split_gguf()
        actual_link = compare.link_file

        def written_meanwhile(src, dst):
            result = actual_link(src, dst)
            if Path(src) == paths[1]:
                with paths[1].open("ab") as stream:
                    stream.write(b"changed tensor data")
            return result

        with patch.object(compare.os, "link", side_effect=self.OTHER_VOLUME), \
                patch.object(compare, "link_file", side_effect=written_meanwhile), \
                patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private",
                                    "--file", f"llama.cpp={paths[0]}")
        self.assertEqual(rc, 2)
        self.assertIn("content changed while staging", error)
        submit.assert_not_called()

    def test_matching_local_mlx_directory(self):
        folder = self.work / "mlx"
        mlx(folder, 8, 64, {})
        (folder / "tokenizer.json").write_text("{}")
        (folder / "tokenizer_config.json").write_text("{}")
        self.assertEqual(model_files.set_of(model_bits.read_model(str(folder))), "w8")
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, error = self.cli("test/toy", "--private", "--file", f"mlx-swift={folder}")
        self.assertEqual(rc, 0, error)
        plan = self.private_campaign() / "plans"
        campaign = self.private_record_dir()
        manifest = json.loads((campaign / "compare.json").read_text())
        file = next(f for f in manifest["files"] if f["runtime"] == "mlx-swift")
        self.assertEqual(file["shards"], 1)
        self.assertEqual(file["bytes"], (folder / "model.safetensors").stat().st_size)
        staged = plan / "models" / "mlx-swift" / file["repo"].replace("/", "__")
        self.assertEqual(model_files.set_of(model_bits.read_model(str(staged))), "w8")

    def test_mismatched_local_bits_ignore_name(self):
        four = self.work / "misleading-w8.gguf"
        gguf(four, [(name, dims, 2) for name, dims, _ in self.tensors])
        for flags in (["--dry-run"], []):
            with self.subTest(flags=flags), patch.object(compare, "submit_queue") as submit:
                rc, _, error = self.cli("test/toy", "--set", "w8", "--private",
                                        "--file", f"llama.cpp={four}", *flags)
                self.assertEqual(rc, 2)
                self.assertRegex(error, rf"^compare: llama\.cpp: {re.escape(str(four))} holds body 4, .*\. Those are the bits of --set w4, "
                                        r"and this comparison is --set w8\. Use --set w4 for this file\.\n$")
                submit.assert_not_called()
                self.assertFalse(self.private.exists())

    def test_local_bits_of_no_set(self):
        five = self.work / "mine.gguf"
        gguf(five, [(name, dims, 6) for name, dims, _ in self.tensors])  # Q5_0
        rc, _, error = self.cli("test/toy", "--file", f"llama.cpp={five}", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertRegex(error, rf"^compare: llama\.cpp: {re.escape(str(five))} holds body 5, .*\. No comparison takes such a file: it has "
                                r"to be one of --set w4, w8, w4e8, w4h8\.\n$")

    def test_private_queue_and_stage(self):
        with patch.object(compare, "submit_queue", return_value="queue-123") as submit, \
                patch.dict(os.environ, {"WEEKLY_MAC_QUEUE_LANE": "fixture-lane"}):
            rc, output, error = self.cli("test/toy", "--private",
                                        "--file", f"llama.cpp={self.path}")
        self.assertEqual(rc, 0, error)
        submit.assert_called_once()
        self.assertIn("Queue ID: queue-123", output)
        cmd = submit.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--cwd") + 1], str(self.repo))
        self.assertEqual(cmd[cmd.index("--kind") + 1], "bench")
        self.assertIn(f"BENCH_RAW_ROOT={self.private_campaign() / 'raw'}", cmd)
        self.assertTrue(Path(cmd[cmd.index("--summary-dir") + 1]).is_relative_to(self.private.resolve()))
        self.assertFalse((self.repo / "results").exists())
        plan = self.private_campaign() / "plans"
        campaign = self.private_record_dir()
        manifest = json.loads((campaign / "compare.json").read_text())
        catalog = json.loads((plan / "catalog.json").read_text())
        self.assertEqual(catalog["litert-lm"][0]["chatTemplateThinking"], False)
        self.assertEqual(catalog["litert-lm"][0]["id"], "test/toy-litert/compiled-int8")
        local = next(f for f in manifest["files"] if f["runtime"] == "llama.cpp")
        staged = plan / "models" / "llama.cpp" / local["repo"].replace("/", "__") / self.path.name
        self.assertEqual(staged.read_bytes(), self.path.read_bytes())
        self.assertEqual(local["sha256"], hashlib.sha256(staged.read_bytes()).hexdigest())
        anchor = manifest["anchor"]
        self.assertEqual(anchor["capture_sha256"], compare.answer_check.content_key(
            run_mac_matrix.artifact_path(plan / "models", anchor)))
        self.assertEqual(validate_cells.validate_file(plan / "compare.cells", require_anchor=True)[0], [])
        self.assertIn(str(plan / "compare.cells"), cmd)
        self.assertEqual(cmd[cmd.index("--") + 1:], [
            "env", f"BENCH_RAW_ROOT={campaign.parent}", f"BENCH_EXTRA_CATALOG={plan / 'catalog.json'}",
            f"BENCH_MODELS_DIR={plan / 'models'}", f"HF_HUB_CACHE={plan / 'models/.home/.cache/huggingface/hub'}",
            f"HF_HOME={plan / 'models/.home/.cache/huggingface'}", f"BENCH_MODEL_HOME={plan / 'models/.home'}",
            "HF_HUB_OFFLINE=1", "ROUNDS=1", "GATE_RETRY=0", sys.executable,
            str(self.repo / "scripts/run_mac_matrix.py"), str(plan / "compare.cells"),
            "--campaign", campaign.name, "--summary-dir", str(self.private_campaign() / "summary"), "--cleanup-staged"])
        self.assertEqual(cmd[cmd.index("--lane") + 1], "fixture-lane")
        self.assertEqual(cmd[cmd.index("--hold-max") + 1], "4403")
        # The queue numbers an entry only with a dry check: an env switch, the body word for word, the runner's --dry-run.
        body = cmd[cmd.index("--") + 1:]
        self.assertEqual(shlex.split(cmd[cmd.index("--dry-check") + 1]),
                         ["env", "COMPARE_DRY_CHECK=1", *body, "--dry-run"])

    def printed_command(self, output, name):
        line, = [line for line in output.splitlines() if line.startswith(f"{name}: ")]
        return shlex.split(line.split(": ", 1)[1])

    def test_dry_run_without_a_queue_prints_the_direct_command(self):
        rc, output, error = self.cli("test/toy", "--dry-run")
        self.assertEqual(rc, 0, error)
        queued = self.printed_command(output, "Queue")
        self.assertEqual(queued[:3], [sys.executable, str(self.queue), "add"])
        self.assertNotIn("Run: ", output)
        self.no_local_tools()
        for missing in ("", str(self.work / "no-such-folder")):  # no key, and a key whose file is not there
            with self.subTest(quiet_tools=missing), patch.dict(os.environ, {"BENCH_QUIET_TOOLS": missing}):
                rc, output, error = self.cli("test/toy", "--dry-run", "--verbose")
                self.assertEqual(rc, 0, error)
                self.assertNotIn("Queue", output)
                self.assertNotIn("band_queue", output)
                run = self.printed_command(output, "Run")
                self.assertEqual(run[0], "env")
                self.assertEqual(run[run.index(sys.executable) + 1], str(self.repo / "scripts/run_mac_matrix.py"))
                # The same body as the queue's, apart from the campaign's own id.
                body = queued[queued.index("--") + 1:]
                self.assertEqual([re.sub(r"-[0-9a-f]{8}-mac", "", part) for part in run],
                                 [re.sub(r"-[0-9a-f]{8}-mac", "", part) for part in body])
        self.assertFalse(self.private.exists())

    def direct(self, *args, codes=(0, 0), during=lambda: None, wrong=()):
        """compare.py with a stub runner that exits with `codes`, and a report that finds `wrong` -> rc, output, error, the steps in their
        order."""
        steps, codes = [], iter(codes)

        def step(_screen, name, command, cwd):
            self.assertEqual((name, cwd), (("dry run", "run")[len(steps)], self.repo))
            during()
            steps.append(command)
            return next(codes)

        def report(directory, mac):
            steps.append(directory)
            return compare_screen.Checks(wrong, [])

        with patch.object(compare.sys, "platform", "darwin"), patch.object(compare_screen.Screen, "step", step), \
                patch.object(compare, "mac_checks", return_value=SimpleNamespace(checks=compare_screen.Checks(wrong, []), arms={}, starts=Mock())), \
                patch.object(compare, "report_campaign", report), patch.object(compare, "submit_queue") as submit:
            rc, output, error = self.cli("test/toy", *args)
        submit.assert_not_called()
        return rc, output, error, steps

    def test_direct_form_runs_the_dry_run_then_the_run_then_the_report(self):
        self.no_local_tools()
        rc, output, error, steps = self.direct("--private", "--verbose")
        self.assertEqual(rc, 0, error)
        body = self.printed_command(output, "Run")
        self.assertEqual(steps, [[*body, "--dry-run"], body, self.private_record_dir()])
        # The files are staged before the first step, and the person is told the time and asked for a quiet machine.
        self.assertTrue((self.private_record_dir() / "compare.json").is_file())
        hold = int(re.search(r"^Hold-max: (\d+)s", output, re.M).group(1))
        self.assertIn(f"This takes up to {-(-hold // 60)} minutes. Close heavy programs first", output)
        self.assertIn(f"Log: {self.private_record_dir() / 'compare.log'}", output)
        self.assertNotIn("Queue", output)

    def test_direct_form_stops_with_the_runner_s_exit_code(self):
        self.no_local_tools()
        for codes, expected, count, step in (((3,), 3, 1, "dry run"), ((0, 75), 75, 2, "run"),
                                             ((0, -15), 143, 2, "run")):
            with self.subTest(codes=codes):
                rc, _, error, steps = self.direct(codes=codes)
                self.assertEqual(rc, expected)
                self.assertEqual(len(steps), count)  # no later step, and no report
                self.assertTrue(all(isinstance(command, list) for command in steps))
                what = {"dry run": "The check before the measurement", "run": "The measurement"}[step]
                self.assertIn(f"compare: {what} stopped (exit code {codes[-1]}). The last lines of the log:", error)
                self.assertRegex(error, r"The whole log: \S+/compare\.log\n" + (
                    r"A program was ended from outside\. Run the command again\." if codes[-1] < 0 else "Open an issue with the log: "))
                shutil.rmtree(self.private)
                _, _, error, _ = self.direct("--verbose", codes=codes)
                self.assertIn(f"the {step} ended with exit code {codes[-1]}", error)

    def test_direct_form_prints_the_table_of_a_finished_capture(self):
        """The runner fails when a file has no number; the person still gets the table with the reason. When it fails after every number
        is there, on a full disk, say, the exit code is the report's, as --report gives it later."""
        self.no_local_tools()
        started = []

        def finished():
            if started:
                (self.private_record_dir() / "artifact_hashes.json").write_text("{}")
            started.append(True)

        for wrong, code in ((("LiteRT-LM has no speed below: a reason.",), 2), ((), 0)):
            started.clear()
            rc, output, error, steps = self.direct("--private", codes=(0, 7), during=finished, wrong=wrong)
            self.assertEqual((rc, error), (code, ""))
            self.assertEqual(steps[2:], [self.private_record_dir()])
            self.assertEqual("\nThe program that measures ended with exit code 7 after every number was there. The log has the reason.\n"
                             in output, not wrong)
            self.assertEqual("Not all checks passed. LiteRT-LM has no speed: a reason." in output, bool(wrong))
            shutil.rmtree(self.private)

    def test_direct_form_returns_two_when_the_report_refuses(self):
        self.no_local_tools()
        for flags in ((), ("--verbose",)):
            with patch.object(compare.sys, "platform", "darwin"), \
                    patch.object(compare_screen.Screen, "step", return_value=0):
                result = self.cli("test/toy", *flags)  # the stub writes no record
            self.assertEqual(result[0], 2)
            self.assertIn("LiteRT-LM has no speed below: the measurement did not finish.\n", result[1])

    def mac_record(self, runtime, model, task, i, speed, revision=""):
        """One run as the Mac program writes it. It carries the full ModelInfo catalog entry and a top-level
        modelRevision. There is no model.sha256 or contentHash."""
        record = {
            "schemaVersion": 1, "id": f"{runtime}-{model['id']}-{task}-{i}", "runtime": runtime,
            "engineVersion": "v1.0", "timestamp": f"2026-12-21T00:00:0{i}Z", "model": model, "modelRevision": revision, "task": task,
            "device": {"modelIdentifier": "Mac16,9", "systemName": "macOS", "systemVersion": "Version 27.0",
                       "physicalMemoryMB": 131072, "batteryLevel": -1, "batteryState": "unknown",
                       "processorCount": 16, "buildConfiguration": "Release", "initialThermalState": "nominal",
                       "isLowPowerModeEnabled": False},
            "parameters": {"maxTokens": 256, "temperature": 0, "topP": 1},
            "conditions": {"promptVersion": "noref-2026-10-19", "busyOthers": []},
            "metrics": {"promptTokenCount": 1024, "generatedTokenCount": 256, "contextTokensConfigured": 2048,
                        "coldRun": i == 0, "promptTokensPerSecond": 10 * speed, "decodeTokensPerSecond": speed,
                        "initialThermalState": "nominal", "peakThermalState": "nominal",
                        "finalThermalState": "nominal"},
            "outputSample": "The model runs locally on the device."}
        if task == compare.TASKS[1]:
            del record["parameters"], record["outputSample"]
            record["conditions"] = {"run": i + 1, "runs": 4, "instrument": runtime, "busyOthers": []}
        elif runtime == "llama.cpp":
            record["conditions"].update(chatTemplate="jinja", thinking="template-default",
                                        flashAttn="auto, set to enabled", contextTokensAllocated=2048)
        return record

    def test_a_second_warm_up_does_not_replace_a_counted_run(self):
        record = self.mac_record

        def restarted(runtime, model, task, i, speed, revision=""):
            run = record(runtime, model, task, i, speed, revision)
            if runtime == "llama.cpp" and task == compare.TASKS[1] and i == 2:
                run["metrics"]["coldRun"] = True
            return run

        with patch.object(self, "mac_record", restarted):
            rc, output, error, _ = self.measured("--private")
        self.assertEqual((rc, error), (2, ""), output)
        self.assertIn("llama.cpp on its own benchmark, start 1 is missing or incomplete.", output.splitlines()[-1])
        self.assert_read_again(self.private_campaign(), output, rc)

    def test_a_start_needs_both_speeds_of_each_counted_run(self):
        rows = {n: dict(prefill_tps="100", decode_tps="10", ttft_ms="", text_check="") for n in compare_starts.COUNTED}
        self.assertIsNotNone(compare_starts.start_row(rows))
        for metric in ("prefill_tps", "decode_tps"):
            self.assertIsNone(compare_starts.start_row({**rows, 3: dict(rows[3], **{metric: ""})}))

    def test_a_garbled_answer_leaves_the_other_task_in_order(self):
        broken = "The phone of of cloud the was battery seven green to into local an ran quickly beside memory chair about offline."
        rc, output, error, _ = self.measured("--private", replies={"llama.cpp": broken})
        self.assertEqual((rc, error), (2, ""), output)
        text, benchmark = output.split(f"| {compare.TASKS[1]} |")
        why = "the words of the reply are out of order"
        self.assertIn(f"  no order: {why}", text)
        self.assertIn("LiteRT-LM / llama.cpp", benchmark)
        self.assertNotIn(why, benchmark)
        self.assertIn("toy.gguf gave a broken reply on the long text.", benchmark)
        self.assert_read_again(self.private_campaign(), output, rc)

    def test_only_the_same_engine_and_file_share_a_finding(self):
        text, benchmark = compare.TASKS
        source = ("llama.cpp", "one", text)
        other = ("llama.cpp", "one", benchmark)
        arms = dict.fromkeys((source, other, ("llama.cpp", "two", benchmark), ("litert-lm", "one", benchmark)),
                             dict(records=(), reply_clocks=None))
        local = {source: ["the prompt came from a cache"]}
        self.assertEqual(compare.order_doubts(local, {}, arms), local)
        broken = {source: "the words of the reply are out of order"}
        self.assertEqual(compare.order_doubts(local, broken, arms),
                         {**local, other: ["llama.cpp on the long text: the words of the reply are out of order"]})

    def test_a_mac_report_names_nobody_by_a_wrong_clock_or_in_low_power_mode(self):
        """Two engines, files with the same bits, from the records to the lines under the tables. LiteRT-LM is the faster one, or both are equally
        fast and one of them says more than its runs show."""
        known = next(e for e in render_leaderboard._known_bits()[0].values() if e["read_from"].endswith("Qwen3-0.6B-Q8_0.gguf"))
        unfit = "the speeds of one side do not fit the time its runs took"
        both, turn = ("litert-lm", "llama.cpp"), lambda *cell: [(r, t) for t in compare.TASKS for r in ("litert-lm", "llama.cpp")].index(cell)
        text = ("On-device AI keeps the data on the phone, answers without a network, costs nothing for each request and starts at once. A camera can name a "
                "plant, a microphone can turn speech into text, and a keyboard can finish a sentence while nobody listens.")
        for who, true, says, busy, low, named, words in (
                ("litert-lm", 2, 1, (), (), 4, ()), ("litert-lm", 1.12, 1, ("Browser:5%", "WindowServer:20%"), (), 4, ()),
                ("litert-lm", 1, 2, (), (), 0, (unfit,)), ("llama.cpp", 1, 1.5, (), (), 0, (unfit, " by the engine's clock, ")),
                ("litert-lm", 2, 1, (), ("llama.cpp",), 0, ("llama.cpp has no speed below: the system's Low Power Mode was on.",)),
                ("litert-lm", 2, 1, (), both, 0, ("LiteRT-LM has no speed below: the system's Low Power Mode was on.",)),
                ("litert-lm", 2, 1, (), ("litert-lm",), 0, ("LiteRT-LM has no speed below: the system's Low Power Mode was on.",)),
                ("litert-lm", 2, 1, ("compiler:780%",), (), 0, ("start 1 did not count because the Mac was busy.",))):
            def record(runtime, model, task, i, _speed, revision=""):
                out, mine = self.mac_record(runtime, model, task, i, 1, revision), runtime == who  # noqa: B023
                reply, over = (100 + i / 10) * (true if mine else 1), says if mine else 1  # noqa: B023
                out["metrics"].update(promptTokensPerSecond=10 * reply * over, decodeTokensPerSecond=reply * over, timeToFirstTokenMS=1000 * (102.4 / reply + 1 / reply),
                                      harnessStamp="r4+litert-one-engine", firstStepAtMostMS=1000 / reply)
                if task == compare.TASKS[0]:
                    out["metrics"].update(promptTokensPerSecondWallClock=9.9 * reply, decodeTokensPerSecondWallClock=reply)
                    out["outputSample"] = text
                else:
                    out["metrics"]["wallSeconds"] = 1024 / (10 * reply) + 256 / reply + .004
                out["timestamp"] = f"2026-12-21T00:0{turn(runtime, task) if runtime in both else 9}:0{i}Z"
                out["conditions"]["busyOthers"], out["device"]["isLowPowerModeEnabled"] = list(busy), runtime in low  # noqa: B023
                return out
            with self.subTest(who=who, true=true, says=says, busy=busy, low=low), patch.object(render_leaderboard, "_bits", lambda _: known):
                one = CompareTest("measured")   # a comparison has a checkout of its own
                one.setUp()
                one.mac_record = record
                try:
                    rc, out, err, _ = one.measured("--private")
                    one.assert_read_again(one.private_campaign(), out, rc)
                finally:
                    one.doCleanups()
                bad = bool(busy and busy[0] == "compiler:780%") or any(word == unfit or " has no speed " in word for word in words)
                self.assertEqual((rc, "ll checks passed" in out.replace("Not all checks passed", "")), (2, False) if bad else (0, True), out)
                if unfit in words:
                    name = {"litert-lm": "LiteRT-LM"}.get(who, who)
                    self.assertRegex(out, rf"/compare\.log\nNot all checks passed\. .*{re.escape(name)} on its own benchmark: its speed at reading the "
                                          r"prompt and at writing the answer does not fit the time its runs took, so it is not a result\..*\n$")
                self.assertEqual(out.count("litert-lm is faster (same bits)"), named, out + err)
                self.assertNotIn("llama.cpp is faster", out)
                for word in words:
                    self.assertIn(word, out)

    LONG_REPLY = ("On-device AI keeps the data on the phone, answers without a network, costs nothing for each request and starts at once. A "
                  "camera can name a plant, a microphone can turn speech into text, and a keyboard can finish a sentence while nobody listens.")

    def test_a_mac_that_reads_eight_times_as_fast_still_gets_its_answer(self):
        """There a prompt of 1,024 tokens takes 10 to 26 ms, and the first text some reply steps more: up to three times the prompt's time. An honest
        record is not refused; one whose prompt speed is not true still is. Both on the long text and in the engines' own benchmark."""
        known = next(e for e in render_leaderboard._known_bits()[0].values() if e["read_from"].endswith("Qwen3-0.6B-Q8_0.gguf"))
        # tokens a second of the prompt, s from there to the first text
        true = {"litert-lm": (100000, .012), "llama.cpp": (40000, .018)}
        for who, over, faster in ((None, 1, 1), ("llama.cpp", 8, 0), ("llama.cpp", 40, 0)):
            def record(runtime, model, task, i, _speed, revision=""):
                out, (prompt, late), reply = self.mac_record(runtime, model, task, i, 1, revision), true.get(runtime, (40000, .018)), 170 + i / 10
                first = 1024 / prompt + late
                out["metrics"].update(promptTokensPerSecond=prompt * (over if runtime == who else 1), decodeTokensPerSecond=reply, firstTokenLatencyMS=1000 * first,  # noqa: B023
                                      harnessStamp="r4+litert-one-engine", firstStepAtMostMS=1000 * late)
                if task == compare.TASKS[0]:
                    out["metrics"].update(promptTokensPerSecondWallClock=1024 / first, decodeTokensPerSecondWallClock=reply)
                    out["outputSample"] = self.LONG_REPLY
                else:
                    out["metrics"]["wallSeconds"] = 1024 / prompt + 256 / reply + .003
                turn = [(t, r) for t in compare.TASKS for r in true].index((task, runtime)) if runtime in true else 9
                out["timestamp"] = f"2026-12-21T00:0{turn}:0{i}Z"
                return out
            no_gain = patch.object(render_leaderboard.widths, "prompt_lines", return_value={})        # of a repeated token: another test's (test_same_state)
            with self.subTest(who=who, over=over), patch.object(render_leaderboard, "_bits", lambda _: known), no_gain:
                one = CompareTest("measured")   # a comparison has a checkout of its own
                one.setUp()
                one.mac_record = record
                try:
                    _, out, err, _ = one.measured()
                finally:
                    one.doCleanups()
                self.assertEqual(out.count("prompt: litert-lm is faster (same bits)"), faster, out + err)
                if who is None:     # 22.24 ms at the slow end of the estimate, plus 3 ms of the call, against 25.6 ms
                    self.assertIn("prompt: no order: the faster side leaves 0.003 s of each call out of its times, leaving a lead of 1.4 %", out)
                self.assertNotIn("llama.cpp is faster", out)
                for words in ("the side with the higher prompt speed was not ahead with its first text", "the speeds of one side do not fit the time its runs took"):
                    self.assertEqual(out.count(words), 0 if who is None else 1, words)

    def measured(self, *args, said={}, lost=(), looping=(), reading={}, writing={}, hot=(), replies={}, code=0):
        """compare.py in the foreground. A stand-in runner prints the real one's lines (its own, and `said` for a
        measurement) and writes its records, none for the `lost` ones, with the `reading` and
        `writing` speeds of the counted runs and the `replies` of a runtime to the long text
        -> rc, output, error, the log's text."""
        self.no_local_tools()
        logs = []

        def step(screen, name, command, _cwd):
            logs.append(screen.log_path)

            def say(text):
                for line in f"{text}\n".splitlines(True):  # as a pipe gives them
                    screen.write(line.encode())

            if name == "dry run":
                say("DRY-RUN env HOME=/x BENCH_MODEL_HOME=/x yardstick run --runtime mlx-swift")
                return 0
            directory = screen.log_path.parent
            manifest = json.loads((directory / "compare.json").read_text())
            files = {(file["runtime"], file["model_id"]): file for file in run_mac_matrix.capture_files(manifest)}
            catalog = json.loads(next(directory.parents[1].rglob("catalog.json")).read_text()) if "--private" in args \
                else json.loads((self.private_campaign() / "catalog.json").read_text())
            texts, hashes, broken = [], {}, set()
            cells = next(self.private_campaign().rglob("compare.cells")).read_text()
            rows = [line.split() for line in cells.splitlines()]
            speeds_by_cell = {}
            for number, (_, runtime, model_id, task, *options) in enumerate(rows):
                start = int(dict(word.split("=", 1) for word in options).get("start", "1"))
                base = speeds_by_cell.setdefault((runtime, model_id, task), 100 * (len(speeds_by_cell) + 1))
                if number:
                    say("=== cooldown 30s ===\n")
                say(f"=== CELL {runtime} / {model_id} / {task} ctx=2048 runs=4 round={start} (10:00:00) ===")
                say("[HubBridge] using staged directory /x")
                for line in said.get((runtime, task), ()) if start == 1 else ():
                    say(line)
                    if line.startswith("GATE_FAIL "):
                        with (directory / "FLAGGED.txt").open("a") as stream:
                            stream.write(f"{line}\n")
                if (runtime, task) in lost or (runtime, task, start) in lost:
                    with (directory / "FAILURES.txt").open("a") as stream:
                        stream.write(f"FAIL {runtime} {model_id} {task} round={start}\n")
                    continue
                file = files[runtime, model_id]
                model = next((entry for entry in catalog.get(runtime, []) if entry["id"] == model_id),
                             {"id": model_id, "hfRepoId": file["repo"]})
                records = [self.mac_record(runtime, model, task, i, base + i, file.get("revision", ""))
                           for i in range(3 if "anchor=1" in options else 4)]
                for record, speed in zip(records[1:], reading.get((runtime, task), ())):
                    record["metrics"]["promptTokensPerSecond"] = speed
                speeds = writing.get((runtime, task), ())
                for record, speed in zip(records, (*speeds[:1], *speeds)):      # the first run, which does not count, holds the speed of the second
                    record["metrics"]["decodeTokensPerSecond"] = speed
                for i, record in enumerate(records):
                    record["id"] += f"-{start}"
                    record["timestamp"] = f"2026-12-21T00:{number:02d}:{i:02d}Z"      # one measurement after the other
                    if task == compare.TASKS[0]:
                        record["outputSample"] = replies.get(runtime, self.LONG_REPLY)
                if (runtime, task) in hot:
                    for record in records:
                        record["metrics"]["initialThermalState"] = "serious"
                (directory / f"{number}_start{start}.jsonl").write_text("".join(f"{json.dumps(r)}\n" for r in records))
                hashes.update({record["id"]: file["sha256"] for record in records})
                if task == compare.TASKS[0]:
                    texts += records
                    broken |= {record["id"] for record in records if runtime in looping}
            say(f"\n=== campaign dir: {directory} ===\n")
            say(f"HOLD  {directory.name}  (hand run)  not-job\nPASS 0  HOLD 1  FAIL 0  of 1")
            self.write_screen(directory, texts, broken)
            (directory / "artifact_hashes.json").write_text(json.dumps(hashes))
            return code

        with patch.object(compare.sys, "platform", "darwin"), patch.object(compare_screen.Screen, "step", step), \
                patch.object(compare_screen, "this_mac", return_value="Apple M4 Max, 128 GB, macOS 27.0"):
            rc, output, error = self.cli("test/toy", *args)
        return rc, output, error, logs[0].read_text() if logs else ""

    def planted_reports(self, faults):
        """Two tasks with a clear speed gap, with one fault planted at a time."""
        text, native = compare.TASKS
        runtime = "llama.cpp"
        record, write_screen = self.mac_record, self.write_screen
        for fault in faults:
            if self.private.is_dir():
                shutil.rmtree(self.private)
            seen = {}

            def run(engine, model, task, i, speed, revision=""):
                sample = record(engine, model, task, i, speed, revision)
                of = seen.setdefault(engine, model["id"])
                rate = 90 if engine == runtime and model["id"] == of else 230 if engine == runtime else 350
                if fault == "rough spread" and engine == runtime and task == text:
                    rate = (90, 90, 90, 350)[i]
                metrics, how = sample["metrics"], sample["conditions"]
                metrics.update(promptTokensPerSecond=10 * rate, decodeTokensPerSecond=rate,
                               firstStepAtMostMS=1000 / rate, harnessStamp="r4+litert-one-engine")
                if task == text:
                    metrics.update(promptTokensPerSecondWallClock=9.9 * rate, decodeTokensPerSecondWallClock=rate)
                else:
                    metrics["wallSeconds"] = 1024 / (10 * rate) + 256 / rate + .004
                metrics["timeToFirstTokenMS"] = 1000 * (102.4 / rate + 1 / rate)
                if engine == runtime and task == native:
                    if fault == "broken replies in both tasks":
                        how["textCheck"] = {"status": "FAIL", "flags": ["reply-empty"]}
                    if fault == "error exit":
                        how["protocolFlags"] = ["engine-exit-7"]
                    if fault == "clock doubt":
                        metrics["wallSeconds"] *= 10
                    if fault == "busy machine":
                        how["busyOthers"] = ["compiler:780%"]
                return sample

            def screen(directory, records, failures):
                if fault == "unchecked reply":
                    records = [row for row in records if row["runtime"] != runtime]
                if fault == "one failed pass":
                    failures = {next(row["id"] for row in records if row["runtime"] == runtime and not row["metrics"]["coldRun"])}
                if fault == "one of two files":
                    failures = {row["id"] for row in records if row["model"]["id"] == seen[runtime]}
                write_screen(directory, records, failures)

            flags = self.two_files(runtime, "old.gguf", "new.gguf")[1] if fault == "one of two files" else ()
            broken = (runtime,) if fault in ("broken reply", "broken replies in both tasks") else ()
            lost = ((runtime, native, 2),) if fault == "missing launch" else ()
            replies = {runtime: None} if fault == "unchecked reply" else {}
            with patch.object(self, "mac_record", run), patch.object(self, "write_screen", screen), \
                    patch.object(render_leaderboard, "_bits", return_value=self.bits):
                rc, output, error, _ = self.measured("--private", *flags, looping=broken, lost=lost, replies=replies)
                self.assertEqual(error, "", output)
                saved = self.assert_read_again(self.private_campaign(), output, rc)
            order = {}
            for task in compare.TASKS:
                table = next(part for part in output.split("\n\n") if f" | {task} | ctx=" in part)
                self.assertIn(table, saved)
                order[task] = bool(re.search(r"^  (?:prompt|reply): .*\b(is faster|is the fastest|gives more)", table, re.M))
            yield fault, rc, order, output

    def test_only_a_broken_reply_leaves_an_order_in_the_other_task(self):
        outcomes = {
            "control": (0, True, True),
            "one failed pass": (2, False, True),
            "broken reply": (2, False, True),
            "broken replies in both tasks": (2, False, False),
            "one of two files": (2, False, True),
            "missing launch": (2, False, False),
            "error exit": (2, False, False),
            "unchecked reply": (2, False, False),
            "clock doubt": (2, False, False),
            "busy machine": (2, False, False),
            "rough spread": (0, False, True),
        }
        for fault, code, order, output in self.planted_reports(outcomes):
            with self.subTest(fault=fault):
                self.assertEqual((code, *(order[task] for task in compare.TASKS)), outcomes[fault], output)
                if fault == "one of two files":
                    note = "old.gguf gave a broken reply on the long text. Its speed there is not a result."
                    self.assertIn(note, output)
                    self.assertNotIn("new.gguf gave a broken reply", output)

    INTERNAL = re.compile(r"\b(HOLD|hold|not-job|anchors?|campaigns?|cells?|gate|quarantine|sittings?|pins?|pinned|(?-i:DRY-RUN)|"
                          r"admission|admitted|preflight|timing queue|same-bits)\b", re.I)

    def assert_plain(self, output):
        """The words of a reader, in lines that a pipe and a file can take."""
        self.assertEqual(self.INTERNAL.findall(output.replace("2026-", "")), [])
        self.assertEqual(re.findall(r"[\x00-\x09\x0b-\x1f\x7f]", output), [])

    def test_the_fastest_and_the_slowest_of_three_runtimes(self):
        """Numbers that are about the same share the word, and a chain of them has nobody at an end that is not clear. A reply that goes round in circles
        has no place in the order. The sign beside it points to the reason below."""
        known = next(e for e in render_leaderboard._known_bits()[0].values() if e["read_from"].endswith("Qwen3-0.6B-Q8_0.gguf"))
        names, loop = {"litert-lm": "LiteRT-LM", "mlx-swift": "MLX", "llama.cpp": "llama.cpp"}, "The phone answers at once. " * 40
        doing, apart = r"(?:reading the prompt and at )?writing the answer", "\n  \u203b LiteRT-LM, (?:prompt and )?reply: the reply repeats itself"
        for speeds, loops, says, last in (
                ((300, 200, 100), (), "LiteRT-LM is the fastest, llama.cpp the slowest", f"LiteRT-LM is the fastest of all 3 on the GPU at {doing}"),
                ((100, 200, 300), (), "llama.cpp is the fastest, LiteRT-LM the slowest", f"llama.cpp is the fastest of all 3 on the GPU at {doing}"),
                ((204, 200, 100), (), "LiteRT-LM and MLX are the fastest (about the same), llama.cpp the slowest",
                 rf"LiteRT-LM and MLX are the fastest of all 3 on the GPU at {doing} \(about the same\)"),
                ((98, 100, 200), (), "llama.cpp is the fastest, LiteRT-LM and MLX the slowest (about the same)", f"llama.cpp is the fastest of all 3 on the GPU at {doing}"),
                ((200, 201, 202), (), "LiteRT-LM, llama.cpp and MLX are about the same", f"all 3 on the GPU are about the same at {doing}"),
                ((200, 192, 184), (), "no order; MLX is about the same as LiteRT-LM and llama.cpp", None),
                ((300, 200, 100), ("litert-lm",), "no order for LiteRT-LM \u203b", None),
                ((195, 200, 100), ("litert-lm",), "no order for LiteRT-LM \u203b", None),
                ((50, 200, 100), ("litert-lm",), "MLX is faster than llama.cpp (LiteRT-LM \u203b left out)", None)):
            with self.subTest(speeds=speeds, loops=loops), patch.object(render_leaderboard, "_bits", lambda _: known):
                one = CompareTest("measured")   # a comparison has a checkout of its own
                one.setUp()
                try:
                    one.published_mlx()
                    replies = {(runtime, task): [speed, speed * 1.001, speed * 1.002] for runtime, speed in zip(names, speeds) for task in compare.TASKS}
                    _, out, err, _ = one.measured(writing=replies, replies=dict.fromkeys(loops, loop))
                finally:
                    one.doCleanups()
                table = out.split(f"| {compare.TASKS[0]} |")[1].split("\n\n")[0]
                line, = (line for line in table.split("On the GPU, all 3 together:\n")[1].splitlines() if line.startswith("  reply: "))
                self.assertEqual(line, f"  reply: {says}", err)
                (self.assertRegex if loops else self.assertNotRegex)(table, apart)
                sentences = re.findall(rf"On the long text, ([^.]*(?:llama\.cpp[^.]*)*{doing}[^.]*)\.", out.splitlines()[-1])
                self.assertEqual(len(sentences), bool(last), out.splitlines()[-1])
                if last:
                    self.assertRegex(sentences[0], f"^{last}$")
                self.assert_plain(line)

    @staticmethod
    def speeds(prompt, reply, file="", ordered=None):
        return {"engine": "v1.0", "prefill": prompt, "prefill_ordered": ordered or prompt, "warm": reply, "cold_median": reply, "model_file": file}

    def test_an_unreleased_build_has_stars_and_no_place_in_the_order(self):
        names = ("litert-lm", "mlx-swift", "llama.cpp")
        for name in names:
            rows = [(rt, "warm", 200, 40, dict(self.speeds(200, 40), engine="nightly" if name == rt else "v1.0"), []) for rt in names]
            with contextlib.redirect_stdout(io.StringIO()) as out:
                compare.print_table_notes([r[4] for r in rows])
                with patch.object(render_leaderboard, "row_marks", side_effect=AssertionError("only two releases")):
                    self.assertFalse(compare.print_whole_table("mac", compare.TASKS[0], rows))
            self.assertEqual(out.getvalue().strip(), render_leaderboard.BUILD_NOTE)
            self.assertEqual(compare.marked_speeds(rows[names.index(name)][4], 40, {}), ["200.00*", "40.00*"])

    def test_what_the_rule_for_a_whole_table_is_asked(self):
        """The CPU's numbers among themselves and the GPU's among themselves, three or more. A number that is wrong by its own records, one that lies far from
        an earlier one, and a table with first runs of one runtime and later runs of the others, are told to the rule; a speed that is not there is not."""
        task, asked, alone = compare.TASKS[0], [], set()

        def marks(_platform, _task, line, metric, outside, unlike):
            asked.append((metric, list(line), outside, unlike))
            return SimpleNamespace(marks={next(iter(line)): "best", **dict.fromkeys(outside, "grey")}, why=outside, note=("different days", "all of it") if alone else None,
                                   wide=None, notes={key: [("other bits", "all of it")] for key in alone},
                                   pairs={(a, b): "numbers" if {a, b} & {*alone, *outside, *unlike} else "order" for a in line for b in line if a != b and not {a, b} & {*outside}})     # a grey number has no pair

        def lines(platform, *rows):
            asked.clear()
            with patch.object(render_leaderboard, "row_marks", marks), contextlib.redirect_stdout(io.StringIO()) as out:
                return compare.print_whole_table(platform, task, [(*row[:4], self.speeds(*row[2:4]), *(row[4:] or [[]])) for row in rows]), out.getvalue(), list(asked)
        wrong = "mlx-swift", "warm", 2, 2, [f"mlx-swift org/m {task}: its clock is wrong"]
        litert, llama = ("litert-lm", "warm", 3, 3), ("llama.cpp", "warm", None, 1)
        self.assertEqual(lines("mac", litert, wrong, llama), (
            ["On the long text, LiteRT-LM is faster than llama.cpp on the GPU at writing the answer (MLX left out)."],
            "On the GPU, all 3 together:\n  reply: LiteRT-LM is faster than llama.cpp; MLX is not compared: its clock is wrong\n",
            [("decode_tps", ["litert-lm", "mlx-swift", "llama.cpp"], {"mlx-swift": "its clock is wrong"}, {})]))
        moved = f"decode 9.0, but 2.0{compare_screen.EARLIER}earlier"
        _, _, ((*_, outside, unlike),) = lines("mac", litert, (*wrong[:4], [f"mlx-swift org/m {task}: {moved}"]), llama)
        self.assertEqual((outside, unlike), ({}, {"mlx-swift": moved}))
        alone.update(("llama.cpp", "litert-lm"))      # the sign and its reason below, and no word of it in the last line
        self.assertEqual(lines("mac", litert, (*wrong[:4], []), llama)[:2], (
            [], "On the GPU, all 3 together:\n  reply \u203b: no order for LiteRT-LM \u203b and llama.cpp \u203b\n  \u203b reply: different days\n  \u203b LiteRT-LM and llama.cpp, reply: other bits\n"))
        alone.clear()
        cpu = [("litert-lm-cpu", "cold", 9, 9), ("llama.cpp", "cold", 8, 8), ("executorch-cpu", "cold", 7, 7)]
        gpu = [("litert-lm-gpu", "cold", 3, 3), ("llama.cpp-gpu", "cold", 2, 2), ("mlx-gpu", "warm", 1, 1)]
        self.assertEqual(lines("android", cpu[0], gpu[0], cpu[1], gpu[1]), ([], "", []))        # two on each
        found, out, questions = lines("android", *cpu[:2], *gpu)
        self.assertEqual([question[1:] for question in questions], 2 * [([row[0] for row in gpu], {}, {
            "litert-lm-gpu": "first runs", "llama.cpp-gpu": "first runs", "mlx-gpu": "later runs"})])
        self.assertEqual((out.count("together:"), found), (1, []))
        found, out, _ = lines("android", *cpu, *(row[:1] + ("cold",) + row[2:] for row in gpu))
        self.assertEqual(re.findall("On the (.PU), all 3 together:", out), ["CPU", "GPU"])
        self.assertEqual(found, [f"On the long text, LiteRT-LM is the fastest of all 3 on the {place} at reading the prompt and at writing the answer." for place in ("CPU", "GPU")])

    def test_the_words_follow_the_pairs_even_when_two_numbers_share_a_colour(self):
        """On a phone's GPU two numbers 15 % apart can share a colour and still have an order."""
        names = {"a": "LiteRT-LM", "b": "MLX", "c": "llama.cpp"}
        pairs = {pair: "order" for pair in (("a", "b"), ("b", "a"), ("a", "c"), ("c", "a"), ("b", "c"), ("c", "b"))}
        row = SimpleNamespace(marks={"a": "best", "b": "best", "c": "worst"}, notes={}, note=None, wide=None, why={}, pairs=pairs)
        speeds = {"a": 115, "b": 100, "c": 50}

        def words():
            return compare.marked_words(row, names, speeds, compare.fastest_by_order(row, speeds))

        self.assertEqual(words(), "LiteRT-LM is the fastest, llama.cpp the slowest")
        self.assertEqual(compare.fastest_by_order(row, {"a": 115, "b": 100, "c": 50}), (("a",), ("b", "c"), True))
        row.marks = dict.fromkeys(names, "best")
        self.assertEqual(words(), "LiteRT-LM is the fastest, llama.cpp the slowest")
        row.pairs = dict.fromkeys(pairs, "same")
        self.assertEqual(words(), "LiteRT-LM, MLX and llama.cpp are about the same")
        self.assertEqual(compare.fastest_by_order(row, {"a": 103, "b": 101, "c": 100}), (("a", "b", "c"), (), True))
        row.pairs = {**pairs, ("a", "b"): "numbers", ("b", "a"): "numbers", ("a", "c"): "numbers", ("c", "a"): "numbers"}
        self.assertEqual(words(), "no order")
        self.assertIsNone(compare.fastest_by_order(row, {"a": 115, "b": 100, "c": 50}))      # the highest was measured in another way
        row.marks = {"b": "best", "a": "worst"}
        self.assertEqual(compare.fastest_by_order(row, {"a": 40, "b": 100, "c": 50}), (("b",), ("c",), False))
        row.marks = {"a": "best", "b": "best", "c": "worst"}      # one that is as fast by the numbers has no order with the first
        self.assertIsNone(compare.fastest_by_order(row, {"a": 97, "b": 100, "c": 50}))
        row.marks = {}                  # where the rule names nobody, there is no first one
        self.assertIsNone(compare.fastest_by_order(row, {"a": 40, "b": 100, "c": 50}))
        # the row says why two numbers that far apart count as close
        row.wide = "this much from launch to launch", "all of it"
        shown = [(name, "warm", None, speed, self.speeds(None, speed), []) for name, speed in zip(("litert-lm-gpu", "mlx-gpu", "llama.cpp-gpu"), (115, 100, 50))]
        row.marks, row.pairs = {}, {(a, b): "order" for a, *_ in shown for b, *_ in shown if a != b}
        with patch.object(render_leaderboard, "row_marks", lambda *_, **__: row), contextlib.redirect_stdout(io.StringIO()) as out:
            compare.print_whole_table("android", compare.TASKS[0], shown)
        self.assertRegex(out.getvalue(), "(?s)  reply \u203b: .*\n  \u203b reply: this much from launch to launch\n$")

    def test_a_pair_without_an_order_cannot_supply_the_slowest_engine(self):
        names = ("litert-lm", "mlx-swift", "llama.cpp")
        shown = [(name, "warm", None, speed, self.speeds(None, speed), []) for name, speed in zip(names, (100, 100, 45))]
        pairs = {(a, b): "numbers" if "llama.cpp" in (a, b) else "same" for a in names for b in names if a != b}
        row = SimpleNamespace(marks=dict(zip(names, ("best", "best", "worst"))), notes={}, note=("started warm", ""), wide=None, why={}, pairs=pairs)
        with patch.object(render_leaderboard, "row_marks", return_value=row), contextlib.redirect_stdout(io.StringIO()) as out:
            last = compare.print_whole_table("ios", compare.TASKS[0], shown)
        self.assertIn("LiteRT-LM and MLX are about the same (llama.cpp left out)", out.getvalue())
        self.assertNotRegex(out.getvalue(), "fastest|slowest")
        self.assertEqual(last, ["On the long text, LiteRT-LM and MLX on the GPU are about the same at writing the answer (llama.cpp left out)."])

    def test_what_is_said_of_a_number_that_has_no_order_with_each_of_the_others(self):
        """The table shows 120 for LiteRT-LM's prompt speed, and 40 is the number that orders are read from. Where its first word was not timed and one
        of the others has no order with it, it could be the first or the last of all. It is not said to have no order with one that it has an order with."""
        names = ("litert-lm", "mlx-swift", "llama.cpp")
        shown = [(name, "warm", speed, None, self.speeds(speed, None, ordered=ordered), []) for name, speed, ordered in zip(names, (120, 100, 50), (40, 100, 50))]
        first, slow = "MLX is the fastest", "LiteRT-LM \u203b the slowest"
        nobody = "so none is called the fastest or the slowest"
        for few, without, line, last in (
                (row_colours.UNTIMED, names[1:], f"LiteRT-LM \u203b has no order, {nobody}", []),
                (row_colours.UNTIMED, names[2:], f"LiteRT-LM \u203b has no order with llama.cpp, {nobody}", []),
                (row_colours.UNTIMED, (), f"{first}, {slow}", [f"On the long text, {first} of all 3 on the GPU at reading the prompt."]),
                ("other bits", names[1:], "MLX is faster than llama.cpp (LiteRT-LM ※ left out)", ["On the long text, MLX is faster than llama.cpp on the GPU at reading the prompt (LiteRT-LM left out)."])):
            pairs = {(a, b): "numbers" if "litert-lm" in (a, b) and {a, b} & {*without} else "order" for a in names for b in names if a != b}
            row = SimpleNamespace(marks={"mlx-swift": "best", "litert-lm": "worst"}, notes={"litert-lm": [(few, "all of it")]}, note=None, wide=None, why={}, pairs=pairs)
            with self.subTest(few=few, without=without), patch.object(render_leaderboard, "row_marks", lambda *_, **__: row), \
                    patch.object(render_leaderboard, "order", lambda _plat, _task, one, other, _metric: pairs[one[0], other[0]] == "order"), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(compare.print_whole_table("mac", compare.TASKS[0], shown), last)
                self.assertEqual(out.getvalue().splitlines()[1], f"  prompt: {line}")
        # two that are about the same, and a third that is not held against both
        pairs.update({("mlx-swift", "llama.cpp"): "same", ("llama.cpp", "mlx-swift"): "same"})
        row.marks = {"mlx-swift": "best", "llama.cpp": "best", "litert-lm": "worst"}
        with patch.object(render_leaderboard, "row_marks", lambda *_, **__: row), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(compare.print_whole_table("mac", compare.TASKS[0], shown),
                             ["On the long text, MLX and llama.cpp on the GPU are about the same at reading the prompt (LiteRT-LM left out)."])

    def test_two_files_of_one_runtime_are_two_numbers(self):
        shown = [("litert-lm", "warm", None, speed, self.speeds(None, speed, file), []) for file, speed in (("new.litertlm", 200), ("old.litertlm", 100))]
        shown.append(("mlx-swift", "warm", None, 50, self.speeds(None, 50), []))
        asked = []

        def marks(_platform, _task, line, _metric, **_):
            asked.append([runtime for runtime, _ in line.values()])
            return SimpleNamespace(marks=dict(zip(line, ("best", None, "worst"))), notes={}, note=None, wide=None, why={}, pairs={(a, b): "order" for a in line for b in line if a != b})
        with patch.object(render_leaderboard, "row_marks", marks), contextlib.redirect_stdout(io.StringIO()) as out:
            last = compare.print_whole_table("mac", compare.TASKS[0], shown)
        self.assertEqual((asked, out.getvalue()), ([["litert-lm", "litert-lm", "mlx-swift"]],
                                                   "On the GPU, all 3 together:\n  reply: LiteRT-LM (new.litertlm) is the fastest, MLX the slowest\n"))
        self.assertEqual(last, ["On the long text, LiteRT-LM (new.litertlm) is the fastest of all 3 on the GPU at writing the answer."])

    def test_the_guide_has_the_widths_of_the_table(self):
        guide = " ".join((Path(compare.__file__).resolve().parents[1] / "docs/compare.md").read_text(encoding="utf-8").split())
        usual, cpu, reply, prompt = map(int, re.search(
            r"at most (\d+) % apart\. On an Android phone .*? (\d+) % on the CPU, and on the GPU and the NPU (\d+) % for the reply and (\d+) % for the prompt", guide).groups())
        for task in compare.TASKS:
            for platform in ("mac", "ios", "linux"):
                for metric in ("decode_tps", "prefill_tps"):
                    self.assertEqual({row_colours.width(platform, place, metric, task) for place in ("CPU", "GPU")}, {usual})
            self.assertEqual([row_colours.width("android", place, metric, task) for place in ("CPU", "GPU", "NPU") for metric in ("decode_tps", "prefill_tps")],
                             [cpu, cpu, reply, prompt, reply, prompt])

    def test_two_runtimes_have_no_line_about_all_of_them(self):
        _, out, err, _ = self.measured()
        self.assertIn("LiteRT-LM / llama.cpp", out, err)
        self.assertNotIn("together:", out)
        self.assertNotIn("the fastest", out)

    def test_no_word_of_ours_in_what_a_person_reads(self):
        """The help of the everyday commands, the list and the refusals. (The tests of a run, a dry run and a download check their
        own text the same way.)"""
        root = Path(compare.__file__).resolve().parent.parent
        for words in (["--help"], ["compare", "--help"], ["setup", "--help"], ["doctor", "--help"]):
            with self.subTest(command=words):
                done = subprocess.run([sys.executable, str(root / "bench"), *words], capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assert_plain(done.stdout.replace("release-watch", "").replace("pin-watch", ""))
        self.no_local_tools()
        for words in (["--list"], ["test/toy", "--set", "w4"], ["test/toy", "--file", "llama=/x"], ["test/toy", "--device", "x"],
                      ["toys"], ["--report", str(self.work)]):
            with self.subTest(command=words):
                _, output, error = self.cli(*words)
                self.assertTrue(output + error)
                self.assert_plain(output + error)

    def test_screen_of_a_good_run(self):
        rc, output, error, log = self.measured("--private")
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        path = self.private_record_dir() / "compare.log"
        start, _, end = output.partition("1 of 13  ")
        self.assertIn("test/toy with 8-bit weights, on this Mac: Apple M4 Max, 128 GB, macOS 27.0\n"
                      "  LiteRT-LM: toy.litertlm from test/toy-litert, 2100 MB\n", start)
        self.assertIn("  MLX is left out: fixture has no MLX file\n", start)
        self.assertRegex(start, r"13 measurements, with a pause of 1 minute .*\n.*\n.*\n"
                                r"On a quiet Mac with an M4 Max this takes about \d+ minutes\. Allow up to 74 minutes on a slower Mac\.\n")
        self.assertEqual([output.count(str(path)), start.count(str(path))], [2, 1])
        self.assertEqual(re.findall(r"^(\d+ of 13)  (.*)$", output, re.M)[1::3], [
            ("2 of 13", "LiteRT-LM reads a long text and writes an answer"),
            ("5 of 13", "LiteRT-LM reads a long text and writes an answer"),
            ("8 of 13", "LiteRT-LM runs its own benchmark: 1,024 tokens in, 256 out"),
            ("11 of 13", "LiteRT-LM runs its own benchmark: 1,024 tokens in, 256 out")])
        # the speeds of the report, read by the same function
        self.assertIn("\n        Reads 2,020 and writes 202 tokens per second. About ", end)
        self.assertIn("| litert-lm | 2020.00 | 202.00 |", end)
        self.assertNotIn("repeat", end)
        self.assertLess(end.index("All checks passed: "), end.index("| Runtime |"))
        # everything, whole, in the log: the plan, and every line of the runner
        for words in ("Hold-max: ", "mac litert-lm test/toy", "Run: env ", "DRY-RUN env HOME", "=== CELL mlx-swift",
                      "[HubBridge]", "HOLD  ", "PASS 0  HOLD 1"):
            self.assertIn(words, log)

    def test_the_screen_says_which_other_programs_ran(self):
        record = self.mac_record

        def beside(runtime, model, task, i, *more):
            made = record(runtime, model, task, i, *more)
            made["conditions"]["busyOthers"] = ["PerfPowerServices:150%", *(["tar:100%"] if (runtime, task) == ("llama.cpp", compare.TASKS[0]) else [])]
            return made

        with patch.object(self, "mac_record", beside):
            rc, output, error, _ = self.measured("--private")
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        self.assertIn("  during the whole comparison: about 1.5 cores, taken by PerfPowerServices (1.5)\n"
                      "  beside some of them: tar (up to 1.0 cores, 1 of 5)\n", output)
        # the numbers carry the mark that every table gives them
        self.assertIn("| 202.00 ⚠ other programs ran beside a launch (1.5 cores, seen just before it); ", output)
        self.assertIn("| 302.00 ⚠ other programs ran beside a launch (2.5 cores, seen just before it); ", output)
        self.assertNotIn("Other programs", self.measured("--private")[1])

    def test_screen_of_a_repeat(self):
        gate = "=== gate: SPREAD 14.8 — quarantine + cooldown 180s, re-run once ==="
        again = "        The 3 counted runs were 14.8 % apart. Waiting 3 minutes, then measuring this file once more.\n"
        key = "llama.cpp", compare.TASKS[0]
        rc, output, error, _ = self.measured(said={key: [gate]})
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        self.assertIn(f"3 of 13  llama.cpp reads a long text and writes an answer\n{again}        Reads ", output)
        self.assertIn("All checks passed", output)
        self.assertIn("One measurement had to be repeated; only the repeat counts.", output)
        shutil.rmtree(self.private)
        failed = "GATE_FAIL llama.cpp test/toy-gguf/toy long-context-1024-gen256 first='SPREAD 14.8' retry='SPREAD 9.1' (x)"
        rc, output, error, _ = self.measured("--private", said={key: [gate, failed]}, writing={key: (100, 105, 109.555)})
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        self.assertIn("The repeat was no better: the 3 counted runs were 9.1 % apart. Take its speed as a rough one.", output)
        rough = ("Everything was measured. One speed is rough: llama.cpp on the long text, writing the answer, its runs lie 9.1 % apart; "
                 "run it again when the computer is quiet.\n")
        self.assertIn(rough + "Not every two of the speeds below can be compared: under each ratio stands which is faster, or why "
                      "neither is called so. One measurement had to be repeated; only the repeat counts.\n", output)
        self.assertTrue(output.endswith("/compare.log\n" + rough), output)
        self.assertNotIn("ll checks passed", output)
        self.assertIn(" | 105.00 (rough) | 3 | 9.10 | ", output)
        self.assertRegex(output, r"\nLiteRT-LM / llama\.cpp \(.*\): prefill \d\.\d\dx, decode \d\.\d\dx \(rough\)\n")
        self.assert_read_again(self.private_campaign(), output, 0)

    def test_screen_of_reading_speeds_that_do_not_agree(self):
        """The writing speeds agree, so the runner repeats nothing."""
        rc, output, error, _ = self.measured("--private", reading={("llama.cpp", compare.TASKS[0]): (1090, 1271, 1453)})
        self.assertEqual((rc, error), (0, ""))
        self.assert_read_again(self.private_campaign(), output, 0)
        self.assert_plain(output)
        end = output.partition("13 of 13  ")[2]
        self.assertTrue(end.endswith("\nEverything was measured. One speed is rough: llama.cpp on the long text, reading the prompt, its "
                                     "runs lie 28.6 % apart; run it again when the computer is quiet.\n"), end)
        self.assertNotIn("ll checks passed", end)
        self.assertNotIn("The speeds below can be compared", end)
        self.assertIn(" | 1271.00 (rough) | ", end)
        text, native = [line for line in end.splitlines() if line.startswith("LiteRT-LM / llama.cpp ")]
        self.assertTrue(text.endswith("): no prefill ratio (of the prefill speeds, llama.cpp's are 28.6 % apart), decode 0.67x"), text)
        self.assertTrue(native.endswith("): prefill 0.80x, decode 0.80x (≠ new engine in a used process / after a full pass)"), native)
        shutil.rmtree(self.private)
        rc, output, _, _ = self.measured(reading={("llama.cpp", compare.TASKS[0]): (1240, 1271, 1303)})  # 4.96 %
        self.assertEqual(rc, 0)
        self.assertIn("All checks passed: every run finished, every answer passed the text check, and the runs of each file "
                      "agree within 5 %, in reading and in writing.\n", output)
        self.assertNotIn("no prefill ratio", output)

    def test_what_the_runners_check_found_twice(self):
        """A measurement that was hot or had one slow run gives rough speeds, one without all its speeds no result, and a reference
        that was not steady says so of this Mac."""
        model = "test/toy-gguf/toy"
        reference = tuple(model_list.MAC_ANCHOR.split()[1:4])
        for (runtime, mid, task), kind, code, last in (
                (("llama.cpp", model, compare.TASKS[0]), "COLLAPSE", 0,
                 "Everything was measured. These speeds are rough: llama.cpp on the long text, reading the prompt and writing the answer, one "
                 "run was less than half as fast as the others; run it again when the computer is quiet."),
                (("llama.cpp", model, compare.TASKS[1]), "DEAD 1", 2,
                 "Not all checks passed. For llama.cpp on its own benchmark, 1 of the 4 runs gave no speed, in the repeat too: that speed is "
                 "not a result."),
                (reference, "SPREAD 9.1", 0, "Everything was measured. This Mac was not steady: for the reference, the 3 counted runs were "
                                             "9.1 % apart, in the repeat too.")):
            with self.subTest(kind):
                rc, output, error, _ = self.measured("--private", said={(runtime, task): [
                    f"GATE_FAIL {runtime} {mid} {task} first='{kind}' retry='{kind}' (x)"]})
                self.assertEqual((rc, error, output.splitlines()[-1]), (code, "", last))
                self.assertEqual(output.count(" (rough) | "), 2 if kind == "COLLAPSE" else 0)
                self.assert_read_again(self.private_campaign(), output, code)
                shutil.rmtree(self.private)

    def test_a_text_in_the_fixed_length_row_keeps_its_orders_and_its_flags(self):
        """The row is named with its prompt everywhere: in the orders under the ratio, and where the runner's check flagged it."""
        task, record = compare.TASKS[1], self.mac_record

        def text(runtime, model, task, i, speed, revision=""):
            run = record(runtime, model, task, i, 200 if runtime == "litert-lm" else 100, revision)
            if task == compare.TASKS[1] and runtime == "litert-lm":
                run["conditions"]["nativePrompt"] = "text"
            return run

        for kind, code in ((None, 0), ("DEAD 1", 2)):
            with self.subTest(kind=kind), patch.object(self, "mac_record", text):
                line = [f"GATE_FAIL litert-lm test/toy-litert/compiled-int8 {task} native-prompt=text first='{kind}' retry='{kind}' (x)"] if kind else []
                rc, output, error, _ = self.measured("--private", "--native-prompt", "text", said={("litert-lm", task): line})
                self.assertEqual((rc, error), (code, ""), output)
                table = output.split(f"| {task} |")[1]
                self.assertIn("| litert-lm native-prompt=text |", table)
                self.assertRegex(table, r"\n  prompt: .*\n  reply: ")
                self.assertEqual("1 of the 4 runs gave no speed" in output.splitlines()[-1], bool(kind), output)
                self.assert_read_again(self.private_campaign(), output, rc)
                shutil.rmtree(self.private)

    def test_too_few_starts_are_said_with_how_many_more_it_takes(self):
        """One text for every device, in place of what else follows from too few starts."""
        first = "too few starts. An order needs 3 of each engine that count: 2 more of LiteRT-LM"
        near = "measured with a single launch on one side and no more than 10 % apart"
        for starts, words, said in (
                ((1, 3), "one side has fewer than 3 launches", first), ((1, 3), f"one side has fewer than 3 launches; one side has fewer than 9 counted passes; {near}", first),
                ((1, 3), "their context lengths are 2,048 and 4,096; one side has fewer than 3 launches", f"their context lengths are 2,048 and 4,096; {first}"),
                ((1, 1), "one side has a single launch, and here one launch a side gave false orders",
                 "too few starts. An order needs 2 of each engine that count: 1 more of LiteRT-LM and 1 more of llama.cpp"),
                ((1, 2), near, "too few starts. An order needs 2 of each engine that count: 1 more of LiteRT-LM"),
                ((3, 3), "too near each other", "too near each other")):
            with self.subTest(words=words):
                pair = [(runtime, {"launches": list(range(count))}) for runtime, count in zip(("litert-lm", "llama.cpp"), starts)]
                self.assertEqual(compare.starts_first(f"no order: {words}", pair), f"no order: {said}")
        self.assertEqual(compare.starts_first("no order: about the same (within 5 %)", pair), "about the same (within 5 %)")

    def test_an_order_over_a_rough_speed_says_a_range(self):
        """Who is faster is the leaderboard's own rule. Where a speed is rough, how many times as fast is said from its slowest run to its
        fastest."""
        def arm(low, middle, high, **spreads):
            return {"prefill": middle, "prefill_ordered": middle, "warm": middle, "cold_median": middle,
                    "ranges": dict.fromkeys(("prefill_tps", "decode_tps"), [low, high, 3]),
                    **dict.fromkeys(("spread", "cold_spread", "prefill_spread"), 5), **spreads}

        slow, faster, no = arm(10, 10, 10), "litert-lm is faster (same bits)", "no order: too near each other"
        for spreads, regime, order, prompt, reply in (
                ({}, "warm", (0, "same bits"), faster, faster), ({"spread": 60}, "warm", (0, "same bits"), faster, faster + ", 2.40 to 4.20 times"),
                ({"spread": 60}, "warm", None, no, no), ({"spread": 60}, "cold", (0, "same bits"), faster, faster),
                ({"cold_spread": 60}, "cold", (0, "same bits"), faster, faster + ", 2.40 to 4.20 times"),
                ({"prefill_spread": 60}, "warm", (0, "same bits"), faster + ", 2.40 to 4.20 times", faster)):
            with self.subTest(spreads, regime=regime), patch.object(render_leaderboard, "order", return_value=order), \
                    patch.object(render_leaderboard, "headline_regime", return_value=regime), \
                    patch.object(render_leaderboard, "order_words", return_value=faster if order else no), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                compare.print_orders("mac", compare.TASKS[0], ("litert-lm", arm(24, 30, 42, **spreads)), ("llama.cpp", slow), "runs", regime)
                self.assertEqual(out.getvalue(), f"  prompt: {prompt}\n  reply: {reply}\n")

    def test_screen_of_a_hot_mac(self):
        key = "llama.cpp", compare.TASKS[1]
        rc, output, error, _ = self.measured(hot=(key,), code=2, said={key: [
            "=== gate: HOT serious — quarantine + cooldown 180s, re-run once ===",
            f"GATE_FAIL llama.cpp test/toy-gguf/toy {key[1]} first='HOT serious' retry='HOT serious' (x)"]})
        self.assertEqual((rc, error), (2, ""))
        self.assertIn("  llama.cpp has no speed on its own benchmark below: the Mac was already hot when a run began, in the repeat "
                      "too.\n", output)
        self.assertNotIn("did not finish", output)

    def test_screen_of_a_file_whose_replies_all_fail(self):
        rc, output, error, _ = self.measured(looping=("litert-lm",), code=2)
        self.assertEqual((rc, error), (2, ""))
        self.assert_plain(output)
        self.assertIn("Not all checks passed.\n  toy.litertlm gave a broken reply on the long text. Its speed there is not a result.\n", output)
        self.assertIn("| litert-lm | — | — | 0 | — | 12 fail / 12 checked", output)

    def test_a_broken_reply_on_the_mac_ends_with_2(self):
        """The speed stays with its note, no runtime is called faster by it, and a script that reads the exit code alone sees it too."""
        for flags in ((), ("--verbose",)):
            with self.subTest(flags):
                rc, output, error, _ = self.measured("--private", *flags, replies={"llama.cpp": LOOP})
                self.assertEqual((rc, error), (2, ""))
                self.assertIn("Not all checks passed.\n  llama.cpp: the reply repeats itself. Its speeds are as measured "
                              "but are not ranked.\n", output)
                self.assertRegex(output, r"\| llama\.cpp \| \S+ \| \S+ \(the reply repeats itself\) \| 3 \|")
                self.assertTrue(output.endswith("/compare.log\nNot all checks passed. llama.cpp: the reply repeats itself. "
                                                "Its speeds are as measured but are not ranked.\n"), output)
                self.assert_read_again(self.private_campaign(), output, 2)
                shutil.rmtree(self.private)
        self.assertEqual(self.measured()[0], 0)

    def test_native_mlx_prompt_step(self):
        self.published_mlx()
        original = self.mac_record
        task = compare.TASKS[1]

        def record(runtime, model, name, i, speed, revision=""):
            row = original(runtime, model, name, i, speed, revision)
            if name == task:
                row["conditions"]["passState"] = "after a full pass" if i else "first pass"
                if runtime == "litert-lm":
                    row["metrics"].update(harnessStamp="r4+litert-one-engine", firstStepAtMostMS=1000 / speed)
                elif runtime == "mlx-swift":
                    row["metrics"]["harnessStamp"] = "r4+mlx-default-step"
                    row["conditions"]["mlxPrefillSplit"] = "512+511+1"
            return row

        known = next(e for e in render_leaderboard._known_bits()[0].values() if e["read_from"].endswith("Qwen3-0.6B-Q8_0.gguf"))
        with patch.object(self, "mac_record", record), patch.object(render_leaderboard, "_bits", return_value=known):
            code, out, error, _ = self.measured("--private", "--verbose")
        self.assertEqual((code, error), (0, ""), out)
        native = out.split(f"| {task} |")[1].split("LiteRT-LM / mlx-swift")[1]
        self.assertIn("prompt: mlx-swift is faster (same bits)", native)
        self.assertIn("reply: mlx-swift is faster (same bits)", native)

        # Read the very same three starts without the package step.
        folder = self.private_record_dir()
        changed = 0
        for path in folder.glob("*.jsonl"):
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            if (rows[0]["runtime"], rows[0]["task"]) == ("mlx-swift", task):
                for row in rows:
                    row["metrics"]["harnessStamp"] = "r4"
                    row["conditions"]["mlxPrefillSplit"] = "1023+1"
                path.write_text("".join(json.dumps(r) + "\n" for r in rows))
                changed += 1
        self.assertEqual(changed, 3)
        with patch.object(render_leaderboard, "_bits", return_value=known):
            code, out, error = self.cli("--report", str(folder), "--verbose")
        self.assertEqual((code, error), (0, ""), out)
        native = out.split(f"| {task} |")[1].split("LiteRT-LM / mlx-swift")[1]
        self.assertIn("no order: one side read the prompt in a step that our program set, the usual rows read it in MLX's own steps", native)
        self.assertNotIn("before 23 December", native)

    def test_a_mac_that_slows_after_the_first_file_of_each_round(self):
        self.published_mlx()
        original, launches = self.mac_record, []

        def record(runtime, model, task, i, speed, revision=""):
            if i == 0:
                launches.append(runtime)
            # One reference, then three files per round. The middle file never goes first.
            rate = 100 if len(launches) % 3 == 2 else 85
            row = original(runtime, model, task, i, rate, revision)
            row["metrics"].update(timeToFirstTokenMS=1000 * (1024 / (10 * rate) + 1 / rate))
            if task == compare.TASKS[0]:
                row["metrics"].update(decodeTokensPerSecondWallClock=rate * .995, promptTokensPerSecondWallClock=9.8 * rate)
            if runtime == "litert-lm":
                row["metrics"].update(firstStepAtMostMS=1000 / rate, harnessStamp="r4+litert-one-engine")
            return row

        with patch.object(self, "mac_record", record):
            code, out, error, _ = self.measured()
        self.assertEqual((code, error), (0, ""))
        self.assertEqual(launches[1:10], ["litert-lm", "llama.cpp", "mlx-swift", "mlx-swift", "llama.cpp", "litert-lm",
                                         "litert-lm", "llama.cpp", "mlx-swift"])
        self.assertIn("the runs of the two overlap", out)
        self.assertNotRegex(out, r"is faster \(|is faster than|is the fastest|times as fast as")

    def climbing(self, last, steady):
        """The report of a comparison in which llama.cpp's runs climb to `last` in every start, beside engines that stay at `steady`."""
        self.published_mlx()
        original = self.mac_record

        def record(runtime, model, task, i, speed, revision=""):
            rate = 100 * (.7, .8, .9, last)[i % 4] if runtime == "llama.cpp" else steady
            row = original(runtime, model, task, i, rate, revision)
            row["metrics"].update(timeToFirstTokenMS=1000 * (1024 / (10 * rate) + 1 / rate))
            if task == compare.TASKS[0]:
                row["metrics"].update(decodeTokensPerSecondWallClock=rate * .995, promptTokensPerSecondWallClock=9.8 * rate)
            if runtime == "litert-lm":
                row["metrics"].update(firstStepAtMostMS=1000 / rate, harnessStamp="r4+litert-one-engine")
            return row

        with patch.object(self, "mac_record", record):
            code, out, error, _ = self.measured()
        self.assertEqual((code, error), (0, ""))
        return out

    def test_an_engine_that_still_climbs_on_the_mac(self):
        """Its last run is as fast as the other engine, so the middle one of its runs is not its speed."""
        out = self.climbing(last=1, steady=100)
        self.assertIn("llama.cpp still gets faster from run to run at reading the prompt, in each of its starts", out)
        self.assertNotRegex(out, r"litert-lm is faster \(|(?:faster than|as fast as) llama\.cpp|is the fastest")

    def test_an_engine_that_climbs_on_the_mac_and_stays_behind(self):
        """Its last runs say the same as its numbers: the order stands."""
        out = self.climbing(last=1.05, steady=200)
        self.assertNotIn("still gets faster", out)
        self.assertEqual(out.count("the higher number is litert-lm's, with each runtime's own file"), 4)     # prompt and reply of both tasks

    def test_a_missing_middle_start_on_the_mac(self):
        rc, output, error, _ = self.measured("--private", lost=(("llama.cpp", compare.TASKS[1], 2),))
        self.assertEqual((rc, error), (2, ""))
        self.assertIn("llama.cpp on its own benchmark, start 2 is missing", output)
        self.assertNotRegex(output, r"(?:llama\.cpp|[Ll]ite[Rr][Tt]-[Ll][Mm]) is faster|times as fast as")
        self.assert_read_again(self.private_campaign(), output, 2)

    def test_quick_mac(self):
        rc, output, error, _ = self.measured("--quick")
        self.assertEqual((rc, error), (0, ""))
        self.assertIn(compare_starts.ONE_START, output)
        self.assertIn("too few starts", output)
        self.assertNotRegex(output, r"(?:llama\.cpp|[Ll]ite[Rr][Tt]-[Ll][Mm]) is faster|times as fast as")

    def test_screen_of_a_measurement_without_a_result(self):
        key = "llama.cpp", compare.TASKS[1]
        rc, output, error, _ = self.measured(said={key: ["error: could not allocate 9 GB"]}, lost=(key,), code=2)
        self.assertEqual((rc, error), (2, ""))
        self.assert_plain(output)
        self.assertIn("9 of 13  llama.cpp runs its own benchmark: 1,024 tokens in, 256 out\n        No speed: the measurement did "
                      "not finish. The program said: could not allocate 9 GB", output)
        self.assertIn("  llama.cpp has no speed on its own benchmark below: the measurement did not finish.\n", output)
        shutil.rmtree(self.private)
        rc, output, error, _ = self.measured(lost=(("mlx-swift", "short-chat"),))
        self.assertEqual((rc, error), (2, ""))
        self.assertIn("  The reference did not finish. The speeds below stand without it", output)

    def test_screen_without_a_program_or_files(self):
        self.stand_in.unlink()
        rc, output, error, log = self.measured()
        self.assertEqual((rc, log), (2, ""))
        self.assertEqual(error, "compare: no benchmark program here yet: run ./bench setup mac, then this command again\n")
        self.assert_plain(output)
        shutil.rmtree(self.anchor_dir)
        rc, output, error, log = self.measured()
        self.assertEqual((rc, log), (2, ""))
        self.assertEqual(error, "compare: 1 model file is not here yet. Download first: "
                                "./bench compare test/toy --set w8 --fetch\n")

    def test_screen_that_breaks_never_stops_a_measurement(self):
        with patch.object(compare, "read_speed", side_effect=[ValueError("odd record")] * 5 + [None] * 14):
            rc, output, error, log = self.measured()
        self.assertEqual(log.count("compare_screen: ValueError('odd record')"), 5)
        self.assertIn("13 of 13  llama.cpp", output)

    def test_dry_run_and_fetch_for_a_reader(self):
        self.no_local_tools()
        rc, output, error = self.cli("test/toy", "--dry-run")
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        self.assertRegex(output, r"Allow up to \d+ minutes on a slower Mac\.\nDisk: the model files are linked, not copied\. .*\n"
                                 r"Nothing was measured\. To measure: \./bench compare test/toy --set w8\n$")
        rc, plan, error = self.cli("test/toy", "--dry-run", "--verbose")
        self.assertEqual((rc, error), (0, ""))
        self.assertIn("mac llama.cpp test/toy-gguf/toy long-context-1024-gen256", plan)
        self.assertTrue(self.printed_command(plan, "Run"))
        shutil.rmtree(self.anchor_dir)
        file = compare.missing_models([], compare.anchor_file([]))[0]
        with patch.object(compare, "fetch_published") as fetch, \
                patch.object(compare, "missing_models", side_effect=[[file], []]):
            rc, output, error = self.cli("test/toy", "--fetch")
        self.assertEqual((rc, error), (0, ""))
        fetch.assert_called_once()
        self.assert_plain(output)
        self.assertRegex(output, r"\nDownloading 1 model file.*\.\n1 of 1  mlx-community/Qwen3-0\.6B-4bit.*: the small model that "
                                 r"every comparison runs first, as a reference\n")
        self.assertRegex(output, r"All model files are here\. Disk: .*\nTo measure: \./bench compare test/toy --set w8\n$")

    def test_now_runs_direct_beside_a_queue(self):
        rc, output, error = self.cli("test/toy", "--now", "--dry-run")
        self.assertEqual(rc, 0, error)
        self.assertNotIn("Queue", output)
        rc, output, error, steps = self.direct("--now", "--verbose")
        self.assertEqual(rc, 0, error)
        body = self.printed_command(output, "Run")
        self.assertEqual(steps[:2], [[*body, "--dry-run"], body])
        self.assertEqual(len(steps), 3)

    def timing_lock(self):
        """The file schedule.json names as the Mac's lock, under this test's own home."""
        schedule = json.loads(Path(dashboard_job.SCHEDULE).read_text())
        path = Path(dashboard_job.expand(schedule["devices"]["m4max"]["quiet_lock"]))
        self.assertTrue(path.is_relative_to(self.home))
        return path

    def test_direct_form_stops_while_another_run_holds_the_timing_lock(self):
        path = self.timing_lock()
        path.parent.mkdir(parents=True)
        holder = "another-run timing pid 999999999 since 2026-12-23T09:00:00+0900"
        path.write_text(holder)
        with path.open("r+") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            for form, flags in (("no queue", ()), ("--now beside a queue", ("--now",))):
                with self.subTest(form=form):
                    if not flags:
                        self.no_local_tools()
                    rc, _, error, steps = self.direct("--private", *flags)
                    self.assertEqual(rc, 2)
                    self.assertIn(holder, error)
                    self.assertEqual(steps, [])
                    self.assertFalse(self.private.exists())  # nothing was staged either
                    self.assertEqual(path.read_text(), holder)

    def test_direct_form_holds_the_timing_lock_to_its_end(self):
        path = self.timing_lock()
        path.parent.mkdir(parents=True)
        path.write_text("")
        seen = []

        def during():
            with path.open() as other, self.assertRaises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            seen.append(path.read_text())

        self.no_local_tools()
        for codes, expected in (((0, 0), 0), ((3,), 3)):
            seen.clear()
            rc, _, error, _ = self.direct(codes=codes, during=during)
            self.assertEqual(rc, expected, error)
            self.assertEqual(len(seen), len(codes))
            self.assertRegex(seen[0], rf"compare-toy-w8 timing pid {os.getpid()} since ")
            with path.open() as other:  # free again, also after a step that failed
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(path.read_text(), "")

    def test_machine_without_the_timing_lock_goes_on(self):
        self.no_local_tools()
        rc, _, error, steps = self.direct()
        self.assertEqual(rc, 0, error)
        self.assertEqual(len(steps), 3)
        self.assertFalse(self.timing_lock().parent.exists())  # and none is made

    def test_mac_size_limit_follows_the_machine_in_the_direct_form(self):
        data = json.loads(self.list_file.read_text())
        data["devices"]["m4max"]["max_file_bytes"] = 1_000_000_000  # the list's own limit: the queue's runs only
        self.list_file.write_text(json.dumps(data))
        with patch.object(compare, "submit_queue") as submit, \
                patch.object(compare, "memory_bytes", side_effect=AssertionError):
            rc, _, error = self.cli("test/toy")
            self.assertEqual(rc, 2)
            self.assertIn("1.0 GB", error)
            submit.assert_not_called()
        self.no_local_tools()
        rc, _, error, steps = self.direct()
        self.assertEqual(rc, 0, error)
        # The fixture's LiteRT-LM file is 2.1 GB: 60 % of 3.4 GB is under it.
        with patch.object(compare, "memory_bytes", return_value=3_400_000_000):
            for flags in ((), ("--dry-run",), ("--fetch",)):
                with self.subTest(flags=flags):
                    rc, _, error, steps = self.direct(*flags)
                    self.assertEqual((rc, steps), (2, []))
                    self.assertEqual(error, "compare: test/toy-litert/toy.litertlm is 2.1 GB, more than 60% of this "
                                            "Mac's memory (3.4 GB)\n")

    def test_mistyped_model_is_named(self):
        def hub(url):
            raise urllib.error.HTTPError(f"{model_bits.HUB}/api/models/{url}", 401, "Unauthorized", {}, io.BytesIO())

        with patch.object(model_bits, "hub_json", side_effect=lambda path: hub("test/typo")):
            rc, _, error = self.cli("test/typo", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertTrue(error.startswith("compare: test/typo: it is not in this repository's list, and the Hugging Face Hub has no "
                                         "such model, or it is gated (HTTP 401). The nearest names here: toy (test/toy).\n"
                                         "All names: ./bench compare --list\n"), error)
        # The same answer for another repo it reads on the way is not put down to this one.
        with patch.object(model_bits, "hub_json", side_effect=lambda path: hub("other/repo")):
            rc, _, error = self.cli("test/typo", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertNotIn("no such model", error)

    def test_page_names_every_phone_s_model_number(self):
        root = Path(compare.__file__).resolve().parent.parent
        page = (root / "docs/compare.md").read_text()
        devices = json.loads((root / "ops/dashboard-v1/schedule.json").read_text())["devices"]
        for key in ("s26", "pixel8a", "pixel11pro", "iphone18pro"):
            self.assertIn(f"| `{key}` | {devices[key]['identifier']} |", page)

    def test_direct_form_starts_nothing_off_macos(self):
        self.no_local_tools()
        with patch.object(compare.sys, "platform", "linux"), patch.object(compare.subprocess, "run") as run:
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 2)
        self.assertIn("runs on macOS", error)
        run.assert_not_called()
        self.assertFalse(self.private.exists())
        self.assertFalse((self.repo / "results").exists())

    def test_bench_compare_forwards_to_the_script(self):
        root = Path(compare.__file__).resolve().parent.parent
        done = subprocess.run([sys.executable, str(root / "bench"), "compare", "--help"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--set", done.stdout)
        self.assertIn("--now", done.stdout)
        done = subprocess.run([sys.executable, str(root / "bench"), "compare", "--dry-run", "--device", "m4max"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)  # the script's own exit code
        self.assertIn("name a model, for example Qwen/Qwen3-0.6B. All names: ./bench compare --list", done.stderr)
        done = subprocess.run([sys.executable, str(root / "bench"), "--help"], capture_output=True, text=True)
        self.assertRegex(done.stdout, r"(?m)^ +compare +measure one model")

    def test_file_and_mlx_cache_reach_mac_launch(self):
        self.published_mlx()
        local = self.work / "local-int8.litertlm"
        local.write_bytes(b"fixture model")
        real_read = model_bits.read_model

        def read(path):
            if Path(path).suffix == ".litertlm":
                return {**self.bits, "format": "litertlm"}
            return real_read(path)

        with patch.object(model_bits, "read_model", side_effect=read):
            env, args = self.queued_capture("--file", f"litert-lm={local}")
        manifest = json.loads((self.private_record_dir() / "compare.json").read_text())
        models = Path(env["BENCH_MODELS_DIR"])
        files = {f["model_id"]: f for f in run_mac_matrix.capture_files(manifest)}
        result = subprocess.run(["bash", str(run_mac_matrix.RUNNER), "run", args[0], "--dry-run"],
                                env={**os.environ, **env, "YS_BIN": str(self.stand_in),
                                     "CAMPAIGN": self.private_record_dir().name},
                                capture_output=True, text=True, check=True)
        launches = [shlex.split(line)[1:] for line in result.stdout.splitlines()
                    if line.startswith("DRY-RUN env ")]
        self.assertEqual(len(launches), 19)
        self.assertEqual(len({line[line.index("--output") + 1] for line in launches}), 19)
        for launch in launches:
            child_env = dict(item.split("=", 1) for item in launch[1:launch.index(str(self.stand_in))])
            file = files[launch[launch.index("--model-id") + 1]]
            home = Path(child_env["CFFIXED_USER_HOME"])
            self.assertEqual(Path(launch[launch.index("--output") + 1]).parent,
                             self.private_record_dir())
            if file["runtime"] == "mlx-swift":
                cache = Path(child_env["HF_HUB_CACHE"])
                self.assertEqual(cache, models / ".home/.cache/huggingface/hub")
                for path in (home / ".cache/huggingface/hub", home / "Library/Caches/huggingface/hub",
                             Path(child_env["HF_HOME"]) / "hub"):
                    self.assertEqual(path.resolve(), cache)
                repo = cache / ("models--" + file["model_id"].replace("/", "--"))
                snapshot = repo / "snapshots" / (repo / "refs/main").read_text().strip()
                self.assertEqual(snapshot.name, file["revision"])
                staged = run_mac_matrix.artifact_path(models, file)
                self.assertEqual(snapshot.resolve(), staged)
                self.assertEqual(compare.answer_check.content_key(snapshot), file["capture_sha256"])
            else:
                self.assertEqual(run_mac_matrix.artifact_path(home / "Documents/models", file).resolve(),
                                 run_mac_matrix.artifact_path(models, file))
                if file["runtime"] == "litert-lm":
                    self.assertEqual(run_mac_matrix.artifact_path(models, file).read_bytes(), local.read_bytes())

    def test_unsupported_mlx_is_dropped_before_queue(self):
        self.published_mlx("k2_horizon")
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, output, error = self.cli("test/toy", "--private")
        self.assertEqual(rc, 0, error)
        self.assertIn("Dropped mlx-swift", output)
        self.assertIn("k2_horizon", output)
        plan = self.private_campaign() / "plans"
        self.assertEqual(sum("mlx-swift" in row for row in (plan / "compare.cells").read_text().splitlines()), 1)
        self.assertNotIn("mlx-swift", json.loads((plan / "catalog.json").read_text()))
        self.assertEqual(json.loads((self.private_record_dir() / "compare.json").read_text())["dropped"][0]["runtime"], "mlx-swift")

    def test_vendored_mlx_registry_requires_pinned_revision(self):
        checkout = self.repo / "ios/BenchmarkApp/Vendored/mlx-swift-lm"
        for library, factory, model_type in (("MLXLLM", "LLMModelFactory", "fixture_llm"),
                                             ("MLXVLM", "VLMModelFactory", "fixture_vlm")):
            path = checkout / "Libraries" / library / (factory + ".swift")
            path.parent.mkdir(parents=True)
            path.write_text(f'let registry = ["{model_type}": create(Fixture.self)]')
        fallback = compare.mlx_types()
        self.assertIn("qwen3_8_moe", fallback)
        self.assertNotIn("fixture_llm", fallback)
        self.assertNotIn("Qwen3_8_VLProcessor", fallback)
        revision = json.loads((Path(compare.__file__).resolve().parents[1] /
                               "environment.lock.json").read_text())["arms"]["mlx-swift-lm"]["mac"]["revision"]
        (checkout / "REVISION").write_text("wrong")
        self.assertEqual(compare.mlx_types(), fallback)
        (checkout / "REVISION").write_text(revision)
        self.assertIn("fixture_llm", compare.mlx_types())
        self.assertIn("fixture_vlm", compare.mlx_types())

    def test_mlx_registry_accepts_other_factory_expressions(self):
        checkout = self.repo / "ios/BenchmarkApp/Vendored/mlx-swift-lm"
        for library, factory in (("MLXLLM", "LLMModelFactory"), ("MLXVLM", "VLMModelFactory")):
            path = checkout / "Libraries" / library / (factory + ".swift")
            path.parent.mkdir(parents=True)
            path.write_text('var registry = ["fixture_model": otherFactory, "fixture_create": create(Fixture.self)]\n'
                            'registry["fixture_alias"] = otherFactory')
        revision = json.loads((Path(compare.__file__).resolve().parents[1] /
                               "environment.lock.json").read_text())["arms"]["mlx-swift-lm"]["mac"]["revision"]
        (checkout / "REVISION").write_text(revision)
        self.assertIn("fixture_create", compare.mlx_types())
        self.assertIn("fixture_model", compare.mlx_types())
        self.assertIn("fixture_alias", compare.mlx_types())

    OTHER_VOLUME = OSError(errno.EXDEV, "Cross-device link")

    def test_a_staged_file_is_a_link_and_never_a_copy(self):
        snapshot = self.work / "snapshot"  # a Hub snapshot's name for the file
        snapshot.symlink_to(self.path)
        hard, symbolic = self.work / "hard", self.work / "symbolic"
        compare.link_file(snapshot, hard)
        self.assertEqual(hard.lstat().st_ino, self.path.stat().st_ino)
        with patch.object(compare.os, "link", side_effect=self.OTHER_VOLUME):
            compare.link_file(snapshot, symbolic)
            self.assertEqual(os.readlink(symbolic), str(self.path.resolve()))
            with self.assertRaises(FileNotFoundError):
                compare.link_file(self.work / "nothing", self.work / "dangling")

    def test_two_files_of_one_repository_are_staged_side_by_side(self):
        """One list can time two files of a Hub repository on one engine, such as a GPU file beside the general one."""
        source, files = self.work / "revision", []
        source.mkdir()
        for name in ("toy.litertlm", "toy-gpu.litertlm"):
            (source / name).write_bytes(name.encode())
            files.append({"runtime": "litert-lm", "repo": "test/toy", "ref": f"test/toy/{name}", "file": name, "shards": 1,
                          "sha256": compare.answer_check.content_key(source / name), "source_directory": str(source)})
        compare.stage_models(self.work / "staged", files)
        self.assertEqual({path.name: path.read_text() for path in (self.work / "staged/litert-lm/test__toy").iterdir()},
                         {file["file"]: file["file"] for file in files})
        with self.assertRaisesRegex(OSError, "File exists"):    # one file twice is still refused
            compare.stage_models(self.work / "twice", files[:1] * 2)
        self.assertFalse((self.work / "twice").exists())

    def tree(self, folder):
        """Every name below a folder with its own mode, time and content; links are not followed."""
        found = {}
        for path in [folder, *sorted(folder.rglob("*"))]:
            stat = path.lstat()
            content = (os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else
                       sorted(p.name for p in path.iterdir()))
            found[str(path)] = stat.st_ino, stat.st_mode, stat.st_mtime_ns, content
        return found

    def models_elsewhere(self):
        """A queued comparison whose files all lie on another volume -> env, args, the staged folder, its sources."""
        folder = Path(tempfile.mkdtemp(dir=self.second_volume() or self.work))
        self.addCleanup(shutil.rmtree, folder)
        own = folder / self.path.name
        shutil.copyfile(self.path, own)
        with patch.object(compare.os, "link", side_effect=self.OTHER_VOLUME):
            env, args = self.queued_capture("--file", f"llama.cpp={own}")
        return env, args, Path(env["BENCH_MODELS_DIR"]), [folder, self.home / ".cache/huggingface"]

    def second_volume(self):
        """A folder on another volume than this test's own, where the machine has one."""
        for place in ("/dev/shm", "/tmp", "/var/tmp", str(Path.cwd())):
            if os.access(place, os.W_OK) and os.stat(place).st_dev != self.work.stat().st_dev:
                return place
        return None

    def test_models_of_another_volume_are_symbolic_links(self):
        env, args, models, sources = self.models_elsewhere()
        files = [path for path in models.rglob("*.*") if path.suffix in (".gguf", ".litertlm", ".safetensors")
                 and ".home" not in path.parts]
        self.assertEqual({path.suffix for path in files}, {".gguf", ".litertlm", ".safetensors"})
        for path in files:
            self.assertTrue(path.is_symlink(), path)
            self.assertTrue(path.stat().st_size, path)
        if self.second_volume():
            local = next(path for path in files if path.suffix == ".gguf")
            self.assertNotEqual(local.stat().st_dev, models.stat().st_dev)
        manifest = json.loads((self.private_record_dir() / "compare.json").read_text())
        with patch.dict(os.environ, env):  # the check before and after a capture reads through the links
            self.assertEqual(len(run_mac_matrix.verify_artifacts(manifest)), 3)

    def test_every_ending_of_a_run_removes_its_model_links_and_nothing_else(self):
        env, args, models, sources = self.models_elsewhere()
        before = [self.tree(folder) for folder in sources]

        def ends(how):
            def execute(*unused):
                # What an engine may leave there, and a link into the Hub cache on top of the staged ones.
                (models / "litert-lm" / "engine_cache.bin").write_bytes(b"cache")
                (models / "hub").symlink_to(sources[1], target_is_directory=True)
                self.assertTrue(any(path.is_symlink() for path in models.rglob("*.gguf")))
                if isinstance(how, int):
                    return how
                raise how
            return execute

        with patch.dict(os.environ, env):
            for how, expected in ((7, 7), (OSError("no launch"), 2), (KeyboardInterrupt(), KeyboardInterrupt),
                                  (SystemExit(143), SystemExit)):
                with self.subTest(how=how), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": ends(how)}), \
                        patch.object(compare.os, "link", side_effect=self.OTHER_VOLUME), \
                        contextlib.redirect_stderr(io.StringIO()):
                    if isinstance(expected, int):
                        self.assertEqual(run_mac_matrix.main(args), expected)
                    else:
                        with self.assertRaises(expected):
                            run_mac_matrix.main(args)
                    self.assertFalse(models.exists())
                    self.assertEqual([self.tree(folder) for folder in sources], before)
            # a run that is refused before its first launch
            execute = Mock()
            with patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}), \
                    contextlib.redirect_stderr(io.StringIO()) as error:
                Path(env["BENCH_EXTRA_CATALOG"]).write_text("{}")
                self.assertEqual(run_mac_matrix.main(args), 2)
            self.assertIn("comparison catalog changed", error.getvalue())
            execute.assert_not_called()
            self.assertFalse(models.exists())
        self.assertEqual([self.tree(folder) for folder in sources], before)

    def test_a_folder_that_leads_elsewhere_is_not_removed(self):
        hub, models = self.work / "hub", self.work / "models"
        hub.mkdir()
        (hub / "weights").write_text("weights")
        models.symlink_to(hub, target_is_directory=True)
        for path in (models, models / "below"):
            with self.assertRaisesRegex(ValueError, "leads elsewhere"):
                run_mac_matrix.remove_staged(path)
        self.assertEqual((hub / "weights").read_text(), "weights")
        run_mac_matrix.remove_staged(self.work / "nothing-there")

    def test_a_second_launch_leaves_the_models_of_the_running_one(self):
        env, args = self.queued_capture()
        models = Path(env["BENCH_MODELS_DIR"])
        again = []

        def execute(*unused):
            again.append(run_mac_matrix.main(args))
            self.assertTrue(models.is_dir())
            return 7

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 7)
        self.assertEqual(again, [2])
        self.assertIn("another run of this comparison is going on", error.getvalue())
        self.assertFalse(models.exists())

    def test_direct_form_removes_its_models_in_every_ending(self):
        self.no_local_tools()
        hub = self.home / ".cache/huggingface"
        before = self.tree(hub)
        self.addCleanup(signal.signal, signal.SIGHUP, signal.signal(signal.SIGHUP, signal.SIG_DFL))  # the tests may run under nohup
        handlers = [signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGHUP)]

        def models():
            return [path for campaign in self.private.iterdir() for path in campaign.rglob("models")]

        def interrupted():
            raise KeyboardInterrupt

        def killed(number):
            return lambda: (os.kill(os.getpid(), number), time.sleep(5))

        for how, codes, during, expected in (
                ("the end", (0, 0), lambda: self.assertTrue(models()), 0),
                ("a dry run that fails", (3,), lambda: self.assertTrue(models()), 3),
                ("Ctrl-C", (0, 0), interrupted, 130),
                ("kill", (0, 0), killed(signal.SIGTERM), SystemExit),
                ("a closed terminal", (0, 0), killed(signal.SIGHUP), SystemExit)):
            with self.subTest(how=how):
                if isinstance(expected, int):
                    self.assertEqual(self.direct(codes=codes, during=during)[0], expected)
                else:
                    with self.assertRaises(expected):
                        self.direct(codes=codes, during=during)
                self.assertEqual(models(), [])
                self.assertEqual(self.tree(hub), before)
        self.assertEqual([signal.getsignal(number) for number in (signal.SIGTERM, signal.SIGHUP)], handlers)
        signal.signal(signal.SIGHUP, signal.SIG_IGN)  # nohup: a closed terminal does not end the run
        with compare.ended_by_signals():
            self.assertEqual(signal.getsignal(signal.SIGHUP), signal.SIG_IGN)

    def test_caches_of_a_released_program_go_with_the_models(self):
        """An own build does not read the variable, so its caches stay where the runner looks for them."""
        env, _ = self.queued_capture()
        self.assertNotIn("BENCH_LITERT_CACHE_DIR", env)
        shutil.rmtree(self.private)
        (self.stand_in.parent / "BUNDLE.sha256").write_text("")
        with patch.dict(os.environ, {"BENCH_LITERT_CACHE_DIR": str(self.work)}):  # the user's own choice stays
            env, _ = self.queued_capture()
        self.assertNotIn("BENCH_LITERT_CACHE_DIR", env)
        shutil.rmtree(self.private)
        env, args = self.queued_capture()
        folder, models = Path(env["BENCH_LITERT_CACHE_DIR"]), Path(env["BENCH_MODELS_DIR"])
        self.assertEqual((folder.parent, folder.is_dir()), (models, True))
        self.assertIn("to the run's own folder while it runs", self.cli("test/toy", "--dry-run")[1])

        def execute(*unused):
            (folder / "toy.litertlm_1_2_mldrift_weight_cache.bin").write_bytes(b"weights")
            raise KeyboardInterrupt

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}), \
                self.assertRaises(KeyboardInterrupt):
            run_mac_matrix.main(args)
        self.assertFalse(models.exists())

    def test_the_runner_drops_weight_caches_where_the_program_writes_them(self):
        runner = (Path(compare.__file__).with_name("bench_matrix_mac.sh")).read_text()
        functions = runner[runner.index("weight_cache_folder(){"):]
        end = functions.index("\ndrop_weight_caches(){")
        functions = functions[:functions.index("\n}\n", end) + 3]
        tools, asked, named, out = (self.work / name for name in ("bin", "darwin", "named", "out"))
        for folder in (tools, asked, named, out):
            folder.mkdir()
        (tools / "getconf").write_text(f'#!/bin/sh\n[ "$1" = DARWIN_USER_TEMP_DIR ] && echo {asked}\n')
        (tools / "lsof").write_text("#!/bin/sh\nexit 1\n")
        for tool in tools.iterdir():
            tool.chmod(0o755)
        (out / "since").write_text("")
        os.utime(out / "since", (1, 1))
        for env, used, other in (({}, asked, named), ({"BENCH_LITERT_CACHE_DIR": str(named)}, named, asked)):
            for folder in (asked, named):
                (folder / "toy_mldrift_weight_cache.bin").write_text("weights")
                (folder / "toy_mldrift_program_cache.bin").write_text("programs")
            subprocess.run(["bash", "-euo", "pipefail", "-c", f"{functions}\ndrop_weight_caches"], check=True,
                           stdout=subprocess.PIPE, env={"PATH": f"{tools}:{os.environ['PATH']}", "CACHES_SINCE": str(out / "since"),
                                                        "TMPDIR": str(self.work), **env})
            self.assertEqual([p.name for p in used.iterdir()], ["toy_mldrift_program_cache.bin"])
            self.assertEqual(len(list(other.iterdir())), 2)

    def test_no_queue_entry_leaves_no_models(self):
        with patch.object(compare, "submit_queue", side_effect=subprocess.CalledProcessError(1, "band_queue")):
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 2, error)
        self.assertEqual([path for path in self.private_campaign().rglob("*") if "models" in path.name], [])

    def test_disk_that_the_engine_caches_need(self):
        litert = {"runtime": "litert-lm", "bytes": 2_000_000_000}
        files = [litert, {"runtime": "llama.cpp", "bytes": 9_000_000_000}]
        need = int(2_000_000_000 * compare.CACHE_SHARE)
        with patch.object(compare.mac_program, "temporary_folder", return_value=str(self.work)):
            self.assertEqual(compare.cache_need(files), (self.work, need))
            self.assertIn(f"up to about 2.6 GB of caches to {self.work}", compare.disk_line(files))
            self.assertEqual(compare.disk_line(files[1:]), "Disk: the model files are linked, not copied.")
            with patch.dict(os.environ, {"BENCH_LITERT_CACHE_DIR": str(self.home)}):
                self.assertEqual(compare.cache_need(files)[0], self.home)
            for free, fits in ((need + compare.SPARE_BYTES, True), (need + compare.SPARE_BYTES - 1, False)):
                with patch.object(compare.shutil, "disk_usage", return_value=Mock(free=free)):
                    compare.require_disk(files[1:])
                    if fits:
                        compare.require_disk(files)
                    else:
                        with self.assertRaisesRegex(ValueError, "^The disk has .* free some space, then run the command"):
                            compare.require_disk(files)
        # Stopped before anything is staged; the queue's run comes later and is not judged by today's free space.
        with patch.object(compare.shutil, "disk_usage", return_value=Mock(free=1)):
            with patch.object(compare, "submit_queue", return_value="queued"):
                self.assertEqual(self.cli("test/toy")[0], 0)
            shutil.rmtree(self.private)
            self.no_local_tools()
            rc, _, error, steps = self.direct()
            self.assertEqual((rc, steps, self.private.exists()), (2, [], False))
            self.assertEqual(len(error.strip().splitlines()), 1)
            rc, output, _ = self.cli("test/toy", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("Disk: the model files are linked, not copied. LiteRT-LM writes up to", output)

    def test_cleanup_failed_sitting_and_retry(self):
        env, args = self.queued_capture("--file", f"llama.cpp={self.path}")
        models = Path(env["BENCH_MODELS_DIR"])
        directory = self.private_record_dir()
        manifest = json.loads((directory / "compare.json").read_text())
        staged = next(run_mac_matrix.artifact_path(models, f) for f in manifest["files"] if "local" in f)
        self.assertTrue(staged.samefile(self.path))

        def execute(*unused):
            self.assertTrue(staged.samefile(self.path))
            return 7

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}):
            self.assertEqual(run_mac_matrix.main(args), 7)
            self.assertFalse(models.exists())
            self.assertEqual(run_mac_matrix.main(args), 7)
            self.assertFalse(models.exists())
        self.assertTrue(self.path.is_file())
        self.assertTrue(self.anchor_dir.is_dir())
        self.assertTrue((directory / "compare.json").is_file())
        self.assertTrue(Path(args[args.index("--summary-dir") + 1]).is_dir())

    def test_failed_restaging_can_be_retried(self):
        env, args = self.queued_capture()
        models = Path(env["BENCH_MODELS_DIR"])
        stage = compare.stage_published
        staged = []

        def fail_second(file, root):
            stage(file, root)
            staged.append(file["runtime"])
            if len(staged) == 2:
                raise OSError("disk full")

        execute = Mock(return_value=7)
        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 7)
            execute.reset_mock()
            before = set(models.parent.iterdir())
            with patch.object(compare, "stage_published", side_effect=fail_second):
                self.assertEqual(run_mac_matrix.main(args), 2)
            self.assertIn("disk full", error.getvalue())
            execute.assert_not_called()
            self.assertFalse(models.exists())
            self.assertEqual(set(models.parent.iterdir()), before)
            self.assertEqual(run_mac_matrix.main(args), 7)
            execute.assert_called_once()
            self.assertFalse(models.exists())

    def test_private_root(self):
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, error = self.cli("test/toy", "--private")
        self.assertEqual(rc, 0, error)
        root = self.private_campaign()
        self.assertEqual(root, self.home / ".cache/edge-llm-bench/compare" / root.name)
        self.assertFalse(root.is_relative_to(self.repo))
        self.assertEqual(root.stat().st_mode & 0o777, 0o700)
        self.assertEqual({p.name for p in root.iterdir()}, {"raw", "summary", "plans"})

    def test_an_ordinary_run_keeps_its_records_in_the_folder_its_caller_chose(self):
        cells = self.home / "ordinary.cells"
        cells.write_text("mac litert-lm test/model.litertlm short-chat\n")
        chosen = self.home / "results of another harness"
        chosen.mkdir()
        linked = self.home / "linked"
        linked.symlink_to(chosen)
        runner = self.home / "runner.sh"
        runner.write_text('mkdir -p "$BENCH_RAW_ROOT/$CAMPAIGN" && echo ran > "$BENCH_RAW_ROOT/$CAMPAIGN/session_provenance.txt"\n')
        private = self.home / ".cache/edge-llm-bench/compare"

        def execute(paths, campaign, directory, args):
            directory.mkdir(parents=True)
            (directory / "session_provenance.txt").write_text("ran\n")
            return 0

        def run(executor, campaign, *more, **env):
            error = io.StringIO()
            with patch.dict(os.environ, env), patch.object(run_mac_matrix, "RUNNER", runner), \
                    patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}), \
                    contextlib.redirect_stderr(error), contextlib.redirect_stdout(io.StringIO()):
                if "BENCH_MODEL_HOME" not in env:
                    os.environ.pop("BENCH_MODEL_HOME", None)
                return run_mac_matrix.main([str(cells), "--campaign", campaign, "--executor", executor, *more]), error.getvalue()

        for executor in ("local", "fixture"):
            for name, root in (("plain", chosen), ("link", linked), ("dots", chosen / ".." / chosen.name)):
                with self.subTest(executor=executor, root=name):
                    campaign = f"{executor}-{name}"
                    self.assertEqual(run(executor, campaign, BENCH_RAW_ROOT=str(root)), (0, ""))
                    self.assertTrue((chosen / campaign / "session_provenance.txt").is_file())
        # Its summary covers this campaign, not the others in that folder.
        with patch.object(run_mac_matrix, "build_records_summary", wraps=run_mac_matrix.build_records_summary) as build:
            rc, error = run("local", "summed", "--summary-dir", str(self.home / "summary"), BENCH_RAW_ROOT=str(chosen))
        self.assertEqual(rc, 0, error)
        self.assertEqual(build.call_args.args[0], chosen / "summed")
        self.assertTrue((self.home / "summary/device-runs.csv").is_file())
        # The folders of the comparisons stay theirs, and a comparison keeps to its own folder.
        for name, campaign, env in (
                ("another comparison's folder", "x", {"BENCH_RAW_ROOT": str(private / "other/raw")}),
                ("a way into it by the campaign", "compare", {"BENCH_RAW_ROOT": str(private.parent)}),
                ("a comparison elsewhere", "x", {"BENCH_RAW_ROOT": str(chosen), "BENCH_MODEL_HOME": str(self.home / "models")})):
            with self.subTest(name):
                rc, error = run("local", campaign, **env)
                self.assertEqual(rc, 2)
                self.assertIn("fixed private raw directory", error)

    def test_tracked_matrix_rows(self):
        root = Path(compare.__file__).resolve().parents[1]
        weekly = root / "matrices/rungs/m4max-k-qwen3-0.6b.cells"
        onchange = root / "matrices/dashboard-tracked-onchange-v1-mac.cells"
        # The part holds the model's 4-bit and 8-bit files; --set w8 takes the anchor and the 8-bit ones.
        anchor, *rows = [line for line in weekly.read_text().splitlines() if line.startswith("mac ")]
        expected_weekly = [anchor] + [line for line in rows if re.search(r"int8|Q8_0|8bit", line.split()[2])]
        # The rows of the tracked block itself, whichever files the model list picks for it.
        block, in_block = [], False
        for line in onchange.read_text().splitlines():
            if line.startswith("# --- "):
                in_block = line == "# --- Qwen3.5 2B w8 ---"
            elif in_block and line.startswith("mac "):
                block.append(line)
        expected_onchange = [model_list.MAC_ANCHOR] + block
        read, held = build_summary.iter_device_records, {}

        def read_once(raw_dirs, *more, **options):   # four runs of the command read the same thousands of records
            how = repr((raw_dirs, more, sorted(options.items())))
            if how not in held:
                held[how] = list(read(raw_dirs, *more, **options))
            return iter(held[how])
        with patch.object(compare, "ROOT", root), patch.object(model_list, "ROOT", root), \
                patch.object(build_summary, "iter_device_records", read_once), \
                patch.object(model_list, "LIST", root / "models/tracked-models.json"), \
                patch.object(model_files, "BITS_FILE", root / "models/file-bits.json"), \
                patch.object(model_list, "compiled_ids", side_effect=FileNotFoundError), \
                patch.dict(os.environ, {"YS_BIN": str(self.stand_in)}):  # this checkout may have no build
            for base, expected in (("Qwen/Qwen3-0.6B", expected_weekly), ("Qwen/Qwen3.5-2B", expected_onchange)):
                with self.subTest(base=base):
                    self.assertEqual(len(expected), 7)
                    expected = [expected[0], *compare_starts.turn_rows(expected[1:], 3)]
                    rc, output, error = self.cli(base, "--set", "w8", "--dry-run")
                    self.assertEqual(rc, 0, error)
                    self.assertEqual([line for line in output.splitlines() if line.startswith("mac ")], expected)
                    with patch.object(compare, "submit_queue", return_value="queued") as submit, \
                            patch.object(compare, "write_plan") as write, \
                            patch.object(compare, "missing_models", return_value=[]):
                        rc, _, error = self.cli(base, "--set", "w8", "--private")
                    self.assertEqual(rc, 0, error)
                    command = submit.call_args.args[0]
                    plan = Path(next(arg.split("=", 1)[1] for arg in command
                                     if arg.startswith("BENCH_EXTRA_CATALOG="))).parent
                    self.assertEqual(write.call_args.args[3].splitlines(), expected)
                    catalog = write.call_args.args[4]
                    self.assertEqual({runtime: entries[0]["id"] for runtime, entries in catalog.items()},
                                     {line.split()[1]: line.split()[2] for line in expected[1:]})

    def test_missing_catalog_stops_untracked_id_resolution(self):
        self.compiled.unlink()
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private")
        self.assertEqual(rc, 2)
        self.assertIn("compiled model catalog is missing", error)
        submit.assert_not_called()
        self.assertFalse(self.private.exists())

    def test_local_runner_passes_private_raw_root(self):
        campaign = "fixture"
        raw = self.private / campaign / "raw"
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        with patch.dict(os.environ, {"BENCH_RAW_ROOT": str(raw)}), patch.object(run_mac_matrix.subprocess, "run") as run:
            run.return_value.returncode = 0
            rc = run_mac_matrix.run_local([cells], campaign, raw / campaign,
                                          type("Args", (), {"dry_run": False})())
        self.assertEqual(rc, 0)
        self.assertEqual(run.call_args.kwargs["env"]["BENCH_RAW_ROOT"], str(raw.resolve()))
        self.assertEqual(run.call_args.kwargs["env"]["CAMPAIGN"], campaign)
        runner = Path(run_mac_matrix.__file__).resolve().with_name("bench_matrix_mac.sh")
        self.assertTrue(runner.is_file())
        self.assertEqual(run.call_args.args[0], ["bash", str(runner), "run", str(cells)])

    def test_missing_runner_executable_fails(self):
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        with patch.dict(os.environ, {"BENCH_RAW_ROOT": str(self.private / "one/raw")}), \
                patch.object(run_mac_matrix, "RUNNER", self.work / "missing-runner.sh"):
            rc = run_mac_matrix.main([str(cells), "--campaign", "one", "--dry-run"])
        self.assertNotEqual(rc, 0)

    def test_default_runner_nested_campaign(self):
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        env = dict(os.environ)
        env.pop("BENCH_RAW_ROOT", None)
        runner = Path(run_mac_matrix.__file__).resolve()
        result = subprocess.run([sys.executable, str(runner), str(cells), "--campaign", "group/example", "--dry-run"],
                                env=env, text=True, capture_output=True, check=True)
        expected = runner.parents[1] / "results/raw/group/example"
        self.assertIn(f"--output {expected}", result.stdout)
        self.assertNotIn("group/group/example", result.stdout)
        direct = subprocess.run(["bash", str(run_mac_matrix.RUNNER), "run", str(cells), "--dry-run"],
                                env=dict(env, CAMPAIGN="group/example"), text=True, capture_output=True, check=True)
        self.assertEqual((result.stdout, result.stderr), (direct.stdout, direct.stderr))

    def test_summary_option_only_visible_with_raw_root(self):
        runner = Path(run_mac_matrix.__file__).resolve()
        env = dict(os.environ)
        env.pop("BENCH_RAW_ROOT", None)
        help_result = subprocess.run([sys.executable, str(runner), "--help"],
                                     env=env, text=True, capture_output=True, check=True)
        missing = subprocess.run([sys.executable, str(runner)], env=env, text=True, capture_output=True)
        self.assertEqual(missing.returncode, 2)
        self.assertNotIn("--summary-dir", help_result.stdout)
        self.assertNotIn("--summary-dir", missing.stderr)
        env["BENCH_RAW_ROOT"] = str(self.private / "one/raw")
        help_result = subprocess.run([sys.executable, str(runner), "--help"],
                                     env=env, text=True, capture_output=True, check=True)
        self.assertIn("--summary-dir", help_result.stdout)

    def test_comparison_cannot_bypass_capture_without_raw_root(self):
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        campaign = self.repo / "results/raw/one"
        campaign.mkdir(parents=True)
        (campaign / "compare.json").write_text("{}")
        (campaign / "capture.jsonl").write_text(json.dumps({"id": "existing"}))
        env = dict(os.environ)
        env.pop("BENCH_RAW_ROOT", None)
        with patch.dict(os.environ, env, clear=True), patch.object(run_mac_matrix, "REPO", self.repo), \
                patch.dict(run_mac_matrix.EXECUTORS, {"fixture": lambda *a: 0}), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main([str(cells), "--campaign", "one", "--executor", "fixture"]), 2)
        self.assertIn("ordinary runs cannot target a comparison campaign", error.getvalue())

    def test_private_shell_paths(self):
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        raw = self.private / "fixture/raw"
        result = subprocess.run(["bash", str(run_mac_matrix.RUNNER), "run", str(cells), "--dry-run"],
                                env=dict(os.environ, BENCH_RAW_ROOT=str(raw), CAMPAIGN="fixture"),
                                text=True, capture_output=True, check=True)
        self.assertIn(f"--output {raw / 'fixture'}", result.stdout)
        self.assertNotIn("/results/raw/", result.stdout)
        self.assertFalse(raw.exists())

    def test_private_summary_is_written_by_runner(self):
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        raw, summary = self.private / "one/raw", self.private / "one/summary"
        earlier = raw / "earlier"
        earlier.mkdir(parents=True)
        (earlier / "earlier.jsonl").write_text(json.dumps({
            "id": "earlier", "runtime": "litert-lm", "task": compare.TASKS[0],
            "model": {"id": "test/toy-litert"}, "metrics": {"decodeTokensPerSecond": 999}}))

        def executor(cells, campaign, directory, args):
            directory.mkdir(parents=True)
            record = {"id": "record", "runtime": "litert-lm", "engineVersion": "v1.0",
                      "timestamp": "2026-12-01T00:00:00Z", "task": compare.TASKS[0],
                      "device": {"systemName": "macOS", "modelIdentifier": "MacFixture"},
                      "model": {"id": "test/toy-litert", "quantization": "8-bit"},
                      "metrics": {"decodeTokensPerSecond": 20, "coldRun": False}}
            failed = {**record, "id": "failed", "metrics": {"decodeTokensPerSecond": 999, "coldRun": False}}
            (directory / "record.jsonl").write_text("\n".join(map(json.dumps, (record, failed))) + "\n")
            return 0

        def screen_campaign(command):
            directory = Path(command[2])
            records = [json.loads(line) for line in (directory / "record.jsonl").read_text().splitlines()]
            self.write_screen(directory, records, {"failed"})
            Path(command[-1]).write_text(json.dumps({"dirs": [{"text_screen": {"state": "written"}}]}))
            return subprocess.CompletedProcess(command, 1)

        with patch.dict(os.environ, {"BENCH_RAW_ROOT": str(raw)}), \
                patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                patch.object(run_mac_matrix.subprocess, "run", side_effect=screen_campaign) as screen, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = run_mac_matrix.main([str(cells), "--executor", "fixture", "--campaign", "one",
                                      "--summary-dir", str(summary)])
        self.assertEqual(rc, 0)
        with (summary / "device-runs.csv").open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 2)
        self.assertEqual({r["campaign"] for r in rows}, {"one"})
        self.assertEqual({r["text_check"] for r in rows}, {"PASS:screen", "FAIL:reply-empty"})
        arm = render_leaderboard.arm_row(rows)
        self.assertEqual((arm["warm"], arm["warm_n"], arm["text_fail_n"]), (20, 1, 1))
        self.assertEqual(screen.call_args.args[0][2], str(raw / "one"))
        self.assertFalse((self.repo / "results").exists())

    def queued_capture(self, *extra):
        with patch.object(compare, "submit_queue", return_value="queued") as submit:
            rc, _, error = self.cli("test/toy", "--private", *extra)
        self.assertEqual(rc, 0, error)
        command = submit.call_args.args[0]
        env = dict(part.split("=", 1) for part in command[command.index("env") + 1:]
                   if part.startswith(("BENCH_", "HF_", "ROUNDS=")))
        runner = command[command.index(sys.executable, command.index("--")) + 1]
        self.assertEqual(runner, str(self.repo / "scripts/run_mac_matrix.py"))
        args = command[command.index(runner) + 1:] + ["--executor", "fixture"]
        return env, args

    def test_two_files_of_one_engine_on_a_mac(self):
        """Both files are measured and reported beside the other engines, and the last line answers for the two."""
        for runtime, names, factor, words in (
                ("litert-lm", ("new.litertlm", "old.litertlm"), 1.12, "new.litertlm is 1.12 times as fast as old.litertlm at writing the answer."),
                ("llama.cpp", ("new.gguf", "old.gguf"), 1.02, "no order at writing the answer: too near each other (new.gguf 41 to 41, old.gguf "
                                                              "40 to 40 tok/s).")):
            with self.subTest(runtime=runtime):
                shutil.rmtree(self.private, ignore_errors=True)
                paths, files = self.two_files(runtime, *names)
                env, args = self.queued_capture(*files)
                directory = self.private_record_dir()
                manifest = json.loads((directory / "compare.json").read_text())
                models = {(name, model["id"]): model for name, listed in json.loads(Path(env["BENCH_EXTRA_CATALOG"]).read_text()).items()
                          for model in listed}
                mine = [file for file in manifest["files"] if file["runtime"] == runtime]
                self.assertEqual([(file["name"], file["number"]) for file in mine], list(zip(names, (1, 2))))
                self.assertEqual(len({file["model_id"] for file in mine}), 2)
                records, began, reply = [], datetime.datetime(2026, 12, 21), " ".join(Path(compare.__file__).read_text().split())[:1200]

                def executor(_cells, _campaign, capture_dir, _args):
                    for n, (task, file) in enumerate((task, f) for task in compare.TASKS for number in (1, 2, 3)
                                                     for f in compare_starts.in_turns(manifest["files"], number)):
                        speed = 40 * factor if file.get("number") == 1 else 40 if file.get("number") else 20
                        model = {**models[file["runtime"], file["model_id"]], "quantization": "INT8"}
                        samples = [self.mac_record(file["runtime"], model, task, i, speed, file.get("revision", "")) for i in range(4)]
                        for i, sample in enumerate(samples):
                            sample["id"] += f"-{n}"
                            sample["timestamp"] = f"{began + datetime.timedelta(minutes=10 * n + i):%Y-%m-%dT%H:%M:%S}Z"
                            if "outputSample" in sample:
                                sample["outputSample"] = reply
                        (capture_dir / f"{n}.jsonl").write_text("".join(f"{json.dumps(one)}\n" for one in samples))
                        records.extend(samples)
                    return 0

                def checker(command):
                    self.write_screen(directory, [r for r in records if r["task"] == compare.TASKS[0]], set())
                    Path(command[-1]).write_text(json.dumps({"dirs": [{"text_screen": {"state": "written"}}]}))
                    return subprocess.CompletedProcess(command, 0)

                with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                        patch.object(run_mac_matrix.subprocess, "run", side_effect=checker), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(run_mac_matrix.main(args), 0)
                    # the stand-in has no records of the reference model, whose absence would be the last line's subject
                    (directory / "compare.json").write_text(json.dumps({name: value for name, value in manifest.items() if name != "anchor"}))
                    rc, output, error = self.cli("--report", str(directory))
                self.assertEqual((rc, error), (0, ""), output)
                for path, name in zip(paths, names):
                    self.assertEqual(output.count(f"\n| {runtime}, {name} | "), 2)
                    self.assertRegex(output, rf"\n{name}: body 8, .*, sha256 {hashlib.sha256(path.read_bytes()).hexdigest()}\n?\.")
                pair = [line for line in output.splitlines() if line.startswith(f"{names[0]} / {names[1]} (")]
                self.assertEqual(len(pair), 2)
                self.assertRegex(pair[0], rf"decode {factor:.2f}x")
                self.assertNotIn(f"{names[1]} / {names[0]}", output)
                self.assertEqual(output.count("LiteRT-LM with new.litertlm / llama.cpp (" if runtime == "litert-lm" else
                                              "LiteRT-LM / llama.cpp with new.gguf ("), 2)
                last = output.splitlines()[-1]
                self.assertIn(f"On the long text, {words}", last)
                self.assertIn(f"On its own benchmark, {words}", last)
                self.assertEqual(last.count("A gain of less than 5 % is not told apart from chance here."), factor == 1.02)

    def test_two_files_made_for_different_context_lengths(self):
        """Their speeds would tell of the lengths. Where only the old file has a fixed one, all engines run with that."""
        _, files = self.two_files("litert-lm", "new.litertlm", "old.litertlm")
        self.on_linux()
        for device, (new, old), asked in (
                ("linux-cpu", (4096, 2048), None), ("linux-cpu", (None, 4096), 4096), ("m4max", (4096, 2048), None), ("m4max", (None, 4096), 4096),
                ("m4max", (None, None), 2048), ("m4max", (2048, None), 2048), ("m4max", (1280, None), None)):
            with self.subTest(device=device, new=new, old=old), patch.object(
                    compare.litertlm_context, "fixed", side_effect=lambda path: old if "old" in Path(path).name else new):
                rc, output, error = self.cli("test/toy", "--device", device, *files, "--dry-run", "--verbose")
                if asked:
                    self.assertEqual((rc, error), (0, ""))
                    rows = [line for line in output.splitlines() if re.match(rf"(mac|linux-cpu) .* {compare.TASKS[1]} ", line) and ("start=" not in line or device == "m4max")]
                    self.assertEqual([re.search(r"context-tokens=(\d+)", row)[1] for row in rows if "SmolLM" not in row and "tiny" not in row][-3:],
                                     [str(asked)] * 3, rows)
                    continue
                self.assertEqual((rc, error), (2, "compare: new.litertlm was exported for 1,280 tokens of context, and a comparison on a Mac needs "
                                                  "2,048\n" if new == 1280 else "compare: new.litertlm was exported for 4,096 tokens of context and "
                                                  "old.litertlm was exported for 2,048 tokens of context. With different lengths the two cannot be set "
                                                  "against each other. Export both files for the same length\n"))

    def test_a_file_with_other_bits_is_refused_before_it_is_read_whole(self):
        for runtime, number in (("llama.cpp", 1), ("llama.cpp", 2)):
            with self.subTest(files=number), patch.object(compare.answer_check, "content_key", side_effect=AssertionError("a whole file was read")):
                _, files = self.two_files(runtime, "new.gguf", "old.gguf")
                rc, _, error = self.cli("test/toy", "--set", "w4", *files[:2 * number], "--dry-run")
                self.assertEqual(rc, 2)
                self.assertRegex(error, r"^compare: llama\.cpp: \S+/new\.gguf holds body 8, .*Use --set w8 for ")

    def test_capture_and_report_mac_records(self):
        folder = self.work / "mlx"
        mlx(folder, 8, 64, {})
        (folder / "tokenizer.json").write_text("{}")
        (folder / "tokenizer_config.json").write_text("{}")
        env, args = self.queued_capture("--quick", "--file", f"mlx-swift={folder}")
        directory = self.private_record_dir()
        manifest = json.loads((directory / "compare.json").read_text())
        catalog = json.loads(Path(env["BENCH_EXTRA_CATALOG"]).read_text())
        records, failed = [], set()

        def executor(cells, campaign, capture_dir, args):
            for index, file in enumerate(manifest["files"], 1):
                runtime = file["runtime"]
                model = {**catalog[runtime][0], "quantization":
                         {"litert-lm": "INT8", "llama.cpp": "Q8_0", "mlx-swift": "8-bit"}[runtime]}
                for task in compare.TASKS:
                    samples = []
                    for i in range(4):
                        record = self.mac_record(runtime, model, task, i, index * (10 + i * 2), file.get("revision", ""))
                        if (runtime, task) == ("mlx-swift", compare.TASKS[1]):
                            record["conditions"]["mlxPrefillSplit"] = "1023+1"
                        if task == compare.TASKS[0] and i == 3:
                            record["outputSample"] = "!" * 200
                            failed.add(record["id"])
                        samples.append(record)
                    (capture_dir / f"{runtime}-{task}.jsonl").write_text(
                        "\n".join(map(json.dumps, samples)) + "\n")
                    records.extend(samples)
            return 0

        def checker(command):
            self.write_screen(directory, [r for r in records if r["task"] == compare.TASKS[0]], failed)
            Path(command[-1]).write_text(json.dumps({"dirs": [{"text_screen": {"state": "written"}}]}))
            return subprocess.CompletedProcess(command, 1)

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                patch.object(run_mac_matrix.subprocess, "run", side_effect=checker), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run_mac_matrix.main(args), 0)
        self.assertFalse(Path(env["BENCH_MODELS_DIR"]).exists())
        self.assertTrue(self.anchor_dir.is_dir())
        hashes = run_mac_matrix.captured_hashes(directory)
        self.assertEqual(len(hashes), 24)
        for record in records:
            self.assertNotIn("sha256", record["model"])
            file = next(f for f in manifest["files"] if f["runtime"] == record["runtime"])
            self.assertEqual(hashes[record["id"]], file["capture_sha256"])
        # A directory name with glob metacharacters must still read all six cells.
        copied = self.work / "trial[1]"
        compare.shutil.copytree(directory, copied)
        # A folder from before the starts were numbered still shows its partial speeds.
        manifest.pop("starts")
        (copied / "compare.json").write_text(json.dumps(manifest))
        rc, output, error = self.cli("--report", str(copied))
        self.assertEqual(rc, 2, error)  # the first answer of each file is broken
        self.assertEqual(output.count("LiteRT-LM /"), 4)
        for task_block, task in zip(output.strip().split("\n\n"), sorted(compare.TASKS)):
            self.assertIn(task, task_block)
            for runtime in model_files.RUNTIMES:
                rows = [build_summary.as_csv_row(build_summary.device_row(
                    str(copied / f"{runtime}-{task}.jsonl"), r, {}, raw_dirs=[str(copied.parent)]))
                    for r in records if r["runtime"] == runtime and r["task"] == task]
                arm = render_leaderboard.arm_row(rows)
                beside = render_leaderboard.note_beside(render_leaderboard.beside_words(arm, "warm"))
                expected = (f"| {runtime} | {arm['prefill']:.2f} (rough) | {arm['warm']:.2f} (rough){beside} | "
                            f"{arm['warm_n']} |")
                self.assertIn(expected, task_block)

        def tables():
            rc, output, error = self.cli("--report", str(copied))
            blocks = [block for block in output.strip().split("\n\n") if block.startswith("test/toy w8 | ")]
            text, native = (next(b for b in blocks if f" | {task} | " in b) for task in compare.TASKS)
            return rc, output, error, text, native

        # Launches without a record stand under the tables, which still pair the others.
        lost = "FAIL llama.cpp test/toy-gguf/toy long-context-1024-gen256 round=1"
        (copied / "FAILURES.txt").write_text(lost + "\n")
        rc, output, error, *_ = tables()
        self.assertEqual(rc, 2, error)  # the first answer of each file is broken
        self.assertEqual(output.count("LiteRT-LM /"), 4)
        self.assertGreater(output.index(f"Failed: {lost}"), output.rindex("LiteRT-LM /"))
        # A native run of other token counts than the task names has no number and no ratio.
        path = copied / f"mlx-swift-{compare.TASKS[1]}.jsonl"
        whole = path.read_text()
        path.write_text(whole.replace('"generatedTokenCount": 256', '"generatedTokenCount": 64', 1))
        rc, output, error, text, native = tables()
        self.assertEqual(rc, 2)
        self.assertIn("MLX has no speed on its own benchmark: the engine ran another number of tokens than the benchmark asks for.",
                      output.splitlines()[-1])
        self.assertIn("| mlx-swift | — | — | 0 | — | no number: ran 1024x64 tokens, not 1024x256 |", native)
        self.assertNotIn("LiteRT-LM / mlx-swift", native)
        self.assertRegex(native, r"LiteRT-LM / llama\.cpp .*x \(rough\) \(≠ new engine in a used process / after a full pass\)\n")
        self.assertIn("LiteRT-LM / mlx-swift", text)
        self.assertNotIn("≠", text)
        path.write_text(whole)
        # A file whose replies are all broken still has its speed on the benchmark task.
        litert = {r["id"] for r in records if (r["runtime"], r["task"]) == ("litert-lm", compare.TASKS[0])}
        self.write_screen(copied, [r for r in records if r["task"] == compare.TASKS[0]], failed | litert)
        rc, output, error, text, native = tables()
        self.assertEqual(rc, 2)
        self.assertIn("| litert-lm | — | — | 0 | — | 4 fail / 4 checked", text)
        self.assertIn("| litert-lm | 140.00 (rough) | 14.00 (rough) | 3 |", native)
        self.assertIn("LiteRT-LM /", native)
        self.assertNotIn("LiteRT-LM /", text)
        self.assertRegex(native, r"\| llama\.cpp \| \d+\.\d\d \(rough\) \| \d+\.\d\d \(rough\) \| 3 \|")

    def test_checker_crash_is_error(self):
        env, args = self.queued_capture()
        directory = self.private_record_dir()
        summary = Path(args[args.index("--summary-dir") + 1])
        manifest = json.loads((directory / "compare.json").read_text())
        records = []
        for file, count in zip(manifest["files"], (4, 2)):
            for i in range(count):
                records.append({"id": f"{file['runtime']}-{i}", "runtime": file["runtime"],
                                "task": compare.TASKS[0], "model": {"id": file["model_id"],
                                "hfRepoId": file["repo"], "primaryFile": file["file"]},
                                "metrics": {"decodeTokensPerSecond": 10 * (i + 1), "coldRun": i == 0}})

        def executor(*unused):
            (directory / "partial.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n")
            return 0

        # Even a stale screen cannot turn an exit-1 traceback into a completed check.
        self.write_screen(directory, records, set())
        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                patch.object(run_mac_matrix.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 2)
        self.assertIn("text checker failed", error.getvalue())
        self.assertFalse((summary / "device-runs.csv").exists())
        self.assertFalse((directory / "artifact_hashes.json").exists())

        # A retry cannot attest the first attempt's records just by hashing the
        # artifacts now, nor can it summarize a partial set of captures.
        retry_calls = []

        def resume(*unused):
            retry_calls.append(True)
            return 0

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": resume}), \
                patch.object(run_mac_matrix, "screen_campaign") as screen, \
                patch.object(run_mac_matrix, "build_records_summary", wraps=run_mac_matrix.build_records_summary) as summarize, \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 2)
        self.assertIn("cannot resume a comparison with existing records", error.getvalue())
        self.assertEqual(retry_calls, [])
        screen.assert_not_called()
        summarize.assert_not_called()
        self.assertFalse((directory / "artifact_hashes.json").exists())

    def test_capture_requires_matching_catalog_hash(self):
        env, args = self.queued_capture()
        # A whitespace-only edit preserves every catalog ID and artifact reference.
        with Path(env["BENCH_EXTRA_CATALOG"]).open("a") as stream:
            stream.write("\n")
        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": lambda *a: 0}), \
                patch.object(run_mac_matrix, "screen_campaign") as screen, \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 2)
        self.assertIn("comparison catalog changed", error.getvalue())
        screen.assert_not_called()

    def test_capture_refuses_invalid_manifest(self):
        env, args = self.queued_capture()
        (self.private_record_dir() / "compare.json").write_text("null")
        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": lambda *a: 0}), \
                patch.object(run_mac_matrix, "screen_campaign") as screen, \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 2)
        self.assertIn("invalid comparison manifest", error.getvalue())
        screen.assert_not_called()

    def test_capture_requires_record_artifact_match(self):
        for field, value in (("id", "unknown-model"), ("hfRepoId", "wrong/repository"), ("primaryFile", "wrong.gguf"),
                             ("sha256", "different-artifact")):
            with self.subTest(field=field):
                env, args = self.queued_capture()
                directory = self.private_record_dir()
                file = json.loads((directory / "compare.json").read_text())["files"][0]
                record = {"id": "record", "runtime": file["runtime"], "task": compare.TASKS[0],
                          "model": {"id": file["model_id"], "hfRepoId": file["repo"],
                                    "primaryFile": file["file"], field: value},
                          "metrics": {"decodeTokensPerSecond": 20}}

                def executor(*unused):
                    (directory / "record.jsonl").write_text(json.dumps(record))
                    return 0

                with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                        patch.object(run_mac_matrix, "screen_campaign") as screen, \
                        contextlib.redirect_stderr(io.StringIO()) as error:
                    self.assertEqual(run_mac_matrix.main(args), 2)
                self.assertIn("does not match the staged artifact", error.getvalue())
                screen.assert_not_called()
                self.assertFalse((directory / "artifact_hashes.json").exists())
                compare.shutil.rmtree(self.private_campaign())

    def test_capture_requires_screen_for_every_text_record(self):
        env, args = self.queued_capture()
        directory = self.private_record_dir()
        file = json.loads((directory / "compare.json").read_text())["files"][0]
        records = [{"id": rid, "runtime": file["runtime"], "task": compare.TASKS[0],
                    "model": {"id": file["model_id"], "hfRepoId": file["repo"], "primaryFile": file["file"]},
                    "metrics": {"decodeTokensPerSecond": 20}} for rid in ("screened", "omitted")]

        def executor(*unused):
            (directory / "records.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n")
            return 0

        def checker(command):
            self.write_screen(directory, records[:1], set())
            Path(command[-1]).write_text(json.dumps({"dirs": [{"text_screen": {"state": "written"}}]}))
            return subprocess.CompletedProcess(command, 0)

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                patch.object(run_mac_matrix.subprocess, "run", side_effect=checker), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 2)
        self.assertIn("text checker did not screen record omitted", error.getvalue())
        self.assertFalse((directory / "artifact_hashes.json").exists())
        self.assertFalse((Path(args[args.index("--summary-dir") + 1]) / "device-runs.csv").exists())

    def test_summary_destination_checked_after_capture(self):
        env, args = self.queued_capture()
        summary = Path(args[args.index("--summary-dir") + 1])
        public = self.repo / "results/summary"
        public.mkdir(parents=True)

        def executor(*unused):
            summary.rmdir()
            summary.symlink_to(public, target_is_directory=True)
            return 0

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                patch.object(run_mac_matrix, "screen_campaign"), contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 2)
        self.assertIn("private write outside comparison cache", error.getvalue())
        self.assertEqual(list(public.iterdir()), [])

    def test_capture_refuses_changed_artifact(self):
        env, args = self.queued_capture()
        manifest = json.loads((self.private_record_dir() / "compare.json").read_text())
        file = manifest["files"][0]
        artifact = run_mac_matrix.artifact_path(Path(env["BENCH_MODELS_DIR"]), file)

        def executor(*unused):
            artifact.write_bytes(b"changed after queue")
            return 0

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                patch.object(run_mac_matrix, "screen_campaign") as screen, contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 2)
        self.assertIn("comparison artifact changed", error.getvalue())
        screen.assert_not_called()
        self.assertFalse((self.private_record_dir() / "artifact_hashes.json").exists())

    def test_a_wrong_runtime_is_named_with_the_right_ones(self):
        for given, linux_words, mac_words in (
                ("llama", 'unknown runtime "llama": use litert-lm or llama.cpp',
                 'unknown runtime "llama": use litert-lm, llama.cpp, mlx-swift, executorch or core-ai'),
                ("executorch", "ExecuTorch is not measured here: use litert-lm or llama.cpp", None),
                ("core-ai", "Core AI is not measured here: use litert-lm or llama.cpp", None),
                ("mlx-swift", "MLX is not measured here: use litert-lm or llama.cpp", None)):
            # said before the path is looked at: the word is what is wrong
            for path in (self.path, self.work / "not there"):
                for device, words in (("linux-cpu", linux_words), ("m4max", mac_words)):
                    if words:
                        with self.subTest(given=given, device=device, path=path.name):
                            rc, _, error = self.cli("test/toy", "--device", device, "--file", f"{given}={path}", "--dry-run")
                            self.assertEqual((rc, error), (2, f"compare: {words}\n"))
        rc, _, error = self.cli("test/toy", "--file", str(self.path), "--dry-run")
        self.assertEqual(rc, 2)
        self.assertIn("write it as RUNTIME=PATH, for example --file mlx-swift=/path/to/the/file", error)
        # Two files of one engine are a comparison, but not the same file twice, and not three.
        third = self.work / "third.gguf"
        for number, path in enumerate((second := self.work / "second.gguf", third)):
            shutil.copy(self.path, path)
            with path.open("ab") as stream:
                stream.write(bytes([number + 1]))
        for device in ("linux-cpu", "m4max"):
            for paths, words in (((self.path, self.path), "the two files for llama.cpp have the same content, so there is nothing to compare: "
                                                          f"{self.path} and {self.path}"),
                                 ((self.path, second, third), "--file names three files for llama.cpp, and a comparison takes two files of an "
                                                              "engine at most")):
                rc, _, error = self.cli("test/toy", "--device", device, *(
                    word for path in paths for word in ("--file", f"llama.cpp={path}")), "--dry-run")
                self.assertEqual((rc, error), (2, f"compare: {words}\n"))

    def test_an_unreadable_pte(self):
        pte = self.work / "model.pte"
        pte.touch()
        rc, _, error = self.cli("test/toy", "--file", f"executorch={pte}", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertIn(f"{pte}: cannot read bits", error)

    def write_screen(self, campaign, records, failures):
        cells = {}
        for record in records:
            runs = cells.setdefault(build_summary.cell_key_of(record), {"run_rules": {}})["run_rules"]
            runs[record["id"]] = ["reply-empty"] if record["id"] in failures else []
        (campaign / "text_screen.json").write_text(json.dumps({"schema": "text-screen.v1", "cells": cells}))

    def report_fixture(self):
        # These report tests exercise one task's aggregates and pairing rules.
        with patch.object(compare, "submit_queue", return_value="queued"), \
                patch.object(compare, "TASKS", compare.TASKS[:1]):
            rc, _, err = self.cli("test/toy", "--private")
        self.assertEqual(rc, 0, err)
        campaign = self.private_record_dir()
        manifest = json.loads((campaign / "compare.json").read_text())
        manifest.pop("starts")  # a folder from before the Mac took turns
        (campaign / "compare.json").write_text(json.dumps(manifest))
        all_records, failures, hashes = [], set(), {}
        for file in manifest["files"]:
            factor = 2 if file["runtime"] == "litert-lm" else 1
            records = []
            for i, (prefill, decode, cold, fail) in enumerate([
                (999, 999, True, False), (147, 20, False, False),
                (153, 40, False, False), (999, 999, False, True)]):
                records.append({"id": f"{file['runtime']}-{i}", "timestamp": f"2026-12-07T00:0{factor}:0{i}Z",
                    "outputSample": "On-device AI answers without a network, so the phone stays useful on a plane or in a tunnel. It also keeps private "
                                    "data where it is, costs nothing per question, and shows its first words sooner.",
                    "runtime": file["runtime"], "engineVersion": "v1.0",
                    "schemaVersion": 1,
                    "model": {"id": file["model_id"], "hfRepoId": file["repo"],
                              "primaryFile": file["file"], "quantization": "8-bit"},
                    "modelRevision": file["revision"],
                    "task": compare.TASKS[0], "device": {"systemName": "macOS", "modelIdentifier": "MacFixture"},
                    "parameters": {"maxTokens": 256, "temperature": 0, "topP": 1},
                    "conditions": {"promptVersion": "noref-2026-10-19", "busyOthers": []},
                    "metrics": {"promptTokensPerSecond": prefill * factor,
                                "decodeTokensPerSecond": decode * factor, "coldRun": cold,
                                "contextTokensConfigured": 2048}})
                hashes[records[-1]["id"]] = file["capture_sha256"]
                if fail:
                    failures.add(records[-1]["id"])
            (campaign / f"{file['runtime']}.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n")
            all_records.extend(records)
        (campaign / "artifact_hashes.json").write_text(json.dumps(hashes))
        self.write_screen(campaign, all_records, failures)
        return campaign

    def test_each_ratio_has_its_two_orders(self):
        """The prompt's and the reply's, LiteRT-LM first, as in the ratio above them."""
        _, output, error = self.cli("--report", str(self.report_fixture()))
        self.assertEqual(error, "")
        self.assertIn(compare_starts.ONE_START, output)
        self.assertNotIn("is faster", output)

    def test_a_faster_public_form_is_named_before_the_run_and_under_the_table(self):
        campaign = self.report_fixture()
        with faster_forms(self.private):
            rc, output, error = self.cli("--report", str(campaign))
            self.assertEqual((rc, error, output.count(FASTER + "it was not measured here. The form: b99999, a made-up file.")), (2, "", 1), output)      # code 2: the first answer of each file is broken
            self.assertNotIn("form of LiteRT-LM", output)
            with patch.object(compare, "engine_versions", return_value={"llama.cpp": "b13368"}):
                for more in ([], ["--device", "linux-cpu", "--private"], ["--device", "linux-cpu", "--private", "--verbose"]):      # on the Mac with a queue
                    rc, output, error = self.cli("test/toy", *more, "--dry-run")
                    self.assertEqual((rc, output.count(FASTER + "this comparison runs b")), (0, 1), (more, output, error))
                self.no_local_tools()
                rc, output, error = self.cli("test/toy", "--dry-run")
                self.assertEqual((rc, output.count("\n  " + FASTER + "this comparison runs b13368 and the listed file. The form: b99999, a made-up file.")), (0, 1), (output, error))
        self.assertNotIn(FASTER, self.cli("--report", str(campaign))[1], "without a line for it")

    def test_a_number_that_cannot_be_true_is_in_no_order(self):
        """It stays in the table: a person sees it, and why it is ordered with nothing."""
        def report(change, history=()):
            for old in self.private.glob("*"):
                shutil.rmtree(old)
            campaign = self.report_fixture()
            path = campaign / "llama.cpp.jsonl"
            records = [json.loads(line) for line in path.read_text().splitlines()]
            for i, record in enumerate(records):
                change(record, i)
            path.write_text("\n".join(map(json.dumps, records)) + "\n")
            _, output, error = self.cli("--report", str(campaign))      # code 2 for the fixture's empty reply and its lost reference
            self.assertEqual(error, "")
            self.assertIn("| llama.cpp | ", output)
            self.last = output.splitlines()[-1]
            return [line for line in output.splitlines() if line.startswith("  ")]
        self.assertIn("too few starts", report(lambda r, i: None)[0])
        for change, words in (
                (lambda r, i: r["metrics"].update(promptTokenCount=1355, firstTokenLatencyMS=0.149), "the first token after 0.149 ms"),
                (lambda r, i: r["metrics"].update(decodeTokensPerSecondWallClock=5.0), "by the engine's clock, 5 by the runner's"),
                (lambda r, i: r.update(timestamp=r["timestamp"].replace("T00:01:", "T00:02:")), "while"),
                (lambda r, i: r.update(timestamp="2026-12-07T00:01:00Z", metrics={**r["metrics"], "promptTokensPerSecond": 150, "decodeTokensPerSecond": 30}),
                 "one pass is in the sitting 3 times")):
            lines = report(change)
            self.assertEqual(len(lines), 1, (words, lines))
            self.assertIn("  no order: ", lines[0])
            self.assertIn(words, lines[0])
            self.assertRegex(self.last, rf"Llama\.cpp on the long text: [^.]*{re.escape(words)}.*\. That speed is not a result\.")

    def test_a_number_far_from_its_last_one_is_in_no_order(self):
        campaign = self.report_fixture()
        earlier = []
        for record in map(json.loads, (campaign / "llama.cpp.jsonl").read_text().splitlines()):
            record["metrics"].update(promptTokensPerSecond=150, decodeTokensPerSecond=90)       # today: 150 and 30
            record["timestamp"] = record["timestamp"].replace("12-07", "12-01")
            row = build_summary.device_row("results/raw/2026-12-01-earlier-mac/llama.cpp.jsonl", record, {}, campaign="results/raw/2026-12-01-earlier-mac")
            earlier.append(build_summary.as_csv_row(row))
        summary = compare.ROOT / "results/summary"
        summary.mkdir(parents=True, exist_ok=True)
        with open(summary / "device-runs.csv", "w", newline="") as fh:
            table = csv.DictWriter(fh, list(earlier[0]))
            table.writeheader()
            table.writerows(earlier)
        _, output, error = self.cli("--report", str(campaign))
        self.assertEqual(error, "")
        self.assertRegex(output.splitlines()[-1], r"Llama\.cpp on the long text: reply speed 30\.0, but 90\.0 .*-earlier-mac\. It is in no order\.")
        self.assertIn("  no order: llama.cpp ", output)
        self.assertIn("reply speed 30.0, but 90.0 on the same build in 2026-12-01-earlier-mac", output)

    def test_a_mac_with_another_chip_is_not_held_against_our_number(self):
        """One model identifier, two chips: an honest number of the smaller one lies further off than sitting_facts.MOVED."""
        def rows(day, speed, cores):
            out = []
            for i in range(4):
                record = self.mac_record("mlx-swift", {"id": "org/mlx", "quantization": "4bit"}, "long-context-1024-gen256", i, speed)
                record.update(timestamp=f"2026-12-{day}T00:00:{i * 9:02d}Z", engineVersion="ca661dc6", outputSample="The model answers without a network. " * 6)
                record["device"]["processorCount"] = cores
                out.append((build_summary.device_row(f"results/raw/2026-12-{day}-x-mac/x.jsonl", record, {}, campaign=f"results/raw/2026-12-{day}-x-mac"), record))
            return out
        summary = compare.ROOT / "results/summary"
        summary.mkdir(parents=True, exist_ok=True)
        earlier = [build_summary.as_csv_row(row) for row, _ in rows(20, 360, 16)]
        with open(summary / "device-runs.csv", "w", newline="") as fh:
            table = csv.DictWriter(fh, list(earlier[0]))
            table.writeheader()
            table.writerows(earlier)
        self.assertEqual(compare.doubts(rows(23, 250, 14), {})[0], {})
        for cores in (16, None):        # our chip, and a record that does not say
            self.assertIn("on the same build in 2026-12-20-x-mac", str(compare.doubts(rows(23, 250, cores), {})[0]))

    def test_mlx_is_compared_with_its_last_number_whatever_its_context(self):
        """A prompt answered from MLX's cache: no field says it, and the dashboard runs MLX at another context than a comparison."""
        def rows(day, prompt, context):
            out = []
            for i in range(4):
                record = self.mac_record("mlx-swift", {"id": "org/mlx", "quantization": "4bit"}, "long-context-1024-gen256", i, 360)
                record.update(timestamp=f"2026-12-{day}T00:00:{i * 9:02d}Z", engineVersion="ca661dc6", outputSample="The model answers without a network. " * 6)
                record["metrics"].update(promptTokensPerSecond=prompt, contextTokensConfigured=context)
                out.append((build_summary.device_row(f"results/raw/2026-12-{day}-x-mac/x.jsonl", record, {}, campaign=f"results/raw/2026-12-{day}-x-mac"), record))
            return out
        summary = compare.ROOT / "results/summary"
        summary.mkdir(parents=True, exist_ok=True)
        earlier = [build_summary.as_csv_row(row) for row, _ in rows(20, 9465, 2554)]
        with open(summary / "device-runs.csv", "w", newline="") as fh:
            table = csv.DictWriter(fh, list(earlier[0]))
            table.writeheader()
            table.writerows(earlier)
        self.assertEqual(compare.doubts(rows(21, 9300, 2048), {})[0], {})
        arms = {("mlx-swift", "org/mlx", task): dict(records=(), reply_clocks=None) for task in compare.TASKS}
        found, orders = compare.doubts(rows(21, 113585, 2048), arms)
        self.assertEqual(orders, found)  # The prompt on the long text says nothing about the benchmark.
        self.assertEqual(list(found), [("mlx-swift", "org/mlx", "long-context-1024-gen256")])
        self.assertIn("prompt speed 113585.0, but 9465.0 on the same build in 2026-12-20-x-mac", found["mlx-swift", "org/mlx", "long-context-1024-gen256"][0])

    def test_a_word_repeated_by_both_computer_engines(self):
        campaign = self.report_fixture()
        for path in campaign.glob("*.jsonl"):
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            for row in rows:
                row["decodedText"] = "the " * 80
                row["metrics"].update(generatedTokenCount=256, promptTokenCount=1355)
            path.write_text("\n".join(map(json.dumps, rows)) + "\n")
        with patch.object(build_summary, "logical_model", return_value="Toy"):
            _, output, _ = self.cli("--report", str(campaign))
        self.assertIn("the model itself repeats this word", output)
        self.assertIn("0 fail / 4 checked", output)


    def test_a_ratio_that_is_no_lead_is_left_out(self):
        """Two of three starts at 40 % of the speed: the middle one says 0.43, and nobody is slower by that."""
        why = {"prefill_tps": ["measured on different days"], "decode_tps": ["the starts of the two overlap: 21.0 to 53.0 against 48.0 to 50.0 tok/s"]}
        with patch.object(render_leaderboard, "why_none", lambda platform, task, one, another, metric: why[metric]):
            self.assertEqual(compare.ratio_words("android", "short-chat", None, None, 1.18, 0.43), "prefill 1.18x, decode —")
            self.assertEqual(compare.ratio_words("mac", "short-chat", None, None, 1.18, 0.43, ["mlx-swift org/mlx: prompt speed 113585.0, but 9465.0 on the same build"]),
                             "prefill —, decode —")

    def test_report_uses_arm_row(self):
        campaign = self.report_fixture()
        (self.private / "unprepared/raw/unprepared").mkdir(parents=True)
        with patch.object(render_leaderboard, "arm_row", wraps=render_leaderboard.arm_row) as arm:
            rc, output, error = self.cli("--report", "--private")
        self.assertEqual(rc, 2, error)  # the first answer of each file is broken
        self.assertEqual(arm.call_count, 6)  # the table, the checks, and which runs there are
        self.assertIn("| litert-lm | 300.00 | 60.00 (rough) | 2 | 66.67 | 1 fail / 4 checked", output)
        self.assertIn("| llama.cpp | 150.00 | 30.00 (rough) | 2 | 66.67 | 1 fail / 4 checked", output)
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        self.assertIn("body 8, head 8, embedding 8", output)
        self.assertIn("test/toy-litert/toy.litertlm", output)
        rc, direct, err = self.cli("--report", str(campaign))
        self.assertEqual((rc, err), (2, ""))
        self.assertEqual(output, direct)

    def test_report_requires_text_screen_for_text_measurements(self):
        campaign = self.report_fixture()
        (campaign / "text_screen.json").unlink()
        rc, output, _ = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2)
        self.assertRegex(output.splitlines()[-1], r"^Not all checks passed\. .*LiteRT-LM has no speed.* llama\.cpp has no speed")

    def test_report_uses_returned_aggregates(self):
        campaign = self.report_fixture()
        actual_arm_row = render_leaderboard.arm_row

        def aggregate(rows):
            arm = actual_arm_row(rows)
            factor = 3 if rows[0]["runtime"] == "litert-lm" else 1
            return {**arm, "prefill": 17 * factor, "warm": 7 * factor, "warm_n": 13,
                    "spread": 23.5, "text_fail_n": 3, "text_checked_n": 19, "text_fail_flags": "test-flag"}

        with patch.object(render_leaderboard, "arm_row", side_effect=aggregate):
            rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2, error)  # the first answer of each file is broken
        self.assertIn("| litert-lm | 51.00 | 21.00 (rough) | 13 | 23.50 | 3 fail / 19 checked (test-flag)", output)
        self.assertIn("| llama.cpp | 17.00 | 7.00 (rough) | 13 | 23.50 | 3 fail / 19 checked (test-flag)", output)
        self.assertIn("prefill 3.00x, decode 3.00x", output)

    def test_report_and_completion_leave_out_hot_runs(self):
        campaign = self.report_fixture()
        path = campaign / "llama.cpp.jsonl"
        original = [json.loads(line) for line in path.read_text().splitlines()]
        for hot, expected in (({"llama.cpp-2"}, "toy.gguf gave a broken reply"),
                              ({r["id"] for r in original}, "llama.cpp has no speed: ")):
            with self.subTest(hot=sorted(hot)):
                records = [{**r, "metrics": {**r["metrics"], "initialThermalState": "serious"}}
                           if r["id"] in hot else r for r in original]
                path.write_text("\n".join(map(json.dumps, records)) + "\n")
                rc, output, error = self.cli("--report", str(campaign))
                self.assertEqual(rc, 2, error)
                if len(hot) == 1:
                    self.assertIn("| llama.cpp | 147.00 | 20.00 | 1 |", output)
                    self.assertIn("prefill 2.04x, decode 3.00x", output)
                else:
                    self.assertNotIn("| llama.cpp |", output)
                    self.assertNotIn("LiteRT-LM /", output)
                self.assertIn(expected, output.splitlines()[-1])

    def test_report_requires_single_campaign_directory(self):
        campaign = self.report_fixture()
        # Explicit group widths formerly made reporting the raw parent succeed,
        # bypassing both the capture hashes and the failed-reply screen.
        for path in campaign.glob("*.jsonl"):
            records = [json.loads(line) for line in path.read_text().splitlines()]
            for record in records:
                record["model"]["quantization"] = compare.bit_label(self.bits)
            path.write_text("\n".join(map(json.dumps, records)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2, error)  # the first answer of each file is broken
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        # The folder of the comparison itself is taken too: ~/.cache/edge-llm-bench/compare/ holds one for each.
        self.assertEqual(self.cli("--report", str(self.private_campaign())), (2, output, error))
        for directory in (campaign.parent, self.private, campaign / "missing"):
            with self.subTest(directory=directory):
                rc, output, error = self.cli("--report", str(directory))
                self.assertEqual(rc, 2)
                self.assertIn("no comparison is in this folder", error)
                self.assertEqual(output, "")
        (campaign / "compare.json").unlink()
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2)
        self.assertIn("no comparison is in this folder", error)
        self.assertEqual(output, "")
        (campaign / "compare.json").write_text("null")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2)
        self.assertIn("invalid comparison manifest", error)
        self.assertEqual(output, "")

    def test_report_manifest_excludes_other_set_records(self):
        campaign = self.report_fixture()
        path = campaign / "llama.cpp.jsonl"
        records = [json.loads(line) for line in path.read_text().splitlines()]
        for record in records:
            record["model"]["bits"] = {"body": 4, "head": 4, "embedding": 4}
        path.write_text("\n".join(map(json.dumps, records)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2, error)
        self.assertIn("llama.cpp has no speed", output.splitlines()[-1])
        self.assertIn("| litert-lm |", output)
        self.assertNotIn("| llama.cpp |", output)
        self.assertNotIn("LiteRT-LM /", output)

    def test_report_requires_capture_hash(self):
        campaign = self.report_fixture()
        path = campaign / "artifact_hashes.json"
        original = json.loads(path.read_text())
        for digest in ("different-artifact", None):
            with self.subTest(digest=digest):
                path.write_text(json.dumps({rid: digest if rid.startswith("llama.cpp") else value
                                            for rid, value in original.items()}))
                rc, output, error = self.cli("--report", str(campaign))
                self.assertEqual(rc, 2, error)
                self.assertIn("llama.cpp has no speed", output.splitlines()[-1])
                self.assertIn("| litert-lm |", output)
                self.assertNotIn("| llama.cpp |", output)
        path.write_text(json.dumps(original))
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2, error)  # the first answer of each file is broken
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        path.unlink()
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual((rc, output), (2, ""))
        self.assertRegex(error, r"^compare: \S+-mac: stopped after 2 of 3 measurements; there is no report\n$")

    def test_report_requires_matching_record_artifact(self):
        campaign = self.report_fixture()
        path = campaign / "llama.cpp.jsonl"
        original = [json.loads(line) for line in path.read_text().splitlines()]
        for field, value in (("hfRepoId", "wrong/repository"), ("primaryFile", "wrong.gguf"),
                             ("sha256", "different-artifact")):
            with self.subTest(field=field):
                records = [{**r, "model": {**r["model"], field: value}} for r in original]
                path.write_text("\n".join(map(json.dumps, records)) + "\n")
                rc, output, error = self.cli("--report", str(campaign))
                self.assertEqual(rc, 2, error)
                self.assertIn("llama.cpp has no speed", output.splitlines()[-1])
                self.assertIn("| litert-lm |", output)
                self.assertNotIn("| llama.cpp |", output)

    def test_public_summary_excludes_incomplete_comparison_records(self):
        campaign = self.report_fixture()
        raw = self.repo / "results/raw"
        completed = raw / "completed"
        compare.shutil.copytree(campaign, completed)
        earlier = raw / "earlier"
        compare.shutil.copytree(campaign, earlier)
        # Distinct IDs reproduce separate sittings in the public raw root.
        records = []
        for path in earlier.glob("*.jsonl"):
            samples = [json.loads(line) for line in path.read_text().splitlines()]
            for record in samples:
                record["id"] += "-earlier"
            records.extend(samples)
            path.write_text("\n".join(map(json.dumps, samples)) + "\n")
        manifest = json.loads((earlier / "compare.json").read_text())
        digests = {f["runtime"]: f["sha256"] for f in manifest["files"]}
        (earlier / "artifact_hashes.json").write_text(json.dumps({
            r["id"]: digests[r["runtime"]] for r in records if r["runtime"] == "llama.cpp"}))
        self.write_screen(earlier, [r for r in records if r["runtime"] == "litert-lm"], set())
        ordinary = raw / "ordinary"
        ordinary.mkdir()
        (ordinary / "ordinary.jsonl").write_text(json.dumps({**records[0], "id": "ordinary"}))
        for roots in (None, [str(raw)]):
            path, count = run_mac_matrix.build_records_summary(raw, self.repo / "results/summary", None, roots)
            self.assertEqual(count, 1)
            with path.open() as stream:
                self.assertEqual({Path(r["campaign"]).name for r in csv.DictReader(stream)}, {"ordinary"})

    def test_dashboard_summary_builder_omits_all_comparison_campaigns(self):
        campaign = self.report_fixture()
        raw = self.repo / "results/raw"
        completed = raw / "completed"
        shutil.copytree(campaign, completed)
        interrupted = raw / "interrupted"
        shutil.copytree(campaign, interrupted)
        (interrupted / "artifact_hashes.json").unlink()
        ordinary = raw / "ordinary"
        ordinary.mkdir()
        record = json.loads((campaign / "litert-lm.jsonl").read_text().splitlines()[0])
        (ordinary / "ordinary.jsonl").write_text(json.dumps({**record, "id": "ordinary"}))
        summary = self.repo / "results/summary"
        with patch.object(build_summary, "ROOT", str(self.repo)), patch.object(build_summary, "OUT", str(summary)):
            path, count = build_summary.build_device()
            self.assertEqual(count, 1)
            with Path(path).open() as stream:
                self.assertEqual({r["campaign"] for r in csv.DictReader(stream)}, {"results/raw/ordinary"})
            # Neither builder needs to parse a comparison's interrupted record or manifest.
            (interrupted / "corrupt.jsonl").write_text("null")
            (interrupted / "compare.json").write_text("invalid json")
            self.assertEqual(build_summary.build_device()[1], 1)
            self.assertEqual(run_mac_matrix.build_records_summary(raw, summary, None, None)[1], 1)
            self.assertEqual(build_summary.build_device(raw_dirs=[str(completed)])[1], 0)

    def test_report_pairs_only_matching_task_fields(self):
        campaign = self.report_fixture()
        litert = campaign / "litert-lm.jsonl"
        litert_records = [json.loads(line) for line in litert.read_text().splitlines()]
        for record in litert_records:
            record["conditions"] = {"promptVersion": "v1", "contextTokens": 2048}
            record["metrics"].pop("contextTokensConfigured")
        litert.write_text("\n".join(map(json.dumps, litert_records)) + "\n")
        path = campaign / "llama.cpp.jsonl"
        original = [json.loads(line) for line in path.read_text().splitlines()]
        for record in original:
            record["conditions"] = {"promptVersion": "v1", "contextTokens": 2048}
            record["metrics"].pop("contextTokensConfigured")
        path.write_text("\n".join(map(json.dumps, original)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2, error)  # the first answer of each file is broken
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        for change in ({"conditions": {"promptVersion": "v2", "contextTokens": 2048}},
                       {"conditions": {"promptVersion": "v1", "contextTokens": 4096}},
                       {"metrics": {**original[1]["metrics"], "contextTokensConfigured": 4096}},
                       {"task": compare.TASKS[1]},
                       {"device": {"systemName": "macOS", "modelIdentifier": "DifferentMac"}},
                       {"device": {"systemName": "iOS", "modelIdentifier": "MacFixture"}}):
            with self.subTest(change=change):
                records = [{**record, **change} for record in original]
                path.write_text("\n".join(map(json.dumps, records)) + "\n")
                rc, output, error = self.cli("--report", str(campaign))
                self.assertEqual(rc, 2, error)
                self.assertIn("| litert-lm |", output)
                self.assertIn("| llama.cpp |", output)
                self.assertNotIn("LiteRT-LM /", output)

    def test_report_pairs_only_matching_recipes(self):
        campaign = self.report_fixture()
        litert = campaign / "litert-lm.jsonl"
        litert_records = [json.loads(line) for line in litert.read_text().splitlines()]
        for record in litert_records:
            record["conditions"].update(thinking=False, chatTemplate="jinja")
        litert.write_text("\n".join(map(json.dumps, litert_records)) + "\n")
        path = campaign / "llama.cpp.jsonl"
        original = [json.loads(line) for line in path.read_text().splitlines()]
        for record in original:
            record["conditions"].update(thinking=False, chatTemplate="jinja")
        path.write_text("\n".join(map(json.dumps, original)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2, error)  # the first answer of each file is broken
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        with self.subTest("an engine that keeps the sampler of its model file is still paired"):
            named = [{**r, "conditions": {**r["conditions"], "sampler": "model file: top-k 20, top-p 0.95, temperature 0.6"}}
                     for r in litert_records]
            litert.write_text("\n".join(map(json.dumps, named)) + "\n")
            rc, output, error = self.cli("--report", str(campaign))
            self.assertEqual(rc, 2, error)  # the first answer of each file is broken
            self.assertIn("prefill 2.00x, decode 2.00x", output)
            self.assertEqual(output.count("Some replies were drawn at random"), 1)
            self.assertIn("<br>tokens drawn as the model file asks: top-k 20, top-p 0.95, temperature 0.6", output)
            self.assertNotIn("※ tokens drawn", output)
            litert.write_text("\n".join(map(json.dumps, litert_records)) + "\n")
        for field, change in (("parameters", {"maxTokens": 128}), ("parameters", {"temperature": 0.5}),
                              ("parameters", {"topP": 0.5}), ("conditions", {"thinking": True}),
                              ("conditions", {"chatTemplate": "builtin"}), ("conditions", {"sampler": "other"})):
            with self.subTest(change=change):
                records = [{**r, field: {**r[field], **change}} for r in original]
                path.write_text("\n".join(map(json.dumps, records)) + "\n")
                rc, output, error = self.cli("--report", str(campaign))
                self.assertEqual(rc, 2, error)  # the first answer of each file is broken
                self.assertIn("| litert-lm |", output)
                self.assertIn("| llama.cpp |", output)
                self.assertNotIn("LiteRT-LM /", output)
        records = [{**r, "conditions": {**r["conditions"], "chatTemplate": "bare"}} for r in original]
        path.write_text("\n".join(map(json.dumps, records)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2, error)
        self.assertIn("llama.cpp has no speed", output.splitlines()[-1])
        self.assertNotIn("| llama.cpp |", output)
        self.assertNotIn("LiteRT-LM /", output)

    def test_report_refuses_manifest_free_catalog_labels(self):
        campaign = self.report_fixture()
        (campaign / "compare.json").unlink()
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2)
        self.assertIn("no comparison is in this folder", error)
        self.assertNotIn("LiteRT-LM /", output)

    def test_ordinary_empty_comparison_folder_is_refused(self):
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        directory = self.repo / "results/raw/one"
        directory.mkdir(parents=True)
        (directory / "compare.json").write_text("{}")
        env = dict(os.environ)
        for key in ("BENCH_RAW_ROOT", "BENCH_MODEL_HOME"):
            env.pop(key, None)
        calls = []
        for root in (None, str(directory.parent)):
            for dry_run in (False, True):
                with self.subTest(root=root, dry_run=dry_run):
                    if root:
                        env["BENCH_RAW_ROOT"] = root
                    with patch.dict(os.environ, env, clear=True), patch.object(run_mac_matrix, "REPO", self.repo), \
                            patch.dict(run_mac_matrix.EXECUTORS, {"fixture": lambda *a: calls.append(a) or 0}), \
                            contextlib.redirect_stderr(io.StringIO()) as error:
                        args = [str(cells), "--campaign", "one", "--executor", "fixture"]
                        self.assertEqual(run_mac_matrix.main(args + (["--dry-run"] if dry_run else [])), 2)
                    self.assertIn("comparison campaign", error.getvalue())
                    self.assertEqual(len(error.getvalue().splitlines()), 1)
        self.assertEqual(calls, [])

    def test_ordinary_usage_error_has_no_cleanup_option(self):
        env = dict(os.environ)
        env.pop("BENCH_RAW_ROOT", None)
        result = subprocess.run([sys.executable, str(Path(run_mac_matrix.__file__))], env=env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn("--cleanup-staged", result.stderr)

    def test_rejected_capture_removes_its_models_and_the_next_one_stages_them(self):
        env, args = self.queued_capture()
        directory = self.private_record_dir()
        models = Path(env["BENCH_MODELS_DIR"])
        manifest = directory / "compare.json"
        original = manifest.read_text()
        execute = Mock(side_effect=lambda *unused: 7 if models.is_dir() else self.fail("no staged models"))
        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": execute}), \
                contextlib.redirect_stderr(io.StringIO()):
            for text in (None, "null", json.dumps({**json.loads(original), "files": []})):
                manifest.unlink() if text is None else manifest.write_text(text)
                self.assertEqual(run_mac_matrix.main(args), 2)
                self.assertFalse(models.exists())
            manifest.write_text(original)
            no_summary = args[:args.index("--summary-dir")] + args[args.index("--summary-dir") + 2:]
            self.assertEqual(run_mac_matrix.main(no_summary), 2)
            summary_file = self.private_campaign() / "not-a-directory"
            summary_file.write_text("file")
            invalid_summary = args.copy()
            invalid_summary[args.index("--summary-dir") + 1] = str(summary_file)
            self.assertEqual(run_mac_matrix.main(invalid_summary), 2)
            self.assertFalse(models.exists())
            execute.assert_not_called()
            self.assertEqual(run_mac_matrix.main(args), 7)
            execute.assert_called_once()
            self.assertFalse(models.exists())
            with Path(env["BENCH_EXTRA_CATALOG"]).open("a") as stream:
                stream.write(" ")
            self.assertEqual(run_mac_matrix.main(args), 2)
            self.assertFalse(models.exists())

    def test_capture_launch_exception_removes_its_models(self):
        env, args = self.queued_capture()

        def executor(*unused):
            raise OSError("could not launch")

        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 2)
        self.assertIn("could not launch", error.getvalue())
        self.assertFalse(Path(env["BENCH_MODELS_DIR"]).exists())

    def test_capture_requires_pinned_home(self):
        env, args = self.queued_capture()
        env["BENCH_MODEL_HOME"] = ""
        calls = []
        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": lambda *a: calls.append(a) or 7}), \
                contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 2)
        self.assertIn("BENCH_MODEL_HOME", error.getvalue())
        self.assertEqual(calls, [])
        self.assertFalse(Path(env["BENCH_MODELS_DIR"]).exists())

    def test_fetch_preserves_ordinary_file(self):
        file = {**self.model["files"][0], "model_id": "test/toy-litert", "ref": "fixture"}
        ordinary = compare.model_directory(file) / file["file"]
        pinned = ordinary.read_bytes()
        ordinary.write_bytes(b"ordinary dashboard bytes")
        available = {file["file"]: {"size": len(pinned), "sha256": hashlib.sha256(pinned).hexdigest()}}
        with patch.object(model_bits, "hub_files", return_value=(file["revision"], available)), \
                patch.object(model_bits, "open_hub", return_value=io.BytesIO(pinned)):
            compare.fetch_published(file)
        self.assertEqual(ordinary.read_bytes(), b"ordinary dashboard bytes")
        self.assertEqual(compare.published_source(file), compare.snapshot(file))
        self.assertEqual((compare.snapshot(file) / file["file"]).read_bytes(), pinned)

    def test_corrupt_mlx_config_is_repaired_before_type_check(self):
        folder, file = self.published_mlx()
        ref = folder.parent.parent / "refs/main"
        ref.write_text("d" * 40)
        config = folder / "config.json"
        original = config.read_bytes()
        config.write_text(json.dumps({**json.loads(original), "model_type": "corrupt_type"}))
        available = {p.name: {"size": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                     for p in folder.iterdir()}
        available["config.json"] = {"size": len(original), "sha256": hashlib.sha256(original).hexdigest()}
        with patch.object(model_bits, "hub_files", return_value=(file["revision"], available)), \
                patch.object(model_bits, "open_hub", return_value=io.BytesIO(original)):
            rc, output, error = self.cli("test/toy", "--fetch")
        self.assertEqual(rc, 0, error)
        self.assertNotIn("Dropped mlx-swift", output)
        self.assertEqual(config.read_bytes(), original)
        self.assertEqual(ref.read_text(), "d" * 40)
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, error = self.cli("test/toy", "--private")
        self.assertEqual(rc, 0, error)
        self.assertIn("mlx-swift", {f["runtime"] for f in json.loads(
            (self.private_record_dir() / "compare.json").read_text())["files"]})

    def test_staged_home_preserves_existing_non_model_caches(self):
        for relative in (".cache/runtime-shaders", "Library/Caches/Metal"):
            cache = self.home / relative
            cache.mkdir(parents=True)
            (cache / "compiled").write_text("cached")
        env, _ = self.queued_capture()
        home = Path(env["BENCH_MODEL_HOME"])
        for relative in (".cache/runtime-shaders", "Library/Caches/Metal"):
            self.assertEqual((home / relative / "compiled").resolve(), self.home / relative / "compiled")

    def test_staged_home_uses_existing_xdg_cache(self):
        cache = self.home / "other-cache"
        (cache / "runtime-shaders").mkdir(parents=True)
        (cache / "runtime-shaders/compiled").write_text("cached")
        with patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache)}):
            env, args = self.queued_capture()
        home = Path(env["BENCH_MODEL_HOME"])
        self.assertEqual((home / ".cache/runtime-shaders/compiled").resolve(),
                         cache / "runtime-shaders/compiled")
        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": lambda *a: 7}):
            self.assertEqual(run_mac_matrix.main(args), 7)
        self.assertEqual((cache / "runtime-shaders/compiled").read_text(), "cached")

    def test_capture_and_report_fail_for_missing_runtime(self):
        env, args = self.queued_capture()
        directory = self.private_record_dir()
        manifest = json.loads((directory / "compare.json").read_text())
        file = next(f for f in manifest["files"] if f["runtime"] == "litert-lm")
        record = {"id": "valid", "runtime": file["runtime"], "task": compare.TASKS[0],
                  "model": {"id": file["model_id"], "hfRepoId": file["repo"], "primaryFile": file["file"]},
                  "metrics": {"decodeTokensPerSecond": 20, "coldRun": False}}

        def executor(*unused):
            (directory / "record.jsonl").write_text(json.dumps(record))
            self.write_screen(directory, [record], set())
            return 0
        with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                patch.object(run_mac_matrix, "screen_campaign"), contextlib.redirect_stderr(io.StringIO()) as error:
            self.assertEqual(run_mac_matrix.main(args), 2)
        self.assertIn("llama.cpp", error.getvalue())
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual(rc, 2)
        self.assertIn("llama.cpp has no speed", output.splitlines()[-1])
        self.assertIn("| litert-lm |", output)

    def test_capture_and_report_require_warm_measurements_in_each_requested_cell(self):
        cases = {
            "missing": None,
            "cold": {"coldRun": True},
            "first-ever": {"firstEver": True},
            "unknown-regime": {"coldRun": None},
            "missing-prefill": {"promptTokensPerSecond": None},
            "zero-decode": {"decodeTokensPerSecond": 0},
            "negative-prefill": {"promptTokensPerSecond": -1},
            "infinite-decode": {"decodeTokensPerSecond": float("inf")},
            "nan-prefill": {"promptTokensPerSecond": float("nan")},
            "failed-text": {},
            "unchecked-text": {},
        }
        for case, change in cases.items():
            with self.subTest(case=case):
                env, args = self.queued_capture()
                directory = self.private_record_dir()
                manifest = json.loads((directory / "compare.json").read_text())
                missing, records, screened, failed = [], [], [], set()
                for file, task in zip(manifest["files"], compare.TASKS):
                    # Leave one good task for each runtime, even when the other is incomplete.
                    bad_task = compare.TASKS[0] if case.endswith("text") else task
                    # A missing or unchecked reply also leaves the other task without a speed.
                    no_reply = bad_task == compare.TASKS[0] and case in ("missing", "unchecked-text")
                    missing.extend(f"{file['runtime']} {file['model_id']} {name}"
                                   for name in (compare.TASKS if no_reply else (bad_task,)))
                    for requested_task in compare.TASKS:
                        bad = requested_task == bad_task
                        if bad and change is None:
                            continue
                        metrics = {"coldRun": False, "promptTokensPerSecond": 100, "decodeTokensPerSecond": 20,
                                   "promptTokenCount": 1024, "generatedTokenCount": 256}
                        if bad:
                            metrics.update(change)
                        record = {"id": f"{file['runtime']}-{requested_task}", "runtime": file["runtime"],
                                  "task": requested_task, "model": {"id": file["model_id"]},
                                  "device": {"systemName": "macOS", "modelIdentifier": "MacFixture"},
                                  "metrics": metrics}
                        records.append(record)
                        if not (bad and case == "unchecked-text"):
                            screened.append(record)
                        if bad and case == "failed-text":
                            failed.add(record["id"])

                def executor(*unused):
                    (directory / "records.jsonl").write_text("\n".join(map(json.dumps, records)))
                    self.write_screen(directory, screened, failed)
                    return 0

                try:
                    with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                            patch.object(run_mac_matrix, "screen_campaign"), contextlib.redirect_stderr(io.StringIO()) as error, \
                            contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(run_mac_matrix.main(args), 2)
                    expected = "no speed for " + ", ".join(sorted(missing))
                    lacks = {compare_screen.called(cell.split()[0]) for cell in missing}
                    self.assertEqual(error.getvalue().strip(), "run_mac_matrix: " + expected)
                    rc, output, _ = self.cli("--report", str(directory))
                    self.assertEqual(rc, 2)
                    last = output.splitlines()[-1]
                    if case == "failed-text":
                        self.assertEqual(last.count("gave a broken reply on the long text"), len(lacks))
                    else:
                        self.assertEqual({name for name in lacks if f"{name} has no " in last}, lacks)
                finally:
                    shutil.rmtree(self.private_campaign())

    def test_capture_and_report_name_all_runtimes_without_timings(self):
        for metrics in (None, {"loadTimeSeconds": 1}, {"decodeTokensPerSecond": 0}):
            with self.subTest(metrics=metrics):
                env, args = self.queued_capture()
                directory = self.private_record_dir()
                manifest = json.loads((directory / "compare.json").read_text())

                def executor(*unused):
                    if metrics is not None:
                        records = [{"id": f["runtime"], "runtime": f["runtime"],
                                    "task": compare.TASKS[1], "model": {"id": f["model_id"]},
                                    "metrics": metrics} for f in manifest["files"]]
                        (directory / "records.jsonl").write_text("\n".join(map(json.dumps, records)))
                    return 0
                try:
                    with patch.dict(os.environ, env), patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                            patch.object(run_mac_matrix, "screen_campaign"), contextlib.redirect_stderr(io.StringIO()) as error:
                        self.assertEqual(run_mac_matrix.main(args), 2)
                    self.assertIn("litert-lm", error.getvalue())
                    self.assertIn("llama.cpp", error.getvalue())
                    rc, output, _ = self.cli("--report", str(directory))
                    self.assertEqual(rc, 2)
                    self.assertIn("LiteRT-LM has no speed", output.splitlines()[-1])
                    self.assertIn("llama.cpp has no speed", output.splitlines()[-1])
                finally:
                    shutil.rmtree(self.private_campaign())

    def on_linux(self, here=True):
        """This machine as a quiet Linux x86-64 one with the engines on it, or as a Mac."""
        machine = (dict(modelIdentifier="Example CPU", systemVersion="6.8", physicalCores=6, sockets=2),
                   dict(cpuThreads=3, cpusAllowedList="1,3,5", contextTokens=2048, maxOutputTokens=256))
        for p in (patch.object(linux, "on_linux", return_value=here), patch.object(linux, "cpu_name", return_value="Example CPU"),
                  patch.object(compare, "this_computer", return_value="linux-cpu" if here else compare.DEVICE),
                  patch.object(linux, "machine", return_value=machine),
                  patch.object(linux.os, "getloadavg", return_value=(0.5, 0.5, 0.5)),
                  patch.object(linux_engines, "missing", return_value=[]),
                  patch.object(linux_engines, "LITERT_PYTHON", (3, 9)),
                  patch.object(render_leaderboard, "bits_apart", return_value=[]),  # else it looks for the files in its own list
                  patch.object(linux.compare_starts, "CLOCK_SPARE", 10)):  # the stand-ins answer at once
            p.start()
            self.addCleanup(p.stop)

    def test_a_mac_comparison_planned_elsewhere_ends_with_that(self):
        self.no_local_tools()
        with patch.object(compare, "this_computer", return_value="linux-cpu"):
            for extra in ((), ("--verbose",)):
                rc, output, error = self.cli("test/toy", "--device", "mac", "--dry-run", *extra)
                self.assertEqual((rc, error), (0, ""))
                self.assertTrue(output.endswith(
                    "\nNothing was measured. This computer is not a Mac. To measure, run this on a Mac: "
                    "./bench compare test/toy --set w8 --device m4max\n"), output)
                self.assertNotIn("There is no benchmark program here", output)
            with patch.object(compare.model_list, "load", return_value={"models": [self.model], "devices": {"m4max": {"platform": "mac"}}}):
                rc, output, error = self.cli("--list", "--device", "mac")
            self.assertEqual((rc, error), (0, ""))
            self.assertIn(" can be compared on a Mac with as much memory as this computer.", output)
            self.assertTrue(output.endswith("\nThis computer is not a Mac: type these commands on a Mac.\n"), output)

    def test_linux_plans_a_full_extra_start_only_for_missing_weights(self):
        self.on_linux()
        plans = []
        for missing in (True, False):
            with patch.object(linux.cpu_weights, "missing", return_value=missing):
                code, output, error = self.cli("test/toy", "--dry-run")
            self.assertEqual((code, error), (0, ""))
            self.assertEqual("Allow 2.1 GB and one extra start." in output, missing)
            plans.append(int(re.search(r"roughly (\d+) minutes", output)[1]))
        self.assertGreater(plans[0], plans[1])

    def test_linux_cpu_for_a_reader(self):
        """No word of ours to type or to read, and every refusal comes before a download."""
        self.on_linux()
        programs = list(linux_engines.releases().values())
        rc, output, error = self.cli("test/toy", "--dry-run")  # without --device: this computer
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        self.assertTrue(output.startswith(
            "test/toy with 8-bit weights, on this CPU: Example CPU\n"
            f"  LiteRT-LM {linux_engines.releases()['litert-lm']['tag']}, 3 threads: toy.litertlm from test/toy-litert, 2100 MB\n"
            f"  llama.cpp {linux_engines.releases()['llama.cpp']['tag']}, 3 threads: "), output)
        self.assertIn("  MLX is left out: it is not measured on Linux\n"
                      "  3 threads: one per core of one processor. This machine has 2 processors with 6 cores together.\n", output)
        self.assertRegex(output, r"\n7 measurements\. For its own benchmark each engine starts 3 times, and the engines take turns\.\n"
                                 r"Each measurement runs its file 4 times\. .*\nOn a quiet machine this takes roughly \d+ minutes: a "
                                 r"guess from the size of the files and the 3 threads\.\n")
        self.assertNotIn("Mac", output)
        self.assertTrue(output.endswith("Nothing to download: the model files and the programs are here.\n"
                                        "Nothing was measured. To measure: ./bench compare test/toy --set w8\n"), output)
        rc, plan, error = self.cli("test/toy", "--dry-run", "--verbose")
        self.assertIn("linux-cpu llama.cpp ", plan)
        # what a run would download, the programs too, and that the machine is busy
        with patch.object(compare, "missing_models", side_effect=lambda files, _anchor: files[:1]), \
                patch.object(linux_engines, "missing", return_value=programs), \
                patch.object(linux.os, "getloadavg", return_value=(42.04, 9, 9)):
            rc, output, error = self.cli("test/toy", "--dry-run")
            self.assertEqual((rc, error), (0, ""))
            self.assertTrue(output.endswith(
                "\nTo download first: 1 model file (2100 MB) and 2 programs (56 MB).\n"
                "This machine is busy now: its load is 42.0 and has to be 0.75 or less.\n"
                "Nothing was measured. To download: ./bench compare test/toy --set w8 --fetch\n"
                "Then, to measure: ./bench compare test/toy --set w8\n"), output)
            rc, output, error = self.cli("test/toy")
            self.assertEqual((rc, error), (2, "compare: 1 model file (2100 MB) and 2 programs (56 MB) are not here yet. Download "
                                              "first: ./bench compare test/toy --set w8 --fetch\n"))
        with patch.object(compare, "missing_models", side_effect=lambda files, _anchor: files[:1]), \
                patch.object(linux_engines, "fetch") as programs, patch.object(compare, "fetch_published") as fetch:
            rc, output, error = self.cli("test/toy")
            self.assertEqual((rc, error), (2, "compare: 1 model file (2100 MB) is not here yet. Download first: "
                                              "./bench compare test/toy --set w8 --fetch\n"))
            self.assert_plain(output)
            for more, typed in ((["--fetch"], " --fetch"), ([], "")):
                with patch.object(linux_engines, "LITERT_PYTHON", (99, 1)):
                    rc, _, error = self.cli("test/toy", *more)
                self.assertEqual(rc, 2)
                self.assertRegex(error, r"^compare: LiteRT-LM on Linux needs Python 99\.1 or newer and this is \d\.\d+\. Install a "
                                        rf"newer one and put its name first: python99\.1 \./bench compare test/toy --set w8{typed}\n$")
            fetch.assert_not_called()
            programs.assert_not_called()
        with patch.object(compare, "missing_models", return_value=[]), patch.object(linux_engines, "fetch") as programs:
            rc, output, error = self.cli("test/toy", "--fetch")
        self.assertEqual((rc, error), (0, ""))
        self.assertEqual(programs.call_args.args[:2], (["litert-lm", "llama.cpp"], "./bench compare test/toy --set w8 --fetch"))
        self.assertTrue(output.endswith("The model files and the programs are here.\nTo measure: ./bench compare test/toy --set w8\n"))
        self.on_linux(False)
        rc, _, error = self.cli("test/toy", "--device", "linux-cpu")
        self.assertEqual((rc, error), (2, "compare: linux-cpu measures on Linux x86-64 only; use --dry-run here\n"))
        self.assertFalse(self.private.exists())

    def test_linux_cpu_dry_run_lists_cells(self):
        with patch.object(compare, "queue_command", side_effect=AssertionError):
            rc, output, error = self.cli("test/toy", "--device", "linux-cpu", "--private", "--dry-run", "--verbose")
        self.assertEqual(rc, 0, error)
        cells = [line for line in output.splitlines() if line.startswith("linux-cpu ")]
        self.assertEqual(cells, [
            "linux-cpu llama.cpp test/toy-gguf/toy long-context-1024-gen256 runs=4 cooldown=60 context-tokens=2048",
            "linux-cpu litert-lm test/toy-litert/compiled-int8 native-benchmark-1024x256 runs=4 cooldown=60 "
            "context-tokens=2048",
            "linux-cpu llama.cpp test/toy-gguf/toy native-benchmark-1024x256 runs=4 cooldown=60 context-tokens=2048"])
        self.assertIn("litert-lm: no long-context-1024-gen256 row on Linux", output)
        self.assertIn("run_linux_cpu.py", output)
        self.assertNotIn("anchor=", output)
        self.assertFalse(self.private.exists())
        with patch.object(linux_engines, "releases", return_value={"llama.cpp": linux_engines.releases()["llama.cpp"]}):
            rc, output, error = self.cli("test/toy", "--device", "linux-cpu", "--private", "--dry-run")
        self.assertEqual(rc, 2)  # one runtime alone is no comparison
        self.assertIn("litert-lm: not measured on Linux; left out", output)
        self.assertIn("at least two runtime files are needed for a comparison, and test/toy has fewer with these bits", error)

    RIGHT = ("The capital of France is Paris.", "42", "Tuesday", "H2O")

    def linux_run(self, *args, cached=True, rebuilt=(), quiet=(), others=(), litert=(), llama=(), reply_rates=(), prompt_rates=(), made=(), log=None, replies=("fits",) * 4,
                  thinking={"enable_thinking": False}, answers={}, server_log="", dies={}, context=2048, written=256, tokens=1355, files=(1, 1),
                  answer="A phone can run an on-device AI model to interpret a spoken command without sending any recordings to a cloud "
                         "service. It can sort the pictures of a holiday by the place where they were taken, even in a tunnel or on a plane. "
                         "A keyboard proposes the next word while somebody writes, and nobody else reads the letter. A hearing aid turns down "
                         "the noise of a street within a few milliseconds. A camera finds the edge of a document and straightens it. A watch "
                         "notices an uneven heartbeat at night. All of this costs no server, and it goes on working when the network is gone."):
        """compare.py on Linux from the plan to the report, with stand-ins for the engines. Of each start, in the order they run:
        quiet: was the machine quiet before it? others: what other programs took of the engine's cores in its last run, in %.
        Of each start of an engine's own benchmark: litert, llama: how fast it is, against 600 and 60 or 300 and 30 tokens per
        second. reply_rates, prompt_rates: llama.cpp speeds by pass instead. made: the context length each start of llama.cpp makes. log: LiteRT-LM's lines before its runs. replies: to
        the long text, of the four runs. answers: {runtime: its answers to the short questions}. server_log: what llama.cpp
        writes when it starts. dies: {place of a start: how many of its runs the engine finishes before it ends}. context: the
        length both engines have to be asked for. answer: the reply that fits. written: its tokens. tokens: what the model's own
        tokenizer makes of the long text (None: the server cannot count). files: how many LiteRT-LM and llama.cpp have, whose starts
        then share litert and llama -> rc, output, error, (how each start began: (runtime, first look), the pauses)."""
        pins = linux_engines.releases()
        quiet, others, litert, llama, made = map(iter, (quiet, others, litert, llama, made))
        began, clock, self.patience = [], [0.0], []

        def gate(_max_wait, now, cores, first, patience):
            self.assertEqual(cores, 3)
            if not cached and not began and not first:
                return {"loadAverage": [9, 2, 3], "busyCoresBeforeLaunch": 0, "quietHost": True}
            seen = next(quiet, True)
            if not seen:
                self.assertTrue(now)
                print("busy machine, measured at once: its load is 9.0, 7.0 of its 24 processor threads are busy. Quiet is 0.3 at "
                      "most.")
            began.append([None, first])
            self.patience.append(patience)
            others = seen if isinstance(seen, float) else 0.2 if seen else 7.0
            return {"loadAverage": [9, 2, 3], "busyCoresBeforeLaunch": others, "quietHost": bool(seen)}

        class Others:
            """The runs take as long as the engines' speeds say. The other programs are there in the last run."""
            def __init__(this, cpus, pid):
                self.assertEqual((cpus, pid), ("1,3,5", 77))
                this.share, this.count, this.last = next(others, 0.0), 0, clock[0]

            def run(this):
                this.count += 1
                seconds, this.last = clock[0] - this.last, clock[0]
                return dict(runSeconds=seconds, othersCpuPercent=this.share if this.count == 4 else 0.0)

        calls, speed, asked = [], [1], []

        reads_text = files[1] if not tokens or tokens <= 1792 else 0    # the first starts: the long text, which only llama.cpp reads

        def responses(sock, route, payload=None):
            if route == "/v1/chat/completions/input_tokens":  # after the questions, with the words of the measurement itself
                self.assertEqual((began, len(asked) % 4), ([], 0))
                self.assertEqual((payload["messages"][0]["content"], payload.get("chat_template_kwargs")), (linux.PROMPT, thinking))
                if not tokens:
                    raise ValueError(f"{route} HTTP 404: File Not Found")
                return {"input_tokens": tokens, "object": "response.input_tokens"}
            if not began and payload:  # before the first start: the short questions
                question = len(asked) % 4
                self.assertEqual((route, payload["messages"][0]["content"]), ("/v1/chat/completions", linux.answer_check.QUESTIONS[question][0]))
                self.assertEqual((payload["temperature"], payload["chat_template_kwargs"]), (0, {"enable_thinking": False}))
                asked.append(answers.get("llama.cpp", self.RIGHT)[question])
                return {"choices": [{"message": {"content": asked[-1]}, "finish_reason": "length" if len(asked[-1]) > 500 else "stop"}]}
            if route == "/health":
                return {"status": "ok"}
            if route == "/props":
                return {"default_generation_settings": {"n_ctx": next(made, context if len(began) > reads_text else 2048)}}
            if (runs := dies.get(len(began))) is not None and len(calls) % 4 == runs:
                calls[:] = calls[:len(calls) - runs]
                raise linux.http.client.RemoteDisconnected("Remote end closed connection without response")
            i = len(calls) % 4
            calls.append(payload)
            native = route == "/completion"
            if i == 0:
                speed[0] = next(llama, 1) if native else 1
            self.assertFalse(payload["cache_prompt"])
            if native:
                self.assertEqual(len(payload["prompt"]), 1024)
                self.assertTrue(payload["ignore_eos"])
            else:
                self.assertEqual(payload["messages"][0]["content"], linux.PROMPT)
                self.assertEqual(payload.get("chat_template_kwargs"), thinking)
            p, d = (speed[0] * one[i] for one in ((1, 300, 312, 300), (1, 30, 31.2, 30)))
            if native and prompt_rates:
                p = prompt_rates[i]
            if native and reply_rates:
                d = reply_rates[i]
            read, wrote = (1024, 256) if native else (tokens or 1355, written)
            clock[0] += read / p + wrote / d
            return {"choices": [{"message": {"content": {"fits": answer}.get(replies[i], replies[i])}}],
                    "timings": {"prompt_n": read, "predicted_n": wrote, "prompt_per_second": p, "predicted_per_second": d,
                                "cache_n": 0}}

        def launch(cmd, **kwargs):
            engine = MagicMock(pid=77)
            engine.poll.return_value = None
            engine.wait.return_value = 0
            self.assertEqual(cmd[:3], ["taskset", "-c", "1,3,5"])
            runtime = "litert-lm" if {str(linux.INSTRUMENT), str(linux.ASKS)} & set(cmd) else "llama.cpp"
            text = runtime == "llama.cpp" and 1 <= len(began) <= reads_text
            self.assertEqual(cmd[cmd.index("--context" if runtime == "litert-lm" else "-c", 3) + 1], str(2048 if text else context))
            if began:
                began[-1][0] = runtime
            if len(began) in dies:
                engine.wait.return_value = len(began) % 2
            if str(linux.ASKS) in cmd:
                self.assertEqual((began, kwargs["env"]["PYTHONPATH"]), ([], "package"))
                texts = [(text, len(text) > 500) for text in answers.get(runtime, self.RIGHT)]
                engine.communicate.return_value = (f"I0000 a line\n{linux.ANSWERS_MARK}{json.dumps(texts)}\n", None)
            elif runtime == "litert-lm":
                engine.stdout = package(cmd, kwargs)
            else:
                kwargs["stdout"].write(server_log)
                kwargs["stdout"].flush()
            return engine

        def package(cmd, kwargs):
            self.assertEqual(cmd[:5], ["taskset", "-c", "1,3,5", sys.executable, str(linux.INSTRUMENT)])
            options = dict(zip(cmd[5::2], cmd[6::2]))
            self.assertTrue(Path(options.pop("--model")).is_file())
            cache = Path(options.pop("--cache-dir")) / "toy.xnnpack_cache"
            self.assertEqual(options, {"--threads": "3", "--context": str(context), "--prefill": "1024", "--decode": "256",
                                       "--runs": "4"})
            self.assertEqual(kwargs["env"]["PYTHONPATH"], "package")
            speed = next(litert, 1)
            rows = [{"last_prefill_token_count": 1024, "last_prefill_tokens_per_second": p * speed,
                     "last_decode_token_count": 256, "last_decode_tokens_per_second": d * speed,
                     "time_to_first_token_in_second": (1024 / p + 1 / d) / speed}
                    for p, d in ((2, 2), (600, 60), (624, 62.4), (600, 60))]

            def lines():
                if len(began) in rebuilt:
                    yield f"XNNPack weight cache build for '{cache}' started.\n"
                if cache.exists():
                    yield f"XNNPack weight cache loaded from '{cache}'\n"
                else:
                    cache.write_bytes(b"weights")
                    yield f"XNNPack weight cache build for '{cache}'\n"
                yield from log or [
                    "INFO: [magic_number_utils.cc:124]   config[0]: magic_number=32771, target_number=2048, signature_prefix=null\n",
                    "VERBOSE: Replacing 90 out of 100 node(s) with delegate (YNNPackDelegate) node, yielding 9 partitions for subgraph 2 "
                    "(decode).\n",
                    "VERBOSE: Replacing 7 out of 19 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 8 partitions for "
                    "subgraph 2 (decode).\n"]
                opened = clock[0]
                for row in rows[:dies.get(len(began), 4)]:
                    if self.first_token:   # 2 ms after its prompt, by the engine's own counter
                        row.update(init_time_in_second=1.0, after_open_in_second=clock[0] - opened,
                                   init_to_first_token_time_in_second=1.002 + clock[0] - opened + 1024 / row["last_prefill_tokens_per_second"])
                    clock[0] += 1024 / row["last_prefill_tokens_per_second"] + 256 / row["last_decode_tokens_per_second"]
                    yield linux.RUN_MARK + json.dumps(row) + "\n"

            class Output:
                """A pipe with these lines."""
                close, __iter__ = staticmethod(lambda: None), staticmethod(lines)
            return Output()

        def install(runtime, asset, directory):
            self.assertEqual(asset, pins[runtime])
            return Path({"llama.cpp": "llama-server", "litert-lm": "package"}[runtime]), asset["tag"]

        def step(screen, name, command, _cwd):
            """The runner of the printed command, in this process."""
            root = self.private_campaign()
            words = command[3:]
            self.assertEqual((name, command[2], words), ("run", str(Path(linux.__file__).resolve()), [
                str(root / "plans/compare.cells"), "--campaign", root.name, *(["--now"] if "--now" in args else [])]))
            self.assertEqual(len(linux.read_cells(Path(words[0]))), files[0] + 2 * files[1])
            self.assertTrue((root / "plans/models").is_dir())
            with contextlib.redirect_stdout(io.StringIO()) as printed, contextlib.redirect_stderr(printed):  # as compare.log has it
                code = linux.main(words)
            self.assertFalse((root / "plans/models").exists())
            for line in printed.getvalue().splitlines(True):
                screen.write(line.encode())
            return code

        def missing(directory, model):
            if not cached:
                return True
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "toy.xnnpack_cache").write_bytes(b"weights")
            return False

        with patch.object(linux.cpu_weights, "missing", side_effect=missing), \
                patch.object(compare, "queue_command", side_effect=AssertionError), \
                patch.object(compare_screen.Screen, "step", step), \
                patch.object(linux_engines, "install", side_effect=install), \
                patch.object(linux, "request", side_effect=responses), \
                patch.object(linux, "Others", Others), \
                patch.object(linux, "gate", side_effect=gate), \
                patch.object(linux.time, "sleep") as pause, \
                patch.object(linux, "Popen", side_effect=launch):
            rc, output, error = self.cli(*args)
        return rc, output, error, (began, [call.args[0] for call in pause.call_args_list])

    def test_linux_cache_start_is_outside_the_rounds(self):
        self.on_linux()
        rc, output, error, (began, _) = self.linux_run("test/toy", cached=False)
        self.assertEqual((rc, error), (0, ""), output)
        self.assertIn(linux.cpu_weights.NOTE, output)
        self.assertEqual(len(began), 7)
        records = [r for _, r, _ in run_mac_matrix.campaign_records(self.private_record_dir()) if r["runtime"] == "litert-lm"]
        self.assertEqual(len(records), 16)
        self.assertEqual([r["conditions"]["engineCache"]["xnnpackWeightCache"] for r in records], ["built"] * 4 + ["loaded"] * 12)
        self.assertEqual([r["metrics"]["firstEver"] for r in records], [True] * 4 + [False] * 12)

    def test_linux_rebuild_in_a_counted_turn_and_its_repeat(self):
        self.on_linux()
        rc, output, error, _ = self.linux_run("test/toy", rebuilt=(5, 9))
        self.assertEqual((rc, error), (2, ""), output)
        self.assertIn("Not counted because the engine wrote or changed the CPU weight cache.", output)
        self.assertIn("2 of the 3 starts count", output)
        self.assertNotIn("times as fast", output)
        rejected = list(self.private_record_dir().glob("*.jsonl.rejected"))
        self.assertEqual(len(rejected), 2)
        for path in rejected:
            runs = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual(len(runs), 4)
            self.assertTrue(all(r["metrics"]["firstEver"] for r in runs))

    def test_linux_cpu_private_capture_and_report(self):
        pins = linux_engines.releases()
        self.on_linux()
        rc, output, error, (began, pauses) = self.linux_run("test/toy", replies=("", "fits", "fits", "fits"))
        self.assertEqual((rc, error), (0, ""))
        self.assertTrue(self.path.is_file())
        # The long text once, then the benchmark in turns: A B, B A, A B. The load of the last minute is read once.
        self.assertEqual(began, [["llama.cpp", True], *([name, False] for name in (
            "litert-lm", "llama.cpp", "llama.cpp", "litert-lm", "litert-lm", "llama.cpp"))])
        # The same rest before every start: a minute with a heavy file. gate() looks for the last ten seconds of it.
        self.assertEqual(pauses, [50] * 6)
        # The long text runs once and gives no order, so it waits for no more than a quiet computer.
        self.assertEqual(self.patience, [0, 300, 30, 30, 30, 30, 30])
        # A second run of the same campaign is refused.
        root = self.private_campaign()
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(linux.main([str(root / "plans/compare.cells"), "--campaign", root.name]), 2)
        directory = self.private_record_dir()
        self.assert_plain(output)
        self.assertIn("\nChecking 2 model files (2100 MB).\n7 measurements. ", output)
        self.assertIn("7 measurements. For its own benchmark each engine starts 3 times, and the engines take turns.\nEach measurement "
                      "runs its file 4 times. The first run is a warm-up and does not count.\n", output)
        self.assertIn("Before the first one, each engine answers four short questions. A file that cannot answer them is not measured.\n",
                      output)
        self.assertIn("\nFirst   LiteRT-LM answers four short questions\n        4 of 4 are right.\nFirst   llama.cpp answers four short "
                      "questions\n        4 of 4 are right.\n1 of 7  ", output)
        self.assertIn("1 of 7  llama.cpp reads a long text and writes an answer\n        Reads 300 and writes 30 tokens per second.\n"
                      "2 of 7  LiteRT-LM runs its own benchmark: 1,024 tokens in, 256 out\n        Reads 600 and writes 60 tokens per "
                      "second.\n3 of 7  llama.cpp runs its own benchmark: 1,024 tokens in, 256 out\n        Reads 300 and writes 30 "
                      "tokens per second.\n4 of 7  llama.cpp ", output)
        self.assertIn("All checks passed: ", output)
        self.assertIn("Within one table, the speeds can be compared with each other.\n", output)
        self.screen_checks = "\n" + output[output.index("All checks passed: "):output.index("\ntest/toy w8 | ")]
        self.assertTrue(output.endswith(f"Everything the programs printed is in {directory / 'compare.log'}\nAll checks passed. " + self.TWICE), output)
        log = (directory / "compare.log").read_text()
        self.assertIn("run_linux_cpu.py", log)
        # Only the list's lines: a path in the lines around them can name any engine.
        cells = [line for line in log.split("Cells")[1].splitlines() if line.startswith("linux-cpu ")]
        self.assertTrue(cells)
        self.assertNotIn("mlx-swift", "\n".join(cells))
        self.assertFalse((directory / "text_screen.json").exists())
        records = [r for _, r, _ in run_mac_matrix.campaign_records(directory)]
        self.assertEqual(len(records), 28)
        for runtime, task, starts in (("litert-lm", linux.NATIVE, 3), ("llama.cpp", linux.NATIVE, 3), ("llama.cpp", linux.TEXT, 1)):
            runs = [r for r in records if (r["runtime"], r["task"]) == (runtime, task)]
            self.assertEqual([r["metrics"]["coldRun"] for r in runs], [True, False, False, False] * starts)
            self.assertEqual({r["conditions"]["start"] for r in runs}, set(range(1, starts + 1)))
        self.assertEqual(len(run_mac_matrix.captured_hashes(directory)), 28)
        for record in records:
            self.assertEqual(record["schemaVersion"], 1)
            self.assertEqual(record["platform"], "linux")
            self.assertEqual(record["conditions"]["loadAverage"], [9, 2, 3])
            self.assertEqual(record["conditions"]["cpuThreads"], 3)
            self.assertEqual(record["conditions"]["contextTokens"], 2048)
            self.assertEqual(record["conditions"]["othersCpuPercent"], 0)
            self.assertEqual(record["engineVersion"], pins[record["runtime"]]["tag"])
            self.assertEqual(record["engineArtifact"], "sha256:" + pins[record["runtime"]]["artifact_sha256"])
            self.assertEqual("textCheck" in record["conditions"], record["task"] == linux.TEXT)
        self.assertEqual({r["conditions"]["ynnpackRequested"] for r in records if r["runtime"] == "litert-lm"}, {"default"})
        checks = [r["conditions"]["textCheck"]["status"] for r in records if r["task"] == linux.TEXT]
        self.assertEqual(checks, ["FAIL", "PASS", "PASS", "PASS"])
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual(rc, 0, error)
        self.assertRegex(output, r"\ntest/toy w8 \| linux Example CPU \| native-benchmark-1024x256 \| ctx=2048 \| ")
        # What the screen said of the checks is there again, and the table with both engines comes first.
        checked = self.screen_checks
        self.assertTrue(output.startswith(checked), output)
        self.assertLess(output.index(" | native-benchmark-1024x256 | "), output.index(" | long-context-1024-gen256, llama.cpp only | "))
        self.assertIn("| llama.cpp | 300.00 | — | 4516.67 | 30.00 | — | 1 | 1 fail / 4 checked", output)
        # The median of runs 2 to 4, then of the starts.
        self.assertIn("| llama.cpp | 300.00 | 0.00 | 3413.33 | 30.00 | 0.00 | 3 | unchecked", output)
        self.assertIn("| litert-lm | 600.00 | 0.00 | 1708.67 | 60.00 | 0.00 | 3 | unchecked", output)
        # LiteRT-LM names its first token 1/60 s after the prompt.
        self.assertIn("<br>tokens drawn as the model file asks: engine-default", output)
        self.assertIn(render_leaderboard.DRAW_NOTE + "\nOn the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at reading the prompt.\n"
                      "On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer.\n"
                      "Reading is counted up to the first token of the answer. LiteRT-LM's own prefill speed stops one step before it, so the two "
                      "prefill speeds in the table divided give another ratio.\n", output)
        self.assertFalse((self.repo / "results").exists())
        # What the table cannot show stands under it.
        self.assertTrue(output.removesuffix(f"\nEverything the programs printed is in {directory / 'compare.log'}\nAll checks passed. " + self.TWICE).endswith(
            "\nIn the tables, prefill is reading the prompt and decode is writing the answer.\nWarm: each engine started 3 times for a task, the engines in turns. The number of a start is the median of its runs 2 to "
            "4; the first run never counts. The speeds are the medians of the starts.\n"
            "long-context-1024-gen256 ran in one start: only one engine reads a text on Linux, so there is nobody to take turns with.\n"
            "CPU threads: litert-lm 3, llama.cpp 3.\n"
            "Right answers to four short questions: litert-lm 4, llama.cpp 4.\n"
            "litert-lm: on Linux it runs the benchmark task only, so nothing else of its answers is checked.\n"
            "How the answers to the text prompt start:\n"
            "  llama.cpp: \"A phone can run an on-device AI model to interpret a spoken command without sending any recordings "
            "t...\"\n"
            "Sampler of the benchmark task: litert-lm engine-default, llama.cpp greedy.\n"
            "LiteRT-LM on the CPU keeps its weight cache. The launch that wrote it does not count.\n"
            "LiteRT-LM on the CPU ran YNNPACK and XNNPACK. In the log's count for writing the answer, YNNPACK took 90 of the 100 "
            "operations, XNNPACK 7 of the rest.\n"
            f"Engines: LiteRT-LM {pins['litert-lm']['tag']}, llama.cpp {pins['llama.cpp']['tag']}.\n"), output)
        newer = {**pins, "llama.cpp": {**pins["llama.cpp"], "tag": "b99999"}}
        with patch.object(linux_engines, "releases", return_value=newer):
            self.assertIn(f"llama.cpp {pins['llama.cpp']['tag']}. This checkout expects llama.cpp b99999.\n", self.cli("--report", str(directory))[1])
        # Replies marked for repetition keep the existing order rule.
        path = directory / f"llama.cpp-{linux.TEXT}-1.jsonl"
        runs = [json.loads(line) for line in path.read_text().splitlines()]
        for run in runs:
            run["conditions"]["textCheck"] = {"status": "FAIL", "flags": ["text-repetition-loop"]}
        path.write_text("\n".join(map(json.dumps, runs)) + "\n")
        # llama.cpp's replies all repeat themselves: its numbers stand on both tasks with the words beside them, in no order
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual(rc, 2)
        self.assertIn("llama.cpp: the reply repeats itself.", output.splitlines()[-1])
        self.assertIn("| llama.cpp | 300.00 | — | 4516.67 | 30.00 (the reply repeats itself) | — | 1 | 1 fail / 4 checked", output)      # one was broken
        self.assertIn("| llama.cpp | 300.00 | 0.00 | 3413.33 | 30.00 (the reply repeats itself) | 0.00 | 3 | unchecked", output)      # its benchmark, which prints none
        self.assertIn("\nOn the CPU, no order between LiteRT-LM and llama.cpp: llama.cpp: the reply repeats itself.\n", output)
        self.assertNotIn("times as fast", output)
        for run in runs:
            run["conditions"]["textCheck"] = {"status": "FAIL", "flags": ["text-empty-or-degenerate"]}
        path.write_text("\n".join(map(json.dumps, runs)) + "\n")
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual(rc, 2)
        self.assertIn("| llama.cpp | — | — | — | — | — | 0 | 4 fail / 4 checked", output)
        self.assertIn("| litert-lm | 600.00 | 0.00 | 1708.67 | 60.00 | 0.00 | 3 | unchecked", output)
        self.assertIn("On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer.", output)

    def test_now_on_a_busy_linux_machine_gives_no_result(self):
        """--now runs, and nothing it prints can be taken for a result, on the day and with --report later."""
        self.on_linux()
        mark = "not a result: the machine was busy"
        rc, output, error, (began, _) = self.linux_run("test/toy", "--now", quiet=(True, False), others=(0, 0, 40))
        self.assertEqual((rc, error), (2, ""))
        self.assertEqual(len(began), 7)  # nothing runs once more
        self.assertIn(f"With --now nothing waits. When the machine is busy, the numbers are marked: {mark}.\n", output)
        self.assertIn("2 of 7  LiteRT-LM runs its own benchmark: 1,024 tokens in, 256 out\n"
                      "        The machine is busy: its load is 9.0, 7.0 of its 24 processor threads are busy. Quiet is 0.3 at most. "
                      "Measured all the same (--now).\n"
                      "        Reads 600 and writes 60 tokens per second. Not a result: the machine was busy.\n"
                      "3 of 7  llama.cpp runs its own benchmark: 1,024 tokens in, 256 out\n"
                      "        Reads 300 and writes 30 tokens per second. Not a result: the machine was busy.\n", output)
        self.assertIn("Not all checks passed.\n  The machine was busy during a measurement, so none of the speeds below is a "
                      "result. Close the other programs, then measure again without --now.\n", output)
        directory = self.private_record_dir()
        later = self.assert_read_again(directory, output, 2)
        for text in (output.partition("Not all checks passed.")[2], later):
            self.assert_plain(text)
            self.assertNotRegex(text, r"faster|times as fast|\b\d[\d.,]*x\b|no order")
            lines = [line for line in text.splitlines() if re.match(r"test/toy|\| (litert-lm|llama)|LiteRT-LM / ", line)]
            self.assertEqual(len(lines), 6)  # two titles, three rows, one pair
            for line in lines:
                self.assertIn(mark, line)
        self.assertTrue(output.endswith(f"Everything the programs printed is in {directory / 'compare.log'}\nNot all checks passed. The "
                                        "machine was busy during a measurement, so none of the speeds is a result. Close the other "
                                        "programs, then measure again without --now.\n"), output)
        # The same command on a quiet machine is an ordinary comparison.
        shutil.rmtree(self.private_campaign())
        rc, output, error, _ = self.linux_run("test/toy", "--now")
        self.assertEqual((rc, error), (0, ""))
        self.assertNotIn(mark, output.partition("1 of 7")[2])
        self.assertIn("On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer.\n", output)

    TWICE = ("On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at reading the prompt. "
             "On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer.\n")
    first_token = True  # whether the stand-in package counts the time to each run's first token

    def linux_order(self, *args, code=0, **how):
        """The screen of a Linux comparison with these stand-ins, and its lines on who is faster."""
        rc, output, error, (began, _) = self.linux_run("test/toy", *args, **how)
        self.assertEqual((rc, error), (code, ""), output)
        self.last = output.splitlines()[-1]
        self.assertTrue(self.last.startswith("Not all checks passed. " if code else ("All checks passed. ", "Everything was measured. ")), self.last)
        self.assert_plain(output)
        self.began = [name for name, _ in began]
        shutil.rmtree(self.private_campaign())
        return output, [line for line in output.splitlines() if line.startswith(("On the CPU, ", "No order: ", "LiteRT-LM / "))]

    def two_files(self, runtime, *names, bits=None):
        """Two files of one's own for one engine, and the words that name them. bits: those of the last one, when they are others."""
        paths = [self.work / name for name in names]
        for number, path in enumerate(paths):
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(self.path.read_bytes() + bytes([number]) if runtime == "llama.cpp" else f"LiteRT-LM file {number}".encode())
        read = model_bits.read_model

        def reader(path):
            found = {**self.bits, "format": "litertlm"} if path.endswith(".litertlm") else read(path)
            return {**found, "groups": bits} if bits and Path(path).name == paths[-1].name else found
        p = patch.object(model_bits, "read_model", side_effect=reader)
        p.start()
        self.addCleanup(p.stop)
        return paths, [word for path in paths for word in ("--file", f"{runtime}={path}")]

    def test_two_files_of_one_engine_on_linux(self):
        """Is the new file faster than the old one? Both take turns with the other engine, and each sentence says which file it means."""
        self.on_linux()
        paths, words = self.two_files("litert-lm", "new.litertlm", "old.litertlm")
        # new, old, llama.cpp; llama.cpp, old, new; new, old, llama.cpp
        output, lines = self.linux_order(*words, files=(2, 1), litert=(1.12, 1, 1, 1.12, 1.12, 1))
        self.assertEqual(self.began, ["llama.cpp", "litert-lm", "litert-lm", "llama.cpp", "llama.cpp", "litert-lm", "litert-lm", "litert-lm",
                                      "litert-lm", "llama.cpp"])
        self.assertEqual(lines, [
            "On the CPU, new.litertlm is 1.12 times as fast as old.litertlm at reading the prompt.",
            "On the CPU, new.litertlm is 1.12 times as fast as old.litertlm at writing the answer.",
            "On the CPU, LiteRT-LM with new.litertlm is 2.24 times as fast as llama.cpp at reading the prompt.",
            "On the CPU, LiteRT-LM with new.litertlm is 2.24 times as fast as llama.cpp at writing the answer.",
            "On the CPU, LiteRT-LM with old.litertlm is 2.00 times as fast as llama.cpp at reading the prompt.",
            "On the CPU, LiteRT-LM with old.litertlm is 2.00 times as fast as llama.cpp at writing the answer."])
        self.assertIn("First   LiteRT-LM with new.litertlm answers four short questions\n", output)
        self.assertIn("2 of 10  LiteRT-LM with new.litertlm runs its own benchmark: ", output)
        self.assertIn("\n| litert-lm, new.litertlm | 672.00 | ", output)
        self.assertIn("\n| litert-lm, old.litertlm | 600.00 | ", output)
        self.assertIn("\nRight answers to four short questions: litert-lm, new.litertlm 4, litert-lm, old.litertlm 4, llama.cpp 4.\n", output)
        for path in paths:
            self.assertRegex(output, rf"\n{path.name}: .*, sha256 {hashlib.sha256(path.read_bytes()).hexdigest()}\.\n")
        self.assertIn("10 measurements. For its own benchmark each file starts 3 times, and the files take turns.\n", output)
        self.assertIn("\nWarm: each file started 3 times for a task, the files in turns. ", output)
        self.assertEqual(self.last, "All checks passed. " + " ".join(lines[:2]))      # what was asked, without the other engine

    def test_two_files_that_are_too_near_each_other_on_linux(self):
        """Never "no difference": a small gain can be there and not show."""
        self.on_linux()
        _, words = self.two_files("litert-lm", "new/model.litertlm", "old/model.litertlm")
        output, lines = self.linux_order(*words, files=(2, 1), litert=(1.02, 1, 1, 1.02, 1.02, 1))
        self.assertEqual(lines[0], "On the CPU, no order at reading the prompt: too near each other (new/model.litertlm 611 to 611, "
                                   "old/model.litertlm 599 to 599 tok/s).")
        self.assertTrue(self.last.endswith(" tok/s). A gain of less than 5 % is not told apart from chance here."), self.last)
        self.assertEqual(output.count("told apart from chance"), 2)      # under the table and in the last line, once each
        self.assertNotIn("no difference", output)
        self.assertIn("On the CPU, LiteRT-LM with old/model.litertlm is 2.00 times as fast as llama.cpp at writing the answer.", lines)

    def test_a_gain_that_the_starts_hide_is_not_called_small(self):
        """By the medians the new file is 12 % faster, but one of its starts is among the old file's."""
        self.on_linux()
        _, words = self.two_files("litert-lm", "new.litertlm", "old.litertlm")
        # new, old, llama.cpp; llama.cpp, old, new; new, old, llama.cpp
        _, lines = self.linux_order(*words, files=(2, 1), litert=(1.15, 1.03, 1.0, 1.12, 0.99, 0.98))
        self.assertEqual(lines[1], "On the CPU, no order at writing the answer: too near each other (new.litertlm 59 to 69, old.litertlm 59 to 62 "
                                   "tok/s).")
        self.assertIn("LiteRT-LM with new.litertlm on its own benchmark, reading the prompt and writing the answer, its starts lie 14.3 % apart",
                      self.last)
        self.assertTrue(self.last.endswith(" tok/s). A gain of less than 15 % is not told apart from chance here."), self.last)

    def test_the_place_to_profile_is_in_the_right_file(self):
        """The line under a report is about another engine: of two files of LiteRT-LM it takes the one that is behind, and never sets one
        against the other."""
        self.on_linux()
        names = "new.litertlm", "old.litertlm"
        _, words = self.two_files("litert-lm", *names)
        for new, number in ((0.8, 1), (1.2, 2)):
            with self.subTest(new=new):
                output, _ = self.linux_order(*words, files=(2, 1), litert=(new, 1, 1, new, new, 1), llama=(6, 6, 6))
                self.assertIn(f"\nLiteRT-LM with {names[number - 1]} is furthest behind at reading the prompt in native-benchmark-1024x256: the "
                              "number of llama.cpp is ", output)
                self.assertRegex(output, rf"\n  \./bench profile \S+/litert-lm-{number}-native-benchmark-1024x256-\d\.jsonl --beside llama\.cpp\n")
        output, lines = self.linux_order(*words, files=(2, 1), litert=(0.8, 1, 1, 0.8, 0.8, 1))
        self.assertEqual(lines[1], "On the CPU, old.litertlm is 1.25 times as fast as new.litertlm at writing the answer.")
        self.assertNotIn("bench profile", output)

    def test_how_large_a_gain_has_to_be(self):
        """The largest of 5 %, what the passes of a file lie apart, and what the two medians do."""
        near = {"new": 1, "old": 1}

        def said(*speeds):
            """speeds: (the metric, are the two too near each other, the speed and the spread of the new file, those of the old one)."""
            asked, words = [], {}
            for metric, close, *files in speeds:
                speed, apart = ("prefill", "prefill_spread") if metric == "prefill_tps" else ("warm", "spread")
                asked.append(("On the CPU", "linux", "native", [("litert-lm", {}, {speed: v, apart: s, **more}) for v, s, *rest in files
                                                                for more in (rest or [{}])], metric, tuple(near)))
                words[metric] = f"no order: {compare_starts.NEAR} (1 to 2 tok/s)." if close else "new is 1.20 times as fast as old."
            with patch.object(compare, "faster_line", lambda *one: words[one[4]]):
                return compare.small_gain(asked)
        read, write, chance = "prefill_tps", "decode_tps", "is not told apart from chance"
        for speeds, lines in (
                ([(read, True, (102, 1), (100, 1)), (write, True, (10, 5), (10, 0))], [f"A gain of less than 5 % {chance} here."]),
                ([(read, False, (120, 1), (100, 1)), (write, True, (10, 1), (10, 1))], [f"A gain of less than 5 % {chance} here."]),
                ([(read, True, (102, 1), (100, 8.2)), (write, True, (10, 9), (10, 3))], [f"A gain of less than 9 % {chance} here."]),
                ([(read, True, (107, 4), (100, 4)), (write, True, (100, 4), (107, 4))], [f"A gain of less than 7 % {chance} here."]),
                # one of the two speeds is ranked, or is the steadier one: the sentence says which speed it means
                ([(read, False, (120, 1), (100, 1)), (write, True, (11, 14.3), (10, 5))],
                 [f"On the CPU, a gain of less than 15 % at writing the answer {chance}."]),
                ([(read, True, (100, 1), (100, 1)), (write, True, (11, 14.3), (10, 5))],
                 [f"On the CPU, a gain of less than 5 % at reading the prompt {chance}.",
                  f"On the CPU, a gain of less than 15 % at writing the answer {chance}."]),
                ([(read, True, (100, 1), (100, 1, {"unsteady": "one run was slow"})), (write, True, (10, 1), (10, 1))], []),
                ([(read, False, (120, 1), (100, 1)), (write, False, (12, 1), (10, 1))], [])):
            with self.subTest(speeds=speeds):
                self.assertEqual(said(*speeds), lines)

    def test_two_files_of_llama_cpp_on_linux(self):
        self.on_linux()
        _, words = self.two_files("llama.cpp", "new.gguf", "old.gguf")
        # LiteRT-LM, new, old; old, new, LiteRT-LM; LiteRT-LM, new, old
        output, lines = self.linux_order(*words, files=(1, 2), llama=(1.2, 1, 1, 1.2, 1.2, 1))
        self.assertEqual(lines[:2], ["On the CPU, new.gguf is 1.20 times as fast as old.gguf at reading the prompt.",
                                     "On the CPU, new.gguf is 1.20 times as fast as old.gguf at writing the answer."])
        self.assertIn("On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp with old.gguf at writing the answer.", lines)
        self.assertIn("1 of 11  llama.cpp with new.gguf reads a long text and writes an answer\n", output)
        self.assertIn("\n  llama.cpp, old.gguf: \"A phone can run", output)

    def test_two_files_with_different_bits_on_linux(self):
        """Fewer bits are often what makes a file faster. One of the two has the bits of --set, and the report names those of both."""
        real = render_leaderboard.bits_apart
        self.on_linux()
        for width in ("4", "mixed"):       # the bits of another set, and those of none
            with self.subTest(body=width):
                bits = {name: dict(group, width=width if name == "body" else group["width"]) for name, group in self.bits["groups"].items()}
                paths, words = self.two_files("litert-lm", "eight.litertlm", "fewer.litertlm", bits=bits)
                with patch.object(render_leaderboard, "bits_apart", lambda one, other: real(one, other) or []):  # the toy's own are in no list
                    output, lines = self.linux_order(*words, files=(2, 1), litert=(1, 1.5, 1.5, 1, 1, 1.5))
                self.assertEqual(lines[1], "On the CPU, fewer.litertlm is 1.50 times as fast as eight.litertlm at writing the answer, each with "
                                           "its own bits.")
                self.assertIn(f"The files of eight.litertlm and fewer.litertlm do not store all weights with the same bits: body 8 vs {width}.\n",
                              output)
                self.assertIn(f"\nfewer.litertlm: body {width}, ", output)
                rc, _, error = self.cli("test/toy", "--device", "linux-cpu", *words[2:], "--dry-run")
                self.assertEqual((rc, error.startswith(f"compare: LiteRT-LM: {paths[1]} holds body {width}, ")), (2, True), error)

    def test_an_answer_in_other_words_than_the_question_s_on_linux(self):
        """It is a right answer, so the comparison has its order. The filler text again and tokens in random order share no more words
        with the question: they were checked, so the engine has its numbers, and nobody is called faster."""
        self.on_linux()
        output, order = self.linux_order(answer=OTHER_WORDS, written=224)
        self.assertIn("30.00 (the reply ended after 224 tokens (limit 256)) | — | 1 | 0 fail / 4 checked |", output)
        self.assertEqual(order, ["On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at reading the prompt.",
                                 "On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer."])
        for answer in (" ".join(linux.PROMPT.split()[:39]) + " phone",
                       'ial corn_BYTE ", dough calculation final ambit final beauty server mandest meter sphere card messageairedIp mac phone '
                       "offline pieces DT thumbverter bottom avoid nu cultural corn deputy appoint consum retail"):
            with self.subTest(answer=answer[:30]):
                self.assertEqual(linux.text_check(answer)["flags"], ["text-off-task-screen"])
                output, order = self.linux_order(answer=answer)
                self.assertNotIn("no speed", output)
                self.assertRegex(output, r"\| llama\.cpp \| 300\.00 \| — \| \S+ \| 30\.00 \(the reply uses almost no word of the question\) \| — "
                                         r"\| 1 \| 0 fail / 4 checked \|")
                self.assertRegex(output, r"\| llama\.cpp \| 300\.00 \| 0\.00 \| \S+ \| 30\.00 \(the reply uses almost no word of the question\) "
                                         r"\| 0\.00 \| 3 \| unchecked \|")
                self.assertEqual(order, ["On the CPU, no order between LiteRT-LM and llama.cpp: llama.cpp: the reply uses almost no word of the "
                                         "question."])
                self.assertTrue(output.endswith("/compare.log\nEverything was measured. llama.cpp: the reply uses almost no word of the question"
                                                ". Its speeds are as measured but are not ranked.\n"), output)

    def test_a_broken_reply_on_linux_ends_with_2(self):
        """As on the Mac."""
        self.on_linux()
        for flags in ((), ("--verbose",)):
            with self.subTest(flags):
                rc, output, error, _ = self.linux_run("test/toy", *flags, replies=(LOOP,) * 4)
                self.assertEqual((rc, error), (2, ""))
                self.assertIn("Not all checks passed.\n  llama.cpp: the reply repeats itself. Its speeds are as measured "
                              "but are not ranked.\n", output)
                self.assertRegex(output, r"\| llama\.cpp \| 300\.00 \| — \| \S+ \| 30\.00 \(the reply repeats itself\) \| — \| 1 \|")
                self.assertTrue(output.endswith("/compare.log\nNot all checks passed. llama.cpp: the reply repeats itself. "
                                                "Its speeds are as measured but are not ranked.\n"), output)
                self.assert_read_again(self.private_campaign(), output, 2)
                shutil.rmtree(self.private_campaign())
        self.linux_order("--quick", code=0)  # one start each: nobody is called faster, and nothing is wrong

    def test_linux_reads_the_order_from_the_first_run_of_each_start(self):
        self.on_linux()
        code, text, error, _ = self.linux_run("test/toy")
        self.assertEqual((code, error), (0, ""))
        self.assertIn("LiteRT-LM is 2.00 times as fast", text)
        directory = self.private_record_dir()
        for path in directory.glob(f"llama.cpp-{linux.NATIVE}-*.jsonl"):
            runs = [json.loads(line) for line in path.read_text().splitlines()]
            for run in runs:
                run["timestamp"] = "2099" + run["timestamp"][4:]
            path.write_text("\n".join(map(json.dumps, runs)) + "\n")
        code, text, error = self.cli("--report", str(directory))
        self.assertEqual((code, error), (0, ""))
        self.assertIn("the starts that count did not take turns", text)
        self.assertNotIn("the engines in turns", text)
        self.assertNotIn("times as fast", text)

    def test_who_is_faster_on_linux(self):
        """Three starts of each, in turns: apart in every start and by more than 5 %, or nobody is called faster."""
        self.on_linux()
        same = dict(llama=(2, 2, 2))  # 600 and 60 for both
        comparable = "Within one table, the speeds can be compared with each other.\n"
        output, lines = self.linux_order(**same)
        self.assertIn(comparable, output)
        self.assertEqual(lines, ["On the CPU, the two are about the same at reading the prompt, within 5 %: LiteRT-LM 599 to 599, llama.cpp 600 to 600 tok/s.",
                                 "On the CPU, the two are about the same at writing the answer, within 5 %: LiteRT-LM 60 to 60, llama.cpp 60 to 60 tok/s."])
        # An older package does not count the time to the first token, and LiteRT-LM's own prompt speed stops before it.
        with patch.object(self, "first_token", False):
            output, lines = self.linux_order()
            self.assertTrue(lines[0].startswith("On the CPU, no order at reading the prompt: LiteRT-LM's first output token was not timed, and nothing on "
                                                "record says how long it took: its prompt speed is an estimate, 600.0 tok/s or less; "), lines[0])
            self.assertNotIn(comparable, output)
        # The rule is the leaderboard's own (render_leaderboard.order), the same as on a Mac and a phone.
        with patch.object(render_leaderboard, "order", return_value=None) as rule, \
                patch.object(render_leaderboard, "order_words", return_value="no order: the rule says so"):
            self.assertEqual(self.linux_order()[1], [f"On the CPU, no order at {doing}: the rule says so." for doing in
                                                     ("reading the prompt", "writing the answer")])
        self.assertEqual({call.args[:2] for call in rule.call_args_list}, {("linux", linux.NATIVE)})
        # Starts far apart make a rough speed: how many times as fast an engine is, is said as a range.
        no = "On the CPU, no order at writing the answer: "
        apart_runs, overlap = f"{no}{render_leaderboard.SCATTER}.", f"{no}the runs of the two overlap: 60.0 to 60.0 against 36.0 to 60.0 tok/s."
        for llama, apart, order in (
                ((2, 1.2, 2), "40.0", apart_runs), ((2, 1.2, 1.4), "57.1", overlap),
                ((1, 0.6, 0.7), "57.1", "On the CPU, LiteRT-LM is 2.00 to 3.33 times as fast as llama.cpp at writing the answer."),
                ((8.4, 4.8, 6), "60.0", "On the CPU, llama.cpp is 2.40 to 4.20 times as fast as LiteRT-LM at writing the answer.")):
            output, lines = self.linux_order(llama=llama)
            self.assertEqual(lines[1], order)
            self.assertTrue(output.endswith(
                "\nEverything was measured. These speeds are rough: llama.cpp on its own benchmark, reading the prompt and writing the answer, "
                f"its starts lie {apart} % apart; run it again when the computer is quiet. {' '.join(lines)}\n"), output)
            self.assertNotIn("ll checks passed", output)
            self.assertEqual(output.count(" (rough) | "), 2)
        # Other bits in the two files: the number is the file's too.
        with patch.object(render_leaderboard, "bits_apart", return_value=["body 4 against 8"]):
            self.assertEqual(self.linux_order()[1][1], "On the CPU, LiteRT-LM gives 2.00 times the tok/s of llama.cpp at writing the answer, "
                                                       "with each runtime's own file.")
        self.assertEqual(self.linux_order(llama=(1.8, 1.8, 1.8))[1][1],
                         "On the CPU, LiteRT-LM is 1.11 times as fast as llama.cpp at writing the answer.")
        # Other programs beside one start of the faster engine, and of the slower one: every speed counts, and the order is the leaderboard's.
        for quiet, said in (([True, 0.6], "On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer; other programs ran beside "
                                          "LiteRT-LM; it was faster all the same."),
                            ([True, True, 0.6], "On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer; other programs ran beside 1 of the 3 "
                                                "launches of llama.cpp, and the order holds whatever they would have shown alone."),
                            ([True, True, 0.6, 0.6], "On the CPU, no order at writing the answer: other programs ran beside a launch (0.6 cores, seen just before it).")):
            output, lines = self.linux_order(quiet=quiet)
            self.assertIn("| llama.cpp | 300.00 | 0.00 | 3413.33 | 30.00 | 0.00 | 3 |", output)
            self.assertEqual(lines[1], said)
            self.assertIs(comparable in output, "no order" not in said)
        # llama.cpp says that it is faster than it is, and its requests take their true time. Up to a tenth is the engine's own way to count: a
        # wide estimate. More is no result (render_leaderboard._second_clock).
        for field, times, code, said in (
                ("promptTokensPerSecond", 1.06, 0, "^On the CPU, no order at reading the prompt: .*llama\\.cpp's request took longer than its own times .*, between 59"),
                ("promptTokensPerSecond", 1.35, 2, "^On the CPU, no order at reading the prompt: the speeds of one side do not fit the time its runs took"),
                ("decodeTokensPerSecond", 1.3, 2, "^On the CPU, no order at writing the answer: the speeds of one side do not fit the time its runs took")):
            def wrong(task, response, real=linux.llama_result, field=field, times=times):
                metrics, *rest = real(task, response)
                return dict(metrics, **{field: times * metrics[field]}), *rest
            with patch.object(linux, "llama_result", wrong):
                output, lines = self.linux_order(llama=(2, 2, 2), code=code)
            self.assertRegex(next(line for line in lines if ("reading" in line) == (field[0] == "p")), said)
            self.assertEqual("does not fit the time its runs took, so it is not a result." in output.splitlines()[-1], code == 2, output)
        # One start each: numbers, and nobody is faster.
        output, lines = self.linux_order("--quick")
        self.assertEqual(self.began, ["llama.cpp", "litert-lm", "llama.cpp"])
        self.assertEqual(lines, ["LiteRT-LM / llama.cpp: 2.00x up to the first token, decode 2.00x",
                                 "No order: too few starts. Each engine has 1, and an order needs 3 of each that count: 2 more of each. Without --quick each engine starts 3 times."])
        beforehand = ("\nNo faster engine will be named for this: each engine starts once for a task, and one start does not show who is "
                      "faster. Without --quick each engine starts 3 times.\n")
        self.assertLess(output.index(beforehand), output.index("\n3 measurements. Each engine starts once for a task.\n"))
        self.assertIn("All checks passed: every run finished, and every answer that was checked passed the text check.\n", output)
        self.assertIn("\nWarm: the number of a start is the median of its runs 2 to 4; the first run never counts.\n", output)
        self.assertNotIn("times as fast", output)
        # What takes the order from three starts takes the ratio from one, and three would not bring it back.
        for how, why in ((dict(answer="The phone keeps the recording. " * 40), "llama.cpp: the reply repeats itself"),
                         (dict(made=(2048, 1280)), "their context lengths are 2048 (litert-lm), 1280 (llama.cpp)")):
            with self.subTest(why=why):
                self.assertEqual(self.linux_order("--quick", code=2 * ("repeats" in why), **how)[1], [f"On the CPU, no order between LiteRT-LM and llama.cpp: {why}."])
        rc, output, _ = self.cli("test/toy", "--quick", "--dry-run")
        self.assertIn(beforehand, output)
        self.assertTrue(output.endswith("Nothing was measured. To measure: ./bench compare test/toy --set w8 --quick\n"), output)
        rc, _, error = self.cli("test/toy", "--quick", "--device", "m4max", "--dry-run")
        self.assertEqual((rc, error), (0, ""))

    def test_linux_reports_a_steady_fall_in_each_start(self):
        self.on_linux()
        for rate in (60, 30):
            speeds = [rate * factor for factor in (1, .94, .92, .90)]
            _, lines = self.linux_order(reply_rates=speeds, prompt_rates=[10 * v for v in speeds])
            self.assertEqual(len(lines), 2)
            for line in lines:
                if rate == 60:
                    self.assertIn("no order", line)
                else:
                    self.assertIn("LiteRT-LM is", line)
                    self.assertIn("llama.cpp slowed down during its runs, and the order holds for its fastest and its last pass too", line)
        _, lines = self.linux_order(reply_rates=(32, 39, 38, 37))
        self.assertIn("llama.cpp slowed down during its runs", lines[1])
        self.assertNotIn("slowed down", lines[0])

    def test_the_clock_and_the_passes_of_a_linux_comparison(self):
        self.on_linux()
        _, lines = self.linux_order(llama=(2,) * 3, reply_rates=(60, 56.4, 55.2, 54))
        self.assertIn("no order at writing the answer: one side slowed down during its runs: a counted pass is 10 % slower than an earlier pass", lines[1])

        real = linux.llama_result

        def overstates(task, response):
            metrics, reply = real(task, response)
            if task == linux.NATIVE:
                metrics["decodeTokensPerSecond"] *= 1.11
            return metrics, reply

        with patch.object(linux, "llama_result", overstates):
            _, lines = self.linux_order(llama=(2,) * 3, code=2)    # too much time even for the old check on the shorter prompt
        self.assertIn("the speeds of one side do not fit", lines[0])
        self.assertIn("no order at writing the answer: the faster side leaves 0.423 s", lines[1])

    def test_an_engine_that_still_climbs_on_linux(self):
        """Its last run is as fast as the other engine, so the middle one of its runs is not its speed."""
        self.on_linux()
        _, lines = self.linux_order(reply_rates=(30, 30, 50, 60))
        self.assertEqual(lines, ["On the CPU, no order between LiteRT-LM and llama.cpp: llama.cpp still gets faster from run to run at "
                                 "writing the answer, in each of its starts."])

    def test_an_engine_that_climbs_on_linux_and_stays_behind(self):
        """Its last runs say the same as its numbers: the order stands."""
        self.on_linux()
        _, lines = self.linux_order(reply_rates=(30, 30, 34, 40))
        self.assertIn("On the CPU, LiteRT-LM is 1.76 times as fast as llama.cpp at writing the answer.", lines)

    # A thought that the token limit cuts: every sentence says something new, so it is no loop.
    NO_END = """Paris, the question seems to want, but let me look at it from the beginning. France is a country in the west of Europe. Its north
coast faces England across a narrow sea, the south lies on warmer water, and between them are farms, hills and a few very large towns.
A capital is where a government sits, so parliament, ministries and the president's office should all be found there. Lyon had the silk
trade and a great fair, Marseille owns the oldest harbour, Bordeaux was known for wine long before any railway came, and Toulouse builds
aircraft today. None of those ever held the court for long. Kings lived at Versailles for about a century, which is only a short ride
from the river where an older palace stands. Later, during one war, ministers moved to Tours, and a second time to Vichy, yet each stay
ended when the fighting did. That leaves one name, which also has two opera houses, six stations, and an iron tower somebody meant to
pull down after twenty years. Before answering, I should check whether the word could mean money or a big letter, because both readings
exist in English, and"""

    def test_a_file_that_answers_wrongly_on_linux(self):
        """Its speed says nothing, however high: nothing is measured, and nobody is called faster."""
        self.on_linux()
        nonsense, question = tuple(f"Lorem ipsum phone dolor{end}" for end in (".", " sit.", " amet.", " elit.")), linux.answer_check.QUESTIONS[0][0]
        for runtime, name, texts, said in (
                ("litert-lm", "LiteRT-LM", nonsense, 'wrong: "Lorem ipsum phone dolor."'),
                ("llama.cpp", "llama.cpp", nonsense, 'wrong: "Lorem ipsum phone dolor."'),
                ("litert-lm", "LiteRT-LM", ("", *self.RIGHT[1:]), 'wrong: ""'),
                ("llama.cpp", "llama.cpp", (self.NO_END, *self.RIGHT[1:]),
                 "cut: it had not ended after 1,024 tokens,")):
            with self.subTest(runtime=runtime, said=said):
                rc, output, error, (began, _) = self.linux_run("test/toy", litert=(9, 9, 9), answers={runtime: texts})
                self.assertEqual((rc, began), (2, []))
                self.assertIn(f"compare: No comparison, and nothing was measured. {name} with test/toy", error)
                self.assertIn(f"the answer was {said}", error)
                self.assertIn(f'to "{question}"\nThe speed of a file that does not answer as it should says nothing. Choose another file for '
                              "this engine with --file, or other bits with --set.\nThe whole log: ", error)
                self.assert_plain(output + error)
                self.assertNotRegex(output + error, r"faster|times as fast|open an issue|1 of 7")
                shutil.rmtree(self.private_campaign())
        # The same answer to each of them: the question was not in what the model read.
        same = "I'm sorry for not being able to assist you. Could you please provide more details or clarify your request?"
        rc, output, error, (began, _) = self.linux_run("test/toy", litert=(9, 9, 9), answers={"litert-lm": (same,) * 4})
        self.assertEqual((rc, began), (2, []))
        short = '"I\'m sorry for not being able to assist you. Could you please..."'
        self.assertIn(f"        0 of 4 are right. All 4 are the same: {short}\n", output)
        self.assertIn("compare: No comparison, and nothing was measured. LiteRT-LM with test/toy-litert/toy.litertlm: all 4 answers are the same: "
                      f"{short} The question did not reach the model. Check the chat template in the file.\nThe speed of a file ", error)
        self.assertNotIn("the answer was wrong", error)
        self.assert_plain(output + error)
        shutil.rmtree(self.private_campaign())
        # A small model can miss one of the four.
        output, lines = self.linux_order(answers={"litert-lm": ("Paris", "36", "Tuesday", "H2O")})
        self.assertIn('        3 of 4 are right. Wrong: "36" to "What is 12 plus 30? Answer with the number only."\n', output)
        self.assertIn('\nWrong answer: litert-lm said "36" to "What is 12 plus 30? Answer with the number only." A small model can miss one, '
                      "so the row keeps its speed.\n", output)
        self.assertEqual(len(lines), 2)
        # A thought that goes round in circles and ends takes nothing from a right answer after it.
        output, lines = self.linux_order(answers={"litert-lm": ("Wait, no. " * 40 + "</think>Paris.", *self.RIGHT[1:])})
        self.assertNotIn("Wrong answer", output)
        self.assertEqual(len(lines), 2)
        # The report judges the kept answers again, and needs them.
        self.linux_run("test/toy")
        directory = self.private_record_dir()
        kept = directory / "litert-lm.answers.json"
        kept.write_text(kept.read_text().replace("The capital of France is Paris.", "").replace('"42"', '"41"').replace("Tuesday", "Friday"))
        _, output, _ = self.cli("--report", str(directory))
        self.assertIn('On the CPU, no order between LiteRT-LM and llama.cpp: LiteRT-LM: the answer was wrong: "" to "What is the capital',
                      output)
        kept.unlink()
        _, output, _ = self.cli("--report", str(directory))
        self.assertIn("\nOn the CPU, no order between LiteRT-LM and llama.cpp: LiteRT-LM was not asked the four short questions.\n", output)

    def test_a_long_text_that_leaves_no_room_for_the_reply(self):
        """Only that row is left out, before anything is measured: the comparison ends with its order, and nobody is told to try again."""
        self.on_linux()
        why = "his model's tokenizer makes 1,883 tokens of it, and only 1,792 leave room for the reply."
        rc, output, error, (began, _) = self.linux_run("test/toy", tokens=1883)
        self.assertEqual((rc, error), (2, ""))
        self.assertEqual([runtime for runtime, _ in began], ["litert-lm", "llama.cpp", "llama.cpp", "litert-lm", "litert-lm", "llama.cpp"])
        self.assertEqual((began[0][1], self.patience), (True, [300, *[30] * 5]))
        self.assertIn(f"\nLeft out  llama.cpp reads a long text and writes an answer\n        T{why} The other 6 measurements run.\n"
                      "1 of 6  LiteRT-LM runs its own benchmark", output)
        self.assertNotIn("of 7  ", output)
        self.assertIn(f"\nNot all checks passed.\n  llama.cpp has no speed on the long text below: t{why}\n", output)
        self.assertIn("\nOn the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer.\n", output)
        self.assertEqual(output.splitlines()[-1], f"Not all checks passed. llama.cpp has no speed on the long text: t{why}")
        self.assertNotRegex(output, r"[Rr]un the command again|open an issue|ran in one start|long-context-1024-gen256 \||no number")
        self.assertIn("\nllama.cpp: it did not get the long text, so nothing else of its answers is checked.\n", output)
        self.assert_plain(output)
        directory = self.private_record_dir()
        self.assertEqual(json.loads((directory / "llama.cpp.answers.json").read_text())["textTokens"], 1883)
        again, later, _ = self.cli("--report", str(directory))
        self.assertEqual((again, later.splitlines()[-1]), (2, output.splitlines()[-1]))
        # The last length that fits is measured, and so is a text that this server cannot count.
        for tokens in (1792, None):
            shutil.rmtree(self.private_campaign())
            rc, output, _, (began, _) = self.linux_run("test/toy", tokens=tokens)
            self.assertEqual((rc, len(began)), (0, 7))
            self.assertNotIn("Left out", output)

    def test_a_llama_server_on_a_gpu_is_no_cpu_measurement(self):
        self.on_linux()
        rc, output, error, _ = self.linux_run("test/toy", server_log="load_tensors: offloaded 29/29 layers to GPU (Vulkan0)\n")
        self.assertEqual(rc, 2)
        self.assertIn("llama.cpp did not run on the CPU alone: offloaded 29/29 layers to GPU (Vulkan0)", error)
        shutil.rmtree(self.private_campaign())
        self.linux_order(server_log="load_tensors: offloaded 0/29 layers to GPU\n")

    def test_a_short_answer_to_the_long_text(self):
        self.on_linux()
        real = linux.llama_result

        def ends(task, response):
            metrics, reply = real(task, response)
            if task == linux.TEXT:  # in the same time as 256 tokens
                metrics.update(generatedTokenCount=tokens, decodeTokensPerSecond=metrics["decodeTokensPerSecond"] * tokens / 256)
            return metrics, reply

        for tokens in (100, 32, 31, 14):
            with self.subTest(tokens=tokens), patch.object(linux, "llama_result", ends):
                output, lines = self.linux_order()
                self.assertIn(f"\nllama.cpp ended that answer after {tokens} tokens. The task asks for more than fits into 256.\n", output)
                if tokens < 32:
                    self.assertEqual(lines, ["On the CPU, no order between LiteRT-LM and llama.cpp: a reply of llama.cpp is only "
                                             f"{tokens} tokens long."])
                else:
                    self.assertEqual(lines[1], "On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer.")

    def test_a_long_text_whose_answer_stops_in_the_middle(self):
        """Fewer tokens than allowed and no end of a sentence: the engine has to say itself that the model ended there."""
        self.on_linux()
        real, reply = linux.llama_result, "The phone answers without a network, and it keeps the text private. " * 2 + "It also works on"
        seen, taken = [], linux.capture

        def ends(task, response):
            metrics, text = real(task, response)
            if task != linux.TEXT:
                return metrics, text
            metrics.update(generatedTokenCount=40, decodeTokensPerSecond=metrics["decodeTokensPerSecond"] * 40 / 256)
            return {**{k: v for k, v in metrics.items() if k != "stopReason"}, **({"stopReason": stop} if stop else {})}, reply

        def keeps(*args, **kwargs):
            seen.extend(records := taken(*args, **kwargs))
            return records

        for stop, cut in (("stop", False), ("length", True), (None, True)):
            with self.subTest(stop=stop), patch.object(linux, "llama_result", ends), patch.object(linux, "capture", keeps):
                output, _ = self.linux_order()
                self.assertEqual("\nllama.cpp's answer to that text is not whole: the reply stops in the middle ('text private. It also "
                                 "works on') after 40 tokens of 256 tokens allowed.\n" in output, cut, output[-1500:])
                self.assertEqual("\nllama.cpp ended that answer after 40 tokens. " in output, not cut)
        self.assertEqual({(r["conditions"]["maxOutputTokens"], r["conditions"]["outputTokenBudget"]) for r in seen}, {(256, 256)})

    def test_a_long_text_answered_with_garbled_words(self):
        """The benchmark keeps its order when the separate long text fails."""
        self.on_linux()
        with patch.object(linux, "text_check", lambda _text, real=linux.text_check: real(
                "The phone of of cloud the was battery seven green to into local an ran quickly beside memory chair about offline")):
            output, lines = self.linux_order(code=2)
        self.assertEqual(" ".join(lines[:2]) + "\n", self.TWICE)
        self.assertEqual(lines[2:], ["No order: a reply failed the text check."])
        self.assertIn("\n        No speed: 4 of 4 answers failed the text check. The report shows how the answer starts.\n", output)
        self.assertIn("toy.gguf gave a broken reply on the long text. Its speed there is not a result.", output)

    def test_a_long_text_answered_in_another_language(self):
        """Such an answer names nothing that the English question asks for: the speed stands, and no engine is called faster."""
        self.on_linux()
        with patch.object(linux, "llama_result", lambda task, response, real=linux.llama_result: (
                real(task, response)[0], real(task, response)[1] and "Die KI auf dem Handy sortiert Fotos und filtert Lärm im Anruf.")):
            output, lines = self.linux_order(code=2)
        self.assertEqual(lines, ["On the CPU, no order between LiteRT-LM and llama.cpp: llama.cpp: the reply never mentions what was asked."])
        self.assertIn("| 30.00 (the reply never mentions what was asked) |", output)

    def test_a_long_input_without_a_sound_answer_has_no_order(self):
        """long-context-rule, as in the leaderboard: the reply can be of this set of runs or of a stored one."""
        def row(arm, task, **more):
            return dict(dict.fromkeys(compare.build_summary.DEVICE_FIELDS), platform="mac", device="Mac16,9", runtime=arm, model_id="org/m", model_file="m",
                        context_tokens=8192, engine_version="v1", campaign="results/raw/x", timestamp="2026-12-24T01:00:00Z", cold_run=False, task=task, **more)
        long, reply = "native-benchmark-7168x256", "long-context-8192-gen256"
        rows = [(row(arm, task, decode_tps=9.0), {}) for arm in ("litert-lm", "mlx-swift") for task in (long, "native-benchmark-1024x256")]
        rows.append((row("litert-lm", reply, text_check="PASS"), {}))

        def words(stored=()):
            with patch.object(compare.render_leaderboard, "load", lambda name: [compare.build_summary.as_csv_row(r) for r in stored]):
                told = compare.reply_words(rows)
            return {cell: {w for q in arm["open"].values() for w in q["words"]} for r, _ in rows if "open" in (
                arm := compare.with_replies({}, cell := (r["runtime"], r["model_id"], r["task"]), told))}
        none = {"no answer at this length"}
        self.assertEqual(words(), {("litert-lm", "org/m", long): set(), ("mlx-swift", "org/m", long): none})
        self.assertEqual(words([row("mlx-swift", reply, text_check="PASS")])["mlx-swift", "org/m", long], set())
        self.assertEqual(words([row("mlx-swift", reply, text_check="FAIL:reply-broken")])["mlx-swift", "org/m", long],
                         {"answer failed: the reply was empty or only broken characters, so the model did not run correctly here (1 of 1 runs)"})

    def test_two_short_replies_have_no_order(self):
        """The shared rule, for two engines that both read a text."""
        def side(runtime, tokens):
            return linux.compare_starts.Side(runtime, [dict(gen_tokens=str(n), prompt_tokens="1300") for n in tokens], "", {}, True,
                                       (1, 4, 5) if runtime == "litert-lm" else (2, 3, 6))

        self.assertIsNone(linux.compare_starts.no_order(side("litert-lm", (32, 32, 32)), side("llama.cpp", (32, 33, 32))))
        self.assertEqual(linux.compare_starts.no_order(side("litert-lm", (32, 32, 14)), side("llama.cpp", (32, 32, 32))),
                         "a reply of LiteRT-LM is only 14 tokens long")

    def test_a_program_that_starts_while_an_engine_runs(self):
        """That start does not count. Its round runs once more, with both engines."""
        self.on_linux()
        busy = "The machine was busy while it ran (other programs took 40.0 % of the engine's cores)."
        output, lines = self.linux_order(others=(0, 0, 0, 40), llama=(1, 0.4))
        self.assertEqual(self.began, ["llama.cpp", "litert-lm", "llama.cpp", "llama.cpp", "litert-lm", "litert-lm", "llama.cpp",
                                      "llama.cpp", "litert-lm"])
        self.assertIn("4 of 7  llama.cpp runs its own benchmark: 1,024 tokens in, 256 out\n"
                      "        Reads 120 and writes 12 tokens per second. Not counted: the machine was busy while it ran (other programs "
                      "took 40.0 % of the engine's cores). It runs once more at the end, together with the other engine.\n", output)
        self.assertIn("Once more  llama.cpp runs its own benchmark: 1,024 tokens in, 256 out\n        Reads 300 and writes 30 tokens per "
                      "second.\nOnce more  LiteRT-LM runs ", output)
        self.assertIn(f"\nNot counted: llama.cpp, native-benchmark-1024x256, start 2. {busy} It ran once more.\n", output)
        self.assertIn("| llama.cpp | 300.00 | 0.00 | 3413.33 | 30.00 | 0.00 | 3 |", output)
        self.assertEqual(lines[1], "On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer.")
        # Up to 10 % is quiet, and what happens in the first run is in no number.
        self.linux_order(others=[10] * 7)
        self.assertEqual(len(self.began), 7)
        # Still busy in the repeat: no order, and the exit code says so.
        output, lines = self.linux_order(others=(0, 0, 0, 40, 0, 0, 0, 40), code=2)
        self.assertEqual(lines, ["On the CPU, no order between LiteRT-LM and llama.cpp: too few starts. An order needs 3 of each engine that count: 1 more of llama.cpp."])
        self.assertIn(f"start 2. {busy} This start is a repeat.\n", output)
        self.assertIn("Not all checks passed.\n  For llama.cpp on its own benchmark, 2 of the 3 starts count. The lines under the tables "
                      "say why.\n", output)
        output, lines = self.linux_order(others=[40] * 14, code=2)
        self.assertEqual(lines, [])
        self.assertIn("| llama.cpp | busy | — | busy | busy | — | 0 |", output)
        # One answer of the three that count is empty: the start has no number, and the command says so.
        output, _ = self.linux_order(replies=("fits", "fits", "", "fits"), code=2)
        self.assertIn("| llama.cpp | — | — | — | — | — | 0 | 1 fail / 4 checked", output)
        # as where every answer is broken: the last line names the reply, and the orders of the other task stand behind it
        self.assertIn("gave a broken reply on the long text. Its speed there is not a result. On the CPU, ", self.last)
        self.assertNotIn("0 of the 1 starts counts", self.last)
        self.assertIn("Not counted: llama.cpp, long-context-1024-gen256, start 1. An answer failed the text check.\n", output)

    def test_a_linux_start_that_is_no_measurement(self):
        """The engine's own words against the clock, the context it made, and the library that ran it."""
        self.on_linux()
        taken = "VERBOSE: Replacing {} out of 400 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 9 partitions for subgraph 2 (decode).\n"
        rc, output, error, _ = self.linux_run("test/toy", log=[taken.format(9)])
        self.assertEqual(rc, 2)
        self.assertIn("LiteRT-LM's CPU library took 9 of the 400 operations of decode. The rest ran in slow code", error)
        self.assertNotIn("| litert-lm |", output)
        shutil.rmtree(self.private_campaign())
        # The title has the context each engine made. Two lengths give no order.
        shorter = ("W0000 executor.cc:122] Passed in max_num_tokens (2048) is larger than what the static model supports (1280). Using "
                   "model limit.\n")
        longer = "INFO: [magic_number_utils.cc:124]   config[0]: magic_number=32771, target_number=4096, signature_prefix=null\n"
        for how, made in ((dict(made=[1536] * 4), "2048 (litert-lm), 1536 (llama.cpp)"),
                          (dict(log=[taken.format(390), longer]), "4096 (litert-lm), 2048 (llama.cpp)"),
                          (dict(log=[taken.format(390), shorter]), "1280 (litert-lm), 2048 (llama.cpp)")):
            with self.subTest(made=made):
                output, lines = self.linux_order(**how)
                self.assertEqual(lines, [f"On the CPU, no order between LiteRT-LM and llama.cpp: their context lengths are {made}."])
                self.assertIn(f" | native-benchmark-1024x256 | ctx={made} | ", output)
                self.assertIn("Not every two of the speeds below can be compared: under each table stands which is faster, or why neither "
                              "is called so.\n", output)
        # A log that names no context length: the speeds stay, and neither engine is called faster.
        output, lines = self.linux_order(log=[taken.format(390)])
        self.assertEqual(lines, ["On the CPU, no order between LiteRT-LM and llama.cpp: LiteRT-LM's log does not say how long a context "
                                 "it made."])
        self.assertIn(" | native-benchmark-1024x256 | ctx=not known (litert-lm), 2048 (llama.cpp) | ", output)
        self.assertIn("| litert-lm | 600.00 | 0.00 | 1708.67 | 60.00 |", output)
        self.assertIn("Not every two of the speeds below can be compared", output)

    def test_a_litertlm_file_made_for_one_context(self):
        """Its length is read before the run: llama.cpp gets the same, and an engine is named. A file too short for the task is refused
        before anything is measured, and the list marks it."""
        self.on_linux()
        sha = next(file["sha256"] for file in self.model["files"] if file["runtime"] == "litert-lm")
        silent = ["VERBOSE: Replacing 390 out of 400 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 9 partitions for subgraph 2 "
                  "(decode).\n"]

        def made_for(tokens, fixed=True):
            return patch.object(linux.litertlm_context, "listed", return_value={sha: {"tokens": tokens, "fixed": fixed}})

        for tokens in (4096, 1280):
            with self.subTest(tokens=tokens), made_for(tokens):
                output, lines = self.linux_order(log=silent, context=tokens)
                self.assertNotIn("will be named", output)
                self.assertEqual(lines[1], "On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer.")
                self.assertIn(f" | native-benchmark-1024x256 | ctx={tokens} | ", output)
                self.assertIn(" | long-context-1024-gen256, llama.cpp only | ctx=2048 | ", output)
                rc, output, _ = self.cli("--list")
                self.assertNotIn("*", output)
                self.linux_run("test/toy", log=silent, context=tokens)
                litert, = {(how["contextTokens"], how["contextRead"], how["contextReadFrom"])
                           for _, record, _ in run_mac_matrix.campaign_records(self.private_record_dir())
                           if record["runtime"] == "litert-lm" for how in [record["conditions"]]}
                self.assertEqual(litert, (tokens, True, "model file"))
                shutil.rmtree(self.private_campaign())
        with made_for(32770, fixed=False):
            self.linux_order()
        short = "No faster engine will be named for this: LiteRT-LM's file is made for {} tokens and the benchmark needs 1,280."
        with made_for(1024), patch.object(linux, "write_plan", side_effect=AssertionError):
            for flags in ([], ["--dry-run"], ["--fetch"]):
                rc, output, error = self.cli("test/toy", *flags)
                self.assertIn(short.format("1,024") + " The models for which one is named: ./bench compare --list\n", output)
                self.assertEqual((rc, error), (2, "compare: test/toy-litert/toy.litertlm is made for 1,024 tokens, and the benchmark needs 1,280. "
                                                  "Choose another file with --file, or other bits with --set\n"))
            rc, output, _ = self.cli("--list")
            self.assertIn("  w8* (2100 MB)\n", output)
            self.assertIn("\n* " + short.format("1,024") + "\n", output)
            self.assertNotIn("To download", output)

    def test_what_a_mac_will_not_name(self):
        """Said before the first run, before a download too, and in the list: by the program, the model's size and its files."""
        self.no_local_tools()
        old = "No faster engine will be named for the engines' own benchmark: "
        heavy = ("No faster engine will be named for this: a model file of 12 GB or more heats the Mac enough to affect the comparison."
                 " The models for which one is named: ./bench compare --list\n")
        ways = (["--dry-run"], ["--fetch"], [])

        def said(*flags):
            with patch.object(compare, "fetch_missing"), patch.object(compare.sys, "platform", "darwin"), \
                    patch.object(compare, "missing_models", return_value=[] if "--fetch" in flags else [self.model["files"][0]]):
                return self.cli("test/toy", *flags)[1]

        def listed():
            data = json.loads(self.list_file.read_text())  # its stand-in for the reference model has no bits
            with patch.object(model_list, "load", return_value=dict(data, models=data["models"][:1])):
                rc, output, error = self.cli("--list")
            self.assertEqual((rc, error), (0, ""))
            return output

        for words, expected in ((b"an older program", 1), (b"stamp +litert-one-engine", 0), (b"", 0)):
            self.stand_in.write_bytes(words)
            for flags in ways:
                with self.subTest(words=words, flags=flags):
                    output = said(*flags)
                    self.assertEqual((output.count(old), output.count("will be named")), (expected, expected))
                    self.assert_plain(output)
            self.assertEqual(old in listed(), bool(expected))
        self.assertNotIn("will be named", said("--dry-run"))
        for file in self.model["files"]:
            file["bytes"] = 12_000_000_000
        known = json.loads(self.bits_file.read_text())
        self.bits_file.write_text(json.dumps({sha: {key: value for key, value in bits.items() if key != "groups"} | {"groups": {
            name: dict(group, weights=2_000_000_000_000) for name, group in bits["groups"].items()}} for sha, bits in known.items()}))
        data = json.loads(self.list_file.read_text())
        self.list_file.write_text(json.dumps(dict(data, models=[self.model, *data["models"][1:]])))
        for flags in ways:
            with self.subTest(flags=flags):
                self.assertIn(heavy, said(*flags))
        output = listed()
        self.assertIn("  w8* (24000 MB)\n", output)
        self.assertNotIn("To download", output)

    def test_the_report_of_a_stopped_linux_comparison(self):
        self.on_linux()
        self.linux_run("test/toy")
        directory = self.private_record_dir()
        (directory / "artifact_hashes.json").unlink()
        for path in directory.glob("*native*.jsonl"):
            path.unlink()
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual((rc, output, error), (2, "", f"compare: {directory.name}: stopped after 1 of 7 measurements; there is no report\n"))

    def test_a_linux_start_that_dies(self):
        """An engine that ends early costs its round, not the comparison. When the repeat ends early too, the row lacks a start."""
        self.on_linux()
        for place, runs, runtime, words in (
                (2, 0, "litert-lm", "LiteRT-LM ended after 0 of its 4 runs (exit code 0)"),
                (5, 3, "litert-lm", "LiteRT-LM ended after 3 of its 4 runs (exit code 1)"),
                (4, 1, "llama.cpp", "llama.cpp ended before its answers were through")):
            with self.subTest(runtime=runtime, runs=runs):
                output, lines = self.linux_order(dies={place: runs})
                self.assertEqual(len(self.began), 9)
                self.assertIn(f"\n        No speed: {words}. It runs once more at the end, together with the other engine.\n", output)
                self.assertRegex(output, rf"\nFailed: {re.escape(runtime)} native-benchmark-1024x256, start \d: {re.escape(words)}\.\n")
                self.assertIn(f"| {runtime} | {600 if runtime == 'litert-lm' else 300}.00 | 0.00 |", output)
                self.assertEqual(lines[1], "On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer.")
        # Start 2 of LiteRT-LM is the fifth, and its repeat the ninth: llama.cpp goes first in that round.
        output, lines = self.linux_order(dies={5: 0, 9: 0}, code=2)
        self.assertEqual(lines, ["On the CPU, no order between LiteRT-LM and llama.cpp: too few starts. An order needs 3 of each engine that count: 1 more of LiteRT-LM."])
        self.assertEqual(self.last, "Not all checks passed. For LiteRT-LM on its own benchmark, 2 of the 3 starts count. The lines under the tables "
                                    "say why.")
        self.assertIn(", start 2, the repeat: LiteRT-LM ended after 0 of its 4 runs (exit code 1).\n", output)
        self.assertNotIn("open an issue", output)
        # The long text has one start, and it comes again too.
        output, _ = self.linux_order(dies={1: 2})
        self.assertEqual(self.began, ["llama.cpp", "litert-lm", "llama.cpp", "llama.cpp", "litert-lm", "litert-lm", "llama.cpp",
                                      "llama.cpp"])
        self.assertIn("No speed: llama.cpp ended before its answers were through. It runs once more.\n", output)

    def test_a_home_that_is_a_git_checkout(self):
        (self.home / ".git").mkdir()
        (self.home / ".git/HEAD").write_text("ref: refs/heads/main\n")
        for device in ("linux-cpu", "m4max"):
            rc, _, error = self.cli("test/toy", "--device", device, "--private", "--dry-run")
            self.assertEqual(rc, 2)
            self.assertEqual(error, f"compare: {self.home.resolve()} is a Git checkout, and the records of a comparison stay outside of one. "
                                    "Give this command another home folder: put HOME=/another/folder in front of it. Its downloads go there "
                                    "too.\n")

    def test_a_linux_start_that_does_not_fit_the_clock(self):
        """A computer that stood still for a moment costs one start and its round, not the comparison. An engine whose clock is
        always wrong has no number."""
        self.on_linux()
        words = r"by its own speeds the engine took 0\.\d+ s for the prompt and [\d.]+ s for the answer, and the run took [\d.]+ s"
        for always, code in ((False, 0), (True, 2)):
            for metrics, name in ((dict(promptTokensPerSecond=600e3, decodeTokensPerSecond=60e3), "LiteRT-LM"),
                                  (dict(promptTokensPerSecond=300e3, decodeTokensPerSecond=30e3), "llama.cpp")):
                result, begun = "llama_result" if name == "llama.cpp" else "litert_results", [0]
                real = getattr(linux, result)

                def llama(task, response):
                    one, reply = real(task, response)
                    begun[0] += task == linux.NATIVE
                    wrong = task == linux.NATIVE and (always or begun[0] == 6)  # run 2 of its second start
                    return dict(one, **metrics) if wrong else one, reply

                def litert(output):
                    begun[0] += 1
                    return [dict(one, **metrics) if always or (begun[0], run) == (2, 1) else one for run, one in enumerate(real(output))]

                with self.subTest(name=name, always=always), \
                        patch.object(linux, result, llama if name == "llama.cpp" else litert):
                    output, lines = self.linux_order(code=code)
                    self.assertEqual(len(self.began), 13 if always else 9)
                    self.assertRegex(output, rf" Not counted: {words}\. It runs once more at the end, together with the other engine\.\n")
                    runtime = "llama.cpp" if name == "llama.cpp" else "litert-lm"
                    self.assertRegex(output, rf"\nNot counted: {re.escape(runtime)}, native-benchmark-1024x256, start 2: {words}\. It ran once "
                                             r"more\.\n")
                    if always:
                        self.assertEqual(lines, [])
                        self.assertIn(f"| {runtime} | — | — | — | — | — | 0 |", output)
                        self.assertNotIn("Close other programs", output)
                    else:
                        self.assertEqual(lines[1], "On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer.")

    def test_a_linux_engine_that_gets_slower(self):
        self.on_linux()
        output, _ = self.linux_order(llama=(1, 0.96, 0.9))
        self.assertIn("\nllama.cpp got slower from start to start at writing the answer: 30, 29, 27 tok/s. A processor that gets warm lowers "
                      "its clock. Let the computer cool down, then measure again.\n", output)
        self.assertNotIn("got slower", self.linux_order(llama=(1, 0.9, 0.96))[0])

    def test_a_machine_that_stays_busy_ends_with_one_advice(self):
        self.on_linux()

        def step(screen, _name, _command, _cwd):
            for line in ("=== CELL llama.cpp / test/toy-gguf/toy / long-context-1024-gen256 runs=4 start=1 ===",
                         "load average 42.10 40.00 39.00, busy cores 23.10",
                         "run_linux_cpu: the machine stayed busy for 60 minutes: its load is 42.1, 23.1 of its 24 processor "
                         "threads are busy (cc1plus 22.4). Quiet is a load of 2 and 0.8 busy threads at most."):
                screen.write(f"{line}\n".encode())
            return 2

        with patch.object(compare_screen.Screen, "step", step):
            rc, output, error = self.cli("test/toy")
        self.assertEqual(rc, 2)
        self.assertRegex(error, r"^compare: No comparison: this machine stayed busy for 60 minutes: its load is 42\.1, .*\(cc1plus 22\.4\)\. "
                                r"Quiet is a load of 2 and 0\.8 busy threads at most\.\nWait until the other programs have ended, then run the command again\. With "
                                r"--now it measures at once, and its numbers are marked: not a result: the machine was busy\.\nThe whole log: "
                                r".*/compare\.log\n$")
        self.assert_plain(output + error)

    def test_a_machine_that_is_too_slow_for_the_file(self):
        """The same command would stop there again on the same machine, so the advice is another one."""
        self.on_linux()
        rest = "this machine is too slow for the file, or other programs keep it busy"
        for said in ("LiteRT-LM did not answer four short questions in 10 minutes", "llama.cpp gave no answer in 10 minutes"):
            def step(screen, _name, _command, _cwd):
                screen.write(f"=== QUESTIONS LiteRT-LM ===\nrun_linux_cpu: {said}: {rest}\n".encode())
                return 2

            with self.subTest(said=said), patch.object(compare_screen.Screen, "step", step):
                rc, output, error = self.cli("test/toy")
                self.assertEqual(rc, 2)
                self.assertRegex(error, rf"^compare: No comparison: {re.escape(said)}\. This computer is too slow for the file, or other programs keep "
                                        r"it busy\.\nClose the other programs and run the command again\. If nothing else was running, choose a "
                                        r"smaller model: \./bench compare --list\nThe whole log: .*/compare\.log\n$")
                self.assert_plain(output + error)

    def own_files(self):
        """Two files of the reader's own with the same 8-bit weights."""
        paths = [self.work / "mine.litertlm", self.work / "mine.gguf"]
        gguf(paths[1], self.tensors)
        paths[0].write_bytes(b"a LiteRT-LM file")
        read = model_bits.read_model
        reader = patch.object(model_bits, "read_model", side_effect=lambda path: (
            {**self.bits, "format": "litertlm"} if path.endswith(".litertlm") else read(path)))
        reader.start()
        self.addCleanup(reader.stop)
        return [word for runtime, path in zip(("litert-lm", "llama.cpp"), paths) for word in ("--file", f"{runtime}={path}")]

    def no_network(self):
        """Any connection to another machine fails the test, whatever asks for it."""
        for name in ("connect", "connect_ex"):
            p = patch.object(socket.socket, name, side_effect=AssertionError("a request left the machine"))
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(socket, "getaddrinfo", side_effect=AssertionError("a request left the machine"))
        p.start()
        self.addCleanup(p.stop)

    def test_a_model_of_ones_own_asks_nobody(self):
        """Any name with a file for both sides, from the plan to the report's head."""
        self.on_linux()
        self.no_network()
        files = self.own_files()
        for name in ("myteam/MyModel", "MyModel"):
            with self.subTest(name=name):
                rc, output, error = self.cli(name, *files, "--dry-run")
                self.assertEqual((rc, error), (0, ""))
                self.assertTrue(output.startswith(f"{name} with 8-bit weights, on this CPU: "), output)
                rc, output, error, _ = self.linux_run(name, *files, thinking=None)
                self.assertEqual((rc, error), (0, ""))
                self.assertRegex(output, rf"\n{name} w8 \| linux Example CPU \| native-benchmark-1024x256 \| ")
                self.assertNotIn("test/toy", output)
                self.assertIn(str(self.work / "mine.gguf"), output)
                shutil.rmtree(self.private_campaign())
        # A listed name keeps its own row of the list; one file alone is not a model.
        with patch.object(model_bits, "hub_json", side_effect=AssertionError("asked the Hub")) as asked:
            rc, _, error = self.cli("MyModel", *files[:2], "--dry-run")
            self.assertEqual(rc, 2)
            self.assertIn("MyModel: no model here has this short name.", error)
            self.assertIn("--set w4 --file litert-lm=PATH --file llama.cpp=PATH", error)
            asked.assert_not_called()

    def test_a_model_of_ones_own_on_a_mac(self):
        self.no_local_tools()
        self.no_network()
        rc, output, error = self.cli("myteam/MyModel", *self.own_files(), "--dry-run")
        self.assertEqual((rc, error), (0, ""))
        self.assertTrue(output.startswith("myteam/MyModel with 8-bit weights"), output)
        self.assertIn("  MLX is left out: no --file was given for it\n", output)

    def test_names(self):
        """The short name is as good as the full one; a wrong one gets the nearest; one command prints them all."""
        self.on_linux()
        for name in ("toy", "TOY", "test/toy", "Test/Toy"):
            rc, output, error = self.cli(name, "--dry-run")
            self.assertEqual((rc, error), (0, ""))
            self.assertTrue(output.startswith("test/toy with 8-bit weights"), output)
        with patch.object(model_bits, "hub_json", side_effect=AssertionError("asked the Hub")):
            rc, _, error = self.cli("toys", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertTrue(error.startswith("compare: toys: no model here has this short name. The nearest names here: toy (test/toy).\n"
                                         "All names: ./bench compare --list\n"), error)
        with patch.object(model_bits, "hub_json", side_effect=urllib.error.URLError("no route to host")):
            rc, _, error = self.cli("other/toy", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertRegex(error, r"did not answer \(no route to host\)\. The nearest names here: toy \(test/toy\)\.\n")
        rc, output, error = self.cli("--list")
        self.assertEqual((rc, error), (0, ""))
        self.assertTrue(output.startswith("1 models can be compared on this Linux computer."), output)
        self.assertRegex(output, r"\ntoy +test/toy +w8 \(2100 MB\)\n")
        self.assertNotIn("qwen3-0.6b", output)  # listed with one file only
        with patch.object(compare, "memory_bytes", return_value=2_000_000_000):
            rc, output, _ = self.cli("--list")
        self.assertIn("1 more need more memory than this computer has.", output)

    # What Qwen3-0.6B-Q4_0.gguf answers to the long text with llama.cpp b13368 on a CPU, whole: 256 tokens, thinking on.
    FIRST_ANSWER = (
        "<think>\nOkay, so the user provided a list of 17 numbered blocks, all of which are filler text with no information. They want me to "
        "list 25 distinct things that on-device AI allows a phone to do that a cloud model cannot. Each item needs two full sentences of "
        "explanation, and I have to do this for each of the 25 items, not stopping early.\n\nFirst, I need to recall what on-device AI "
        "entails. On-device AI refers to AI models that run locally on a device, not on a cloud. The key here is that on-device AI doesn't "
        "require a cloud connection, so it can handle tasks like natural language processing, image recognition, and other tasks that "
        "require local processing.\n\nNow, I need to come up with 25 distinct things. Let me think of different areas where on-device AI can "
        "be applied. For example, natural language processing, image recognition, video processing, and other tasks that require local "
        "processing. Each of these can be a separate item with two sentences explaining their functionality.\n\nLet me start with natural "
        "language processing. On-device AI can process text input, like answering questions, writing emails, or summarizing text. The "
        "sentences could explain how it works and its benefits.\n\nNext, image recognition. On")
    # What LiteRT-LM v0.21.0 writes when it loads Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm with 2,048 tokens of context.
    FIRST_LOG = ("INFO: [magic_number_utils.cc:124]   config[0]: magic_number=32771, target_number=2048, signature_prefix=null\n",
                 "VERBOSE: Replacing 1921 out of 2091 node(s) with delegate (YNNPackDelegate) node, yielding 284 partitions for subgraph 2 "
                 "(decode).\n")

    def test_the_first_model_of_the_list_can_be_ordered(self):
        """A user begins with the first line. On each kind of computer it is a small model whose report can name a faster engine: on
        Linux with what its two files write, on a Mac by its stored runs."""
        (base, bits), repo = compare.FIRST, Path(compare.__file__).resolve().parents[1]
        data = json.loads((repo / "models/tracked-models.json").read_text())
        model = model_list.find(data, base)
        for device, platform, runtimes in (("linux-cpu", "linux-cpu", ("litert-lm", "llama.cpp")), (compare.DEVICE, "mac", model_files.RUNTIMES)):
            with self.subTest(device=device), patch.object(model_list, "load", return_value=data), \
                    patch.object(compare, "memory_bytes", return_value=16_000_000_000), contextlib.redirect_stdout(io.StringIO()) as out:
                compare.print_models(device)
                lines = out.getvalue().splitlines()
                first = lines[next(n for n, line in enumerate(lines) if line.startswith("Short name")) + 1]
                self.assertRegex(first, rf"^{re.escape(model['id'])} +{re.escape(base)} +{bits} \(\d+ MB\)")
                self.assertIn(f"To download the first one: ./bench compare {model['id']} --set {bits} --fetch", lines)
                files = compare.comparable(model, runtimes, platform)[bits]
                self.assertLessEqual({"litert-lm", "llama.cpp"}, {file["runtime"] for file in files})
                self.assertLess(sum(file["bytes"] for file in files), 1_500_000_000)
        # on Linux
        self.on_linux()
        real = linux.llama_result
        with patch.object(linux, "llama_result", lambda *of: (real(*of)[0], real(*of)[1] and self.FIRST_ANSWER)):
            output, order = self.linux_order(log=self.FIRST_LOG)
        self.assertEqual(order[1:], ["On the CPU, LiteRT-LM is 2.00 times as fast as llama.cpp at writing the answer."], output)
        self.assertIn("at reading the prompt", order[0])
        # on a Mac: the listed LiteRT-LM file beside a file of the same bits, in one session
        task, named, runs = "long-context-1024-gen256", set(), {}
        litert = next(file["file"] for file in files if file["runtime"] == "litert-lm")
        with (repo / "results/summary/device-runs.csv").open(newline="") as stream:
            for row in csv.DictReader(stream):
                if (row["platform"], row["task"]) == ("mac", task) and base.split("/")[1] in row["model_id"] and (
                        row["model_file"] == litert if row["runtime"] == "litert-lm" else row["runtime"] in model_files.RUNTIMES):
                    runs.setdefault(row["campaign"], {}).setdefault((row["runtime"], row["model_id"]), []).append(row)
        for sides in runs.values():
            arms = {runtime: (runtime, compare.warm_arm(rows)) for (runtime, _), rows in sides.items()}
            for other in arms.keys() - {"litert-lm"} if "litert-lm" in arms else ():
                named |= {metric for metric in ("prefill_tps", "decode_tps") if render_leaderboard.order_words(
                    "mac", task, arms["litert-lm"], arms[other], metric).split("; ")[0].endswith(" is faster (same bits)")}
        self.assertEqual(named, {"prefill_tps", "decode_tps"})

    def test_every_listed_name_is_taken(self):
        """What --list of this checkout prints is what compare takes."""
        data = json.loads((Path(compare.__file__).resolve().parents[1] / "models/tracked-models.json").read_text())
        for model in data["models"]:
            self.assertEqual(model_list.find(data, model["id"])["base"], model["base"])
            self.assertEqual(model_list.find(data, model["base"].upper())["id"], model["id"])
        self.assertEqual(model_list.nearest(data, "lfm2.5-350")[0]["id"], "lfm2.5-350m")
        self.assertEqual(model_list.nearest(data, "acme/Qwen3-0.6B-chat")[0]["id"], "qwen3-0.6b")

    def test_linux_refuses_a_file_that_is_too_large(self):
        self.on_linux()
        with patch.object(compare, "memory_bytes", return_value=3_000_000_000):
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 2)
        self.assertIn("is 2.1 GB, more than 60% of this computer's memory (3.0 GB)", error)

    def test_linux_second_launch_leaves_the_running_one_alone(self):
        campaign, cell = "2026-12-23-compare-toy-linux-cpu", ["llama.cpp", "org/m/q8", linux.TEXT]
        plan, raw, _ = compare.locations(campaign, True)
        models, records = plan / "models", raw / campaign
        records.mkdir(parents=True)
        models.mkdir(parents=True)
        (models / "weights").write_text("x")
        (plan / "compare.cells").write_text(f"linux-cpu {' '.join(cell)} runs=4 context-tokens=2048\n")
        (records / "compare.json").write_text(json.dumps({
            "platform": "linux-cpu", "requested_cells": [cell], "files": [{"runtime": cell[0], "model_id": cell[1]}]}))
        args = [str(plan / "compare.cells"), "--campaign", campaign]
        error = io.StringIO()
        with (plan / ".run.lock").open("w") as running, contextlib.redirect_stderr(error):
            fcntl.flock(running, fcntl.LOCK_EX)
            self.assertEqual(linux.main(args), 2)
        self.assertEqual(error.getvalue(), f"run_linux_cpu: {campaign}: another run of this comparison is going on\n")
        self.assertTrue((models / "weights").is_file())
        with patch.object(linux, "measure"), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(linux.main(args), 0)
        self.assertFalse(models.exists())

    def test_a_linked_cache_folder_is_named(self):
        home = self.repo.parent / "linked-home"
        (home / "other-disk").mkdir(parents=True)
        (home / ".cache").symlink_to(home / "other-disk")
        with patch.object(Path, "home", return_value=home), self.assertRaises(ValueError) as refused:
            compare.locations("x", True)
        self.assertEqual(str(refused.exception), f"comparisons need a real folder at {home}/.cache/edge-llm-bench/compare, and "
                                                 f"{home}/.cache is a link to {home}/other-disk")

    def test_linux_local_file_and_staged_hashes(self):
        def run_direct(_steps, _limit, directory, screen):
            planned = screen.detail.getvalue()
            self.assertIn("local=1", planned)
            self.assertIn("linux-cpu litert-lm", planned)
            plan = self.private_campaign() / "plans"
            manifest = json.loads((directory / "compare.json").read_text())
            self.assertEqual(len(manifest["requested_cells"]), 3)
            self.assertEqual(len(linux.verify_staged(manifest, plan)), 2)
            staged = next((plan / "models").rglob("*.gguf"))
            staged.unlink()
            staged.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "artifact changed"):
                linux.verify_staged(manifest, plan)
            return 0

        self.on_linux()
        with patch.object(compare, "run_direct", side_effect=run_direct) as run:
            rc, output, error = self.cli("test/toy", "--device", "linux-cpu", "--file", f"llama.cpp={self.path}")
        self.assertEqual(rc, 0, error)
        run.assert_called_once()
        pinned = json.loads((Path(compare.__file__).parent.parent / "environment.lock.json").read_text())["arms"]["llama.cpp"]["tag"]
        self.assertIn(f"llama.cpp {pinned}, 3 threads: {self.path}", output)
        self.assertFalse((self.private_campaign() / "plans/models").exists())  # also when the runner was stopped


class PhoneCompareTest(unittest.TestCase):
    """Phones run the model list's own rows for the device, with the Android size line checked first."""
    cli = CompareTest.cli
    no_local_tools = CompareTest.no_local_tools
    printed_command = CompareTest.printed_command

    def setUp(self):
        CompareTest.setUp(self)
        known = json.loads(self.bits_file.read_text())
        litert, gguf_file = self.model["files"]
        mlx_file = {"runtime": "mlx-swift", "repo": "test/toy-mlx-8bit", "file": "", "sha256": "c" * 64,
                    "revision": "a" * 40, "bytes": 1500, "shards": 1, "answers": {"cpu": {"result": "pass"}},
                    "set": "w8"}
        known[mlx_file["sha256"]] = {**known[litert["sha256"]], "format": "mlx"}
        self.model["files"].append(mlx_file)
        self.model["sets"]["w8"] = {f["runtime"]: [model_list.ref_of(f)] for f in self.model["files"]}
        self.model.update(licence={"read": "2026-12-22", "tag": "apache-2.0", "file": None, "declared": None},
                          weekly_round=False)
        data = json.loads(self.list_file.read_text())
        data["models"][0] = self.model
        data["models"][1]["weekly_round"] = True  # the session anchor's model: not in the table of this model
        # The litert-lm file (2.1 GB) is over the Pixel 8a's list limit, so its rows carry exclude-on=pixel8a.
        data["devices"].update({"s26": {"platform": "android", "max_file_bytes": 4_535_463_776},
                                "pixel8a": {"platform": "android", "max_file_bytes": 2_000_000_000},
                                "pixel11pro": {"platform": "android", "max_file_bytes": 4_535_463_776},
                                "iphone18pro": {"platform": "ios", "max_file_bytes": 5_000_000_000}})
        self.list_file.write_text(json.dumps(data))
        self.bits_file.write_text(json.dumps(known))
        self.size_line = self.work / "phone-size-line.tsv"
        self.write_size_line(pixel11pro=2_754_166_784)
        env = patch.dict(os.environ, {"BENCH_PHONE_SIZE_LINE": str(self.size_line)})
        env.start()
        self.addCleanup(env.stop)
        # The list's generated extra catalog (models/extra-catalog.json), as `model_list.py write` makes it.
        self.catalog = self.repo / "models/extra-catalog.json"
        self.catalog.parent.mkdir()
        with patch.object(model_list, "week", lambda platform, d: {"jobs": []}):  # the toy list has no weekly run
            self.catalog.write_text(model_list.catalog({**data, "models": [self.model]}, known))
        for patched in (patch.object(model_list, "CATALOG", self.catalog), patch.object(compare, "on_a_mac", return_value=True)):
            patched.start()
            self.addCleanup(patched.stop)

    def write_size_line(self, **lines):
        lines = {"s26": 4_535_463_776, "pixel8a": 2_150_790_720, **lines}
        self.size_line.write_text("".join(f"{k}\t{v}\tthe largest file that passed\n" for k, v in lines.items()))

    def list_block(self, platform):
        """The model's w8 rows as the generated table writes them (matrices/dashboard-tracked-*-<platform>.cells)."""
        table = model_list.table(model_list.load(), platform, False).splitlines()
        start = table.index("# --- Toy w8 ---")
        block = []
        for line in table[start + 1:]:
            if not line:
                break
            if not line.startswith("#"):
                block.append(line)
        return table[table.index("") + 1], block

    def dry(self, device, *more):
        with patch.object(compare, "submit_phone") as submit, patch.object(compare, "submit_queue") as queue:
            rc, output, error = self.cli("test/toy", "--set", "w8", "--device", device, "--dry-run", *more)
        submit.assert_not_called()
        queue.assert_not_called()
        return rc, output, error

    def test_a_phone_s_plan_names_a_faster_public_form(self):
        with faster_forms(self.work):
            for more in ([], ["--verbose"]):
                rc, output, error = self.dry("s26", *more)
                self.assertEqual((rc, output.count(FASTER + "this comparison runs b")), (0, 1), (more, output, error))

    def test_android_rows_are_the_model_lists_rows_for_the_device(self):
        anchor, block = self.list_block("android")
        self.assertEqual(len(block), 3)  # LiteRT-LM CPU and GPU, llama.cpp; no MLX on Android
        self.assertTrue(all("exclude-on=pixel8a:" in row for row in block))
        rc, output, error = self.dry("s26", "--verbose")
        self.assertEqual(rc, 0, error)
        listed = [line[2:] for line in output.splitlines() if line.startswith("  android ")]
        cells = [line for line in output.splitlines() if line.startswith("android ")]
        self.assertEqual(listed, block)
        self.assertEqual(cells, [anchor, *block])
        self.assertIn("scripts/dashboard_job.py s26 --cells", output)
        self.assertIn("--suffix compare-toy-w8-", output)
        self.assertIn("--no-post", output)
        self.assertFalse(self.private.exists())
        matrix = self.work / "s26.cells"
        matrix.write_text("\n".join(cells) + "\n")
        self.assertEqual(validate_cells.validate_file(matrix, require_anchor=True)[0], [])

    def test_rows_excluded_on_the_device_are_reasons_not_cells(self):
        _, block = self.list_block("android")
        rc, output, error = self.dry("pixel8a", "--verbose")
        self.assertEqual(rc, 2)
        # A device that cannot hold every file of the set is excluded from all its rows (model_list.platform_rows).
        self.assertIn("0 runtime left", error)
        for row in block:
            self.assertIn(f"not run on pixel8a (model list: file-over-this-device-limit-models-tracked-models-json): "
                          f"{row}", output)

    def test_size_line_holds_a_file_before_queueing(self):
        self.write_size_line(pixel11pro=2_000_000_000)
        rc, output, error = self.dry("pixel11pro", "--verbose")
        self.assertEqual(rc, 2)
        self.assertIn("held on pixel11pro: test/toy-litert/toy.litertlm is 2100000000 bytes, above the phone's size "
                      "line of 2000000000 bytes", output)
        self.assertIn("1 runtime left", error)
        self.write_size_line(pixel11pro=2_754_166_784)
        rc, output, error = self.dry("pixel11pro", "--verbose")
        self.assertEqual(rc, 0, error)
        self.assertNotIn("held on", output)

    def test_android_without_a_size_line_queues_nothing(self):
        self.size_line.write_text("s26\t4535463776\tx\n")
        rc, _, error = self.dry("pixel8a", "--verbose")
        self.assertEqual(rc, 2)
        self.assertIn("pixel8a: no readable size line", error)

    def test_android_size_line_is_named_by_this_machine(self):
        paths = self.work / "local-paths.json"
        with patch.dict(os.environ), patch.object(dashboard_job, "LOCAL_PATHS", str(paths)):
            del os.environ["BENCH_PHONE_SIZE_LINE"]
            rc, _, error = self.dry("s26", "--verbose")
            self.assertEqual(rc, 2)
            self.assertEqual(len(error.splitlines()), 1)
            for words in ("nothing is queued", "BENCH_PHONE_SIZE_LINE", '"phone_size_line" in ops/local-paths.json'):
                self.assertIn(words, error)
            # The iPhone's limit is the model list's: it needs no table.
            self.assertEqual(self.dry("iphone18pro", "--verbose")[0], 0)
            paths.write_text(json.dumps({"phone_size_line": str(self.size_line)}))
            rc, output, error = self.dry("s26", "--verbose")
            self.assertEqual(rc, 0, error)
            self.assertIn(f"Size line s26: 4535463776 bytes ({self.size_line})", output)

    def test_iphone_rows_and_catalog(self):
        anchor, block = self.list_block("ios")
        self.assertEqual(len(block), 6)  # three runtimes, two tasks
        rc, output, error = self.dry("iphone18pro", "--verbose")
        self.assertEqual(rc, 0, error)
        self.assertEqual([line[2:] for line in output.splitlines() if line.startswith("  ios ")], block)
        self.assertEqual([line for line in output.splitlines() if line.startswith("ios ")], [anchor, *compare_starts.turn_rows(block, 3)])
        self.assertIn("ios litert-lm test/toy-litert/compiled-int8 long-context-1024-gen256 runs=4", output)
        self.assertIn("ios llama.cpp test/toy-gguf/toy long-context-1024-gen256 runs=4", output)
        queue = next(line for line in output.splitlines() if line.startswith("Queue: "))
        self.assertNotIn("BENCH_EXTRA_CATALOG", queue)
        self.assertIn("dashboard_job.py iphone18pro --cells", queue)
        last = output.splitlines()[-1]
        self.assertTrue(last.startswith("Nothing was measured. "), last)
        for more in ((), ("--verbose",)):
            with patch.object(compare, "on_a_mac", return_value=False):
                rc, output, error = self.dry("iphone18pro", *more)
            self.assertEqual(rc, 0, error)
            self.assertEqual(output.splitlines()[-1], "Nothing was measured. To measure on the Mac that has the phone on its USB cable: "
                             "./bench compare test/toy --set w8 --device iphone18pro")

    def test_iphone_row_whose_id_the_app_cannot_resolve_is_held(self):
        catalog = json.loads(self.catalog.read_text())
        catalog["llama.cpp"] = [entry for entry in catalog["llama.cpp"] if entry["id"] != "test/toy-gguf/toy"]
        self.catalog.write_text(json.dumps(catalog))
        _, block = self.list_block("ios")
        rc, output, error = self.dry("iphone18pro", "--verbose")
        self.assertEqual(rc, 0, error)
        cells = [line for line in output.splitlines() if line.startswith("ios ")]
        self.assertEqual(cells[1:], compare_starts.turn_rows([row for row in block if " llama.cpp " not in row], 3))
        self.assertIn("held on iphone18pro: the app's catalogs (compiled, extra-catalog.json) have no llama.cpp id "
                      "test/toy-gguf/toy", output)

    def test_iphone_ids_resolve_per_runtime(self):
        # The app adds extra entries per runtime: a llama.cpp id under litert-lm does not resolve a llama.cpp row.
        catalog = json.loads(self.catalog.read_text())
        moved = [entry for entry in catalog["llama.cpp"] if entry["id"] == "test/toy-gguf/toy"]
        catalog["llama.cpp"] = [entry for entry in catalog["llama.cpp"] if entry not in moved]
        catalog.setdefault("litert-lm", []).extend(moved)
        self.catalog.write_text(json.dumps(catalog))
        rc, output, error = self.dry("iphone18pro", "--verbose")
        self.assertEqual(rc, 0, error)
        self.assertFalse([line for line in output.splitlines() if line.startswith("ios llama.cpp ")])
        self.assertIn("have no llama.cpp id test/toy-gguf/toy", output)

    def test_weekly_entry_catalog_goes_with_the_sitting(self):
        # The entry's catalog replaces the list's for the app (one extra file): ids only in the list's do not count.
        catalog = json.loads(self.catalog.read_text())
        own = {"llama.cpp": [entry for entry in catalog["llama.cpp"] if entry["id"] == "test/toy-gguf/toy"]}
        (self.repo / "models/own-catalog.json").write_text(json.dumps(own))
        schedule = self.repo / "ops/dashboard-v1/schedule.json"
        schedule.parent.mkdir(parents=True)
        _, block = self.list_block("ios")
        # Toy is not in the weekly round: its rows are the on-change table's, and the weekly table's entry is not its.
        schedule.write_text(json.dumps({"devices": {"iphone18pro": {"parts": [
            {"tag": "k", "cells": "matrices/dashboard-tracked-v1-ios.cells", "extra_catalog": "models/own-catalog.json"}]}}}))
        rc, output, error = self.dry("iphone18pro", "--verbose")
        self.assertEqual(rc, 0, error)
        self.assertEqual([line for line in output.splitlines() if line.startswith("ios ")][1:], compare_starts.turn_rows(block, 3))
        self.assertNotIn("BENCH_EXTRA_CATALOG", next(line for line in output.splitlines() if line.startswith("Queue: ")))
        for cells in ("matrices/dashboard-tracked-onchange-v1-ios.cells",
                      "./matrices/dashboard-tracked-onchange-v1-ios.cells"):
            schedule.write_text(json.dumps({"devices": {"iphone18pro": {"parts": [
                {"tag": "k", "cells": cells, "extra_catalog": "models/own-catalog.json"}]}}}))
            rc, output, error = self.dry("iphone18pro", "--verbose")
            self.assertEqual(rc, 0, error)
            self.assertEqual([line for line in output.splitlines() if line.startswith("ios ")][1:],
                             compare_starts.turn_rows([row for row in block if " mlx-swift " not in row], 3))
            self.assertIn("held on iphone18pro: the app's catalogs (compiled, models/own-catalog.json) have no "
                          "mlx-swift id test/toy-mlx-8bit", output)
            queue = next(line for line in output.splitlines() if line.startswith("Queue: "))
            self.assertTrue(queue.startswith("Queue: env BENCH_EXTRA_CATALOG=models/own-catalog.json "), queue)

    def test_phone_sitting_writes_its_plan_and_starts_the_job(self):
        with patch.object(compare, "submit_phone", return_value=4242) as submit:
            rc, output, error = self.cli("test/toy", "--set", "w8", "--device", "iphone18pro")
        self.assertEqual(rc, 0, error)
        command, plan = submit.call_args.args
        self.assertEqual(command[command.index("--cells") + 1], str(plan / "compare.cells"))
        _, block = self.list_block("ios")
        block = compare_starts.turn_rows(block, 3)
        self.assertEqual([line for line in (plan / "compare.cells").read_text().splitlines()
                          if line.startswith("ios ") and "anchor=1" not in line], block)
        manifest = json.loads((plan / "compare.json").read_text())
        self.assertEqual((manifest["device"], manifest["rows"]), ("iphone18pro", block))
        self.assertIn("\nThe measurement runs in the background: process 4242, log ", output)
        self.assertIn("\nThe report, when it has ended: ./bench compare --report results/raw/<date>-dashboard-v1-iphone18pro-compare-toy-w8-", output)
        self.assertFalse((self.repo / "results").exists())

    def phone_folder(self, device, platform, *options):
        """A started sitting's payload folder: compare's manifest put there by the job."""
        with patch.object(compare, "submit_phone", return_value=1) as submit:
            rc, _, error = self.cli("test/toy", "--set", "w8", "--device", device, *options)
        self.assertEqual(rc, 0, error)
        command, plan = submit.call_args.args
        self.assertEqual(command[command.index("--comparison") + 1], str(plan / "compare.json"))
        campaign = f"results/raw/2026-12-23-dashboard-v1-{device}-{command[command.index('--suffix') + 1]}-{platform}"
        with patch.object(dashboard_job, "ROOT", str(self.repo)):
            dashboard_job.mark_comparison(campaign, plan / "compare.json")
        return self.repo / campaign

    def llama_log(self, path, reply):
        path.write_text("===ENGINE_OUTPUT===\n\n> [0] Lorem ipsum dolor sit amet ... (truncated)\n\n"
                        f"{reply}\n\n[ Prompt: 100.0 t/s | Generation: 25.0 t/s ]\n\nExiting...\nEXIT_CODE=0\n")

    def phone_records(self):
        """A finished S26 sitting's payload folder: three launches a cell. As from the Android runner, LiteRT-LM's
        runs carry the text check, llama.cpp's carry none but name their log."""
        folder = self.phone_folder("s26", "android")
        (folder / "app-path-android").mkdir()
        speeds = {"litert-lm-cpu": 20, "litert-lm-gpu": 40, "llama.cpp": 10}
        requested = json.loads((folder / "compare.json").read_text())["requested_cells"]
        self.assertEqual({runtime for runtime, *_ in requested}, set(speeds))
        for runtime, model_id, task in requested:
            for run in range(3):
                log = f"{runtime}-{task}-{run}.log"
                if runtime == "llama.cpp":
                    self.llama_log(folder / "app-path-android" / log, "1. On-device AI works offline on the phone.\n"
                                                                      "2. It keeps private data off the cloud.")
                (folder / f"app-path-android/{runtime}-{task}-{run}.json").write_text(json.dumps({
                    "provenance": {"rawLog": log},
                    "id": f"{runtime}-{task}-{run}", "runtime": runtime, "engineVersion": "v1", "task": task,
                    "model": {"id": model_id}, "device": {"systemName": "Android", "modelIdentifier": "Example"},
                    "conditions": {"contextTokens": 2048, **({"textCheck": {"status": "PASS", "flags": []}} if runtime != "llama.cpp" else {})},
                    "metrics": {"decodeTokensPerSecond": speeds[runtime] + run, "coldRun": True,
                                "promptTokensPerSecond": 10 * speeds[runtime]}}))
        (folder / "SESSION.json").write_text(json.dumps({"admitted": True, "reason": "anchor nominal"}))
        return folder

    def two_pass_records(self, speeds):
        """A finished S26 sitting of the form that counts the second pass of a launch: three launches a cell, each pass a file of
        its own. speeds: {runtime: its reply speed in the second pass}. In the first pass every engine is as fast as the others,
        so a report that read it could name none."""
        folder = self.phone_folder("s26", "android")
        (folder / "app-path-android").mkdir()
        full = {"policy0": {"min": 3628.8, "start": 3628.8, "hw": 3628.8, "cpus": "0-5"},
                "policy6": {"min": 4742.4, "start": 4742.4, "hw": 4742.4, "cpus": "6-7"}}
        sha = {file["runtime"]: file["sha256"] for file in self.model["files"]}
        requested = json.loads((folder / "compare.json").read_text())["requested_cells"]
        for run in range(1, 4):
            for turn, (runtime, model_id, task) in enumerate(requested if run % 2 else requested[::-1]):
                speed = speeds[runtime] * (1 + run / 1000)
                first = datetime.datetime(2026, 12, 23, 8 + run, 5 * turn, 2)
                second = first + datetime.timedelta(seconds=1355 / 50 + 256 / 5 + 30)
                end = second + datetime.timedelta(seconds=1355 / (10 * speed) + 256 / speed)
                elapsed = (end - first).total_seconds() + 2
                for n, rate in enumerate((5, speed), 1):
                    name = f"{runtime}-{task}_run{run}_iter{n}"
                    (folder / f"app-path-android/{name}.json").write_text(json.dumps({
                        "id": name, "runtime": runtime, "engineVersion": "v1", "task": task,
                        "timestamp": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "model": {"id": model_id, "file": "toy-Q4_0.gguf" if runtime == "llama.cpp" else "toy.litertlm",
                                  "sha256": sha["litert-lm" if runtime.startswith("litert-lm") else runtime]},
                        "device": {"systemName": "Android", "modelIdentifier": "Example"},
                        "conditions": {"contextTokens": 2048, "textCheck": {"status": "PASS", "flags": []}, "countedPass": 2,
                                       "launchID": f"{runtime}-{run}", "loadSeconds": 2, "elapsedSeconds": round(elapsed, 1),
                                       "passStartedAt": (first if n == 1 else second).isoformat() + "Z",
                                       "restBeforeSecondPassSeconds": 30, **({"restBeforePassSeconds": 30} if n == 2 else {}),
                                       "iterationIndex": n, "launchFirstEver": False, "cpuMaxFreqMHz": full,
                                       "cpuMaxFreqPassMHz": full},
                        "metrics": {"decodeTokensPerSecond": rate, "promptTokensPerSecond": 10 * rate, "coldRun": n == 1,
                                    "firstEver": False, "generatedTokenCount": 256, "promptTokenCount": 1355,
                                    "firstTokenLatencyMS": 1355 / (10 * rate) * 1000}}))
        (folder / "SESSION.json").write_text(json.dumps({"admitted": True, "reason": "anchor nominal"}))
        return folder

    def phone_order(self, folder):
        files = {sha: {"read_from": "example/toy/toy.gguf", **entry} for sha, entry in json.loads(self.bits_file.read_text()).items()}
        with patch.object(render_leaderboard, "_known_bits", return_value=(files, {})), \
                patch.object(render_leaderboard.fastest_forms, "table", return_value=[]):
            return self.cli("--report", str(folder))

    def test_a_phones_report_reads_the_second_pass_and_names_the_faster_engine(self):
        for gpu, ahead, factor in itertools.product((False, True), (0, 1), (1.3, 2.0)):
            pair = ("litert-lm-gpu", "llama.cpp-gpu") if gpu else ("litert-lm-cpu", "llama.cpp")
            speeds = [20, 20]
            speeds[ahead] *= factor
            with self.subTest(pair=pair, ahead=ahead, factor=factor):
                folder = self.two_pass_records({"litert-lm-cpu": speeds[0], "litert-lm-gpu": speeds[0], "llama.cpp": speeds[1]})
                if gpu:
                    for path in [folder / "compare.json", *(folder / "app-path-android").glob("llama.cpp*.json")]:
                        path.write_text(path.read_text().replace('"llama.cpp"', '"llama.cpp-gpu"'))
                rc, output, error = self.phone_order(folder)
                self.assertEqual(rc, 0, output + error)
                for runtime, speed in zip(pair, speeds):
                    self.assertRegex(output, rf"\| {runtime} \| \S+ \| warm \| \S+ \| {speed * 1.002:.2f} \| 3 \|")
                reply = output.split(" / ".join(pair) + ": ")[1].splitlines()[2]
                self.assertTrue(reply.startswith(f"  reply: {pair[ahead]} is faster (same bits)"), output)
                self.assertEqual("launch clock alone cannot rule out a 72 % error" in reply, factor == 1.3)

    def test_the_rest_before_the_counted_answer(self):
        for rest in (20, 25, None):
            folder = self.two_pass_records({"litert-lm-cpu": 20, "litert-lm-gpu": 20, "llama.cpp": 40})
            for path in (folder / "app-path-android").glob("*_iter2.json"):
                record = json.loads(path.read_text())
                how = record["conditions"]
                if record["runtime"] == "llama.cpp":
                    how["restBeforePassSeconds"] = rest
                    if rest is None:
                        del how["restBeforeSecondPassSeconds"]
                else:
                    del how["restBeforePassSeconds"]
                path.write_text(json.dumps(record))
            rc, output, error = self.phone_order(folder)
            self.assertEqual(rc, 0, error)
            reply = output.split("litert-lm-cpu / llama.cpp: ")[1].splitlines()[2]
            if rest == 20:
                self.assertIn("no order: different rests before the counted answer (litert-lm-cpu 30 s / llama.cpp 20 s)", reply)
            else:
                self.assertIn("llama.cpp is faster", reply)
        with patch.object(render_leaderboard, "_record_conditions", side_effect=[
                [{"restBeforePassSeconds": 60}], [{"restBeforePassSeconds": 66}]]):
            self.assertIsNone(render_leaderboard._rest_apart(("a", {}), ("b", {})))

    def test_two_close_phone_speeds_have_no_order(self):
        folder = self.two_pass_records({"litert-lm-cpu": 20.6, "litert-lm-gpu": 30, "llama.cpp": 20})
        rc, output, error = self.phone_order(folder)
        self.assertEqual(rc, 0, error)
        self.assertIn("reply: no order: no more than 10 % apart", output)

    def test_a_phone_clock_jump_cannot_hide_a_false_speed(self):
        for factor in (1, 2):
            folder = self.two_pass_records({"litert-lm-cpu": 30, "litert-lm-gpu": 30, "llama.cpp": 30})
            for path in (folder / "app-path-android").glob("llama.cpp*.json"):
                record = json.loads(path.read_text())
                how, metrics = record["conditions"], record["metrics"]
                if how["iterationIndex"] == 2:
                    start = datetime.datetime.fromisoformat(how["passStartedAt"].removesuffix("Z"))
                    how["passStartedAt"] = (start + datetime.timedelta(seconds=6.5)).isoformat() + "Z"
                metrics["promptTokensPerSecond"] *= factor
                metrics["decodeTokensPerSecond"] *= factor
                path.write_text(json.dumps(record))
            code, output, error = self.phone_order(folder)
            self.assertEqual(code, 2, output + error)
            self.assertNotIn("is faster", output)
            self.assertIn("for the first answer" if factor == 2 else "for the second answer", output)

    def test_a_single_counted_answer_that_does_not_fit_the_launch(self):
        for field in ("elapsedSeconds", "passStartedAt", "loadSeconds", "decodeTokensPerSecond"):
            with self.subTest(field=field):
                folder = self.two_pass_records({"litert-lm-cpu": 20, "litert-lm-gpu": 30, "llama.cpp": 40})
                path, = (folder / "app-path-android").glob("llama.cpp*_run2_iter2.json")
                record = json.loads(path.read_text())
                if field in record["conditions"]:
                    del record["conditions"][field]
                    why = field
                else:
                    record["metrics"][field] *= 3
                    why = "the launch clock leaves"
                path.write_text(json.dumps(record))
                rc, output, error = self.cli("--report", str(folder))
                self.assertEqual(rc, 2, output + error)
                self.assertIn(why, output)
                self.assertNotIn("is faster", output)

    def test_android_orders_carry_the_pages_clock_and_heat_notes(self):
        for start, low, initial, final, words in (
                (1, .6, "nominal", "nominal", "◇ cpu-capped, counted (long input), max drop 40.0 %"),
                (.6, .6, "nominal", "nominal", "the processor's clock was already lowered at the start"),
                (1, 1, "light", "nominal", "did not start at the heat state nominal (light)"),
                (1, 1, "nominal", "moderate", "heat at the end: moderate"),
                (1, 1, "serious", "serious", "did not start at the heat state nominal (serious)"),
                (1, 1, "nominal", "severe", "heat at the end: severe")):
            with self.subTest(words=words):
                folder = self.two_pass_records({"litert-lm-cpu": 40, "litert-lm-gpu": 30, "llama.cpp": 20})
                for path in (folder / "app-path-android").glob("llama.cpp*.json"):
                    record = json.loads(path.read_text())
                    record["metrics"].update(initialThermalState=initial, finalThermalState=final)
                    if low < 1:
                        c = record["conditions"]
                        c["protocolFlags"] = ["cpu-capped"]
                        for field in ("cpuMaxFreqMHz", "cpuMaxFreqPassMHz"):
                            for policy in c[field].values():
                                policy.update(start=start * policy["hw"], min=low * policy["hw"])
                    path.write_text(json.dumps(record))
                rc, output, error = self.phone_order(folder)
                hot = initial == "serious"
                self.assertEqual(rc, 2 if hot else 0, output + error)
                reply = output.split("litert-lm-cpu / llama.cpp: ")[1].splitlines()[2]
                self.assertIn(words, reply)
                self.assertEqual("is faster" in reply, start == 1 and initial == "nominal")
                if hot:
                    self.assertIn(f"the Android phone was already hot when a run began ({initial}), so its speeds are not a result", output.splitlines()[-1])

    def test_android_reads_the_counted_reply_even_after_a_passing_screen(self):
        for text, why in (("The phone offers the of privacy and and fast offline answers from a local model on the device.",
                           "words of the reply are out of order"), (LOOP, "reply repeats itself"), ("", "reply was empty")):
            with self.subTest(text=text):
                folder = self.two_pass_records({"litert-lm-cpu": 20, "litert-lm-gpu": 30, "llama.cpp": 40})
                for path in (folder / "app-path-android").glob("llama.cpp*_iter2.json"):
                    path.write_text(json.dumps(dict(json.loads(path.read_text()), decodedText=text)))
                rc, output, error = self.cli("--report", str(folder))
                self.assertEqual(rc, 2, output + error)
                self.assertIn(why, output)
                self.assertNotIn("is faster", output)

    def test_a_word_repeated_by_both_phone_engines(self):
        folder = self.phone_records()
        word = "the " * 80
        for path in (folder / "app-path-android").glob("*.json"):
            record = json.loads(path.read_text())
            record["metrics"].update(generatedTokenCount=256, promptTokenCount=1355)
            if record["runtime"] == "llama.cpp":
                self.llama_log(path.with_suffix(".log"), word)
            else:
                record["decodedText"] = word
            path.write_text(json.dumps(record))
        with patch.object(build_summary, "logical_model", return_value="Toy"):
            code, output, error = self.cli("--report", str(folder))
        self.assertEqual((code, error), (0, ""), output)
        self.assertEqual(output.count("the model itself repeats this word"), 3, output)
        self.assertIn("11.00", output)

    def test_phone_sitting_is_left_out_of_the_public_summary(self):
        folder = self.phone_records()
        out = self.work / "summary"
        _, count = build_summary.build_device(raw_dirs=[str(folder.parent)], out_dir=str(out))
        self.assertEqual(count, 0)
        manifest = (folder / "compare.json").read_text()
        self.assertNotIn(str(self.home), manifest)
        (folder / "compare.json").unlink()
        _, count = build_summary.build_device(raw_dirs=[str(folder.parent)], out_dir=str(out))
        self.assertEqual(count, 9)

    def test_each_ratio_has_its_two_orders(self):
        want = {f"{arm} / llama.cpp": [f"  prompt: {arm} against llama.cpp, prefill_tps", f"  reply: {arm} against llama.cpp, decode_tps"]
                for arm in ("litert-lm-gpu", "litert-lm-cpu")}
        self.assertEqual(order_lines(self, str(self.phone_records())), want)

    def test_every_default_of_a_phones_engine_line_stands_in_the_settings_table(self):
        import build_summary
        import inspect
        import phone_engines
        said = {row["makers_default"] for row in build_summary.engine_settings()}
        source = inspect.getsource(phone_engines.defaults)
        named = set(phone_engines.DEFAULTS) | set(re.findall(r'words == "([^"]+)"', source))
        self.assertGreater(len(named), 25)
        self.assertEqual(sorted(named - said), [])

    def test_phone_engine_lines_use_the_records(self):
        folder = self.phone_records()
        for path in (folder / "app-path-android").glob("*.json"):
            record = json.loads(path.read_text())
            if record["runtime"] == "llama.cpp":
                record.update(engineVersion="b12345", engineArtifact="llama-b12345-bin-android-arm64.tar.gz")
                record["conditions"].update(engineCommand="llama-cli -t 4", engineSettings={"-ub": "1024", "-fa": "auto", "-n": ["0", "256"]})
            elif record["runtime"] == "litert-lm-cpu":
                record["conditions"].update(threads=3, engineSettings={"--async": False, "--num_iterations": "1"})
            path.write_text(json.dumps(record))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (0, ""), output)
        self.assertEqual(output.count("Engines: "), 1)
        engines = output.split("Engines: ")[1]
        self.assertIn("llama.cpp b12345, maker's package, CPU threads 4, -n=0 / 256, -ub=1024", engines)
        self.assertIn("CPU threads 3, --async=false", engines)
        self.assertNotIn("-fa=", engines)
        self.assertNotIn("--num_iterations", engines)
        self.assertIn("build not recorded, CPU threads not recorded, settings not recorded", engines)

        folder = self.iphone_records({})
        for path in (folder / "device-jsonl").glob("*.json"):
            record = json.loads(path.read_text())
            if record["runtime"] == "litert-lm":
                record.update(engineVersion="v0.21.0", engineArtifact="CLiteRTLM.xcframework.zip@v0.21.0")
            elif record["runtime"] == "llama.cpp":
                record.update(engineArtifact="built from source", conditions={"threads": 6, "engineSettings": {"swa_full": False, "n_ubatch": 512}})
            else:
                record.pop("engineVersion")
            path.write_text(json.dumps(record))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (0, ""), output)
        self.assertEqual(output.count("Engines: "), 1)
        self.assertGreater(output.index("Engines: "), output.rindex("| Runtime |"))
        self.assertIn("LiteRT-LM v0.21.0, maker's package", output)
        self.assertIn("llama.cpp v1, our own build, CPU threads 6, swa_full=false", output)
        self.assertNotIn("n_ubatch=", output)
        self.assertIn("mlx-swift-lm not recorded, build not recorded", output)

    def test_phone_report_counts_the_first_launch_but_the_plan_still_lacks_a_start(self):
        folder = self.phone_records()
        raw = folder / "app-path-android"
        runtime, model, task = next(cell for cell in json.loads((folder / "compare.json").read_text())["requested_cells"]
                                    if cell[0] == "litert-lm-gpu")
        stem = f"{runtime}_{model.replace('/', '_')}_{task}"
        (raw / "session_provenance.txt").write_text(f"gate retry {runtime} {model} {task} verdict=COLLAPSE 40\n")
        for n in range(3):
            path = raw / f"{runtime}-{task}-{n}.json"
            record = json.loads(path.read_text())
            path.unlink()
            record["timestamp"] = f"2026-12-23T08:0{n}:00Z"
            if n < 2:
                (raw / f"{stem}_2026-12-23T08-0{n}-00_run{n}.json").write_text(json.dumps(record))
            record["id"] += "-first"
            record["timestamp"] = f"2026-12-23T07:0{n}:00Z"
            record["metrics"].update(decodeTokensPerSecond=25 if n < 2 else 1,
                                     initialThermalState="nominal" if n < 2 else "serious")
            (raw / f"{stem}_2026-12-23T07-0{n}-00_run{n}.json.attempt1").write_text(json.dumps(record))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (2, ""), output)
        self.assertRegex(output, r"\| litert-lm-gpu \| \S+ \| cold \| .* \| 32\.50(?: \(rough\))? \| 4 \|")
        self.assertIn("2 of the 3 starts count", output)
        self.assertIn("began-hot (1 of 5 runs)", output)

    def test_a_hot_first_capture_does_not_question_the_speed_of_the_repeat(self):
        import sitting_facts
        row = {"platform": "ios", "runtime": "litert-lm", "model_id": "org/model", "task": "short-chat", "engine_version": "v1"}
        with patch.object(compare, "ROOT", self.work), patch.object(sitting_facts, "pass_facts", return_value=[]) as facts:
            compare.doubts([(dict(row, run_flags="began-hot"), {"id": "first"}), (row, {"id": "again"})], {})
        facts.assert_called_once_with([{"id": "again"}])

    def test_phone_report(self):
        folder = self.phone_records()
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 0, error)
        # Android numbers are cold launches: the median of the three, never pooled with another folder.
        self.assertRegex(output, r"\| litert-lm-gpu \| \S+ \| cold \| 400\.00 \| 41\.00 \| 3 \| 4\.88 \| 0 fail / 3 checked")
        # llama-cli makes an empty run at load and LiteRT-LM none: the ratio says so (same-state-rule).
        self.assertIn("litert-lm-gpu / llama.cpp: prefill 4.00x, decode 3.73x (rough) (≠ first pass / after a start-up run)\n", output)
        self.assertIn("litert-lm-cpu / llama.cpp: prefill 2.00x, decode 1.91x", output)
        self.assertNotIn("litert-lm-cpu / litert-lm-gpu", output)
        self.assertRegex(output, r"\| llama\.cpp \| \S+ \| cold \| 100\.00 \| 11\.00 \(rough\) \| 3 \| 18\.18 \| 0 fail / 3 checked")
        # its three starts lie far apart: the number stands with its mark, and the last line names it
        self.assertRegex(output, r"\nEverything was measured\. (One speed is|These speeds are) rough: .*llama\.cpp on the long text, writing "
                                 r"the answer, its starts lie 18\.2 % apart.*; run it again when the phone is quiet\.\n$")
        self.assertNotIn(FASTER, output)
        with faster_forms(self.work):
            self.assertEqual(self.cli("--report", str(folder))[1].count(FASTER + "it was not measured here. The form: b99999, a made-up file."), 1)
        # The Android runner stores a llama.cpp reply without checking it: a broken one is no measurement, one off the
        # question is a number in no order, and a run whose reply cannot be read is none.
        logs = sorted((folder / "app-path-android").glob("llama.cpp-long-context-*.log"))
        for log in logs:
            self.llama_log(log, "Okay, the user wants a story about a man who is a doctor and a scientist.")
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (2, ""))
        self.assertTrue(output.splitlines()[-1].startswith(
            "Not all checks passed. llama.cpp: the reply never mentions what was asked. Its speeds are as measured but are not ranked. "),
            output)
        self.assertRegex(output, r"\| llama\.cpp \| \S+ \| cold \| 100\.00 \| 11\.00 \(rough\) \(the reply never mentions what was asked\) \| 3 \|")
        self.assertIn("reply: no order: a reply repeats itself or does not address the question", output)
        for log in logs:
            self.llama_log(log, "<pad><pad><pad><pad>")
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (2, ""))
        self.assertIn("gave a broken reply on the long text", output.splitlines()[-1])
        self.assertRegex(output, r"\| llama\.cpp \| \S+ \| cold \| — \| — \| 0 \| — \| 3 fail / 3 checked")
        self.assertNotIn(" / llama.cpp", output)
        for log in logs:
            log.unlink()
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 2)
        self.assertRegex(error, r"incomplete comparison cells: llama\.cpp \S+ long-context-1024-gen256\n$")
        self.assertNotIn(" / llama.cpp", output)
        for path in (folder / "app-path-android").glob("llama.cpp-*"):
            path.unlink()
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 2)
        self.assertIn("incomplete comparison cells: llama.cpp ", error)
        self.assertNotIn(" / llama.cpp", output)
        (folder / "SESSION.json").write_text(json.dumps({"admitted": False, "reason": "anchor-collapse"}))
        rc, _, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 2)
        self.assertIn("not admitted (anchor-collapse)", error)

    def iphone_records(self, replies, *options):
        """A finished iPhone sitting's payload folder as its runner leaves it: one app report a run in device-jsonl,
        the reply in outputSample, no text check in any file. replies: {runtime: its long-context reply}."""
        folder = self.phone_folder("iphone18pro", "ios", *options)
        (folder / "device-jsonl").mkdir()
        speeds = {"litert-lm": 60, "llama.cpp": 40, "mlx-swift": 50}
        for minute, row in enumerate(json.loads((folder / "compare.json").read_text())["rows"]):
            _, runtime, model_id, task, *opts = row.split()
            start = int(opts[-1].split("=")[1])
            prefix = "" if start == 1 else f"{start}_"
            for run in range(4):
                with (folder / "compare-starts.tsv").open("a") as ledger:
                    print(f"{start}\t{prefix}{runtime}_{task}_{run}.json", file=ledger)
                (folder / f"device-jsonl/{prefix}{runtime}_{task}_{run}.json").write_text(json.dumps({
                    "id": f"{runtime}-{task}-{start}-{run}", "runtime": runtime, "engineVersion": "v1", "task": task,
                    "schemaVersion": 1, "timestamp": f"2026-12-23T00:{minute:02d}:{run * 12:02d}Z", "model": {"id": model_id},
                    "device": {"systemName": "iOS", "modelIdentifier": "iPhone0,0"},
                    "outputSample": replies.get(runtime, "1. On-device AI answers offline, so the phone works with no "
                                                         "network. 2. It keeps private data on the device, not in a cloud. "
                                                         "3. It costs nothing per question, and its first words come sooner."),
                    "metrics": {"decodeTokensPerSecond": speeds[runtime] + run, "coldRun": run == 0,
                                "promptTokensPerSecond": 10 * speeds[runtime], "generatedTokenCount": 256,
                                "promptTokenCount": 1024 if task.startswith("native-") else 1355,
                                "contextTokensConfigured": 2048, "initialThermalState": "nominal"}}))
        (folder / "SESSION.json").write_text(json.dumps(
            {"schema": "dashboard-job-session.v1", "admitted": True, "verdict": "COMPLETED", "reason": "anchor nominal"}))
        return folder

    def test_quick_iphone(self):
        rc, output, error = self.cli("--report", str(self.iphone_records({}, "--quick")))
        self.assertEqual(rc, 0, error)
        self.assertIn(compare_starts.ONE_START, output)
        self.assertIn("too few starts", output)
        self.assertIn("400.00 | 42.00 | 1 |", output)
        self.assertNotRegex(output, r"(?:llama\.cpp|[Ll]ite[Rr][Tt]-[Ll][Mm]) is faster|times as fast as")

    def test_iphone_counts_each_start_once_and_checks_the_order_on_the_phone(self):
        folder = self.iphone_records({})
        for path in (folder / "device-jsonl").glob("*llama.cpp*.json"):
            record = json.loads(path.read_text())
            record["timestamp"] = record["timestamp"].replace("-23T", "-24T")
            # Pooling the nine warm runs gives 40. The three starts give 40, 42 and 43.
            if path.stem[-1] in "23":
                record["metrics"]["decodeTokensPerSecond"] = {"2": 42, "3": 43}.get(path.name[0], 40)
            else:
                record["metrics"]["decodeTokensPerSecond"] = 40
            path.write_text(json.dumps(record))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 0, error)
        self.assertIn("400.00 | 42.00", output)
        self.assertIn("the starts that count did not take turns", output)
        self.assertNotRegex(output, r"(llama.cpp|LiteRT-LM|litert-lm) is faster than (llama.cpp|LiteRT-LM|litert-lm)")

    def test_iphone_report_screens_the_replies(self):
        """The iPhone's runner checks no text and --no-post leaves the checker out: the report screens the folder."""
        rc, output, error = self.cli("--report", str(self.iphone_records({})))
        self.assertEqual(rc, 0, error)
        self.assertRegex(output, r"\| litert-lm \| \S+ \| warm \| 600\.00 \| 62\.00 \| 3 \| 3\.23 \| 0 fail / 12 checked")
        self.assertIn("litert-lm / llama.cpp: prefill 1.50x, decode 1.48x\n", output)
        self.assertIn("litert-lm / llama.cpp: prefill 1.50x, decode 1.48x (≠ new engine in a used process / after a "
                      "full pass)\n", output)
        # a reply to another question: the numbers stand on both tasks with the words beside them, in no order
        rc, output, error = self.cli("--report", str(self.iphone_records({
            "litert-lm": '<think>\nOkay, the user mentioned "I need to write a story about a man who is a doctor and a scientist, '
                         'and he has a dream." First I should decide where he lives, and then who the people around him are.'})))
        self.assertEqual((rc, error), (2, ""))
        self.assertIn("Not all checks passed. LiteRT-LM: the reply never mentions what was asked.", output.splitlines()[-1])
        self.assertEqual(len(re.findall(r"\| litert-lm \| \S+ \| warm \| 600\.00 \| 62\.00 \(the reply never mentions what was asked\) \| 3 \|",
                                        output)), 2)
        self.assertEqual(output.count("reply: no order: a reply repeats itself or does not address the question"), 4)
        folder = self.iphone_records({"litert-lm": "<pad>" * 30})
        (folder / "FLAGGED.txt").write_text("GATE_FAIL llama.cpp test/toy long-context-1024-gen256 retry='SPREAD 13.2'\n")
        (folder / "SESSION.json").write_text(json.dumps(
            {"schema": "dashboard-job-session.v1", "admitted": True, "verdict": "DEVICE", "reason": "anchor nominal",
             "cells_with_records": 5, "cells_expected": 6, "flagged": ["GATE_FAIL a line only the session names"]}))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (2, ""))
        tables = {re.search(r"\| (\S+-1024\S+) \|", table)[1]: table for table in output.split("\ntest/toy w8 | ")[1:]}
        text, protocol = tables["long-context-1024-gen256"], tables["native-benchmark-1024x256"]
        self.assertRegex(text, r"\| litert-lm \| \S+ \| warm \| — \| — \| 0 \| — \| 12 fail / 12 checked")
        self.assertRegex(protocol, r"\| litert-lm \| \S+ \| warm \| 600\.00 \| 62\.00 \| 3 \|")
        self.assertRegex(protocol, r"\| llama\.cpp \| \S+ \| warm \| 400\.00 \| 42\.00 \| 3 \|")
        self.assertNotIn("litert-lm / ", text)
        self.assertIn("litert-lm / llama.cpp", protocol)
        self.assertIn("gave a broken reply on the long text", output.splitlines()[-1])
        self.assertIn("Flagged: GATE_FAIL llama.cpp test/toy long-context-1024-gen256 retry='SPREAD 13.2'", output)
        self.assertIn("Flagged: GATE_FAIL a line only the session names", output)
        self.assertIn("Sitting verdict: DEVICE, 5 of 6 cells with records", output)

    def test_a_phone_s_fastest_number_that_was_not_measured_like_the_others(self):
        """The iPhone's records do not say how long LiteRT-LM's first token took. Its prompt speed has no order, so nobody is the fastest or the slowest
        at the prompt, neither in that line nor in the last one."""
        known = next(e for e in render_leaderboard._known_bits()[0].values() if e["read_from"].endswith("Qwen3-0.6B-Q8_0.gguf"))
        with patch.object(render_leaderboard, "_bits", lambda _: known):
            rc, output, error = self.cli("--report", str(self.iphone_records({})))
        self.assertEqual(rc, 0, error)
        prompt, reply, note = output.split("On the GPU, all 3 together:\n")[1].splitlines()[:3]
        self.assertEqual(prompt, "  prompt: LiteRT-LM \u203b has no order, so none is called the fastest or the slowest")
        self.assertEqual(reply, "  reply: LiteRT-LM is the fastest, llama.cpp the slowest")
        self.assertEqual(note, "  \u203b LiteRT-LM, prompt: the first word was not timed in this run")
        self.assertTrue(output.splitlines()[-1].endswith("All checks passed. On the long text, LiteRT-LM is the fastest of all 3 on the GPU at writing the answer."), output)

    def test_phone_reports_of_an_answer_in_other_words_than_the_question_s(self):
        """It has nothing against it, and it ends early: every file keeps its numbers on both tasks."""
        folder = self.iphone_records(dict.fromkeys(("litert-lm", "llama.cpp", "mlx-swift"), OTHER_WORDS))
        for path in (folder / "device-jsonl").glob("*_long-context-*.json"):
            record = json.loads(path.read_text())
            record["metrics"]["generatedTokenCount"] = 224
            path.write_text(json.dumps(record))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 0, error)
        for speeds, engine in (("600.00 | 62.00", "litert-lm"), ("400.00 | 42.00", r"llama\.cpp"), ("500.00 | 52.00", "mlx-swift")):
            self.assertRegex(output, rf"\| {engine} \| \S+ \| warm \| {speeds} \(the reply ended after 224 tokens \(limit 256\)\) \| 3 \| \S+ \| 0 fail / 12")
            self.assertRegex(output, rf"\| {engine} \| \S+ \| warm \| {speeds} \| 3 \| \S+ \| unchecked")
        folder = self.phone_records()
        for log in (folder / "app-path-android").glob("llama.cpp-long-context-*.log"):
            self.llama_log(log, OTHER_WORDS)
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 0, error)
        self.assertRegex(output, r"\| llama\.cpp \| \S+ \| cold \| 100\.00 \| 11\.00 \(rough\) \| 3 \| 18\.18 \| 0 fail / 3 checked")

    def test_the_first_text_checks_only_the_same_pairs_benchmark_prompt(self):
        known = next(e for e in render_leaderboard._known_bits()[0].values() if e["read_from"].endswith("Qwen3-0.6B-Q8_0.gguf"))
        text, native = compare.TASKS
        for timed in (False, True):
            folder = self.iphone_records({})
            for path in (folder / "device-jsonl").glob("*.json"):
                record = json.loads(path.read_text())
                m = record["metrics"]
                m.update(harnessStamp="r4+litert-one-engine", firstStepAtMostMS=16,
                         promptTokensPerSecond=1000 if record["runtime"] == "llama.cpp" else 500)
                if record["task"] == text:
                    m["promptTokensPerSecondWallClock"] = 495
                elif timed:
                    m["wallSeconds"] = 1024 / m["promptTokensPerSecond"] + 256 / m["decodeTokensPerSecond"]
                path.write_text(json.dumps(record))
            with patch.object(render_leaderboard, "_bits", lambda _: known):
                rc, output, error = self.cli("--report", str(folder))
            self.assertEqual((rc, error), (0, ""), output)
            long_text, benchmark = output.split(f"| {native} |")
            reason = "prompt: no order: the side with the higher prompt speed was not ahead with its first text"
            self.assertIn(reason, long_text)
            self.assertIn("prompt: llama.cpp is faster" if timed else f"{reason} on the long text ({text})", benchmark)
            self.assertIn("reply: litert-lm is faster", benchmark)
            self.assertIn("prompt: about the same", benchmark)

    def test_a_false_reply_clock_rules_out_the_iphone_benchmark_without_a_second_clock(self):
        folder = self.iphone_records({})
        for path in (folder / "device-jsonl").glob("llama.cpp_long-context-*.json"):
            record = json.loads(path.read_text())
            record["metrics"]["decodeTokensPerSecondWallClock"] = 20
            path.write_text(json.dumps(record))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (2, ""), output)
        benchmark = output.split(f"| {compare.TASKS[1]} |")[1]
        self.assertIn("  no order: llama.cpp on the long text: reply speed 42 by the engine's clock, 20 by the runner's", benchmark)
        self.assertIn("llama.cpp is not compared", benchmark)
        self.assertNotIn("llama.cpp the slowest", benchmark)

    def test_an_iphone_speed_that_does_not_fit_its_clock(self):
        """The time of the whole call stands in the record: as long as the engine's two times together, then twice as long."""
        for times, code in ((1, 0), (2, 2)):
            folder = self.iphone_records({})
            for path in (folder / "device-jsonl").glob("llama.cpp_native-benchmark-*.json"):
                record = json.loads(path.read_text())
                m = record["metrics"]
                m["wallSeconds"] = times * (m["promptTokenCount"] / m["promptTokensPerSecond"] + m["generatedTokenCount"] / m["decodeTokensPerSecond"])
                path.write_text(json.dumps(record))
            rc, output, error = self.cli("--report", str(folder))
            self.assertEqual((rc, error), (code, ""), output)
            self.assertEqual(output.endswith("Not all checks passed. llama.cpp on its own benchmark: its speed at reading the prompt and at writing the "
                                             "answer does not fit the time its runs took, so it is not a result.\n"), code == 2, output)

    def test_a_phone_s_row_with_a_start_too_few(self):
        """The plan's rows name no number, so the runner makes three starts. One of them leaves no record, or it built the engine's caches."""
        folder = self.phone_records()
        gone = folder / "app-path-android" / f"litert-lm-gpu-{compare.TASKS[0]}-2.json"
        text = gone.read_text()
        record = dict(json.loads(text), timestamp="2026-12-23T10:00:00Z")
        gone.write_text(json.dumps(dict(record, metrics=dict(record["metrics"], firstEver=True))))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (0, ""), output)
        self.assertNotIn("planned", output)
        self.assertRegex(output, r"\| litert-lm-gpu \| \S+ \| cold \| 400\.00 \| \S+ \| 2 \|")
        gone.unlink()
        plan = json.loads((folder / "compare.json").read_text())
        for given, last in (({}, "Not all checks passed. For LiteRT-LM (GPU) on the long text, 2 of the 3 starts count."),
                            ({"rows": [], "starts": 3}, "Not all checks passed. For LiteRT-LM (GPU) on the long text, 2 of the 3 starts count."),
                            ({"rows": [row + " runs=2" for row in plan["rows"]]}, "Everything was measured."),
                            ({"rows": []}, "Everything was measured.")):
            (folder / "compare.json").write_text(json.dumps(dict(plan, **given)))
            rc, output, error = self.cli("--report", str(folder))
            self.assertEqual((rc, error), (2 if last.startswith("Not") else 0, ""), output)
            self.assertTrue(output.splitlines()[-1].startswith(last), output.splitlines()[-1])
            self.assertIs("How many starts were planned is not on record" in output, given == {"rows": []})

    def test_a_phone_s_reply_that_nobody_can_read(self):
        """The log of one llama.cpp start is gone. Its record is there, with both speeds."""
        folder = self.phone_records()
        (folder / "app-path-android" / f"llama.cpp-{compare.TASKS[0]}-1.log").unlink()
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (2, ""), output)
        self.assertIn("1 of the 3 replies of llama.cpp on the long text is not on record, so nobody checked it.", output.splitlines()[-1])

    def test_an_iphone_run_that_left_a_record_but_did_not_count(self):
        for change in (dict(coldRun=True), dict(decodeTokensPerSecond=None, promptTokensPerSecond=None)):
            with self.subTest(change=change):
                folder = self.iphone_records({})
                path = folder / f"device-jsonl/llama.cpp_{compare.TASKS[0]}_2.json"
                record = json.loads(path.read_text())
                record["metrics"].update(change)
                path.write_text(json.dumps(record))
                rc, output, error = self.cli("--report", str(folder))
                self.assertEqual((rc, error), (2, ""), output)
                self.assertRegex(output, r"\| llama\.cpp \| \S+ \| warm \| 400\.00 \| 42\.00 \| 2 \|")
                self.assertIn("llama.cpp on the long text, start 1 is missing or incomplete.", output.splitlines()[-1])

    def test_an_iphone_start_that_left_no_record(self):
        folder = self.iphone_records({})
        for path in (folder / "device-jsonl").glob("2_llama.cpp_native-*.json"):
            path.unlink()
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (2, ""))
        self.assertIn("llama.cpp on its own benchmark, start 2 is missing", output)
        self.assertNotIn("is faster (same bits)", output)

    def test_an_iphone_s_run_that_left_no_record(self):
        folder = self.iphone_records({})
        run, *_ = sorted((folder / "device-jsonl").glob("llama.cpp_native-benchmark-*.json"))[1:]
        run.unlink()
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (2, ""), output)
        self.assertRegex(output.splitlines()[-1], r"^Not all checks passed\. llama\.cpp on its own benchmark, start 1 is missing or incomplete\.")

    def test_an_iphone_that_was_already_hot(self):
        """All runs of llama.cpp's benchmark at 45 % of their speed, so they agree with each other. The warm-up may begin hot."""
        for state, runs, code in (("serious", (0, 1, 2, 3), 2), ("critical", (3,), 2), ("serious", (0,), 0), ("fair", (0, 1, 2, 3), 0)):
            folder = self.iphone_records({}, "--quick")
            for run in runs:
                path = folder / f"device-jsonl/llama.cpp_native-benchmark-1024x256_{run}.json"
                record = json.loads(path.read_text())
                record["metrics"].update(initialThermalState=state, decodeTokensPerSecond=18 + run / 10, promptTokensPerSecond=180)
                path.write_text(json.dumps(record))
            rc, output, error = self.cli("--report", str(folder))
            self.assertEqual((rc, error), (code, ""), output)
            said = (f"Not all checks passed. llama.cpp on its own benchmark: the iPhone was already hot when a run began ({state}), so its speeds "
                    "are not a result. Let the phone cool down, then measure again.")
            self.assertEqual(output.splitlines()[-1].startswith(said), code == 2, output)
            self.assertIn("litert-lm / llama.cpp: prefill", output)     # the numbers stay in the table

    def test_a_counted_run_that_ended_hot(self):
        """The heat came during the launch: the engine's own work, so nothing is refused (test_machine_state.py has the order)."""
        folder = self.iphone_records({})
        path = folder / f"device-jsonl/llama.cpp_{compare.TASKS[1]}_2.json"
        before = self.cli("--report", str(folder))
        record = json.loads(path.read_text())
        record["metrics"]["finalThermalState"] = "serious"
        path.write_text(json.dumps(record))
        self.assertEqual((self.cli("--report", str(folder)), before[0]), (before, 0))

    def test_iphone_report_refuses_wrong_token_counts_and_names_lost_launches(self):
        folder = self.iphone_records({})
        lost = "FAIL litert-lm test/toy-litert/compiled-int8 long-context-1024-gen256 round=1"
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error, output.splitlines()[-1]), (0, "", "All checks passed."))
        (folder / "FAILURES.txt").write_text(lost + "\n")
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (2, ""))
        self.assertEqual(output.splitlines()[-1], f"Not all checks passed. A start has no number: {lost.removeprefix('FAIL ')}.")
        self.assertGreater(output.index(f"Failed: {lost}"), output.rindex("litert-lm / "))
        path = folder / "device-jsonl/llama.cpp_native-benchmark-1024x256_2.json"
        record = json.loads(path.read_text())
        record["metrics"]["promptTokenCount"] = 1000
        path.write_text(json.dumps(record))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 2)
        self.assertRegex(error, r"incomplete comparison cells: llama\.cpp \S+ native-benchmark-1024x256\n$")
        self.assertIn("no number: ran 1000x256 tokens, not 1024x256", output)
        text, protocol = (next(t for t in output.split("\ntest/toy w8 | ")[1:] if f" | {task} | " in t)
                          for task in compare.TASKS)
        self.assertIn("litert-lm / llama.cpp", text)
        self.assertNotIn("litert-lm / llama.cpp", protocol)
        self.assertIn("litert-lm / mlx-swift", protocol)

    def test_iphone_report_of_a_committed_sitting(self):
        """The iPhone sitting of 2026-10-19 without its text_screen.json, read as a comparison: its Qwen3-0.6B
        LiteRT-LM file answered off the task in 4 of 4 long-context runs."""
        name = "2026-10-19-dashboard-v1-iphone18pro-ios"
        source = Path(__file__).resolve().parents[1] / "results/raw" / name
        if not source.is_dir():
            self.skipTest(f"{source} is not in this checkout")
        folder = self.repo / "results/raw" / name
        shutil.copytree(source, folder)
        (folder / "text_screen.json").unlink()
        records = [json.loads(path.read_text()) for path in sorted((folder / "device-jsonl").glob("*Qwen3-0.6B*.json"))]
        cells = {(r["runtime"], r["model"]["id"], r["task"]) for r in records if r["task"] == "long-context-1024-gen256"}
        (folder / "compare.json").write_text(json.dumps({
            "base": "Qwen/Qwen3-0.6B", "set": "w4", "device": "iphone18pro", "platform": "ios", "files": [],
            "requested_cells": sorted(map(list, cells))}))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual((rc, error), (2, ""), output)
        self.assertRegex(output, r"\| litert-lm \| litert-community/Qwen3-0\.6B \| warm \| — \| — \| 0 \| — \| 4 fail / 4 checked")
        self.assertNotIn("litert-lm / ", output)
        self.assertIn("gave a broken reply on the long text", output.splitlines()[-1])
        self.assertEqual(output.count("Flagged: GATE_FAIL"), 9)

    def test_phone_refuses_local_files_and_private(self):
        for extra, word in ((["--file", f"llama.cpp={self.path}"], "--file"), (["--private"], "--private")):
            rc, _, error = self.cli("test/toy", "--set", "w8", "--device", "s26", "--dry-run", *extra)
            self.assertEqual(rc, 2)
            self.assertIn(word, error)

    def test_phone_needs_no_local_tool(self):
        self.no_local_tools()
        rc, output, error = self.dry("iphone18pro", "--verbose")
        self.assertEqual(rc, 0, error)
        self.assertIn("scripts/dashboard_job.py iphone18pro --cells", output)
        # An Android phone needs one thing of the user's own: the largest file it has run.
        rc, _, error = self.dry("s26", "--verbose")
        self.assertEqual(rc, 2)
        self.assertIn("BENCH_PHONE_SIZE_LINE", error)
        with patch.dict(os.environ, {"BENCH_PHONE_SIZE_LINE": str(self.size_line)}):
            rc, output, error = self.dry("s26", "--verbose")
            self.assertEqual(rc, 0, error)
            command = self.printed_command(output, "Queue")
            self.assertIn(str(self.repo / "scripts/dashboard_job.py"), command)
            self.assertNotIn("band_queue", output)
            # The real start: the job's own dry run, then the job, both from this repository.
            with patch.object(compare.sys, "platform", "darwin"), \
                    patch.object(compare.subprocess, "run", return_value=Mock(returncode=0)) as run, \
                    patch.object(compare.subprocess, "Popen", return_value=Mock(pid=7)) as popen:
                rc, output, error = self.cli("test/toy", "--set", "w8", "--device", "s26")
        self.assertEqual(rc, 0, error)
        self.assertEqual(run.call_args.args[0], [*popen.call_args.args[0], "--dry-run"])
        self.assertIn(str(self.repo / "scripts/dashboard_job.py"), popen.call_args.args[0])
        self.assertIn("The measurement runs in the background: process 7, log ", output)

    def test_phone_refuses_now(self):
        rc, _, error = self.cli("test/toy", "--set", "w8", "--device", "s26", "--dry-run", "--now")
        self.assertEqual(rc, 2)
        self.assertIn("--now", error)

    def test_submit_phone_checks_the_job_dry_run_first(self):
        plan = self.work / "plan"
        plan.mkdir()
        calls = Mock()
        calls.run.return_value = Mock(returncode=0)
        calls.Popen.return_value = Mock(pid=7)
        with patch.object(compare.sys, "platform", "darwin"), \
                patch.object(compare.subprocess, "run", calls.run), \
                patch.object(compare.subprocess, "Popen", calls.Popen):
            self.assertEqual(compare.submit_phone(["job", "s26"], plan), 7)
        # The job's dry run comes first, and the sitting starts only after it.
        self.assertEqual([name for name, *_ in calls.mock_calls], ["run", "Popen"])
        self.assertEqual(calls.run.call_args.args[0], ["job", "s26", "--dry-run"])
        self.assertEqual(calls.Popen.call_args.args[0], ["job", "s26"])
        self.assertTrue(calls.Popen.call_args.kwargs["start_new_session"])
        with patch.object(compare.sys, "platform", "darwin"), \
                patch.object(compare.subprocess, "run", return_value=Mock(returncode=5)), \
                patch.object(compare.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(ValueError, r"did not start; the job's last lines say why \(exit 5\)"):
                compare.submit_phone(["job", "s26"], plan)
        popen.assert_not_called()

    def test_a_phone_plan_for_a_reader(self):
        """No word of ours, no model that nobody asked for; and off a Mac the first line says where a phone is measured."""
        for device, name, engines in (
                ("s26", "s26", "  LiteRT-LM on the CPU: toy.litertlm from test/toy-litert, 2100 MB\n"
                               "  LiteRT-LM on the GPU: toy.litertlm from test/toy-litert, 2100 MB\n"
                               "  llama.cpp on the CPU: toy.gguf from test/toy-gguf, 0 MB\n"),
                ("iphone18pro", "iphone18pro", "  LiteRT-LM: toy.litertlm from test/toy-litert, 2100 MB\n  llama.cpp: toy.gguf from "
                                               "test/toy-gguf, 0 MB\n  MLX: test/toy-mlx-8bit, 0 MB\n")):
            with self.subTest(device=device):
                rc, output, error = self.dry(device)
                self.assertEqual((rc, error), (0, ""))
                if device == "iphone18pro":
                    engines += "\nEach file starts 3 times per task, in turns. Each start has four runs."
                self.assertEqual(output, f"test/toy with 8-bit weights, on the phone {name}\n{engines}\nNothing was measured. To "
                                         f"measure: ./bench compare test/toy --set w8 --device {device}\n")
                process = MagicMock(return_value=4711)
                with patch.object(compare, "submit_phone", process):  # the run itself says it before it starts
                    rc, output, error = self.cli("test/toy", "--set", "w8", "--device", device)
                self.assertEqual((rc, process.call_count), (0, 1), error)
                self.assertEqual(output.partition("The measurement runs in the background")[0],
                                 f"test/toy with 8-bit weights, on the phone {name}\n{engines}\n")
        self.write_size_line(pixel11pro=2_000_000_000)
        rc, output, error = self.dry("pixel11pro")
        self.assertEqual((rc, error), (2, "compare: pixel11pro: 1 runtime left on this phone; at least two are needed for a comparison\n"))
        self.assertNotRegex(output, r"(?i)sitting|anchor|dashboard|queue|Qwen")
        self.assertIn("  Left out: held on pixel11pro: test/toy-litert/toy.litertlm is 2100000000 bytes", output)
        with patch.object(compare, "on_a_mac", return_value=False):
            rc, output, _ = self.dry("s26")
            self.assertEqual(rc, 0)
            self.assertTrue(output.endswith("To measure on the Mac that has the phone on its USB cable: ./bench compare test/toy --set w8 "
                                            "--device s26\n"), output)
            with patch.object(compare, "submit_phone") as submit:
                rc, output, error = self.cli("test/toy", "--set", "w8", "--device", "s26")
            submit.assert_not_called()
        self.assertEqual((rc, output, error), (2, "", "compare: a phone is measured from a Mac, with the phone on its USB cable: type this "
                                                      "line there. Here --dry-run shows the plan\n"))


class StoppedRunTest(unittest.TestCase):
    def test_a_run_that_stopped_early_says_where_to_look_and_what_to_do(self):
        with tempfile.TemporaryDirectory() as scratch, \
                patch.object(compare, "report_campaign", side_effect=ValueError("incomplete comparison cells: mlx-swift x")):
            folder = Path(scratch).resolve()
            with self.assertRaises(ValueError) as bare:
                compare.report(folder, False)
            self.assertEqual(str(bare.exception), f"{folder.name}: incomplete comparison cells: mlx-swift x")
            (folder / "compare.log").write_text("the phone was lost\n")
            with self.assertRaisesRegex(ValueError, "stopped before its end.*compare.log has what.*again to start a new one$"):
                compare.report(folder, False)
            (folder / "artifact_hashes.json").write_text("{}")   # the run ended: what is missing is not for want of time
            with self.assertRaises(ValueError) as ended:
                compare.report(folder, False)
            self.assertEqual(str(ended.exception), str(bare.exception))


if __name__ == "__main__":
    unittest.main()

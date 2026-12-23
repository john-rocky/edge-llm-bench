"""Offline comparison CLI tests, using real model-bit and leaderboard readers."""
import contextlib
import csv
import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import tempfile
import subprocess
import sys
import time
import unittest
import urllib.error
from unittest.mock import Mock, patch

import compare
import compare_screen
import build_summary
import dashboard_job
import model_bits
import model_files
import model_list
import render_leaderboard
import run_mac_matrix
import run_linux_cpu as linux
import linux_engines
import validate_cells
from model_list_selftest import gguf, mlx as fixture_mlx


def mlx(folder, bits, group, overrides, model_type="qwen3"):
    fixture_mlx(folder, bits, group, overrides)
    config = folder / "config.json"
    config.write_text(json.dumps({**json.loads(config.read_text()), "model_type": model_type}))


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
        """This machine as someone has it who holds only the public repository: no key of a local tool is set."""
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
        self.assertEqual(len(cells), 5)
        for task in compare.TASKS:
            self.assertEqual(sum(task in line for line in cells), 2)
        self.assertEqual(cells[1:], [line for task in compare.TASKS for line in (
            f"mac litert-lm test/toy-litert/compiled-int8 {task} runs=4 cooldown=60 context-tokens=2048",
            f"mac llama.cpp test/toy-gguf/toy {task} runs=4 context-tokens=2048")])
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
        write.assert_not_called()
        self.assertEqual({p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before}, before)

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
        self.assertIn("incomplete comparison cells", error.getvalue())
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
        # 3 anchor runs, four runs for each arm/task, 180s total cooldown.
        # 30 + 320 + 60 + 160 + 120 + 180 = 870s; margin plus 180s.
        self.assertEqual(submit.call_args.args[0][submit.call_args.args[0].index("--hold-max") + 1], "1458")
        self.assertIn("3 x (10s + 8s) (history)", output)
        self.assertIn("4 x (80s + 8s) (history)", output)
        self.assertIn("4 x (15s + 8s) (history)", output)
        self.assertIn("4 x (30s + 8s) (default)", output)
        self.assertIn("Hold-max: 1458s", output)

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
                self.assertIn("requested set w8, read set w4", error)
                submit.assert_not_called()
                self.assertFalse(self.private.exists())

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
            "HF_HUB_OFFLINE=1", "ROUNDS=1", sys.executable,
            str(self.repo / "scripts/run_mac_matrix.py"), str(plan / "compare.cells"),
            "--campaign", campaign.name, "--summary-dir", str(self.private_campaign() / "summary"), "--cleanup-staged"])
        self.assertEqual(cmd[cmd.index("--lane") + 1], "fixture-lane")
        self.assertEqual(cmd[cmd.index("--hold-max") + 1], "1608")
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
                rc, output, error = self.cli("test/toy", "--dry-run")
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

    def direct(self, *args, codes=(0, 0), during=lambda: None):
        """compare.py with a stub runner that exits with `codes` -> rc, output, error, the steps in their order."""
        steps, codes = [], iter(codes)

        def step(_screen, name, command, cwd):
            self.assertEqual((name, cwd), (("dry run", "run")[len(steps)], self.repo))
            during()
            steps.append(command)
            return next(codes)

        def report(directory, private):
            self.assertFalse(private)
            steps.append(directory)

        with patch.object(compare.sys, "platform", "darwin"), patch.object(compare_screen.Screen, "step", step), \
                patch.object(compare, "report", report), patch.object(compare, "submit_queue") as submit:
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
                self.assertRegex(error, r"The whole log: \S+/compare\.log\nRun the command again\.")
                shutil.rmtree(self.private)
                _, _, error, _ = self.direct("--verbose", codes=codes)
                self.assertIn(f"the {step} ended with exit code {codes[-1]}", error)

    def test_direct_form_prints_the_table_of_a_finished_capture(self):
        """The runner fails when a file has no number; the person still gets the table with the reason."""
        self.no_local_tools()
        started = []

        def finished():
            if started:
                (self.private_record_dir() / "artifact_hashes.json").write_text("{}")
            started.append(True)

        rc, _, error, steps = self.direct("--private", codes=(0, 2), during=finished)
        self.assertEqual(rc, 2)
        self.assertEqual(steps[2:], [self.private_record_dir()])
        self.assertEqual(error, "")  # the checks' line says what is missing

    def test_direct_form_returns_two_when_the_report_refuses(self):
        self.no_local_tools()
        for flags, stream, words in (((), 1, "LiteRT-LM has no speed below: the measurement did not finish."),
                                     (("--verbose",), 2, "compare: ")):
            with patch.object(compare.sys, "platform", "darwin"), \
                    patch.object(compare_screen.Screen, "step", return_value=0):
                result = self.cli("test/toy", *flags)  # the stub writes no record
            self.assertEqual(result[0], 2)
            self.assertIn(words, result[stream])

    def mac_record(self, runtime, model, task, i, speed, revision=""):
        """One run as the Mac program writes it. It carries the full ModelInfo catalog entry and a top-level
        modelRevision. There is no model.sha256 or contentHash."""
        record = {
            "schemaVersion": 1, "id": f"{runtime}-{model['id']}-{task}-{i}", "runtime": runtime,
            "timestamp": f"2026-12-21T00:00:0{i}Z", "model": model, "modelRevision": revision, "task": task,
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

    def measured(self, *args, said={}, lost=(), looping=(), reading={}, hot=(), code=0):
        """compare.py in the foreground. A stand-in runner prints the real one's lines (its own, and `said` for a
        measurement) and writes its records, none for the `lost` ones, with the `reading` speeds of the counted runs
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
            rows = [line.split() for line in screen.detail.getvalue().splitlines() if line.startswith("mac ")]
            for number, (_, runtime, model_id, task, *options) in enumerate(rows):
                if number:
                    say("=== cooldown 30s ===\n")
                say(f"=== CELL {runtime} / {model_id} / {task} ctx=2048 runs=4 round=1 (10:00:00) ===")
                say("[HubBridge] using staged directory /x")
                for line in said.get((runtime, task), ()):
                    say(line)
                if (runtime, task) in lost:
                    with (directory / "FAILURES.txt").open("a") as stream:
                        stream.write(f"FAIL {runtime} {model_id} {task} round=1\n")
                    continue
                file = files[runtime, model_id]
                model = next((entry for entry in catalog.get(runtime, []) if entry["id"] == model_id),
                             {"id": model_id, "hfRepoId": file["repo"]})
                records = [self.mac_record(runtime, model, task, i, 100 * (number + 1) + i, file.get("revision", ""))
                           for i in range(3 if "anchor=1" in options else 4)]
                for record, speed in zip(records[1:], reading.get((runtime, task), ())):
                    record["metrics"]["promptTokensPerSecond"] = speed
                if (runtime, task) in hot:
                    for record in records:
                        record["metrics"]["initialThermalState"] = "serious"
                (directory / f"{number}.jsonl").write_text("".join(f"{json.dumps(r)}\n" for r in records))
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

    INTERNAL = re.compile(r"\b(HOLD|hold|not-job|anchor|campaigns?|cells?|gate|quarantine|sitting|pins?|pinned|DRY-RUN|"
                          r"HubBridge)\b")

    def assert_plain(self, output):
        """The words of a reader, in lines that a pipe and a file can take."""
        self.assertEqual(self.INTERNAL.findall(output.replace("2026-", "")), [])
        self.assertEqual(re.findall(r"[\x00-\x09\x0b-\x1f\x7f]", output), [])

    def test_screen_of_a_good_run(self):
        rc, output, error, log = self.measured("--private")
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        path = self.private_record_dir() / "compare.log"
        start, _, end = output.partition("1 of 5  ")
        self.assertIn("test/toy with 8-bit weights, on this Mac: Apple M4 Max, 128 GB, macOS 27.0\n"
                      "  LiteRT-LM: toy.litertlm from test/toy-litert, 2100 MB\n", start)
        self.assertIn("  MLX is left out: fixture has no MLX file\n", start)
        self.assertRegex(start, r"5 measurements, with a pause of 30 to 60 seconds .*\n.*\n"
                                r"On a quiet Mac with an M4 Max this takes about \d+ minutes; other Macs take longer\. If "
                                r"measurements have to be repeated, it can take up to 27 minutes\.\n")
        self.assertEqual([output.count(str(path)), start.count(str(path))], [2, 1])
        self.assertEqual(re.findall(r"^(\d of 5)  (.*)$", output, re.M)[1:], [
            ("2 of 5", "LiteRT-LM reads a long text and writes an answer"),
            ("3 of 5", "llama.cpp reads a long text and writes an answer"),
            ("4 of 5", "LiteRT-LM runs its own benchmark: 1,024 tokens in, 256 out"),
            ("5 of 5", "llama.cpp runs its own benchmark: 1,024 tokens in, 256 out")])
        # the speeds of the report, read by the same function
        self.assertIn("\n        Reads 2,020 and writes 202 tokens per second. About ", end)
        self.assertIn("| litert-lm | 2020.00 | 202.00 |", end)
        self.assertNotIn("repeat", end)
        self.assertLess(end.index("All checks passed: "), end.index("| Runtime |"))
        # everything, whole, in the log: the plan, and every line of the runner
        for words in ("Hold-max: ", "mac litert-lm test/toy", "Run: env ", "DRY-RUN env HOME", "=== CELL mlx-swift",
                      "[HubBridge]", "HOLD  ", "PASS 0  HOLD 1"):
            self.assertIn(words, log)

    def test_screen_of_a_repeat(self):
        gate = "=== gate: SPREAD 14.8 — quarantine + cooldown 180s, re-run once ==="
        again = "        The 3 counted runs were 14.8 % apart. Waiting 3 minutes, then measuring this file once more.\n"
        key = "llama.cpp", compare.TASKS[0]
        rc, output, error, _ = self.measured(said={key: [gate]})
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        self.assertIn(f"3 of 5  llama.cpp reads a long text and writes an answer\n{again}        Reads ", output)
        self.assertIn("All checks passed", output)
        self.assertIn("One measurement had to be repeated; only the repeat counts.", output)
        shutil.rmtree(self.private)
        failed = "GATE_FAIL llama.cpp test/toy-gguf/toy long-context-1024-gen256 first='SPREAD 14.8' retry='SPREAD 9.1' (x)"
        rc, output, error, _ = self.measured(said={key: [gate, failed]})
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        self.assertIn("The repeat was no better: the 3 counted runs were 9.1 % apart. Take its speed as a rough one.", output)
        self.assertIn("Not all checks passed.\n  For llama.cpp on the long text, the 3 counted runs were 9.1 % apart, in the "
                      "repeat too: take that speed as a rough one.\n", output)
        self.assertNotIn("All checks passed", output)

    def test_screen_of_reading_speeds_that_do_not_agree(self):
        """The writing speeds agree, so the runner repeats nothing."""
        rc, output, error, _ = self.measured(reading={("llama.cpp", compare.TASKS[0]): (1090, 1271, 1453)})
        self.assertEqual((rc, error), (0, ""))
        self.assert_plain(output)
        end = output.partition("5 of 5  ")[2]
        self.assertIn("Not all checks passed.\n  For llama.cpp on the long text, the reading speeds of the runs are 28.6 % apart: "
                      "take that reading speed as a rough one. It has no prefill ratio below.\n\n", end)
        self.assertNotIn("All checks passed", end)
        self.assertNotIn("can be compared", end)
        self.assertNotIn(" again", end)
        text, native = [line for line in end.splitlines() if line.startswith("LiteRT-LM / llama.cpp ")]
        self.assertTrue(text.endswith("): no prefill ratio (of the prefill speeds, llama.cpp's are 28.6 % apart), decode 0.67x"), text)
        self.assertTrue(native.endswith("): prefill 0.80x, decode 0.80x"), native)
        shutil.rmtree(self.private)
        rc, output, _, _ = self.measured(reading={("llama.cpp", compare.TASKS[0]): (1240, 1271, 1303)})  # 4.96 %
        self.assertEqual(rc, 0)
        self.assertIn("All checks passed: every run finished, every answer passed the text check, and the runs of each file "
                      "agree within 5 %, in reading and in writing.\n", output)
        self.assertNotIn("no prefill ratio", output)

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
        self.assertIn("Not all checks passed.\n  LiteRT-LM has no speed below: all 4 answers to the long text failed the "
                      "check for empty, repeating or off-topic text, and a fast wrong answer is not a result.\n", output)
        self.assertIn("| litert-lm | — | — | 0 | — | 4 fail / 4 checked", output)

    def test_screen_of_a_measurement_without_a_result(self):
        key = "llama.cpp", compare.TASKS[1]
        rc, output, error, _ = self.measured(said={key: ["error: could not allocate 9 GB"]}, lost=(key,), code=2)
        self.assertEqual((rc, error), (2, ""))
        self.assert_plain(output)
        self.assertIn("5 of 5  llama.cpp runs its own benchmark: 1,024 tokens in, 256 out\n        No speed: the measurement did "
                      "not finish. The program said: could not allocate 9 GB\n", output)
        self.assertIn("  llama.cpp has no speed on its own benchmark below: the measurement did not finish.\n", output)
        shutil.rmtree(self.private)
        rc, output, error, _ = self.measured(lost=(("mlx-swift", "short-chat"),))
        self.assertEqual(rc, 0, error)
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
        with patch.object(compare, "read_speed", side_effect=[ValueError("odd record")] * 5 + [None] * 9):
            rc, output, error, log = self.measured()
        self.assertEqual(log.count("compare_screen: ValueError('odd record')"), 5)
        self.assertIn("5 of 5  llama.cpp", output)

    def test_dry_run_and_fetch_for_a_reader(self):
        self.no_local_tools()
        rc, output, error = self.cli("test/toy", "--dry-run")
        self.assertEqual((rc, error), (0, ""))
        plain, _, plan = output.partition("\nThe plan, as the programs read it:\n")
        self.assert_plain(plain)
        self.assertRegex(plain, r"it can take up to \d+ minutes\.\nDisk: the model files are linked, not copied\. .*\n"
                                r"Nothing was measured\. To measure: \./bench compare test/toy --set w8\n$")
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
        self.assertEqual(error, "compare: test/typo: the Hugging Face Hub has no such model, or it is gated (HTTP 401)\n")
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
        done = subprocess.run([sys.executable, str(root / "bench"), "compare", "--dry-run"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)  # the script's own exit code
        self.assertIn("ORG/NAME is required", done.stderr)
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
        self.assertEqual(len(launches), 7)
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
        function = runner[runner.index("drop_big_caches(){"):]
        function = function[:function.index("\n}\n") + 3]
        tools, asked, named, out = (self.work / name for name in ("bin", "darwin", "named", "out"))
        for folder in (tools, asked, named, out):
            folder.mkdir()
        (tools / "getconf").write_text(f'#!/bin/sh\n[ "$1" = DARWIN_USER_TEMP_DIR ] && echo {asked}\n')
        (tools / "lsof").write_text("#!/bin/sh\nexit 1\n")
        for tool in tools.iterdir():
            tool.chmod(0o755)
        (out / "session_provenance.txt").write_text("")
        os.utime(out / "session_provenance.txt", (1, 1))
        for env, used, other in (({}, asked, named), ({"BENCH_LITERT_CACHE_DIR": str(named)}, named, asked)):
            for folder in (asked, named):
                (folder / "toy_mldrift_weight_cache.bin").write_text("weights")
                (folder / "toy_mldrift_program_cache.bin").write_text("programs")
            subprocess.run(["bash", "-euo", "pipefail", "-c", f"{function}\nrt=litert-lm\ndrop_big_caches"], check=True,
                           stdout=subprocess.PIPE, env={"PATH": f"{tools}:{os.environ['PATH']}", "OUT": str(out),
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

    def test_tracked_matrix_rows(self):
        root = Path(compare.__file__).resolve().parents[1]
        weekly = root / "matrices/rungs/m4max-k-qwen3-0.6b.cells"
        onchange = root / "matrices/dashboard-tracked-onchange-v1-mac.cells"
        expected_weekly = [line for line in weekly.read_text().splitlines() if line.startswith("mac ")]
        # The rows of the tracked block itself, whichever files the model list picks for it.
        block, in_block = [], False
        for line in onchange.read_text().splitlines():
            if line.startswith("# --- "):
                in_block = line == "# --- Qwen3.5 2B w8 ---"
            elif in_block and line.startswith("mac "):
                block.append(line)
        expected_onchange = [model_list.MAC_ANCHOR] + block
        with patch.object(compare, "ROOT", root), patch.object(model_list, "ROOT", root), \
                patch.object(model_list, "LIST", root / "models/tracked-models.json"), \
                patch.object(model_files, "BITS_FILE", root / "models/file-bits.json"), \
                patch.object(model_list, "compiled_ids", side_effect=FileNotFoundError), \
                patch.dict(os.environ, {"YS_BIN": str(self.stand_in)}):  # this checkout may have no build
            for base, expected in (("Qwen/Qwen3-0.6B", expected_weekly), ("Qwen/Qwen3.5-2B", expected_onchange)):
                with self.subTest(base=base):
                    self.assertEqual(len(expected), 7)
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
        self.assertEqual({r["text_check"] for r in rows}, {"PASS:screen", "FAIL:reply-loop"})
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

    def test_capture_and_report_mac_records(self):
        folder = self.work / "mlx"
        mlx(folder, 8, 64, {})
        (folder / "tokenizer.json").write_text("{}")
        (folder / "tokenizer_config.json").write_text("{}")
        env, args = self.queued_capture("--file", f"mlx-swift={folder}")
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
                            record["outputSample"] = "loop " * 100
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
        rc, output, error = self.cli("--report", str(copied))
        self.assertEqual(rc, 0, error)
        self.assertEqual(output.count("LiteRT-LM /"), 4)
        for task_block, task in zip(output.strip().split("\n\n"), sorted(compare.TASKS)):
            self.assertIn(task, task_block)
            for runtime in model_files.RUNTIMES:
                rows = [build_summary.as_csv_row(build_summary.device_row(
                    str(copied / f"{runtime}-{task}.jsonl"), r, {}, raw_dirs=[str(copied.parent)]))
                    for r in records if r["runtime"] == runtime and r["task"] == task]
                arm = render_leaderboard.arm_row(rows)
                expected = (f"| {runtime} | {arm['prefill']:.2f} | {arm['warm']:.2f} | "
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
        self.assertEqual(rc, 0, error)
        self.assertEqual(output.count("LiteRT-LM /"), 4)
        self.assertGreater(output.index(f"Failed: {lost}"), output.rindex("LiteRT-LM /"))
        # A native run of other token counts than the task names has no number and no ratio.
        path = copied / f"mlx-swift-{compare.TASKS[1]}.jsonl"
        whole = path.read_text()
        path.write_text(whole.replace('"generatedTokenCount": 256', '"generatedTokenCount": 64', 1))
        rc, output, error, text, native = tables()
        self.assertEqual(rc, 2)
        self.assertRegex(error, r"incomplete comparison cells: mlx-swift \S+ native-benchmark-1024x256\n$")
        self.assertIn("| mlx-swift | — | — | 0 | — | no number: ran 1024x64 tokens, not 1024x256 |", native)
        self.assertNotIn("LiteRT-LM / mlx-swift", native)
        self.assertIn("LiteRT-LM / llama.cpp", native)
        self.assertIn("LiteRT-LM / mlx-swift", text)
        path.write_text(whole)
        # A file whose replies are all broken has no number and no ratio in any task, however fast it ran.
        litert = {r["id"] for r in records if (r["runtime"], r["task"]) == ("litert-lm", compare.TASKS[0])}
        self.write_screen(copied, [r for r in records if r["task"] == compare.TASKS[0]], failed | litert)
        rc, output, error, text, native = tables()
        self.assertEqual(rc, 2)
        self.assertIn("| litert-lm | — | — | 0 | — | 4 fail / 4 checked", text)
        self.assertIn("| litert-lm | — | — | 0 | — | no number: long-context-1024-gen256 has 4 fail / 4 checked |", native)
        self.assertNotIn("LiteRT-LM /", output)
        self.assertRegex(native, r"\| llama\.cpp \| \d+\.\d\d \| \d+\.\d\d \| 3 \|")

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

    def test_unsupported_pte(self):
        pte = self.work / "model.pte"
        pte.touch()
        rc, _, error = self.cli("test/toy", "--file", f"executorch={pte}", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertIn("ExecuTorch .pte is currently unsupported", error)

    def write_screen(self, campaign, records, failures):
        cells = {}
        for record in records:
            runs = cells.setdefault(build_summary.cell_key_of(record), {"run_rules": {}})["run_rules"]
            runs[record["id"]] = ["reply-loop"] if record["id"] in failures else []
        (campaign / "text_screen.json").write_text(json.dumps({"schema": "text-screen.v1", "cells": cells}))

    def report_fixture(self):
        # These report tests exercise one task's aggregates and pairing rules.
        with patch.object(compare, "submit_queue", return_value="queued"), \
                patch.object(compare, "TASKS", compare.TASKS[:1]):
            rc, _, err = self.cli("test/toy", "--private")
        self.assertEqual(rc, 0, err)
        campaign = self.private_record_dir()
        manifest = json.loads((campaign / "compare.json").read_text())
        all_records, failures, hashes = [], set(), {}
        for file in manifest["files"]:
            factor = 2 if file["runtime"] == "litert-lm" else 1
            records = []
            for i, (prefill, decode, cold, fail) in enumerate([
                (999, 999, True, False), (147, 20, False, False),
                (153, 40, False, False), (999, 999, False, True)]):
                records.append({"id": f"{file['runtime']}-{i}", "timestamp": f"2026-12-01T00:00:0{i}Z",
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

    def test_report_uses_arm_row(self):
        campaign = self.report_fixture()
        (self.private / "unprepared/raw/unprepared").mkdir(parents=True)
        with patch.object(render_leaderboard, "arm_row", wraps=render_leaderboard.arm_row) as arm:
            rc, output, error = self.cli("--report", "--private")
        self.assertEqual(rc, 0, error)
        self.assertEqual(arm.call_count, 2)
        self.assertIn("| litert-lm | 300.00 | 60.00 | 2 | 66.67 | 1 fail / 4 checked", output)
        self.assertIn("| llama.cpp | 150.00 | 30.00 | 2 | 66.67 | 1 fail / 4 checked", output)
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        self.assertIn("body 8, head 8, embedding 8", output)
        self.assertIn("test/toy-litert/toy.litertlm", output)
        rc, direct, err = self.cli("--report", str(campaign))
        self.assertEqual(rc, 0, err)
        self.assertEqual(output, direct)

    def test_report_requires_text_screen_for_text_measurements(self):
        campaign = self.report_fixture()
        (campaign / "text_screen.json").unlink()
        rc, _, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2)
        self.assertIn("incomplete comparison cells", error)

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
        self.assertEqual(rc, 0, error)
        self.assertIn("| litert-lm | 51.00 | 21.00 | 13 | 23.50 | 3 fail / 19 checked (test-flag)", output)
        self.assertIn("| llama.cpp | 17.00 | 7.00 | 13 | 23.50 | 3 fail / 19 checked (test-flag)", output)
        self.assertIn("prefill 3.00x, decode 3.00x", output)

    def test_report_and_completion_leave_out_hot_runs(self):
        campaign = self.report_fixture()
        path = campaign / "llama.cpp.jsonl"
        original = [json.loads(line) for line in path.read_text().splitlines()]
        for hot, expected_rc in (({"llama.cpp-2"}, 0), ({r["id"] for r in original}, 2)):
            with self.subTest(hot=sorted(hot)):
                records = [{**r, "metrics": {**r["metrics"], "initialThermalState": "serious"}}
                           if r["id"] in hot else r for r in original]
                path.write_text("\n".join(map(json.dumps, records)) + "\n")
                rc, output, error = self.cli("--report", str(campaign))
                self.assertEqual(rc, expected_rc, error)
                if expected_rc == 0:
                    self.assertIn("| llama.cpp | 147.00 | 20.00 | 1 |", output)
                    self.assertIn("prefill 2.04x, decode 3.00x", output)
                else:
                    self.assertIn("incomplete comparison cells: llama.cpp", error)
                    self.assertNotIn("| llama.cpp |", output)
                    self.assertNotIn("LiteRT-LM /", output)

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
        self.assertEqual(rc, 0, error)
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        for directory in (campaign.parent, self.private_campaign(), campaign / "missing"):
            with self.subTest(directory=directory):
                rc, output, error = self.cli("--report", str(directory))
                self.assertEqual(rc, 2)
                self.assertIn("campaign directory containing compare.json", error)
                self.assertEqual(output, "")
        (campaign / "compare.json").unlink()
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2)
        self.assertIn("campaign directory containing compare.json", error)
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
        self.assertIn("llama.cpp", error)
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
                self.assertIn("llama.cpp", error)
                self.assertIn("| litert-lm |", output)
                self.assertNotIn("| llama.cpp |", output)
        path.write_text(json.dumps(original))
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 0, error)
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        path.unlink()
        rc, _, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2)
        self.assertIn("incomplete comparison cells", error)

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
                self.assertIn("llama.cpp", error)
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
        self.assertEqual(rc, 0, error)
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
                self.assertEqual(rc, 2 if "task" in change else 0, error)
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
        self.assertEqual(rc, 0, error)
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        for field, change in (("parameters", {"maxTokens": 128}), ("parameters", {"temperature": 0.5}),
                              ("parameters", {"topP": 0.5}), ("conditions", {"thinking": True}),
                              ("conditions", {"chatTemplate": "builtin"}), ("conditions", {"sampler": "other"})):
            with self.subTest(change=change):
                records = [{**r, field: {**r[field], **change}} for r in original]
                path.write_text("\n".join(map(json.dumps, records)) + "\n")
                rc, output, error = self.cli("--report", str(campaign))
                self.assertEqual(rc, 0, error)
                self.assertIn("| litert-lm |", output)
                self.assertIn("| llama.cpp |", output)
                self.assertNotIn("LiteRT-LM /", output)
        records = [{**r, "conditions": {**r["conditions"], "chatTemplate": "bare"}} for r in original]
        path.write_text("\n".join(map(json.dumps, records)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2, error)
        self.assertIn("llama.cpp", error)
        self.assertNotIn("| llama.cpp |", output)
        self.assertNotIn("LiteRT-LM /", output)

    def test_report_refuses_manifest_free_catalog_labels(self):
        campaign = self.report_fixture()
        (campaign / "compare.json").unlink()
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2)
        self.assertIn("campaign directory containing compare.json", error)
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
        self.assertIn("llama.cpp", error)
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
                    # Without a passing reply the file has no number in its other task either.
                    no_reply = bad_task == compare.TASKS[0] and (case == "missing" or case.endswith("text"))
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
                    expected = "incomplete comparison cells: " + ", ".join(sorted(missing))
                    self.assertEqual(error.getvalue().strip(), "run_mac_matrix: " + expected)
                    rc, _, error = self.cli("--report", str(directory))
                    self.assertEqual(rc, 2)
                    self.assertTrue(error.strip().endswith(expected), error)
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
                    rc, _, error = self.cli("--report", str(directory))
                    self.assertEqual(rc, 2)
                    self.assertIn("litert-lm", error)
                    self.assertIn("llama.cpp", error)
                finally:
                    shutil.rmtree(self.private_campaign())

    def on_linux(self, here=True):
        """This machine as a Linux x86-64 one, or as another."""
        for p in (patch.object(linux, "on_linux", return_value=here), patch.object(linux, "cpu_name", return_value="Example CPU"),
                  patch.object(linux_engines, "LITERT_PYTHON", (3, 9))):
            p.start()
            self.addCleanup(p.stop)

    def test_linux_cpu_for_a_reader(self):
        """No word of ours to type or to read, and every refusal comes before a download."""
        self.on_linux()
        rc, output, error = self.cli("test/toy", "--device", "linux-cpu", "--dry-run")
        self.assertEqual((rc, error), (0, ""))
        plain, _, plan = output.partition("\nThe plan, as the programs read it:\n")
        self.assert_plain(plain)
        self.assertTrue(plain.startswith(
            "test/toy with 8-bit weights, on this CPU: Example CPU\n"
            f"  LiteRT-LM {linux_engines.releases()['litert-lm']['tag']}: toy.litertlm from test/toy-litert, 2100 MB\n"), plain)
        self.assertIn("  MLX is left out: fixture has no MLX file\n", plain)
        self.assertIn("\n3 measurements. Each file runs 4 times per measurement.", plain)
        self.assertNotIn("Mac", plain)
        self.assertIn("Nothing was measured. To measure: ./bench compare test/toy --set w8 --device linux-cpu\n", plain)
        self.assertIn("linux-cpu llama.cpp ", plan)
        with patch.object(compare, "missing_models", side_effect=lambda files, _anchor: files[:1]), \
                patch.object(compare, "fetch_published") as fetch:
            rc, output, error = self.cli("test/toy", "--device", "linux-cpu")
            self.assertEqual((rc, error), (2, "compare: 1 model file (2100 MB) is not here yet. Download first: "
                                              "./bench compare test/toy --set w8 --device linux-cpu --fetch\n"))
            self.assert_plain(output)
            with patch.object(linux_engines, "LITERT_PYTHON", (99, 1)):
                rc, _, error = self.cli("test/toy", "--device", "linux-cpu", "--fetch")
            self.assertEqual(rc, 2)
            self.assertRegex(error, r"^compare: LiteRT-LM on Linux needs Python 99\.1 or newer and this is \d\.\d+\. Install a newer "
                                    r"one and put its name first: python99\.1 \./bench compare test/toy --set w8 --device linux-cpu\n$")
            fetch.assert_not_called()
        with patch.object(compare, "missing_models", return_value=[]):
            rc, output, error = self.cli("test/toy", "--device", "linux-cpu", "--fetch")
        self.assertEqual((rc, error), (0, ""))
        self.assertTrue(output.endswith("All model files are here.\nTo measure: ./bench compare test/toy --set w8 --device linux-cpu\n"))
        self.on_linux(False)
        rc, _, error = self.cli("test/toy", "--device", "linux-cpu")
        self.assertEqual((rc, error), (2, "compare: linux-cpu measures on Linux x86-64 only; use --dry-run here\n"))
        self.assertFalse(self.private.exists())

    def test_linux_cpu_dry_run_lists_cells(self):
        with patch.object(compare, "queue_command", side_effect=AssertionError):
            rc, output, error = self.cli("test/toy", "--device", "linux-cpu", "--private", "--dry-run")
        self.assertEqual(rc, 0, error)
        cells = [line for line in output.splitlines() if line.startswith("linux-cpu ")]
        self.assertEqual(cells, [
            "linux-cpu llama.cpp test/toy-gguf/toy long-context-1024-gen256 runs=4 context-tokens=2048",
            "linux-cpu litert-lm test/toy-litert/compiled-int8 native-benchmark-1024x256 runs=4 cooldown=60 "
            "context-tokens=2048",
            "linux-cpu llama.cpp test/toy-gguf/toy native-benchmark-1024x256 runs=4 context-tokens=2048"])
        self.assertIn("litert-lm: no long-context-1024-gen256 row on Linux", output)
        self.assertIn("run_linux_cpu.py", output)
        self.assertNotIn("anchor=", output)
        self.assertFalse(self.private.exists())
        with patch.object(linux_engines, "releases", return_value={"llama.cpp": linux_engines.releases()["llama.cpp"]}):
            rc, output, error = self.cli("test/toy", "--device", "linux-cpu", "--private", "--dry-run")
        self.assertEqual(rc, 0, error)
        self.assertIn("litert-lm: no Linux CPU arm; left out", output)

    def test_linux_cpu_private_capture_and_report(self):
        pins = linux_engines.releases()
        self.on_linux()
        device = dict(modelIdentifier="Example CPU", systemVersion="6.8", physicalCores=6)
        conditions = dict(cpuThreads=3, cpusAllowedList="1,3,5", contextTokens=2048)
        answer = ("A phone can run an on-device AI model to interpret a spoken command "
                  "without sending any recordings to a cloud service.")
        calls, launches = [], []

        def responses(sock, route, payload=None):
            if route == "/health":
                return {"status": "ok"}
            i = len(calls) % 4
            calls.append(payload)
            native = route == "/completion"
            self.assertFalse(payload["cache_prompt"])
            if native:
                self.assertEqual(len(payload["prompt"]), 1024)
                self.assertTrue(payload["ignore_eos"])
            else:
                self.assertEqual(payload["messages"][0]["content"], linux.PROMPT)
                self.assertEqual(payload["chat_template_kwargs"], {"enable_thinking": False})
            return {"choices": [{"message": {"content": "" if i == 2 else answer}}],
                    "timings": {"prompt_n": 1024 if native else 1355, "predicted_n": 256,
                                "prompt_per_second": [1, 200, 999, 300][i],
                                "predicted_per_second": [1, 20, 99, 30][i], "cache_n": 0}}

        def package(cmd, **kwargs):
            launches.append(cmd)
            self.assertEqual(cmd[:5], ["taskset", "-c", "1,3,5", sys.executable, str(linux.INSTRUMENT)])
            options = dict(zip(cmd[5::2], cmd[6::2]))
            self.assertTrue(Path(options.pop("--model")).is_file())
            self.assertEqual(options, {"--threads": "3", "--context": "2048", "--prefill": "1024", "--decode": "256",
                                       "--runs": "4"})
            self.assertEqual(kwargs["env"]["PYTHONPATH"], "package")
            rows = [{"last_prefill_token_count": 1024, "last_prefill_tokens_per_second": p,
                     "last_decode_token_count": 256, "last_decode_tokens_per_second": d,
                     "time_to_first_token_in_second": 0.5} for p, d in ((2, 2), (600, 60), (900, 90), (600, 60))]
            return subprocess.CompletedProcess(cmd, 0, "".join(
                ["VERBOSE: Replacing 9 out of 9 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 1 "
                 "partitions for subgraph 0 (decode).\n", *(linux.RUN_MARK + json.dumps(row) + "\n" for row in rows)]))

        def install(runtime, asset, directory):
            self.assertEqual(asset, pins[runtime])
            return Path({"llama.cpp": "llama-server", "litert-lm": "package"}[runtime]), asset["tag"]

        def step(screen, name, command, _cwd):
            """The runner of the printed command, in this process."""
            root = self.private_campaign()
            args = command[3:]
            self.assertEqual((name, command[2], args), ("run", str(Path(linux.__file__).resolve()),
                                                        [str(root / "plans/compare.cells"), "--campaign", root.name]))
            self.assertEqual(len(linux.read_cells(Path(args[0]))), 3)
            self.assertTrue((root / "plans/models").is_dir())
            with contextlib.redirect_stdout(io.StringIO()) as printed:
                code = linux.main(args)
            self.assertFalse((root / "plans/models").exists())
            for line in printed.getvalue().splitlines(True):
                screen.write(line.encode())
            return code

        with patch.object(linux, "machine", return_value=(device, conditions)), \
                patch.object(compare, "queue_command", side_effect=AssertionError), \
                patch.object(compare_screen.Screen, "step", step), \
                patch.object(linux_engines, "install", side_effect=install), \
                patch.object(linux, "request", side_effect=responses), \
                patch.object(linux, "run_cli", side_effect=package), \
                patch.object(linux, "gate", return_value={"loadAverage": [1, 2, 3]}) as gate, \
                patch.object(linux.time, "sleep") as pause, \
                patch.object(linux, "Popen") as launch:
            launch.return_value.poll.return_value = None
            rc, output, error = self.cli("test/toy", "--device", "linux-cpu")
            self.assertEqual((rc, error), (0, ""))
            self.assertTrue(self.path.is_file())
            for call in launch.call_args_list:
                self.assertEqual(call.args[0][:3], ["taskset", "-c", "1,3,5"])
            self.assertEqual((launch.call_count, len(launches), gate.call_count), (2, 1, 3))
            self.assertIn(60, [call.args[0] for call in pause.call_args_list])  # the heavy file's cooldown
            # A second run of the same campaign is refused.
            root = self.private_campaign()
            self.assertEqual(linux.main([str(root / "plans/compare.cells"), "--campaign", root.name]), 2)
        directory = self.private_record_dir()
        self.assert_plain(output)
        self.assertIn("1 of 3  llama.cpp reads a long text and writes an answer\n        Reads 250 and writes 25 tokens per second.\n"
                      "2 of 3  LiteRT-LM runs its own benchmark: 1,024 tokens in, 256 out\n        Reads 600 and writes 60 tokens per "
                      "second.\n3 of 3  llama.cpp runs its own benchmark: 1,024 tokens in, 256 out\n", output)
        self.assertIn("1 of the 4 answers of llama.cpp on the long text failed the text check. Those runs are not counted.", output)
        self.assertIn("LiteRT-LM / llama.cpp ", output)
        self.assertTrue(output.endswith(f"Everything the programs printed is in {directory / 'compare.log'}\n"))
        log = (directory / "compare.log").read_text()
        self.assertIn("run_linux_cpu.py", log)
        self.assertNotIn("mlx-swift", log.split("Cells")[1])
        self.assertFalse((directory / "text_screen.json").exists())
        records = [r for _, r, _ in run_mac_matrix.campaign_records(directory)]
        self.assertEqual(len(records), 12)
        for runtime, task in (("litert-lm", linux.NATIVE), ("llama.cpp", linux.NATIVE), ("llama.cpp", linux.TEXT)):
            runs = [r for r in records if (r["runtime"], r["task"]) == (runtime, task)]
            self.assertEqual([r["metrics"]["coldRun"] for r in runs], [True, False, False, False])
        self.assertEqual(len(run_mac_matrix.captured_hashes(directory)), 12)
        for record in records:
            self.assertEqual(record["schemaVersion"], 1)
            self.assertEqual(record["platform"], "linux")
            self.assertEqual(record["conditions"]["loadAverage"], [1, 2, 3])
            self.assertEqual(record["conditions"]["cpuThreads"], 3)
            self.assertEqual(record["engineVersion"], pins[record["runtime"]]["tag"])
            self.assertEqual(record["engineArtifact"], "sha256:" + pins[record["runtime"]]["artifact_sha256"])
            self.assertEqual("textCheck" in record["conditions"], record["task"] == linux.TEXT)
        self.assertEqual({r["conditions"]["ynnpackRequested"] for r in records if r["runtime"] == "litert-lm"}, {"default"})
        checks = [r["conditions"]["textCheck"]["status"] for r in records if r["task"] == linux.TEXT]
        self.assertEqual(checks, ["PASS", "PASS", "FAIL", "PASS"])
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual(rc, 0, error)
        self.assertIn("linux Example CPU", output)
        self.assertIn("| llama.cpp | 250.00 | 25.00 | 2 | 40.00 | 1 fail / 4 checked", output)
        # Warm runs only, on both sides of the ratio.
        self.assertIn("| llama.cpp | 300.00 | 30.00 | 3 |", output)
        self.assertIn("| litert-lm | 600.00 | 60.00 | 3 | 50.00 | unchecked", output)
        ratio, = [line for line in output.splitlines() if line.startswith("LiteRT-LM / ")]
        self.assertTrue(ratio.startswith("LiteRT-LM / llama.cpp "), ratio)
        self.assertTrue(ratio.endswith("): no prefill ratio (of the prefill speeds, LiteRT-LM's are 50.0 % apart and llama.cpp's are "
                                       "266.3 % apart), decode 2.00x"), ratio)
        self.assertFalse((self.repo / "results").exists())
        # What the table cannot show stands under it.
        self.assertTrue(output.endswith(
            "litert-lm: its replies are not checked on Linux, it runs the benchmark task only.\n"
            "Sampler of the benchmark task: litert-lm engine-default, llama.cpp greedy.\n"), output)
        # llama.cpp's replies all broken: no number and no ratio on the benchmark task either.
        path = directory / f"llama.cpp-{linux.TEXT}.jsonl"
        runs = [json.loads(line) for line in path.read_text().splitlines()]
        for run in runs:
            run["conditions"]["textCheck"] = {"status": "FAIL", "flags": ["text-repetition-loop"]}
        path.write_text("\n".join(map(json.dumps, runs)) + "\n")
        rc, output, error = self.cli("--report", str(directory))
        self.assertEqual(rc, 2)
        self.assertIn("| llama.cpp | — | — | 0 | — | no number: long-context-1024-gen256 has 4 fail / 4 checked |", output)
        self.assertIn("| litert-lm | 600.00 | 60.00 | 3 | 50.00 | unchecked", output)
        self.assertNotIn("LiteRT-LM / ", output)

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
        self.assertIn(f"llama.cpp b13368: {self.path}", output)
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
        self.catalog.write_text(model_list.catalog({**data, "models": [self.model]}, known))
        catalog = patch.object(model_list, "CATALOG", self.catalog)
        catalog.start()
        self.addCleanup(catalog.stop)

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

    def dry(self, device):
        with patch.object(compare, "submit_phone") as submit, patch.object(compare, "submit_queue") as queue:
            rc, output, error = self.cli("test/toy", "--set", "w8", "--device", device, "--dry-run")
        submit.assert_not_called()
        queue.assert_not_called()
        return rc, output, error

    def test_android_rows_are_the_model_lists_rows_for_the_device(self):
        anchor, block = self.list_block("android")
        self.assertEqual(len(block), 3)  # LiteRT-LM CPU and GPU, llama.cpp; no MLX on Android
        self.assertTrue(all("exclude-on=pixel8a:" in row for row in block))
        rc, output, error = self.dry("s26")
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
        rc, output, error = self.dry("pixel8a")
        self.assertEqual(rc, 2)
        # A device that cannot hold every file of the set is excluded from all its rows (model_list.platform_rows).
        self.assertIn("0 runtime left", error)
        for row in block:
            self.assertIn(f"not run on pixel8a (model list: file-over-this-device-limit-models-tracked-models-json): "
                          f"{row}", output)

    def test_size_line_holds_a_file_before_queueing(self):
        self.write_size_line(pixel11pro=2_000_000_000)
        rc, output, error = self.dry("pixel11pro")
        self.assertEqual(rc, 2)
        self.assertIn("held on pixel11pro: test/toy-litert/toy.litertlm is 2100000000 bytes, above the phone's size "
                      "line of 2000000000 bytes", output)
        self.assertIn("1 runtime left", error)
        self.write_size_line(pixel11pro=2_754_166_784)
        rc, output, error = self.dry("pixel11pro")
        self.assertEqual(rc, 0, error)
        self.assertNotIn("held on", output)

    def test_android_without_a_size_line_queues_nothing(self):
        self.size_line.write_text("s26\t4535463776\tx\n")
        rc, _, error = self.dry("pixel8a")
        self.assertEqual(rc, 2)
        self.assertIn("pixel8a: no readable size line", error)

    def test_android_size_line_is_named_by_this_machine(self):
        paths = self.work / "local-paths.json"
        with patch.dict(os.environ), patch.object(dashboard_job, "LOCAL_PATHS", str(paths)):
            del os.environ["BENCH_PHONE_SIZE_LINE"]
            rc, _, error = self.dry("s26")
            self.assertEqual(rc, 2)
            self.assertEqual(len(error.splitlines()), 1)
            for words in ("nothing is queued", "BENCH_PHONE_SIZE_LINE", '"phone_size_line" in ops/local-paths.json'):
                self.assertIn(words, error)
            # The iPhone's limit is the model list's: it needs no table.
            self.assertEqual(self.dry("iphone18pro")[0], 0)
            paths.write_text(json.dumps({"phone_size_line": str(self.size_line)}))
            rc, output, error = self.dry("s26")
            self.assertEqual(rc, 0, error)
            self.assertIn(f"Size line s26: 4535463776 bytes ({self.size_line})", output)

    def test_iphone_rows_and_catalog(self):
        anchor, block = self.list_block("ios")
        self.assertEqual(len(block), 6)  # three runtimes, two tasks
        rc, output, error = self.dry("iphone18pro")
        self.assertEqual(rc, 0, error)
        self.assertEqual([line[2:] for line in output.splitlines() if line.startswith("  ios ")], block)
        self.assertEqual([line for line in output.splitlines() if line.startswith("ios ")], [anchor, *block])
        self.assertIn("ios litert-lm test/toy-litert/compiled-int8 long-context-1024-gen256 runs=4", output)
        self.assertIn("ios llama.cpp test/toy-gguf/toy long-context-1024-gen256 runs=4", output)
        queue = next(line for line in output.splitlines() if line.startswith("Queue: "))
        self.assertNotIn("BENCH_EXTRA_CATALOG", queue)
        self.assertIn("dashboard_job.py iphone18pro --cells", queue)

    def test_iphone_row_whose_id_the_app_cannot_resolve_is_held(self):
        catalog = json.loads(self.catalog.read_text())
        catalog["llama.cpp"] = [entry for entry in catalog["llama.cpp"] if entry["id"] != "test/toy-gguf/toy"]
        self.catalog.write_text(json.dumps(catalog))
        _, block = self.list_block("ios")
        rc, output, error = self.dry("iphone18pro")
        self.assertEqual(rc, 0, error)
        cells = [line for line in output.splitlines() if line.startswith("ios ")]
        self.assertEqual(cells[1:], [row for row in block if " llama.cpp " not in row])
        self.assertIn("held on iphone18pro: the app's catalogs (compiled, extra-catalog.json) have no llama.cpp id "
                      "test/toy-gguf/toy", output)

    def test_iphone_ids_resolve_per_runtime(self):
        # The app adds extra entries per runtime: a llama.cpp id under litert-lm does not resolve a llama.cpp row.
        catalog = json.loads(self.catalog.read_text())
        moved = [entry for entry in catalog["llama.cpp"] if entry["id"] == "test/toy-gguf/toy"]
        catalog["llama.cpp"] = [entry for entry in catalog["llama.cpp"] if entry not in moved]
        catalog.setdefault("litert-lm", []).extend(moved)
        self.catalog.write_text(json.dumps(catalog))
        rc, output, error = self.dry("iphone18pro")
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
        rc, output, error = self.dry("iphone18pro")
        self.assertEqual(rc, 0, error)
        self.assertEqual([line for line in output.splitlines() if line.startswith("ios ")][1:], block)
        self.assertNotIn("BENCH_EXTRA_CATALOG", next(line for line in output.splitlines() if line.startswith("Queue: ")))
        for cells in ("matrices/dashboard-tracked-onchange-v1-ios.cells",
                      "./matrices/dashboard-tracked-onchange-v1-ios.cells"):
            schedule.write_text(json.dumps({"devices": {"iphone18pro": {"parts": [
                {"tag": "k", "cells": cells, "extra_catalog": "models/own-catalog.json"}]}}}))
            rc, output, error = self.dry("iphone18pro")
            self.assertEqual(rc, 0, error)
            self.assertEqual([line for line in output.splitlines() if line.startswith("ios ")][1:],
                             [row for row in block if " mlx-swift " not in row])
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
        self.assertEqual([line for line in (plan / "compare.cells").read_text().splitlines()
                          if line.startswith("ios ") and "anchor=1" not in line], block)
        manifest = json.loads((plan / "compare.json").read_text())
        self.assertEqual((manifest["device"], manifest["rows"]), ("iphone18pro", block))
        self.assertIn("Sitting pid: 4242", output)
        self.assertFalse((self.repo / "results").exists())

    def phone_folder(self, device, platform):
        """A started sitting's payload folder: compare's manifest put there by the job."""
        with patch.object(compare, "submit_phone", return_value=1) as submit:
            rc, _, error = self.cli("test/toy", "--set", "w8", "--device", device)
        self.assertEqual(rc, 0, error)
        command, plan = submit.call_args.args
        self.assertEqual(command[command.index("--comparison") + 1], str(plan / "compare.json"))
        campaign = f"results/raw/2026-12-23-dashboard-v1-{device}-{command[command.index('--suffix') + 1]}-{platform}"
        with patch.object(dashboard_job, "ROOT", str(self.repo)):
            dashboard_job.mark_comparison(campaign, plan / "compare.json")
        return self.repo / campaign

    def llama_log(self, path, reply):
        path.write_text("===ENGINE_OUTPUT===\n\n> [0] Lorem ipsum dolor sit amet ... (truncated)\n\n"
                        f"{reply}\n\n[ Prompt: 108.5 t/s | Generation: 28.4 t/s ]\n\nExiting...\nEXIT_CODE=0\n")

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
                    "conditions": {"textCheck": {"status": "PASS", "flags": []}} if runtime != "llama.cpp" else {},
                    "metrics": {"decodeTokensPerSecond": speeds[runtime] + run, "coldRun": True,
                                "promptTokensPerSecond": 10 * speeds[runtime]}}))
        (folder / "SESSION.json").write_text(json.dumps({"admitted": True, "reason": "anchor nominal"}))
        return folder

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

    def test_phone_report(self):
        folder = self.phone_records()
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 0, error)
        # Android numbers are cold launches: the median of the three, never pooled with another folder.
        self.assertRegex(output, r"\| litert-lm-gpu \| \S+ \| cold \| 400\.00 \| 41\.00 \| 3 \| 4\.88 \| 0 fail / 3 checked")
        self.assertIn("litert-lm-gpu / llama.cpp: prefill 4.00x, decode 3.73x", output)
        self.assertIn("litert-lm-cpu / llama.cpp: prefill 2.00x, decode 1.91x", output)
        self.assertNotIn("litert-lm-cpu / litert-lm-gpu", output)
        self.assertRegex(output, r"\| llama\.cpp \| \S+ \| cold \| 100\.00 \| 11\.00 \| 3 \| 18\.18 \| 0 fail / 3 checked")
        # The Android runner stores a llama.cpp reply without checking it: a reply off the task is no measurement,
        # and neither is a run whose reply cannot be read.
        logs = sorted((folder / "app-path-android").glob("llama.cpp-long-context-*.log"))
        for log in logs:
            self.llama_log(log, "Okay, the user wants a story about a man who is a doctor and a scientist.")
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 2)
        self.assertRegex(error, r"incomplete comparison cells: llama\.cpp \S+ long-context-1024-gen256\n$")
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

    def iphone_records(self, replies):
        """A finished iPhone sitting's payload folder as its runner leaves it: one app report a run in device-jsonl,
        the reply in outputSample, no text check in any file. replies: {runtime: its long-context reply}."""
        folder = self.phone_folder("iphone18pro", "ios")
        (folder / "device-jsonl").mkdir()
        speeds = {"litert-lm": 60, "llama.cpp": 40, "mlx-swift": 50}
        for runtime, model_id, task in json.loads((folder / "compare.json").read_text())["requested_cells"]:
            for run in range(4):
                (folder / f"device-jsonl/{runtime}_{task}_{run}.json").write_text(json.dumps({
                    "id": f"{runtime}-{task}-{run}", "runtime": runtime, "engineVersion": "v1", "task": task,
                    "schemaVersion": 1, "timestamp": f"2026-12-23T00:00:0{run}Z", "model": {"id": model_id},
                    "device": {"systemName": "iOS", "modelIdentifier": "iPhone0,0"},
                    "outputSample": replies.get(runtime, "1. On-device AI answers offline, so the phone works with no "
                                                         "network. 2. It keeps private data on the device, not in a cloud."),
                    "metrics": {"decodeTokensPerSecond": speeds[runtime] + run, "coldRun": run == 0,
                                "promptTokensPerSecond": 10 * speeds[runtime], "generatedTokenCount": 256,
                                "promptTokenCount": 1024 if task.startswith("native-") else 1355,
                                "initialThermalState": "nominal"}}))
        (folder / "SESSION.json").write_text(json.dumps(
            {"schema": "dashboard-job-session.v1", "admitted": True, "verdict": "COMPLETED", "reason": "anchor nominal"}))
        return folder

    def test_iphone_report_screens_the_replies(self):
        """The iPhone's runner checks no text and --no-post leaves the checker out: the report screens the folder."""
        rc, output, error = self.cli("--report", str(self.iphone_records({})))
        self.assertEqual(rc, 0, error)
        self.assertRegex(output, r"\| litert-lm \| \S+ \| warm \| 600\.00 \| 62\.00 \| 3 \| 3\.23 \| 0 fail / 4 checked")
        self.assertIn("litert-lm / llama.cpp: prefill 1.50x, decode 1.48x", output)
        folder = self.iphone_records({"litert-lm": '<think>\nOkay, the user mentioned "I need to write a story about a '
                                                   'man who is a doctor and a scientist, and he has a dream."'})
        (folder / "FLAGGED.txt").write_text("GATE_FAIL llama.cpp test/toy long-context-1024-gen256 retry='SPREAD 13.2'\n")
        (folder / "SESSION.json").write_text(json.dumps(
            {"schema": "dashboard-job-session.v1", "admitted": True, "verdict": "DEVICE", "reason": "anchor nominal",
             "cells_with_records": 5, "cells_expected": 6, "flagged": ["GATE_FAIL a line only the session names"]}))
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 2)
        self.assertRegex(error, r"incomplete comparison cells: litert-lm \S+ long-context-1024-gen256, "
                                r"litert-lm \S+ native-benchmark-1024x256\n$")
        tables = {re.search(r"\| (\S+-1024\S+) \|", table)[1]: table for table in output.split("\ntest/toy w8 | ")[1:]}
        text, protocol = tables["long-context-1024-gen256"], tables["native-benchmark-1024x256"]
        self.assertRegex(text, r"\| litert-lm \| \S+ \| warm \| — \| — \| 0 \| — \| 4 fail / 4 checked")
        # A file whose replies are all broken has no number on the benchmark task either, whatever its speed.
        self.assertRegex(protocol, r"\| litert-lm \| \S+ \| warm \| — \| — \| 0 \| — \| "
                                   r"no number: long-context-1024-gen256 has 4 fail / 4 checked \|")
        self.assertRegex(protocol, r"\| llama\.cpp \| \S+ \| warm \| 400\.00 \| 42\.00 \| 3 \|")
        self.assertNotIn("litert-lm / ", output)
        self.assertIn("Flagged: GATE_FAIL llama.cpp test/toy long-context-1024-gen256 retry='SPREAD 13.2'", output)
        self.assertIn("Flagged: GATE_FAIL a line only the session names", output)
        self.assertIn("Sitting verdict: DEVICE, 5 of 6 cells with records", output)

    def test_iphone_report_refuses_wrong_token_counts_and_names_lost_launches(self):
        folder = self.iphone_records({})
        lost = "FAIL litert-lm test/toy-litert/compiled-int8 long-context-1024-gen256 round=1"
        (folder / "FAILURES.txt").write_text(lost + "\n")
        rc, output, error = self.cli("--report", str(folder))
        self.assertEqual(rc, 0, error)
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
        self.assertEqual(rc, 2, output)
        self.assertRegex(output, r"\| litert-lm \| litert-community/Qwen3-0\.6B \| warm \| — \| — \| 0 \| — \| 4 fail / 4 checked")
        self.assertNotIn("litert-lm / ", output)
        self.assertIn("litert-lm litert-community/Qwen3-0.6B long-context-1024-gen256", error)
        self.assertEqual(output.count("Flagged: GATE_FAIL"), 9)

    def test_phone_refuses_local_files_and_private(self):
        for extra, word in ((["--file", f"llama.cpp={self.path}"], "--file"), (["--private"], "--private")):
            rc, _, error = self.cli("test/toy", "--set", "w8", "--device", "s26", "--dry-run", *extra)
            self.assertEqual(rc, 2)
            self.assertIn(word, error)

    def test_phone_needs_no_local_tool(self):
        self.no_local_tools()
        rc, output, error = self.dry("iphone18pro")
        self.assertEqual(rc, 0, error)
        self.assertIn("scripts/dashboard_job.py iphone18pro --cells", output)
        # An Android phone needs one thing of the user's own: the largest file it has run.
        rc, _, error = self.dry("s26")
        self.assertEqual(rc, 2)
        self.assertIn("BENCH_PHONE_SIZE_LINE", error)
        with patch.dict(os.environ, {"BENCH_PHONE_SIZE_LINE": str(self.size_line)}):
            rc, output, error = self.dry("s26")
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
        self.assertIn("Sitting pid: 7", output)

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
        with patch.object(compare.sys, "platform", "linux"):
            with self.assertRaises(ValueError):
                compare.submit_phone(["job"], plan)


if __name__ == "__main__":
    unittest.main()

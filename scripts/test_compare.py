"""Offline comparison CLI tests, using real model-bit and leaderboard readers."""
import contextlib
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import patch

import compare
import build_summary
import model_bits
import model_files
import model_list
import render_leaderboard
import run_mac_matrix
import validate_cells
from model_list_selftest import gguf, mlx


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name).resolve()  # macOS: /var is a link to /private/var
        self.repo = self.work / "checkout"
        self.repo.mkdir()
        self.private = self.work / "private"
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
            key = hashlib.sha256(runtime.encode()).hexdigest()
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
        self.list_file.write_text(json.dumps({"models": [self.model], "devices": {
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
        self.assertIn("--kind bench --label compare-toy-w8 --hold-max", output)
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
        home = self.work / "home"
        with patch.object(Path, "home", return_value=home), \
                patch.object(compare, "submit_queue", return_value="queued") as submit:
            rc, _, error = self.cli("test/toy")
        self.assertEqual(rc, 0, error)
        submit.assert_called_once()
        raw = self.repo / "results/raw"
        summary = self.repo / "results/summary"
        self.assertTrue(raw.is_dir())
        campaign, = raw.iterdir()
        plan = home / ".cache/edge-llm-bench/compare" / campaign.name
        self.assertTrue((campaign / "compare.json").is_file())
        self.assertTrue((plan / "compare.cells").is_file())
        command = submit.call_args.args[0]
        self.assertIn(f"BENCH_RAW_ROOT={raw}", command)
        self.assertEqual(command[command.index("--summary-dir") + 1], str(summary))
        self.assertEqual(command[command.index("--campaign") + 1], campaign.name)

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
            rc, _, error = self.cli("test/toy", "--private", str(self.private),
                                    "--file", f"llama.cpp={self.path}")
        self.assertEqual(rc, 0, error)
        plan, = (self.private / "plans").iterdir()
        staged, = (plan / "models/llama.cpp").glob(f"*/{self.path.name}")
        self.assertEqual(staged.read_bytes(), blob.read_bytes())
        self.assertFalse(staged.is_symlink())

    def test_invalid_split_name_cannot_substitute_sibling(self):
        requested = self.work / "net-00002-of-00001.gguf"
        sibling = self.work / "net-00001-of-00001.gguf"
        gguf(requested, [(name, dims, 2) for name, dims, _ in self.tensors])
        gguf(sibling, self.tensors)
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private", str(self.private),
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
            rc, _, error = self.cli("test/toy", "--private", str(self.private),
                                    "--file", f"llama.cpp={paths[1]}")
        self.assertEqual(rc, 0, error)
        plan, = (self.private / "plans").iterdir()
        campaign, = (self.private / "raw").iterdir()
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
        actual_copy = compare.shutil.copy2

        def changed_copy(src, dst):
            result = actual_copy(src, dst)
            gguf(Path(dst), [(name, dims, 2) for name, dims, _ in self.tensors])
            return result

        with patch.object(compare.shutil, "copy2", side_effect=changed_copy), \
                patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private", str(self.private),
                                    "--file", f"llama.cpp={self.path}")
        self.assertEqual(rc, 2)
        self.assertIn("bits changed while staging", error)
        submit.assert_not_called()

    def test_staged_second_part_content_is_verified(self):
        paths = self.split_gguf()
        actual_copy = compare.shutil.copy2

        def changed_copy(src, dst):
            result = actual_copy(src, dst)
            if Path(src) == paths[1]:
                with Path(dst).open("ab") as stream:
                    stream.write(b"changed tensor data")
            return result

        with patch.object(compare.shutil, "copy2", side_effect=changed_copy), \
                patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private", str(self.private),
                                    "--file", f"llama.cpp={paths[0]}")
        self.assertEqual(rc, 2)
        self.assertIn("content changed while staging", error)
        submit.assert_not_called()

    def test_matching_local_mlx_directory(self):
        folder = self.work / "mlx"
        mlx(folder, 8, 64, {})
        self.assertEqual(model_files.set_of(model_bits.read_model(str(folder))), "w8")
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, error = self.cli("test/toy", "--private", str(self.private), "--file", f"mlx-swift={folder}")
        self.assertEqual(rc, 0, error)
        plan, = (self.private / "plans").iterdir()
        campaign, = (self.private / "raw").iterdir()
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
                rc, _, error = self.cli("test/toy", "--set", "w8", "--private", str(self.private),
                                        "--file", f"llama.cpp={four}", *flags)
                self.assertEqual(rc, 2)
                self.assertIn("requested set w8, read set w4", error)
                submit.assert_not_called()
                self.assertFalse(self.private.exists())

    def test_private_queue_and_stage(self):
        with patch.object(compare, "submit_queue", return_value="queue-123") as submit:
            rc, output, error = self.cli("test/toy", "--private", str(self.private),
                                        "--file", f"llama.cpp={self.path}")
        self.assertEqual(rc, 0, error)
        submit.assert_called_once()
        self.assertIn("Queue ID: queue-123", output)
        cmd = submit.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--cwd") + 1], str(self.repo))
        self.assertEqual(cmd[cmd.index("--kind") + 1], "bench")
        self.assertIn(f"BENCH_RAW_ROOT={(self.private / 'raw').resolve()}", cmd)
        self.assertTrue(Path(cmd[cmd.index("--summary-dir") + 1]).is_relative_to(self.private.resolve()))
        self.assertFalse((self.repo / "results").exists())
        plan, = (self.private / "plans").iterdir()
        campaign, = (self.private / "raw").iterdir()
        manifest = json.loads((campaign / "compare.json").read_text())
        catalog = json.loads((plan / "catalog.json").read_text())
        self.assertEqual(catalog["litert-lm"][0]["chatTemplateThinking"], False)
        self.assertEqual(catalog["litert-lm"][0]["id"], "test/toy-litert/compiled-int8")
        local = next(f for f in manifest["files"] if f["runtime"] == "llama.cpp")
        staged = plan / "models" / "llama.cpp" / local["repo"].replace("/", "__") / self.path.name
        self.assertEqual(staged.read_bytes(), self.path.read_bytes())
        self.assertEqual(local["sha256"], hashlib.sha256(staged.read_bytes()).hexdigest())
        self.assertEqual(validate_cells.validate_file(plan / "compare.cells", require_anchor=True)[0], [])
        self.assertIn(str(plan / "compare.cells"), cmd)

    def test_private_rejects_checkout_and_symlink(self):
        link = self.work / "link"
        link.symlink_to(self.repo, target_is_directory=True)
        for target in (self.repo / "results" / "private", link):
            rc, _, error = self.cli("test/toy", "--private", str(target), "--dry-run")
            self.assertEqual(rc, 2)
            self.assertIn("outside the repository", error)

    def test_private_rejects_public_result_aliases(self):
        results = self.repo / "results"
        results.mkdir()
        for name in ("raw", "summary"):
            with self.subTest(name=name):
                external = self.private / name
                external.mkdir(parents=True)
                alias = results / name
                alias.symlink_to(external, target_is_directory=True)
                with patch.object(compare, "submit_queue") as submit:
                    rc, _, error = self.cli("test/toy", "--private", str(self.private),
                                            "--file", f"llama.cpp={self.path}")
                self.assertEqual(rc, 2)
                self.assertIn("outside the repository", error)
                submit.assert_not_called()
                self.assertEqual(list(alias.iterdir()), [])
                self.assertFalse((self.private / "plans").exists())
                alias.unlink()

    def test_private_rejects_nested_public_result_alias(self):
        raw = self.repo / "results" / "raw"
        raw.mkdir(parents=True)
        alias = raw / "unpublished"
        alias.symlink_to(self.private, target_is_directory=True)
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private", str(self.private))
        self.assertEqual(rc, 2)
        self.assertIn("outside the repository", error)
        submit.assert_not_called()
        self.assertFalse(self.private.exists())

    def test_private_rejects_transitive_public_result_alias(self):
        raw = self.repo / "results/raw"
        raw.mkdir(parents=True)
        archive = self.work / "archive"
        archive.mkdir()
        (raw / "archive").symlink_to(archive, target_is_directory=True)
        (archive / "cycle").symlink_to(raw, target_is_directory=True)
        (archive / "jobs").symlink_to(self.private, target_is_directory=True)
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private", str(self.private))
        self.assertEqual(rc, 2)
        self.assertIn("outside the repository", error)
        submit.assert_not_called()
        self.assertFalse(self.private.exists())

    def test_private_allows_unrelated_directory_cycle(self):
        raw = self.repo / "results/raw"
        raw.mkdir(parents=True)
        (raw / "cycle").symlink_to(raw, target_is_directory=True)
        visited = set()
        iterdir = Path.iterdir

        def visit_once(path):
            self.assertNotIn(path, visited)
            visited.add(path)
            return iterdir(path)

        with patch.object(Path, "iterdir", visit_once):
            self.assertEqual(compare.outside_repo(self.private), self.private)

    def test_private_rejects_checkout_ancestor(self):
        with tempfile.TemporaryDirectory() as external:
            (self.repo / "results").symlink_to(external, target_is_directory=True)
            rc, _, error = self.cli("test/toy", "--private", str(self.work), "--dry-run")
        self.assertEqual(rc, 2)
        self.assertIn("outside the repository", error)

    def test_tracked_matrix_rows(self):
        root = Path(compare.__file__).resolve().parents[1]
        weekly = root / "matrices/rungs/m4max-k-qwen3-0.6b.cells"
        onchange = root / "matrices/dashboard-tracked-onchange-v1-mac.cells"
        expected_weekly = [line for line in weekly.read_text().splitlines() if line.startswith("mac ")]
        expected_onchange = [model_list.MAC_ANCHOR] + [line for line in onchange.read_text().splitlines()
            if line.startswith("mac ") and any(mid in line.split() for mid in (
                "litert-community/Qwen3.5-2B", "unsloth/Qwen3.5-2B-GGUF/Qwen3.5-2B-Q8_0",
                "mlx-community/Qwen3.5-2B-8bit"))]
        with patch.object(compare, "ROOT", root), patch.object(model_list, "ROOT", root), \
                patch.object(model_list, "LIST", root / "models/tracked-models.json"), \
                patch.object(model_files, "BITS_FILE", root / "models/file-bits.json"), \
                patch.object(model_list, "compiled_ids", side_effect=FileNotFoundError):
            for base, expected in (("Qwen/Qwen3-0.6B", expected_weekly), ("Qwen/Qwen3.5-2B", expected_onchange)):
                with self.subTest(base=base):
                    self.assertEqual(len(expected), 7)
                    rc, output, error = self.cli(base, "--set", "w8", "--dry-run")
                    self.assertEqual(rc, 0, error)
                    self.assertEqual([line for line in output.splitlines() if line.startswith("mac ")], expected)
                    with patch.object(compare, "submit_queue", return_value="queued") as submit:
                        rc, _, error = self.cli(base, "--set", "w8", "--private", str(self.private))
                    self.assertEqual(rc, 0, error)
                    command = submit.call_args.args[0]
                    plan = Path(next(arg.split("=", 1)[1] for arg in command
                                     if arg.startswith("BENCH_EXTRA_CATALOG="))).parent
                    self.assertEqual((plan / "compare.cells").read_text().splitlines(), expected)
                    catalog = json.loads((plan / "catalog.json").read_text())
                    self.assertEqual({runtime: entries[0]["id"] for runtime, entries in catalog.items()},
                                     {line.split()[1]: line.split()[2] for line in expected[1:]})

    def test_missing_catalog_stops_untracked_id_resolution(self):
        self.compiled.unlink()
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--private", str(self.private))
        self.assertEqual(rc, 2)
        self.assertIn("compiled model catalog is missing", error)
        submit.assert_not_called()
        self.assertFalse(self.private.exists())

    def test_local_runner_passes_private_raw_root(self):
        campaign = "group/fixture"
        raw = self.private / "raw"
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
        with patch.dict(os.environ, {"BENCH_RAW_ROOT": str(self.private / "raw")}), \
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

    def test_private_shell_paths(self):
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        raw = self.private / "raw"
        result = subprocess.run([sys.executable, str(Path(run_mac_matrix.__file__)), str(cells),
                                 "--campaign", "group/fixture", "--dry-run"],
                                env=dict(os.environ, BENCH_RAW_ROOT=str(raw)),
                                text=True, capture_output=True, check=True)
        self.assertIn(f"--output {raw / 'group/fixture'}", result.stdout)
        self.assertNotIn("group/group/fixture", result.stdout)
        self.assertNotIn("/results/raw/", result.stdout)
        self.assertFalse(raw.exists())

    def test_private_summary_is_written_by_runner(self):
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        raw, summary = self.private / "raw", self.private / "summary"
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
            directory = Path(command[-2])
            records = [json.loads(line) for line in (directory / "record.jsonl").read_text().splitlines()]
            self.write_screen(directory, records, {"failed"})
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
        self.assertEqual(screen.call_args.args[0][-2], str(raw / "one"))
        self.assertFalse((self.repo / "results").exists())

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
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, err = self.cli("test/toy", "--private", str(self.private))
        self.assertEqual(rc, 0, err)
        campaign, = (self.private / "raw").iterdir()
        manifest = json.loads((campaign / "compare.json").read_text())
        all_records, failures = [], set()
        for file in manifest["files"]:
            factor = 2 if file["runtime"] == "litert-lm" else 1
            records = []
            for i, (prefill, decode, cold, fail) in enumerate([
                (999, 999, True, False), (100, 20, False, False),
                (200, 40, False, False), (999, 999, False, True)]):
                records.append({"id": f"{file['runtime']}-{i}", "timestamp": f"2026-12-01T00:00:0{i}Z",
                    "runtime": file["runtime"], "engineVersion": "v1.0",
                    "model": {"id": file["model_id"], "file": file["file"], "quantization": "8-bit",
                              "sha256": file["sha256"]},
                    "task": compare.TASKS[0], "device": {"systemName": "macOS", "modelIdentifier": "MacFixture"},
                    "metrics": {"promptTokensPerSecond": prefill * factor,
                                "decodeTokensPerSecond": decode * factor, "coldRun": cold}})
                if fail:
                    failures.add(records[-1]["id"])
            (campaign / f"{file['runtime']}.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n")
            all_records.extend(records)
        self.write_screen(campaign, all_records, failures)
        return campaign

    def test_report_uses_arm_row(self):
        campaign = self.report_fixture()
        with patch.object(render_leaderboard, "arm_row", wraps=render_leaderboard.arm_row) as arm:
            rc, output, error = self.cli("--report", "--private", str(self.private))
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

    def test_report_without_manifest_pairs_only_same_set(self):
        campaign = self.report_fixture()
        manifest = json.loads((campaign / "compare.json").read_text())
        (campaign / "compare.json").unlink()
        for file in manifest["files"]:
            path = campaign / f"{file['runtime']}.jsonl"
            records = [json.loads(line) for line in path.read_text().splitlines()]
            for record in records:
                if file["runtime"] == "litert-lm":
                    record["model"]["quantization"] = "w8"
                else:
                    record["model"]["bits"] = self.bits
            if file["runtime"] == "llama.cpp":
                # The same catalog ID can appear with a different artifact and bit set.
                records.append({**records[1], "id": "four", "model": {**records[1]["model"],
                    "file": "four.gguf", "bits": {"body": 4, "head": 4, "embedding": 4}}})
            path.write_text("\n".join(map(json.dumps, records)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 0, error)
        ratios = [line for line in output.splitlines() if line.startswith("LiteRT-LM /")]
        self.assertEqual(len(ratios), 1)
        self.assertIn("toy.gguf", ratios[0])
        self.assertNotIn("four.gguf", ratios[0])
        self.assertIn("prefill 2.00x, decode 2.00x", ratios[0])

    def test_report_manifest_excludes_other_set_records(self):
        campaign = self.report_fixture()
        path = campaign / "llama.cpp.jsonl"
        records = [json.loads(line) for line in path.read_text().splitlines()]
        for record in records:
            record["model"]["bits"] = {"body": 4, "head": 4, "embedding": 4}
        path.write_text("\n".join(map(json.dumps, records)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 0, error)
        self.assertIn("| litert-lm |", output)
        self.assertNotIn("| llama.cpp |", output)
        self.assertNotIn("LiteRT-LM /", output)

    def test_report_requires_manifest_content_hash(self):
        campaign = self.report_fixture()
        path = campaign / "llama.cpp.jsonl"
        original = [json.loads(line) for line in path.read_text().splitlines()]
        for digest in ("different-artifact", None):
            with self.subTest(digest=digest):
                records = [{**record, "model": {**record["model"], "sha256": digest}}
                           for record in original]
                path.write_text("\n".join(map(json.dumps, records)) + "\n")
                rc, output, error = self.cli("--report", str(campaign))
                self.assertEqual(rc, 0, error)
                self.assertIn("| litert-lm |", output)
                self.assertNotIn("| llama.cpp |", output)
                self.assertNotIn("LiteRT-LM /", output)
        for record in original:
            record["model"]["contentHash"] = record["model"].pop("sha256")
        path.write_text("\n".join(map(json.dumps, original)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 0, error)
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        for record in original:
            record["model"]["sha256"] = "different-artifact"
        path.write_text("\n".join(map(json.dumps, original)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 0, error)
        self.assertNotIn("| llama.cpp |", output)
        manifest_path = campaign / "compare.json"
        manifest = json.loads(manifest_path.read_text())
        for file in manifest["files"]:
            if file["runtime"] == "llama.cpp":
                del file["sha256"]
        manifest_path.write_text(json.dumps(manifest))
        for record in original:
            del record["model"]["sha256"]
            del record["model"]["contentHash"]
        path.write_text("\n".join(map(json.dumps, original)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 0, error)
        self.assertNotIn("| llama.cpp |", output)

    def test_report_pairs_only_matching_task_fields(self):
        campaign = self.report_fixture()
        litert = campaign / "litert-lm.jsonl"
        litert_records = [json.loads(line) for line in litert.read_text().splitlines()]
        for record in litert_records:
            record["conditions"] = {"promptVersion": "v1", "contextTokens": 2048}
        litert.write_text("\n".join(map(json.dumps, litert_records)) + "\n")
        path = campaign / "llama.cpp.jsonl"
        original = [json.loads(line) for line in path.read_text().splitlines()]
        for record in original:
            record["conditions"] = {"promptVersion": "v1", "contextTokens": 2048}
        path.write_text("\n".join(map(json.dumps, original)) + "\n")
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 0, error)
        self.assertIn("prefill 2.00x, decode 2.00x", output)
        for change in ({"conditions": {"promptVersion": "v2", "contextTokens": 2048}},
                       {"conditions": {"promptVersion": "v1", "contextTokens": 4096}},
                       {"task": compare.TASKS[1]},
                       {"device": {"systemName": "macOS", "modelIdentifier": "DifferentMac"}},
                       {"device": {"systemName": "iOS", "modelIdentifier": "MacFixture"}}):
            with self.subTest(change=change):
                records = [{**record, **change} for record in original]
                path.write_text("\n".join(map(json.dumps, records)) + "\n")
                rc, output, error = self.cli("--report", str(campaign))
                self.assertEqual(rc, 0, error)
                self.assertIn("| litert-lm |", output)
                self.assertIn("| llama.cpp |", output)
                self.assertNotIn("LiteRT-LM /", output)

    def test_report_without_manifest_or_bits_stops(self):
        campaign = self.report_fixture()
        (campaign / "compare.json").unlink()
        rc, output, error = self.cli("--report", str(campaign))
        self.assertEqual(rc, 2)
        self.assertIn("no comparison manifest or recorded same-bits set", error)
        self.assertNotIn("LiteRT-LM /", output)

    def test_linux_cpu(self):
        rc, _, error = self.cli("test/toy", "--device", "linux-cpu")
        self.assertEqual(rc, 2)
        self.assertIn("linux-cpu is not supported", error)


if __name__ == "__main__":
    unittest.main()

"""Offline comparison CLI tests, using real model-bit and leaderboard readers."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch

import compare
import model_bits
import model_files
import model_list
import render_leaderboard
import run_mac_matrix
import validate_cells
from model_list_selftest import gguf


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
            key = runtime
            known[key] = {**self.bits, "format": model_files.FORMATS[runtime]}
            files.append({"runtime": runtime, "repo": repo, "file": filename, "sha256": key,
                          "revision": "a" * 40, "bytes": 1000, "shards": 1,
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
        for obj, name, value in [(compare, "ROOT", self.repo), (model_list, "ROOT", self.repo),
                                 (model_list, "LIST", self.list_file), (model_files, "BITS_FILE", self.bits_file)]:
            p = patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(model_list.compiled_ids.cache_clear)
        model_list.compiled_ids.cache_clear()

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
        self.assertTrue(all("runs=4 context-tokens=2048" in line for line in cells[1:]))
        matrix = self.work / "test.cells"
        matrix.write_text("\n".join(cells) + "\n")
        self.assertEqual(validate_cells.validate_file(matrix, require_anchor=True)[0], [])
        self.assertIn("--kind bench --label compare-toy-w8 --hold-max", output)
        self.assertEqual(before, (self.list_file.read_bytes(), self.bits_file.read_bytes()))
        self.assertFalse((self.repo / "results").exists())

    def test_discovery_is_read_only(self):
        with patch.object(model_list, "add", return_value=self.model) as add:
            rc, _, error = self.cli("test/discovered", "--dry-run")
        self.assertEqual(rc, 0, error)
        self.assertIn("known", add.call_args.kwargs)
        self.assertEqual(add.call_args.args[1], "test/discovered")

    def test_matching_local_bits_ignore_name(self):
        rc, output, error = self.cli("test/toy", "--file", f"llama.cpp={self.path}", "--dry-run")
        self.assertEqual(rc, 0, error)
        self.assertIn(f"{self.path} (w8; body 8, head 8, embedding 8", output)
        self.assertIn("local=1", output)
        self.assertNotIn("llama.cpp: test/toy-gguf", output)

    def test_mismatched_local_bits_ignore_name(self):
        four = self.work / "misleading-w8.gguf"
        gguf(four, [(name, dims, 2) for name, dims, _ in self.tensors])
        with patch.object(compare, "submit_queue") as submit:
            rc, _, error = self.cli("test/toy", "--set", "w8", "--file", f"llama.cpp={four}", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertIn("requested set w8, read set w4", error)
        submit.assert_not_called()

    def test_private_queue_and_stage(self):
        with patch.object(compare, "submit_queue", return_value="queue-123") as submit:
            rc, output, error = self.cli("test/toy", "--private", str(self.private),
                                        "--file", f"llama.cpp={self.path}")
        self.assertEqual(rc, 0, error)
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
        local = next(f for f in manifest["files"] if f["runtime"] == "llama.cpp")
        staged = plan / "models" / "llama.cpp" / local["repo"].replace("/", "__") / self.path.name
        self.assertEqual(staged.read_bytes(), self.path.read_bytes())
        self.assertEqual(validate_cells.validate_file(plan / "compare.cells", require_anchor=True)[0], [])
        self.assertIn(str(plan / "compare.cells"), cmd)

    def test_private_rejects_checkout_and_symlink(self):
        link = self.work / "link"
        link.symlink_to(self.repo, target_is_directory=True)
        for target in (self.repo / "results" / "private", link):
            rc, _, error = self.cli("test/toy", "--private", str(target), "--dry-run")
            self.assertEqual(rc, 2)
            self.assertIn("outside the repository", error)

    def test_local_runner_passes_private_raw_root(self):
        campaign = "fixture"
        raw = self.private / "raw"
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        with patch.object(run_mac_matrix.subprocess, "run") as run:
            run.return_value.returncode = 0
            rc = run_mac_matrix.run_local([cells], campaign, raw / campaign,
                                          type("Args", (), {"dry_run": False})())
        self.assertEqual(rc, 0)
        self.assertEqual(run.call_args.kwargs["env"]["BENCH_RAW_ROOT"], str(raw.resolve()))
        self.assertEqual(run.call_args.kwargs["env"]["CAMPAIGN"], campaign)

    def test_private_shell_paths(self):
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        raw = self.private / "raw"
        runner = run_mac_matrix.RUNNER
        result = subprocess.run(["bash", str(runner), "run", str(cells), "--dry-run"],
                                env=dict(os.environ, BENCH_RAW_ROOT=str(raw), CAMPAIGN="fixture"),
                                text=True, capture_output=True, check=True)
        self.assertIn(f"--output {raw / 'fixture'}", result.stdout)
        self.assertNotIn("/results/raw/", result.stdout)
        self.assertFalse(raw.exists())

    def test_private_summary_is_written_by_runner(self):
        cells = self.work / "matrix.cells"
        cells.write_text(model_list.MAC_ANCHOR + "\n")
        raw, summary = self.private / "raw", self.private / "summary"

        def executor(cells, campaign, directory, args):
            directory.mkdir(parents=True)
            record = {"id": "record", "runtime": "litert-lm", "engineVersion": "v1.0",
                      "timestamp": "2026-12-01T00:00:00Z", "task": compare.TASKS[0],
                      "device": {"systemName": "macOS", "modelIdentifier": "MacFixture"},
                      "model": {"id": "test/toy-litert", "quantization": "8-bit"},
                      "metrics": {"decodeTokensPerSecond": 20, "coldRun": False}}
            (directory / "record.jsonl").write_text(json.dumps(record) + "\n")
            return 0

        with patch.dict(os.environ, {"BENCH_RAW_ROOT": str(raw)}), \
                patch.dict(run_mac_matrix.EXECUTORS, {"fixture": executor}), \
                patch.object(run_mac_matrix.subprocess, "run") as screen, \
                contextlib.redirect_stdout(io.StringIO()):
            screen.return_value.returncode = 0
            rc = run_mac_matrix.main([str(cells), "--executor", "fixture", "--campaign", "one",
                                      "--summary-dir", str(summary)])
        self.assertEqual(rc, 0)
        self.assertIn("test/toy-litert", (summary / "device-runs.csv").read_text())
        self.assertEqual(screen.call_args.args[0][-2], str(raw / "one"))
        self.assertFalse((self.repo / "results").exists())

    def test_unsupported_pte(self):
        pte = self.work / "model.pte"
        pte.touch()
        rc, _, error = self.cli("test/toy", "--file", f"executorch={pte}", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertIn("ExecuTorch .pte is currently unsupported", error)

    def test_report_uses_arm_row(self):
        with patch.object(compare, "submit_queue", return_value="queued"):
            rc, _, err = self.cli("test/toy", "--private", str(self.private))
        self.assertEqual(rc, 0, err)
        campaign, = (self.private / "raw").iterdir()
        manifest = json.loads((campaign / "compare.json").read_text())
        for file in manifest["files"]:
            factor = 2 if file["runtime"] == "litert-lm" else 1
            records = []
            for i, (prefill, decode, cold, fail) in enumerate([
                (999, 999, True, False), (100, 20, False, False),
                (200, 40, False, False), (999, 999, False, True)]):
                records.append({"id": f"{file['runtime']}-{i}", "timestamp": f"2026-12-01T00:00:0{i}Z",
                    "runtime": file["runtime"], "engineVersion": "v1.0",
                    "model": {"id": file["model_id"], "file": file["file"], "quantization": "8-bit"},
                    "task": compare.TASKS[0], "device": {"systemName": "macOS", "modelIdentifier": "MacFixture"},
                    "conditions": {"textCheck": {"status": "FAIL" if fail else "PASS", "flags": ["loop"] if fail else []}},
                    "metrics": {"promptTokensPerSecond": prefill * factor,
                                "decodeTokensPerSecond": decode * factor, "coldRun": cold}})
            (campaign / f"{file['runtime']}.jsonl").write_text("\n".join(map(json.dumps, records)) + "\n")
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

    def test_linux_cpu(self):
        rc, _, error = self.cli("test/toy", "--device", "linux-cpu")
        self.assertEqual(rc, 2)
        self.assertIn("linux-cpu is not supported", error)


if __name__ == "__main__":
    unittest.main()

"""A new night can take away a lead without changing either displayed number."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import renew_lines as lines


def night(root, day, speed, runtime="litert-lm", device="FIXTURE-MAC"):
    date = f"2026-12-{day:02d}"
    folder = root / "results" / "raw" / (date + "-night") / "app-path"
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(4):
        record = dict(runtime=runtime, device=dict(systemName="macOS", modelIdentifier=device, systemVersion="16"),
                      timestamp=f"{date}T01:0{i}:00Z", engineVersion="v1", task="long-context-1024-gen256",
                      model=dict(id="litert-community/Qwen3-1.7B", file="Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"),
                      conditions=dict(contextTokens=2048), outputSample="On-device AI runs on a phone and works offline.",
                      metrics=dict(coldRun=i == 0, promptTokenCount=1355, generatedTokenCount=256, decodeTokensPerSecond=speed,
                                   promptTokensPerSecond=100, harnessStamp="cli+litert-cap-engine"))
        (folder / f"{runtime}-{i}.json").write_text(json.dumps(record))


class Renew(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for folder in ("scripts", "methodology", "devices"):
            shutil.copytree(lines.ROOT / folder, self.root / folder, ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("android", "models", "matrices", "ops", "prompts", "environment.lock.json", "schema", "bench"):
            (self.root / name).symlink_to(lines.ROOT / name)
        with (self.root / "methodology/device-systems.tsv").open("a") as f:
            f.write("mac\tFIXTURE-MAC\t2026-12-01\t2026-12-25\t16\t\t\t\ttest\n")
        for day in range(2, 6):
            night(self.root, day, day + 98)
        night(self.root, 6, 160, "mlx-swift")

    def command(self, *args, code=0):
        result = subprocess.run([sys.executable, "scripts/renew_lines.py", *args], cwd=self.root, text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result.stdout + result.stderr

    def tables(self):
        return [(self.root / name).read_bytes() for name in lines.TABLES]

    def test_night(self):
        self.command()
        before = self.tables()
        self.assertEqual(self.command("--check").strip(), lines.UNCHANGED)
        night(self.root, 1, 40)
        report = self.command("--check", code=1)
        self.assertEqual(before, self.tables())
        self.assertIn("2026-12-01-night", report)
        self.assertIn("40", report)
        self.assertIn("Lost lead for MLX", report)
        self.assertIn("LiteRT-LM", report)
        self.assertIn("decode_tps", report)
        self.assertIn("wider", report)
        self.assertEqual(self.command(), report)
        self.assertNotEqual(before, self.tables())
        self.assertEqual(self.command("--check").strip(), lines.UNCHANGED)

    def test_own(self):
        mine = self.root / "mine"
        results = mine / "results"
        for day in range(2, 6):
            night(mine, day, 100 + day)
            night(mine, day, 10 * day, device="Mac16,9", runtime="mlx-swift")
        night(mine, 6, 160, "mlx-swift")
        before = self.tables()

        def summary():
            subprocess.run([sys.executable, "scripts/build_summary.py", "--raw-dir", results / "raw",
                            "--out-dir", results / "summary"], check=True, cwd=self.root, capture_output=True)

        summary()
        self.command("--results", results, "--check", code=1)
        self.assertFalse((results / "widths.tsv").exists())
        self.command("--results", results)
        for name in lines.TABLES:
            self.assertNotIn("Mac16,9", (results / Path(name).name).read_text())
        self.assertIn("FIXTURE-MAC", (results / "conditions-differ.tsv").read_text())
        # The page reads raw records. It must choose the same table as pair_orders --summary.
        sys.path.insert(0, str(lines.ROOT / "scripts/history_page"))
        self.addCleanup(sys.path.pop, 0)
        import records
        import render_leaderboard as board
        self.addCleanup(board.use_results, str(lines.ROOT / "results"))
        records.read(str(results))
        self.assertEqual(board.sets_apart("FIXTURE-MAC", "GPU", "long-context-1024-gen256", False, "decode_tps"), (2.9, 6))
        self.assertEqual(board.changed.table_for("Mac16,9", board.CONDITIONS_TSV), board.CONDITIONS_TSV)
        board.use_results(str(lines.ROOT / "results"))
        self.assertIsNone(board.sets_apart("FIXTURE-MAC", "GPU", "long-context-1024-gen256", False, "decode_tps"))
        self.assertEqual(self.command("--results", results, "--check").strip(), lines.UNCHANGED)
        night(mine, 1, 40)
        summary()
        self.assertIn("Lost lead for MLX", self.command("--results", results))
        self.assertEqual(before, self.tables())

    def test_failure(self):
        before = self.tables()
        (self.root / "scripts/count_moves.py").write_text('raise SystemExit("broken count")')
        self.assertIn("broken count", self.command(code=2))
        self.assertEqual(before, self.tables())


if __name__ == "__main__":
    unittest.main()

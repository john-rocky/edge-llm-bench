#!/usr/bin/env python3
"""Every model file that a stored number ran has its line in models/public-files.tsv. Without one the board says that nobody knows whether the file can be
downloaded, and keeps the number out of every order (methodology/fairness-rules.md, public-file-rule)."""
import contextlib
import csv
import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import public_files  # noqa: E402

SUMMARY = ROOT / "results/summary/device-runs.csv"


def check(summary):
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        code = public_files.main(["--check", "--summary", str(summary)])
    return code, said.getvalue()


class Rows(unittest.TestCase):
    def test_every_stored_number_has_the_line_of_its_file(self):
        code, said = check(SUMMARY)
        self.assertEqual(code, 0, f"\n{said}python3 scripts/public_files.py --refresh asks the Hugging Face Hub and writes the lines. "
                                  "Commit models/public-files.tsv together with the records.")

    def test_a_file_without_a_line_is_named(self):
        with open(SUMMARY, encoding="utf-8", newline="") as fh:
            rows = csv.DictReader(fh)
            row = next(x for x in rows if x["decode_tps"] and x["model_sha256"] and not x["runtime"].startswith("apple-foundation"))
        with tempfile.TemporaryDirectory() as folder:
            made_up = Path(folder) / "device-runs.csv"
            with open(made_up, "w", encoding="utf-8", newline="") as fh:
                out = csv.DictWriter(fh, rows.fieldnames)
                out.writeheader()
                out.writerows([row, {**row, "model_sha256": "0" * 64}])
            code, said = check(made_up)
        self.assertEqual(code, 1)
        self.assertIn(f"no line: {row['model_id']} {row['model_file']} {'0' * 12}", said)
        self.assertIn("1 of 2 files", said)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Check the table for stored numbers and the download lists for new runs."""
import json
from unittest.mock import patch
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
    def test_the_lists_identify_the_content_even_under_another_name(self):
        listed = set()
        for path in (ROOT / "matrices").glob("*.files.json"):
            for files in json.loads(path.read_text()).values():
                for item in files.values():
                    listed.add(item["sha256"])
                    for key in ("tokenizer", "how"):
                        if key in item:
                            listed.add(item[key]["sha256"])
        missing = listed - public_files.load(public_files.TABLE)[0].keys()
        self.assertTrue(missing)
        self.assertFalse({s for s in missing if public_files.not_public("another/name", "copy", s, "")})

    def test_only_an_exact_download_counts_and_the_table_still_decides(self):
        sha = "1" * 64
        entry = {"sha256": sha, "revision": "2" * 40}
        with tempfile.TemporaryDirectory() as folder, patch.object(public_files, "ROOT", folder):
            lists = Path(folder, "matrices")
            lists.mkdir()
            listed = {"org/new": {"file": entry, "bad": {"sha256": "3" * 64}, "short": dict(entry, sha256="abcd")},
                      "own-export/local": {"file": dict(entry, sha256="4" * 64)},
                      "invented": {"file": dict(entry, sha256="5" * 64)}}
            (lists / "one.files.json").write_text(json.dumps(listed))
            def why(value):
                return public_files.not_public("org/new", "file", value, "2026-01-01")
            self.assertEqual(why(sha), "")
            for value in ("", "abcd", "3" * 64, "4" * 64, "5" * 64, sha + " / " + "6" * 64):
                self.assertEqual(why(value), public_files.NOT_KNOWN)
            with patch.object(public_files, "TABLE", str(Path(folder, "files.tsv"))):
                private = dict.fromkeys(public_files.COLUMNS, "-")
                public_files.write(public_files.TABLE, [dict(private, sha256=sha, grade="3")])
                self.assertEqual(why(sha), public_files.NOT_PUBLISHED)
                self.assertEqual(why(sha + " / " + "6" * 64), public_files.NOT_PUBLISHED)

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

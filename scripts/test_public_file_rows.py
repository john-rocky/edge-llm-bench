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

    def test_only_the_job_with_the_download_can_supply_the_checksum(self):
        import render_leaderboard as board
        sha = "7" * 64
        hub = {"repo": "org/new", "file": "new.gguf", "revision": "main"}
        model = {"kind": "model", "hub": hub, "sha256": sha}
        with tempfile.TemporaryDirectory() as folder:
            def check(name, checksum, lab, push=None):
                base = Path(folder, name)
                record = base / "app-path-phone" / "run.json"
                record.parent.mkdir(parents=True)
                record.write_text(json.dumps({"model": {"sha256": checksum}, "conditions": {"ddp": lab}}))
                if push:
                    (base / "ddp").mkdir()
                    plan = {"jobs": [{"cells": [{"push": [push]}]}]}
                    (base / "ddp/plan-1.json").write_text(json.dumps(plan))
                return board._not_public({"model_id": "org/new", "model_file": "new.gguf", "model_sha256": checksum,
                                          "date": "2026-02-03", "records": [(str(record), "")], "lab_phone": True})

            job = {"jobId": "one"}
            self.assertEqual(check("download", sha, job, model), "")
            self.assertEqual(check("local", sha, job, {"kind": "model", "sha256": sha}), public_files.NOT_KNOWN)
            self.assertEqual(check("other", "8" * 64, job, model), public_files.NOT_KNOWN)
            self.assertEqual(check("no-sum", "", job, model), public_files.NOT_KNOWN)
            ios = dict(job, modelSha256=sha, modelFiles=[dict(hub, sha256=sha)])
            self.assertEqual(check("iphone", "", ios), "")
            self.assertEqual(check("another", "", dict(ios, modelSha256="8" * 64)), public_files.NOT_KNOWN)
            self.assertEqual(check("incomplete", "", dict(ios, modelFiles=[{"sha256": sha}])), public_files.NOT_KNOWN)
            with patch.object(public_files, "TABLE", str(Path(folder, "files.tsv"))):
                private = dict.fromkeys(public_files.COLUMNS, "-")
                public_files.write(public_files.TABLE, [dict(private, sha256=sha, grade="3")])
                self.assertEqual(check("closed", sha, job, model), public_files.NOT_PUBLISHED)
                self.assertEqual(check("closed-ios", "", ios), public_files.NOT_PUBLISHED)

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

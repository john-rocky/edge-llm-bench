#!/usr/bin/env python3
"""Check the table for stored numbers and the download lists for new runs."""
import json
from unittest.mock import patch
import contextlib
import csv
import datetime
import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
if __name__ == "__main__":
    from frozen_records import checkout
    ROOT = checkout()

import measured_files  # noqa: E402
import model_bits  # noqa: E402
import public_files  # noqa: E402

SUMMARY = ROOT / "results/summary/device-runs.csv"


def check(summary):
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        code = public_files.main(["--check", "--summary", str(summary)])
    return code, said.getvalue()


class Rows(unittest.TestCase):
    def test_a_file_in_a_folder_counts_from_its_first_day(self):
        entry = dict(file="weights/m.bin", since="2026-12-21", revision="r", grade="1")
        with patch.object(public_files, "load", return_value=({}, {"org/x": [entry]}, {})):
            self.assertIsNone(public_files.find("org/x", "m.bin", "", "2026-12-20"))
            self.assertEqual(public_files.find("org/x", "m.bin", "", "2026-12-21"), entry)

    def test_a_model_name_inside_a_repository_leads_to_the_repository(self):
        self.assertEqual(public_files.repository("org/model/file"), "org/model")

    def test_apple_foundation_variants_have_no_download(self):
        with tempfile.TemporaryDirectory() as folder:
            summary = Path(folder, "runs.csv")
            summary.write_text("runtime,model_id,model_file,timestamp,decode_tps\n"
                               "apple-foundation-test,org/x,m,2026-01-01,3\n")
            self.assertEqual(public_files.ran(summary), {})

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

    def test_a_weekly_mac_file_needs_a_public_pinned_address(self):
        sha = "1" * 64
        line = {"repo": "org/checkpoint", "revision": "2" * 40, "file": "", "sha256": sha}
        self.assertEqual(public_files.mac_access(line), "")
        for change in ({"repo": ""}, {"repo": "/Volumes/disk/model"}, {"revision": ""}, {"revision": "main"}, {"sha256": ""}):
            self.assertEqual(public_files.mac_access(line | change), public_files.NOT_KNOWN)
        with patch.object(public_files, "load", return_value=({}, {line["repo"]: [{"grade": "3", "revision": line["revision"]}]}, {})):
            self.assertEqual(public_files.mac_access(line), public_files.NOT_PUBLISHED)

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

    def test_a_followed_model_brings_the_address_of_its_files(self):
        """One sum over a whole MLX repository, which the Hub never shows, and the sum of one file: both are known by the list, and --refresh keeps them."""
        whole, one, other = "a" * 64, "b" * 64, "c" * 64
        files = [{"runtime": "mlx-swift", "repo": "org/new-4bit", "file": "", "revision": "2" * 40, "sha256": whole},
                 {"runtime": "llama.cpp", "repo": "org/new-gguf", "file": "new-Q4_0.gguf", "revision": "3" * 40, "sha256": one},
                 {"runtime": "llama.cpp", "repo": "own-export/new", "file": "new.gguf", "revision": "4" * 40, "sha256": other}]
        with tempfile.TemporaryDirectory() as folder, patch.object(public_files, "ROOT", folder), \
                patch.object(public_files, "TABLE", str(Path(folder, "files.tsv"))), patch.object(public_files, "day_of", lambda repo, revision: "2026-02-01"):
            (Path(folder) / "models").mkdir()
            (Path(folder) / "models/tracked-models.json").write_text(json.dumps({"models": [{"files": files}]}))
            line = dict.fromkeys(public_files.COLUMNS, "-")
            public_files.write(public_files.TABLE, [dict(line, sha256="d" * 64, grade="3")])
            why = lambda sha, name="": public_files.not_public("org/new-4bit", name, sha, "2026-02-03")  # noqa: E731
            self.assertEqual([why(whole), why(one), why(other), why("e" * 64)], ["", "", public_files.NOT_KNOWN, public_files.NOT_KNOWN])
            # the Hub shows the sum of the weights alone, never the one over the whole repository
            shown = ("model.safetensors", "f" * 64, "2026-01-01", "1" * 40)
            wanted = lambda sha: [("org/new-4bit", "", sha, "2026-02-03")]  # noqa: E731
            got, = public_files.lines_of("org/new-4bit", wanted(whole), (False, [shown]))
            self.assertEqual([got[k] for k in ("sha256", "file", "repository", "revision", "since", "grade")],
                             [whole, "-", "org/new-4bit", "2" * 40, "2026-02-01", "1"])
            public_files.write(public_files.TABLE, [got])
            public_files.load.cache_clear()     # the table was read above
            self.assertEqual(public_files.find("org/new-4bit", "", whole, "2026-02-03")["grade"], "1")
            for sha, gate in ((whole, "manual"), (whole, None), ("e" * 64, False)):     # a closed repository, or a sum that the list does not have
                self.assertEqual([x["grade"] for x in public_files.lines_of("org/new-4bit", wanted(sha), (gate, [shown] if gate is not None else []))], ["3"])

    def test_an_mlx_folder_without_the_merges_file_is_the_public_one(self):
        """The lists do not fetch merges.txt, so a Mac's folder has another sum than the whole repository."""
        repo, revision, whole = "org/new-4bit", "2" * 40, "a" * 64
        shas = {"model.safetensors": "b" * 64, "config.json": "c" * 64, "tokenizer.json": "d" * 64}
        here = {name: {"sha256": sha} for name, sha in {**shas, "merges.txt": "e" * 64, "README.md": "f" * 64}.items()}
        fetched = model_bits.content_key(shas)
        with tempfile.TemporaryDirectory() as folder, patch.object(measured_files, "names_at", lambda *at: here if at == (repo, revision) else {}):
            self.assertEqual(public_files.as_fetched(repo, revision), fetched)
            (Path(folder) / "models").mkdir()
            file = {"runtime": "mlx-swift", "repo": repo, "file": "", "revision": revision, "sha256": whole}
            for changed, known in (({}, {whole, fetched}), ({"revision": "3" * 40}, {whole})):      # no file of that other revision is on record
                (Path(folder) / "models/tracked-models.json").write_text(json.dumps({"models": [{"files": [{**file, **changed}]}]}))
                public_files.followed.cache_clear()
                self.assertEqual(public_files.followed(folder), dict.fromkeys(known, (repo, "-", changed.get("revision", revision))))
        public_files.followed.cache_clear()

    def test_a_tracked_mlx_checksum_needs_no_measured_files(self):
        repo, revision = "mlx-community/granite-4.0-350m-8bit", "eb6deff30cdaa82dfa4214e6ffb62788d491854a"
        whole = "41e6cfa4569045dc534096e6687e81b5ca5ab891010dcb2a9a1f05aadd907a86"
        fetched = "776e29ea8a3a01c29ceaecfecfe489bc203aa6e113ac1ec68ac65836c08efe7e"
        public_files.followed.cache_clear()
        self.addCleanup(public_files.followed.cache_clear)
        with patch.object(public_files, "as_fetched", return_value=None):
            known = public_files.followed(ROOT)
        self.assertIn(fetched, known)
        self.assertEqual(known[fetched], known[whole])
        self.assertEqual(known[fetched], (repo, "-", revision))
        self.assertNotIn("0" * 64, known)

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

    def test_a_gap_of_a_new_record_is_a_warning_first(self):
        import new_records
        gaps, day = [("2026-12-21", "an old gap"), ("2026-12-22", "a new\ngap"), ("2026-12-26", "one of a clock ahead")], datetime.date(2026, 12, 25)
        for env, begins in (({"GITHUB_ACTIONS": "true"}, "::warning title=A new record needs a person::a new gap"), ({"GITHUB_ACTIONS": ""}, "needs a person until 2026-12-25: a new")):
            with patch.dict("os.environ", env), contextlib.redirect_stdout(io.StringIO()) as said:
                self.assertEqual(new_records.overdue(gaps, day), ["an old gap"])
            self.assertTrue(said.getvalue().startswith(begins + "\n"), said.getvalue())
            self.assertNotIn("old gap", said.getvalue())
            self.assertIn("one of a clock ahead", said.getvalue())

    def test_a_file_without_a_line_is_named(self):
        with open(SUMMARY, encoding="utf-8", newline="") as fh:
            rows = csv.DictReader(fh)
            row = next(x for x in rows if x["runtime"] == "litert-lm" and x["model_sha256"])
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

    def test_a_replaced_file(self):
        line = lambda sha, file, since, **more: {**dict.fromkeys(public_files.COLUMNS, "-"), "sha256": sha * 64, "file": file, "since": since,  # noqa: E731
                                                 "repository": "org/x", "revision": "r", "grade": "1", **more}
        lines = [line("a", "one.bin", "2026-01-01"), line("b", "one.bin", "2026-02-01"),
                 line("c", "back.bin", "2026-01-01"), line("d", "back.bin", "2026-02-01"), line("c", "back.bin", "2026-03-01"),
                 line("e", "day.bin", "2026-01-01"), line("f", "day.bin", "2026-01-01"),
                 line("0", "old.bin", "2026-01-01"), line("0", "new.bin", "2026-01-01"), line("1", "old.bin", "2026-02-01")]
        with tempfile.TemporaryDirectory() as folder, patch.object(public_files, "TABLE", str(Path(folder) / "files.tsv")):
            public_files.load.cache_clear()
            self.addCleanup(public_files.load.cache_clear)
            public_files.write(public_files.TABLE, lines)
            told = lambda name, sha, day="2026-04-01": public_files.replaced("org/x", name, sha and sha * 64, day)  # noqa: E731
            for name, sha, want in (("one.bin", "a", True), ("one.bin", "b", False), ("back.bin", "c", False), ("back.bin", "d", True), ("day.bin", "e", False),
                                    ("old.bin", "0", True), ("new.bin", "0", False), ("alias.bin", "0", False), ("one.bin", "", False), ("one.bin", "9", False)):
                self.assertEqual(told(name, sha), public_files.REPLACED if want else "", (name, sha))
            self.assertEqual(told("one.bin", "", "2026-01-15"), public_files.REPLACED)      # no sum in the record: the content of its day
        on_hub = [("one.bin", "b" * 64, "2026-02-01", "r"), ("back.bin", "d" * 64, "2026-04-01", "s"), ("day.bin", "7" * 64, "2026-04-02", "t"),
                  ("other.bin", "8" * 64, "2026-04-02", "u"), ("new.bin", "-", "2026-04-02", "v")]
        new = public_files.put_since(lines, on_hub)
        self.assertEqual([(x["file"], x["sha256"][:1], x["since"], x["revision"]) for x in new], [("back.bin", "d", "2026-04-01", "s"), ("day.bin", "7", "2026-04-02", "t")])

    def test_the_summary_identifies_the_opened_core_ai_export(self):
        import build_summary

        sha = "a" * 64
        first = {"repo": "org/export", "revision": "r", "file": "one.aimodel/main.mlirb", "sha256": sha}
        second = dict(first, file="two.aimodel/main.mlirb", sha256="b" * 64)
        record = {"model": {"id": "core-ai/tiny"}, "device": {"systemName": "iOS"}, "timestamp": "2026-12-24T01:00:00Z",
                  "task": "short-chat", "metrics": {"decodeTokensPerSecond": 12}}
        for runtime, opened, want in (
            ("core-ai", [first], sha),
            ("core-ai", [first, second], None),
            ("core-ai", [first, dict(second, sha256=sha)], None),
            ("core-ai", [], None),
            ("core-ai", None, None),
            ("core-ai", [dict(first, sha256="g" * 64)], None),
            ("core-ai", [dict(first, sha256=int("1" * 64))], None),
            ("core-ai-ane", [dict(first, repo="-", revision="-", file="-")], sha),       # an export that is not published
            ("core-ai", [None], None),
            ("mlx-swift", [dict(first, file="model.safetensors")], None),
            ("mlx-swift", [first], None),
        ):
            with self.subTest(runtime=runtime, opened=opened):
                conditions = {} if opened is None else {"openedFiles": opened}
                row = build_summary.device_row("/none/r.json", dict(record, runtime=runtime, conditions=conditions), {}, campaign="c")
                self.assertEqual(row["model_sha256"], want)
                self.assertEqual(build_summary.as_csv_row(row)["model_sha256"], want or "")


if __name__ == "__main__":
    unittest.main()

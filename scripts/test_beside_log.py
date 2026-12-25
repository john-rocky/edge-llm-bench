#!/usr/bin/env python3
"""scripts/beside_log.py: what other programs did beside each launch, from a log of the computer, and that the summary goes by it.
Made-up runs and a made-up log; no device, no network."""
import argparse
import csv
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import beside_log  # noqa: E402
import build_summary  # noqa: E402
import dashboard_post  # noqa: E402

START = beside_log.second("2026-12-20T15:00:00Z")
TOOL = f"""#!{sys.executable}
import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
first, last = map(int, sys.argv[1:])
with open(os.path.join(here, "asked"), "a") as fh:
    print(first - {START}, last - {START}, file=fh)
for at, cores in json.load(open(os.path.join(here, "log.json"))):
    if first <= at + {START} <= last:
        print(at + {START}, cores, sep="\\t")
sys.exit(os.path.exists(os.path.join(here, "broken")))
"""


class Log(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.tool = self.root / "tool"
        self.tool.write_text(TOOL, encoding="utf-8")
        self.tool.chmod(0o755)

    def log(self, seconds):
        (self.root / "log.json").write_text(json.dumps(seconds), encoding="utf-8")

    def runs(self, name, files):
        """A set of runs: {file: [(second, is it the pass that never counts)]}"""
        folder = self.root / "results/raw" / name
        folder.mkdir(parents=True, exist_ok=True)
        for file, records in files.items():
            (folder / file).write_text("".join(json.dumps({
                "runtime": "mlx-swift", "timestamp": f"2026-12-20T15:{at // 60:02d}:{at % 60:02d}Z", "metrics": {"coldRun": cold, "decodeTokensPerSecond": 20.0},
                "device": {"systemName": "macOS"}, "conditions": {"busyOthers": ["x:133%"]}}) + "\n" for at, cold in records), encoding="utf-8")
        return f"results/raw/{name}"

    def table(self, folder):
        path = self.root / folder / beside_log.NAME
        if not path.exists():
            return None
        with open(path, encoding="utf-8", newline="") as fh:
            header, *lines = csv.reader(fh, delimiter="\t")
        self.assertEqual(tuple(header), beside_log.COLUMNS)
        return [line[1:3] + line[5:] for line in lines]

    def test_a_launch_is_read_for_the_seconds_of_its_counted_passes(self):
        self.log([(at, 0.5) for at in range(100, 111)] + [(at, 2.0) for at in range(200, 205)] + [(300, 4.0)])
        folder = self.runs("2026-12-20-x-mac", {
            "a.jsonl": [(100, True), (104, False), (110, False), (200, True), (208, False)],      # two launches; the log ends inside the second one
            "b.jsonl": [(300, True), (300, False)],                                               # passes shorter than a second: from two seconds before them on
            "c.jsonl": [(400, True), (404, False)],                                               # the log has nothing of it
            "d.jsonl": [(100, True)]})                                                            # no counted pass
        self.assertEqual(beside_log.fill(str(self.root), [folder], str(self.tool)), ["other programs beside 3 launches"])
        self.assertEqual(self.table(folder), [["a.jsonl", "1", "2", "11", "11", "0.50", "0.50"], ["a.jsonl", "2", "1", "9", "5", "2.00", "2.00"],
                                              ["b.jsonl", "1", "1", "1", "1", "4.00", "4.00"]])
        self.assertEqual((self.root / "asked").read_text(), "100 404\n")                          # asked once for the whole set

    def test_the_summary_goes_by_the_file_of_the_folder(self):
        self.log([(at, 0.25) for at in range(100, 111)])
        folder = self.runs("2026-12-20-x-mac", {"a.jsonl": [(100, True), (110, False)]})
        path = self.root / folder / "a.jsonl"
        records = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual([build_summary.beside_of(path, d) for d in records], [(1.33, "before the start")] * 2)
        beside_log.fill(str(self.root), [folder], str(self.tool))
        build_summary._beside_counted.cache_clear()
        self.assertEqual([build_summary.beside_of(path, d) for d in records], [(0.25, "counted passes")] * 2)
        self.assertEqual(build_summary.beside_of(self.root / folder / "b.jsonl", records[0]), (1.33, "before the start"))

    def test_only_a_mac_is_asked_about(self):
        self.log([(100, 1.0), (101, 1.0), (102, 1.0)])
        folder = self.runs("2026-12-20-x-ios", {"a.jsonl": [(100, True), (102, False)]})
        self.assertEqual(beside_log.fill(str(self.root), [folder], str(self.tool)), [])
        self.assertEqual((self.table(folder), (self.root / "asked").exists()), (None, False))

    def test_a_log_that_does_not_answer_stops_nothing(self):
        folder = self.runs("2026-12-20-x-mac", {"a.jsonl": [(100, True), (102, False)]})
        said = "no log of other programs for 2026-12-20-x-mac"
        self.log([(100, 1.0), (101, 1.0), (102, 1.0)])
        (self.root / "broken").touch()
        self.assertEqual(beside_log.fill(str(self.root), [folder], str(self.tool)), [f"{said} (OSError)"])
        self.assertEqual(beside_log.fill(str(self.root), [folder], str(self.root / "none")), [f"{said} (FileNotFoundError)"])
        (self.root / "broken").unlink()
        for odd in "x", "nan", "inf":
            self.log([(100, odd)])
            self.assertEqual(beside_log.fill(str(self.root), [folder], str(self.tool)), [f"{said} (ValueError)"])
        self.assertIsNone(self.table(folder))
        self.log([(100, 1.0), (101, 1.0), (102, 1.0)])
        beside_log.fill(str(self.root), [folder], str(self.tool))
        kept = self.table(folder)
        self.log([])                          # the log is gone when the set is posted once more
        self.assertEqual(beside_log.fill(str(self.root), [folder], str(self.tool)), [])
        self.assertEqual((self.table(folder), len(kept)), (kept, 1))

    def test_every_form_of_a_record_file_is_read(self):
        self.log([(at, 0.5) for at in range(100, 111)])
        folder = self.runs("2026-12-20-x-mac", {"a.jsonl": [(100, True), (110, False)], "b.jsonl": [(100, True), (110, False)], "c.jsonl": [(100, True), (110, False)]})
        a, b, c = (self.root / folder / f"{name}.jsonl" for name in "abc")
        a.write_text(a.read_text().replace("Z\"", ".007845+00:00\""))              # a runner's other form of the same time
        b.write_text("RUNNER_BEGIN native ...\n\n[1]\n" + b.read_text())            # its own lines between the records
        c.write_text(c.read_text().replace("2026-12-20T15:01:50Z", "yesterday"))      # only this file has no line then
        self.assertEqual(beside_log.fill(str(self.root), [folder], str(self.tool)), ["other programs beside 2 launches"])
        self.assertEqual(self.table(folder), [[f"{name}.jsonl", "1", "1", "11", "11", "0.50", "0.50"] for name in "ab"])

    def test_a_second_call_makes_no_line_worse(self):
        everything = [(at, 0.5) for at in range(100, 111)] + [(at, 1.5) for at in range(200, 205)]
        self.log(everything)
        folder = self.runs("2026-12-20-x-mac", {"a.jsonl": [(100, True), (110, False), (200, True), (204, False)]})
        beside_log.fill(str(self.root), [folder], str(self.tool))
        whole = self.table(folder)
        self.assertEqual([line[1] for line in whole], ["1", "2"])
        for fewer in (everything[-5:], everything[5:]):       # the log has let go of the first launch, or of a part of it
            self.log(fewer)
            beside_log.fill(str(self.root), [folder], str(self.tool))
            self.assertEqual(self.table(folder), whole)
        self.log(everything[-5:])
        (self.root / folder / beside_log.NAME).write_text("another table\n")
        beside_log.fill(str(self.root), [folder], str(self.tool))
        self.assertEqual(self.table(folder), whole[1:])

    def test_a_row_that_stays_back_has_no_line(self):
        self.log([(at, 0.5) for at in range(100, 111)])
        folder = self.runs("2026-12-20-x-mac", {name: [(100, True), (110, False)] for name in ("a.jsonl", "b.jsonl")})
        beside_log.fill(str(self.root), [folder], str(self.tool))
        beside_log.leave_out(str(self.root), set())
        self.assertEqual([line[0] for line in self.table(folder)], ["a.jsonl", "b.jsonl"])
        beside_log.leave_out(str(self.root), {f"{folder}/a.jsonl", "results/raw/another-mac/a.jsonl"})
        self.assertEqual([line[0] for line in self.table(folder)], ["b.jsonl"])
        beside_log.leave_out(str(self.root), {f"{folder}/a.jsonl", f"{folder}/b.jsonl"})
        self.assertIsNone(self.table(folder))

    def test_who_names_the_program(self):
        with mock.patch.dict(os.environ, {"BENCH_BESIDE_LOG": ""}):
            self.assertEqual(beside_log.program(str(self.root)), "")
            (self.root / "ops").mkdir()
            (self.root / "ops/local-paths.json").write_text('{"beside_log": "~/tool"}')
            self.assertEqual(beside_log.program(str(self.root)), os.path.expanduser("~/tool"))
            with mock.patch.dict(os.environ, {"BENCH_BESIDE_LOG": "/x/tool"}):
                self.assertEqual(beside_log.program(str(self.root)), "/x/tool")

    def test_a_post_writes_the_file_before_it_looks_at_the_set(self):
        self.log([(100, 1.0), (101, 1.0), (102, 1.0)])
        folder = self.runs("2026-12-20-x-mac", {"a.jsonl": [(100, True), (102, False)]})
        with mock.patch.dict(os.environ, {"BENCH_BESIDE_LOG": str(self.tool)}):
            for dry, there in ((True, False), (False, True)):
                with mock.patch.object(dashboard_post, "scrub", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    dashboard_post.post(str(self.root), [folder], {}, argparse.Namespace(dry_run=dry, user="x", allow_subset=False), {}, self.tmp.name)
                self.assertEqual(self.table(folder) is not None, there, dry)
            asked = (self.root / "asked").read_text()         # one that HEAD holds is not written anew: no commit might follow
            with mock.patch.object(dashboard_post, "rev", side_effect=lambda top, name: name == f"HEAD:{folder}/{beside_log.NAME}"), \
                    mock.patch.object(dashboard_post, "scrub", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                dashboard_post.post(str(self.root), [folder], {}, argparse.Namespace(dry_run=False, user="x", allow_subset=False), {}, self.tmp.name)
            self.assertEqual((self.root / "asked").read_text(), asked)


if __name__ == "__main__":
    unittest.main()

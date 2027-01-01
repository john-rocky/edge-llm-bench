#!/usr/bin/env python3
"""The live report, with a fixed checkout and deliberately inconsistent inputs."""
import contextlib
import csv
import gzip
import io
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

if __name__ == "__main__":
    from frozen_records import checkout
    checkout()

import first_steps
import records_fit as fit


class Records(unittest.TestCase):
    def test_only_the_files_without_addresses_are_named(self):
        with fit.SUMMARY.open(newline="") as fh:
            row = next(r for r in csv.DictReader(fh) if r["runtime"] == "litert-lm" and r["model_sha256"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "results/summary/device-runs.csv")
            path.parent.mkdir(parents=True)
            with path.open("w", newline="") as fh:
                out = csv.DictWriter(fh, row)
                out.writeheader()
                out.writerows([row, dict(row, model_sha256="0" * 64)])
            with patch.object(fit.public_files, "ROOT", folder):
                finding, = fit.addresses()
            self.assertIn("0" * 12, finding)
            self.assertIn("public_files.py --refresh", finding)

    def test_changed_limits_and_missing_lines_have_an_action(self):
        def recount(argv):
            self.assertEqual(argv, ["--check"])
            print("GPU. Known difference. 12 runs")
            print("CPU. Changed. 20 runs")
            print("  whole: 60 -> 120 (expected 60)")
            print("Missing line: iPhone")
            return 1
        with patch.object(first_steps, "main", recount):
            first, second = fit.steps()
        self.assertIn("60 -> 120", first)
        self.assertIn("Missing line: iPhone", second)
        self.assertTrue(all("first_steps.py --runs" in line for line in (first, second)))

    def test_a_missing_hand_limit_is_named(self):
        gone = ("iPhone 18 Pro", "GPU", "later", "")
        left = [x for x in first_steps.prompt_clock.first_steps() if first_steps.kind(x) != gone]
        with patch.object(first_steps.prompt_clock, "first_steps", return_value=left), patch.object(first_steps, "main", return_value=0):
            gap, = fit.steps()
        self.assertIn("iPhone 18 Pro, GPU, later pass", gap)
        self.assertIn("methodology/first-steps.tsv", gap)

    def test_a_damaged_summary_line_does_not_hide_other_findings(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            path = Path(tmp, "device-runs.csv")
            path.write_text("campaign,platform,timestamp,runtime,model_id,task\nbroken\nc,mac,2026-01-01,x,m,chat\n")
            stack.enter_context(patch.object(fit, "SUMMARY", path))
            for name in ("one_answer", "addresses", "steps", "distances", "states", "annotations", "costs", "files", "week", "mac_weeks"):
                stack.enter_context(patch.object(fit, name, return_value=[]))
            for name in ("windows", "planning", "trials"):
                stack.enter_context(patch.object(fit, name, return_value=[name]))
            gap, *later = fit.found()
            self.assertIn("device-runs.csv line 2", gap)
            self.assertEqual(later, ["windows", "planning", "trials"])
            rows, = fit.trials.call_args.args
            self.assertEqual([x["runtime"] for x in rows], ["x"])

    def test_widths_need_a_count_or_a_neighbour(self):
        lines = fit.widths.lines().copy()
        key = next(k for k, v in lines.items() if not int(v["sets"]))
        lines[key] = dict(lines[key], width_percent="999")
        with patch.object(fit.widths, "lines", return_value=lines):
            self.assertTrue(any(", ".join(key) in line and "widths.py" in line for line in fit.distances([])))

    def test_each_repair_needs_a_run_even_if_another_rule_matches_first(self):
        row = dict(harness_stamp="abc", platform="mac", runtime="x-cpu", task="chat", model_id="m", timestamp="2026-01-01")
        rule = dict(platforms=["mac"], engines=["*-cpu"], tasks=["*"], models=["m"],
                    before="2026-01-02", stamp_has="bc", stamp_lacks="bcd", name="first")
        for changed in ({}, {"before": row["timestamp"]}, {"stamp_has": "d"}, {"stamp_lacks": "a"}, {"engines": ["*-gpu"]}):
            candidate = dict(rule, **changed)
            with self.subTest(changed=changed), patch.object(fit.board, "_repairs", return_value=[candidate]):
                self.assertEqual(fit.matches(candidate, row), bool(fit.board.before_repair(row)))

    def test_only_the_conflicting_content_is_reported(self):
        item = {"sha256": "a" * 64, "bytes": 42, "files": ["model.gguf"], "model_id": "org/model"}
        registry = {"artifacts": [dict(item, sha256=str(n) * 64) for n in range(10)] +
                    [item, dict(item, bytes=43)]}
        with patch.object(fit.bench_common, "_load_json", return_value=registry), \
                patch.object(fit, "ROOT", Path("empty")):
            conflicts = [line for line in fit.files([]) if "Conflicting sizes" in line]
        self.assertEqual(len(conflicts), 1)
        self.assertIn(item["sha256"], conflicts[0])
        self.assertIn("artifact-bytes.json", conflicts[0])

    def test_two_rates_must_name_their_launches(self):
        lines = [{"engine": "x", "how": "measured", "records": [], "times": [1, 1]},
                 {"engine": "y", "how": "measured", "records": ["set"], "times": [1, 1]}]
        with patch.object(fit.board, "_reserved_lines", return_value=lines), patch.object(fit, "table", return_value=[]):
            gap, = fit.costs()
        self.assertIn("for x in devices/reserved-context.json", gap)

    def test_a_broken_input_does_not_hide_the_next_finding(self):
        def broken():
            yield "kept"
            raise ArithmeticError("two\nlines")
        with patch.object(fit, "addresses", broken), patch.object(fit, "steps", return_value=["repair\nthis"]), \
                contextlib.ExitStack() as stack, contextlib.redirect_stdout(io.StringIO()) as output:
            for name in ("one_answer", "distances", "states", "annotations", "costs", "files", "windows", "planning", "week", "mac_weeks", "trials"):
                stack.enter_context(patch.object(fit, name, return_value=[]))
            self.assertIsNone(fit.main())
        kept, first, second = output.getvalue().splitlines()
        self.assertEqual(kept, "kept")
        self.assertIn("two lines", first)
        self.assertIn("rerun", first)
        self.assertEqual(second, "repair this")

    def test_an_answer_that_differs_is_named(self):
        """One place that turns an order round, on the fixed captures: the pair and both answers are in the finding."""
        import test_same_answer as same
        with fit.SUMMARY.open(newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([x for x in fit.one_answer(rows) if x.startswith("Two answers")], [])
        page = same.page
        with patch.object(same, "page", lambda results: {k: ((9, "wrong"), why) for k, (_, why) in page(results).items()}):
            wrong = [x for x in fit.one_answer(rows) if x.startswith("Two answers")]
        self.assertGreater(len(wrong), 20)
        self.assertIn("bench page: (9, 'wrong')", wrong[0])
        self.assertIn("mend it", wrong[0])

    def test_github_without_a_summary(self):
        with patch.dict("os.environ", clear=True), patch.object(fit, "found", return_value=["first", "second"]), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            fit.main(["--github"])
        self.assertEqual(output.getvalue().splitlines(), ["first", "second"])

    def test_the_warnings_of_a_run(self):
        for count in (0, 9, 10, 12):
            with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as output, \
                    patch.dict("os.environ", GITHUB_STEP_SUMMARY=str(Path(folder, "summary"))):
                fit.on_github([f"text {n} at 5%" for n in range(count)])
                self.assertEqual(Path(folder, "summary").read_text().count("    text "), count)
            lines = output.getvalue().splitlines()
            self.assertEqual(len(lines), min(count, 9) + 1)
            self.assertEqual(lines[-1], f"::notice title=Records and lists::{count} findings, {max(0, count-9)} more on the run page")
            self.assertTrue(all(x.endswith("5%25") for x in lines[:-1]))

    def test_findings_reach_the_run_page_before_the_next_reader(self):
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as output:
            path = Path(folder, "summary")
            def findings():
                yield "5%,a::b %0A\r\n::error::next"
                self.assertIn("5%", path.read_text())
                yield "5%,a::b %0A\r\n::error::next"
            with patch.dict("os.environ", GITHUB_STEP_SUMMARY=str(path)), patch.object(fit, "found", findings):
                fit.main(["--github"])
            warning, notice = output.getvalue().splitlines()
            self.assertTrue(warning.startswith("::warning title=Records and lists::2 × 5%25,"))
            self.assertIn("%250A", warning)
            self.assertEqual(warning.count("::"), 2)
            self.assertIn("::2 findings, 0 more", notice)

    def test_a_bad_quote_names_the_physical_line_and_the_skipped_checks(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            path = Path(tmp, "device-runs.csv")
            path.write_text('campaign,platform,timestamp,runtime,model_id,task\n\n"broken\n')
            stack.enter_context(patch.object(fit, "SUMMARY", path))
            for name in ("addresses", "steps", "costs", "windows", "planning", "week"):
                stack.enter_context(patch.object(fit, name, return_value=[]))
            stack.enter_context(patch.object(fit.forms, "load", return_value=[]))
            stack.enter_context(patch.object(fit.forms, "sources", return_value=["broken trial source"]))
            said = "\n".join(fit.found())
            self.assertIn("device-runs.csv line 3", said)
            self.assertIn("one_answer", said)
            self.assertIn("broken trial source", said)
            self.assertEqual(len(said.splitlines()), 2)
            with patch.object(Path, "open", side_effect=RuntimeError("read broke")), patch.object(fit, "addresses", return_value=["next"]):
                findings = fit.found()
                self.assertIn("read broke", next(findings))
                self.assertEqual(next(findings), "next")

    def test_the_recount_reports_damage_to_the_morning_reader(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "first-steps.tsv")
            path.write_text(Path(first_steps.TABLE).read_text().replace("\t210\t", "\toops\t", 1))
            with patch.object(first_steps, "TABLE", path):
                self.assertIn("first-steps.tsv line 2", "\n".join(fit.steps()))

    def test_a_bad_summary_number_is_identified_before_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "device-runs.csv")
            path.write_text("campaign,platform,timestamp,runtime,model_id,task,decode_tps\n\nc,mac,2026-03-01,x,m,chat,oops\n")
            with patch.object(fit, "SUMMARY", path), patch.object(fit, "one_answer", return_value=["comparison"]):
                self.assertRegex(next(fit.found()), r"device-runs.csv line 3.*decode_tps")

    def test_damaged_width_or_open_quote_in_a_list(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "widths.tsv")
            path.write_text("sets\twidth_percent\n1\toops\n")
            with patch.object(fit.widths, "WIDTHS_TSV", path), self.assertRaisesRegex(ValueError, "widths.tsv line 2"):
                list(fit.distances([]))
            path.write_text('# comment\nname\n\n"open')
            with self.assertRaisesRegex(ValueError, "widths.tsv line 4"):
                fit.table(path)

    def test_card_orders_need_numbers_and_words(self):
        import test_same_answer as same
        shared = dict.fromkeys(("leaderboard", "bench compare", "dashboard", "bench page"), 20)
        for orders, words in ((0, 0), (50, 1), (51, 0), (51, 1)):
            with self.subTest(orders=orders, words=words), patch.object(same, "newest_sets", return_value=contextlib.nullcontext(("here", []))), \
                    patch.object(same, "asked_everywhere", return_value=(shared, [], 0, 0)), patch.object(same, "listed"), \
                    patch.object(same, "cards", return_value=(orders, words, [])):
                self.assertEqual(bool(list(fit.one_answer([]))), orders <= 50 or not words)

    def test_planning_without_a_temporary_schedule(self):
        import model_list
        import where_row
        with patch.object(model_list, "coverage", return_value=["gap"]), patch.object(model_list, "load"), \
                patch.object(where_row, "Lists"), patch.object(where_row, "load", return_value=[]):
            self.assertTrue(any("gap" in message for message in list(fit.planning())))

    def test_a_mac_file_that_leads_the_page_needs_a_reason(self):
        import mac_times
        import model_list as ml
        fast = {"llama.cpp": {"runs": ["known", "gone"], "device": "Mac A"}}
        m = {"name": "Model-1B", "files": [dict(repo="org/a", file="a.gguf"), dict(repo="org/copy", file="c.gguf")], "fastest": fast}
        line = {"arm": "llama.cpp", "variant": ""}
        page = Mock(model_name=lambda *_: "Model-1B", file_title=lambda _: "b.gguf",
                    build_rows=lambda *_: {("", "", "", ml.TASKS["mac"][0]): [{"model": "Model-1B", "cells": {1: line}, "eligible": [1]}]})
        rows = [{"platform": "mac", "campaign": "results/raw/known", "device": "Mac A"}]
        for files, notice, fits, number in (({("llama.cpp", ""): 1}, "", (), 2), ({("llama.cpp", ""): 1}, "", (1,), 1),
                                            ({("llama.cpp", ""): 1}, "Model-1B llama.cpp: b.gguf waits", (), 1),
                                            ({("llama.cpp", ""): 1}, "Model-1B llama.cpp: org/copy/c.gguf waits", (), 2),
                                            ({("llama.cpp", ""): 1}, "Model-1B llama.cpp: org/copy/c.gguf waits", m["files"][1:], 1),
                                            ({}, "", (), 2), ({}, "Model-1B — no file yet", (), 1)):
            with self.subTest(files=files, notice=notice, fits=fits), \
                    patch.multiple(ml, load=lambda: {"models": [m]}, week_order=lambda d: d["models"], week_files=lambda *_: (None, files),
                                   fastest=lambda d, notices: notices.append(notice)), \
                    patch.multiple(mac_times, standings=page, runs=lambda: ([], set(), {}), matches=lambda _, f: f in fits):
                found = list(fit.mac_weeks(rows))
                self.assertEqual(len(found), number, found)
                self.assertIn("run gone on Mac A", found[0])

    def test_samples_have_no_home_paths(self):
        for path in (Path(__file__).parent / "testdata/records").rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                if path.suffix == ".gz":
                    data = gzip.decompress(data)
                self.assertIsNone(re.search(rb"~/|/Users/|/home/|[A-Za-z]:\\+Users\\+", data), path)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Device-free checks of the run-ended-rule: scripts/run_flags.py and every reader that uses its table.

The runners' code is read for the flags it can write, so a new flag without a line in the table fails here before a
record carries it. Fixtures live in temp dirs; results/ is neither read nor written.

  python3 scripts/test_run_flags.py
"""
import argparse
import ast
import contextlib
import csv
import datetime
import io
import json
import os
import pathlib
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_summary  # noqa: E402
import compare  # noqa: E402
import dashboard_job  # noqa: E402
import longctx_ab_report  # noqa: E402
import regression_diff  # noqa: E402
import regression_watch  # noqa: E402
import render_dashboard  # noqa: E402
import render_dashboard_html  # noqa: E402
import render_leaderboard  # noqa: E402
import run_flags  # noqa: E402
import session_check  # noqa: E402
from render_leaderboard import arm_row  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1]
CAMPAIGN = "results/raw/2026-12-23-fixture-android"
# the files whose code writes a record's flags
RUNNERS = ["android/bench/endurance_cell.py", "android/bench/parsers.py", "android/bench/run_cell.py",
           "android/bench/run_profile.py", "android/ddp/record.py", "scripts/executorch_mac.py",
           "scripts/import_litert_cli.py", "scripts/litertlm_npu_mac.py", "scripts/mlxlm_mac.py",
           "scripts/run_windows_matrix.py"]
# the files that name protocolFlags and only read it
READERS = ["android/bench/run_campaign.py", "scripts/build_summary.py", "scripts/dashboard_post.py", "scripts/pair.py",
           "scripts/run_flags.py", "scripts/session_check.py"]
# one flag of each line of the table that ends the run, and of each that tells something
ENDING = ["engine-exit-1", "engine-exit-None", "engine-exit--9", "engine-timeout", "timeout", "host-adb-failure",
          "run raised", "warm-up raised", "stop-error", "stop-cancelled", "stop-hang", "status-failed",
          "endurance-crash", "benchmark-iteration-count-1-expected-2", "iteration-1-incomplete-metrics",
          "invalid-decode", "model-benchmark-output-missing", "stats-line-count-2", "stats-line-unparsable",
          "stats-report-missing", "stats-report-incomplete", "stats-rate-mismatch",
          "counter-prompt_tps-not-positive-finite", "echo-mismatch", "prompt-token-count-mismatch",
          "decode-token-count-mismatch", "native-count-line-missing", "native-count-line-count-2",
          "prefill-turns-not-one", "prefill-calls-not-one", "prefill-not-one-forward", "decode-depth-mismatch",
          "generated-3-of-256", "real-long-prompt-not-prefilled", "output-budget-exceeded",
          "iteration-2-output-budget-exceeded", "context-budget-exceeded", "iteration-1-context-budget-exceeded",
          "allocation-witness-missing", "allocation-witness-mismatch"]
OFF_DEVICE = ["backend-not-registered", "gpu-preference-not-applied"]
OFF_TEXT = ["text-empty-or-degenerate", "text-off-task-screen", "text-repetition-loop"]
TELLING = ["cpu-capped", "cpu-capped-at-start", "end-state-unavailable"]


def setUpModule():
    warnings.simplefilter("ignore", ResourceWarning)


def record(minute=0, decode=20.0, flags=(), runtime="llama.cpp-gpu", **over):
    """One phone record; over replaces whole keys."""
    return {"schemaVersion": 1, "id": f"fixture-{minute}", "runtime": runtime, "engineVersion": "b1",
            "timestamp": f"2026-12-23T06:{minute:02d}:00Z", "task": "short-chat",
            "model": {"id": "org/model", "file": "m.gguf", "quantization": "Q4"},
            "device": {"systemName": "Android", "modelIdentifier": "FIXTURE-PHONE"},
            "conditions": {"contextTokens": 2048, **({"protocolFlags": list(flags)} if flags else {})},
            "metrics": {"decodeTokensPerSecond": decode, "promptTokensPerSecond": 100.0, "coldRun": True,
                        "initialThermalState": "nominal"}, **over}


def rows_of(records):
    """The records as device-runs.csv rows, every value a string."""
    return [build_summary.as_csv_row(build_summary.device_row(f"{CAMPAIGN}/app-path-android/{r['id']}.json", r, {},
                                                              campaign=CAMPAIGN)) for r in records]


def written(node):
    """The strings an expression can hold: constants, f-strings (each value read as 1), both sides of a condition."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, ast.JoinedStr):
        yield "".join(part.value if isinstance(part, ast.Constant) else "1" for part in node.values)
    else:
        parts = {ast.IfExp: ("body", "orelse"), ast.BinOp: ("left", "right"), ast.List: ("elts",), ast.Tuple: ("elts",),
                 ast.BoolOp: ("values",)}.get(type(node), ())
        for part in parts:
            value = getattr(node, part)
            for child in value if isinstance(value, list) else [value]:
                yield from written(child)


def flags_written(path):
    """{flag: line} of the flags a runner's code can write: what it puts into a list whose name ends in "flags", and a
    list it returns beside other values. Words of an engine's command line (they start with "-" or a space) are not."""
    found = {}

    def is_flags(node):
        text = ast.unparse(node).lower()
        return bool(re.search(r"flags(['\"]\])?$|setdefault\(['\"]protocolflags['\"], \[\]\)$", text))
    for node in ast.walk(ast.parse((ROOT / path).read_text(encoding="utf-8"))):
        values = []
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("append", "extend", "insert") and is_flags(node.func.value)):
            values = node.args
        elif isinstance(node, (ast.Assign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if len(targets) == 1 and isinstance(targets[0], ast.Tuple) and isinstance(node.value, ast.Tuple):
                pairs = zip(targets[0].elts, node.value.elts)
            else:
                pairs = [(target, node.value) for target in targets]
            values = [value for target, value in pairs if is_flags(target)]
        elif isinstance(node, ast.Dict):
            values = [value for key, value in zip(node.keys, node.values)
                      if isinstance(key, ast.Constant) and str(key.value).lower().endswith("flags")]
        elif isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple):
            values = [value for value in node.value.elts if isinstance(value, ast.List)]
        for value in values:
            for flag in written(value):
                if flag and flag[0] not in "- ":
                    found.setdefault(flag, node.lineno)
    return found


class Table(unittest.TestCase):
    def test_each_flag_has_one_line_and_its_verdict(self):
        for flags, verdict in ((ENDING, (run_flags.ENDS, run_flags.RUN_ENDED)),
                               (OFF_DEVICE, (run_flags.ENDS, run_flags.BACKEND)),
                               (OFF_TEXT, (run_flags.ENDS, run_flags.TEXT)), (TELLING, (run_flags.TELLS, run_flags.NONE))):
            for flag in flags:
                with self.subTest(flag):
                    self.assertEqual(run_flags.lookup(flag), verdict)
                    self.assertEqual(len([line for line in run_flags.TABLE if re.fullmatch(line[0], flag)]), 1)
        # and each line of the table is one of the flags above
        for pattern, *_ in run_flags.TABLE:
            self.assertTrue([f for f in ENDING + OFF_DEVICE + OFF_TEXT + TELLING if re.fullmatch(pattern, f)], pattern)

    def test_an_unknown_flag_stops_with_its_name(self):
        for flag in ("engine-melted", "cpu-capped-twice", "x-engine-exit-1", ""):
            with self.subTest(flag), self.assertRaisesRegex(run_flags.UnknownFlag, re.escape(repr(flag))):
                run_flags.lookup(flag)
        # a reader that passes over a file it cannot parse does not pass over this
        self.assertFalse(issubclass(run_flags.UnknownFlag, (ValueError, KeyError, OSError)))

    def test_every_flag_of_the_runners_is_in_the_table(self):
        by_file = {path: flags_written(path) for path in RUNNERS}
        for path, flags in by_file.items():
            self.assertTrue(flags, f"{path}: no flag read from its code")
            for flag, line in flags.items():
                if flag.startswith("1: 1"):
                    # mlxlm_mac's f"{what}: {the error}": what is the text its callers pass
                    source = (ROOT / path).read_text(encoding="utf-8")
                    names = re.findall(r'failed_run\([^,]+, "([^"]+)"', source)
                    self.assertGreaterEqual(len(names), 2)
                else:
                    names = [flag]
                for name in names:
                    with self.subTest(f"{path}:{line} {name}"):
                        run_flags.lookup(name)
        # nothing in the table that no runner writes, but the names flags_of gives to a record's other fields
        every = {flag for flags in by_file.values() for flag in flags} | {"run raised"}
        for pattern, *_ in run_flags.TABLE:
            if not pattern.startswith(("stop-", "status-", "endurance-")):
                self.assertTrue([flag for flag in every if re.fullmatch(pattern, flag)], f"no runner writes {pattern}")

    def test_every_file_that_names_the_flags_is_known_here(self):
        naming = [str(path.relative_to(ROOT)) for folder in ("android/bench", "android/ddp", "scripts")
                  for path in sorted((ROOT / folder).glob("*.py"))
                  if "test" not in path.name and "protocolFlags" in path.read_text(encoding="utf-8")]
        self.assertEqual(sorted(naming), sorted(RUNNERS + READERS))

    def test_the_apps_stop_reasons_are_in_the_table(self):
        source = (ROOT / "ios/BenchmarkApp/Sources/Runtimes/LLMRuntime.swift").read_text(encoding="utf-8")
        reasons = re.findall(r"case (\w+)", re.search(r"enum StopReason.*?\{(.*?)\}", source, re.S)[1])
        self.assertLessEqual({"stop", "length", "error"}, set(reasons))
        for reason in reasons:
            flags = run_flags.flags_of({"metrics": {"stopReason": reason}})
            self.assertEqual(flags, [] if reason in ("stop", "length") else [f"stop-{reason}"])

    def test_what_a_record_says_without_a_flag(self):
        for rec, want in (
                ({}, []), ({"status": "ok"}, []), ({"conditions": None, "metrics": None}, []),
                ({"conditions": {"exitCode": 0}}, []),
                ({"conditions": {"exitCode": 134}}, ["engine-exit-134"]),
                ({"conditions": {"exitCode": 1, "protocolFlags": ["engine-exit-1"]}}, ["engine-exit-1"]),
                ({"conditions": {"exitCode": 0, "launches": [{"exitCode": 0}, {"exitCode": 9}]}}, ["engine-exit-9"]),
                ({"status": "failed"}, ["status-failed"]),
                ({"status": "failed", "conditions": {"protocolFlags": ["timeout"]}}, ["timeout"]),
                ({"status": "failed", "conditions": {"protocolFlags": ["cpu-capped"]}}, ["cpu-capped", "status-failed"]),
                ({"status": "failed", "conditions": {"textCheck": {"status": "FAIL"}}}, []),
                ({"endurance": {"status": "completed"}}, []),
                ({"endurance": {"status": "crash"}, "metrics": {"stopReason": "error"}},
                 ["stop-error", "endurance-crash"]),
                ({"task": "native-benchmark-1024x256", "metrics": {"promptTokenCount": 1024, "generatedTokenCount": 256}}, []),
                ({"task": "native-benchmark-1024x256", "metrics": {"promptTokenCount": 1024, "generatedTokenCount": 100}},
                 ["decode-token-count-mismatch"]),
                ({"task": "native-benchmark-1024x256", "metrics": {"promptTokenCount": 9, "generatedTokenCount": 256}},
                 ["prompt-token-count-mismatch"]),
                ({"task": "native-benchmark-1024x256"}, []),
                ({"task": "short-chat", "metrics": {"promptTokenCount": 20, "generatedTokenCount": 100}}, []),
                ({"conditions": {"protocolFlags": ["run raised: ValueError: a, b: c"]}}, ["run raised"])):
            with self.subTest(rec):
                self.assertEqual(run_flags.flags_of(rec), want)
        for rec, name in (({"conditions": {"protocolFlags": ["engine-melted"]}}, "engine-melted"),
                          ({"metrics": {"stopReason": "melted"}}, "stop-melted"),
                          ({"status": "partial"}, "status-partial"),
                          ({"conditions": {"protocolFlags": "cpu-capped"}}, "not a list")):
            with self.subTest(rec), self.assertRaisesRegex(run_flags.UnknownFlag, name):
                run_flags.flags_of(rec)


class Pool(unittest.TestCase):
    """The summary and render_leaderboard.arm_row."""

    def test_a_run_that_ended_badly_is_in_no_number(self):
        for flag in ENDING:
            with self.subTest(flag):
                a = arm_row(rows_of([record(0, 20.0), record(1, 90.0, [flag]), record(2, 22.0)]))
                self.assertEqual((a["cold_median"], a["cold_n"], a["n"]), (21.0, 2, 2))
                self.assertEqual((a["run_ended_n"], a["run_ended_flags"], a["backend_off_n"]), (1, flag, 0))
                self.assertEqual(render_leaderboard.run_ended_reason(a), f"{flag} (1 of 3 runs)")
        for flag in OFF_DEVICE:
            with self.subTest(flag):
                a = arm_row(rows_of([record(0, 20.0), record(1, 90.0, [flag]), record(2, 22.0)]))
                self.assertEqual((a["cold_median"], a["cold_n"], a["run_ended_n"], a["backend_off_n"]), (21.0, 2, 0, 1))
                self.assertEqual(render_leaderboard.run_ended_reason(a), "backend-not-registered (1 of 3 runs)")
        for flag in OFF_TEXT:
            with self.subTest(flag):
                a = arm_row(rows_of([record(0, 20.0), record(1, 90.0, [flag]), record(2, 22.0)]))
                self.assertEqual((a["cold_median"], a["cold_n"], a["text_fail_n"], a["text_fail_flags"]),
                                 (21.0, 2, 1, flag))

    def test_a_run_whose_flag_tells_something_counts(self):
        for flag in TELLING:
            with self.subTest(flag):
                a = arm_row(rows_of([record(0, 20.0), record(1, 24.0, [flag])]))
                self.assertEqual((a["cold_median"], a["cold_n"], a["run_ended_n"]), (22.0, 2, 0))
                self.assertEqual(render_leaderboard.run_ended_reason(a), "")
        # the cap's own line still decides on a CPU arm
        capped = record(1, 24.0, ["cpu-capped"], runtime="llama.cpp")
        capped["conditions"]["cpuMaxFreqMHz"] = {"policy0": {"min": 1000, "hw": 2000, "cpus": "0-7"}}
        a = arm_row(rows_of([record(0, 20.0, runtime="llama.cpp"), capped]))
        self.assertEqual((a["cold_median"], a["cpu_capped_n"], a["run_ended_n"]), (20.0, 1, 0))

    def test_a_crash_gives_its_own_reason_before_the_empty_reply_it_leaves(self):
        crashed = record(1, None, ["engine-exit-1"])
        crashed["conditions"]["textCheck"] = {"status": "FAIL", "flags": ["text-empty-or-degenerate"]}
        a = arm_row(rows_of([crashed]))
        self.assertEqual((a["run_ended_n"], a["text_fail_n"], a["text_checked_n"]), (1, 0, 0))

    def test_a_summary_without_the_column_reads_as_before(self):
        rows = rows_of([record(0, 20.0), record(1, 22.0, ["cpu-capped"])])
        old = [{k: v for k, v in r.items() if k != "run_flags"} for r in rows]
        self.assertEqual(arm_row(old), arm_row(rows))

    def test_an_unknown_flag_stops_the_summary_and_the_pool(self):
        with tempfile.TemporaryDirectory(prefix="run-flags-") as tmp:
            folder = pathlib.Path(tmp, CAMPAIGN, "app-path-android")
            folder.mkdir(parents=True)
            out = pathlib.Path(tmp, "summary")
            out.mkdir()
            (folder / "good.json").write_text(json.dumps(record(0, 20.0, ["cpu-capped", "timeout"])))
            with patch.object(build_summary, "ROOT", tmp), patch.object(build_summary, "OUT", str(out)):
                path, n = build_summary.build_device()
                with open(path, newline="") as fh:
                    self.assertEqual([r["run_flags"] for r in csv.DictReader(fh)], ["cpu-capped,timeout"])
                (folder / "bad.json").write_text(json.dumps(record(1, 20.0, ["engine-melted"])))
                with self.assertRaisesRegex(run_flags.UnknownFlag, r"bad\.json: .*'engine-melted'"):
                    build_summary.build_device()
        self.assertEqual(n, 1)
        with self.assertRaisesRegex(run_flags.UnknownFlag, "engine-melted"):
            arm_row([dict(rows_of([record()])[0], run_flags="engine-melted")])


CELLS = """android llama.cpp org/model short-chat backend=gpu engine-build=b1 context-tokens=2048
android llama.cpp org/all short-chat backend=gpu engine-build=b1 context-tokens=2048
android llama.cpp org/off short-chat backend=gpu engine-build=b1 context-tokens=2048
"""


class Surfaces(unittest.TestCase):
    """The pages, the regression tools, the job's admission and the comparison report."""

    def setUp(self):
        self.records = [record(0, 20.0), record(1, 90.0, ["engine-timeout"]), record(2, 22.0)]
        self.records += [record(m, 50.0, [flag], model={"id": mid, "file": "m.gguf", "quantization": "Q4"})
                         for m, mid, flag in ((3, "org/all", "engine-exit-1"), (4, "org/all", "engine-exit-1"),
                                              (5, "org/off", "backend-not-registered"))]
        self.rows = rows_of(self.records)

    def test_the_dashboard_marks_the_number_and_names_the_reason(self):
        with tempfile.TemporaryDirectory(prefix="run-flags-dash-") as tmp:
            summary = os.path.join(tmp, "device-runs.csv")
            with open(summary, "w", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=build_summary.DEVICE_FIELDS)
                writer.writeheader()
                writer.writerows(self.rows)
            cells = os.path.join(tmp, "t.cells")
            pathlib.Path(cells).write_text(CELLS)
            out, _ = render_dashboard.build(cells, os.path.join(tmp, "none.json"), 10, datetime.date(2026, 12, 23),
                                            summary_csv=summary, raw_dirs=[tmp])
            by_model = {c["model_id"]: c for c in out}
            md = render_dashboard.render_md(out, cells, 10, datetime.date(2026, 12, 23))
            history = render_dashboard_html.history_rows(out, summary_csv=summary, raw_dirs=[tmp])
        c = by_model["org/model"]
        self.assertEqual((c["status"], c["decode_tps"], c["n"], c["run_ended"]),
                         ("measured", 21.0, 2, "engine-timeout (1 of 3 runs)"))
        self.assertIn("| 21.0 ⚠ 10% ✕ left out: engine-timeout (1 of 3 runs) |", md)
        for mid, why in (("org/all", "engine-exit-1 (2 of 2 runs)"), ("org/off", "backend-not-registered (1 of 1 runs)")):
            c = by_model[mid]
            self.assertEqual((c["status"], c["reason"], c["decode_tps"], c["n"]), ("run-ended", why, None, 0))
            self.assertIn(f"— (no valid run: {why})", md)
            self.assertIn(f"no valid run: {why}", render_dashboard_html.grid_entry(c, 100.0)[1])
        self.assertIn("2 had no valid run (every run ended badly)", md)
        self.assertIn("✕ left out: engine-timeout (1 of 3 runs)",
                      render_dashboard_html.grid_entry(by_model["org/model"], 100.0)[1])
        self.assertEqual([(h["model_id"], h["n"], h["run_ended"]) for h in history],
                         [("org/model", 2, "engine-timeout (1 of 3 runs)")])

    def test_the_leaderboard_says_so(self):
        self.assertEqual(render_leaderboard.run_ended_note(arm_row(self.rows[:3])),
                         " ✕ left out: engine-timeout (1 of 3 runs)")
        self.assertEqual(render_leaderboard.run_ended_note(arm_row(self.rows[:1])), "")
        source = (ROOT / "scripts/render_leaderboard.py").read_text(encoding="utf-8")
        self.assertEqual(source.count("{a['date']}{run_ended_note(a)} |"), 2)  # both tables' last column

    def test_the_regression_watch_reads_no_value_and_the_reason(self):
        a = arm_row(self.rows[3:5])
        status = regression_watch.headline_status(a, a["cold_median"])
        self.assertEqual(status, "run-ended:engine-exit-1 (2 of 2 runs)")
        self.assertTrue(status.startswith(regression_watch.NO_NUMBER))
        self.assertEqual(regression_watch.headline_status(arm_row(self.rows[:3]), 21.0), "measured")

    def test_the_regression_diff_counts_no_ended_run(self):
        self.assertEqual([regression_diff.counted(r, "decode_tps") for r in self.rows],
                         [20.0, None, 22.0, None, None, None])

        def diff(base, cand):
            rows = [dict(r, campaign=f"results/raw/{side}") for side, rs in (("base", base), ("cand", cand)) for r in rs]
            args = argparse.Namespace(baseline="campaign:base", candidate="campaign:cand", anchors=None,
                                      engine_under_test=None, min_n=2, spread_limit=50.0, threshold_pct=5.0)
            with patch.object(regression_diff, "load_csv", return_value=rows), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                rc = regression_diff.run_device(args)
            return rc, out.getvalue()
        good = rows_of([record(m, v) for m, v in ((10, 20.0), (11, 21.0))])
        crashed = [dict(r, run_flags="engine-exit-1") for r in good]
        rc, out = diff(good, crashed)
        self.assertEqual(rc, 1)
        self.assertRegex(out, r"(?m)^RUN-ENDED .*candidate: 2 of 2 runs ended badly \(engine-exit-1\)")
        rc, out = diff(good, good + crashed[:1])
        self.assertEqual(rc, 0)
        self.assertIn("[ended badly left out (engine-exit-1): baseline 0/2, candidate 1/3]", out)

    def test_the_jobs_anchor_counts_no_ended_run(self):
        self.assertEqual(dashboard_job.session_stats(self.rows[:3], "cold")[:2], (21.0, 2))
        self.assertEqual(dashboard_job.session_stats(self.rows[3:], "cold")[:2], (None, 0))

    def test_the_comparison_gives_no_number_and_the_reason(self):
        cells = [("llama.cpp-gpu", mid, "native-benchmark-1024x256") for mid in ("org/model", "org/all")]

        def pairs(records):
            for rec in records:
                rec["task"] = "native-benchmark-1024x256"
                rec["metrics"].update(promptTokenCount=1024, generatedTokenCount=256)
            return [(build_summary.device_row(f"{CAMPAIGN}/x.json", r, {}, campaign=CAMPAIGN), r) for r in records]
        rows = pairs(self.records[:5])
        # the run that timed out printed another count: it is out already, so the two good ones keep the cell's number
        rows[1][0]["gen_tokens"] = 7
        manifest = {"requested_cells": cells, "files": []}
        self.assertEqual(compare.refused_cells(cells, rows),
                         {cells[1]: "no number: every run ended badly (engine-exit-1, 2 runs)"})
        self.assertEqual(compare.unmeasured_cells(manifest, rows, set(cells)), [cells[1]])
        # one run of other counts still refuses the whole cell, as the counts say
        short = pairs([record(8, 20.0), record(9, 20.0)])
        short[1][1]["metrics"]["generatedTokenCount"] = 100
        short = [(build_summary.device_row(f"{CAMPAIGN}/x.json", r, {}, campaign=CAMPAIGN), r) for _, r in short]
        self.assertEqual(compare.refused_cells(cells[:1], short), {cells[0]: "no number: ran 1024x100 tokens, not 1024x256"})
        # a cache-build run beside an ended one: a run is left, so the cell is not refused, and it has no number
        left = pairs([record(6, 50.0, ["engine-exit-1"]), record(7, 20.0)])
        left[1][0]["first_ever"] = True
        self.assertEqual(compare.refused_cells(cells[:1], left), {})
        self.assertEqual(compare.unmeasured_cells({"requested_cells": cells[:1], "files": []}, left, set(cells)), cells[:1])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            compare.print_left_out({"llama.cpp-gpu org/model": arm_row(self.rows[:3])})
        self.assertEqual(out.getvalue(), "Left out: llama.cpp-gpu org/model: engine-timeout (1 of 3 runs)\n")

    def test_the_long_context_report_voids_an_ended_run_only(self):
        with tempfile.TemporaryDirectory(prefix="run-flags-ladder-") as tmp:
            folder = pathlib.Path(tmp, "app-path-android")
            folder.mkdir()
            for m, flags in enumerate((["engine-exit-1"], ["end-state-unavailable"], ["cpu-capped"], [])):
                (folder / f"{m}.json").write_text(json.dumps(record(m, 20.0, flags)))
            rows = longctx_ab_report.load(tmp, "short-chat", {"fixture-3": ["reviewed-out"]})
            self.assertEqual([(r["decode"], r["flags"]) for r in rows],
                             [(None, ["engine-exit-1"]), (20.0, ["end-state-unavailable"]), (20.0, ["◇cpu-capped"]),
                              (None, ["reviewed-out"])])
            (folder / "9.json").write_text(json.dumps(record(9, 20.0, ["engine-melted"])))
            with self.assertRaisesRegex(run_flags.UnknownFlag, "engine-melted"):
                longctx_ab_report.load(tmp, "short-chat")

    def test_the_session_check_holds_an_unknown_flag(self):
        check = session_check.Check.__new__(session_check.Check)
        check.path, check.findings = "/camp", []
        check.add = lambda rule, detail: check.findings.append((rule, detail))
        known = ("/camp/a.json", record(0, flags=["engine-timeout"]))
        self.assertEqual(check.known_flags([known, ("/camp/b.json", record(1, flags=["engine-melted"]))]), [known])
        self.assertEqual([rule for rule, _ in check.findings], ["unknown-flag"])
        self.assertRegex(check.findings[0][1], r"^b\.json: .*'engine-melted'")


if __name__ == "__main__":
    unittest.main()

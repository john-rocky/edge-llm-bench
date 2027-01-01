#!/usr/bin/env python3
"""Device-free checks of the run-ended-rule: scripts/run_flags.py and every reader that uses its table.

The runners' code is read for the flags it can write and for what it says elsewhere of a run's end (stop reasons, an
endurance session's or a record's status), so a new one without a line in the table fails here before a record carries
it. Fixtures live in temp dirs; results/ is neither read nor written.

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
import count_moves  # noqa: E402
import longctx_ab_report  # noqa: E402
import program_names  # noqa: E402
import regression_watch  # noqa: E402
import render_dashboard  # noqa: E402
import render_dashboard_html  # noqa: E402
import render_leaderboard  # noqa: E402
import run_flags  # noqa: E402
from render_leaderboard import arm_row  # noqa: E402
from test_widths import chat_widths  # noqa: E402

patch.object(render_leaderboard.public_files, "not_public", return_value="").start()      # the made-up records name files that no table has

ROOT = pathlib.Path(__file__).resolve().parents[1]
CAMPAIGN = "results/raw/2026-12-23-fixture-android"
# the files whose code writes a record's flags
RUNNERS = ["android/bench/endurance_cell.py", "android/bench/parsers.py", "android/bench/run_cell.py",
           "android/ddp/record.py", "scripts/executorch_mac.py",
           "scripts/import_litert_cli.py", "scripts/litertlm_npu_mac.py", "scripts/mlx_forced.py", "scripts/mlxlm_mac.py",
           "scripts/run_windows_matrix.py"]
# the files that name protocolFlags and only read it
READERS = ["android/bench/run_campaign.py", "scripts/beside_guard.py", "scripts/build_summary.py", "scripts/dashboard_post.py",
           "scripts/llama_release_check.py", "scripts/pair.py",
           "scripts/run_flags.py", "scripts/session_check.py", "scripts/ynnpack_onoff.py"]
# one flag of each line of the table that ends the run, and of each that tells something
ENDING = ["low-power-mode", "began-hot", "engine-exit-1", "engine-exit-None", "engine-exit--9", "engine-timeout", "timeout", "host-adb-failure",
          "run raised", "warm-up raised", "stop-error", "stop-cancelled", "stop-hang",
          "stop-max_length", "status-failed", "withdrawn", "cloud-week-incomplete",
          "endurance-crash", "benchmark-iteration-count-1-expected-2", "iteration-1-incomplete-metrics",
          "cpu-weight-cache-not-loaded", "invalid-decode", "model-benchmark-output-missing", "stats-line-count-2", "stats-line-unparsable",
          "stats-report-missing", "stats-report-incomplete", "stats-rate-mismatch",
          "counter-prompt_tps-not-positive-finite", "echo-mismatch", "prompt-token-count-mismatch",
          "no-cpu-part-for-this-phone",
          "decode-token-count-mismatch", "native-count-line-missing", "native-count-line-count-2",
          "prefill-turns-not-one", "prefill-calls-not-one", "prefill-not-one-forward", "decode-depth-mismatch", "warmup-mismatch",
          "generated-3-of-256", "real-long-prompt-not-prefilled", "output-budget-exceeded",
          "iteration-2-output-budget-exceeded", "context-budget-exceeded", "iteration-1-context-budget-exceeded",
          "allocation-witness-missing", "allocation-witness-mismatch", "cpu-threads-mismatch",
          "two-pass-launch-failed", "iteration-1-server-error", "iteration-2-server-answer-missing",
          "iteration-2-server-answer-incomplete", "iteration-2-prompt-cache-used", "iteration-1-prompt-truncated",
          "prompt-tokens-differ-between-passes", "reply-tokens-differ-between-passes", "pass-3-not-counted",
          "rest-between-passes-not-kept",
          "iteration-2-not-from-an-empty-cache", "iteration-1-empty-cache-witness-missing", "iteration-2-stats-line-count-0",
          "iteration-2-stats-rate-mismatch", "iteration-1-echo-mismatch", "drafter-did-not-run", "drafter-ran-unasked", "gpu-kernel-library-not-loaded",
          "opencl-fa-gmem-not-seen", "opencl-fa-gmem-unexpected"]
OFF_DEVICE = ["backend-not-registered", "gpu-preference-not-applied"]
OFF_TEXT = ["text-empty-or-degenerate", "reply-empty", "reply-broken", "reply-one-word", "reply-without-its-prompt", "reply-not-checked",
            "reply-does-not-fit-its-input", "reply-wrong-language"]
TOLD = ["text-off-task-screen", "text-repetition-loop", "reply-loop", "reply-off-task", "reply-repeats-itself", "reply-not-an-answer",
        "reply-in-other-words"]
TELLING = ["engine-part-of-another-build", "engine-part-of-another-build-b11469", "engine-part-not-said", "engine-part-unread", "battery-low-at-start-15", "sampled-at-temperature-0.7", "cpu-capped", "cpu-capped-at-start", "clock-not-back-at-start",
           "second-program-clock-34-percent-lower", "warm-start", "left-to-cool", "login-while-running", "start-temperature-unread", "end-state-unavailable", "prompt-clock-early",
           "reply-not-kept-whole", "reply-stopped-58-of-256", "reply-over-492-of-128", "reply-in-chinese", "reply-in-portuguese", "reply-fell-4", "reply-one-word-by-the-model", "reply-read-by-its-beginning", *TOLD]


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


def windows(minute, decode, conditions, **metrics):
    """One record of a Windows launch, or of one of its passes."""
    rec = record(minute, decode, runtime="litert-lm-gpu", engineVersion="v0.21.0",
                 device={"systemName": "Windows", "modelIdentifier": "FIXTURE-PC"})
    rec["conditions"].update(conditions)
    rec["metrics"].update(metrics)
    return rec


def rows_of(records):
    """The records as device-runs.csv rows, every value a string."""
    return [build_summary.as_csv_row(build_summary.device_row(f"{CAMPAIGN}/app-path-android/{r['id']}.json", r, {},
                                                              campaign=CAMPAIGN)) for r in records]


def written(node):
    """The strings an expression can hold: constants, f-strings (each value read as 1), both sides of a condition."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, ast.Subscript) and ast.unparse(node.value) == "COUNT_FLAGS":
        yield run_flags.COUNT_FLAGS[ast.literal_eval(node.slice)]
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


# what a runner's code says of a run's end outside its flags -> the values that say the run is good
ENDS_STATED = {"stop": {"stop", "length"}, "endurance": {"completed"}, "status": {"ok"}}


def ends_stated(path):
    """{(stop | endurance | status, word)} a runner's code can write: metrics.stopReason, an endurance session's status,
    a record's status. The text check's own PASS and FAIL are not a record's status."""
    text = (ROOT / path).read_text(encoding="utf-8")
    status = "endurance" if "ndurance" in path or path.endswith("MediaPipeRuntime.swift") else "status"
    found = set()
    if not path.endswith(".py"):
        text = re.sub(r'[=!]= "[^"]*"', "", text)
        for line in re.findall(r'stop_?[rR]eason"?\]? ?[=:](.*)', text):
            found |= {("stop", word) for word in re.findall(r'"([\w-]+)"', line)}
        for cases in re.findall(r"enum StopReason.*?\{(.*?)\}", text, re.S):
            found |= {("stop", word) for word in re.findall(r"case (\w+)", cases)}
        return found | {(status, word) for word in re.findall(r'(?:session_status = |status: |"status", )"([\w-]+)"', text)}
    nodes = list(ast.walk(ast.parse(text)))
    tables = {node.targets[0].id: node.value.values for node in nodes if isinstance(node, ast.Assign)
              and isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Dict)}
    for node in nodes:
        pairs = []
        if isinstance(node, ast.Dict):
            pairs = [(ast.unparse(key), value) for key, value in zip(node.keys, node.values) if key]
        elif isinstance(node, ast.keyword):
            pairs = [(repr(node.arg), node.value)]
        elif isinstance(node, ast.Assign):
            target = node.targets[0]
            pairs = [(ast.unparse(target.slice if isinstance(target, ast.Subscript) else target), node.value)]
        for key, value in pairs:
            kind = {"'stopReason'": "stop", "'status'": status}.get(key)
            if key == "status" and status == "endurance":  # the endurance driver's record takes it from this variable
                kind = status
            # a value looked up in a dict of the file can be any of that dict's
            of_table = isinstance(value, ast.Subscript) and tables.get(ast.unparse(value.value))
            for word in (word for v in (of_table or [value]) for word in written(v)) if kind else ():
                if word not in ("PASS", "FAIL"):
                    found.add((kind, word))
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

    def test_a_number_of_another_builds_library_stands_with_that_reason(self):
        def told(*flags):
            return run_flags.told_words([{"run_flags": f} for f in flags])
        foreign, silent = "engine-part-of-another-build", "engine-part-not-said"
        said = "llama.cpp loaded a CPU library from another build{} in {}, so this number does not show this version"
        self.assertEqual(told(foreign), said.format("", "this run"))
        self.assertEqual(told(f"cpu-capped,{foreign}-b11469"), said.format(" (b11469)", "this run"))
        self.assertEqual(told(f"{foreign}-b2", f"{foreign}-b1", foreign), said.format(" (b1, b2)", "these runs"))
        self.assertEqual(told("", f"{foreign}-b1", "", ""), said.format(" (b1)", "1 of 4 runs"))
        self.assertEqual(told(silent, ""), "nothing shows which CPU library llama.cpp loaded in 1 of 2 runs, so this number may not show this version")
        self.assertEqual(told(f"{foreign},reply-repeats-itself"), f"{said.format('', 'this run')}; the reply repeats itself")
        self.assertEqual(told(f"reply-repeats-itself,{silent}").split("; ")[0], told(silent))
        self.assertEqual([told(flags) for flags in ("", "engine-part-unread", "no-cpu-part-for-this-phone")], ["", "", ""])
        # every engine of a comparison with that reason: still no order, where a reply that repeats itself in all of them keeps it
        self.assertFalse({run_flags.reason_words(told(foreign))} < set(run_flags.SAID.values()))

    def test_an_unknown_flag_leaves_its_run_out_and_is_named(self):
        for flag in ("engine-melted", "cpu-capped-twice", "x-engine-exit-1"):
            with self.subTest(flag):
                self.assertEqual(run_flags.lookup(flag), (run_flags.UNKNOWN, run_flags.RUN_ENDED))
                self.assertFalse(run_flags.counts(flag))
                self.assertEqual(run_flags.left_out({"run_flags": f"cpu-capped,{flag}"}), [flag])
                self.assertEqual(run_flags.ended({"run_flags": flag}), [flag])
                self.assertEqual(run_flags.ended({"run_flags": flag}, run_flags.TEXT), [])
        self.assertEqual(run_flags.unknown([("a.json", ["timeout", "cpu-capped"]), ("b.json", [])]), [])
        self.assertEqual(run_flags.unknown([("a.json", ["timeout"]), ("b.json", ["x", "cpu-capped"]), ("c.json", ["x"]),
                                            ("d.json", ["y"])]),
                         [f"run flag '{flag}' is not in TABLE of scripts/run_flags.py, so no number counts its run: say "
                          f"there whether it ends the run ({where})" for flag, where in (("x", "b.json and 1 more"), ("y", "d.json"))])

    def test_only_a_wait_for_a_set_temperature_is_left_to_cool(self):
        """A record of each kind that a phone's runner writes. Every one says how warm the phone was; startTemperature stands only where a limit was set."""
        read = {"batteryTemperatureInitialC": 27.5, "batteryTemperatureFinalC": 34.0, "clockWait": {"waitedSeconds": 45.0, "limitSeconds": 1200, "timedOut": False},
                "restBeforeLaunch": {"seconds": 120, "from": "own"}, "engineCommand": "./litert_lm_main --backend=cpu --num_iterations=2 --sleep_between_iterations=120"}
        gate = lambda waited, warm, start=28.4: {"gateC": 28.5, "startC": start, "waitedSeconds": waited, "warmStart": warm}  # noqa: E731
        for says, conditions, want in (
                ("how warm it was at the start and at the end, a wait for the clock and a rest", read, False),
                ("the trial of 23 December 2026: it waited 15 seconds", {**read, "startTemperature": gate(15.2, False)}, True),
                ("the same, and the phone was cool enough at once", {**read, "startTemperature": gate(0.3, False)}, True),
                ("the wait ran out", {**read, "startTemperature": gate(1200.4, True, 31.0)}, True),
                ("a limit, but no second left to wait, and the phone was over it", {**read, "startTemperature": gate(0.0, True, 31.0)}, False),
                ("two launches, the second one waited", {**read, "startTemperature": {**gate(90.0, True, 31.0), "launches": [gate(0.0, True, 31.0), gate(90.0, False)]}}, True),
                ("two launches, neither did", {**read, "startTemperature": {**gate(0.0, True, 31.0), "launches": [gate(0.0, True, 31.0)] * 2}}, False),
                ("no limit was set", {**read, "startTemperature": None}, False), ("a temperature in its place", {**read, "startTemperature": 28.4}, False),
                ("a reading without a limit", {**read, "startTemperature": {"startC": 28.4}}, False)):
            with self.subTest(says):
                self.assertEqual("left-to-cool" in run_flags.flags_of(record(conditions=conditions)), want)

    def test_count_flags_from_the_table(self):
        with patch.object(run_flags, "COUNT_FLAGS", ("wrong-prompt", "wrong-reply")):
            flags = flags_written("scripts/mlx_forced.py")
            self.assertTrue(set(run_flags.COUNT_FLAGS) <= flags.keys(), flags)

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
                        self.assertNotEqual(run_flags.lookup(name)[0], run_flags.UNKNOWN)
        # nothing in the table that no runner writes, but the names flags_of gives to a record's other fields
        every = {flag for flags in by_file.values() for flag in flags} | {"run raised"}
        # and those scripts/stored_reply.py reads off the stored reply
        every |= {f for f in OFF_TEXT + TELLING if f.startswith("reply-")}
        for pattern, *_ in run_flags.TABLE:
            if not pattern.startswith(("stop-", "status-", "endurance-", "reply-fell-", "drafter-", run_flags.PROMPT_CLOCK_EARLY, run_flags.LOGIN, run_flags.COOLED, run_flags.BEGAN_HOT, "low-power-mode", run_flags.BATTERY_LOW, run_flags.SAMPLED, run_flags.WITHDRAWN, run_flags.INCOMPLETE)):
                self.assertTrue([flag for flag in every if re.fullmatch(pattern, flag)], f"no runner writes {pattern}")

    def test_every_file_that_names_the_flags_is_known_here(self):
        naming = [str(path.relative_to(ROOT)) for folder in ("android/bench", "android/ddp", "scripts")
                  for path in sorted((ROOT / folder).glob("*.py"))
                  if "test" not in path.name and "protocolFlags" in path.read_text(encoding="utf-8")]
        self.assertEqual(sorted(naming), sorted(RUNNERS + READERS))

    def test_every_end_a_runner_states_is_in_the_table(self):
        folders = ("android/bench", "android/ddp", "android/native", "apple/YardstickCLI/Sources", "ios/BenchmarkApp/Sources")
        paths = [str(path.relative_to(ROOT)) for folder in folders for path in sorted((ROOT / folder).rglob("*"))
                 if path.suffix in (".py", ".swift", ".cc") and "test" not in path.name]
        paths += [f"scripts/{path.name}" for path in sorted((ROOT / "scripts").glob("*_mac.py")) if "test" not in path.name]
        by_file = {path: ends_stated(path) for path in paths}
        # the writers known today are read, each for what it states
        for path, some in (("android/bench/parsers.py", {("stop", "max_length")}),
                           ("android/bench/endurance_cell.py", {("stop", "error"), ("endurance", "hang")}),
                           ("android/native/litert_lm_endurance_main.cc", {("stop", "hang"), ("endurance", "empty-output")}),
                           ("ios/BenchmarkApp/Sources/Runtimes/LLMRuntime.swift", {("stop", "cancelled")}),
                           ("ios/BenchmarkApp/Sources/Runtimes/MediaPipeRuntime.swift", {("stop", "hang"), ("endurance", "crash")}),
                           ("ios/BenchmarkApp/Sources/Benchmark/EnduranceSession.swift", {("stop", "error")}),
                           ("scripts/ortgenai_mac.py", {("stop", "max_length"), ("status", "failed")})):
            self.assertLessEqual(some, by_file[path], path)
        stated = {end: path for path, ends in by_file.items() for end in ends}
        for (kind, word), path in stated.items():
            with self.subTest(f"{path}: {kind} {word}"):
                flags = run_flags.flags_of({"stop": {"metrics": {"stopReason": word}}, "status": {"status": word},
                                            "endurance": {"endurance": {"status": word}}}[kind])
                self.assertEqual(flags, [] if word in ENDS_STATED[kind] else [f"{kind}-{word}"])
                self.assertEqual(run_flags.unknown([(path, flags)]), [])
        # and the table names none that no runner states
        for pattern, *_ in run_flags.TABLE:
            if pattern.startswith(("stop-", "status-", "endurance-")):
                for word in re.fullmatch(r"\w+-\(?([^)]*)\)?", pattern)[1].split("|"):
                    self.assertIn((pattern.partition("-")[0], word), stated)

    def test_what_a_record_says_without_a_flag(self):
        for rec, want in (
                ({}, []), ({"status": "ok"}, []), ({"conditions": None, "metrics": None}, []),
                ({"conditions": {"exitCode": 0}}, []),
                ({"conditions": {"exitCode": 134}}, ["engine-exit-134"]),
                ({"conditions": {"exitCode": 1, "protocolFlags": ["engine-exit-1"]}}, ["engine-exit-1"]),
                ({"conditions": {"exitCode": 0, "launches": [{"exitCode": 0}, {"exitCode": 9}]}}, ["engine-exit-9"]),
                ({"task": "vl-describe-catcouch-gen64", "metrics": {"exitCode": 13}}, ["engine-exit-13"]),
                ({"task": "vl-describe-catcouch-gen64", "metrics": {"exitCode": 0}}, []),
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
                # a login on the PC while the launch ran; none, a log that was not read and no log at all say nothing
                ({"conditions": {"sshConnections": {"accepted": 1, "atSeconds": [8.2]}}}, ["login-while-running"]),
                ({"conditions": {"sshConnections": {"accepted": 0, "atSeconds": []}}}, []),
                ({"conditions": {"sshConnections": {"accepted": None, "reason": "the log was not read"}}}, []),
                ({"conditions": {"launches": [{"sshConnections": {"accepted": 0}}, {"sshConnections": {"accepted": 2}}]}},
                 ["login-while-running"]),
                ({"task": "short-chat", "metrics": {"promptTokenCount": 20, "generatedTokenCount": 100}}, []),
                ({"conditions": {"protocolFlags": ["run raised: ValueError: a, b: c"]}}, ["run raised"])):
            with self.subTest(rec):
                self.assertEqual(run_flags.flags_of(rec), want)
        # what the table does not know comes out as a flag it does not know, also through the summary's column
        for rec, name in (({"conditions": {"protocolFlags": ["engine-melted"]}}, "engine-melted"),
                          ({"status": "failed", "conditions": {"protocolFlags": ["engine-melted"]}}, "engine-melted"),
                          ({"metrics": {"stopReason": "melted"}}, "stop-melted"),
                          ({"status": "partial"}, "status-partial"),
                          ({"conditions": {"protocolFlags": "cpu-capped"}}, "protocolFlags-not-a-list"),
                          ({"conditions": {"protocolFlags": [""]}}, "empty-flag"),
                          ({"conditions": {"protocolFlags": [",cpu-capped"]}}, ";cpu-capped")):
            with self.subTest(rec):
                self.assertEqual(run_flags.flags_of(rec), [name])
                self.assertEqual(run_flags.left_out({"run_flags": ",".join(run_flags.flags_of(rec))}), [name])


class Pool(unittest.TestCase):
    def test_the_names_a_record_holds_change_no_number(self):
        named = [("Example App", 80.0), ("mds_stores", 45.0), ("Some Tool", 30.0)]
        held = program_names.shares(named)
        self.assertEqual(held, ["another app:80%", "mds_stores:45%", "another app:30%"])
        top = ["ExampleSync 0.5", "MsMpEng 0.2"]
        kept = json.loads(program_names.windows_json(json.dumps({"topProcesses": top})))["topProcesses"]
        self.assertEqual(kept, ["another app 0.5", "MsMpEng 0.2"])

        def rows(names, processes):
            host = {"cpuBusyPercent": 6.0, "topProcesses": processes}
            return rows_of([record(0, 20.0, busyOthers=names, hostBefore=host, hostAfter=host), record(1, 22.0, busyOthers=names)])

        self.assertEqual(rows(held, kept), rows([f"{n}:{p:.0f}%" for n, p in named], top))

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
                                 (21.0, 2, 1, run_flags.said(flag)))

    @staticmethod
    def with_logins(*launches):
        """The summary's rows of launches on the PC: (reply tok/s, the logins during it, more flags of the runner)."""
        return [build_summary.as_csv_row(build_summary.device_row(f"{CAMPAIGN}/one.jsonl", windows(
            n, speed, {"countedPass": 5, "iterationIndex": i, "launchID": f"launch-{n}", "protocolFlags": list(flags),
                       "sshConnections": {"accepted": accepted, "atSeconds": [3.0] * accepted}}, coldRun=i == 1), {}, campaign=CAMPAIGN))
                for n, (speed, accepted, *flags) in enumerate(launches) for i in range(1, 6)]

    def test_a_launch_with_a_login_counts_and_the_number_says_so(self):
        """Work beside a launch takes it out of no number; how much there was decides on the order, as for any other program."""
        note = render_leaderboard.login_note
        quiet, a = (render_leaderboard.cell_row(self.with_logins((20.0, 0), second, (24.0, 0))) for second in ((23.0, 0), (90.0, 1)))
        self.assertEqual((quiet["warm"], quiet["warm_n"], quiet["login_launches"], note(quiet)), (23.0, 3, (0, 3), ""))
        self.assertEqual((a["warm"], a["warm_n"], a["cold_n"], a["login_launches"], a["run_ended_n"]), (24.0, 3, 3, (1, 3), 0))
        self.assertEqual(note(a), "somebody logged into the PC during 1 of these 3 launches")
        self.assertEqual(note(render_leaderboard.cell_row(self.with_logins((20.0, 1)))), "somebody logged into the PC during this launch")
        # one that failed stays out, with a login or without
        self.assertEqual([render_leaderboard.cell_row(self.with_logins((20.0, 1), (23.0, 0), (90.0, 1, "timeout")))[k] for k in ("warm", "login_launches", "run_ended_flags")],
                         [21.5, (1, 2), "timeout"])

    def test_the_start_of_the_clock_limit_comes_from_the_log_where_the_record_lacks_it(self):
        """Records from before early December name the lowest limit of a launch and not the one it started under; the runner wrote both into the launch's log.
        A launch that started free counts, however far its own work let the limit fall."""
        policies = "CPUPOLICY policy0 1704000 0 1 2 3\nCPUPOLICY policy4 2367000 4 5 6 7\nCPUPOLICY policy8 2914000 8\n"
        free, lowered, late = (f"CPUMAX {x}\n" for x in ("1704000 2367000 2914000", "1704000 1894000 2914000", "1704000 1184000 2914000"))
        freq = {name: {"min": low, "hw": hw, "cpus": cpus} for name, low, hw, cpus in (("policy0", 1704, 1704, "0-3"), ("policy4", 1184, 2367, "4-7"), ("policy8", 2914, 2914, "8"))}
        with tempfile.TemporaryDirectory() as tmp:
            def start(log, freq=freq, name="one.log", **conditions):
                if log is not None:
                    pathlib.Path(tmp, name).write_text(log, encoding="utf-8")
                build_summary._log_cpu_starts.cache_clear()
                record = {"provenance": {"rawLog": name}, "conditions": {"cpuMaxFreqMHz": freq, **conditions}}
                before = json.dumps(record)
                got = build_summary.cpu_cap_start_drop_of(record, os.path.join(tmp, "one.json"))
                self.assertEqual(json.dumps(record), before)        # the record stays as it is
                return got
            self.assertEqual([start(policies + first + "VmRSS: 9 kB\n" + late + "===ENGINE_OUTPUT===\n") for first in (free, lowered)], ["0.0", "20.0"])
            # the cores the engine ran on decide, as for the lowest limit; what the engine itself prints is no reading
            self.assertEqual(start(policies + lowered + "===ENGINE_OUTPUT===\n", cpusAllowedList="0-3"), "0.0")
            self.assertEqual(start(policies + "===ENGINE_OUTPUT===\n" + lowered), "")
            # a llama-bench run has two launches in one log, and the lower start counts
            two = [f"===LAUNCH {n}/2 x===\n{policies}{first}===ENGINE_OUTPUT===\n" for n, first in ((1, free), (2, lowered))]
            self.assertEqual([start("".join(x)) for x in (two, two[::-1])], ["20.0", "20.0"])
            # a start on record is not read again, and without a log nothing is known
            known = {name: {**v, "start": v["hw"]} for name, v in freq.items()}
            self.assertEqual([start(policies + lowered, known), start(None, name="none.log"), start(None, {})], ["0.0", "", ""])

    def test_a_cell_whose_launches_all_had_a_login_keeps_its_order(self):
        """The number stands with the words beside it, and a login alone takes no order away."""
        note, cell = "somebody logged into the PC during each of these launches", render_leaderboard.cell_row
        rows = self.with_logins((20.0, 1), (23.0, 2), (24.0, 1))
        a = cell(rows)
        self.assertEqual((arm_row(rows)["warm"], a["warm"], a["warm_n"], a["login_launches"]), (23.0, 23.0, 3, (3, 3)))
        self.assertEqual(render_leaderboard.left_out_note(a), f" ⚠ {note}")
        self.assertEqual(render_dashboard.cache_mark(a), f"⚠ {note}")
        self.assertEqual(render_dashboard.cache_mark({**a, "cache_launches": True}), f"⚠ {render_leaderboard.CACHE_NOTE}, no order ⚠ {note}")
        other = cell(self.with_logins((40.0, 0), (41.0, 0), (42.0, 0)))
        quiet = cell(self.with_logins((20.0, 0), (23.0, 0), (24.0, 0)))
        for metric in ("decode_tps", "prefill_tps", "ttft_ms"):
            asked = [("windows", "short-chat", ("litert-lm-cpu", x), ("llama.cpp", other), metric) for x in (a, quiet)]
            self.assertEqual(*(render_leaderboard.order(*pair) for pair in asked))
            self.assertEqual(*(render_leaderboard.not_ranked(*pair) for pair in asked))
        # one that built the cache stays out where another did not
        self.assertEqual(cell([dict(r, first_ever="True" if r["decode_tps"] == "90.0" else "") for r in
                               self.with_logins((90.0, 0), (20.0, 1), (24.0, 1))])["warm"], 22.0)
        self.assertIsNone(cell(self.with_logins((20.0, 1, "timeout"), (23.0, 1, "timeout")))["warm"])

    def test_the_cores_of_other_programs_beside_a_launch(self):
        def host(before, after, processors=16):
            return {**({} if before is None else {"hostBefore": {"quietGate": "quiet", "cpuBusyPercent": before, "processorTimePercent": 1}}),
                    **({} if after is None else {"hostAfter": {"cpuBusyPercent": after}}),
                    "hostCpu": {"busyPercent": {**{f"0,{i}": 50.0 for i in range(processors)}, "_Total": 50.0}} if processors else
                               {"reason": "Processor Information not read: x"}}
        for conditions, want in ((host(1.2, 6.9), "1.104"), (host(10.0, 0), "1.6"), (host(3.1, 0.4), "0.496"), (host(0, 0), "0.0"), (host(12.5, 1, 8), "1.0"),
                                 # not on record is not zero
                                 ({}, ""), (host(None, 6.9), ""), (host(9.0, None), ""), (host(9.0, 9.0, 0), ""),
                                 ({"launches": [host(1.0, 2.0), host(5.0, 1.0)]}, "0.8"),
                                 ({"launches": [host(1.0, 2.0), host(5.0, None)]}, ""),
                                 # a phone's launches carry no such read
                                 ({"launches": [{"exitCode": 0}]}, "")):
            with self.subTest(conditions):
                got = rows_of([windows(0, 20.0, conditions), record(1)])
                self.assertEqual([r["beside_cores"] for r in got], [want, ""])
                self.assertEqual(got[0]["run_flags"], "reply-not-kept-whole")     # the fixture keeps no reply; the cores are no flag

    def test_what_ran_beside_the_counted_passes_decides_and_not_the_look_before(self):
        def look(minute, *busy):
            return {"timestamp": f"2026-12-20T15:{minute:02d}:00Z", "metrics": {"decodeTokensPerSecond": 20.0}, "device": {"modelIdentifier": "Mac16,9"},
                    "conditions": {"busyOthers": list(busy)}}
        columns = ("campaign", "file", "launch", "first_timestamp", "last_timestamp", "counted_passes", "counted_seconds", "covered_seconds", "mean_cores", "peak_cores")
        mine = "2026-12-20-x-mac", "a.jsonl"
        with tempfile.TemporaryDirectory() as tmp:
            for n, (cores, before, seconds, covered, gives) in enumerate((("0.23", ["x:133%"], 6, 6, 0.23), ("2.02", ["x:89%"], 6, 3, 2.02), ("0.00", ["x:133%"], 3, 3, 0), ("0.00", [], 6, 6, 0),
                                                                          ("0.23", ["x:133%"], 1, 3, 0.23),
                                                                          # the seconds that the log misses were not quiet for that: the look stands for them, or the log's own average
                                                                          ("0.00", ["x:134%"], 40, 20, 0.67), ("0.00", ["x:134%"], 40, 30, 0.34), ("1.50", ["x:134%"], 40, 20, 1.5), ("0.30", [], 40, 20, 0.3),
                                                                          # too little of the log: the look says it
                                                                          ("0.23", ["x:133%"], 7, 3, None), ("0.00", ["x:134%"], 40, 19, None), ("0.23", ["x:133%"], 2, 2, None))):
                path = pathlib.Path(tmp, f"{n}.tsv")
                line = *mine, "2", "2026-12-20T15:10:00Z", "2026-12-20T15:12:00Z", "3", str(seconds), str(covered), cores, "2.50"
                path.write_text("\n".join("\t".join(x) for x in (columns, line)) + "\n", encoding="utf-8")
                with patch.object(build_summary, "BESIDE_COUNTED", str(path)):
                    # every pass of the launch, its first one too; the launches before and after it, another file and another folder have the look
                    for (folder, file), minute, its in ((mine, 10, True), (mine, 11, True), (mine, 12, True), (mine, 9, False), (mine, 13, False),
                                                        ((mine[0], "b.jsonl"), 11, False), (("2026-12-20-y-mac", mine[1]), 11, False)):
                        row = build_summary.device_row(f"results/raw/{folder}/{file}", look(minute, *before), {}, campaign=f"results/raw/{folder}")
                        self.assertEqual((row["beside_cores"], row["beside_read"]), (gives, "counted passes") if gives is not None and its
                                         else (build_summary.beside_cores_of(look(minute, *before)), "before the start"), (n, folder, file, minute))
                    self.assertEqual([build_summary.device_row("results/raw/x/a.jsonl", {**look(1), "conditions": {}}, {}, campaign="x")[k] for k in ("beside_cores", "beside_read")], [None, ""])
        self.assertEqual(build_summary._beside_counted(os.path.join(tmp, "none.tsv")), {})        # a small tree without the table
        with open(build_summary.BESIDE_COUNTED, encoding="utf-8", newline="") as fh:       # the file itself
            header, *lines = csv.reader(fh, delimiter="\t")
        self.assertEqual(tuple(header), columns)      # and so no name of a program
        self.assertEqual(lines, sorted(lines, key=lambda x: (x[0], x[1], x[3])))
        for x in (dict(zip(header, x)) for x in lines):
            self.assertRegex(x["campaign"] + "/" + x["file"], r"^[\w.-]+/[\w.-]+\.jsonl?$")
            self.assertTrue(x["first_timestamp"] <= x["last_timestamp"] and int(x["counted_passes"]) >= 1, x)
            self.assertTrue(float(x["covered_seconds"]) <= max(3, float(x["counted_seconds"])) and 0 <= float(x["mean_cores"]) <= float(x["peak_cores"]), x)
            # its names are those of the stored records, so that no launch keeps its look because a name does not match
            path = os.path.join(build_summary.ROOT, "results", "raw", x["campaign"], x["file"])
            self.assertTrue(os.path.exists(path), path)
            self.assertEqual(build_summary.beside_of(path, {"timestamp": x["first_timestamp"]}), (float(x["mean_cores"]), "counted passes"), x)
        self.assertGreater(len(lines), 700)

    def test_a_mac_set_without_the_lines_of_its_log_is_named(self):
        """2026-12-24: the first set of runs that night was put into the tables without its lines, and the orders were gone without a word."""
        def row(folder, read, platform="mac"):
            return {"campaign": f"results/raw/{folder}", "platform": platform, "beside_read": read}
        passes, look = build_summary.BESIDE_PASSES, build_summary.BESIDE_LOOK
        rows = [row("2026-12-24-a-mac", passes)] * 3 + [row("2026-12-24-b-mac", passes)] + [row("2026-12-24-b-mac", look), row("2026-12-24-b-mac", "")] \
            + [row("2026-12-23-c-mac", look), row("2026-12-24-d-ios", "", "ios")]
        self.assertEqual(build_summary.beside_unread(rows), {"2026-12-24-b-mac": (2, 3)})

    def test_the_whole_machine_stands_beside_the_list_of_programs(self):
        """It is a number of its own: what an order asks was counted on the list."""
        def its(host):
            d = {"timestamp": "2026-12-24T15:10:00Z", "metrics": {"decodeTokensPerSecond": 20.0}, "device": {"systemName": "macOS"}, "conditions": {"busyOthers": ["x:90%"], "hostLoad": host}}
            row = build_summary.device_row("results/raw/c-mac/a.jsonl", d, {}, campaign="results/raw/c-mac")
            return tuple(row[k] for k in ("beside_cores", "beside_read", "beside_host_cores"))
        before, launch, one = {"beforeLaunch": {"busyCores": 11.0}}, {"launch": {"othersCores": 10.0}}, {"pass": {"othersCores": 12.0}}
        for host, cores in (({**before, **launch, **one}, 12.0), ({**before, **launch}, 10.0), (before, None), (None, None), ([], None), ({"pass": None}, None), ({"pass": {}}, None)):
            self.assertEqual(its(host), (0.9, "before the start", cores), host)

    def test_the_gpu_of_others_is_a_number_of_the_row_and_the_largest_one_counts(self):
        def row(i, host):
            made = record(i, 20.0 + i)
            made["conditions"].update({} if host is None else {"hostGpu": host})
            return made
        one, launch = {"othersGpuSeconds": 1.0, "othersGpuPercent": 60.0}, {"othersGpuSeconds": 2.0, "othersGpuPercent": 5.0}
        hosts = {"pass": one, "launch": launch}, {"launch": launch}, {"beforeLaunch": {"deviceUtilizationPercent": 99}}, None
        with_it, without = rows_of([row(i, h) for i, h in enumerate(hosts)]), rows_of([row(i, None) for i in range(4)])
        self.assertEqual([r["beside_gpu_pct"] for r in with_it], ["60.0", "5.0", "", ""])
        self.assertEqual({**arm_row(without), "beside_gpu": 60.0}, arm_row(with_it))       # no other number moves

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

    def test_a_fallen_reply_stays_in_its_number_and_gives_no_order(self):
        def arm(name, speeds, fell=()):
            return name, arm_row(rows_of([record(i, v, ["reply-fell-5"] if i in fell else [], runtime=name) for i, v in enumerate(speeds)]))
        whole, fallen = arm("llama.cpp-gpu", [20.0, 20.1, 19.9]), arm("llama.cpp-gpu", [1.0, 20.1, 0.9], (0, 2))
        other = arm("llama.cpp-gpu", [40.0, 40.1, 39.9])
        self.assertEqual((fallen[1]["cold_median"], fallen[1]["n"], fallen[1]["reply_fell_n"], whole[1]["reply_fell_n"]), (1.0, 3, 2, 0))
        # the mark is the one reason more, whatever else keeps two numbers from having an order, and any reason is enough
        for metric in ("decode_tps", "prefill_tps"):
            for turn in (1, -1):
                blocked, marked = (render_leaderboard._blocked("android", "short-chat", *pair[::turn], metric) for pair in ((whole, other), (fallen, other)))
                self.assertEqual(set(marked) - set(blocked), {"the reply fell in 2 of 3 runs of one side"})
                self.assertIsNone(render_leaderboard.order("android", "short-chat", *(fallen, other)[::turn], metric))
        self.assertEqual(render_dashboard.pass_mark({"reply_fell_n": 2, "n": 3}), "◇ reply fell (2 of 3 runs)")

    def test_a_pooled_row_always_says_how_many_replies_fell(self):
        # _blocked reads the key arm_row writes: if a merge loses it, no pair gets an order by an oversight, it breaks here
        name, row = "llama.cpp-gpu", arm_row(rows_of([record(i, 20.0) for i in range(3)]))
        self.assertEqual(row["reply_fell_n"], 0)
        lost = {key: value for key, value in row.items() if key != "reply_fell_n"}
        for pair in (((name, lost), (name, row)), ((name, row), (name, lost))):
            with self.assertRaises(KeyError):
                render_leaderboard.order("android", "short-chat", *pair)

    def test_the_prompt_clock_of_the_app_before_and_after_its_fix(self):
        def app_run(at="2026-12-05T22:27:05Z", system="iOS", runtime="llama.cpp", **over):
            return record(0, 20.0, runtime=runtime, timestamp=at, device={"systemName": system, "modelIdentifier": "FIXTURE"},
                          metrics={"decodeTokensPerSecond": 20.0, "promptTokensPerSecond": 5000.0, "firstTokenLatencyMS": 40,
                                   "coldRun": False, "harnessStamp": "r4"}, **over)
        before, after = rows_of([app_run(), app_run("2026-12-05T22:27:06Z")])
        self.assertEqual((before["run_flags"], after["run_flags"]),       # the fixture keeps no reply
                         ("prompt-clock-early,reply-not-kept-whole", "reply-not-kept-whole"))
        # the run counts and its prompt rate does not; both rates stay in the summary as they were recorded
        self.assertEqual((before["prefill_tps"], before["decode_tps"]), ("5000.0", "20.0"))
        a, b = arm_row([before]), arm_row([after])
        self.assertEqual((a["prefill"], a["warm"], a["ttft"], a["n"], a["prompt_clock_early_n"]), (None, 20.0, 40.0, 1, 1))
        self.assertEqual((b["prefill"], b["warm"], b["ttft"], b["n"], b["prompt_clock_early_n"]), (5000.0, 20.0, 40.0, 1, 0))
        # a series is compared within one harness stamp, so never across the fix
        self.assertEqual(regression_watch.harness_of([before]), "r4+prompt-clock-early")
        self.assertEqual(regression_watch.harness_of([after]), "r4")
        # only this engine on Metal, and only where the app generates an answer
        for run, early in ((app_run(system="macOS", task="long-context-1024-gen256"), True), (app_run(system="Android"), False),
                           (app_run(system="Windows"), False), (app_run(runtime="llama.cpp-cpu"), False),
                           (app_run(runtime="mlx-swift"), False), (app_run(task="native-benchmark-1024x256"), False),
                           (app_run(at=None), False)):
            with self.subTest(run):
                self.assertEqual(run_flags.PROMPT_CLOCK_EARLY in run_flags.flags_of(run), early)

    def test_a_crash_gives_its_own_reason_before_the_empty_reply_it_leaves(self):
        crashed = record(1, None, ["engine-exit-1"])
        crashed["conditions"]["textCheck"] = {"status": "FAIL", "flags": ["text-empty-or-degenerate"]}
        a = arm_row(rows_of([crashed]))
        self.assertEqual((a["run_ended_n"], a["text_fail_n"], a["text_checked_n"]), (1, 0, 0))

    def test_a_summary_without_the_column_reads_as_before(self):
        rows = rows_of([record(0, 20.0), record(1, 22.0, ["cpu-capped"])])
        old = [{k: v for k, v in r.items() if k != "run_flags"} for r in rows]
        self.assertEqual(arm_row(old), arm_row(rows))

    def test_a_weekly_import_excludes_only_the_named_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp, "app-path-android")
            folder.mkdir()
            missing = {"record": "app-path-android/1.json", "reason": "missing raw log"}
            (folder.parent / "SESSION.json").write_text(json.dumps({"cloud_week": {"rows_without_number": [missing]}}))
            screens, rows = {}, []
            for n, speed in enumerate((20.0, 90.0, 22.0)):
                path = str(folder / f"{n}.json")
                rec = record(n, speed)
                row = build_summary.device_row(path, rec, screens, campaign=CAMPAIGN, raw_dirs=[tmp])
                rows.append(build_summary.as_csv_row(row))
                self.assertEqual(bool(build_summary.why_no_number(path, rec)), n == 1)
        self.assertEqual(run_flags.left_out(rows[1]), [run_flags.INCOMPLETE])
        self.assertEqual(rows[1]["decode_tps"], "")
        a = arm_row(rows)
        self.assertEqual((a["cold_median"], a["cold_n"]), (21.0, 2))

    def test_an_unknown_flag_costs_its_own_run_in_the_summary_and_the_pool(self):
        with tempfile.TemporaryDirectory(prefix="run-flags-") as tmp:
            folder = pathlib.Path(tmp, CAMPAIGN, "app-path-android")
            folder.mkdir(parents=True)
            out = pathlib.Path(tmp, "summary")
            out.mkdir()
            (folder / "good.json").write_text(json.dumps(record(0, 20.0, ["cpu-capped", "timeout"])))
            (folder / "melted.json").write_text(json.dumps(record(1, 90.0, ["engine-melted"])))
            (folder / "clean.json").write_text(json.dumps(record(2, 20.0)))
            with (patch.object(build_summary, "ROOT", tmp), patch.object(build_summary, "OUT", str(out)),
                  contextlib.redirect_stdout(io.StringIO()) as said):
                path, n = build_summary.build_device()
            with open(path, newline="") as fh:
                rows = list(csv.DictReader(fh))
        self.assertEqual((n, [r["run_flags"] for r in rows]), (3, [
            "cpu-capped,timeout,reply-not-kept-whole", "engine-melted,reply-not-kept-whole", "reply-not-kept-whole"]))
        self.assertRegex(said.getvalue(), r"^WARN run flag 'engine-melted' is not in TABLE .*/melted\.json\)\n$")
        a = arm_row(rows)
        self.assertEqual((a["cold_median"], a["cold_n"], a["run_ended_flags"]), (20.0, 1, "engine-melted, timeout"))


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

    @chat_widths()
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
        self.assertIn("| 21.0 ✕ left out: engine-timeout (1 of 3 runs) |", md)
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
        self.assertEqual(render_leaderboard.left_out_note(arm_row(self.rows[:3])),
                         " ✕ left out: engine-timeout (1 of 3 runs)")
        self.assertEqual(render_leaderboard.left_out_note(arm_row(self.rows[:1])), "")
        source = (ROOT / "scripts/render_leaderboard.py").read_text(encoding="utf-8")
        self.assertEqual(source.count("{left_out_note(a)} |"), 2)  # both tables' last column

    def test_the_regression_watch_reads_no_value_and_the_reason(self):
        a = arm_row(self.rows[3:5])
        status = regression_watch.headline_status(a, a["cold_median"])
        self.assertEqual(status, "run-ended:engine-exit-1 (2 of 2 runs)")
        self.assertTrue(status.startswith(regression_watch.NO_NUMBER))
        self.assertEqual(regression_watch.headline_status(arm_row(self.rows[:3]), 21.0), "measured")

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

    def test_another_builds_library_is_in_no_comparison(self):
        """The run counts, so each reader that holds one number against another has to leave it out itself."""
        for flag in ("engine-part-of-another-build-b7", "engine-part-of-another-build", "engine-part-not-said"):
            with self.subTest(flag):
                task = "long-context-2048-gen256"
                rows = [build_summary.device_row(f"{CAMPAIGN}/{n}.json", dict(record(n, 20.0 * n, [flag] if n == 2 else []), task=task), {},
                                                 campaign=CAMPAIGN) for n in (1, 2)]
                rows = [{k: "" if v is None else str(v) for k, v in r.items()} for r in rows]       # as the summary's file has them
                self.assertEqual([arm_row([r])["n"] for r in rows], [1, 1])
                # how far one version alone moves: such a number would widen the limit for every later change
                self.assertEqual([(side := count_moves.side([r])["decode"]) and side["median"] for r in rows], [20.0, None])
                self.assertEqual({k: count_moves.side(rows)[k] for k in ("prefill", "decode")}, {"prefill": None, "decode": None})
                with tempfile.TemporaryDirectory(prefix="run-flags-part-") as tmp:
                    folder = pathlib.Path(tmp, "app-path-android")
                    folder.mkdir()
                    (folder / "1.json").write_text(json.dumps(record(1, 20.0, [flag], decodedText="AI on the phone itself.")))
                    self.assertEqual([(r["decode"], r["flags"]) for r in longctx_ab_report.load(tmp, "short-chat")], [(None, [flag])])

    def test_the_long_context_report_voids_an_ended_run_only(self):
        with tempfile.TemporaryDirectory(prefix="run-flags-ladder-") as tmp:
            folder = pathlib.Path(tmp, "app-path-android")
            folder.mkdir()
            for m, flags in enumerate((["engine-exit-1"], ["end-state-unavailable"], ["cpu-capped"], [])):
                (folder / f"{m}.json").write_text(json.dumps(record(m, 20.0, flags, decodedText="AI on the phone itself.")))
            rows = longctx_ab_report.load(tmp, "short-chat", {"fixture-3": ["reviewed-out"]})
            self.assertEqual([(r["decode"], r["flags"]) for r in rows],
                             [(None, ["engine-exit-1"]), (20.0, ["end-state-unavailable"]), (20.0, ["◇cpu-capped"]),
                              (None, ["reviewed-out"])])
            (folder / "4.json").write_text(json.dumps(record(4, 20.0, ["engine-melted"], decodedText="AI on the phone itself.")))
            unknown = longctx_ab_report.load(tmp, "short-chat")[-1]
            self.assertEqual((unknown["decode"], unknown["flags"]), (None, ["engine-melted"]))


if __name__ == "__main__":
    unittest.main()

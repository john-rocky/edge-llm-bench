#!/usr/bin/env python3
"""Device-free checks of the same-state-rule (methodology/fairness-rules.md; CI: leaderboard-check): what an engine
had done before the counted pass, from the summary row to the mark on the leaderboard, the dashboards and compare.py.

  python3 scripts/test_same_state.py
"""
import collections
import csv
import datetime
import functools
import itertools
import json
import math
import contextlib
import io
import os
import pathlib
import random
import re
import subprocess
import sys
import tempfile
import unittest
import warnings
from fractions import Fraction
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "android" / "bench"))
import bench_common  # noqa: E402
import build_summary  # noqa: E402
import compare_screen  # noqa: E402
import new_records  # noqa: E402
import parsers  # noqa: E402
import render_dashboard  # noqa: E402
import render_dashboard_html  # noqa: E402
import prompt_clock  # noqa: E402
import pair_orders  # noqa: E402
import published_devices  # noqa: E402
import public_files  # noqa: E402
import render_leaderboard as board  # noqa: E402
import row_colours  # noqa: E402
import run_flags  # noqa: E402
from test_widths import chat_widths  # noqa: E402

# files models/file-bits.json has read: every group at 4 bits, the same for llama.cpp, a 4-bit body with a 6-bit embedding,
# every group at 8; and one it has not
FOUR = {"model_id": "litert-community/Qwen3-1.7B", "model_file": "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"}
PURE = {"model_id": "mlboydaisuke/edge-llm-bench-files", "model_file": "Qwen3-1.7B-Q4_0-pure.gguf"}
Q4_0 = {"model_id": "unsloth/Qwen3-1.7B-GGUF", "model_file": "Qwen3-1.7B-Q4_0.gguf"}
EIGHT = {"model_id": "unsloth/Qwen3-1.7B-GGUF/Q8_0", "model_file": "Qwen3-1.7B-Q8_0.gguf"}
NOT_PUBLIC = public_files.not_public      # the made-up records name files that no table has: setUpModule calls them public, one test asks the table
UNREAD = {"model_id": "org/m", "model_file": "m-4bit.gguf"}
# LiteRT-LM is not faster with a longer context length, and nobody has measured what one costs: a table for the checks
NOT_FASTER = [{"engine": "litert-lm", "platforms": ["mac"], "metrics": list(board.SPEEDS), "times": [0.01, 1], "how": "", "says": ""}]
NATIVE, SHORT, LONG = "native-benchmark-1024x256", "short-chat", "long-context-1024-gen256"
board.fastest_forms.TABLE = "none"      # the records here are made up, and the repository's own tables say nothing of them
SET_LINE, board.set_line = board.set_line, lambda plat, where, metric, task="", device="": board.APART
FIRST, START_UP, FULL, NEW = board.FIRST_PASS, board.START_UP_RUN, board.FULL_PASS, board.NEW_ENGINE


def row(plat, runtime, task, cold, decode=20.0, minute=0, **extra):
    """One device-runs.csv row as csv.DictReader returns it."""
    return {**dict.fromkeys(build_summary.DEVICE_FIELDS, ""), "campaign": f"results/raw/2026-12-23-fixture-{plat}",
            "platform": plat, "timestamp": f"2026-12-23T01:{minute:02d}:00Z", "runtime": runtime, "task": task,
            "engine_version": "v1", "model_id": f"org/{runtime}", "model_disk_mb": "600", "decode_tps": str(decode), "prefill_tps": "100.0",
            "prompt_tokens": "1024", "gen_tokens": "256", "first_step_ms": "20" if runtime.startswith("litert-lm") else "",
            "cold_run": str(cold), "thermal_initial": "nominal" if plat == "ios" else "", "device": f"FIXTURE-{plat.upper()}", "os_version": "16", "context_tokens": "2048",
            # llama-bench in the two-launch form: the reply after the prompt (methodology/android.md)
            "harness_stamp": "cli+llama-bench-d1024" if runtime.startswith("llama.cpp") else "cli", **extra}


def cell(plat, arm, values, task=SHORT, cold=None, metric="decode_tps", minutes=range(9), day=None, **extra):
    """(arm, arm_row result) of one run per value, first passes on a phone unless told otherwise."""
    cold, extra = plat == "android" if cold is None else cold, {**FOUR, **extra}
    if day:
        return arm, board.arm_row([row(plat, arm, task, cold, minute=i, **{metric: str(v), "timestamp": f"{day}T01:{i:02d}:00Z"}, **extra)
                                   for i, v in zip(minutes, values)])
    return arm, board.arm_row([row(plat, arm, task, cold, minute=i, **{metric: str(v)}, **extra) if metric != "decode_tps"
                               else row(plat, arm, task, cold, v, i, **extra) for i, v in zip(minutes, values)])


def setUpModule():
    unittest.addModuleCleanup(patch.stopall)
    patch.object(public_files, "not_public", return_value="").start()


class SameState(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        # most made-up rows name no record: their replies count as read, and as answers
        read = board._reply_starts.__wrapped__
        starts = patch.object(board, "_reply_starts", functools.cache(lambda records: read(records) if any(s for s, _ in records) else {"answer"}))
        starts.start()
        self.addCleanup(starts.stop)

    def test_mlx_pair_reaches_its_own_table_with_the_helper_name(self):
        target, helper = "mlx-community/Qwen3.5-4B-4bit", "mlx-community/Qwen3.5-4B-MTP-4bit"
        draft = {"repo": helper, "guessedTokens": 9, "acceptedTokens": 3, "tokensPerRound": 2.0}
        runs = {"on": {"conditions": {"speculativeDecoding": True, "drafter": draft}},
                "off": {"conditions": {"speculativeDecoding": False}}}
        for half, record in runs.items():
            record["runtime"] = f"mlx-swift-drafter-{half}"
        rows = [row("mac", record["runtime"], SHORT, False, speed, model_id=target, source="fixture", source_record=half)
                for (half, record), speed in zip(runs.items(), (82, 41))]
        plain = row("mac", "mlx-swift", SHORT, False, 50, model_id=target)
        with patch.object(board, "load", side_effect=lambda name: [plain, *rows] if name == "device-runs.csv" else []), \
                patch.object(board, "_raw_file", return_value=runs):
            main, pairs = board.generate().split("## With and without a helper model")
        self.assertIn("50.0", main)
        self.assertNotRegex(main, r"82\.0|41\.0")
        self.assertIn("| 41.0 | 82.0 | 2.00 | 33 % | 2.0 | 256 / 256 | — |", pairs)
        self.assertIn(f"| `{target}` + `{helper}` | 2026-12-23 |", pairs)
        self.assertEqual(board.ranks("mac", SHORT, dict(enumerate(
            cell("mac", r["runtime"], [float(r["decode_tps"])] * 3) for r in [plain, *rows]))), {})

    def test_state_of_a_row(self):
        for plat, runtime, task, cold, want in (
                ("android", "litert-lm-cpu", SHORT, True, FIRST), ("android", "litert-lm-gpu", NATIVE, True, FIRST),
                ("android", "litert-lm-gpu", NATIVE, False, FULL), ("android", "litert-lm-npu", SHORT, True, START_UP),
                ("android", "llama.cpp", SHORT, True, START_UP), ("android", "llama.cpp-npu", NATIVE, False, FULL),
                ("android", "executorch-xnnpack", NATIVE, True, FIRST),
                ("android", "onnxruntime-genai-cpu", NATIVE, True, FIRST),
                ("android", "onnxruntime-genai-cpu", NATIVE, False, FULL),
                ("windows", "llama.cpp-cuda", SHORT, True, START_UP), ("windows", "litert-lm-gpu-igpu", SHORT, True, FIRST),
                ("mac", "litert-lm", NATIVE, False, NEW), ("mac", "litert-lm", SHORT, False, FULL),
                ("ios", "litert-lm", NATIVE, False, NEW), ("ios", "llama.cpp", NATIVE, False, FULL),
                ("mac", "executorch-mlx", SHORT, False, FULL), ("mac", "litert-lm-gpu", NATIVE, True, FIRST),
                ("linux", "llama.cpp", NATIVE, True, FIRST), ("linux", "litert-lm", NATIVE, False, FULL),
                # not read: no state is made up
                ("mac", "core-ai", SHORT, True, ""), ("android", "another-engine", SHORT, True, ""),
                ("", "llama.cpp", SHORT, True, "")):
            self.assertEqual(board.pass_state(row(plat, runtime, task, cold)), want, (plat, runtime, task, cold))
        self.assertEqual(board.pass_state({"platform": "android", "runtime": "llama.cpp", "cold_run": ""}), "")

    def test_forced_passes_on_one_engine_are_after_a_full_pass(self):
        # the Mac and iPhone programs since 23 December 2026: one engine for all forced passes of a launch, said by the stamp
        one = {"harness_stamp": "2026-07-30-protocol-r4" + prompt_clock.ONE_ENGINE}
        for plat, arm in (("mac", "litert-lm"), ("mac", "litert-lm-cpu"), ("mac", "litert-lm-npu"), ("ios", "litert-lm"), ("ios", "litert-lm-cpu")):
            self.assertEqual([board.pass_state(row(plat, arm, NATIVE, cold, **stamp)) for cold in (True, False) for stamp in (one, {})],
                             ["" if arm.endswith("npu") else FIRST] * 2 + [FULL, NEW], (plat, arm))
        # the word a record carries wins, whatever the row would be read as; another word is none
        for word in (FIRST, START_UP, FULL, NEW):
            for plat, arm, cold in (("mac", "litert-lm", False), ("ios", "core-ai", True), ("android", "llama.cpp", True)):
                self.assertEqual(board.pass_state(row(plat, arm, NATIVE, cold, pass_state=word)), word)
        self.assertEqual([board.pass_state(row("mac", "litert-lm", NATIVE, False, pass_state=w)) for w in ("", "warm")], [NEW, NEW])
        # so such a number has orders beside the other runtimes, and one of the older way has none
        for plat in ("mac", "ios"):
            app = "2026-07-30-protocol-r4"
            for metric in board.SPEEDS:
                new, old = (cell(plat, "litert-lm", [90, 91, 92], NATIVE, metric=metric, first_step_max_ms="5", first_step_ms="",
                                 harness_stamp=app + s, **{"ttft_ms": "60"} if metric != "ttft_ms" else {}) for s in (prompt_clock.ONE_ENGINE, ""))
                rival = cell(plat, "llama.cpp", [30, 31, 32], NATIVE, metric=metric, harness_stamp=app)
                self.assertEqual(board.order(plat, NATIVE, new, rival, metric), (1 if metric == "ttft_ms" else 0, board.SAME_BITS), (plat, metric))
                self.assertEqual(board.not_ranked(plat, NATIVE, new, rival, metric), [])
                self.assertIsNone(board.order(plat, NATIVE, old, rival, metric))
                self.assertIn(f"not timed in the same state ({NEW} / {FULL})", board.not_ranked(plat, NATIVE, old, rival, metric))

    def test_no_order_between_a_row_of_the_older_program_and_a_newer_one(self):
        """The table of 23 December 2026 in methodology/fairness-rules.md: LiteRT-LM's text tasks, llama.cpp's Gemma rows and MLX's
        forced benchmark."""
        gemma = {"model_id": "unsloth/gemma-4-E2B-it-GGUF"}
        for plat in ("mac", "ios"):
            for arm, other, task, files in (("litert-lm", "llama.cpp", SHORT, {}), ("litert-lm", "mlx-swift", LONG, {}),
                                            ("llama.cpp", "mlx-swift", NATIVE, gemma), ("llama.cpp", "mlx-swift", SHORT, gemma)):
                both = other == "mlx-swift" and task == NATIVE      # the other runtime ran it another way too
                def numbers(state):
                    step = {"harness_stamp": "2026-07-30-protocol-r4" + board.MLX_STEP} if both and state else {}
                    return (cell(plat, arm, [90, 91, 92], task, pass_state=state, **files),
                            cell(plat, other, [30, 31, 32], task, pass_state=state, **files, **step))
                (one, two), (new_one, new_two) = numbers(""), numbers(FULL)
                for x, y, ordered in ((one, two, True), (new_one, new_two, True), (one, new_two, False), (new_two, one, False)):
                    self.assertEqual(board.order(plat, task, x, y) is not None, ordered, (plat, arm, task, ordered))
                self.assertIn("one side was measured by the Mac and iPhone program of before 23 December 2026, which ran it another way",
                              board.not_ranked(plat, task, one, new_two))
                self.assertEqual(board.unlike_marks(plat, task, {"a": one, "b": new_two}),
                                 {"a": "≠ measured by the program of before 23 December 2026", "b": ""})
                # where the other runtime ran its rows as before, an older one of it stands beside a newer one
                self.assertEqual(board.order(plat, task, new_one, two) is None, both, (plat, arm, task))
        phone = [cell("android", arm, v, SHORT, pass_state=s) for arm, v, s in (("litert-lm-gpu", [90, 91, 92], ""), ("llama.cpp-gpu", [30, 31, 32], FIRST))]
        self.assertNotIn("23 December", " ".join(board.not_ranked("android", SHORT, *phone)))

    def check_prompt_pair(self, platform, extra, names):
        import dashboard_job
        import validate_cells

        runner = "iphone" if platform == "ios" else platform
        with tempfile.TemporaryDirectory() as temp:
            path = pathlib.Path(temp) / "both.cells"
            base = f"{platform} litert-lm org/m {NATIVE} runs=4 context-tokens=2048{extra}"
            path.write_text(f"{base}\n{base} native-prompt=text\n")
            self.assertEqual(validate_cells.validate_file(path)[0], [])
            cells = render_dashboard.load_cells(path)
            first, second = names(path, cells)
            self.assertNotEqual(first, second)
            self.assertNotIn("prompt-text", first)
            self.assertIn("prompt-text", second)
            runs = [[row(platform, c["arm"], NATIVE, False, speed + i, minute=2 * i + n, model_id="org/m",
                         model_file="m.litertlm", pass_state=FULL, harness_stamp="cli+litert-one-engine" + suffix)
                     for i in range(3)] for n, (c, speed, suffix) in enumerate(zip(cells, (30, 80), ("", "+text-prompt")))]
            for halves in ([0], [1], [1, 0]):
                some = [r for h in halves for r in runs[h]]
                with patch.object(dashboard_job, "sitting_rows", return_value=some):
                    want, have = dashboard_job.cells_measured(some[0]["campaign"], str(path), runner, some[0]["device"], numbers=True)
                self.assertEqual(len(want), 2)
                self.assertEqual({want[k]["line"] for k in want.keys() - have.keys()}, {1, 2} - {h + 1 for h in halves})
                with patch.object(render_dashboard, "read_rows", return_value=some):
                    out, _ = render_dashboard.build(path, str(path) + ".missing", 10, datetime.date(2026, 12, 23), raw_dirs=[temp])
                self.assertEqual([c["decode_tps"] for c in out], [31 if 0 in halves else None, 81 if 1 in halves else None])

    def test_native_prompt_records_and_status(self):
        import dashboard_job
        import dashboard_post
        import run_cell

        raw = dict(runtime="litert-lm-cpu", task=NATIVE, model={"id": "org/m"})
        described = dict(raw, conditions={"nativePrompt": "text"})
        stamped = dict(raw, metrics={"harnessStamp": "cli+text-prompt"})
        android = dict(raw, runtime="litert-lm-cpu-prompt-text")
        for record in (described, stamped, android):
            self.assertEqual(build_summary.record_arm(record), raw["runtime"])
            self.assertEqual(build_summary.cell_key_of(record), build_summary.cell_key_of(raw) + " native-prompt=text")
        markers = [os.path.basename(run_cell.litert_marker("m", r["runtime"], None)) for r in (raw, android)]
        for idx, mode in enumerate((None, "text")):
            cache = run_cell.prompt_model_path("m", mode) + "_1_2.xnnpack_cache"
            self.assertEqual(dashboard_job.cache_markers(cache, markers), [markers[idx]])
        csv_text = ("device,arm,model_id,task,artifact_file,status,native_prompt\n"
                    f"phone,litert-lm,org/m,{NATIVE},m,measured,\n"
                    f"phone,litert-lm,org/m,{NATIVE},m,missing,text\n")
        self.assertCountEqual(dashboard_post.cell_numbers(csv_text).values(), ["number", "missing"])

    def test_native_prompt_mac(self):
        import dashboard_job
        self.check_prompt_pair("mac", "", lambda path, cells: list(map(dashboard_job.mac_capture_name, cells)))

    def test_native_prompt_iphone(self):
        with patch.object(sys, "path", [str(ROOT / "ios/ddp"), *sys.path]):
            import run_ddp_ios_matrix as ios

            def names(path, cells):
                pair = [ios.IosCell(c["runtime"], c["model_id"], c["task"], c["opts"], ()) for c in cells]
                self.assertNotEqual(pair[0].name, pair[1].name)
                return [ios.run_ddp_ios_lm.console_name(c.model_id, c.task, c.runtime, c.app_args) for c in pair]
            self.check_prompt_pair("ios", "", names)

    def test_native_prompt_android(self):
        import run_campaign
        with patch.object(sys, "path", [str(ROOT / "android/ddp"), *sys.path]):
            import run_ddp

            def names(path, cells):
                stems = [stem for _, stem in run_ddp.capture_names(cells)]
                files = [str(path.parent / (s + "_2026-01-01T01-00-00_run1.json")) for s in stems]
                for file, cell in zip(files, cells):
                    pathlib.Path(file).write_text(json.dumps({"runtime": run_campaign.arm_of(cell)}))
                legacy = pathlib.Path(files[0].replace("_run1", "_run2"))
                legacy.write_text(json.dumps({"conditions": {"nativePrompt": "text"}}))
                self.assertNotEqual(*map(run_campaign.cell_id, cells))
                for cell, file in zip(cells, files):
                    self.assertEqual(run_campaign.cell_records(cell, str(path.parent)), [file])
                return stems
            self.check_prompt_pair("android", " backend=cpu file=m.litertlm", names)

    def test_native_prompt_linux(self):
        import run_linux_week as linux

        def names(path, cells):
            return [linux.capture_stem(rt, mid, task, native_prompt=o.get("native-prompt"))
                    for rt, mid, task, o in linux.read_cells(path)]
        self.check_prompt_pair("linux", " backend=cpu file=m.litertlm revision=" + "a" * 40, names)

    def test_native_prompt_windows(self):
        import run_windows_matrix as windows
        self.check_prompt_pair("windows", " backend=cpu regime=warm", lambda path, cells: [r.stem for r in windows.load_rows([path])])

    def test_native_text_prompt(self):
        import regression_watch
        import same_way

        for model, experts in (("org/Model-26B-A4B", True), ("org/Model-E4B", False)):
            def runs(text):
                return [row("mac", "litert-lm", NATIVE, False, 30 if text else 90, minute=i,
                            model_id=model, harness_stamp="cli+litert-one-engine" + ("+text-prompt" if text else ""),
                            pass_state=FULL, os_build="fixture", model_file=FOUR["model_file"]) for i in range(3)]
            before, after = runs(False), runs(True)
            for mixed in (before + after, after + before):
                self.assertEqual(board.program_rows(mixed), after)
                self.assertEqual(board.run_values(mixed, "warm")["decode_tps"], [30] * 3)
                number = board.arm_row(mixed)
                self.assertEqual((number["warm"], number["warm_n"]), (30, 3))
                self.assertEqual(number["stamps"], ["cli+litert-one-engine+text-prompt"])
            launches = board.launch_rows(before + after, before + after)
            for launch in launches:
                passes = launch.get(board.COUNTED_PASSES) or [launch]
                self.assertEqual(len({board.text_prompt(r) for r in passes}), 1)
            newer = [dict(r, campaign="new", timestamp="2026-12-24T01:00:00Z") for r in before]
            self.assertEqual(board.latest_session(after + newer)[0], after if experts else newer)
            old, new = map(regression_watch.point_of, (before, after))
            one, two = (("litert-lm", board.arm_row(side)) for side in (before, after))
            for metric in ("prefill_tps", "ttft_ms", "decode_tps", "mem_peak_mb"):
                self.assertTrue(same_way.changes(old, new, metric))      # another way of measuring, never a change of the version
                self.assertFalse(board.one_token_prompt(NATIVE, *two, metric))
                self.assertEqual(bool(board.one_token_prompt(NATIVE, *one, metric)), experts and metric in ("prefill_tps", "ttft_ms"))
            self.assertEqual(board.order("mac", NATIVE, one, two) is None, experts)
            for arm in ("litert-lm-cpu", "litert-lm-gpu", "litert-lm-npu", "litert-lm-gpu-igpu"):
                self.assertEqual(bool(board.one_token_prompt(NATIVE, arm, one[1], "prefill_tps")), experts)
                self.assertFalse(board.one_token_prompt(NATIVE, arm, two[1], "prefill_tps"))
                blocked = board._blocked("mac", NATIVE, (arm, one[1]), (arm, two[1]), "decode_tps")
                self.assertEqual(any("filled the prompt" in why for why in blocked), experts)
            rival = cell("mac", "mlx-swift", [30] * 3, NATIVE, pass_state=FULL, harness_stamp="cli+mlx-default-step", model_id=model)
            self.assertNotIn(board.ONE_TOKEN_PROMPT, board._blocked("mac", NATIVE, two, rival, "prefill_tps"))

    def test_only_a_repeated_token_lead_pays_for_the_easier_prompt(self):
        def side(arm, speed, text=False):
            way = "+mlx-default-step" if arm == "mlx-swift" else "+litert-one-engine"
            return cell("mac", arm, [speed] * 3, NATIVE, pass_state=FULL, prefill_tps=str(speed),
                        ttft_ms=str(1024000 / speed), first_step_ms="", first_step_max_ms="0.001",
                        harness_stamp="2026-07-30-protocol-r4" + way + ("+text-prompt" if text else ""))

        measured = {("FIXTURE-MAC", "GPU", "LiteRT-LM", number, NATIVE): 9 for number in board.widths.NUMBER.values()}
        fill, far, text = side("litert-lm", 110), side("litert-lm", 120), side("litert-lm", 110, True)
        rival = side("mlx-swift", 100)
        with patch.object(board.widths, "prompt_lines", return_value=measured):
            for metric in ("prefill_tps", "ttft_ms"):
                for other in (rival, side("litert-lm", 100, True)):
                    for a, b in ((fill, other), (other, fill)):
                        args = "mac", NATIVE, a, b, metric
                        self.assertIsNone(board.order(*args))
                        self.assertEqual(board.not_ranked(*args), [board.PROMPT_COST])
                        self.assertEqual(board.by_numbers(*args)[0], "open")
                        self.assertFalse(board.order_notes(*args))
                args = "mac", NATIVE, rival, far, metric
                self.assertEqual(board.order(*args)[0], 1)
                self.assertEqual(len([s for s in board.order_notes(*args) if "9 %" in s and "repeated token" in s]), 1)
                for a, b in ((text, rival), (fill, side("litert-lm", 100)), (side("mlx-swift", 121), fill)):
                    args = "mac", NATIVE, a, b, metric
                    self.assertEqual(board.order(*args)[0], 0)
                    self.assertNotIn("repeated token", " ".join(board.order_notes(*args)))
            self.assertEqual(board.order("mac", NATIVE, fill, rival, "decode_tps")[0], 0)
            self.assertFalse(board.prompt_allowance("mac", LONG, fill, rival, "prefill_tps"))
        with patch.object(board.widths, "prompt_lines", return_value={}):
            self.assertEqual(board.order("mac", NATIVE, fill, rival, "prefill_tps")[0], 0)

    def test_a_repeated_token_number_keeps_its_place_only_where_it_has_it_without_the_gain(self):
        """Two numbers level because of the repeated token are not called level, and a row keeps the colours that are the same with and without the gain."""
        def side(arm, speed, text=False):
            way = {"mlx-swift": "+mlx-default-step", "litert-lm": "+litert-one-engine"}.get(arm, "")
            return cell("mac", arm, [speed] * 3, NATIVE, pass_state=FULL, prefill_tps=str(speed), ttft_ms=str(1024000 / speed), first_step_ms="",
                        first_step_max_ms="0.001", harness_stamp="2026-07-30-protocol-r4" + way + ("+text-prompt" if text else ""))

        def gain(percent):
            lines = {("FIXTURE-MAC", "GPU", "LiteRT-LM", number, NATIVE): percent for number in board.widths.NUMBER.values()} if percent else {}
            return patch.object(board.widths, "prompt_lines", return_value=lines)

        def painted(metric, *sides):
            some = row_colours.row_marks("mac", NATIVE, dict(zip("abc", sides)), metric)
            letters = {"best": "g", "grey": "-"}
            return "".join(letters[some.marks[k]] if k in some.marks else "." for k in "abc"[:len(sides)]), some.why.get("a", "")

        rival, far = side("mlx-swift", 100), side("llama.cpp", 70)
        for metric in ("prefill_tps", "ttft_ms"):
            pair = "mac", NATIVE, side("litert-lm", 98), rival, metric
            with gain(0):
                self.assertTrue(board.about_the_same(*pair))
                self.assertEqual(painted(metric, *pair[2:4], far), ("gg.", ""))
            with gain(9):                                                   # level, and behind without the gain
                self.assertFalse(board.about_the_same(*pair))
                self.assertEqual((board.order(*pair), board.not_ranked(*pair), board.by_numbers(*pair)[0]), (None, [board.PROMPT_COST], "open"))
                self.assertEqual(painted(metric, *pair[2:4], far), ("-g.", board.PROMPT_COST))
                self.assertEqual(painted(metric, *pair[2:4]), ("-g", board.PROMPT_COST))     # level or behind: the other one is in front either way
                self.assertEqual(painted(metric, side("litert-lm", 98, True), rival, far), ("gg.", ""))
                self.assertEqual(painted(metric, side("litert-lm", 110), rival, far), ("g..", ""))      # ahead, and level without it: the other one's green is in doubt
                self.assertEqual(painted(metric, side("litert-lm", 110), rival), ("g.", ""))
                self.assertEqual(painted(metric, side("litert-lm", 130), rival, far), ("g..", ""))
                self.assertEqual(painted(metric, side("litert-lm", 60), rival, far), (".g.", ""))      # always outside the green width
                self.assertEqual(painted(metric, side("litert-lm", 78), rival, far), (".g.", ""))      # the gain cannot bring it within the width
                self.assertEqual(painted("decode_tps", side("litert-lm", 98), rival, far), ("gg.", ""))
            with gain(2):                                                   # level with and without the gain
                self.assertTrue(board.about_the_same(*pair))
                self.assertEqual(painted(metric, *pair[2:4], far), ("gg.", ""))
            fast, slow = side("mlx-swift", 150), side("llama.cpp", 100)
            with gain(9):                                                   # outside the green width at every reading
                self.assertEqual(painted(metric, side("litert-lm", 98), fast, slow), (".g.", ""))
            with gain(25):                                                  # the middle reading stays outside the green width
                self.assertEqual(painted(metric, side("litert-lm", 120), fast, slow), (".g.", ""))
            with gain(9):                                                   # no number of the row has a sure colour, and a speed below the digits of the table is a speed
                self.assertEqual(painted(metric, side("litert-lm", 100), side("litert-lm", 100)), ("--", board.PROMPT_COST))
                self.assertEqual(painted(metric, side("litert-lm", 0.004), side("mlx-swift", 0.001)), ("g.", ""))
            with gain(14):                                                  # the first file is always green, the second may be green
                two = side("litert-lm", 142), side("litert-lm", 128), side("mlx-swift", 120), side("llama.cpp", 80)
                marks = row_colours.row_marks("mac", NATIVE, dict(zip("abcd", two)), metric)
                self.assertEqual((marks.marks, marks.why), ({"a": "best", "b": "grey"}, {"b": board.PROMPT_COST}))
        with gain(9):                                                       # the other runtime's number that has no colour for it says why
            some = row_colours.row_marks("mac", NATIVE, dict(a=side("litert-lm", 110), b=rival, c=far), "prefill_tps")
            self.assertEqual((some.why, some.notes["b"]), ({}, [(row_colours.PROMPT_WORDS, row_colours.PROMPT_COLOUR)]))

    def test_a_colour_of_a_row_holds_for_every_gain_between_nothing_and_the_line(self):
        """Check green claims for independently varying readings, including at the exact width."""
        def colours(times, line):
            green = [t for t in times if t <= line * min(times)]
            return ["best" if t in green else None for t in times]

        def swept(fast, slow, line):
            """The colours that stay at every place that makes a difference: where a number in doubt is one line away from another one, and between two such places."""
            doubt, seen = [i for i, v in enumerate(fast) if v != slow[i]], [set() for _ in fast]
            known = [v for i, v in enumerate(fast) if i not in doubt]

            def away(some):
                return [v * f for v in some for f in (line, 1 / line)]

            def walk(left, times):
                if not left:
                    return [some.add(colour) for some, colour in zip(seen, colours(times, line))]
                i, *left = left
                near = away(known) + away(away(known)) + away([v for j in doubt if j != i for v in (fast[j], slow[j], times[j])])
                cuts = sorted({fast[i], slow[i], *(v for v in near if fast[i] < v < slow[i])})
                for v in cuts + [(a + b) / 2 for a, b in zip(cuts, cuts[1:])]:
                    walk(left, times[:i] + [v] + times[i + 1:])
            walk(doubt, list(fast))
            return {i: next(iter(some)) for i, some in enumerate(seen) if len(some) == 1}

        def sure(fast, slow, percent, metric="ttft_ms"):
            return row_colours._sure_colours(range(len(fast)), dict(enumerate(fast)), dict(enumerate(slow)), metric, percent)

        fast = [1000, 1048, 1101]
        slow = [1000, 1048 * Fraction("1.004"), 1101]
        self.assertEqual(sure(fast, slow, Fraction(5)), {0: "best", 2: None})
        metric = "ttft_ms"
        line = {i: cell("mac", arm, [v] * 3, NATIVE, metric=metric)
                for i, (arm, v) in enumerate(zip(("mlx-swift", "litert-lm", "llama.cpp"), fast))}
        gains = {("FIXTURE-MAC", "GPU", "LiteRT-LM", board.widths.NUMBER[metric], NATIVE): 0.4}
        for _, a in line.values():
            a["open"] = {metric: {"words": ["an untried file"]}}
        with patch.object(board.widths, "prompt_lines", return_value=gains):
            got = board.row_marks("mac", NATIVE, line, metric, estimate=dict(enumerate(fast)))
        self.assertEqual({k for k, notes in got.notes.items() if ("an untried file",) * 2 in notes}, {0, 2})
        self.assertEqual((got.marks, got.why), ({0: "best", 1: "grey"}, {1: board.PROMPT_COST}))
        dice = random.Random(26)
        for turn in range(1500):
            fast = [Fraction(dice.randint(80, 130)) for _ in range(dice.randint(2, 5))]
            doubt = dice.sample(range(len(fast)), 2 if turn % 10 == 0 else dice.randint(0, 1))
            slow = [v * (1 + Fraction(dice.randint(1, 25), 100)) if i in doubt else v for i, v in enumerate(fast)]
            percent = Fraction(dice.randint(0, 20))
            want = swept(fast, slow, 1 + percent / 100)
            self.assertEqual(sure(fast, slow, percent), want, (fast, slow, percent))
            self.assertEqual(sure([1 / v for v in fast], [1 / v for v in slow], percent, "prefill_tps"), want)

    def test_mlx_prompt_step_with_a_pass_state(self):
        reason = "one side read the prompt in a step that our program set, the usual rows read it in MLX's own steps"
        self.assertEqual(row_colours.note_words(reason), "different MLX prompt step")
        for plat in ("mac", "ios"):
            one = cell(plat, "litert-lm", [90, 91, 92], NATIVE, pass_state=FULL, harness_stamp="cli+litert-one-engine")
            two = cell(plat, "mlx-swift", [30, 31, 32], NATIVE, pass_state=FULL)
            for pair in ((one, two), (two, one)):
                self.assertIsNone(board.order(plat, NATIVE, *pair))
                self.assertIn(reason, board.not_ranked(plat, NATIVE, *pair))
            self.assertEqual(board.unlike_marks(plat, NATIVE, {"a": one, "b": two}),
                             {"a": "", "b": "≠ prompt step set by our program"})
            earlier = cell(plat, "mlx-swift", [30, 31, 32], NATIVE)
            self.assertIn("program of before 23 December", " ".join(board.not_ranked(plat, NATIVE, one, earlier)))

    def test_marks(self):
        full, again = cell("mac", "mlx-swift", [20, 21], NATIVE), cell("mac", "llama.cpp", [30, 31], NATIVE)
        new = cell("mac", "litert-lm", [40, 41], NATIVE)
        marks = lambda *line: list(board.unlike_marks("mac", NATIVE, dict(enumerate(line))).values())  # noqa: E731
        self.assertEqual(marks(full, again), ["", ""])
        self.assertEqual(marks(new), [""])
        self.assertEqual(marks(full, again, new), [f"≠ {FULL}", f"≠ {FULL}", f"≠ {NEW}"])
        self.assertEqual(board.pair_mark("mac", NATIVE, new, full), f" (≠ {NEW} / {FULL})")
        self.assertEqual(board.pair_mark("mac", NATIVE, full, again), "")
        # two unknown states are not known to be the same
        unknown = cell("android", "another-engine", [20, 21])
        self.assertEqual(board.unlike("android", SHORT, unknown, unknown)[0],
                         ("not timed in the same state", "state not recorded", "state not recorded"))

    def test_not_ranked_names_every_reason(self):
        ours = cell("android", "litert-lm-gpu", [20, 21, 22], NATIVE, cold=False)
        why = lambda other: board.not_ranked("android", NATIVE, ours, other)  # noqa: E731
        rival = lambda values=(30, 31, 32), cold=False, **extra: cell(  # noqa: E731
            "android", "llama.cpp-gpu", values, NATIVE, cold=cold, **extra)
        self.assertEqual(why(rival()), [])
        self.assertEqual(why(rival(cold=True)), [f"not timed in the same state ({FULL} / {START_UP})"])
        self.assertEqual(why(rival((30, 31))), ["one side has fewer than 3 counted passes"])
        # two sittings: only further apart than two sittings of one row were there, on this phone's GPU 13.8 %, and than 10 %
        s26, other = dict(device="SM-S942Q"), dict(day="2026-11-02", campaign="another")
        here = {cold: cell("android", "litert-lm-gpu", [20, 21, 22], NATIVE, cold=cold, **s26) for cold in (True, False)}
        near = "measured in different sessions and no more than 13.8 % apart"
        unknown = "measured in different sessions, and how far two of them differ here by themselves is not known"
        # a table with first passes of this phone and task, and no later ones
        counted = {("SM-S942Q", "GPU", NATIVE, "first"): {"pairs": 20, "programs": 9, "decode_tps": 13.8, "largest": {"decode_tps": 13.8}, "wide": {"decode_tps": 13.8}}}
        for v, cold, extra, want in ((23.9, True, other, None), (23.8, True, other, near), (23, True, {}, None), (23.9, False, other, unknown)):
            there = cell("android", "onnxruntime-genai-gpu", (23, v, 25), NATIVE, cold=cold, **extra, **s26)
            with patch.object(board, "_sittings_differ", lambda: counted):
                self.assertEqual(board.not_ranked("android", NATIVE, here[cold], there), [want] if want else [])
                self.assertEqual(board.order("android", NATIVE, here[cold], there), None if want else (1, board.SAME_BITS))
        iphone = [cell("ios", arm, v, NATIVE, device="iPhone19,2", **x) for arm, v, x in (
            ("mlx-swift", (20, 21, 22), {}), ("llama.cpp", (22.5, 23, 23.5), other), ("llama.cpp", (23, 23.2, 24), other))]
        # The two leads straddle the 10 % minimum. A larger measured difference rules both out.
        for difference, want in ((2.0, [None, (1, board.SAME_BITS)]), (10.8, [None, None])):
            measured = {("iPhone19,2", "GPU", NATIVE, "counted"): {"decode_tps": difference}}
            with self.subTest(difference=difference), patch.object(board, "_sittings_differ", return_value=measured):
                self.assertEqual([board.order("ios", NATIVE, iphone[0], x) for x in iphone[1:]], want)
        # and nothing where the difference between two sittings is not known
        here = cell("android", "litert-lm-gpu", [20, 21, 22], NATIVE, cold=False)
        far = cell("android", "llama.cpp-gpu", (90, 91, 92), NATIVE, cold=False, **other)
        self.assertEqual(board.not_ranked("android", NATIVE, here, far), [unknown])
        self.assertIsNone(board.order("android", NATIVE, here, far))
        # another place of compute
        elsewhere = cell("android", "onnxruntime-genai-cpu", [30, 31, 32], NATIVE, cold=False)
        self.assertEqual(why(elsewhere), ["not computed at the same place (GPU / CPU)"])
        self.assertIsNone(board.order("android", NATIVE, here, elsewhere))
        # other work: a reply of 492 tokens is not one of 128; 20 prompt tokens and 19 are the same prompt
        work = lambda n, m: cell("mac", "mlx-swift", [30, 31, 32], prompt_tokens=str(n), gen_tokens=str(m))  # noqa: E731
        self.assertEqual(board.not_ranked("mac", SHORT, work(19, 128), work(20, 127)), [])
        self.assertEqual([len(board.unlike("mac", SHORT, work(19, 128), work(19, n))) for n in (126, 127, 128, 129, 130)], [1, 0, 0, 0, 1])
        self.assertEqual(board.not_ranked("mac", SHORT, work(19, 128), work(19, 492)),
                         ["the reply had not the same number of tokens (reply of 128 tokens / reply of 492 tokens)"])
        # the same question with more around it: a part of the span (test_the_same_question_with_more_around_it), and here nobody leads
        self.assertEqual(board.not_ranked("mac", SHORT, work(21, 128), work(63, 128)), [])
        self.assertIsNone(board.order("mac", SHORT, work(19, 128), work(19, 492)))
        # the 1K text has had two wordings, 1,338 and 1,355 tokens long; a record of the first one names none
         # two tokens or 1 %, whichever is more; an order between unlike counts names both
        for n, m, alike in ((20, 22, True), (20, 23, False), (1123, 1124, True), (1300, 1313, True), (1300, 1314, False), (1300, 1430, False)):
            for left, right in ((n, m), (m, n)):
                pair = [cell("mac", arm, [v, v, v], prompt_tokens=str(t), gen_tokens="128") for arm, v, t in (("mlx-swift", 30, left), ("llama.cpp", 60, right))]
                self.assertEqual(any("the prompt had not" in w for w, _, _ in board.unlike("mac", SHORT, *pair)), not alike, (left, right))
                self.assertEqual(any("the prompt had not" in w for w in board.not_ranked("mac", SHORT, *pair)), abs(left - right) >= board.FRAME_TOKENS, (left, right))
                words = board.order_words("mac", SHORT, *pair, names=("A", "B"))         # one of two sentences, never both
                self.assertEqual([words.count(f"; A's prompt had {left} tokens, B's {right}"), words.count(f"A read {left:,} prompt tokens and B read {right:,}")],
                                 [alike, not alike and abs(left - right) < board.FRAME_TOKENS], (left, right))
        self.assertNotIn("prompt had", board.order_words("mac", SHORT, *(cell("mac", a, [v] * 3, prompt_tokens="21", gen_tokens="128") for a, v in (("mlx-swift", 30), ("llama.cpp", 60)))))
        # the 1K text has had two wordings, 1,338 and 1,355 tokens long; a record of the first one names none
        text = lambda version, n: cell("mac", "mlx-swift", [30, 31, 32], LONG, prompt_version=version, prompt_tokens=str(n), gen_tokens="256")  # noqa: E731
        new = "noref-2026-10-19"
        self.assertEqual(board.unlike("mac", LONG, text("", 1338), text(new, 1355)),
                         [("the prompt had not the same number of tokens", "prompt of 1338 tokens", "prompt of 1355 tokens"),
                          ("not the same wording of the text", "the text's first wording", "the text's wording of 2026-10-19")])
        self.assertEqual(board.not_ranked("mac", LONG, text("", 1338), text(new, 1355)), [])      # two versions of one text: part of the span
        self.assertEqual(board.not_ranked("mac", LONG, text("", 1338), text("another text", 1338)),
                         ["not the same wording of the text (the text's first wording / the text's another text)"])
        self.assertIsNone(board.order("mac", LONG, text("", 1338), cell("mac", "llama.cpp", [60, 61, 62], LONG, prompt_version=new)))
        self.assertEqual([board.unlike("mac", LONG, text(v, 1355), text(v, 1355)) for v in ("", new)], [[], []])
        both = board.arm_row([row("mac", "mlx-swift", LONG, False, 30 + i, i, prompt_version=v, prompt_tokens="1355", **FOUR) for i, v in enumerate(("", new, new))])
        self.assertEqual(board.unlike("mac", LONG, ("mlx-swift", both), text(new, 1355))[0][:2],
                         ("not the same wording of the text", "the text's first wording and wording of 2026-10-19"))
        # another context length, or none on record; MLX and llama-bench take what the work needs
        at = lambda plat, arm, n, task=LONG, v=30: cell(plat, arm, [v] * 3, task, cold=(plat, task) == ("android", SHORT), context_tokens=n)  # noqa: E731
        differs, silent = "not the same context length", "the context length was not recorded"
        two = "context of 2,048 tokens", "context of 4,096 tokens"
        for plat, task, one, other_, want in (
                ("mac", LONG, ("litert-lm", "672"), ("onnxruntime-genai-webgpu", "2048"), []),
                ("mac", LONG, ("litert-lm", ""), ("onnxruntime-genai-webgpu", ""), [(silent, *["context length not recorded"] * 2)]),
                ("mac", LONG, ("litert-lm", "2048"), ("onnxruntime-genai-webgpu", ""), [(silent, two[0], "context length not recorded")]),
                # Core AI's cache grows on the GPU, whatever was asked for
                ("mac", LONG, ("core-ai", "672"), ("onnxruntime-genai-webgpu", "2048"), []), ("ios", SHORT, ("core-ai", ""), ("litert-lm", "672"), []),
                ("mac", LONG, ("core-ai-ane", "2048"), ("litert-lm-npu", "4096"), []),
                ("mac", LONG, ("mlx-swift", "2554"), ("llama.cpp", "2048"), []), ("mac", LONG, ("llama.cpp", "672"), ("mlx-swift", "2048"), []),
                ("android", NATIVE, ("litert-lm-gpu", "2048"), ("llama.cpp-gpu", ""), []),
                ("android", SHORT, ("litert-lm-gpu", "2048"), ("llama.cpp-gpu", "4096"), []),
                ("mac", NATIVE, ("litert-lm", "2048"), ("llama.cpp", "4096"), []),
                # llama.cpp makes its context a multiple of 256: asked for 672 it holds 768
                ("mac", SHORT, ("litert-lm", "672"), ("llama.cpp", "672"), []),
                ("ios", SHORT, ("core-ai", "768"), ("llama.cpp-cpu", "672"), []), ("mac", SHORT, ("litert-lm", "672"), ("core-ai", "672"), []),
                ("android", SHORT, ("litert-lm-gpu", "2048"), ("llama.cpp-gpu", "2048"), [])):
            found = board.unlike(plat, task, at(plat, *one, task), at(plat, *other_, task))
            self.assertEqual([u for u in found if u[0] in (differs, silent)], want)
        # two lengths on record are part of the span: the side with the shorter one may owe as much to it as the lengths differ, the other one nothing
        onnx, stands = lambda n, v: at("mac", "onnxruntime-genai-webgpu", n, v=v), lambda who: (who, board.SAME_BITS)  # noqa: E731
        known = patch.object(board, "_reserved_lines", lambda: NOT_FASTER)
        known.start()
        self.addCleanup(known.stop)
        for left, right, want in ((("1024", 30), ("2048", 32), stands(1)), (("1024", 30), ("2048", 15.5), None), (("1024", 30), ("2048", 14), stands(0)),
                                   (("2048", 30), ("1024", 28), stands(0)), (("2048", 30), ("1024", 58), None), (("2048", 30), ("1024", 64), stands(1))):
            pair = at("mac", "litert-lm", left[0], v=left[1]), onnx(*right)
            self.assertEqual(board.order("mac", LONG, *pair), want, (left, right))
            self.assertEqual([w.split(" (")[0] for w in board.not_ranked("mac", LONG, *pair)], [] if want else [differs], (left, right))
            says = board.order_notes("mac", LONG, *pair, "decode_tps", ("A", "B"))
            self.assertEqual(says, [f"{'AB'[want[0]]} reserved the " + ("longer context (2,048 against 1,024 tokens) and is ahead all the same" if (left, right)[want[0]][0] == "2048" else
                                                                        "shorter context (1,024 against 2,048 tokens): the lead is larger than that can be worth")] if want else [])
        # a CPU pays a little more than the lengths differ
        cpu = [at("mac", arm, n, v=30) for arm, n in (("litert-lm-cpu", "1024"), ("onnxruntime-genai-cpu", "2048"))]
        self.assertEqual([round(board._reserve_effect("mac", LONG, *two, "decode_tps"), 3) for two in (cpu, cpu[::-1])], [2.8, 1])
        known.stop()
        # an engine that is as fast at any length did the same work at the length of the other one, whoever is ahead
        for left, right in ((30, 32), (32, 30)):
            pair = at("mac", "litert-lm", "2048", v=left), at("mac", "llama.cpp", "4096", v=right)
            self.assertEqual(board.order("mac", LONG, *pair), stands(int(right > left)))
            self.assertEqual(board.order_notes("mac", LONG, *pair, "decode_tps"), ["compared at a context of 2,048 tokens: llama.cpp is as fast whatever length it reserves"])
            self.assertIn("compared at a context of 2,048 tokens", board.order_words("mac", LONG, *pair))
        for arm, n in (("litert-lm", "2048"), ("core-ai", "672"), ("core-ai", "")):
            self.assertEqual(board.order("mac", LONG, at("mac", arm, n), at("mac", "onnxruntime-genai-webgpu", "2048", v=60)), (1, board.SAME_BITS), (arm, n))
        # the length that a file was made for belongs to the file, an ExecuTorch file's as an NPU file's: no reason against an order,
        # and one that says nothing about the runtimes, whichever length the other side has
        for plat, arm in (("mac", "executorch-mlx"), ("ios", "executorch-xnnpack")):
            for n, beside in (("672", "llama.cpp"), ("2048", "llama.cpp"), ("", "llama.cpp"), ("2554", "onnxruntime-genai")):
                pair = [cell(plat, a, [v] * 3, SHORT, context_tokens=m) for a, m, v in (
                    (arm, "2048", 30), (beside + ("-cpu" if plat == "ios" else "-webgpu" if beside != "llama.cpp" else ""), n, 60))]
                if plat == "ios":
                    pair = [(a, dict(x, launches=["a", "d"] if i else ["b", "c"], start_heat=["nominal"])) for i, (a, x) in enumerate(pair)]
                self.assertEqual([w for w, *_ in board.unlike(plat, SHORT, *pair) if "context" in w], [])
                asked = pair[0], (pair[1][0], dict(pair[1][1], open={"decode_tps": {"times": 1.1, "words": ["x"], "llama_file": True}}))
                self.assertEqual(board.order(plat, SHORT, *asked), (1, board.AS_PUBLISHED), (plat, n))
                self.assertIn("a model file made for one context length", board.not_ranked(plat, SHORT, *asked)[0])
        # the length of an NPU file too
        npu = at("mac", "litert-lm-npu", "4096"), cell("mac", "core-ai-ane", [60, 61, 62], LONG, cold=False)
        self.assertEqual(board.unlike("mac", LONG, *npu), [])
        self.assertEqual(board.order("mac", LONG, *npu), (1, board.AS_PUBLISHED))
        self.assertEqual(board.not_ranked("mac", LONG, *npu), ["a model file made for one context length (context of 4,096 tokens / context of 2,048 tokens)"])
        # the prompt has one clock for every runtime (test_prompt_clock.py); the app's first token is not a program's
        for metric, a, b, want in (
                ("prefill_tps", "litert-lm", "mlx-swift", []),
                ("prefill_tps", "llama.cpp", "mlx-swift", []), ("prefill_tps", "litert-lm", "litert-lm-gpu", []),
                ("ttft_ms", "litert-lm", "mlx-swift", [])):
            x, y = (cell("mac", arm, v, LONG, metric=metric, harness_stamp="2026-07-30-protocol-r4") for arm, v in (
                (a, (200, 201, 202)), (b, (100, 101, 102))))
            self.assertEqual([w for w, *_ in board.unlike("mac", LONG, x, y, metric)], want)
            self.assertEqual(board.order("mac", LONG, x, y, metric) is None, bool(want))
        program = cell("mac", "executorch-mlx", (100, 101, 102), LONG, metric="ttft_ms", harness_stamp="executorch-mac-v1")
        self.assertEqual(board.unlike("mac", LONG, y, program, "ttft_ms"),
                         [("the first token was not timed by the same clock", "timed by the test app",
                           "timed by executorch's own program")])
        known = [(arm, dict(a, device="Mac16,9")) for arm, a in (ours, rival(**other))]     # a device the table has for later passes
        self.assertEqual(board.order("android", NATIVE, *known), (1, board.SAME_BITS))
        two_builds = known[0], (known[1][0], dict(known[1][1], builds=2))
        self.assertEqual(board.not_ranked("android", NATIVE, *two_builds), ["the launches of one side are not one build"])
        self.assertIsNone(board.order("android", NATIVE, *two_builds))
        # one sitting: the third launch by another version, or by another build of the same one
        for field in ("engine_version", "engine_artifact"):
            mixed = "llama.cpp-gpu", board.arm_row([row("android", "llama.cpp-gpu", NATIVE, False, v, i, **{**FOUR, field: "v2" if i == 2 else "v1"})
                                                    for i, v in enumerate((100, 101, 102))])
            mine = cell("android", "litert-lm-gpu", (20, 21, 22), NATIVE, cold=False)
            self.assertEqual(board.not_ranked("android", NATIVE, mine, mixed), ["the launches of one side are not one build"], field)
            self.assertIsNone(board.order("android", NATIVE, mine, mixed), field)
        # files of different bits: not a word about the runtimes
        self.assertEqual(why(rival(**PURE)), [])
        self.assertEqual(why(rival(**Q4_0)), ["the model files have different bits (output 4 vs 6, embedding 4 vs 6)"])
        self.assertEqual(why(rival(**UNREAD)), ["the model files are not known to have the same bits"])
        # some 20 tokens are no speed; the time to the first token is one
        chat = [cell("mac", "litert-lm", v, metric=m) for m in ("prefill_tps", "ttft_ms") for v in ((200, 201, 202), (100, 101, 102))]
        self.assertEqual(board.not_ranked("mac", SHORT, *chat[:2], "prefill_tps"), ["too few prompt tokens for a speed"])
        self.assertIsNone(board.order("mac", SHORT, *chat[:2], "prefill_tps"))
        long = [cell("mac", "litert-lm", v, LONG, metric="prefill_tps") for v in ((200, 201, 202), (100, 101, 102))]
        self.assertEqual(board.order("mac", LONG, *long, "prefill_tps"), (0, board.SAME_BITS))
        self.assertEqual(board.order("mac", SHORT, *chat[2:], "ttft_ms"), (1, board.SAME_BITS))
        # what arm_row says of a mean and of the app's early clock
        self.assertEqual(why((rival()[0], dict(rival()[1], bench_other="mean of repetitions"))),
                         ["not the same kind of number (one counted pass / mean of repetitions)"])
        self.assertEqual(why((rival()[0], dict(rival()[1], prompt_clock_early_n=3))), [board.WRONG_CLOCK])

    def of_states(self, *lines):
        """methodology/widths.tsv for a test: (device, place, runtime, number, task, the earlier state, the later one, the line in %)."""
        return patch.object(board.widths, "state_lines", lambda path=None: {x[:-1]: {"width_percent": str(x[-1]), "largest_percent": f"{x[-1] / 1.5:.1f}"} for x in lines})

    def test_the_files_sampler_can_only_cost_a_lead(self):
        how = "top-k 20, top-p 0.95, temperature 0.6"
        record = {"runtime": "litert-lm", "conditions": {"sampler": "model file: " + how}, "parameters": {"temperature": 0}}
        settings = build_summary.same_way.settings_of(record)
        self.assertEqual(settings, "sampler=model file: " + how)
        self.assertEqual(run_flags.state_flags(record), [])
        note = "tokens drawn as the model file asks: " + how
        for ours, theirs, want in ((100, 106, None), (100, 110, None), (100, 112, 1), (106, 100, 0)):
            one = cell("mac", "litert-lm", [ours] * 3, LONG, run_settings=settings, harness_stamp="app+litert-file-sampler")
            other = cell("mac", "llama.cpp", [theirs] * 3, LONG, **PURE)
            for pair, who in (((one, other), want), ((other, one), None if want is None else 1 - want)):
                got = board.order("mac", LONG, *pair)
                self.assertEqual(got and got[0], who, (ours, theirs))
                words = board.order_words("mac", LONG, *pair)
                self.assertEqual("the side that drew its tokens" in words, who is None, words)
                self.assertEqual(board.by_numbers("mac", LONG, *pair)[0], "open" if who is None else "order")
            marked = board.row_marks("mac", LONG, {"file": one, "other": other})
            draw = "Tokens were drawn at random and the cost for this number is unknown"
            self.assertEqual([whole for _, whole in marked.notes["file"]].count(draw), 1)
            self.assertNotIn(draw, str(marked.notes.get("other")))
            self.assertEqual(marked.marks.get("file"), "best" if ours > theirs else None)
            self.assertIn(note.capitalize() + ".", board.row_notes("mac", LONG, one))
            self.assertNotIn(note, board._with_file_note("mac", *one, str(ours), "—")[0])
            if ours > theirs:
                self.assertEqual(board._ends("mac", LONG, one, "decode_tps", other), board._ends("mac", LONG, one, "decode_tps"))
            both = other[0], dict(other[1], sampler=note)
            self.assertIsNotNone(board.order("mac", LONG, one, both))
            self.assertEqual(board.table_notes([one[1], both[1]]), [board.DRAW_NOTE])

    def test_one_draw_in_the_prompt_and_the_first_token(self):
        one = cell("mac", "litert-lm", [20] * 3, LONG, run_settings="sampler=model file: temperature 0.7", ttft_ms="500")
        other = cell("mac", "llama.cpp", [40] * 3, LONG, prefill_tps="200", ttft_ms="400", **PURE)
        for metric in ("prefill_tps", "ttft_ms"):
            raw = board._ends("mac", LONG, one, metric, other)[2]
            plain = board._ends("mac", LONG, (one[0], dict(one[1], sampler="")), metric, other)[2]
            def seconds(value):
                return 1024 / value if metric == "prefill_tps" else value / 1000
            for before, after in zip([plain[0], *plain[1][:2]], [raw[0], *raw[1][:2]]):
                self.assertAlmostEqual(seconds(before) - seconds(after), 0.05 / 20)
            self.assertEqual(board._ends("mac", LONG, other, metric, one), board._ends("mac", LONG, other, metric, (one[0], dict(one[1], sampler=""))))

    def test_the_sampler_of_the_engine_and_the_temperature_of_the_task(self):
        arm = "litert-lm-gpu"
        android = row("android", arm, NATIVE, False, run_settings="sampler=engine-default")
        text = "tokens drawn as the model file asks: engine-default"
        self.assertEqual(board.arm_row([android])["sampler"], text)
        cells = "android litert-lm org/litert-lm-gpu native-benchmark-1024x256 backend=gpu context-tokens=2048\n"
        _, md, page = self.dashboard([android], cells)
        for output in (md, page):
            self.assertEqual(output.count(board.DRAW_NOTE), 2)
            self.assertIn(text, output)
            self.assertNotIn("※ " + text, output)
        for change in ({"runtime": "litert-lm-npu"}, {"runtime": "llama.cpp"}, {"harness_stamp": "cli+litert-top1"},
                       {"run_settings": ""}, {"run_settings": "sampler=model file: greedy"},
                       {"run_settings": "sampler=model file: none, the engine's top-k 1"},
                       {"run_settings": "sampler=model file: top-k 40, temperature 0.0"}):
            self.assertFalse(board.arm_row([dict(android, **change)])["sampler"], change)
        self.assertEqual(board.table_notes([board.arm_row([dict(android, run_settings="", engine_version="v0.21.0")])]), [])
        self.assertEqual(board.table_notes([board.arm_row([dict(android, run_settings="", engine_version="")])]), [board.BUILD_NOTE])
        other = cell("mac", "llama.cpp", [106] * 3, LONG, **PURE)
        top = cell("mac", "litert-lm", [100] * 3, LONG, harness_stamp="app+litert-top1", run_settings="sampler=greedy")
        self.assertEqual(board.order("mac", LONG, top, other), (1, board.SAME_BITS))
        flags = run_flags.state_flags({"parameters": {"temperature": 0.8}})
        self.assertEqual(flags, ["sampled-at-temperature-0.8"])
        bad = cell("mac", "litert-lm", [10] * 3, LONG, run_flags=flags[0], run_settings="sampler=engine-default")
        self.assertFalse(bad[1]["sampler"])
        self.assertIsNone(board.order("mac", LONG, bad, other))
        self.assertIn("tokens drawn at random", board.order_words("mac", LONG, bad, other))
        self.assertIn("tokens drawn at temperature 0.8", board.unlike_marks("mac", LONG, {0: bad, 1: other})[0])

    def test_sampler_lists(self):
        import dashboard_job
        import validate_cells

        widths, runs = board.widths, []
        for plat, runner, pairs in (("mac", "mac", 15), ("ios", "iphone", 9)):
            path = ROOT / "matrices" / f"sampler-{runner}.cells"
            cells = render_dashboard.load_cells(path)
            self.assertEqual(len(cells), pairs * 2)
            self.assertEqual(len({c["opts"]["turns"] for c in cells}), pairs)
            for a, b in zip(cells[::2], cells[1::2]):
                self.assertEqual((a["opts"]["sampler"], b["opts"]["sampler"]), ("file", "top1"))
                self.assertEqual(dict(a, opts=dict(a["opts"], sampler="top1"), line=b["line"]), b)
                task, arm, mid = a["task"], a["arm"], a["model_id"]
                file = validate_cells.catalog_file(mid)
                self.assertTrue(file)
                for i, c in enumerate((a, b, b, a)):
                    top = c["opts"]["sampler"] == "top1"
                    # The forced task on one engine stamps only the override. Text tasks stamp both choices.
                    stamp = "app" + ("+litert-one-engine" if task == NATIVE else "")
                    stamp += "+litert-top1" if top else "" if task == NATIVE else "+litert-file-sampler"
                    for j in range(int(c["opts"]["runs"])):
                        runs.append(row(plat, arm, task, j == 0, 108 if top else 100, i * 4 + j, model_id=mid,
                                        model_file=file, context_tokens=c["opts"]["context-tokens"], harness_stamp=stamp,
                                        prompt_tokens="20" if task == SHORT else "1024", ttft_ms="200" if task == SHORT else "10260",
                                        run_settings="sampler=greedy" if top else "sampler=model file: top-k 20, temperature 0.6"))
            for pick in ("file", "top1"):
                half = [r for r in runs if r["platform"] == plat and validate_cells.sampler_of(r) == pick]
                self.assertFalse(list(widths.sampler_moves(half)))
                with patch.object(dashboard_job, "sitting_rows", return_value=half):
                    self.assertEqual(dashboard_job.cells_with_records(half[0]["campaign"], str(path), runner, half[0]["device"]),
                                     (2 * pairs, pairs))

        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "widths.tsv"
            widths.write_group(path, runs, widths.lines(), frozenset())
            lines = [r for r in widths._read(path) if r["how_counted"] == "two samplers"]
            expected = {(device, processor, task, number): files
                        for device, processor, files in (("FIXTURE-MAC", "CPU", 2), ("FIXTURE-MAC", "GPU", 3), ("FIXTURE-IOS", "GPU", 3))
                        for task in (SHORT, LONG, NATIVE) for metric, number in widths.NUMBER.items()
                        if task != SHORT or metric != "prefill_tps"}  # too few prompt tokens to compare
            self.assertEqual(len(lines), len(expected))
            self.assertEqual({(r["measured_on"], r["processor"], r["task"], r["number"]): int(r["sets"]) for r in lines}, expected)
            # Marked in their list, the same runs give the same lines and no other.
            marked = pathlib.Path(folder) / "marked.tsv"
            widths.write_group(marked, [dict(r, beside="two-samplers") for r in runs], widths.lines(), frozenset())
            again = widths._read(marked)
            self.assertEqual([r for r in again if r["how_counted"] == "two samplers"], lines)
            self.assertEqual({r["sets"] for r in again if r["how_counted"] != "two samplers"}, {"0"})
            widths.write_group(marked, [dict(r, session_rejected="not checked yet") for r in runs], widths.lines(), frozenset())      # a session that does not count gives no line
            self.assertFalse([r for r in widths._read(marked) if r["how_counted"] == "two samplers"])
            one = cell("mac", "litert-lm", [100] * 3, LONG, harness_stamp="app+litert-file-sampler")
            other = cell("mac", "llama.cpp", [112] * 3, LONG, **PURE)
            with patch.object(widths, "sampler_lines", return_value={}):
                self.assertEqual(board.order("mac", LONG, one, other)[0], 1)
            with patch.object(widths, "sampler_lines", return_value=widths.sampler_lines(path)):
                self.assertEqual(widths.sampler_line("mac", "FIXTURE-MAC", "litert-lm", "decode_tps", LONG), 8)
                self.assertIsNone(board.order("mac", LONG, one, other))

    def test_the_sampler_line_comes_from_one_program_run_both_ways_in_turn(self):
        widths = board.widths
        runs = [row("mac", "litert-lm", LONG, cold, 100 if file else 108, 2 * i + int(not cold), **FOUR,
                    harness_stamp="app+litert-file-sampler" if file else "app+litert-top1",
                    run_settings="sampler=model file: top-k 20, temperature 0.6" if file else "sampler=greedy")
                for i, file in enumerate((True, False, False, True, True, False)) for cold in (True, False)]
        self.assertFalse(list(widths.sampler_moves([dict(r, engine_version=r["harness_stamp"]) for r in runs])))
        self.assertFalse(list(widths.sampler_moves([dict(r, timestamp=str(i)) for i, r in enumerate(sorted(runs, key=lambda r: r["harness_stamp"]))])))
        other = [dict(r, campaign="another", decode_tps="102" if "top1" in r["harness_stamp"] else "100") for r in runs]
        lines = list(widths.states_counted(widths.sampler_moves(runs + other)))
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "lines.tsv")
            with open(path, "w") as stream:
                widths.write(stream, lines)
            with patch.object(widths, "sampler_lines", return_value=widths.sampler_lines(path)):
                self.assertEqual(widths.sampler_line("mac", "FIXTURE-MAC", "litert-lm", "decode_tps", LONG), 8)
                self.assertEqual(widths.sampler_line("mac", "FIXTURE-MAC", "litert-lm", "prefill_tps", LONG), 0)
                self.assertEqual(widths.sampler_line("mac", "FIXTURE-MAC", "litert-lm-cpu", "decode_tps", LONG), 5)
                one = cell("mac", "litert-lm", [100] * 3, LONG, run_settings=runs[0]["run_settings"])
                self.assertIsNone(board.order("mac", LONG, one, cell("mac", "llama.cpp", [112] * 3, LONG, **PURE)))

    def test_two_states_have_an_order_only_past_the_line_of_that_difference(self):
        """The lead, made smaller by the line, has to be an order still, whichever side is ahead. The line is that of the runtime in the earlier state; without one there is no order."""
        there = ("FIXTURE-ANDROID", "GPU", "LiteRT-LM", "reply speed", NATIVE, FIRST, FULL)
        first = cell("android", "litert-lm-gpu", [50] * 3, NATIVE, cold=True)
        full = lambda v: cell("android", "llama.cpp-gpu", [v] * 3, NATIVE, cold=False, **PURE)  # noqa: E731
        why = f"not timed in the same state ({FIRST} / {FULL})"
        words = (f"{board.UNLIKE_STATES} (LiteRT-LM in the first run of the program, llama.cpp after a full run on the same engine); "
                 "the lead is more than 1.5 times the largest effect of that difference on record here (13.3 %)")
        # 5 % on top of 1.2 times: 63 and 39.7 beside 50
        with self.of_states((*there, 20)):
            for v, want in ((62.5, None), (63.5, 1), (900, 1), (40, None), (39.5, 0), (5, 0)):
                pair = first, full(v)
                got, turned = board.order("android", NATIVE, *pair), board.order("android", NATIVE, *pair[::-1])
                self.assertEqual((got and got[0], turned and 1 - turned[0]), (want, want), v)
                self.assertIsNone(board.own_order("android", NATIVE, *pair), "no mark without its words")
                self.assertEqual(board.about_the_same("android", NATIVE, *pair), "")
                self.assertEqual(board.by_numbers("android", NATIVE, *pair)[0], "open" if want is None else "order")
                self.assertEqual(board.order_notes("android", NATIVE, *pair, "decode_tps"), [] if want is None else [words])
                self.assertEqual([w for w in board.why_none("android", NATIVE, *pair) if "state" in w], [why if want is None else words])
                # in the colours: both keep theirs, and the pair is no proven order
                marks = board.row_marks("android", NATIVE, {"a": first, "b": full(v)}, "decode_tps")
                self.assertEqual((marks.pairs["a", "b"], marks.note), ("numbers", ("timed in different states", why if want is None else words)), v)
            self.assertEqual(board.unlike_marks("android", NATIVE, {0: first, 1: full(5)}), {0: f"≠ {FIRST}", 1: f"≠ {FULL}"})
            self.assertEqual(board.order("android", NATIVE, cell("android", "litert-lm-gpu", [50] * 3, NATIVE, cold=False), full(45)), (0, board.SAME_BITS))      # one state takes no line
        # another device, place, runtime, number, task or pair of states says nothing of this one
        for n, other in enumerate(("FIXTURE-MAC", "CPU", "llama.cpp", "prompt speed", LONG, START_UP, NEW)):
            with self.of_states((*there[:n], other, *there[n + 1:], 20)):
                for v in (5, 900):
                    for pair in ((first, full(v)), (full(v), first)):
                        self.assertIsNone(board.order("android", NATIVE, *pair), other)
                        self.assertIn("not timed in the same state", " ".join(board.why_none("android", NATIVE, *pair)))
        # nor does the largest change of one row between two sets of runs, whatever was not alike between them
        change = {("FIXTURE-ANDROID", "GPU", "every long task", "decode_tps"): (1.1, frozenset({board.condition_name(why)}))}
        with self.of_states(), patch.object(board, "_conditions", lambda path: change):
            self.assertIsNone(board.order("android", NATIVE, first, full(900)))

    def test_the_line_of_two_states_comes_before_that_of_two_sets_of_runs(self):
        """The same for every number, and for a new engine at each run: ahead by it or behind, the lead has to be past the line and then past what any order takes, 5 % in one set of runs and 10 % in two."""
        lines = [("FIXTURE-MAC", "GPU", "LiteRT-LM", number, NATIVE, NEW, FULL, 20) for number in board.widths.NUMBER.values()]
        def said(metric, ours, theirs, two=False):
            pair = [cell("mac", arm, (v * .999, v, v * 1.001), NATIVE, cold=False, metric=metric, minutes=range(n, 9, 2), campaign="results/raw/another" if two and n else "one", os_version="27.0",
                         harness_stamp="2026-07-30-protocol-r4", first_step_ms="", first_step_max_ms="0.001", **({"ttft_ms": "60"} if metric != "ttft_ms" else {"prefill_tps": str(1024000 / v)}))
                    for n, (arm, v) in enumerate((("litert-lm", ours), ("mlx-swift", theirs)))]
            with self.of_states(*lines), patch.object(board, "_conditions", lambda path: {}), patch.object(board, "_sittings_apart", lambda *x: 10):
                got = board.order("mac", NATIVE, *pair, metric)
                notes = " ".join(board.order_notes("mac", NATIVE, *pair, metric) if got else board.not_ranked("mac", NATIVE, *pair, metric))
                self.assertIn("(LiteRT-LM with a new engine for each run, MLX after a full run on the same engine); the lead is more than" if got else f"not timed in the same state ({NEW} / {FULL})", notes)
                return got and got[0]
        for metric in board.SPEEDS:
            for lead, two, order in ((1.25, False, False), (1.275, False, True), (1.31, True, False), (1.34, True, True)):
                for ours, theirs in ((1000 * lead, 1000), (1000, 1000 * lead)):
                    self.assertEqual(said(metric, ours, theirs, two), (0 if (ours > theirs) == metric.endswith("_tps") else 1) if order else None, (metric, ours, theirs, two))

    def test_the_line_of_two_states_is_counted_from_one_file_timed_both_ways(self):
        """1.5 times the largest move, faster over slower: between two sets of runs, or between the first and the later passes of one. Only the state differs between the two."""
        count = lambda rows, without=frozenset(): [(x["states"], x["number"], x["move"], x["launches"]) for x in board.widths.state_moves(rows, without) if x["number"] == "reply speed"]  # noqa: E731
        def runs(name, state, values, plat="mac", arm="litert-lm", task=NATIVE, **more):
            return [row(plat, arm, task, False, v, n, campaign=f"results/raw/{name}", timestamp=f"{name[:10]}T01:{n:02d}:00Z", pass_state=state, **{**FOUR, **more}) for n, v in enumerate(values)]
        new, one = runs("2026-12-20-a", NEW, [100] * 3), runs("2026-12-24-b", FULL, [80] * 3)
        self.assertEqual(count(new + one), [(f"{NEW}, {FULL}", "reply speed", 25.0, "100.0 in 2026-12-20-a against 80.0 in 2026-12-24-b")])
        self.assertEqual(count(new + runs("2026-12-24-b", NEW, [80] * 3)), [])
        for more in ({"model_file": "another.litertlm"}, {"engine_version": "v2"}, {"context_tokens": "4096"}, {"device": "another"}, {"task": "native-benchmark-3072x256"}, {"run_settings": "ynnpack=on"},
                     {"arm": "litert-lm-cpu"}, {"prompt_version": "2"}):
            self.assertEqual(count(new + runs("2026-12-24-b", FULL, [80] * 3, **more)), [], more)
        self.assertEqual(count(new + one, frozenset({("2026-12-24-b", "GPU")})), [])
        # a phone's launches with a first and a later pass
        phone = [row("android", "litert-lm-gpu", LONG, not n % 2, 40 if n % 2 else 50, n, campaign="results/raw/2026-12-24-c", **FOUR) for n in range(6)]
        self.assertEqual(count(phone), [(f"{FIRST}, {FULL}", "reply speed", 25.0, "50.0 in 2026-12-24-c against 40.0 in 2026-12-24-c")])
        # the largest of all, whichever way it went
        lines = [x for x in board.widths.states_counted(board.widths.state_moves(new + one + runs("2026-12-25-d", FULL, [130] * 3))) if x["number"] == "reply speed"]
        self.assertEqual([(x["width_percent"], x["largest_percent"], x["sets"], x["measured_on"], x["runtimes"], x["how_counted"]) for x in lines],
                         [("45.0", "30.0", 2, "FIXTURE-MAC", "LiteRT-LM", f"{board.widths.IN_TWO_STATES}{NEW}, {FULL}")])
        self.assertIn("in 2026-12-25-d", lines[0]["largest_launches"])

    def test_a_set_without_the_sha256_of_its_file_counts_where_the_file_had_one_content(self):
        old, new, other = (c * 64 for c in "abc")
        def moves(first_day, second_day, first="", second=new, file="x.litertlm"):
            rows = [row("mac", "litert-lm", NATIVE, False, v, n, campaign=f"results/raw/{day}-s", timestamp=f"{day}T01:{n:02d}:00Z", pass_state=state,
                        **{**FOUR, "model_id": "org/m/own-name", "model_file": file, "model_sha256": sha})
                    for day, state, v, sha in ((first_day, NEW, 100, first), (second_day, FULL, 80, second)) for n in range(3)]
            return [(x["states"], x["launches"]) for x in board.widths.state_moves(rows) if x["number"] == "reply speed"]
        def lines(*some):
            return {}, {"org/m": [{"file": file, "since": since, "sha256": sha} for file, since, sha in some]}, {}
        table = lines(("x.litertlm", "2026-12-01", old), ("folder/x.litertlm", "2026-12-10", new), ("another.litertlm", "2026-12-01", other))
        pair = [(f"{NEW}, {FULL}", "100.0 in 2026-12-20-s against 80.0 in 2026-12-24-s")]
        import public_files
        with patch.object(public_files, "load", lambda path: table), patch.object(public_files, "followed", lambda root: {}):
            self.assertEqual(moves("2026-12-20", "2026-12-24"), pair)
            self.assertEqual(moves("2026-12-20", "2026-12-24", new, ""), pair)
            self.assertEqual(moves("2026-12-20", "2026-12-24", file="org_m_x.litertlm"), pair)
            self.assertEqual(len(moves("2026-12-02", "2026-12-05", second=old)), 1)
            for what in (("2026-12-09", "2026-12-24"), ("2026-12-10", "2026-12-24"), ("2026-11-30", "2026-12-05", "", old), ("2026-12-20", "2026-12-24", "", old), ("2026-12-20", "2026-12-24", old, new),
                         ("2026-12-20", "2026-12-24", "", new, "y.litertlm")):
                self.assertEqual(moves(*what), [], what)
            for followed in ({new: ("org/m", "x.litertlm", "1")}, {other: ("org/m", "x.litertlm", "1")}):       # a content in the list of the followed models alone
                with patch.object(public_files, "followed", lambda root, followed=followed: followed):
                    self.assertEqual(moves("2026-12-20", "2026-12-24"), pair if new in followed else [])
        for since, sha in (("-", new), ("2026-12-05", "-")):
            with patch.object(public_files, "load", lambda path, x=("x.litertlm", since, sha): lines(("x.litertlm", "2026-12-01", new), x)):
                self.assertEqual(moves("2026-12-20", "2026-12-24"), [])

    def test_the_repeated_token_of_a_mixture_of_experts_widens_no_line(self):
        """The prompt of a made-up model moves by 10 % between two states, that of another one by 30 %. As a mixture that read one repeated token the second leaves the line as it is."""
        def runs(model, speed, day, state, **more):
            return [row("mac", "litert-lm", NATIVE, False, 100, n, campaign=f"results/raw/{day}-s", timestamp=f"{day}T01:{n:02d}:00Z", pass_state=state,
                        **{**FOUR, "model_id": model, "model_file": "x.litertlm", "prefill_tps": str(speed), "ttft_ms": str(1024000 / speed), "decode_tps": str(speed / 10), **more}) for n in range(3)]
        def lines(*models, **more):
            rows = [r for name, moved in zip(models, (1100, 1300)) for r in runs(name, 1000, "2026-12-20", NEW, **more) + runs(name, moved, "2026-12-24", FULL, **more)]
            return {x["number"]: float(x["width_percent"]) for x in board.widths.states_counted(board.widths.state_moves(rows))}
        narrow, wide, prompt = lines("org/First"), lines("org/First", "org/Second"), ("prompt speed", "time to the first word")
        self.assertTrue(all(14 < narrow[k] < 16 and 43 < wide[k] < 46 for k in ("reply speed", *prompt)), (narrow, wide))
        self.assertEqual(lines("org/First", "org/Second-30B-A3B"), {**wide, **{k: narrow[k] for k in prompt}})
        self.assertEqual(lines("org/First", "org/Second-30B-A3B", harness_stamp="cli" + board.TEXT_PROMPT), wide)       # a text is no repeated token

    def test_a_warm_number_is_held_against_the_first_passes_of_its_set_of_runs(self):
        rows = [row("mac", "litert-lm", NATIVE, first, 20, minute=2 * n + p, reply_tps=str(reply),
                    prefill_tps="100" if first else "200", ttft_ms=str(ttft), ttft_clock=clock)
                for n, (cold, warm) in enumerate(zip(((20, 2000, "older"), (30, 300, "newer"), (50, 500, "newer")),
                                                    ((40, 200, "reply"), (45, 200, "reply"), (80, 200, "reply"))))
                for p, (first, (reply, ttft, clock)) in enumerate(((True, cold), (False, warm)))]
        moves = {x["number"]: x for x in board.widths.state_moves(rows)}
        self.assertEqual({x["states"] for x in moves.values()}, {f"{FIRST}, {NEW}"})
        for number, (a, b) in {"reply speed": ("30.0", "45.0"), "prompt speed": ("99.8", "199.2"),
                               "time to the first word": ("400.0", "200.0")}.items():
            self.assertIn(number, moves)
            self.assertEqual(moves[number]["launches"], f"{a} in 2026-12-23-fixture-mac against {b} in 2026-12-23-fixture-mac")
        self.assertAlmostEqual(moves["reply speed"]["move"], 50)

    def test_the_first_pass_and_passes_two_to_four_count_on_windows(self):
        rows = [row("windows", "litert-lm-cpu", NATIVE, p == 1, v + offset, minute=m, source=f"launch-{m}.json",
                    counted_pass="5", launch_pass=str(p))
                for m, offset in enumerate((0, 10, 30)) for p, v in enumerate((30, 50, 80, 60, 900), 1)]
        moves = [x for x in board.widths.state_moves(rows) if x["number"] == "reply speed"]
        self.assertEqual(len(moves), 1)
        move, = moves
        self.assertEqual(move["states"], f"{FIRST}, {FULL}")
        self.assertEqual(move["launches"], "40.0 in 2026-12-23-fixture-windows against 70.0 in 2026-12-23-fixture-windows")
        self.assertAlmostEqual(move["move"], 75)

    def test_a_first_pass_of_unknown_state_gives_no_move(self):
        rows = [row("mac", "llama.cpp", NATIVE, p == 0, speed, minute=2 * n + p)
                for n in range(3) for p, speed in enumerate((30, 40))]
        self.assertEqual(list(board.widths.state_moves(rows)), [])

    def test_the_line_uses_the_largest_move_before_rounding(self):
        rows = [row("mac", "litert-lm", NATIVE, False, speed, minute=m, campaign=f"results/raw/{name}",
                    timestamp=f"{name}T01:{m:02d}:00Z", pass_state=state)
                for name, state, speed in (("2026-12-20", NEW, 100), ("2026-12-22", FULL, 110.04), ("2026-12-23", FULL, 110.01))
                for m in range(3)]
        line, = (x for x in board.widths.states_counted(board.widths.state_moves(rows)) if x["number"] == "reply speed")
        self.assertEqual((line["width_percent"], line["largest_percent"], line["largest_day"]), ("15.1", "10.0", "2026-12-22"))

    def test_each_line_of_two_states_stands_on_the_runs_it_names(self):
        """The file itself: the two sets of runs of a line give its move, and the line is 1.5 times that."""
        lines, named = board.widths.state_lines(), collections.defaultdict(list)
        for r in board.load("device-runs.csv"):
            named[os.path.basename(r["campaign"])].append(r)
        sets = {key: re.findall(r" in (\S+)", r["largest_launches"]) for key, r in lines.items()}
        moves = {(x["device"], x["processor"], x["runtime"], x["number"], x["task"], *x["states"].split(", "),
                  f"{1.5 * x['move']:.1f}", f"{x['move']:.1f}", x["launches"])
                 for x in board.widths.state_moves([r for name in {n for some in sets.values() for n in some} for r in named[name]])}
        self.assertGreater(len(lines), 50)
        gaps = []
        for key, r in lines.items():
            with self.subTest(key):
                self.assertEqual(len(sets[key]), 2)
                if (*key, r["width_percent"], r["largest_percent"], r["largest_launches"]) not in moves:
                    gaps.append((max((x["timestamp"][:10] for name in sets[key] for x in named[name]), default="2000-01-01"),
                                 f"methodology/widths.tsv: the line {', '.join(key)} is not what its two sets of runs give now"))
                self.assertLess(*(board.widths.STATES.index(state) for state in key[-2:]))
        self.assertEqual(new_records.overdue(gaps), [])
        self.assertFalse([r for r in board.widths.lines().values() if r["how_counted"].startswith(board.widths.IN_TWO_STATES)])       # no width is read from them

    def test_the_places(self):
        for plat, arm, want in (
                ("android", "llama.cpp", "CPU"), ("windows", "llama.cpp", "CPU"), ("mac", "llama.cpp", "GPU"), ("ios", "mlx-swift", "GPU"),
                ("ios", "llama.cpp-cpu", "CPU"), ("android", "executorch-xnnpack", "CPU"), ("mac", "executorch-mlx", "GPU"),
                ("mac", "executorch-xnnpack v1.6.0", "CPU"),
                ("mac", "onnxruntime-genai-webgpu", "GPU"), ("windows", "llama.cpp-cuda", "GPU"), ("mac", "core-ai", "GPU"),
                ("mac", "core-ai-ane", "NPU"), ("windows", "litert-lm-gpu-igpu", "integrated GPU"), ("mac", "litert-lm-npu", "NPU"),
                ("android", "litert-lm-cpu-ynnpack", "CPU"), ("linux", "litert-lm", "CPU"),
                ("android", "executorch-qnn", "NPU"), ("android", "executorch-vulkan", "GPU")):
            self.assertEqual(board.place(plat, arm), want, (plat, arm))
        # one best number a place, and none across
        line = {arm: cell("mac", arm, [v, v, v], NATIVE, day="2026-12-21") for arm, v in (
            ("mlx-swift", 90), ("llama.cpp", 80), ("onnxruntime-genai-cpu", 30), ("llama.cpp-cpu", 20), ("core-ai-ane", 50))}
        for _, a in line.values():
            a["launches"] = ["first", "second"]
        self.assertEqual(board.ranks("mac", NATIVE, line), {"mlx-swift": "best", "onnxruntime-genai-cpu": "best"})

    def test_an_order_is_of_one_of_two_kinds(self):
        side = lambda arm, values, file: cell("android", arm, values, NATIVE, cold=False, **file)  # noqa: E731
        slow, fast = side("litert-lm-gpu", [20, 21, 22], FOUR), [30, 31, 32]
        OWN = ("the higher number is llama.cpp-gpu's, with each runtime's own file (litert-lm-gpu: body 4, output 4, embedding 4 "
               "bits; llama.cpp-gpu: %s)")
        for file, kind, words in (
                (PURE, board.SAME_BITS, "llama.cpp-gpu is faster (same bits)"),
                (Q4_0, board.AS_PUBLISHED, OWN % "body 4, output 6, embedding 6 bits"),
                (UNREAD, board.AS_PUBLISHED, OWN % "bits not known")):
            rival = side("llama.cpp-gpu", fast, file)
            self.assertEqual(board.order("android", NATIVE, slow, rival), (1, kind))
            self.assertEqual(board.order("android", NATIVE, rival, slow), (0, kind))
            self.assertEqual(board.order_words("android", NATIVE, slow, rival), words)
            # the second kind names no best number unless the switch says so, and never lets a sentence be written
            won = {"b": "best"}
            self.assertEqual(board.ranks("android", NATIVE, {"a": slow, "b": rival}), won if kind == board.SAME_BITS else {})
            with patch.object(board, "RANK_AS_PUBLISHED", True):
                self.assertEqual(board.ranks("android", NATIVE, {"a": slow, "b": rival}), won)
                self.assertEqual(board.not_ranked("android", NATIVE, slow, rival) == [], kind == board.SAME_BITS)
        # a reader's names, and the first token, where the lower number is the better one
        first = [cell("mac", arm, v, LONG, metric="ttft_ms", harness_stamp="2026-07-30-protocol-r4", **f) for arm, v, f in (
            ("litert-lm", [200] * 3, FOUR), ("llama.cpp", [100] * 3, PURE), ("llama.cpp", [100] * 3, UNREAD))]
        said = lambda rival: board.order_words("mac", LONG, first[0], rival, "ttft_ms", names=("LiteRT-LM", "llama.cpp"))  # noqa: E731
        self.assertEqual(said(first[1]), "llama.cpp is faster (same bits)")
        self.assertEqual(said(first[2]), "the lower number is llama.cpp's, with each runtime's own file (LiteRT-LM: body 4, output 4, "
                                         "embedding 4 bits; llama.cpp: bits not known)")
        # an older export of the same bits says nothing about the engine
        older = slow[0], dict(slow[1], older_export=True)
        self.assertEqual(board.order("android", NATIVE, older, side("llama.cpp-gpu", fast, PURE)), (1, board.AS_PUBLISHED))
        self.assertEqual(board.not_ranked("android", NATIVE, older, side("llama.cpp-gpu", fast, PURE)), ["an older export of this model"])
        # no order at all: too near, not timed alike, two versions pooled in another set of runs
        near = side("llama.cpp-gpu", [22.01, 22.01, 22.01], PURE)
        self.assertIsNone(board.order("android", NATIVE, slow, near))
        self.assertEqual(board.order_words("android", NATIVE, slow, near), "no order: " + board.SCATTER)
        self.assertEqual(board.order_words("android", NATIVE, slow, cell("android", "llama.cpp-gpu", fast, NATIVE, cold=True)),
                         f"no order: not timed in the same state ({FULL} / {START_UP})")
        self.assertIsNone(board.order("android", NATIVE, slow, cell("android", "llama.cpp-gpu", fast, NATIVE, cold=True)))
        rival = side("llama.cpp-gpu", fast, PURE)
        self.assertIsNone(board.order("android", NATIVE, slow, (rival[0], dict(rival[1], campaign="another", builds=2))))
        self.assertIsNone(board.order("android", NATIVE, slow, (rival[0], dict(rival[1], builds=2))))
        for two in ("engine_version", "engine_artifact"):
            self.assertEqual(board.arm_row([row("mac", "x", SHORT, False, **{two: v}) for v in ("a1", "c2")])["builds"], 2)
        for systems in (["16", "17"], ["17"], [""]):
            self.assertIsNone(board.order("android", NATIVE, *(
                (arm, dict(a, device="Mac16,9", campaign=n, systems=s)) for (arm, a), n, s in ((slow, "1", ["16"]), (rival, "2", systems)))))
        for a, b in ((["16"], ["16"]), ([""], [""])):
            self.assertEqual(board.order("android", NATIVE, *(
                (arm, dict(a_, device="Mac16,9", campaign=n, systems=s)) for (arm, a_), n, s in ((slow, "1", a), (rival, "2", b)))),
                (1, board.SAME_BITS) if a[0] else None)

    def test_where_one_launch_a_side_is_not_enough(self):
        def app(plat, arm, value, launches=(0,), **extra):
            """A Mac's or an iPhone's number: each launch a cold pass and three counted ones."""
            return arm, board.arm_row([row(plat, arm, LONG, n == 0, value, timestamp=f"2026-12-21T01:{m:02d}:{n:02d}Z",
                                           **{**FOUR, **extra}) for m in launches for n in range(4)])
        why = lambda plat, *two: board.not_ranked(plat, LONG, *two)  # noqa: E731
        single = "one side has a single launch, and here one launch a side gave false orders"
        for plat, arms, device, want in (("mac", ("llama.cpp-cpu", "onnxruntime-genai-cpu"), "Mac16,9", single),
                                         ("mac", ("mlx-swift", "llama.cpp"), "Mac16,9", None),
                                         ("ios", ("mlx-swift", "llama.cpp"), board.IPHONE_17_PRO, single),
                                         ("ios", ("mlx-swift", "llama.cpp"), "iPhone19,2", None)):
            self.assertEqual(why(plat, app(plat, arms[0], 40, device=device), app(plat, arms[1], 20, (1,), device=device)),
                             [want] if want else [])
            self.assertEqual(why(plat, app(plat, arms[0], 40, (0, 2), device=device), app(plat, arms[1], 20, (1, 3), device=device)), [])
        self.assertIsNone(board.order("mac", LONG, app("mac", "llama.cpp-cpu", 40), app("mac", "onnxruntime-genai-cpu", 20, (1,))))
        # the 1K prompt on a Mac's GPU: two launches a side, or more than 10 % apart; its reply takes one
        prompt = lambda arm, v, *n: app("mac", arm, 40, *n, prefill_tps=str(v))  # noqa: E731
        near = ["measured with a single launch on one side and no more than 10 % apart"]
        for v, minutes, want in ((108, ((0,), (1,)), near), (108, ((0, 2), (1, 3)), []), (111, ((0,), (1,)), [])):
            two = prompt("mlx-swift", v, minutes[0]), prompt("llama.cpp", 100, minutes[1])
            self.assertEqual(board.not_ranked("mac", LONG, *two, "prefill_tps"), want)
            self.assertEqual(board.order("mac", LONG, *two, "prefill_tps"), None if want else (0, board.SAME_BITS))
        self.assertEqual(why("mac", app("mac", "mlx-swift", 43), app("mac", "llama.cpp", 40, (1,))), [])
        # a phone of a device lab is the same model of phone, and needs two launches as well
        lab = board.IPHONE_17_PRO + " (DDP iphone17pro-1)"
        for minutes, want in ((((0,), (1,)), [single]), (((0, 2), (1, 3)), [])):
            two = [app("ios", arm, v, m, device=lab) for arm, v, m in zip(("mlx-swift", "llama.cpp"), (40, 20), minutes)]
            self.assertEqual(why("ios", *two), want)
            self.assertEqual(board.order("ios", LONG, *two) is None, bool(want))
        # a second launch without a counted pass is none: its replies failed, or only its first pass is there
        for plat, arms, device in (("mac", ("litert-lm-cpu", "onnxruntime-genai-cpu"), "Mac16,9"), ("ios", ("mlx-swift", "llama.cpp"), board.IPHONE_17_PRO)):
            for passes, extra in ((4, {"text_check": "FAIL:reply-empty"}), (1, {})):
                two = [(arm, board.arm_row([row(plat, arm, LONG, n == 0, v, timestamp=f"2026-12-23T01:{m:02d}:{n:02d}Z",
                                                **{**FOUR, "device": device, **(extra if m > 1 and n else {})})
                                            for m in (i, i + 2) for n in range(4 if m < 2 else passes)])) for i, (arm, v) in enumerate(zip(arms, (40, 20)))]
                self.assertEqual([len(a["launches"]) for _, a in two], [1, 1], (plat, passes))
                self.assertIsNone(board.order(plat, LONG, *two), (plat, passes))
        # a launch that ended badly is none
        self.assertEqual(app("mac", "mlx-swift", 40, (0, 2), run_flags="engine-exit-1")[1]["launches"], [])
        # a model of 12 GB or more: in turns that change direction, on the GPU too
        large = {"model_id": "unsloth/Qwen3.8-27B-GGUF/UD-Q4_K_M", "model_file": "Qwen3.8-27B-UD-Q4_K_M.gguf"}
        for other, minutes, ok in (("mlx-swift", (0, 9), False), ("mlx-swift", (1, 2), True)):
            two = app("mac", other, 30, minutes), app("mac", "llama.cpp", 20, (0, 3) if ok else (10, 12), **large)
            self.assertEqual(any("12 GB" in w for w in why("mac", *two)), not ok)
            self.assertEqual(board.order("mac", LONG, *two) is None, not ok)
        self.assertIsNone(board.order("mac", LONG, (two[0][0], dict(two[0][1], campaign="another")), two[1]))
        # what a hot machine may have cost the slower side is known on a Mac's GPU: a lead over it stands, on an iPhone none does
        for plat, v, want in (("mac", 36, None), ("mac", 38, 0), ("ios", 90, None)):
            two = app(plat, "mlx-swift", v, (0, 9)), app(plat, "llama.cpp", 20, (10, 12), **large)
            got, notes = board.order(plat, LONG, *two), board.order_notes(plat, LONG, *two, "decode_tps", files=False)
            self.assertEqual((got and got[0], any("12 GB" in w for w in why(plat, *two))), (want, want is None), (plat, v))
            self.assertEqual([n.startswith("the runs did not take turns") for n in notes], [] if want is None else [True])
        self.assertEqual(board.about_the_same("mac", LONG, app("mac", "mlx-swift", 20.2, (0, 9)), app("mac", "llama.cpp", 20, (10, 12), **large)), "")
        # a file that no list names: by what its record says, and the same turns where nothing does
        size = "the size of a model file is not known, and a large one heats the machine, and these were not measured in turns that change direction"
        for says, heavy in (({"model_disk_mb": "40000"}, True), ({"model_disk_mb": "1561"}, False), ({"model_bytes": "40000000000"}, True), ({}, None)):
            file = {"model_id": "org/Another-70B-GGUF", "model_file": "Another-70B.gguf", "model_disk_mb": "", **says}
            for minutes, turns in (((1, 2), True), ((10, 12), False)):
                pair = app("mac", "mlx-swift", 30, (0, 3), **file), app("mac", "llama.cpp", 20, minutes, **file)
                self.assertIs(board._heavy("mac", pair[1]), heavy, says)
                found = why("mac", *pair)
                self.assertEqual([any(w.startswith(size) for w in found), any("12 GB" in w for w in found)], [heavy is None and not turns, heavy is True and not turns], (says, minutes))
                self.assertEqual(board.order("mac", LONG, *pair) is None, heavy is not False and not turns, (says, minutes))
        # the number of weights in a name proves a small file, never a large one
        for name, heavy in (("org/Another-2.6B-GGUF", False), ("org/Another-350M", False), ("org/another-3.5b-it", None), ("org/Another-26B-A4B-it", None), ("org/Another-E2B-it", None),
                            ("org/Another/dynamic_wi4b32_afp32", None), ("org/Another-v1.2B", None)):
            self.assertIs(board._heavy("android", app("android", "llama.cpp-gpu", 40, (0, 3), model_id=name, model_file="", model_disk_mb="")), heavy, name)
        for model, size in (({"onDiskSizeMB": 1561}, 1561), ({"bytes": 2664446977}, 2664.4), ({"onDiskSizeMB": 1561, "bytes": 1}, 1561), ({}, None)):
            self.assertEqual(build_summary.device_row("results/raw/s/1.json", {"metrics": {"coldRun": True}, "model": model}, {})["model_disk_mb"], size, model)

    def test_a_launch_starts_in_the_second_the_last_one_ended(self):
        rows = [row("mac", "mlx-lm", LONG, n == 0, source="runs.jsonl", timestamp=f"2026-12-23T01:00:0{3 * m + n}Z",
                    decode_tps=str(10 * m + n + 1)) for m in range(2) for n in range(4)]
        launches = [x for x in board.launch_rows(rows, rows) if x["cold_run"] == "False"]
        self.assertEqual([[p["decode_tps"] for p in x[board.COUNTED_PASSES]] for x in launches],
                         [["2", "3", "4"], ["12", "13", "14"]])

    def test_a_launch_gives_one_number(self):
        def app(plat, arm, launches, metric="decode_tps", task=LONG, **extra):
            """A number of launches with these counted passes, after a first one; a pass 5 is what comes after the fourth value. On Windows
            the passes of a launch carry one time, elsewhere each its own."""
            rows = [row(plat, arm, task, n == 0, minute=m, **{**FOUR, **({"launch_pass": str(n + 1), "counted_pass": str(len(passes) + 1), "source": "one.jsonl"} if plat == "windows" else {}), metric: str(v),
                                                                 "timestamp": f"2026-12-23T01:{m:02d}:{0 if plat == 'windows' else n:02d}Z", **extra})
                    for m, passes in enumerate(launches) for n, v in enumerate((9000 if metric == "ttft_ms" else 1, *passes))]     # the first pass is the slow one
            return arm, board.arm_row(rows)
        steady = lambda v: [(v, v, v)] * 3  # noqa: E731
        warm_windows = patch.dict(board.REGIME, windows="warm")
        warm_windows.start()
        self.addCleanup(warm_windows.stop)
        # the middle one of the launches' middle passes, never one middle over all passes: 104.6, not 107.05; the ends are the launches'
        two = [(102, 102.1, 108), (107, 107.1, 107.2)]
        for plat, arms in (("mac", ("mlx-swift", "llama.cpp")), ("ios", ("mlx-swift", "llama.cpp")), ("linux", ("litert-lm-cpu", "llama.cpp")),
                           ("windows", ("litert-lm-gpu", "llama.cpp-gpu"))):
            for metric, key in (("decode_tps", "warm"), ("prefill_tps", "prefill"), ("ttft_ms", "ttft")):
                extra = {"first_step_ms": ""} if metric == "prefill_tps" else {}
                a = app(plat, arms[1], two, metric, **extra)[1]
                self.assertAlmostEqual(a[key], 104.6, msg=(plat, metric))
                self.assertEqual((a["ranges"][metric], a["launches"][1:] and len(a["launches"])), ([102.1, 107.1, 6], 2), (plat, metric))
                # one launch: its counted passes
                self.assertEqual(app(plat, arms[1], [(103, 101, 102)], metric)[1]["ranges"][metric], [101, 103, 3])
            self.assertIsNone(board.order(plat, LONG, app(plat, arms[1], two), app(plat, arms[0], steady(100))))
        self.assertAlmostEqual(app("mac", "llama.cpp", two, "prefill_tps")[1]["prefill_ordered"], 104.6)
        self.assertEqual(board.order("mac", LONG, app("mac", "llama.cpp", [(105, 106, 111), (107, 107.1, 107.2)]), app("mac", "mlx-swift", steady(100))),
                         (0, board.SAME_BITS))
        # a pass after the fourth counts for nothing; more than 5 % faster than the middle of 2 to 4, it says the launch was still rising
        for last, words in ((109, False), (109.3, True), (90, False)):
            for plat, arms in (("mac", ("mlx-swift", "llama.cpp")), ("windows", ("litert-lm-gpu", "llama.cpp-gpu"))):
                for metric, passes in (("decode_tps", (103, 104, 107, last)), ("ttft_ms", tuple(104 / v * 104 for v in (103, 104, 107, last)))):
                    a = app(plat, arms[1], [passes] * 3, metric, first_step_ms="", harness_stamp="r-protocol-r4")
                    self.assertAlmostEqual(a[1]["warm" if metric == "decode_tps" else "ttft"], 104)
                    self.assertEqual((a[1]["ranges"][metric][2], list(a[1]["rising"])), (9, [metric] if words else []), (last, metric))
                    beside = app(plat, arms[0], steady(60 if metric == "decode_tps" else 200), metric, first_step_ms="", harness_stamp="r-protocol-r4")
                    self.assertEqual(board.not_ranked(plat, LONG, a, beside, metric), [])        # it is ahead, and faster still
                    self.assertEqual(board.order(plat, LONG, a, beside, metric), (0, board.SAME_BITS), (plat, metric, last))
                    said = board.order_words(plat, LONG, a, beside, metric, names=("A", "B"))
                    self.assertEqual(said, "A is faster (same bits)" + "; A was still getting faster; it was faster all the same" * words)
                    # behind, it could have been the faster one
                    beside = app(plat, arms[0], steady(200 if metric == "decode_tps" else 60), metric, first_step_ms="", harness_stamp="r-protocol-r4")
                    self.assertEqual(any("still rising" in w for w in board.not_ranked(plat, LONG, a, beside, metric)), words)
                    self.assertEqual(board.order(plat, LONG, a, beside, metric) is None, words, (plat, metric, last))
        # it is the middle one of the launches that says so, not one of them
        self.assertEqual(app("windows", "llama.cpp-gpu", [(100, 100, 100, v) for v in (120, 101, 102)])[1]["rising"], {})
        for plat in ("windows", "mac"):
            self.assertAlmostEqual(app(plat, "llama.cpp-gpu", [(100, 100, 100, v) for v in (120, 110, 102)])[1]["rising"]["decode_tps"], 10)
        # five passes a launch are the state of four
        self.assertEqual({app("windows", "llama.cpp-gpu", [p] * 3)[1]["warm_state"] for p in ((9, 9, 9), (9, 9, 9, 9))}, {FULL})
        # Linux: its starts count, not the passes of one; Windows: three launches a side
        single, few = "one side has a single launch, and here one launch a side gave false orders", "one side has fewer than 3 launches"
        for plat, arms, n, want in (("linux", ("litert-lm-cpu", "llama.cpp"), 1, single), ("linux", ("litert-lm-cpu", "llama.cpp"), 2, ""),
                                    ("windows", ("litert-lm-gpu", "llama.cpp-gpu"), 2, few), ("windows", ("litert-lm-gpu", "llama.cpp-gpu"), 3, "")):
            pair = app(plat, arms[0], steady(40)[:n]), app(plat, arms[1], steady(20))
            self.assertEqual(board.not_ranked(plat, LONG, *pair), [want] if want else [], (plat, n))
            self.assertEqual(board.order(plat, LONG, *pair) is None, bool(want))
        # ExecuTorch's program on a Mac is started for every run
        a = board.arm_row([row("mac", "executorch-mlx", NATIVE, i == 0, 20 + i, i) for i in range(4)])
        self.assertEqual((len(a["launches"]), a["warm"], a["ranges"]["decode_tps"]), (3, 22, [21, 23, 3]))

    def test_the_launch_that_builds_the_cache_is_none_that_an_order_counts(self):
        """It enters no number, and it is none of the three launches a side that an order needs: a row with two others shows its number, where
        no full set of runs stands behind it (test_a_set_that_lost_a_launch_gives_way_to_a_full_one), and has no order."""
        def side(plat, arm, value, launches, built):
            """One pass a launch on Android, five on Windows; the first launch built the engine's cache (built) and read 9."""
            return arm, board.arm_row([
                row(plat, arm, LONG, n == 0, 9 if built and m == 0 else value, timestamp=f"2026-12-23T0{m}:00:00Z", first_ever=str(built and m == 0),
                    **FOUR, **({"launch_pass": str(n + 1), "counted_pass": "5", "source": "one.jsonl"} if plat == "windows" else {}))
                for m in range(launches) for n in range(5 if plat == "windows" else 1)])
        other = side("windows", "llama.cpp-gpu", 20, 3, False)
        for launches, built, counted in ((3, True, 2), (2, False, 2), (4, True, 3), (3, False, 3)):
            a = side("windows", "litert-lm-gpu", 40, launches, built)
            self.assertEqual((a[1]["warm"], len(a[1]["launches"])), (40, counted), (launches, built))
            self.assertEqual(board.not_ranked("windows", LONG, a, other), ["one side has fewer than 3 launches"] if counted < 3 else [], (launches, built))
            self.assertEqual(board.order("windows", LONG, a, other) is None, counted < 3, (launches, built))
        a = side("android", "litert-lm-gpu", 40, 3, True)
        self.assertEqual((a[1]["cold_median"], len(a[1]["launches"])), (40, 2))
        self.assertIsNone(board.order("android", LONG, a, side("android", "llama.cpp-gpu", 20, 3, False)))

    def test_a_set_that_lost_a_launch_gives_way_to_a_full_one(self):
        """Prefer the newest full set of the highest release. A launch that built the cache cannot fill a set."""
        for plat, arm, full in (("android", "litert-lm-gpu", 3), ("android", "litert-lm-cpu", 2), ("windows", "litert-lm-gpu", 3)):
            def runs(day, value, launches, built=0, **extra):
                """One pass a launch on Android, five on Windows; the first `built` launches built the cache."""
                return [row(plat, arm, LONG, n == 0, 9 if m < built else value, timestamp=f"2026-12-{day}T0{m}:00:00Z", campaign=f"results/raw/2026-12-{day}-one", first_ever=str(m < built),
                            **{**FOUR, **({"launch_pass": str(n + 1), "counted_pass": "5", "source": f"{day}.jsonl"} if plat == "windows" else {}), **extra})
                        for m in range(launches) for n in range(5 if plat == "windows" else 1)]

            def shown(*sets):
                a = board.arm_row([r for s in sets for r in s])
                return os.path.basename(a["campaign"])[8:10], a["warm" if plat == "windows" else "cold_median"]
            with self.subTest(arm=arm, plat=plat):
                old, short = runs(20, 30, full), runs(22, 40, full, 1)
                self.assertEqual([shown(old, short), shown(short, old)], [("20", 30)] * 2)         # one launch is out: no full set
                self.assertEqual(shown(old, runs(22, 40, full + 1, 1)), ("22", 40))                 # enough are left
                self.assertEqual([shown(short), shown(runs(20, 30, full - 1), short)], [("22", 40)] * 2)     # none is full: the newest
                # neither an older file nor an older release comes back
                self.assertEqual(shown(runs(20, 30, full, model_file="other.bin"), short), ("22", 40))
                self.assertEqual(shown(runs(20, 30, full, engine_version="v0.20.1"), runs(22, 40, full, 1, engine_version="v0.21.0")), ("22", 40))
                # a full set whose replies failed stays: the reader has to see that
                self.assertEqual(shown(old, runs(22, 40, full + 1, 1, text_check="FAIL:empty")), ("22", None))

    def test_a_phones_cpu_needs_the_same_cores_and_its_makers_threads(self):
        """2026-12-23: in a sitting made from an S26's own runs, "llama.cpp is faster" became "LiteRT-LM is faster" without a word
        when llama.cpp was held on the small cores (taskset 0f) or ran with -t 1. Both stood in its records."""
        INT4, Q4 = FOUR["model_file"], "m-Q4_K_M.gguf"

        def side(arm, value, minutes, mask="none", threads=None, plat="android"):
            threads = threads if threads is not None else "4" if arm.startswith("llama") else "8" if arm.startswith("exec") else "default"
            return arm, board.arm_row([
                row(plat, arm, NATIVE, False, value + i, timestamp=f"2026-12-23T01:{m:02d}:00Z", model_id=FOUR["model_id"], campaign="one",
                    model_file=INT4 if arm.startswith("litert") else Q4, cpu_capped="true", cpu_cap_drop_pct="12", cpu_cap_start_drop_pct="0",
                    harness_stamp="cli+llama-bench-d1024", device="SM-S942Q", cpu_mask=mask, cpu_threads=threads)
                for i, m in enumerate(minutes)])

        def why(ours={}, rival={}, arms=("litert-lm-cpu", "llama.cpp")):
            two = side(arms[0], 40, (0, 10), **ours), side(arms[1], 20, (5, 9), **rival)
            found = [(w, *words) for w, *words in board.unlike("android", NATIVE, *two)]
            self.assertEqual(found, [(w, b, a) for w, a, b in board.unlike("android", NATIVE, *reversed(two))])   # neither side is spared
            if found:
                self.assertIsNone(board.order("android", NATIVE, *two))
            return found
        cores, threads = "not started on the same cores", "not the number of threads its maker names for a phone"
        self.assertEqual(why(), [])
        self.assertEqual(why({"mask": "f0"}, {"mask": "f0"}), [])          # the Pixel 8a's middle four, on both sides
        self.assertEqual(why({}, {"mask": "f"}), [(cores, "no core mask", "core mask f")])
        self.assertEqual(why({"mask": "7c"}, {"mask": "3c"}), [(cores, "core mask 7c", "core mask 3c")])
        self.assertEqual(why({"mask": "f0"}), [(cores, "core mask f0", "no core mask")])
        # LiteRT-LM chose its own cores, and the record shows it: our mask did not count there, whatever the other side has
        for picked in ("none, picked 4-8", "f0, picked 4-8"):
            for rival in ("none", "f0"):
                self.assertEqual(why({"mask": picked}, {"mask": rival}), [])
        # a record that does not show it is compared as any other; so is a row of which one launch does not show it
        self.assertEqual(why({"mask": "none"}, {"mask": "f0"}), [(cores, "no core mask", "core mask f0")])
        shown, silent = side("litert-lm-cpu", 40, (0,), mask="none, picked 4-8"), side("litert-lm-cpu", 40, (10,))
        mixed = dict(shown[1], cpu_masks=shown[1]["cpu_masks"] + silent[1]["cpu_masks"])
        self.assertEqual(list(board._cores_and_threads((shown[0], mixed), side("llama.cpp", 20, (5, 9), "f0"))), [(cores, "no core mask", "core mask f0")])
        for held in ("none, ran on 0-3",):
            for both in (False, True):
                arms = ("executorch-xnnpack", "llama.cpp") if both else ("litert-lm-cpu", "llama.cpp")
                self.assertEqual(why({"mask": held} if both else {}, {"mask": held}, arms),
                                 [("an engine ran on other cores than the bench gave it", "ran on 0-3" if both else "", "ran on 0-3")])
        # each engine's own number, on whichever side
        self.assertEqual(why({}, {"threads": "1"}), [(threads, "", "1 thread")])
        self.assertEqual(why({"threads": "8"}), [(threads, "8 threads", "")])
        self.assertEqual(why({"threads": "4"}), [])
        self.assertEqual(why({}, {"threads": "default"}), [(threads, "", "no number of threads")])
        self.assertEqual(why({"threads": "9"}, {}, ("executorch-xnnpack", "llama.cpp")), [(threads + " or the one a trial of ours chose there", "9 threads", "")])
        self.assertEqual(why({}, {}, ("onnxruntime-genai-cpu", "llama.cpp")), [])
        self.assertEqual(why({"threads": "4"}, {}, ("onnxruntime-genai-cpu", "llama.cpp")), [(threads, "4 threads", "")])
        # an older row that does not say is not held to it; one of a runner that names both is, on whatever day
        for silent in ("", "not recorded"):
            for ours, rival, want in (({"threads": silent}, {}, ("the number of threads was not recorded", "threads not recorded", "")),
                                      ({}, {"mask": silent}, ("the cores were not recorded", "", "cores not recorded"))):
                self.assertEqual(why(ours, rival), [want] if silent else [])
        # a processor of another kind, or a phone whose programs cannot bind a core, is not asked
        self.assertEqual([w for w, *_ in board.unlike("android", NATIVE, side("litert-lm-gpu", 40, (0, 10)), side("llama.cpp-gpu", 20, (5, 9), "f", "6"))], [])

    def test_executorch_uses_the_thread_count_of_the_phone(self):
        for phone, want in (("SM-S942Q", "8"), ("Pixel 8a", "4"), ("another", "4")):
            for n in ("4", "8"):
                with self.subTest(phone=phone, n=n):
                    one = "executorch-xnnpack", dict(device=phone, cpu_threads=[n], cpu_masks=["none"])
                    other = "llama.cpp", dict(device=phone, cpu_threads=["4"], cpu_masks=["none"])
                    reasons = list(board._cores_and_threads(one, other))
                    self.assertEqual(bool(reasons), n != want)
                    if reasons and phone == "SM-S942Q":
                        self.assertIn("trial", reasons[0][0])

    def test_the_summary_says_how_a_phone_cpu_run_was_started(self):
        def said(runtime="llama.cpp", system="Android", soc="Tensor G4", **conditions):
            return build_summary.cpu_setup_of({"runtime": runtime, "device": {"systemName": system, "soc": soc}, "conditions": conditions})
        clock = {"policy0": {"cpus": "0-5"}, "policy6": {"cpus": "6-7"}}
        cli = "LD_LIBRARY_PATH=/x ./llama-cli -m m.gguf -t 4 -c 2048 -tb 8"
        self.assertEqual(said(cpuAffinity="none", cpusAllowedList="0-7", cpuMaxFreqMHz=clock, engineCommand=cli), ("none", "4"))
        self.assertEqual(said(cpuAffinity="taskset 0f", cpusAllowedList="0-3", cpuMaxFreqMHz=clock, engineCommand=cli), ("f", "4"))
        self.assertEqual(said(cpuAffinity="none", cpusAllowedList="0-3", cpuMaxFreqMHz=clock), ("none, ran on 0-3", ""))
        self.assertEqual(said(cpuAffinity="taskset f0", cpusAllowedList="0-7", cpuMaxFreqMHz=clock), ("f0, ran on 0-7", ""))
        # LiteRT-LM picks its cores on Google's chips (a Pixel 9 without a mask: 4-7), and takes 4 threads where no number is named
        self.assertEqual(said("litert-lm-cpu", cpuAffinity="none", cpusAllowedList="4-7", cpuMaxFreqMHz=clock,
                              engineCommand="./litert_lm_main --backend=cpu"), ("none, picked 4-7", "default"))
        self.assertEqual(said("litert-lm-cpu", cpuAffinity="taskset f0", cpusAllowedList="4-6", cpuMaxFreqMHz=clock), ("f0, picked 4-6", ""))
        # on any other chip it does not, so there somebody else held it on these cores
        self.assertEqual(said("litert-lm-cpu", soc="SM8850", cpuAffinity="none", cpusAllowedList="0-3", cpuMaxFreqMHz=clock), ("none, ran on 0-3", ""))
        for shows_nothing in ({}, {"cpusAllowedList": "0-7"}):       # no list, or the cores that every program has
            self.assertEqual(said("litert-lm-cpu", cpuAffinity="none", cpuMaxFreqMHz=clock, **shows_nothing), ("none", ""))
        # a run of two launches names a command for each; ExecuTorch says itself how many it took
        self.assertEqual(said(cpuAffinity="none", launches=[{"engineCommand": "./llama-bench -t 4"}, {"engineCommand": "./llama-bench -t 1"}]),
                         ("none", "1 / 4"))
        self.assertEqual(said(cpuAffinity="none", engineCommand="./a -t 4 ; ./a -p 1"), ("none", "4 / default"))
        self.assertEqual(said("executorch-xnnpack", cpuAffinity="taskset f0", cpusAllowedList="4-7", cpuThreads=9,
                              engineCommand="./llama_main --model_path=m.pte"), ("f0", "9"))
        self.assertEqual(said(), ("", ""))
        self.assertEqual(said(cpuSetupForm=1), ("not recorded", "not recorded"))
        self.assertEqual(said(cpuSetupForm=1, cpuAffinity="none", engineCommand=cli), ("none", "4"))
        self.assertEqual(said(system="macOS", cpuAffinity="none", engineCommand=cli), ("", ""))
        # a computer's processor has the number that its record names, and no mask
        for runtime, system, conditions, threads in (("litert-lm-cpu", "Windows", {"threads": 4}, "4"), ("llama.cpp", "Windows", {"threads": "engine default"}, "default"),
                                                     ("litert-lm-cpu", "Windows", {}, ""), ("litert-lm-gpu", "Windows", {"threads": 4}, ""), ("llama.cpp", "Linux", {"cpuThreads": 8}, "8"),
                                                     ("onnxruntime-genai-cpu", "macOS", {"threads": "engine default"}, "default"), ("litert-lm-cpu", "iOS", {"threads": 4}, "")):
            self.assertEqual(said(runtime, system=system, **conditions), ("", threads), (runtime, system, conditions))

    def test_android_heat_on_the_gpu_and_npu(self):
        for place in ("gpu", "npu"):
            one = cell("android", "litert-lm-" + place, (50, 50, 50), NATIVE, pass_state=FIRST, thermal_initial="nominal")
            for initial, final, reason in (("moderate", "moderate", "did not start"), ("severe", "severe", "did not start"), ("unknown", "nominal", "did not start"),
                                           ("", "", ""), *(("nominal", h, "") for h in ("light", "moderate", "severe", "critical", "shutdown"))):
                other = cell("android", "llama.cpp-" + place, (10, 10, 10), NATIVE, pass_state=FIRST,
                             thermal_initial=initial, thermal_final=final)
                with self.subTest(place=place, initial=initial, final=final):
                    words = board.order_words("android", NATIVE, one, other)
                    self.assertEqual(bool(board.order("android", NATIVE, one, other)), not reason, words)
                    self.assertIn(reason or (final and f"heat at the end: {final}"), words)

    def test_a_phones_cpu_needs_five_things(self):
        INT4, Q4 = FOUR["model_file"], "m-Q4_K_M.gguf"

        def side(arm, file, minutes=(5, 9), starts=(0, 0), values=(20, 21), sitting="one", day="2026-12-23",
                 plat="android", stamp="cli+llama-bench-d1024", device="SM-S942Q", **extra):
            """One warm run of the protocol task per launch; starts: the clock ceiling at each start, % below the maximum."""
            return arm, board.arm_row([
                row(plat, arm, NATIVE, False, v, timestamp=f"{day}T01:{m:02d}:00Z", campaign=sitting,
                    model_id=FOUR["model_id"], model_file=file,
                    cpu_capped="true", cpu_cap_drop_pct="12", cpu_cap_start_drop_pct="" if s is None else str(s),
                    harness_stamp=stamp, device=device, **extra) for v, m, s in zip(values, minutes, starts)])

        def why(rival, ours=side("litert-lm-cpu", INT4, (0, 10), values=(40, 41)), plat="android"):
            return [w for w, *_ in board.unlike(plat, NATIVE, ours, rival)]
        self.assertEqual(why(side("llama.cpp", Q4)), [])
        # 1: one sitting, in turns, two launches a side
        blocks = "not measured in turns that change direction"
        three = lambda arm, m: side(arm, INT4, m, (0, 0, 0), (20, 21, 22))  # noqa: E731
        self.assertEqual(why(three("llama.cpp", (5, 9, 25)), three("litert-lm-cpu", (0, 10, 20))), [])   # A B B A A B
        self.assertEqual(why(side("llama.cpp", Q4, (5, 15))), [blocks])                            # A B A B: always after A
        self.assertEqual(why(side("llama.cpp", Q4), side("litert-lm-cpu", INT4, (0, 10, 20, 30), (0,) * 4, (40,) * 4)),
                         [blocks])                                                                 # A B B A A A
        self.assertEqual(why(side("llama.cpp", Q4, (15, 25))), [blocks])                           # A A B B
        self.assertEqual(why(side("llama.cpp", Q4, sitting="two", day="2026-12-22")), ["measured on different days"])
        self.assertEqual(why(side("llama.cpp", Q4, sitting="two")), ["measured in different sessions"])
        self.assertEqual(why(side("llama.cpp", Q4, (5,))), ["one side has a single launch"])       # A B A
        # 2: free at the start, and recorded; how far it fell during the launch is no condition
        self.assertEqual(why(side("llama.cpp", Q4, starts=(0, 5))), [])
        self.assertEqual(why(side("llama.cpp", Q4, starts=(0, 6))), ["the processor's clock was already lowered at the start"])
        self.assertEqual(why(side("llama.cpp", Q4, starts=(0, None))), ["the processor's clock at the start was not recorded"])
        # 3: the same before the counted pass (test_not_ranked_names_every_reason), and the reply after the prompt
        self.assertEqual(why(side("llama.cpp", Q4, stamp="cli")), ["the reply did not start at the same place"])
        self.assertEqual(board.unlike("android", NATIVE, side("litert-lm-cpu", INT4, (0, 10)),
                                      side("executorch-xnnpack", Q4, stamp="cli"), "prefill_tps")[1:], [])
        # a lab phone holds its clock down: alike on both sides within 2 points, in one job, which runs on one phone
        jobs = lambda *found: patch.object(board, "_lab_jobs", lambda a: found[0] if a["warm"] > 30 else found[-1])  # noqa: E731
        one_job = jobs({"job 1"})
        one_job.start()
        self.addCleanup(one_job.stop)
        lab = "SM-S942U1 (DDP m1q-36)"
        ours = side("litert-lm-cpu", INT4, (0, 10), (28.3, 28.3), (40, 41), device=lab)
        self.assertEqual(why(side("llama.cpp", Q4, starts=(28.3, 30.3), device=lab), ours), [])
        for starts in ((28.3, 30.4), (26.2, 28.3)):
            self.assertEqual(why(side("llama.cpp", Q4, starts=starts, device=lab), ours),
                             ["the lab phone did not hold the processor's clock alike"])
        self.assertEqual(why(side("llama.cpp", Q4, starts=(28.3, None), device=lab), ours),
                         ["the processor's clock at the start was not recorded"])
        for found in (({"job 1"}, {"job 2"}), ({"job 1", "job 2"},), (set(), set()), ({None},)):
            with jobs(*found):
                self.assertEqual(why(side("llama.cpp", Q4, starts=(28.3, 30.3), device=lab), ours),
                                 ["not known to be measured inside one job on one phone of the lab"], found)
        # only where both ran on the processor; an iPhone's bare arms run on the GPU
        self.assertEqual(why(side("llama.cpp-gpu", Q4, (15, 25), (None, None), sitting="two")), [])
        # an iPhone shows no ceiling: its record is the heat state, and a launch there is known by its cold first pass
        def iphone(arm, minutes, heat="nominal"):
            return arm, board.arm_row([row("ios", arm, NATIVE, cold, 20 + m, timestamp=f"2026-12-23T01:{m:02d}:{s:02d}Z",
                                           thermal_initial=heat) for m in minutes for s, cold in ((0, True), (9, False), (18, False))])
        first = iphone("litert-lm-cpu", (0, 10))
        self.assertEqual(why(iphone("llama.cpp-cpu", (5, 9)), first, "ios")[1:], [])
        self.assertEqual(why(iphone("llama.cpp-cpu", (5, 15)), first, "ios")[1:], [blocks])
        self.assertEqual(why(iphone("llama.cpp-cpu", (5,)), first, "ios")[1:], ["one side has a single launch"])
        for heat in ("fair", ""):
            self.assertEqual(why(iphone("llama.cpp-cpu", (5, 9), heat), first, "ios")[1:],
                             [f"a launch did not start at the heat state nominal ({heat or 'not recorded'})"])
        self.assertEqual(why(side("mlx-swift", Q4, (15, 25), plat="ios"), side("core-ai", INT4, (0, 10), plat="ios"), "ios"), [])
        # the same start is asked on an iPhone's GPU and Neural Engine too, of the launch and not of its later passes.
        for arm in ("mlx-swift", "core-ai-ane"):
            for heat, want in (("nominal", []), ("", ["a launch did not start at the heat state nominal (not recorded)"]),
                               ("fair", ["a launch did not start at the heat state nominal (fair)"])):
                self.assertEqual([w for w in board.not_ranked("ios", NATIVE, iphone("litert-lm" + "-npu" * arm.endswith("ane"), (0, 10)), iphone(arm, (5, 15), heat)) if "heat" in w], want, (arm, heat))
        self.assertFalse(any("heat" in w for w in board.not_ranked("mac", NATIVE, *[cell("mac", a, (20, 21, 22), NATIVE, thermal_initial="fair")
                                                                                     for a in ("mlx-swift", "core-ai")])))
        # two launches a side are enough here
        self.assertEqual(board.ranks("android", NATIVE, {"a": side("litert-lm-cpu", INT4, (0, 10), values=(40, 41)),
                                                         "b": side("onnxruntime-genai-cpu", INT4)}), {"a": "best"})

    def test_two_versions_start_under_the_same_clock(self):
        def same(a, b, arm="litert-lm-cpu", plat="android", lab=False, sittings=("s", "s")):
            return board.same_start(plat, arm, *({"cpu_start_drops": x, "lab_phone": lab, "campaign": s} for x, s in zip((a, b), sittings)))
        self.assertTrue(same([0, 0], [0, 5]))
        self.assertFalse(same([0, 0], [0, 5.1]))
        self.assertTrue(same([28.3, 28.3], [27, 28.3], lab=True))    # a lab phone holds it down, for both alike
        self.assertFalse(same([28.3, 28.3], [26, 28.3], lab=True))
        self.assertTrue(same([28.3, 28.3], [28.3, 28.3], lab=True, sittings=("s", "t")))
        self.assertTrue(same(None, [30, 30], sittings=("s", "t")))   # not recorded: nothing is said against the pair
        self.assertTrue(same(None, [28.3, 28.3], lab=True))          # on a lab phone within one sitting only
        self.assertFalse(same(None, [28.3, 28.3], lab=True, sittings=("s", "t")))
        self.assertTrue(same([0, 0], [30, 30], "litert-lm-gpu"))
        self.assertTrue(same([0, 0], [30, 30], plat="mac"))

    def test_python_prompt_time_cannot_rank_first_text(self):
        old = "mlx-lm-mac-v1-2026-12-23"
        current = prompt_clock.OUR_CLOCK_IN_PYTHON

        def python(stamp, ms):
            return cell("mac", "mlx-lm", [ms] * 3, LONG, metric="ttft_ms", harness_stamp=stamp, ttft_how="timed")

        app = cell("mac", "mlx-swift", [300] * 3, LONG, metric="ttft_ms", harness_stamp="2026-07-30-protocol-r4")
        for stamp in (old, old + "-protocol-r4", ""):
            for rival in (python(old, 300), app):
                args = "mac", LONG, python(stamp, 50), rival, "ttft_ms"
                self.assertIsNone(board.order(*args))
                self.assertEqual(board.by_numbers(*args), ("open", None, False))
                self.assertIn(prompt_clock.NO_START, board.not_ranked(*args))
        mixed = board.arm_row([row("mac", "mlx-lm", LONG, i % 4 == 0, minute=i, harness_stamp=stamp, ttft_ms=ms, **FOUR)
                               for i, (stamp, ms) in enumerate([(old, "30")] * 4 + [(current, "50")] * 4)])
        self.assertEqual(mixed["ttft"], 50)
        self.assertEqual(board.order("mac", LONG, ("mlx-lm", mixed), app, "ttft_ms"), (0, board.SAME_BITS))

        # The same late start on another runtime, even if its stamp normally means the app clock.
        late = cell("mac", "llama.cpp", [50] * 3, LONG, metric="ttft_ms", harness_stamp="x-protocol-r4",
                    ttft_clock=prompt_clock.PACKAGE_PROMPT)
        args = "mac", LONG, late, app, "ttft_ms"
        self.assertIn(prompt_clock.NO_START, board.not_ranked(*args))
        self.assertEqual(board.by_numbers(*args), ("open", None, False))
        self.assertIsNone(board.order(*args))
        self.assertEqual(mixed["ttft_clock"], prompt_clock.FIRST_TEXT)

    def test_the_two_packages_of_mlx_are_one_runtime(self):
        """The faster one is compared for a model that the table names, else the Swift package. The other row stays, says so, and is in no order."""
        def line(model, swift, python, ours=40):
            file = {"model_id": f"mlx-community/{model}-4bit", "model_file": ""}
            return {"swift": cell("mac", "mlx-swift", [swift] * 3, LONG, **file), "ours": cell("mac", "litert-lm", [ours] * 3, LONG),
                    "python": cell("mac", "mlx-lm", [python] * 3, LONG, engine_version="0.32.5", engine_artifact="mlx 0.32.5 + mlx-metal 0.32.5 + mlx-lm 0.32.2 (libmlx.dylib sha256:0b81)",
                                   **{**file, "model_file": "7" * 40})}
        slower = "a slower form of MLX (its {} package); the comparison reads its {} package"
        other = "another form of MLX (its Python package); for this model the comparison reads its Swift package"
        for model, swift, python, out, words in (("Qwen3-0.6B", 50, 60, "swift", slower.format("Swift", "Python")), ("Qwen3-0.6B", 60, 50, "python", slower.format("Python", "Swift")),
                                                 ("gemma-4-e2b-it", 50, 60, "python", other), ("gemma-4-e2b-it", 60, 50, "python", other)):
            got = board.read_files("mac", LONG, line(model, swift, python))
            self.assertEqual({k: a.get("other_file", "") for k, (_, a) in got.items() if a.get("other_file")}, {out: words}, (model, swift, python))
            rest = ({"swift", "python"} - {out}).pop()
            self.assertIsNotNone(board.order("mac", LONG, got["ours"], got[rest]))
            for other_one in ("ours", rest):
                self.assertIsNone(board.order("mac", LONG, got[other_one], got[out]))
                self.assertIn(words, board.not_ranked("mac", LONG, got[other_one], got[out]))
            self.assertEqual({k: board.ranks("mac", LONG, line(model, swift, python)).get(k) for k in ("ours", out)}[out], None)
            # Both packages stand in the row. The one left out of the colours names the package read.
            marked = board.row_marks("mac", LONG, got)
            self.assertNotIn(out, marked.marks)
            self.assertIn((words, words), marked.notes[out])
            self.assertNotIn("not measured the same way", str((marked.note, marked.notes, marked.reasons)))
            self.assertEqual(marked.pairs["ours", out], "numbers")
        # one name, and the form with its own release
        both = line("Qwen3-0.6B", 50, 60)
        self.assertEqual([board.runtime_name(both[k][0]) for k in ("swift", "python")], ["MLX"] * 2)
        self.assertEqual([board.form_name(*both[k]) for k in ("python", "ours")], ["MLX Python mlx-lm 0.32.2", ""])
        self.assertTrue(board.form_name(*both["swift"]).startswith("MLX Swift "))
        # without a row of the Swift package, a form that no line names is in no order either
        alone = {k: v for k, v in line("gemma-4-e2b-it", 50, 60).items() if k != "swift"}
        self.assertEqual(board.read_files("mac", LONG, alone)["python"][1]["other_file"], other)
        for x in board._second_forms(board.SECOND_FORMS_TSV):
            self.assertGreater(float(x["of_seconds"]) / float(x["seconds"]), 1.05, x)

    def test_a_model_folder_named_by_its_commit(self):
        """MLX's Python package writes the commit of the folder it ran. The folder is the repository, and another commit than the one on record is said."""
        repo, commit = "mlx-community/Qwen3-0.6B-4bit", "73e3e38d981303bc594367cd910ea6eb48349da8"
        with patch.object(public_files, "not_public", NOT_PUBLIC):
            self.assertEqual([public_files.not_public(repo, name, "", "2026-12-23") for name in ("", commit, "7" * 40)], ["", "", ""])
        a = {"model_id": repo, "model_sha256": "", "date": "2026-12-23"}
        self.assertEqual([board._other_commit(dict(a, model_file=name)) for name in ("", commit, "a.gguf")], ["", "", ""])
        self.assertEqual(board._other_commit(dict(a, model_file="7" * 40)), "the model folder ran at commit 77777777, and its weights are on record from commit 73e3e38d")

    def test_how_a_page_may_show_two_numbers(self):
        """by_numbers: an order, about the same, one higher by the numbers alone, or open; and whether one more set of runs with both sides would decide it."""
        def step(one, other, plat="mac", metric="decode_tps"):
            found = board.by_numbers(plat, LONG, one, other, metric)
            turned = board.by_numbers(plat, LONG, other, one, metric)
            self.assertEqual((turned[0], turned[1] if turned[1] is None else 1 - turned[1], turned[2]), found)      # the same from both sides
            return found
        number = lambda arm, v, **more: cell("mac", arm, [v - .1, v, v + .1], LONG, **more)  # noqa: E731
        fast, slow, near = number("mlx-swift", 60), number("litert-lm", 40), number("litert-lm", 60.2)
        self.assertEqual([step(fast, slow)[1:], step(fast, near)], [(0, False), ("level", None, False)])
        self.assertIn(step(fast, slow)[0], ("order", "own files"))
        # two sessions, and nobody knows how far two of them lie apart here: the numbers alone say it, by more than the place moves by itself (changed.py)
        later = lambda one, day="2026-12-22", **more: (one[0], dict(one[1], campaign="another", date=day, **more))  # noqa: E731
        with patch.object(board, "_sittings_differ", dict), patch.object(board.changed, "place_limit", lambda *where: 12):
            self.assertEqual([step(fast, later(slow)), step(fast, later(number("litert-lm", 56))), step(fast, later(number("litert-lm", 54)))],
                             [("by the numbers", 0, True), ("open", None, True), ("open", None, True)])     # 60 against 56 and 54: 7 and 11 %
            self.assertEqual(step(fast, later(number("litert-lm", 58))), ("open", None, False))              # 3 %: one more set would not decide it either
            # something known could turn it: a reply that failed, and a fault of the slower side; the same fault of the faster one cannot
            self.assertEqual(step(fast, later(slow, text_fail_n=0, ceiling_fell="the clock's ceiling fell during these launches")), ("open", None, False))
            self.assertEqual(step((fast[0], dict(fast[1], ceiling_fell="the clock's ceiling fell during these launches")), later(slow))[:2], ("by the numbers", 0))
            with unittest.mock.patch.object(board, "_out_of_the_count", lambda *x: True):        # its reply collapsed: no number of that side names anybody
                self.assertEqual(step((fast[0], dict(fast[1], ceiling_fell="the clock's ceiling fell during these launches")), later(slow)), ("open", None, False))
            # a question with a size that covers the gap, one that does not, and one that only says "not measured beside the others"
            for asked, want in (({"times": 1.6, "words": ["x"]}, "open"), ({"times": 1.2, "words": ["x"]}, "by the numbers"), ({"times": None, "words": ["x"]}, "open"),
                                ({"times": None, "words": ["x"], "side": True, "sized": 1}, "by the numbers"), ({"times": None, "words": ["x"], "side": True, "sized": 1.6}, "open")):
                self.assertEqual(step(fast, later(slow, open={"decode_tps": asked}))[0], want, asked)
        with patch.object(board, "_sittings_differ", dict), patch.object(board, "_place_line", lambda *x: None):    # nobody counts this number at the place
            self.assertEqual(step(fast, later(slow)), ("open", None, True))
        # the runs of the two overlap: the numbers name none, however far apart their middles lie
        self.assertEqual(step(number("mlx-swift", 60), cell("mac", "litert-lm", [30, 31, 70], LONG))[:2], ("open", None))
        # every reason that takes an order is of one kind or the other; a state that was not recorded is nothing against a number
        self.assertTrue(all("not timed in the same state (x / y)".startswith(w) or len(w) > 8 for w in board.NOT_SIDE_BY_SIDE if w))

    def test_the_second_pass_alone_on_the_laptop(self):
        """LiteRT-LM's older rows on the Windows laptop's GPU keep the second pass alone. With Qwen3 0.6B the middle one of passes 2 to 4 was up to 1.044 times as fast."""
        def pair(theirs, model="Qwen3-0.6B", **more):
            return [cell("windows", arm, [v, v + .1, v + .2], NATIVE, model_id=f"org/{model}", **more) for arm, v in (("litert-lm-gpu", 100), ("llama.cpp-gpu", theirs))]
        said = "LiteRT-LM's reply is that of the second pass alone: the middle one of passes 2 to 4 was up to 1.044 times as fast"
        for theirs, model, want in ((107, "Qwen3-0.6B", None), (112, "Qwen3-0.6B", 1), (107, "Qwen3-4B", 1), (107, "another-1B", None), (93, "Qwen3-0.6B", 0)):
            got = board.order("windows", NATIVE, *pair(theirs, model))
            self.assertEqual(got and got[0], want, (theirs, model))
            self.assertEqual(said in board.not_ranked("windows", NATIVE, *pair(theirs, model)), want is None, (theirs, model))
        self.assertEqual([board._second_pass_effect("windows", (arm, dict(pair(107)[0][1], names_pass=names)), metric) for arm, names, metric in (
            ("litert-lm-gpu", False, "decode_tps"), ("litert-lm-gpu", True, "decode_tps"), ("litert-lm-gpu", False, "prefill_tps"), ("litert-lm-igpu", False, "decode_tps"),
            ("llama.cpp-gpu", False, "decode_tps"))], [1.044, 1, 1, 1, 1])

    def test_the_words_of_a_number_that_did_not_hold_its_speed(self):
        """"Slowed down" only where the last counted pass is a slow one; an engine that was as fast again by then "did not hold its speed"."""
        for passes, near, kept, which in (((100, 553, 528, 463, 470), 500, "slowed down", "the"), ((100, 600, 463, 560, 555), 555, "did not hold its speed", "a")):
            rows = [row("mac", "mlx-swift", NATIVE, n == 0, v + launch / 100, timestamp=f"2026-12-23T0{launch}:{n:02d}:00Z", **FOUR) for launch in (1, 2, 3) for n, v in enumerate(passes)]
            one, rival = ("mlx-swift", board.arm_row(rows)), cell("mac", "llama.cpp", [near, near + .1, near + .2], NATIVE)
            self.assertRegex(board.slowed_words(one[1], "decode_tps"), f"^one side {kept} during its runs: {which} counted pass is [12]\\d % slower than the pass before it$")
            self.assertIn(board.slowed_words(one[1], "decode_tps"), board.not_ranked("mac", NATIVE, one, rival))
            self.assertRegex(" ".join(board.row_notes("mac", NATIVE, one)), f"The device {kept} during its runs: {which} counted reply is [12]")
            self.assertIn(f"MLX {kept} during its runs, and the order holds", board.order_words("mac", NATIVE, one, cell("mac", "llama.cpp", [200, 200.1, 200.2], NATIVE), names=("MLX", "llama.cpp")))

    def test_a_row_of_the_older_text_says_so(self):
        for tokens, version, want in ((1107, "", ["Its runs read the older version of the text (17 tokens fewer)."]), (1098, "", ["Its runs read the older version of the text."]),
                                      (1124, "noref-2026-10-19", [])):
            one = cell("mac", "mlx-swift", [40] * 3, LONG, prompt_tokens=str(tokens), prompt_version=version)
            self.assertEqual([n for n in board.row_notes("mac", LONG, one) if "older version" in n], want)
        self.assertFalse([n for n in board.row_notes("mac", NATIVE, cell("mac", "mlx-swift", [40] * 3, NATIVE)) if "older version" in n])

    def test_the_makers_package_beside_our_own_build(self):
        """Where the maker's package was measured beside our build, an order against that number has to hold for the size and 10 % more, and says it; where nobody measured it, the row
        says so and keeps its order."""
        base = {**dict.fromkeys(board.fastest_forms.COLUMNS, "-"), "name": "Google's package", "against": "all: v0.21.0", "platform": "mac", "processor": "GPU", "devices": "all",
                "runtime": "litert-lm", "status": "open", "form": "the maker's package", "found": "as the source has it", "source": "results", "checked_on": "2026-12-23", "shows": "engine_artifact~the-package",
                "release": "v0.21.0", "proof": "measured in turns", "id": "package", "joins": "replaces", "source": "https://example.com", "watch": "github:google-ai-edge/LiteRT-LM", "trial": "by hand"}
        ours = cell("mac", "litert-lm", [20, 20.01, 20.02], LONG, model_id="org/Qwen3-0.6B", engine_version="v0.21.0")
        rival = lambda v: cell("mac", "llama.cpp", [v, v + .01, v + .02], LONG, model_id="org/Qwen3-0.6B", engine_version="b13368")  # noqa: E731
        with tempfile.TemporaryDirectory() as folder:
            theirs = cell("mac", "litert-lm", [20, 20.01, 20.02], LONG, model_id="org/Qwen3-0.6B", engine_version="v0.21.0", engine_artifact="the-package 0.21.0")
            for package, times, want in (("faster", f"Qwen3 0.6B @ {LONG}: decode_tps 1.5", {29: None, 32.9: None, 33.4: 1, 15: 0}), ("unpaired", "-", {29: 1, 33.4: 1, 15: 0})):
                path = os.path.join(folder, f"{package}.tsv")
                line = {**base, "package": package, "times": times}
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("\t".join(line) + "\n" + "\t".join(line.values()) + "\n")
                with patch.object(board.fastest_forms, "TABLE", path), patch.object(board, "_build_lacks", lambda plat, one, metric: "our own build" if one[0].startswith("litert") else ""):
                    self.assertFalse([n for n in board.form_notes("mac", LONG, theirs, "decode_tps") if "package" in n])      # a number of the package itself
                    self.assertIsNone(board._package_size("mac", LONG, theirs, "decode_tps"))
                    for v, who in want.items():
                        pair = ours, rival(v)
                        if package == "unpaired":       # nobody measured it: _build_lacks decides
                            self.assertIn("our own build", board.not_ranked("mac", LONG, *pair))
                            self.assertIsNone(board._package_size("mac", LONG, ours, "decode_tps"))
                            continue
                        got = board.order("mac", LONG, *pair)
                        self.assertEqual(got and got[0], who, (package, v))
                        self.assertNotIn("our own build", board.not_ranked("mac", LONG, *pair))
                        if who is None:
                            self.assertTrue([w for w in board.not_ranked("mac", LONG, *pair) if "Google's package" in w], v)
                        notes = [n for n in board.order_notes("mac", LONG, *pair, "decode_tps", ("LiteRT-LM", "llama.cpp")) if "package" in n]
                        self.assertEqual(notes, ["the maker's own package replies 1.5 times as fast as our build here; llama.cpp is ahead even so"] if who == 1 else [], v)

    def test_of_one_set_of_runs_with_both_prompts_the_text_gives_the_number(self):
        def runs(campaign, start, speed, stamp=""):
            return [row("mac", "litert-lm", NATIVE, n == 0, speed, minute=start + n, campaign=campaign, harness_stamp="cli" + stamp) for n in range(4)]

        fill, text, later = runs("one", 10, 80), runs("one", 0, 40, "+text-prompt"), runs("two", 20, 90)
        self.assertEqual([board.arm_row(rows)["warm"] for rows in (fill, fill + text, fill + text + later)], [80, 40, 90])
        self.assertEqual([board.reads_text(board.arm_row(rows)) for rows in (fill, fill + text, fill + text + later)], [False, True, False])

    def test_a_text_without_a_whole_set_takes_no_number_away(self):
        def runs(campaign, start, speed, text=False, n=4, **more):
            return [dict(row("mac", "litert-lm", NATIVE, i == 0, speed + i, minute=start + i, campaign=campaign, model_id=model,
                             harness_stamp="cli" + ("+text-prompt" if text else "")), **more) for i in range(n)]

        for model, experts in (("org/Model-26B-A4B", True), ("org/Model-E4B", False)):
            fill = runs("fill", 20, 80)
            for name, start in (("fill", 30), ("older", 10), ("newer", 30)):
                with self.subTest(model=model, text_in=name):
                    for broken in (dict(n=2), dict(decode_tps=""), dict(first_ever="True")):
                        if (name, experts, "decode_tps" in broken) == ("newer", False, True):
                            continue        # the newest set of runs failed as a whole: the row says so, as after every such set
                        a = board.arm_row(fill + runs(name, start, 40, True, **broken))
                        self.assertEqual((a["warm"], a["warm_n"], board.reads_text(a)), (82, 3, False), broken)
                    a = board.arm_row(fill + runs(name, start, 40, True))
                    whole = name != "older" or experts
                    self.assertEqual((a["warm"], a["warm_n"], board.reads_text(a)), (42, 3, True) if whole else (82, 3, False))
            cut = board.arm_row(runs("fill", 20, 80, n=2) + runs("fill", 30, 40, True, n=2))      # neither is whole
            self.assertEqual((cut["warm"], cut["warm_n"], board.reads_text(cut)), (41, 1, True))

    def test_windows_package_cache_modes_never_share_a_number(self):
        def runs(name, start, speed, stamp):
            return [row("windows", "litert-lm-cpu", LONG, n == 0, speed, minute=start + m, campaign=name, engine_version="v0.21.0",
                        harness_stamp="cli+package" + stamp, launch_pass=str(n + 1), counted_pass="4", source="one.jsonl", **FOUR)
                    for m in range(3) for n in range(4)]

        off = runs("before", 0, 20, "")
        for folder in ("before", "after"):
            kept = runs(folder, 3, 80, "+weight-cache-kept")
            for r in kept[4:]:
                r.update(harness_stamp="cli+package", run_settings="CPU weight cache=loaded")
            both = off + kept
            self.assertEqual([board.arm_row(s)["warm"] for s in board._sets(both)], [80, 20])
            self.assertEqual(board.arm_row(both)["warm"], 80)
            import regression_watch
            self.assertEqual(regression_watch.point_of(both)["way"]["CPU weight cache"], "loaded")
            self.assertEqual(board.other_sets(kept, both), {})
            for state in ("built", "absent", None):
                failed = [dict(r, run_settings="CPU weight cache=" + state if state else "", first_ever="True") for r in kept[:4]]
                for read in (board.cell_row, board.history_row):
                    self.assertIsNone(read(failed)["warm"])
            cell = {"raw_path": folder, "platform": "windows", "device": "FIXTURE-WINDOWS", "arm": "litert-lm-cpu", "model_id": FOUR["model_id"],
                    "artifact_file": FOUR["model_file"], "task": LONG, "context_tokens": "2048", "engine": "v0.21.0"}
            (_, selected), = pair_orders.of_page([cell], both)
            self.assertEqual(selected, kept)
            for task in (SHORT, NATIVE):
                files = [dict(r, model_id="litert-community/Qwen3-1.7B", task=task,
                              model_file="Qwen3_1.7B.litertlm" if r in kept else "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm") for r in both]
                shown = board.cell_row(files)
                self.assertEqual((shown["model_file"], shown["warm"], shown["package"]), ("Qwen3_1.7B.litertlm", 80, "on"))

    @patch.object(board, "_pin", lambda platform, runtime: "v0.22.0")
    def test_windows_package_with_the_cache_kept_before_two_other_choices(self):
        import compare
        import regression_watch
        import same_way
        import sitting_facts

        campaign = "results/raw/2026-12-24-windows-package-fixture"
        def runs(turn, stamp, speed, folder=campaign):
            return [row("windows", "litert-lm-cpu", NATIVE, n == 1, speed, minute=3 * m + turn, campaign=folder,
                        engine_version="v0.21.0", harness_stamp=stamp, launch_pass=str(n), counted_pass="4",
                        source=stamp + ".jsonl", first_step_ms=str(speed), **FOUR) for m in range(3) for n in range(1, 5)]

        for when in (0, 2):
            kept = runs(when, "cli+package+weight-cache-kept", 60)
            own = runs(1, "cli", 40)
            for folder in (campaign, campaign + "-off"):
                off = runs(2 - when, "cli+package", 80, folder)
                rows = sorted(kept + off + own, key=lambda r: r["timestamp"])
                self.assertEqual(len(board._sets(rows)), 3)
                self.assertEqual(board.program_rows(rows), kept)
                self.assertEqual(list(board.one_sitting(rows).values()), [kept])
                self.assertEqual(board.other_sets(kept, rows), {})
                self.assertEqual(board.program_rows(kept[:8] + off + own), off)
                self.assertEqual(board.program_rows(kept[:8] + off[:8] + own), own)
                a = compare.warm_arm(rows)
                self.assertEqual((a["warm"], a["warm_n"], a["package"]), (60, 3, "on"))
                self.assertIn("litert-lm-api v0.21.0", board.beside_words(a, "warm"))
                self.assertIn("litert-lm-api v0.21.0", board.form_name("litert-lm-cpu", a))
                steps = prompt_clock.FirstSteps(rows, board.pass_state, bench_common.logical_model)
                self.assertEqual([steps.median(group[1]) for group in (kept, off, own)], [60, 80, 40])
                point = regression_watch.point_of(rows)
                self.assertEqual(point, regression_watch.point_of(kept))
                self.assertIn("weight cache", same_way.reason(regression_watch.point_of(off), point, "decode_tps"))
                self.assertEqual(sitting_facts.moved_alike("windows", NATIVE, rows, off), [])
                self.assertEqual(board.program_rows(rows + [dict(r, engine_version="v0.22.0") for r in off])[0]["harness_stamp"], "cli+package")

    def test_attention_medians(self):
        plain = [row("android", "llama.cpp-gpu", NATIVE, True, 20, i, **Q4_0) for i in range(4)]
        chip = [dict(r, harness_stamp=r["harness_stamp"] + "+onchip-attention", decode_tps="40",
                     timestamp=r["timestamp"].replace("T01", "T02")) for r in plain]
        both = plain + chip
        self.assertEqual(board.arm_row(both)["cold_median"], 40)
        self.assertEqual([board.arm_row(s)["cold_median"] for s in board._sets(both)], [40, 20])
        self.assertEqual(board.program_rows(both), chip)
        self.assertEqual(board.one_sitting(both), {"2048": chip})

    def test_other_sets_need_the_same_attention(self):
        shown = [row("android", "llama.cpp-gpu", NATIVE, True, 40, i, device="SM-S942Q", context_tokens="4096",
                     engine_version="b13642-snapdragon", **Q4_0) for i in range(4)]
        for old, new in (("", "+onchip-attention"), ("+onchip-attention", "")):
            older = [dict(r, campaign="before", context_tokens="2048", harness_stamp=r["harness_stamp"] + old) for r in shown]
            runs = [dict(r, harness_stamp=r["harness_stamp"] + new) for r in shown]
            self.assertEqual(list(board.other_sets(shown, [dict(r, harness_stamp=shown[0]["harness_stamp"]) for r in older])), ["before"])
            self.assertEqual(list(board.other_sets(runs, older)), [])

    @patch.object(board, "_pin", lambda platform, runtime: "v0.22.0")
    def test_the_makers_package_and_our_build_in_one_list_are_two_numbers(self):
        """2026-12-24: one list on the laptop runs Google's Windows package and our own build of the release in turns, with one model file. No number
        holds runs of both, the row shows the package's, and neither program's runs stand in for the other's."""
        ours, package = "litert_lm_advanced_main_windows.exe sha256:aa11", "litert_lm_api-0.21.0-py3-none-win_amd64.whl sha256:bb22 / litert-lm.dll sha256:cc33"

        def runs(program, value, launches=3, day=24, campaign="one-list", release="v0.21.0"):
            late = program == ours      # in every turn our build runs after the package
            return [row("windows", "litert-lm-cpu", LONG, n == 0, value + m, timestamp=f"2026-12-{day}T0{2 * m + late}:00:00Z", campaign=campaign, engine_version=release,
                        engine_artifact=program, harness_stamp="cli" if late else "cli+package", launch_pass=str(n + 1), counted_pass="5", source="one.jsonl", **FOUR)
                    for m in range(launches) for n in range(5)]

        def shown(rows):
            a = board.arm_row(rows)
            return a["warm"], len(a["launches"]), a["programs"], a["builds"]
        our_number, its_number = (51, 3, ["aa11"], 1), (71, 3, ["cc33"], 1)
        both = [r for turn in zip(runs(package, 70), runs(ours, 50)) for r in turn]
        self.assertEqual([shown(s) for s in board._sets(both)], [our_number, its_number])      # two numbers, each with the program it is of
        self.assertEqual(shown(both), its_number)
        sitting, = board.one_sitting(both).values()
        self.assertEqual({r["engine_artifact"] for r in sitting}, {package})
        # our build a day later changes nothing in the package's row, and is no other set of its runs either
        later = runs(ours, 50, day=25, campaign="later")
        self.assertEqual(shown(both + later), its_number)
        self.assertEqual(board.other_sets(runs(package, 70), both + later), {})
        self.assertEqual(list(board.other_sets(runs(ours, 50), both + later)), ["later"])
        # two launches of the package are no full set: they take no number of ours away, and an older full set of the package stands
        short = runs(package, 70, launches=2, day=26, campaign="check")
        self.assertEqual(shown(later + short), our_number)
        self.assertEqual(shown(both + later + short), its_number)
        few = runs(ours, 50, launches=2, day=25, campaign="few")       # nor where our own session is short too
        self.assertEqual([shown(rows) for rows in (few + short, few, short)], [(50.5, 2, ["aa11"], 1)] * 2 + [(70.5, 2, ["cc33"], 1)])
        self.assertFalse(board.of_package({"platform": "android", "harness_stamp": "cli+package"}))
        # a page's cell that names a list with both has the runs of its row, and finds the older set of the same program
        def of_the_page(rows):
            cell = {"raw_path": "one-list", "platform": "windows", "device": "FIXTURE-WINDOWS", "arm": "litert-lm-cpu", "model_id": FOUR["model_id"], "artifact_file": FOUR["model_file"], "task": LONG,
                    "context_tokens": "2048", "engine": "v0.21.0"}
            (_, its), = pair_orders.of_page([cell], rows)
            (_, a), = pair_orders.with_sets([(cell, board.arm_row(its), its)], rows, [cell])
            return {r["engine_artifact"] for r in its}, a["warm"], list(a["other_sets"])
        first = {program: runs(program, value, day=20, campaign="first-dashboard") for program, value in ((ours, 50), (package, 70))}
        self.assertEqual(of_the_page(first[ours] + first[package] + both), ({package}, 71, ["first-dashboard"]))
        self.assertEqual(of_the_page(first[ours] + runs(ours, 50) + runs(package, 70, launches=2)), ({ours}, 51, ["first-dashboard"]))
        # the release comes before the program
        self.assertEqual(shown(both + runs(ours, 50, day=23, campaign="newer", release="v0.22.0")), our_number)

    def test_the_doubt_between_two_numbers(self):
        """By how much two numbers may lie nearer to each other than they are shown: a page takes a number that no order reads for "not behind" only within it."""
        at = lambda arm, v, n="2048", metric="decode_tps", **more: cell("mac", arm, [v] * 3, LONG, metric=metric, context_tokens=n, **{**FOUR, **more})  # noqa: E731
        doubt = lambda *pair, metric="decode_tps": board.doubt("mac", LONG, *pair, metric)  # noqa: E731
        onnx = "onnxruntime-genai-webgpu"
        known = patch.object(board, "_reserved_lines", lambda: NOT_FASTER)
        known.start()
        self.addCleanup(known.stop)
        self.assertEqual(doubt(at("litert-lm", 30), at(onnx, 40)), 1.05)      # the line of an order itself
        # half the context may be worth twice the speed, and only the better number owes it
        for ours, theirs, want in ((("1024", 30), ("2048", 20), 2.1), (("1024", 20), ("2048", 30), 1.05), (("2048", 20), ("1024", 30), 2.1)):
            pair = at("litert-lm", ours[1], ours[0]), at(onnx, theirs[1], theirs[0])
            self.assertEqual([doubt(*pair), doubt(*pair[::-1])], [want] * 2, (ours, theirs))
        # two sessions bring what one program differs by between two of them, and a reason without a size leaves none
        apart = at("litert-lm", 30), at(onnx, 40, campaign="results/raw/another")
        needs = board._needs("mac", LONG, *apart, "decode_tps")
        self.assertEqual(doubt(*apart), None if math.inf in needs else round(1 + max(needs[1:]) / 100, 2))
        self.assertIsNone(doubt(at("litert-lm", 30, ""), at(onnx, 40)))

    def test_a_faster_public_form_of_the_slower_side(self):
        """A size measured with this very model and task, on this device against this release, is part of the span. Every other one is a sentence."""
        def side(arm, minutes, times=1, engine="v1", device="SM-S942Q", task=LONG, tokens=1355, file=PURE):
            """Two launches in turns from a free clock: prompt 100 tok/s, first token 20 ms after it, reply 20 tok/s, all of it `times` as fast."""
            return arm, dict(board.arm_row([
                row("android", arm, task, True, 20 * times, minute=m, prefill_tps=str(100 * times), ttft_ms=str((tokens * 10 + 20) / times), prompt_tokens=str(tokens),
                    gen_tokens="256", pass_state=FULL, cpu_cap_start_drop_pct="0", engine_version=engine, device=device, **file) for m in minutes]), first_token_clock="one clock")
        def pair(times, engine="b13368", **more):
            return side("litert-lm-cpu", (0, 10), times, **more), side("llama.cpp", (5, 9), engine=engine, **more)
        def got(times, metric, **more):
            two = pair(times, **more)
            return [board.order("android", LONG, *x, metric) for x in (two, two[::-1])], board.not_ranked("android", LONG, *two, metric), board.order_notes("android", LONG, *two, metric, ("A", "B"))
        first, second, none = [(0, board.SAME_BITS), (1, board.SAME_BITS)], [(1, board.SAME_BITS), (0, board.SAME_BITS)], [None, None]
        model, ours = board.form_row("android", LONG, *side("llama.cpp", (5, 9)))[0]["model"], board.runtime_name("litert-lm-cpu")
        base = {**dict.fromkeys(board.fastest_forms.COLUMNS, "-"), "name": "-", "against": "-", "package": "-", "platform": "android", "processor": "CPU", "found": "as the source has it", "source": "results", "checked_on": "2026-12-01",
                "watch": "github:owner/engine", "joins": "replaces", "status": "open", "trial": "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat", "since": "always"}
        lines = [{**base, "id": "build", "devices": "Galaxy S26", "runtime": "llama.cpp", "status": "fastest", "form": "b13368, the Snapdragon build", "name": "the Snapdragon build, b13368",
                  "proof": "measured in turns", "times": f"{model} @ {LONG}: prefill_tps 5.4 ttft_ms 5.4 decode_tps 1.9", "against": "all: b13368", "shows": "engine_version~snapdragon", "release": "b13368"},
                 {**base, "id": "new", "devices": "all", "runtime": "litert-lm", "status": "fastest", "form": "v2", "name": "v2", "proof": "not measured", "shows": "engine_version~v2", "release": "v2"},
                 {**base, "id": "chat", "devices": "all", "runtime": "litert-lm", "form": "the chat file", "name": "the chat file", "proof": "by its maker's words", "times": f"{model}: decode_tps 1.4",
                  "shows": "model_file~chat", "release": "v2"}]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "forms.tsv")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\t".join(base) + "\n" + "".join("\t".join(x.values()) + "\n" for x in lines))
            with patch.object(board.fastest_forms, "TABLE", path):
                for metric, inside, beyond, size in (("prefill_tps", 2, 6.1, "5.4"), ("ttft_ms", 2, 6.1, "5.4"), ("decode_tps", 1.9, 2.1, "1.9")):
                    said = f"was measured here, up to {size} times as fast (the Snapdragon build, b13368)"
                    self.assertEqual(got(inside, metric), (none, [f"another public form of llama.cpp {said}"], []), metric)
                    self.assertEqual(got(beyond, metric)[0::2], (first, [f"another public form of B {said}: the lead is larger"]), metric)
                    # llama.cpp ahead keeps its order, and beside the slower number stands what nobody measured
                    newer, chat = f"a newer public version of {ours} exists (v2); not measured here yet", f"another public form of {ours} may be faster (the chat file); its maker says up to 1.4 times as fast; not measured here yet"
                    self.assertEqual(got(0.5, metric)[0::2], (second, [newer, chat] if metric == "decode_tps" else [newer]), metric)
                    # the build itself has no question, and a size against another release or on another phone is none for this number
                    self.assertEqual(got(inside, metric, engine="b13368-snapdragon"), (first, [], []), metric)
                    self.assertEqual(got(inside, metric, engine="b12973")[0::2], (first, [
                        f"another public form of llama.cpp may be faster (the Snapdragon build, b13368); with another model, text, phone or release it was up to {size} times as fast; not measured here yet"]), metric)
                    self.assertEqual(got(inside, metric, device="SM-S938Q"), (first, [], []), metric)
                    self.assertIn(newer, board.order_words("android", LONG, *pair(0.5), metric))
                one = pair(1)[0]
                self.assertEqual(board.notes_beside("android", LONG, one), {"prefill_tps": [newer], "ttft_ms": [newer], "decode_tps": [newer, chat]})
                self.assertEqual([n for n in board.row_notes("android", LONG, one) if "public" in n], [newer[0].upper() + newer[1:] + ".", chat[0].upper() + chat[1:] + " (the reply)."])
                # a line that says what the Q4_0 file gives is about the same work: the larger one counts. Any other question multiplies
                a = pair(1)[1][1]
                asked = lambda **q: board._asked("android", LONG, "llama.cpp", dict(a, open={"decode_tps": {"words": ["w"], **q}}), "decode_tps")["times"]  # noqa: E731
                self.assertEqual([asked(times=1.2, llama_file=True), asked(times=2.2, llama_file=True), asked(times=2), asked(times=None)], [1.9, 2.2, 3.8, None])

    def test_a_number_that_is_known_to_read_too_low_says_so_and_is_never_the_slower_one(self):
        def side(arm, engine, times=1, task=LONG, device="SM-S942Q", tokens=1338, **more):
            minutes = (0, 10) if arm.startswith("litert") else (5, 9)
            return arm, dict(board.arm_row([
                row("android", arm, task, True, 20 * times, minute=m, prefill_tps=str(100 * times), ttft_ms=str(tokens * 10 / times), prompt_tokens=str(tokens), pass_state=FULL,
                    cpu_cap_start_drop_pct="0", engine_version=engine, device=device, **{**FOUR, **more}) for m in minutes]), first_token_clock="one clock")
        ort, et = "onnxruntime-genai-cpu", "executorch-xnnpack"
        old, new, snap = (f"onnxruntime-genai 0.17.0 (release aar) + onnxruntime-android {v} (Maven)" for v in ("1.30.0", "1.31.0", "1.30.0-snapshot"))
        slow = "a release that reads a long prompt too slowly on this phone (microsoft/onnxruntime#33196)"
        other = slow.replace("this phone", "a Galaxy S26 in the published comparison")
        crowd = "more threads than cores (9 on 4)"
        nine, chat = {"cpu_mask": "f0", "cpu_threads": "9"}, {"task": SHORT, "tokens": 19}
        for arm, engine, more, words in (
                (ort, old, {}, slow), (ort, old, {"task": NATIVE, "tokens": 1024}, slow), (ort, old, {"device": "Pixel 8a"}, other), (ort, old, {"device": "Pixel 9"}, other),
                (ort, new, {}, ""), (ort, old.replace("1.30.0", "1.30.01"), {}, ""), (ort, old, chat, ""),
                (et, "v1.5.1", {"device": "Pixel 8a", **nine}, crowd), (et, "v1.5.1", {"device": "Pixel 8a", **nine, **chat}, crowd),
                (et, "v1.5.1", {"device": "Pixel 8a", **nine, "cpu_threads": "4"}, ""), (et, "v1.5.1", {"cpu_mask": "none", "cpu_threads": "8"}, "")):
            with self.subTest(arm=arm, engine=engine, **more):
                one, task = side(arm, engine, **more), more.get("task", LONG)
                self.assertEqual(board.beside_mark("android", *one), words and f"⚠ {words}; never called the slower one")
                self.assertEqual((one[1]["cold_median"], one[1]["prefill"]), (20, 100))     # the numbers stay
                for metric in board.SPEEDS:
                    held = [w for w in board.held_back("android", task, one, metric) if "still getting faster" not in w[1]]
                    self.assertEqual(held, [(words, "{} may read too low", 0, None)] if words else [], metric)
        for arm, engine, more in ((ort, old, {}), (et, "v1.5.1", {"device": "Pixel 8a", **nine})):      # both sides on the CPU: an order is at stake
            one, same = side(arm, engine, **more), {k: v for k, v in more.items() if k == "device"}
            for metric in board.SPEEDS:
                with self.subTest(arm=arm, metric=metric):
                    behind, ahead = (one, side("litert-lm-cpu", "v1", 3, **same)), (one, side("litert-lm-cpu", "v1", 0.3, **same))
                    self.assertIsNone(board.order("android", LONG, *behind, metric))
                    self.assertIn(board.known_low("android", *one), board.not_ranked("android", LONG, *behind, metric))
                    self.assertNotIn(board.known_low("android", *one), board.not_ranked("android", LONG, *ahead, metric))      # ahead in spite of it is ahead
        self.assertEqual([board.known_low(plat, ort, side(ort, old)[1]) for plat in ("mac", "ios", "windows")], [""] * 3)
        for start in ("a release that reads a long prompt too slowly", "more threads than cores"):
            self.assertIn("⚠ " + start, board.MARK_LEGEND)

    def test_a_launch_that_built_the_file_cache_is_in_no_number(self):
        def record(launch, i, value, cache, plat="android", first=False):
            return {"runtime": "litert-lm-cpu", "task": LONG, "timestamp": f"2026-12-23T01:{launch}0:00Z", "engineVersion": "v0.21.0",
                    "model": {"id": "org/m", "file": "m.litertlm"}, "device": {"modelIdentifier": "SM-S942Q" if plat == "android" else "Mac15,14", "systemName": "Android" if plat == "android" else "macOS"},
                    "conditions": {"engineCache": cache, "iterationIndex": i}, "metrics": {"decodeTokensPerSecond": value, "coldRun": i == 1, "firstEver": first}}
        def number(*records):
            rows = [build_summary.as_csv_row(build_summary.device_row(f"results/raw/s/{n}.json", r, {})) for n, r in enumerate(records)]
            return board.arm_row(rows)
        built, loaded = ({"xnnpackWeightCache": w, "gpuCache": "absent"} for w in ("built", "loaded"))
        # metrics.firstEver is blank, and only the cache's own line says it: both passes of that launch are out
        a = number(record(1, 1, 10, built), record(1, 2, 11, built), *[record(n, i, v, loaded) for n in (2, 3) for i, v in ((1, 20), (2, 30))])
        self.assertEqual((a["cold_median"], a["cold_n"], a["warm"], a["warm_n"]), (20, 2, 30, 2))
        # our own phones' records have no such line: the mark of the first pass holds for the launch, in the words of a committed summary too
        for passes_as_text in (False, True):
            rows = [build_summary.device_row(f"results/raw/s/{n}-{i}.json", {**record(n, i, v, None, first=n == 1 and i == 1), "runtime": "litert-lm-gpu"}, {})
                    for n, values in ((1, (10, 11)), (2, (20, 30)), (3, (20, 30))) for i, v in enumerate(values, 1)]
            rows = [build_summary.as_csv_row(r) for r in rows] if passes_as_text else rows
            build_summary.mark_first_ever_launches(rows)
            a = board.arm_row([build_summary.as_csv_row(r) for r in rows])
            self.assertEqual((a["cold_median"], a["cold_n"], a["warm"], a["warm_n"]), (20, 2, 30, 2))
        # a Windows launch of two passes keeps the marks of its records, and so does the engines' own benchmark entry
        for more in ({"platform": "windows", "task": LONG}, {"platform": "android", "task": NATIVE}):
            rows = [dict({"first_ever": k == 0, "timestamp": "2026-12-23T01:00:00Z", "runtime": "litert-lm-gpu"}, **more) for k in range(2)]
            build_summary.mark_first_ever_launches(rows)
            self.assertEqual([r["first_ever"] for r in rows], [True, False], more)
        # where the record does not say it, the engine's own line in the log does
        lines = {"written": "VERBOSE: XNNPack weight cache: written to '/data/m.xnnpack_cache'.", "started": "INFO: XNNPack weight cache build for '/data/m' started.",
                 "loaded": "VERBOSE: XNNPack weight cache: loaded from '/data/m.xnnpack_cache'."}
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp:
            for (word, line), arm, plat, mark in ((x, a, p, m) for x in lines.items() for a in ("litert-lm-cpu", "litert-lm-gpu") for p in ("android", "mac") for m in (False, None)):
                d = {**record(1, 1, 10, None, plat, first=mark), "runtime": arm, "provenance": {"rawLog": f"{word}.log"}}
                pathlib.Path(tmp, f"{word}.log").write_text(f"I am a log\n{line}\n")
                marked = build_summary.device_row(os.path.join(tmp, "r.json"), d, {}, campaign="c")["first_ever"]
                self.assertIs(marked, True if (word, arm, plat) in (("written", "litert-lm-cpu", "android"), ("started", "litert-lm-cpu", "android")) else mark, (word, arm, plat))
            gone = {**record(1, 1, 10, None), "provenance": {"rawLog": "gone.log"}}
            self.assertIs(build_summary.device_row(os.path.join(tmp, "r.json"), gone, {}, campaign="c")["first_ever"], False)
        # and the memory is of the other launches too, on every place of compute: the later pass of the first launch held 900 MB
        for arm in ("litert-lm-gpu", "litert-lm-npu", "litert-lm-cpu"):
            rows = [{**build_summary.device_row(f"results/raw/s/{n}-{i}.json", {**(d := record(n, i, 20, None, first=n == 1 and i == 1)), "runtime": arm,
                                                                               "metrics": {**d["metrics"], "memoryMedianResidentMB": 900 if n == 1 else 600}}, {}), "mem_way": "middle"}
                    for n, i in ((1, 1), (1, 2), (2, 1))]
            build_summary.mark_first_ever_launches(rows)
            self.assertEqual(board.arm_row([build_summary.as_csv_row(r) for r in rows])["mem"], 600, arm)
        # a Mac's runner removes the caches after every launch, and its records say so in a text
        for cache in (built, "beside the model, before: none"):
            self.assertEqual(number(*[record(1, i, 20 + i, cache, "mac") for i in range(1, 5)])["warm"], 23)

    def test_the_log_says_which_launch_built_the_file_cache(self):
        """A record's mark says only that the runner found no note about the file, the engine build and the context length on the phone. The
        lines are the engine's own (v0.19.0 and v0.21.0). GPU: each part of the model asks for its stored program."""
        ask = "I0000 00:00:1798.1 1 delegate_kernel.cc:1016] Initializing OpenCL-based API from serialized data."
        back = "I0000 00:00:1798.2 1 delegate_kernel.cc:902] Initialized InferenceContext from serialized data."
        misfit = "W0000 00:00:1798.2 1 delegate_kernel.cc:911] Deserialization failed: INVALID_ARGUMENT: a part that never fits"
        wrote, loaded = "VERBOSE: XNNPack weight cache: written to '/data/m.xnnpack_cache'.", "VERBOSE: XNNPack weight cache loaded from '/data/m.xnnpack_cache'."
        logs = {"made": ("gpu", [ask, ask, ask], "built", 2), "made, the last part like one before it": ("gpu", [ask, ask, ask, back], "built", 2),
                "read": ("gpu", [ask, back] * 3, "read back", 3), "read in part": ("gpu", [ask, misfit, ask, misfit, ask, back], "read back in part", 3),
                "one part made": ("gpu", [ask, back, ask, ask, back], "built", 4), "silent": ("gpu", ["The sky is blue."], "not said", None),
                "written": ("cpu", [wrote], "built", 2), "loaded": ("cpu", [loaded], "read back", 2)}
        def record(launch, i, name, mark, value=20, runtime=None, plat="android", **conditions):
            return {"runtime": runtime or f"litert-lm-{logs[name][0]}", "task": LONG, "timestamp": f"2026-12-23T01:{launch}0:00Z", "engineVersion": "v0.21.0",
                    "model": {"id": "org/m", "file": "m.litertlm"}, "device": {"modelIdentifier": "SM-S942Q", "systemName": {"android": "Android", "mac": "macOS", "windows": "Windows"}[plat]},
                    "platform": plat, "conditions": {"iterationIndex": i, **conditions}, "provenance": {"rawLog": f"{name}.log"},
                    "metrics": {"decodeTokensPerSecond": value, "coldRun": i == 1, "firstEver": mark}}
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp:
            for name, (_, lines, _, _) in logs.items():
                pathlib.Path(tmp, f"{name}.log").write_text("\n".join(["a first line", *lines, "a last line"]))
            row = lambda r: build_summary.device_row(os.path.join(tmp, "r.json"), r, {}, campaign="c")
            for name, (_, _, said, line) in logs.items():
                for marks in ({"mark": True}, {"mark": None, "launchFirstEver": True}, {"mark": None}, {"mark": False}):
                    r = row(record(1, 1, name, **marks))
                    marked = marks["mark"] or "launchFirstEver" in marks
                    self.assertEqual((r["engine_cache"], r["engine_cache_from"]), (said, line and f"{name}.log:{line}"), name)
                    self.assertIs(r["first_ever"], True if said == "built" else marks["mark"] if not marked else said == "not said", (name, marks))
            # no log: the mark stands; another engine, another system and the NPU have no such lines, whatever stands in the file
            r = row({**record(1, 1, "read", True), "provenance": {"rawLog": "gone.log"}})
            self.assertEqual((r["engine_cache"], r["first_ever"]), ("not said", True))
            for more in ({"runtime": "llama.cpp-gpu"}, {"runtime": "litert-lm-npu"}, {"plat": "mac"}, {"plat": "windows"}):
                r = row(record(1, 1, "read", True, **more))
                self.assertEqual((r["engine_cache"], r["engine_cache_from"], r["first_ever"]), (None, None, True), more)
            # a set of three launches of two passes, the first one marked: the mark is on the first pass alone, and it stays or goes for both
            for name, n in (("read", 3), ("read in part", 3), ("made", 2), ("silent", 2)):
                rows = [row(record(k, i, name if k == 1 else "read", (k, i) == (1, 1) or None, 20 * i)) for k in (1, 2, 3) for i in (1, 2)]
                build_summary.mark_first_ever_launches(rows)
                a = board.arm_row([build_summary.as_csv_row(r) for r in rows])
                self.assertEqual((a["cold_median"], a["cold_n"], a["warm"], a["warm_n"]), (20, n, 40, n), name)
            # and one that built the cache without a mark is out with both of its passes
            rows = [row(record(k, i, "made" if k == 2 else "read", None, 20 * i)) for k in (1, 2, 3) for i in (1, 2)]
            build_summary.mark_first_ever_launches(rows)
            self.assertEqual([r["first_ever"] for r in rows], [None, None, True, True, None, None])

    def test_every_reader_of_a_raw_folder_marks_the_whole_launch(self):
        """The mark is on the first pass's record alone, so a reader that does not go through the summary sets it on the other passes itself."""
        import check_against
        import dashboard_job
        import run_mac_matrix
        import session_check
        from history_page import records
        with tempfile.TemporaryDirectory(prefix="same-state-raw-") as tmp:
            name = "2026-12-23-fixture-android"
            passes = pathlib.Path(tmp, "results", "raw", name, "app-path-android")
            passes.mkdir(parents=True)
            for n, i in ((1, 1), (1, 2), (2, 1), (2, 2)):
                (passes / f"r{n}{i}.json").write_text(json.dumps({
                    "id": f"{n}-{i}", "runtime": "litert-lm-gpu", "task": LONG, "timestamp": f"2026-12-23T01:{n}0:00Z", "engineVersion": "v0.21.0",
                    "model": {"id": "org/m", "file": "m.litertlm"}, "device": {"modelIdentifier": "SM-S942Q", "systemName": "Android"}, "conditions": {"iterationIndex": i},
                    "metrics": {"decodeTokensPerSecond": 20 + i, "coldRun": i == 1, "firstEver": n == 1 and i == 1}}))
            raw = pathlib.Path(tmp, "results", "raw")
            (raw / name / "compare.json").write_text("{}")
            check = session_check.Check.__new__(session_check.Check)
            check.raw, check.ctx = str(raw), {"dir_rows": {}, "screens": {}}
            with patch.object(dashboard_job, "ROOT", tmp), patch.object(dashboard_job, "load_rows", lambda: []):
                read = {"dashboard_job": dashboard_job.sitting_rows([f"results/raw/{name}"])}
            read["session_check"], read["check_against"] = check.dir_rows(name), check_against._raw_records(str(raw / name))
            (raw / name / "compare.json").unlink()                 # a comparison is in neither of these two
            run_mac_matrix.build_records_summary(raw / name, pathlib.Path(tmp, "private"), None, [str(raw)])
            with open(os.path.join(tmp, "private", "device-runs.csv"), newline="") as fh:
                read["run_mac_matrix"] = list(csv.DictReader(fh))
            read["history_page"] = records.read(os.path.join(tmp, "results")).rows
            for reader, rows in read.items():
                self.assertEqual(sorted((r["timestamp"][14:16], r["first_ever"]) for r in rows), [("10", "True")] * 2 + [("20", "False")] * 2, reader)

    def test_a_sentence_for_one_row_names_a_stored_row(self):
        with open(board.ROW_NOTES_TSV, encoding="utf-8", newline="") as fh:
            said = {(r["campaign"], r["runtime"], r["model_id"], r["task"]) for r in csv.DictReader(fh, delimiter="\t")}
        with open(os.path.join(board.ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            stored = {(os.path.basename(r["campaign"]), r["runtime"], r["model_id"], r["task"]) for r in csv.DictReader(fh)}
        self.assertEqual(said - stored, set(), "devices/row-notes.tsv: these lines name no stored row")

    def test_a_named_set_of_runs_keeps_its_numbers_and_has_no_order(self):
        why = "other programs took up to 11 cores of the computer during this set of runs"
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "runs.tsv")
            path.write_text(f"campaign\tplace\twhy\n2026-07-30-fixture-mac\tCPU\t{why}\n", encoding="utf-8")
            for arms, campaign, stands in ((("litert-lm-cpu", "llama.cpp-cpu"), "2026-07-30-fixture-mac", False), (("litert-lm-cpu", "llama.cpp-cpu"), "2026-07-31-fixture-mac", True),
                                           (("mlx-swift", "llama.cpp"), "2026-07-30-fixture-mac", True)):       # the row measured again, and another place
                pair = [cell("mac", arm, (v - .1, v, v + .1), SHORT, day=campaign[:10], campaign=f"results/raw/{campaign}") for arm, v in zip(arms, (21, 42))]
                pair = [(arm, {**a, "launches": a["launches"] * 2}) for arm, a in pair]
                self.assertEqual(board.order("mac", SHORT, *pair)[0], 1)
                with patch.object(board, "DISTURBED_RUNS_TSV", str(path)):
                    self.assertEqual((board.order("mac", SHORT, *pair) or [None])[0], 1 if stands else None, (arms, campaign))
                    self.assertEqual(board.not_ranked("mac", SHORT, *pair), [] if stands else [why])
                    self.assertEqual(board.beside_mark("mac", *pair[0]), "" if stands else f"⚠ {why}; no order until it is measured again")
                    self.assertEqual(board.row_notes("mac", SHORT, pair[0]), [] if stands else [f"O{why[1:]}, so it is in no order until it is measured again."])
                    self.assertEqual(pair[1][1]["warm"], 42)
        self.assertEqual(board._disturbed_runs(os.path.join(tmp, "none.tsv")), {})        # a small tree without the table
        def without_a_number(lines, rows):
            """The lines that name no stored number, and so do nothing: another place than board.place says, a set of runs that is not there."""
            there = {(os.path.basename(r["campaign"]), board.place(r["platform"], r["runtime"])) for r in rows}
            return [line for line in lines if tuple(line[:2]) not in there]
        pc = [{"platform": "windows", "runtime": arm, "campaign": "results/raw/pc"} for arm in ("litert-lm-gpu-igpu", "llama.cpp-cpu")]
        lines = [[name, where, why] for name, where in (("pc", "integrated GPU"), ("pc", "CPU"), ("pc", "GPU"), ("pc", "iGPU"), ("other", "CPU"))]
        self.assertEqual(without_a_number(lines, pc), lines[2:])
        with open(board.DISTURBED_RUNS_TSV, encoding="utf-8", newline="") as fh:       # the file itself
            header, *lines = csv.reader(fh, delimiter="\t")
        self.assertEqual((header, lines), (["campaign", "place", "why"], sorted(lines)))
        with open(os.path.join(board.ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            self.assertEqual(without_a_number(lines, csv.DictReader(fh)), [], "devices/disturbed-runs.tsv: these lines name no stored number")
        for _, _, why in lines:
            self.assertRegex(why, r"^[a-z].+[^.;]$")

    def colours(self, values, metric="decode_tps", change=None, plat="android", arms=("litert-lm-gpu", "llama.cpp-gpu", "mlx-swift-gpu", "onnxruntime-genai-webgpu"), **more):
        """row_marks of one row, its numbers in one set of runs; change: {place in the row: fields of its record or a function on its arm_row result}."""
        line = {}
        for n, (arm, v) in enumerate(zip(arms, values)):
            new = (change or {}).get(n) or {}
            arm, a = cell(plat, arm, (v - .1, v, v + .1), NATIVE, cold=False, metric=metric, **({} if callable(new) else new))
            line["abcd"[n]] = arm, new(a) if callable(new) else a
        return board.row_marks(plat, NATIVE, line, metric, **more)

    def letters(self, values, *a, **k):
        got = self.colours(values, *a, **k)
        return "".join({"best": "g", "worst": "r", "grey": "x", None: "-"}[got.marks.get(key)] for key in "abcd"[:len(values)])

    def test_the_colours_of_a_row(self):
        for values, marks in (((200, 201, 202), "ggg"), ((300, 200, 100), "g--"), ((200, 198, 100, 98), "gg--"), ((100, 84, 71, 60), "gg--"),
                              ((200, 100), "g-"), ((200, 199), "gg"), ((200,), "-")):
            got = self.colours(values)
            self.assertEqual((self.letters(values), got.why, got.notes, got.note), (marks, {}, {}, None), values)     # the order function carries every one of them
        got = self.colours((200, 198, 100))
        self.assertEqual([got.pairs[p] for p in (("a", "b"), ("b", "a"), ("a", "c"), ("c", "b"))], ["same", "same", "order", "order"])
        # what a table prints large is the value that a number is painted by: a prompt speed up to the first token
        one = cell("android", "litert-lm-gpu", (199.9, 200, 200.1), NATIVE, cold=False, metric="prefill_tps")
        self.assertEqual([row_colours.painted("android", NATIVE, one, "prefill_tps", *more) for more in ((), (None,), (150,))], [one[1]["prefill_ordered"]] * 2 + [150])
        # a time is better low; memory has no colours
        self.assertEqual(self.letters((400, 900), "ttft_ms"), "g-")
        self.assertEqual(board.row_marks("mac", NATIVE, {"a": cell("mac", "mlx-swift", [1] * 3, NATIVE)}, "mem_peak_mb"), ({}, {}, {}, None, {}, None, (), (), None))

    def test_slower_numbers_keep_their_own_doubts(self):
        package = "our own build; the maker's package has not been measured here"
        draw = "Tokens were drawn at random and the cost for this number is unknown"

        def untried(a):
            return dict(a, sampler="file", open={"decode_tps": {"words": [package, package]}})

        for speeds in ((200, 100), (300, 200, 100)):
            with self.subTest(speeds=speeds):
                change = {i: untried for i in range(1, len(speeds))}
                got = self.colours(speeds, change=change)
                self.assertEqual(got.marks, {"a": "best"})
                for key in "bc"[:len(speeds) - 1]:
                    self.assertEqual([whole for _, whole in got.notes[key] if whole in (package, draw)], [package, draw])
                self.assertNotIn(package, str(got.notes.get("a")))
        file = board.UNTRIED_FILE
        got = self.colours((300, 200, 100), change={1: lambda a: dict(a, open={"decode_tps": {"words": [file]}}), 2: untried})
        self.assertIn(("another file not tried", file), got.notes["b"])
        self.assertIn(("the maker's package not tried here", package), got.notes["c"])

    def test_doubts_wait_for_a_surviving_green(self):
        evidence = row_colours.colour_evidence
        trial = evidence.Effect("measured form", 140, 140, "a measured form gives a different result (trial)", "try it", "test", True)
        with patch.object(row_colours, "width", return_value=Fraction(5)), \
                patch.object(evidence, "collect", return_value=({"b": [trial]}, {"b": ["untried package"]})), \
                patch.object(row_colours, "_known_of", return_value=("numbers", ["not the same wording"])):
            got = self.colours((130, 100))
        self.assertEqual((got.marks, got.note, list(got.notes)), ({}, None, ["a"]))
        self.assertIn("no green, because", got.notes["a"][0][0])
        self.assertIn("140", got.notes["a"][0][0])

    def test_no_doubts_for_one_number_grey_numbers_or_no_width(self):
        with patch.object(row_colours.colour_evidence, "collect", side_effect=AssertionError):
            self.assertEqual(self.colours((100,), unlike={"a": "alone"}).notes, {"a": [("alone", "alone")]})
            grey = self.colours((200, 100), outside={"a": "wrong", "b": "out"})
            self.assertEqual((grey.marks, grey.why, grey.notes), ({"a": "grey", "b": "grey"}, {"a": "wrong", "b": "out"}, {}))
            form = self.colours((200, 100), forms={"b": "other build"})
            self.assertEqual((form.marks, form.notes), ({}, {"b": [("other build", "other build")]}))
            self.assertEqual(self.colours((200, 100), evidence=False).notes, {})
            with patch.object(row_colours, "width", return_value=None):
                skipped = self.colours((200, 100), unlike={"b": "own words"})
                self.assertEqual((skipped.marks, skipped.notes), ({}, {"b": [("own words", "own words")]}))
                self.assertIn("not compared", skipped.uncompared[0])

    def test_doubts_stay_on_their_processor_and_speed(self):
        arms = ("litert-lm-gpu", "llama.cpp-gpu", "litert-lm-cpu")
        def changed(a):
            return dict(a, open={metric: {"words": ["untried here"]} for metric in board.SPEEDS})
        change = dict.fromkeys(range(3), changed)
        reply = self.colours((300, 200, 100), arms=arms, change=change)
        self.assertEqual(reply.marks, {"a": "best"})
        self.assertEqual({k for k, notes in reply.notes.items() if ("untried here",) * 2 in notes}, {"a", "b"})
        prompt = self.colours((300, 200, 100), "prefill_tps", change, arms=arms, outside={"a": "wrong"})
        self.assertEqual((prompt.marks, prompt.notes), ({"a": "grey"}, {}))

    def test_estimate_and_callers_words_stay_beside_their_doubts(self):
        def changed(a):
            return dict(a, open={"prefill_tps": {"words": ["untried here"]}})
        got = self.colours((300, 200, 100), "prefill_tps", {1: changed, 2: changed}, estimate={"b": 200}, unlike={"c": "my words"})
        self.assertEqual(got.marks, {"a": "best"})
        self.assertEqual(set(got.pairs.values()), {"numbers"})
        for key, original in (("b", row_colours.UNTIMED), ("c", "my words")):
            self.assertEqual([few for few, _ in got.notes[key]], [original, "untried here"] + (["prompt clock not known"] if key == "c" else []))

    def test_only_the_shared_reason_that_is_printed_can_replace_a_doubt(self):
        sessions, context = "measured in different sessions", "not the same context length"
        with patch.object(row_colours, "_known_of", return_value=("numbers", [sessions, context])), \
                patch.object(board, "unlike", return_value=[(context, "short", "long")]):
            for arms in (("litert-lm-gpu", "llama.cpp-gpu", "litert-lm-cpu", "llama.cpp"),
                         ("litert-lm-cpu", "llama.cpp", "litert-lm-gpu", "llama.cpp-gpu")):
                got = self.colours((300, 100, 300, 100), arms=arms)
                self.assertEqual(got.note, ("measured in different sets of runs", sessions))
                for key in "abcd":
                    self.assertEqual(got.notes[key].count(("different context lengths", context)), 1)
                    self.assertNotIn(got.note, got.notes[key])

    def test_earlier_passes_change_the_note_but_keep_the_displayed_greens_and_order(self):
        change = {1: lambda a: dict(a, fall={"decode_tps": 1.5})}
        found = self.colours((110, 100), change=change, digits=1)
        plain = self.colours((110, 100), change=change, digits=1, evidence=False)
        self.assertEqual(found.marks, {"a": "best", "b": "best"})
        self.assertEqual(plain.marks, found.marks)
        self.assertEqual(found.pairs, {("a", "b"): "numbers", ("b", "a"): "numbers"})
        self.assertEqual(plain.pairs, found.pairs)
        self.assertEqual(found.wide[0], row_colours.WIDE)
        self.assertEqual(plain.notes, {})
        note = "a, reply speed: green by the numbers shown, but b could be at 150.0 tok/s (earlier passes were faster). Repeat at steady speed."
        self.assertEqual(found.notes, {"a": [(note, note)]})

    def test_only_a_load_correction_from_other_runs_says_about(self):
        for fields, prefix in (({"pass_limits": {"decode_tps": (50, 150)}}, "an estimated "),
                               ({"few_beside": {"decode_tps": {"ends": (100, 150)}}}, "")):
            with self.subTest(fields=fields), patch.object(board, "beside_cost", return_value=50):
                got = self.colours((110, 100), change={1: lambda a: dict(a, **fields)}, digits=1)
                self.assertEqual(got.marks, {"a": "best", "b": "best"})
                self.assertIn(f"b could be at {prefix}150.0 tok/s", got.notes["a"][0][0])

    def test_only_the_number_with_an_open_slow_end_loses_green(self):
        for metric, span, bounded in (("prefill_tps", (None, 150), (60, 150)), ("ttft_ms", (60, None), (60, 150))):
            with self.subTest(metric=metric):
                found = self.colours((100, 100), metric, spans={"a": span})
                self.assertEqual(found.marks, {"b": "best"})
                self.assertIn("no green, because nobody timed a's first word", found.notes["a"][0][0])
                self.assertIn("green by the numbers shown, but a could be at", found.notes["b"][0][0])
                known = self.colours((100, 100), metric, spans={"a": bounded})
                self.assertEqual(known.marks, {"a": "best", "b": "best"})
                self.assertIn("green by the numbers shown, but a could be at", known.notes["a"][0][0])

    def test_a_measured_build_of_another_column_can_take_a_green_by_itself(self):
        evidence = row_colours.colour_evidence
        for kind in ("measured build or setting", "measured form", "measured one-engine launcher", "measured runtime repair"):
            for alternative in (160, 125, 105):         # faster than the green number, about the same, slower
                with self.subTest(kind=kind, alternative=alternative):
                    build = evidence.Effect(kind, alternative, alternative, "four threads", "repeat the run", "trial", True)
                    with patch.object(evidence, "collect", return_value=({"b": [build]}, {})):
                        found = self.colours((130, 100), digits=0)
                    if alternative == 160:
                        self.assertEqual(found.marks, {})
                        note, detail = found.notes["a"][0]
                        self.assertIn(f"no green, because b could be at an estimated {alternative} tok/s (four threads)", note)
                        self.assertIn("Records: trial.", detail)
                    else:
                        self.assertEqual((found.marks, found.notes), ({"a": "best"}, {}))

    def test_a_measured_build_takes_only_the_greens_that_it_beats(self):
        evidence = row_colours.colour_evidence
        def forms(*speeds):
            return [evidence.Effect("measured form", v, v, f"form {v}", "", "trial", True) for v in speeds]
        with patch.object(row_colours, "width", return_value=row_colours.Fraction(10)):
            with patch.object(evidence, "collect", return_value=({"c": forms(107, 108)}, {})):
                found = self.colours((100, 95, 60), digits=0)
            self.assertEqual((found.marks, list(found.notes)), ({"a": "best"}, ["b"]))
            self.assertIn("no green, because c could be at an estimated 108 tok/s (form 108)", found.notes["b"][0][0])
            # the number's own other build leaves a doubt, no more
            with patch.object(evidence, "collect", return_value=({"a": forms(90)}, {})):
                found = self.colours((100, 110), digits=0)
            self.assertEqual(found.marks, {"a": "best", "b": "best"})
            self.assertIn("green by the numbers shown, but a could be at an estimated 90 tok/s (form 90)", found.notes["a"][0][0])

    def test_a_form_measured_with_another_file_withholds_a_green_that_rests_on_the_shown_numbers(self):
        evidence = row_colours.colour_evidence
        form = evidence.Effect(evidence.ANOTHER_FILE, 151, 151, "release 1, measured here with this model but not with this file", "", "", True, (), True)
        faster = evidence.Effect("passes lost speed", 142, 144, "", "", "")
        with patch.object(row_colours, "width", return_value=row_colours.Fraction(5)):
            for effects, marks in (([form], {"a": "best", "b": "best"}),          # sure by every reading of these files
                                   ([faster], {"a": "best", "b": "best"}),        # by the numbers shown, and no faster form is known
                                   ([form, faster], {"b": "best"})):
                with self.subTest(effects=len(effects)), patch.object(evidence, "collect", return_value=({"b": effects}, {})):
                    found = self.colours((136, 142), digits=0)
                    self.assertEqual(found.marks, marks)
            self.assertIn("no green, because b could be at an estimated 151 tok/s (release 1, measured here with this model but not with this file)",
                          found.notes["a"][0][0])
            # the number's own other form takes nothing from it
            with patch.object(evidence, "collect", return_value=({"a": [form._replace(low=120, high=120)], "b": [faster]}, {})):
                self.assertEqual(self.colours((136, 142), digits=0).marks, {"a": "best", "b": "best"})

    def test_a_build_that_needs_another_change_to_move_green_only_adds_a_note(self):
        evidence = row_colours.colour_evidence
        build = evidence.Effect("measured build or setting", 118, 118, "four threads", "", "trial", True)
        clock = evidence.Effect("reply clock range", 90, 100, "", "", "clock")
        with patch.object(evidence, "collect", return_value=({"a": [clock], "b": [build]}, {})):
            found = self.colours((100, 100), digits=0)
        self.assertEqual(found.marks, {"a": "best", "b": "best"})
        self.assertIn("green by the numbers shown, but b could be at an estimated 118 tok/s with other readings", found.notes["a"][0][0])

    def test_green_includes_the_width_from_the_fastest(self):
        with patch.object(row_colours, "width", return_value=row_colours.Fraction(5)):
            for values, marks in (((100, 96, 92, 88), "gg--"), ((4350, 4330, 4140), "gg-"), ((4350, 4330, 4100), "gg-"), ((100, 96, 91.5), "gg-"), ((100, 95), "g-")):
                self.assertEqual(self.letters(values), marks, values)
            # the border itself is "about the same", and it is reckoned exactly
            for one, other in ((105, 100), (21, 20), (8.4, 8), (1.05, 1), (72.45, 69)):
                for metric, times, apart in (("decode_tps", 1, "g-"), ("ttft_ms", 100, "-g")):
                    border, past = (self.letters((round(v * times, 2), other * times), metric) for v in (one, one + .02))
                    self.assertEqual((border, past), ("gg", apart), (one, metric))

    def test_how_far_apart_two_numbers_have_one_colour(self):
        within = [row_colours.width(*x) for x in (("mac", "GPU", "decode_tps"), ("ios", "GPU", "prefill_tps"), ("windows", "CPU", "ttft_ms"), ("linux", "CPU", "decode_tps"),
                                                  ("android", "CPU", "prefill_tps"), ("android", "GPU", "decode_tps"), ("android", "GPU", "prefill_tps"), ("android", "GPU", "ttft_ms"),
                                                  ("android", "NPU", "decode_tps"), ("windows", "integrated GPU", "decode_tps"), ("mac", "NPU", "ttft_ms"))]
        self.assertEqual(within, [5, 5, 5, 5, 10, 20, 30, 30, 20, 5, 5])
        self.assertTrue(board.row_legend().startswith("Green and bold: the fastest number of the row, and every number too close to it to call. "
                                                     "How close depends on the machine and the task."))
        self.assertEqual({row_colours.width(plat, where, m) for plat in ("mac", "ios", "windows", "linux") for where in ("CPU", "GPU") for m in row_colours.NUMBERS}, {5})
        # another day does not widen the line, it is said beside the row
        line = {"a": cell("mac", "mlx-swift", (99.9, 100, 100.1), NATIVE), "b": cell("mac", "llama.cpp", (91.9, 92, 92.1), NATIVE, campaign="results/raw/another")}
        got = board.row_marks("mac", NATIVE, line)
        self.assertEqual((got.marks, got.notes, got.note[0], got.pairs["b", "a"]), ({"a": "best"}, {}, "measured in different sets of runs", "numbers"))
        # two green numbers more than 5 % apart have a reason of their own
        for values, marks, wide in (((115, 100, 50), "gg-", True), ((105, 100, 50), "gg-", False), ((104, 100, 50), "gg-", False), ((200, 115, 100), "g--", False)):
            got = self.colours(values)
            self.assertEqual((self.letters(values), got.wide and got.wide[0]), (marks, row_colours.WIDE if wide else None), values)

    def test_every_choice_of_public_file_can_change_the_colours(self):
        arms = ("litert-lm-gpu", "llama.cpp-gpu", "mlx-swift", "executorch-vulkan")
        examples = (
            ("decode_tps", 5, (100, 90, 70), (110, 115, 70), (1,)),
            ("decode_tps", 5, (100, 90, 70), (120, 110, 70), (1,)),
            ("decode_tps", 20, (120, 95, 80, 87), (150, 95, 80, 102), (3,)),
            ("ttft_ms", 30, (130, 100, 200), (65, 100, 200), (0,)),
            ("decode_tps", 5, (104, 100, 70), (106, 100, 70), (0,)),
            ("decode_tps", 5, (110, 86, 80, 80), (110, 86, 84, 84), ()),
        )

        def points(values):
            return {i: {"arm": arm, "a": a, "sitting": "one", "decode_tps": value, metric: value}
                    for i, (arm, value) in enumerate(zip(runtimes, values))
                    for _, a in [cell("android", arm, [value] * 3, metric=metric)]}

        def colours(metric, swaps):
            shown = {**front, **{i: point for i, (_, point) in swaps.items()}}
            return board.row_marks("android", SHORT, {i: (p["arm"], p["a"]) for i, p in shown.items()}, metric,
                                   estimate={i: p[metric] for i, p in shown.items()})

        for (metric, width, values, faster, swaps), front_green in zip(examples, ((0,), (0,), (0,), (0, 1), (0, 1), (0,))):
            for runtimes in (arms, (arms[1], arms[0], *arms[2:])):
                with self.subTest(metric=metric, front=values, runtimes=runtimes), patch.object(row_colours, "width", return_value=width):
                    front, other = points(values), points(faster)
                    picked = {i: [(p, [p])] for i, p in other.items() if p[metric] != front[i][metric]}
                    before = colours(metric, {}).marks
                    self.assertEqual(before, dict.fromkeys(front_green, "best"))
                    if faster == (120, 110, 70):
                        self.assertEqual(colours(metric, {i: (0, other[i]) for i in picked}).marks, before)
                    got = board.file_colours("android", SHORT, front, picked, [metric], lambda p, m: p[m], colours)
                    if swaps:
                        self.assertEqual(list(got), [metric])
                        self.assertEqual(got[metric]["GPU"].before, before)
                        self.assertEqual(got[metric]["GPU"].swaps, [swaps])
                    else:
                        self.assertEqual(got, {})
                        for size in range(1, len(picked) + 1):
                            for choice in itertools.combinations(picked, size):
                                self.assertEqual(colours(metric, {i: (0, other[i]) for i in choice}).marks, before)

    def test_a_word_in_a_models_reply_names_no_phone(self):
        """A model wrote of the pixels of a picture, and the check of the stored files took its record for a phone's."""
        import test_published_devices as check
        name = published_devices.names()[0]
        said = {"outputSample": f'It finds {name.split()[0].lower()} changes, in "2" s.', "metrics": {"decode_tps": 105.9}}
        with tempfile.TemporaryDirectory() as folder:
            root = pathlib.Path(folder)
            for path, text in {"devices/unpublished.tsv": "Not published.\n" + name + "\n" + name.split()[0] + "\n",
                               "results/raw/a-mac/reply.jsonl": json.dumps(said) + "\n",
                               "results/raw/a-mac/note.jsonl": json.dumps({**said, "note": f"beside a {name}"}) + "\n",
                               "results/raw/a-mac/phone.jsonl": json.dumps({**said, "device": name}) + "\n"}.items():
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).write_text(text, encoding="utf-8")
            subprocess.run(["git", "init", "-q", folder], check=True)
            subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
            self.assertEqual({(pathlib.Path(path).name, kind) for path, _, kind in check.check(root)}, {("note.jsonl", "measurement"), ("phone.jsonl", "record")})

    def test_a_new_phone_uses_plain_widths_until_its_group_has_a_line(self):
        widths = board.widths
        phone = f"Test phone ({published_devices.names()[1]}-35)"
        args = "android", "CPU", "decode_tps", SHORT

        reference = next(code for code, name in widths.DEVICES if name == widths.line(*args)["largest_device"])

        def compare(device):
            pair = [cell("android", arm, [v] * 3, minutes=minutes, device=device, cpu_cap_start_drop_pct="0")
                    for arm, v, minutes in (("litert-lm-cpu", 112, (1, 4, 5)), ("onnxruntime-genai-cpu", 100, (2, 3, 6)))]
            excluded = cell("android", "llama.cpp", [150] * 3, device=device, cpu_cap_start_drop_pct="0")
            marks = board.row_marks("android", SHORT, dict(enumerate([*pair, excluded])), outside={2: "reply failed"})
            return marks, board.order("android", SHORT, *pair)

        with tempfile.TemporaryDirectory() as folder, patch.object(board, "set_line", SET_LINE), chat_widths():
            local = pathlib.Path(folder) / "widths-local.tsv"
            with patch.object(widths, "LOCAL_TSV", local):
                self.assertEqual(widths.said(*args, phone), "10 %, not measured yet")
                for place, expected in (("CPU", [10, 10, 10]), ("GPU", [20, 30, 30]), ("NPU", [20, 30, 30])):
                    self.assertEqual([row_colours.width("android", place, m, SHORT, phone) for m in widths.NUMBER], expected)
                public = compare(reference)
                self.assertEqual(public[0].marks, {0: "best", 2: "grey"})
                self.assertEqual(public[1], (0, board.SAME_BITS))
                self.assertEqual(compare(phone), public)
                state = "litert-lm-cpu", "decode_tps", LONG, FIRST, FULL
                self.assertIsNone(widths.state_line("android", phone, *state))
                sample = dict(widths.line(*args), width_percent="25", measured_on=phone)
                move = dict(widths.state_line("android", reference, *state), measured_on=phone, width_percent="55")
                gpu = dict(sample, processor="GPU", width_percent="35")
                with local.open("w", encoding="utf-8", newline="") as fh:
                    widths.write(fh, [sample, gpu, move])
                self.assertEqual(widths.state_line("android", phone, *state)["width_percent"], "55")
                self.assertEqual(widths.said(*args, phone), "25 %")
                alias = f"Test phone (DDP {published_devices.names()[1]}-35)"
                self.assertEqual(widths.width(*args, alias), 25)
                self.assertEqual(board.set_line(*args, phone), 25)
                self.assertEqual(widths.width("android", "GPU", "decode_tps", SHORT, phone), 35)
                self.assertEqual(row_colours.width("android", "NPU", "decode_tps", SHORT, phone), 20)
                self.assertEqual(widths.width("android", "GPU", "prefill_tps", SHORT, phone), 30)
                self.assertEqual(row_colours.width("android", "CPU", "decode_tps", SHORT, phone), 25)
                self.assertEqual(board.row_legend(SHORT, phone), board.row_legend())
                spread = dict(task=SHORT, shown_ranges={"decode_tps": [100, 112, 3]})
                self.assertEqual(board.runs_apart("android", "CPU", dict(spread, device=phone)), ())
                self.assertEqual(board.runs_apart("android", "CPU", dict(spread, device=reference)), (100, 112))
                marks, order = compare(phone)
                self.assertEqual(marks.marks, {0: "best", 1: "best", 2: "grey"})
                self.assertIsNotNone(marks.wide)
                self.assertIsNone(order)
                self.assertEqual(compare(reference), public)

    def test_the_short_chat_has_widths_of_its_own(self):
        def marks(task, metric="decode_tps"):
            values = {"a": 300, "b": 240, "c": 100, "d": 200}
            arms = "litert-lm-gpu", "llama.cpp-gpu", "mlx-swift-gpu", "executorch-vulkan"
            line = {k: cell("android", arm, (v - .1, v, v + .1), NATIVE, cold=False, metric=metric) for (k, v), arm in zip(values.items(), arms)}
            got = board.row_marks("android", task, line, metric, estimate=values, outside={"d": "reply failed"})
            return got.marks, bool(got.wide)
        with patch.object(row_colours.widths, "line", lambda plat, place, metric, task="", device="": None if place == "NPU" else {"width_percent": "50" if task == "short-chat" else "5"}):
            self.assertEqual([marks("short-chat"), marks(NATIVE)],
                             [({"a": "best", "b": "best", "d": "grey"}, True), ({"a": "best", "d": "grey"}, False)])
            self.assertEqual(marks("short-chat", "ttft_ms"), ({"c": "best", "d": "grey"}, False))
            self.assertEqual([row_colours.width("android", "NPU", "decode_tps", task) for task in ("short-chat", NATIVE)], [50, 5])       # the GPU's
        with patch.object(row_colours.widths, "line", return_value=None):
            self.assertEqual(row_colours.width("a new system", "GPU", "decode_tps"), 5)
        with chat_widths():
            self.assertEqual([row_colours.width("android", "CPU", metric, SHORT) for metric in row_colours.NUMBERS], [5, 80, 40])
            self.assertEqual(board.row_legend(SHORT), board.row_legend())

    def test_short_words_for_the_reasons_in_the_tables(self):
        """Read the producers, independently of NOTE_WORDS. Keep formatted reasons together, including both arms of a choice."""
        import ast
        sources = {
            "render_leaderboard": """
                _one_file _one_form _heavier_file _other_sizes _cores_and_threads _phone_cpu_unlike _phone_heat _start_unlike
                _length_unknown unlike _asked _warm_start_words _heat_words _counts_missing _other_replies _clocks_differ
                known_low known_wrong held_back _out_of_reach _older _rest_apart _blocked _holds beyond_conditions order read_from
                set_words slowed_words undecided _own_files not_ranked _state_note order_notes files_note form_notes _form_size
                android_marks rising_reason ceiling_note memory_note cache_words file_words _mlx_words _noted beside_words""",
            "row_colours": "_of_itself _known_of _wrong_itself row_marks",
            "history_page/standings": "marks number_notes",
            "history_page/page": "own_notes form_note number answer",
            "fastest_forms": "sentence",
            "form_answers": "answer",
            "prompt_clock": "speed of_runs first_token first_token_of_runs",
            "run_flags": "_replies parts_words told_kind stopped_words",
            "render_dashboard": "cap_mark",
        }

        def phrases(node):
            if isinstance(node, ast.JoinedStr):
                yield "".join(v.value if isinstance(v, ast.Constant) else "3" for v in node.values)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                yield node.value
            else:
                for child in ast.iter_child_nodes(node):
                    yield from phrases(child)

        reasons = set()
        for module, names in sources.items():
            tree = ast.parse((ROOT / "scripts" / (module + ".py")).read_text(encoding="utf-8"))
            functions = {f.name: f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)}
            nodes = []
            for name in names.split():
                f = functions[name]
                nodes.extend(f.body[1:] if ast.get_docstring(f) else f.body)
            # Follow the constants used here, such as OVERLAP and the words for a missing clock.
            used = {n.id for node in nodes for n in ast.walk(node) if isinstance(n, ast.Name)}
            nodes.extend(a.value for a in tree.body if isinstance(a, ast.Assign)
                         and any(n.id in used for target in a.targets for n in ast.walk(target) if isinstance(n, ast.Name)))
            reasons.update(w for node in nodes for w in phrases(node) if " " in w.strip() and not w.startswith(" "))
        self.assertTrue(any(w.startswith("another form of ") for w in reasons))
        self.assertIn(board.SCATTER, reasons)
        for why in sorted(reasons):
            with self.subTest(why=why):
                self.assertNotEqual(board.note_words(why), "not measured the same way")

    def test_short_words_keep_the_difference_that_matters(self):
        for why, words in (
            ("Another form of MLX (its Python package); for this model the comparison reads its Swift package", "the comparison uses another form"),
            ("a slower form of MLX (its Swift package); the comparison reads its Python package", "a slower form of the same runtime"),
            ("A faster public form of llama.cpp is known; it has not been measured here yet. The form: a file with 4 bits", "a faster form not measured here"),
            ("another public form of MLX may be faster here too (Python): it was measured in another task", "another form may be faster"),
            ("another public form of llama.cpp is a lighter file that has not been run here", "lighter file not run here"),
            ("another public form of MLX was measured here, up to 1.2 times as fast (Python)", "another form measured faster"),
            ("no more than 30 % apart, and one program has been that far from itself here inside one set of runs", "too near to tell"),
            ("not measured alike (two sets of runs, and nobody has counted how far two of them differ here); the lead is larger", "measured in different sets of runs"),
            ("not measured alike (the cores were not recorded); the lead is larger", "CPU cores not recorded"),
            ("not measured in turns that change direction", "not measured in turns"),
            ("the starts of the two overlap: 10 to 20 against 12 to 24 ms", "the runs overlap"),
            ("with 2 launches on one side no lead is enough here", "too few starts"),
            ("the reply did not start at the same place", "only one reply followed a prompt"),
            ("the model files have different bits (output 4 vs 8)", "files of different bits"),
            ("the model file of one side is not published", "a file nobody can download"),
        ):
            self.assertEqual(board.note_words(why), words, why)

    def test_an_unforeseen_reason_keeps_its_own_beginning(self):
        for end in ("", "; more: later", " (twice); more", ": more (twice)", ". More; later"):
            self.assertEqual(board.note_words("With MLX 1.2 the fan stopped" + end), "with MLX 1.2 the fan stopped")
        self.assertEqual(board.note_words("Not measured the same way"), "not measured the same way")
        self.assertEqual(board.note_words("Not measured the same way: measured on different days"), "measured on different days")

    def test_another_form_says_nothing_against_the_measurements(self):
        why = "another form of MLX (its Python package); for this model the comparison reads its Swift package"
        row = board.RowMarks({}, {}, {}, (board.note_words(why), why), {}, None)
        rows = dict.fromkeys("CDE", row)
        sentence = "this holds for every row of this table: the comparison uses another form."
        self.assertEqual(board.table_note(rows), ("T" + sentence[1:], {}))
        rows.update(dict.fromkeys("AB", row._replace(note=None)))
        self.assertEqual(board.table_note(rows), ("Except for A and B, " + sentence, {}))

    def test_three_different_notes_for_the_clock_at_the_start(self):
        def note(drops, lab=False):
            a, b = ({"cpu_start_drops": start, "lab_phone": lab} for start in ((0, 0), drops))
            (reason, _, _), = board._start_unlike("android", a, b, one_job=False)
            return row_colours.note_words(reason)
        self.assertEqual([note(None), note((10, 10)), note((10, 10), lab=True)],
                         ["CPU clock at the start not recorded", "CPU clock already lowered at the start", "CPU clock not held alike"])

    def test_the_short_chat_colours_include_the_edge_of_each_width(self):
        arms = ("litert-lm-cpu", "llama.cpp", "onnxruntime-genai")
        self.assertEqual({board.place("android", arm) for arm in arms}, {"CPU"})
        with chat_widths():
            self.assertEqual([row_colours.width("android", "CPU", metric, "short-chat") for metric in ("prefill_tps", "ttft_ms")], [80, 40])
            for metric, values, letters, wide in (("prefill_tps", (181, 181, 100), "gg.", False), ("prefill_tps", (180, 180, 100), "ggg", True), ("prefill_tps", (179, 179, 100), "ggg", True), ("prefill_tps", (181, 104, 100), "gg.", True),
                                                  ("ttft_ms", (100, 100, 141), "gg.", False), ("ttft_ms", (100, 100, 140), "ggg", True), ("ttft_ms", (100, 100, 139), "ggg", True)):
                line = {arm: cell("android", arm, (v - .1, v, v + .1), NATIVE, cold=False, metric=metric) for arm, v in zip(arms, values)}
                got = board.row_marks("android", "short-chat", line, metric, estimate=dict(zip(arms, values)))      # the values as they are: the test is about the width
                with self.subTest(metric=metric, values=values):
                    self.assertEqual("".join({"best": "g", "worst": "r"}.get(got.marks.get(arm), ".") for arm in arms), letters)
                    self.assertEqual(bool(got.wide), wide)
                    self.assertNotIn("not compared", board.table_note({"A": got, "B": got})[0])
                    long_text = board.row_marks("android", NATIVE, line, metric, estimate=dict(zip(arms, values)))
                    self.assertEqual(long_text.marks, {arm: "best" for arm in (arms[:2] if metric == "ttft_ms" or values[0] == values[1] else arms[:1])})       # a long text has the small width

    def test_where_one_file_moves_by_more_than_twice_nothing_is_compared(self):
        def row_of(arms, metric, task="short-chat", change=None):
            line = {arm: cell("android", arm, (v - .1, v, v + .1), NATIVE, cold=False, metric=metric) for arm, v in zip(arms, (300, 200, 100))}
            for arm, new in (change or {}).items():
                line[arm] = arm, dict(line[arm][1], **new)
            return board.row_marks("android", task, line, metric, estimate=dict(zip(arms, (300, 200, 100))) if metric == "decode_tps" else None)
        cpu, gpu = ("litert-lm-cpu", "llama.cpp", "onnxruntime-genai"), ("litert-lm-gpu", "llama.cpp-gpu", "mlx-swift-gpu")
        known, usual = row_colours.widths.width, row_colours.widths.line
        self.assertEqual({board.place("android", arm) for arm in cpu}, {"CPU"})
        there = lambda plat, at, metric, task: (plat, at, task) == ("android", "CPU", "short-chat") and metric != "decode_tps"  # noqa: E731
        none = lambda plat, at, metric, task="", device="": None if there(plat, at, metric, task) else known(plat, at, metric, task, device)  # noqa: E731
        far = lambda plat, at, metric, task="", device="": dict(usual(plat, at, metric, task, device), width_percent="101") if there(plat, at, metric, task) else usual(plat, at, metric, task, device)  # noqa: E731
        for name, new in (("width", none), ("line", far)):       # the reader says that there is none, or the file has more than twice
            with patch.object(row_colours.widths, name, new):
                for metric, words in (("prefill_tps", "prompt speeds"), ("ttft_ms", "times to the first word")):
                    sentence = f"The {words} on the CPU are not compared: two runs of the same file differ too much there."
                    got = row_of(cpu, metric)
                    self.assertEqual((got.marks, got.why, got.note, got.wide, set(got.pairs.values()), len(got.pairs), got.uncompared), ({}, {}, None, None, {"numbers"}, 6, (sentence,)))
                    self.assertEqual(board.table_note({"A": got, "B": got, "C": row_of(gpu, metric)._replace(note=None, wide=None)}), (sentence, {}))
                    # a broken reply stays grey; the other processor of the row, the reply and the texts are compared as ever
                    broken = row_of(cpu, metric, change={"llama.cpp": {"cold_told": run_flags.SAID[run_flags.BROKEN], "warm_told": run_flags.SAID[run_flags.BROKEN]}})
                    self.assertEqual((broken.marks, broken.uncompared), ({"llama.cpp": "grey"}, (sentence,)))
                    both = board.row_marks("android", "short-chat", {arm: cell("android", arm, (v - .1, v, v + .1), NATIVE, cold=False, metric=metric) for arm, v in zip(cpu[:2] + gpu[:2], (300, 100) * 2)}, metric)
                    self.assertEqual((set(both.marks), both.uncompared), ({gpu[0]} if metric == "prefill_tps" else {gpu[1]}, (sentence,)))
                    self.assertEqual((tuple(row_of(cpu, metric, NATIVE).marks.values()), row_of(cpu, metric, NATIVE).uncompared), (("best",), ()))
                self.assertEqual((row_of(cpu, "decode_tps").marks, row_of(cpu, "decode_tps").uncompared), ({cpu[0]: "best"}, ()))
                self.assertEqual(board.row_legend("short-chat"), board.row_legend())
        # a place without a line never has another place's; an NPU alone has the GPU's until it has its own
        with patch.object(row_colours.widths, "line", lambda plat, at, metric, task="", device="": {"width_percent": "20"} if at == "GPU" else None):
            self.assertEqual([row_colours.width("android", at, "prefill_tps", "short-chat") == 20 for at in ("GPU", "NPU", "CPU")], [True, True, False])

    def test_a_number_that_is_out_is_grey_and_takes_no_colour(self):
        said = lambda code: lambda a: dict(a, cold_told=run_flags.SAID[code], warm_told=run_flags.SAID[code])  # noqa: E731
        rows = (((300, 200, 100), 0, "xg-"), ((195, 200, 100), 0, "xg-"), ((300, 200, 100), 2, "g-x"), ((300, 200), 0, "x-"))
        for values, at, marks in rows:
            for code in (run_flags.BROKEN, run_flags.NO_PROMPT, run_flags.OFF_TASK):
                got = self.colours(values, change={at: said(code)})
                self.assertEqual((self.letters(values, change={at: said(code)}), got.why, got.notes, got.note), (marks, {"abc"[at]: run_flags.SAID[code]}, {}, None))
            got = self.colours(values, outside={"abc"[at]: "ran on the CPU"})
            self.assertEqual((self.letters(values, outside={"abc"[at]: "ran on the CPU"}), got.why), (marks, {"abc"[at]: "ran on the CPU"}))
        self.assertEqual(self.colours((300, 200, 100), "prefill_tps", {0: lambda a: dict(a, prompt_clock_early_n=3)})[:2],
                         ({"a": "grey", "b": "best"}, {"a": board.WRONG_CLOCK}))
        # a reply that can be read keeps its colour, and the ※ says what is odd; where every engine's is like that, the model does it
        for code in (run_flags.REPEATS, run_flags.NO_ANSWER, run_flags.OTHER_WORDS):
            got = self.colours((300, 200, 100), change={0: said(code)})
            self.assertEqual((got.marks, got.why, {k: len(v) for k, v in got.notes.items()}, got.note), ({"a": "best"}, {}, {"a": 1}, None), code)
        got = self.colours((300, 200, 100), change=dict.fromkeys(range(3), said(run_flags.REPEATS)))
        self.assertEqual((got.marks, got.notes), ({"a": "best"}, {}))

    def test_a_prompt_speed_whose_first_word_was_not_timed(self):
        few = lambda got: {k: [words for words, _ in v] for k, v in got.notes.items()}  # noqa: E731
        for value, marks in ((150, "-g-"), (250, "gg-"), (300, "g--"), (110, "-g-")):       # it is painted by the one number that the caller hands over
            got = self.colours((300, 200, 100), "prefill_tps", estimate={"a": value, "b": None})
            self.assertEqual((self.letters((300, 200, 100), "prefill_tps", estimate={"a": value}), few(got)["a"], "b" in got.notes), (marks, [row_colours.UNTIMED], False), value)
            self.assertEqual((got.pairs["a", "b"], got.pairs["c", "a"]), ("numbers", "numbers"))      # no order was read from it
        # without one it goes by the number its orders are read from, and has a colour too
        untimed = {0: lambda a: dict(a, prompt_words=["LiteRT-LM's first output token was not timed: its prompt speed is an estimate"])}
        got = self.colours((300, 200, 100), "prefill_tps", untimed)
        self.assertEqual((got.marks, few(got)["a"], "b" in got.notes), ({"a": "best"}, [row_colours.UNTIMED], False))
        self.assertEqual(row_colours.UNTIMED, "estimated: the first word was not timed in this run")      # ./bench compare knows such a number by it

    def test_a_colour_that_no_order_carries_keeps_a_mark(self):
        def few(got):
            self.assertEqual(got.marks, {"a": "best"})
            return {k: [words for words, _ in v] for k, v in got.notes.items()}, got.note and got.note[0]
        # beside the number that it concerns, once
        self.assertEqual(few(self.colours((300, 200, 100), change={2: EIGHT})), ({"c": ["other bits"]}, None))
        self.assertEqual(few(self.colours((300, 200, 100), change={2: {"beside_cores": "6"}})), ({"c": ["other programs ran beside it"]}, None))
        # and beside one in between that has no colour: the others' colours stand on it
        self.assertEqual(few(self.colours((300, 200, 100), change={1: EIGHT})), ({"b": ["other bits"]}, None))
        self.assertEqual(few(self.colours((300, 200, 100), change={1: {"beside_cores": "6"}})), ({"b": ["other programs ran beside it"]}, None))
        with patch.object(board, "known_low", lambda plat, arm, a: "more threads than cores (9 on 4)" if arm.startswith("llama.cpp") else ""):
            self.assertEqual(few(self.colours((300, 200, 100), arms=("litert-lm-gpu", "mlx-swift-gpu", "llama.cpp-gpu"))), ({"c": ["more threads than cores"]}, None))
        old = lambda times: lambda a: dict(a, open={"decode_tps": {"times": times, "words": ["older version, to be measured again"]}})  # noqa: E731
        for times, at, key in ((1.02, 0, "a"), (None, 2, "c")):
            self.assertEqual(few(self.colours((300, 200, 100), change={at: old(times)})), ({key: ["older version v1"]}, None))
        got = self.colours((300, 200, 100), unlike={"a": "first runs of one runtime"})
        self.assertEqual(few(got), ({"a": ["first runs of one runtime"]}, None))
        self.assertEqual((got.pairs["a", "b"], got.pairs["b", "c"]), ("numbers", "order"))
        # files of two kinds in a row of two: it concerns the row
        got = self.colours((300, 100), change={1: EIGHT})
        self.assertEqual((got.marks, got.notes, got.note[0]), ({"a": "best"}, {}, "files of different bits"))
        for why in (board.OVERLAP, board.SCATTER, board.NEAR_FIRST, "the model file of one side is not published"):
            self.assertNotIn(board.note_words(why), (board.note_words("a reason that nobody has a word for"), "files of different bits"))

    def test_a_reason_of_most_rows_is_said_once(self):
        row_ = lambda words, wide=None: board.RowMarks({}, {}, {}, words and (words, words + ", and more"), {}, wide and (wide, wide + ", and more"))  # noqa: E731
        days, state, wide = "measured on different days", "timed in different states", row_colours.WIDE
        self.assertEqual(board.table_note({"A": row_(days), "B": row_(days), "C": row_(state), "D": row_(days), "E": row_(None)}),
                         ("Except for C and E, the numbers in this table were measured on different days.", {"C": state}))
        self.assertEqual(board.table_note({"A": row_(days), "B": row_(days)}), ("The numbers in this table were measured on different days.", {}))
        self.assertEqual(board.table_note({"A": row_(days), "B": row_(None)}), ("", {"A": days}))      # half is not more than half
        self.assertEqual(board.table_note({"A": row_(days, wide), "B": row_(days), "C": row_(state, wide)}),
                         (f"Except for C, the numbers in this table were measured on different days. Except for B, green numbers of one row lie more than 5 % apart: {wide}.", {"C": state}))
        self.assertEqual(board.table_note({"A": row_(state, wide), "B": row_(days), "C": row_(None)}), ("", {"A": f"{state}; {wide}", "B": days}))
        self.assertEqual(board.table_note({}), ("", {}))
        # a row that has the reason too, behind another one that more of its pairs share, is no exception and keeps its own
        self.assertEqual(board.table_note({"A": row_(days), "B": row_(days), "C": row_(state)._replace(reasons=(state, days))}), ("The numbers in this table were measured on different days.", {"C": state}))
        self.assertEqual(board.table_note({"A": row_(days), "B": row_(state)._replace(reasons=(state, days)), "C": row_(None)}),
                         ("Except for C, the numbers in this table were measured on different days.", {"B": state}))
        line = {k: cell("mac", arm, (v - .1, v, v + .1), NATIVE, campaign=f"results/raw/{where}", **more) for k, arm, v, where, more in (
            ("a", "mlx-swift", 300, "one", {}), ("b", "llama.cpp", 200, "two", {}), ("c", "mlx-swift", 100, "one", EIGHT))}
        got = board.row_marks("mac", NATIVE, line)
        self.assertEqual((got.reasons[0], "measured in different sets of runs" in got.reasons), (got.note[0], True))
        # nor is one whose only pair with the reason has no colour: a mark stands on a colour, the sentence under the table does not
        sets = "measured in different sets of runs"
        apart = next(w for w in board.not_ranked("mac", NATIVE, line["a"], line["b"]) if board.note_words(w) == sets)
        line = {k: cell("mac", arm, (v - .1, v, v + .1), NATIVE) for k, arm, v in (("a", "mlx-swift", 400), ("b", "llama.cpp", 300), ("c", "litert-lm", 200), ("d", "mlx-swift", 100))}
        with patch.object(row_colours, "_known_of", lambda plat, task, one, other, *_: ("order", []) if "mlx-swift" in (one[0], other[0]) else ("numbers", [apart])):
            got = board.row_marks("mac", NATIVE, line)
        self.assertEqual((got.marks, got.note, got.pairs["b", "c"], got.reasons), ({"a": "best"}, None, "numbers", (sets,)))
        self.assertEqual(got.notes, {k: [(state, "not timed in the same state")] for k in ("a", "c")})
        self.assertEqual(board.table_note({"A": row_(sets), "B": got}), ("The numbers in this table were measured in different sets of runs.", {}))

    def test_each_processor_has_its_own_colours(self):
        arms = ("litert-lm-gpu", "llama.cpp-gpu", "litert-lm-cpu", "llama.cpp")
        self.assertEqual((self.letters((300, 200, 40, 20), arms=arms), ("a", "c") in self.colours((300, 200, 40, 20), arms=arms).pairs), ("g-g-", False))
        self.assertEqual(self.letters((300, 200, 40), arms=arms), "g--")

    def test_a_prompt_of_one_token_has_no_order_with_a_mixture_of_experts(self):
        """LiteRT-LM's own benchmark repeats one token. A model without experts reads that like any other prompt, and a text task has a text."""
        experts, dense = "org/Some-26B-A4B-it", "org/Some-E4B-it"
        for model, task, known in ((experts, NATIVE, True), (dense, NATIVE, False), (experts, LONG, False)):
            for metric, values, word in (("prefill_tps", (1600, 1000, 990), "too high"), ("ttft_ms", (600, 1000, 1010), "too short"), ("decode_tps", (160, 100, 99), "")):
                mine, *others = (cell("mac", arm, [v] * 3, task, metric=metric, model_id=model) for arm, v in zip(("litert-lm", "mlx-swift", "llama.cpp"), values))
                wrong = known and bool(word)
                self.assertEqual(board.known_wrong("mac", task, *mine, metric), f"{word}, {board.ONE_TOKEN_PROMPT}" if wrong else "", (model, task, metric))
                self.assertEqual([board.known_wrong("mac", task, *x, metric) for x in others], ["", ""])
                self.assertEqual(board.ONE_TOKEN_PROMPT in board._blocked("mac", task, mine, others[0], metric), wrong)
                self.assertNotIn(board.ONE_TOKEN_PROMPT, board._blocked("mac", task, *others, metric))
                self.assertNotIn(board.ONE_TOKEN_PROMPT, board._blocked("mac", task, mine, mine, metric))      # two versions of one program read the same prompt
                got = board.row_marks("mac", task, dict(zip("abc", (mine, *others))), metric)
                self.assertEqual((got.marks.get("a"), "a" in got.why), ("grey", True) if wrong else (got.marks.get("a"), False), (model, task, metric))
                if wrong:
                    self.assertIsNone(board.order("mac", task, mine, others[0], metric))
                    self.assertNotIn("grey", (got.marks.get("b"), got.marks.get("c")))

    def test_the_check_of_a_list_works_without_the_list_of_models(self):
        """A copy of the check without models/tracked-models.json does not know whether a row asks for the repeated token."""
        import validate_cells
        row = "litert-lm", "litert-community/gemma-4-26B-A4B-it-litert-lm/gemma-4-26B-A4B-it", NATIVE, {}
        self.assertTrue(validate_cells.one_token(*row))
        with patch.object(board, "mixture_of_experts", side_effect=FileNotFoundError):
            self.assertEqual(validate_cells.one_token(*row), "")

    def test_a_mixture_of_experts_is_known_by_its_config(self):
        """The model list has the number of experts from the config.json; the name decides only for a model that the list says nothing of."""
        for ref, experts in (("unsloth/GLM-4.7-Flash-GGUF/GLM-4.7-Flash-Q4_0.gguf", True), ("mlx-community/GLM-4.7-Flash-4bit", True), ("inclusionAI/Ling-3.0-tiny-int4", True),
                             ("litert-community/gemma-4-E2B-it-litert-lm/gemma-4-E2B-it.litertlm", False), ("nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-BF16", False),
                             ("org/New-30B-A3B", True), ("org/New-E4B", False)):
            self.assertEqual(board.mixture_of_experts(ref), experts, ref)
        glm = cell("mac", "litert-lm", [100] * 3, NATIVE, model_id="unsloth/GLM-4.7-Flash-GGUF", model_file="GLM-4.7-Flash-Q4_0.gguf")
        self.assertTrue(board.one_token_prompt(NATIVE, *glm, "prefill_tps"))
        listed = [{"base": "org/Big", "experts": 64, "files": [{"repo": "org/Shared", "file": "big.gguf"}]}, {"base": "org/Small-A3B", "experts": 0, "files": [{"repo": "org/Shared", "file": "small.gguf"}]},
                  {"base": "org/Unread-A3B", "experts": None, "files": []}, {"base": "org/Older-A3B", "files": []}, {"base": "org/Older", "files": []}]
        self.addCleanup(board._listed_experts.cache_clear)
        with patch.object(board, "_tracked_models", lambda: listed):
            board._listed_experts.cache_clear()
            for ref, experts in (("org/Shared/big.gguf", True), ("org/Shared/small.gguf", False), ("org/Shared/other-a3b.gguf", True), ("org/Shared/other.gguf", False), ("org/Small-A3B", False),
                                 ("org/Unread-A3B", True), ("org/Older-A3B", True), ("org/Older", False)):
                self.assertEqual(board.mixture_of_experts(ref), experts, ref)
            for experts, known in ((64, True), (0, False), (None, True)):       # a model on no list: its own config, then its name
                self.assertEqual(board.mixture_of_experts("org/Mine-A3B/x.gguf", experts), known)
            self.assertFalse(board.mixture_of_experts("org/Small-A3B/x.gguf", 64), "the list goes first")

    def test_a_number_that_is_known_to_be_wrong_is_grey(self):
        """ExecuTorch with more threads than cores: two rows were run again with as many threads as cores, so they are known to read too low. The others may."""
        crowd = {"cpu_threads": "9", "cpu_mask": "f0", "device": "Pixel 8a", "engine_version": "v1.5.1"}
        tested, other = "Qwen3-0.6B-ET1.5.1-xnnpack-8da4w.pte", "Qwen3-1.7B-ET1.5.1-xnnpack-8da4w.pte"
        for file, task, more, known in ((tested, SHORT, {}, True), (tested, LONG, {}, True), (tested, NATIVE, {}, False), (other, SHORT, {}, False), (tested, LONG, {"cpu_threads": "4"}, False)):
            one = cell("android", "executorch-xnnpack", [30] * 3, task, model_file=file, **{**crowd, **more})
            said = [board.known_wrong("android", task, *one, metric) for metric in ("decode_tps", "prefill_tps", "ttft_ms", "mem_peak_mb")]
            self.assertEqual(said, ["too low, more threads than cores (9 on 4)" if known else ""] * 2 + ["", ""], (file, task))
            got = board.row_marks("android", task, {"a": one, "b": cell("android", "litert-lm-cpu", [20] * 3, task), "c": cell("android", "llama.cpp", [10] * 3, task)})
            self.assertEqual((got.marks, got.why), ({"a": "grey", "b": "best"}, {"a": said[0]}) if known else ({"a": "best"}, {}))
        # one version on one day, before and after our runner began to delete the weight cache
        with patch.object(board, "CACHE_DELETED_SINCE", "2026-12-19T01:30"):
            for minutes, wrong in ((range(3), ""), (range(40, 43), "too high, the launch built its weight cache")):
                one = cell("mac", "litert-lm", [30] * 3, LONG, minutes=minutes, day="2026-12-19", mem_footprint_peak_mb="990")
                self.assertEqual([board.known_wrong("mac", LONG, *one, metric) for metric in ("mem_peak_mb", "decode_tps")], [wrong, ""])
                self.assertEqual(board.memory_note("mac", *one), (board.MEMORY_WORDS[board.CACHE_BUILT], board.MEM_APART[board.CACHE_BUILT]) if wrong else None)
        # the records of an older day do not say which of the two it was
        older = [cell("mac", arm, [30] * 3, LONG, day=day, mem_footprint_peak_mb="990") for arm, day in (("litert-lm", "2026-11-24"), ("litert-lm", "2026-11-25"), ("litert-lm-cpu", "2026-11-24"))]
        self.assertEqual([board.memory_note("mac", *one) for one in older], [board.CACHE_NOT_READ, None, None])

    def test_about_the_same_is_a_result_and_not_known_yet_is_none(self):
        """Inside the line that the pair has to pass, with every condition met; nothing else is called that."""
        def pair(mine, its, plat="mac", arms=("mlx-swift", "llama.cpp"), task=NATIVE, beside=({}, {}), **more):
            return [cell(plat, arm, mid if isinstance(mid, tuple) else (mid - .1, mid, mid + .1), task, **more, **b) for arm, mid, b in zip(arms, (mine, its), beside)]

        def same(two, metric="decode_tps", plat="mac", task=NATIVE):
            got = [board.about_the_same(plat, task, *x, metric) for x in (two, two[::-1])]
            self.assertEqual(*got)
            self.assertFalse(got[0] and board.order(plat, task, *two, metric), two)
            return got[0]
        self.assertEqual([same(pair(20, v)) for v in (20, 20.9, 21.2, 40)], ["within 5 %", "within 5 %", "", ""])
        # further apart than the line, and the runs overlap: more runs may settle it
        overlap = pair(20, (20.05, 22, 22.1))
        self.assertEqual(same(overlap), "")
        self.assertRegex(board.order_words("mac", NATIVE, *overlap), r"^no order: the (runs|starts) of the two overlap: [\d.,]+ to [\d.,]+ against [\d.,]+ to [\d.,]+ tok/s$")
        # and so it says beside another reason, also beside a question that could only make the faster side faster; where they do not overlap it is not said
        for its, says in (((20.05, 22, 22.1), True), ((29.9, 30, 30.1), False)):
            two = pair(20, its)
            two[1] = (two[1][0], {**two[1][1], "open": {"decode_tps": {"times": None, "words": ["a newer build may be faster"]}}})
            why = board.why_none("mac", NATIVE, *two)
            self.assertIn("a newer build may be faster", why[0])
            self.assertEqual([w for w in why if "overlap" in w], ["the runs of the two overlap: 19.9 to 20.1 against 20.1 to 22.1 tok/s"] if says else [])
        # the middles lie near each other and the runs do not: open, on one side or on both
        for mine, its, says in (((15, 20, 25), (16, 20, 24), ""), ((15, 20, 25), 20, ""), ((19.2, 20, 20.9), (19.1, 20, 20.8), "within 5 %")):
            two = pair(mine, its)
            self.assertEqual(same(two), says, (mine, its))
            self.assertEqual(board.order_words("mac", NATIVE, *two), "no order: " + (f"about the same ({says})" if says else board.SCATTER))
        # an open question that reaches past the line, one that does not, and one of unknown size
        for times, says in ((1.2, ""), (1.02, "within 5 %"), (None, "")):
            two = pair(20, 20.1)
            two[1] = (two[1][0], {**two[1][1], "open": {"decode_tps": {"times": times, "words": ["a newer build may be faster"]}}})
            self.assertEqual(same(two), says, times)
        # other programs beside a side: it may have lost what makes the two equal; as much beside both is nothing
        for cores in ("1.4", "2.6", "4.5"):
            self.assertEqual(same(pair(20, 20.1, beside=({"beside_cores": cores}, {}))), "", cores)
        both = {"beside_cores": "1.4", "beside_read": "counted passes"}
        self.assertEqual(same(pair(20, 20.1, beside=(both, both))), "within 5 %")
        # a single launch, and here one launch a side gave false orders
        with patch.object(board, "_needs", lambda *x: (3, 10, 0)):
            self.assertEqual(same(pair(20, 20.1)), "")
        # two sets of runs: what one program differs by there comes on top of the distance
        for differ, its, says in ((4.8, 21, "within 10 %"), (4.8, 21.1, ""), (9.9, 20, "within 10 %"), (10.4, 20, ""), (math.inf, 20, "")):
            two = pair(20, its, beside=({}, {"campaign": "results/raw/2026-07-31-fixture-mac"}))
            with patch.object(board, "_blocked", lambda *x: []), patch.object(board, "_sittings_apart", lambda *x: differ):
                self.assertEqual(same(two), says, (differ, its))
        with patch.object(board, "_blocked", lambda *x: []), patch.object(board, "_sittings_apart", lambda *x: 4.8):     # Gemma 4 E2B on a Mac: 6.2 % apart
            self.assertEqual(same(pair(157.7, 167.4, beside=({}, {"campaign": "results/raw/2026-07-31-fixture-mac"}))), "")
        # two short first tokens that a clock can hardly tell apart have no order, and 32 ms is not about the same as 42
        for first, says, why in ((42, "", board.NEAR_FIRST), (33, "within 5 %", "about the same (within 5 %)")):
            two = [cell("mac", arm, (20, 20.1, 20.2), SHORT, ttft_ms=str(ms), harness_stamp="2026-07-30-protocol-r4") for arm, ms in (("litert-lm", first), ("mlx-swift", 32))]
            self.assertEqual(same(two, "ttft_ms", task=SHORT), says)
            self.assertEqual(board.order_words("mac", SHORT, *two, "ttft_ms"), "no order: " + why)
        # a device that slowed down: the pass that counts lies near the other side, the one before it does not
        for best, says in ((1.02, "within 5 %"), (1.25, "")):
            two = pair(20, 20.1)
            two[1] = (two[1][0], {**two[1][1], "slowed": {"decode_tps": (1 / best, (best,) * 3, (1, 1, 1))}})
            self.assertEqual(same(two), says, best)
        # the same question in more text: two first tokens may be as near because one prompt was shorter
        for its, says in (("21", "within 5 %"), ("63", "")):
            two = [cell("mac", arm, (20, 20.1, 20.2), SHORT, ttft_ms=str(ms), prompt_tokens=n, gen_tokens="128", harness_stamp="2026-07-30-protocol-r4") for arm, ms, n in (("mlx-swift", 100, "21"), ("llama.cpp", 101, its))]
            self.assertEqual(same(two, "ttft_ms", task=SHORT), says)
        with patch.object(board, "_needs", lambda *x: (4, 5, 0)):      # too few passes
            self.assertEqual(same(pair(20, 20)), "")
        with patch.object(board, "_blocked", lambda *x: ["not the same prompt"]):
            self.assertEqual(same(pair(20, 20)), "")

    def test_a_mac_cpu_number_says_how_busy_the_whole_machine_was_or_has_no_order(self):
        """A look at the programs misses those that live only a moment: from the evening of 2026-12-22 on up to 14 of 16 cores were busy where it saw less than one. A stored set
        of runs on a Mac's CPU from then on has the load of the whole machine on record (beside_read), or its numbers have no order, without a line in a table."""
        why, cpu, gpu = "how busy the computer was is not known", ("litert-lm-cpu", "llama.cpp-cpu"), ("litert-lm", "llama.cpp")
        for arms, day, name, read, stands in ((cpu, "2026-12-22", "dashboard-v1-x", "before the start", True), (cpu, "2026-12-23", "dashboard-v1-x", "before the start", False),
                                              (cpu, "2026-12-25", "cloud-week-x", "counted passes", False),
                                              (cpu, "2026-12-25", "dashboard-v1-x", "whole machine", True), (gpu, "2026-12-25", "dashboard-v1-x", "counted passes", True),
                                              (cpu, "2026-12-25", "compare-x", "before the start", True)):
            with self.subTest(arms=arms, day=day, name=name, read=read):
                pair = [cell("mac", arm, (v - .1, v, v + .1), SHORT, day=day, campaign=f"results/raw/{day}-{name}-mac", beside_cores="0.1", beside_read=read) for arm, v in zip(arms, (21, 42))]
                pair = [(arm, {**a, "launches": a["launches"] * 2}) for arm, a in pair]
                self.assertEqual((board.order("mac", SHORT, *pair) or [None])[0], 1 if stands else None)
                self.assertEqual(board.not_ranked("mac", SHORT, *pair), [] if stands else [why])
                self.assertEqual(board.beside_mark("mac", *pair[0]), "" if stands else f"⚠ {why}; no order until it is measured again")
        self.assertEqual([board._load_unread({"platform": "mac", "runtime": "litert-lm-cpu", "timestamp": f"2026-12-22T{at}:00Z", "beside_read": "before the start"}) for at in ("12:59", "13:00")], [False, True])
        with open(os.path.join(board.ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            unsaid = {os.path.basename(r["campaign"]) for r in board.in_cells(csv.DictReader(fh)) if r["platform"] == "mac" and board.place("mac", r["runtime"]) == "CPU"
                      and r["timestamp"] >= board.LOAD_SINCE and not r["beside_read"]}
        self.assertEqual(sorted(unsaid - {name for name, where in board._disturbed_runs(board.DISTURBED_RUNS_TSV) if where == "CPU"}), [],
                         "the records of these sets of runs say nothing of the work beside them: name them in devices/disturbed-runs.tsv (place CPU)")

    def test_a_side_from_before_a_repair_is_held_to_the_wider_line(self):
        """Two sets of runs of one row differ by less today than while the bench still had a fault. A number from that time has no order by the line of today."""
        head = "name\tday\tplatforms\tengines\ttasks\tmodels\tbefore\tstamp_has\tstamp_lacks\tmoved\twhat\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp, "repairs.tsv")
            path.write_text(head + "cap\t2026-11-09\tmac,ios\tlitert-lm,litert-lm-cpu\tshort-chat*,long-context*\t*\t\t\tcap-engine\t\tx\n"
                            "clock\t2026-12-05\tmac\tllama.cpp*\t*\t*\t\tclock-early\t\t\tx\nthought\t2026-10-19\tandroid\tllama.cpp*\t*\t*gemma-4*\t2026-10-19T03:14\t\t\t\tx\n"
                            "clock again\t2026-12-05\tmac\tllama.cpp*\tnative*\t*\t\tclock-early\t\tyes\tx\n", encoding="utf-8")
            def older(plat, arm, task, stamp="cli", **extra):
                return board.before_repair(row(plat, arm, task, False, harness_stamp=stamp, **extra))
            with patch.object(board, "REPAIRS_TSV", str(path)):
                self.assertEqual([older("mac", "litert-lm", LONG), older("ios", "litert-lm-cpu", SHORT), older("mac", "llama.cpp-cpu", NATIVE, "cli+clock-early"),
                                  older("android", "llama.cpp-gpu", SHORT, model_id="unsloth/Gemma-4-E2B-it-GGUF", timestamp="2026-10-19T03:13:59Z")], ["cap", "cap", "clock again", "thought"])
                self.assertEqual({older("mac", "litert-lm", LONG, "cli+cap-engine"), older("mac", "litert-lm", NATIVE), older("mac", "litert-lm-npu", LONG), older("android", "litert-lm", LONG),
                                  older("mac", "llama.cpp", LONG), older("android", "llama.cpp", SHORT, model_id="unsloth/gemma-4-E2B", timestamp="2026-10-19T03:14:00Z"),
                                  older("android", "llama.cpp", SHORT, model_id="unsloth/Qwen3-1.7B", timestamp="2026-10-01T00:00:00Z")}, {""})
                self.assertEqual([cell("mac", "litert-lm", (20, 20, 20), LONG, harness_stamp=s)[1]["before_repair"] for s in ("cli", "cli+cap-engine")], ["cap", ""])
            with patch.object(board, "REPAIRS_TSV", os.path.join(tmp, "none.tsv")):
                self.assertEqual(older("mac", "litert-lm", LONG), "")
        def leads(its, old=(), name="cap", **wide):
            pair = [cell("mac", arm, (v - .1, v, v + .1), LONG, campaign=f"results/raw/{day}-fixture-mac") for arm, v, day in (("litert-lm", 20, "2026-12-01"), ("mlx-swift", its, "2026-12-02"))]
            pair = [(arm, dict(a, before_repair=name if arm in old else "")) for arm, a in pair]
            known = {(a["device"], "GPU", LONG, "counted"): {"decode_tps": 11, "pairs": 200, **wide} for _, a in pair}
            with patch.object(board, "_sittings_differ", lambda: known), patch.object(board, "_repairs", lambda _: [{"name": "power", "moved": "yes"}, {"name": "cap", "moved": ""}]):
                got = [board.order("mac", LONG, *x) for x in (pair, pair[::-1])]
            self.assertEqual(got[0] and got[0][0], got[1] and 1 - got[1][0])
            return got[0] and got[0][0]
        wide = {"wide": {"decode_tps": 40}}
        self.assertEqual([leads(v, **wide) for v in (22, 23, 29)], [None, 1, 1])      # 11 % by the line of today
        for old in (("litert-lm",), ("mlx-swift",), ("litert-lm", "mlx-swift")):
            self.assertEqual([leads(v, old, **wide) for v in (23, 27.9, 29, 14)], [None, None, 1, 0], old)
            self.assertEqual([leads(v, old) for v in (23, 29, 90)], [None] * 3, old)       # how far they were apart then is not on record
            self.assertEqual([leads(v, old, "power", **wide) for v in (29, 90)], [None] * 2, old)      # a repair that moved the number itself
        # the file itself: every line names a stored run, for one that names none does nothing
        with open(board.REPAIRS_TSV, encoding="utf-8", newline="") as fh:
            names = [r["name"] for r in csv.DictReader(fh, delimiter="\t")]
        with open(os.path.join(board.ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        for n, name in enumerate(names):
            with patch.object(board, "_repairs", lambda _, one=board._repairs(board.REPAIRS_TSV)[n:n + 1]: one):
                self.assertTrue(any(map(board.before_repair, rows)), name)
        self.assertEqual(len(set(names)), len(names))

    def test_a_set_of_runs_where_both_ran_gives_the_order_of_two_rows_measured_apart(self):
        """One side measured again alone takes the pair out of its common set of runs, and between two sets nothing may be known. The set where both ran speaks then,
        if it ran what the rows show and the newer number points the same way."""
        def runs(arm, day, value, **extra):
            return [row("mac", arm, LONG, i == 0, value + (i - 2) / 10 if i else 9, campaign=f"results/raw/2026-12-{day}-fixture-mac", timestamp=f"2026-12-{day}T01:0{i}:00Z",
                        **{**FOUR, "harness_stamp": "cli+litert-cap-engine", **extra}) for i in range(4)]
        def rows(*its, **asked):
            return "litert-lm", dict(board.arm_row([r for s in its for r in s]), **asked)
        def pair(*mlx, ours=None):
            return ours or rows(runs("litert-lm", "05", 20), runs("litert-lm", "20", 21)), ("mlx-swift", board.arm_row([r for s in mlx for r in s]))
        def read(two, metric="decode_tps"):
            with patch.object(board, "_sittings_differ", lambda: {}):
                got, turned = (board.order("mac", LONG, *x, metric) for x in (two, two[::-1]))
                self.assertEqual(got and (got[0], got[1]), turned and (1 - turned[0], turned[1]))
                words = board.order_words("mac", LONG, *two, metric, names=("A", "B"))
                self.assertEqual("from the set of runs of 2026-12-05, where both ran" in words, bool(got), words)
                self.assertEqual(bool(board.not_ranked("mac", LONG, *two, metric)), not got)
                return got and got[0], os.path.basename(board.read_from("mac", LONG, *two, metric)[2])[:10]
        there = runs("mlx-swift", "05", 26)
        self.assertEqual(read(pair(there)), (1, "2026-12-05"))
        self.assertEqual(read(pair(runs("mlx-swift", "05", 15))), (0, "2026-12-05"))
        # the row beside the order is of a run that took the likeliest token: how the older set chose its tokens is said with the order
        with patch.object(board, "sampler_settings", lambda its: ["top-k 20"] if its[0]["runtime"] == "litert-lm" and "12-05" in its[0]["campaign"] else []), \
                patch.object(board, "_sittings_differ", lambda: {}):
            notes = board.order_notes("mac", LONG, *pair(there), "prefill_tps", ("A", "B")) + board.order_notes("mac", LONG, *pair(there), "decode_tps", ("A", "B"))
            self.assertIn(f"A: {board.FILE_PICK}: top-k 20", notes)
            self.assertFalse([x for x in notes if x.startswith("B: ")])
        # other programs ran just before a launch of the older set, and the row beside the order is of newer, quiet runs
        ours = rows(runs("litert-lm", "05", 20, beside_cores="1.5", beside_read="before the start"), runs("litert-lm", "20", 21))
        self.assertEqual(read(pair(runs("mlx-swift", "05", 60), ours=ours)), (1, "2026-12-05"))
        with patch.object(board, "before_launch", lambda a, metric: a["beside_cores"] or 0), patch.object(board, "_sittings_differ", lambda: {}):
            self.assertIn("other programs used up to 1.5 cores just before a launch of A, less than one before B's",
                          board.order_notes("mac", LONG, *pair(runs("mlx-swift", "05", 60), ours=ours), "decode_tps", ("A", "B")))
        self.assertEqual(read(pair(runs("mlx-swift", "05", 20.5))), (None, ""))      # that set has no order itself
        self.assertEqual(read(pair(runs("mlx-swift", "05", 20.9), ours=rows(runs("litert-lm", "05", 19), runs("litert-lm", "20", 21)))), (None, ""))      # the newer number points the other way
        # another file, another release, another context length, or a set that is not full, is not what the rows show
        for other in ({"model_file": "other.bin"}, {"context_tokens": "4096"}):
            self.assertEqual(read(pair(there, ours=rows(runs("litert-lm", "05", 20, **other), runs("litert-lm", "20", 21)))), (None, ""), other)
        # an engine whose cache grows with the text is the same at any length: its older set counts whatever length was asked for
        longer = runs("mlx-swift", "20", 25, context_tokens="2554")
        self.assertEqual(read(pair(there, longer, ours=rows(runs("litert-lm", "05", 20)))), (1, "2026-12-05"))
        self.assertEqual(read(pair(there, runs("mlx-swift", "20", 25, model_file="other.bin"), ours=rows(runs("litert-lm", "05", 20)))), (None, ""))
        old = [dict(r, harness_stamp="cli+mlx-chunk-1024") for r in there]
        for stamp in ("cli+mlx-chunk-512", "cli"):
            with self.subTest(stamp=stamp):
                self.assertFalse(board.other_sets([dict(r, harness_stamp=stamp) for r in longer], old))
        with self.subTest("another file"):
            self.assertTrue(board.other_sets(longer, there + runs("mlx-swift", "05", 24, context_tokens="4096", model_file="b.bin")))
        def group(model, length, chunk=512, sha="", file="m.gguf", day=None):
            return runs("mlx-swift", day or ("20" if length >= 4096 else "05"), 25, model_id=model, model_file=file,
                        context_tokens=str(length), model_sha256=sha, harness_stamp=f"cli+mlx-chunk-{chunk}")
        a, b = group("a", 2048), group("b", 3072)
        folder = a[0]["campaign"]
        with self.subTest("two chunks"):
            self.assertEqual(board.other_sets(group("a", 8192) + group("a", 8192, 1024), group("a", 4096, 1024, day="05")), {})
        with self.subTest("two repositories"):
            self.assertEqual(board.other_sets(group("a", 4096), a + b), {folder: (a, False)})
        with self.subTest("another repository"):
            self.assertEqual(board.other_sets(group("b", 4096), a), {})
        hashed = group("a", 4096, sha="a" * 64)
        for older, same in ((a, True), (b, False), (group("a", 2048, sha="b" * 64), False),
                            (group("b", 2048, sha="a" * 64, file="copy.gguf"), True)):
            with self.subTest(same=same):
                self.assertEqual(bool(board.other_sets(hashed, older)), same)
                self.assertEqual(bool(board.other_sets(older, hashed)), same)
        with self.subTest("no lengths"), patch.object(board, "RESERVED_CONTEXT_JSON", "absent.json"):
            board._reserved_lines.cache_clear()
            self.assertFalse(board.other_sets(longer, there))
        with self.subTest("no runs"):
            self.assertEqual(board.other_sets([], []), {})
        # a newer release that ran beside the pinned one, in the newest set or in the older one, hides no older set, and its runs are in none
        newer = {day: [dict(r, timestamp=r["timestamp"].replace("T01", "T02")) for r in runs("mlx-swift", day, 40, engine_version="99.0.0")] for day in ("05", "20")}
        with patch.object(board, "newer_than_pin", lambda r: r["engine_version"] == "99.0.0"):
            for shown, older in ((runs("mlx-swift", "20", 25) + newer["20"], there), (runs("mlx-swift", "20", 25), there + newer["05"])):
                found = board.other_sets(shown, shown + older)
                self.assertEqual({os.path.basename(c): {r["engine_version"] for r in its} for c, (its, _) in found.items()},
                                 {"2026-12-05-fixture-mac": {there[0]["engine_version"]}})
        self.assertEqual(read(pair(there, ours=rows(runs("litert-lm", "05", 20, engine_version="v0.20.1"), runs("litert-lm", "20", 21, engine_version="v0.21.0")))), (None, ""))
        self.assertEqual(read(pair(there, ours=rows(runs("litert-lm", "05", 20)[:2], runs("litert-lm", "20", 21)))), (None, ""))
        # nor is one from before a repair; an open question of the number shown goes with it
        with patch.object(board, "before_repair", lambda r: "cap" if r["timestamp"] < "2026-12-06" else ""), patch.object(board, "_repairs", lambda _: [{"name": "cap", "moved": ""}]):
            self.assertEqual(read(pair(there)), (None, ""))
        for times, want in ((1.2, (1, "2026-12-05")), (1.4, (None, "")), (None, (None, ""))):
            asked = {"open": {"decode_tps": {"times": times, "words": ["asked"]}}}
            self.assertEqual(read(pair(there, ours=rows(runs("litert-lm", "05", 20), runs("litert-lm", "20", 21), **asked))), want, times)
        # the newest of several common sets speaks, and not the one that has an order
        two = pair(there, runs("mlx-swift", "08", 20.4), ours=rows(runs("litert-lm", "05", 20), runs("litert-lm", "08", 20), runs("litert-lm", "20", 21)))
        self.assertEqual(read(two), (None, ""))
        # an older program can still be at work and measure one side another way: its set speaks only where there is no other
        way = {"pass_state": board.FULL_PASS}
        old_way = runs("litert-lm", "08", 20), runs("litert-lm", "20", 21, **way)
        with patch.object(board, "own_order", lambda plat, task, one, other, *a, own=board.own_order: None if "12-08" in one[1]["campaign"] + other[1]["campaign"] else own(plat, task, one, other, *a)):
            self.assertEqual(read(pair(there, runs("mlx-swift", "08", 26), ours=rows(runs("litert-lm", "05", 20, **way), *old_way))), (1, "2026-12-05"))
            self.assertEqual(read(pair(there, runs("mlx-swift", "08", 26), ours=rows(runs("litert-lm", "05", 20), *old_way))), (None, ""))
        # what the two newest sets show by themselves stands: an order, or that they are about the same
        known = {("FIXTURE-MAC", "GPU", LONG, "counted"): {"decode_tps": 3, "pairs": 200}}
        with patch.object(board, "_sittings_differ", lambda: known):
            for value, want, same in ((26, (1, board.SAME_BITS), ""), (21.2, None, "within 10 %")):
                two = pair(runs("mlx-swift", "05", 26), runs("mlx-swift", "06", value))
                self.assertEqual((board.order("mac", LONG, *two), board.about_the_same("mac", LONG, *two), board.read_from("mac", LONG, *two)[2]), (want, same, ""), value)

    def test_two_context_lengths_are_held_against_each_other_by_what_was_measured(self):
        """Compared at one of the two lengths: what a longer one was measured to cost, or to give, on either engine."""
        def line(engine, times, **more):
            return {"engine": engine, "platforms": ["mac"], "place": "GPU", "metrics": ["decode_tps"], "times": times, "how": "measured", "says": "", "source": "", "records": [], **more}
        def read(mine, its, lengths, *lines):
            one, two = (cell("mac", arm, (v - .1, v, v + .1), LONG, context_tokens=str(n)) for arm, v, n in zip(("litert-lm", "onnxruntime-genai"), (mine, its), lengths))
            with patch.object(board, "_reserved_lines", lambda: lines), patch.object(board, "_conditions", lambda path: {}):
                got = board.order("mac", LONG, one, two)
                return got and got[0], "nobody has measured whether the longer one makes" in " ".join(board.not_ranked("mac", LONG, one, two))
        never, costs, gains = line("litert-lm", [0.8, 0.99], longer=4), line("onnxruntime-genai", [0.8, 0.99], longer=2), line("onnxruntime-genai", [0.9, 1.3], longer=4)
        # the longer one is ahead: it stays, where a longer length is known to help neither or one of the two; it may have been worth 1.3; nobody knows
        self.assertEqual([read(20, 25, (2048, 4096), *x) for x in ((never,), (costs,), (gains,), (never, gains), ())], [(1, False), (1, False), (None, False), (1, False), (None, True)])
        self.assertEqual(read(20, 40, (2048, 4096), gains), (1, False))
        # by its code a longer length costs something, and nobody has measured how much: the longer one ahead stands, the shorter one owes what the lengths differ
        unmeasured = line("onnxruntime-genai", [None, 1])
        self.assertEqual([read(20, 25, (2048, 4096), unmeasured), read(30, 20, (2048, 4096), unmeasured), read(45, 20, (2048, 4096), unmeasured)], [(1, False), (None, False), (0, False)])
        # the shorter one is ahead: by what was measured and a tenth, 1.375 here, and not by the lengths, 2 and 4 times; not where the measurement was over less
        self.assertEqual([read(mine, 20, (2048, 4096), never) for mine in (26, 30)], [(None, False), (0, False)])
        self.assertEqual([read(30, 20, (2048, 4096)), read(45, 20, (2048, 4096))], [(None, False), (0, False)])
        self.assertEqual([read(30, 20, (2048, 8192), x) for x in (never, costs)], [(0, False), (None, False)])
        # a file with a length of its own beside an engine that ran with the one asked for: by the measured cost, over no more than was measured
        for own, longer, want in ((4096, 4, (0.8 / 1.1, 1)), (4096, 1.5, None), (1024, 4, (1, 1.1 / 0.8)), (None, 4, None)):
            one, two = cell("mac", "onnxruntime-genai", [20] * 3, LONG, context_tokens="2048"), cell("mac", "litert-lm", [20] * 3, LONG, context_tokens="2048")
            with patch.object(board, "_reserved_lines", lambda: [line("onnxruntime-genai", [0.8, 1], longer=longer)]), patch.object(board, "own_length", lambda plat, x: own if x[0] == "litert-lm" else 0):
                self.assertEqual(board._length_effect("mac", LONG, one, two, "decode_tps"), want, (own, longer))
        # every line of the table that was measured names its records and how much longer the longer length was
        for x in board._reserved_lines():
            self.assertTrue(x["how"] != "measured" or x["records"] and (x["times"] == [1, 1] or x["longer"] > 1), x)

    def test_a_lead_larger_than_what_such_differences_have_made_here_is_an_order(self):
        """Not measured alike, and nobody knows what that is worth: the lead has to be larger than the largest change of one row, and all that is not alike seen there."""
        WORDING = "not the same wording of the text"
        def read(mine, its, seen=(WORDING,), times=1.5, metric="decode_tps", tables={}, **more):
            one, two = (cell("mac", arm, (v - .1, v, v + .1), LONG, harness_stamp="cli+litert-cap-engine", **extra) for arm, v, extra in (
                ("litert-lm", mine, {}), ("mlx-swift", its, {"campaign": "results/raw/2026-12-22-fixture-mac", "timestamp": "2026-12-22T01:00:00Z", **more})))
            one = one[0], dict(one[1], **tables)
            table = {("FIXTURE-MAC", "GPU", "every long task", "decode_tps"): (times, frozenset(seen))}
            with patch.object(board, "_conditions", lambda path: table), patch.object(board, "_sittings_differ", lambda: {}):
                got, turned = board.order("mac", LONG, one, two, metric), board.order("mac", LONG, two, one, metric)
                self.assertEqual(got and got[0], turned and 1 - turned[0])
                words, why = board.order_words("mac", LONG, one, two, metric, names=("A", "B")), board.not_ranked("mac", LONG, one, two, metric)
                for said in (words, *why[:1]):
                    self.assertEqual("such differences have made on this device's GPU between two sets of runs of one program" in said, bool(got), said)
                self.assertTrue(why)
                return got and got[0]
        # two sets of runs that nobody can compare
        self.assertEqual([read(20, 40), read(40, 20), read(20, 35), read(20, 26)], [1, 0, None, None])
        # what is not alike has to be in the table
        other = {"prompt_version": "2"}
        self.assertEqual([read(20, 40, **other), read(20, 40, seen=(), **other)], [1, None])
        # no table for the device, or none for the number
        self.assertEqual([read(20, 40, times=None), read(20, 40, metric="prefill_tps")], [None, None])
        # a heavy model takes 1.75 times at least; an open question and other programs count on top, and a question without an end leaves none
        with patch.object(board, "_heavy", lambda *x: True):
            self.assertEqual([read(20, v, times=1.1) for v in (34, 36)], [None, 1])
        for times, want in ((1.05, 1), (1.2, None), (None, None)):
            self.assertEqual(read(20, 40, tables={"open": {"decode_tps": {"times": times, "words": ["asked"]}}}), want, times)
        self.assertEqual([read(20, 40, times=1.05, tables={"beside_cores": cores, "beside_mean": None}) for cores in (None, 1.5, 9)], [1, 1, None])
        # a set of runs that the table itself leaves out
        for path, line, want in ((board.CONDITIONS_LEFT_OUT_TSV, ("2026-12-23-fixture-mac", "litert-lm", "all"), None), (board.CONDITIONS_LEFT_OUT_TSV, ("2026-12-22-fixture-mac", "*", "decode_tps"), None),
                                 (board.CONDITIONS_LEFT_OUT_TSV, ("2026-12-23-fixture-mac", "mlx-swift", "all"), 1),
                                 (board.COLLAPSED_TSV, ("2026-12-22-fixture-mac", "FIXTURE-MAC", "mlx-swift", FOUR["model_id"], FOUR["model_file"], LONG), None)):
            with patch.object(board, "_lines_of", lambda asked, *fields: {line} if asked == path else set()):
                self.assertEqual(read(20, 40), want, line)
        # from before a repair that moved the number itself
        with patch.object(board, "_repairs", lambda path: [{"name": "cap", "moved": "yes"}]), patch.object(board, "before_repair", lambda r: "cap"):
            self.assertEqual(read(20, 80), None)

    def test_a_number_from_a_labs_phone_takes_no_order_from_the_count_on_our_own(self):
        """The changes in CONDITIONS_TSV were counted on our own phones. They say nothing about a phone in a device lab, whichever side it is on."""
        ours, lab, bare, first_runs = "SM-S942Q", "SM-S942U1 (DDP m1q-36)", "SM-S942U1", "results/raw/2026-09-10-ddp-m1q-36"
        arms, sets = ("litert-lm-gpu", "llama.cpp-gpu"), ("results/raw/2026-12-23-fixture-one", "results/raw/2026-12-24-fixture-two")
        def side(n, device, speed=None, campaign=None):
            there = campaign or sets[n]
            return cell("android", arms[n], [speed or (20, 80)[n]] * 3, NATIVE, cold=False, device=device, campaign=there, timestamp=f"2026-12-2{3 + sets.index(there)}T01:00:00Z" if there in sets else "2026-09-10T01:00:00Z")
        every = set()
        for pair in ((ours, ours), (ours, lab), (lab, ours), (lab, lab)):       # whatever is not alike stands in the table, so that only the phone decides
            every |= {board.condition_name(w) for w in board._blocked("android", NATIVE, side(0, pair[0]), side(1, pair[1]), "decode_tps")}
        table = {("Galaxy S26", "GPU", NATIVE, "decode_tps"): (1.1, frozenset(every))}
        with patch.object(board, "_conditions", lambda path: table), patch.object(board, "_sittings_differ", lambda: {}):
            for devices, want in (((ours, ours), True), ((ours, lab), False), ((lab, ours), False), ((lab, lab), False), ((bare, bare), True), ((ours, (bare, first_runs)), False), (((bare, first_runs), ours), False)):
                pair = [side(n, d) if isinstance(d, str) else side(n, d[0], campaign=d[1]) for n, d in enumerate(devices)]
                self.assertEqual(board.order("android", NATIVE, *pair) is not None, want, devices)
                self.assertEqual(board.beyond_conditions("android", NATIVE, *pair) is not None, want, devices)
                if not want:
                    with patch.object(board, "_conditions", side_effect=AssertionError("the table was read for a lab's phone")):
                        self.assertIsNone(board.beyond_conditions("android", NATIVE, *pair), devices)
            # a set of runs on the one phone that is read in place of the number shown from the other
            for shown, read in ((ours, lab), (lab, ours), (ours, ours)):
                arm, a = side(0, shown)
                rows = [row("android", arm, NATIVE, i == 0, 20, i, device=read, campaign=sets[1]) for i in range(3)]
                there = board._in_set(dict(a, set_rows={}, other_sets={sets[1]: (rows, False)}), sets[1])
                self.assertEqual(board.beyond_conditions("android", NATIVE, (arm, there), side(1, ours, campaign=sets[0])) is not None, shown == read, (shown, read))
            # two runtimes in one session of the lab have the ordinary order, and two sessions of the lab the words "by the numbers", as before
            self.assertIsNotNone(board.order("android", NATIVE, *(cell("android", arm, [v] * 3, NATIVE, cold=False, device=lab) for arm, v in zip(arms, (20, 80)))))
            self.assertEqual(board.by_numbers("android", NATIVE, side(0, lab), side(1, lab), "decode_tps")[:3], ("by the numbers", 1, False))
        self.assertFalse(any(board.own_device(d, board.shared_devices()) for d in ("SM-S938U1", "SM-S938U1 (DDP pa3q-35)")), "in this repository's records, though no table has a line for it")

    def test_a_start_that_no_record_describes_takes_what_a_warm_one_was_measured_to_cost(self):
        """On a phone's CPU, not measured in turns, where the clock or the heat at the start is not on record: the lead is larger than the loss after the warmest starts, or no order."""
        clock, state = "the processor's clock at the start was not recorded (clock at the start not recorded / )", "a launch did not start at the heat state nominal (heat at the start: not recorded / )"
        known = "a launch did not start at the heat state nominal (heat at the start: fair / )"
        for plat, device, blocked, warm, metric, times in (
                ("android", "SM-S942Q", [clock], [30], "decode_tps", 1.25), ("android", "SM-S942Q", [clock], [30], "ttft_ms", 1.3), ("android", "SM-S942Q", ["measured on different days"], [30], "decode_tps", 1),
                ("android", "SM-S942Q", ["measured on different days"], [], "decode_tps", 1.25), ("android", "Pixel 9 (DDP tokay-35)", [clock], [30], "decode_tps", None),
                ("ios", "iPhone18,1", [state], [], "decode_tps", None), ("ios", "iPhone18,1", [known], [], "decode_tps", 1)):
            lines = {("Galaxy S26", "decode_tps"): [(3, 10), (6, 20)], ("Galaxy S26", "ttft_ms"): [(3, 30)]}
            with patch.object(board, "_start_temperatures", lambda records: warm), patch.object(board, "_warm_start_lines", lambda path: lines):
                pair = [(arm, {"device": device, "records": [("a", "")]}) for arm in (("litert-lm-cpu", "llama.cpp") if plat == "android" else ("litert-lm-cpu", "llama.cpp-cpu"))]
                got, words = board._unread_start(plat, *pair, metric, blocked)
                self.assertEqual((got and round(got, 3), words), (times, "" if warm or plat == "ios" else board.UNREAD_HEAT), (device, blocked, warm))
        self.assertTrue({("Galaxy S26", metric) for metric in board.SPEEDS} <= set(board._warm_start_lines(board.WARM_START_TSV)))

    def test_the_line_inside_one_set_of_runs_is_that_of_the_place(self):
        """Android's GPU and CPU take a wider line than the others: one program was that far from itself in one set of runs there."""
        lines = {(plat, where, metric): SET_LINE(plat, where, metric) for plat, where in (("mac", "GPU"), ("ios", "CPU"), ("windows", "CPU"), ("windows", "integrated GPU"), ("android", "CPU"), ("android", "GPU"),
                                                                                         ("linux", "CPU")) for metric in board.SPEEDS}
        self.assertEqual({k: v for k, v in lines.items() if v != 5}, {("android", "CPU", "decode_tps"): 10, ("android", "CPU", "prefill_tps"): 10, ("android", "CPU", "ttft_ms"): 10,
                                                                      ("android", "GPU", "decode_tps"): 20, ("android", "GPU", "prefill_tps"): 30, ("android", "GPU", "ttft_ms"): 30})
        def said(plat, arms, speed, line):
            """(order, about the same, why) of 20 tokens per second beside `speed`, both in one set of runs."""
            with patch.object(board, "set_line", lambda *place: line), patch.object(board, "_conditions", lambda path: {}):
                pair = [cell(plat, arm, (v - .1, v, v + .1), LONG, cold=False, minutes=range(n, 9, 2), pass_state=FULL, harness_stamp="cli+litert-cap-engine") for n, (arm, v) in enumerate(zip(arms, (20, speed)))]
                got = board.order(plat, LONG, *pair)
                return got and got[0], board.about_the_same(plat, LONG, *pair), any("that far from itself here inside one set" in w for w in board.not_ranked(plat, LONG, *pair))
        for line, speed, want in ((5, 21.6, (1, "", False)), (10, 21.6, (None, "within 10 %", True)), (10, 22.4, (1, "", False)), (20, 21.6, (None, "", True)), (20, 24.4, (1, "", False))):
            self.assertEqual(said("mac", ("litert-lm", "mlx-swift"), speed, line), want, (line, speed))

    def test_a_short_chat_has_lines_of_its_own_and_a_wide_one_on_a_phone_s_processor(self):
        """The first word needs a larger lead in the short chat than in a text. The explanation gives the width."""
        chat, text = "short-chat", LONG
        with patch.object(board, "set_line", SET_LINE), chat_widths():
            self.assertEqual([board.set_line("mac", "GPU", "ttft_ms", t) for t in (chat, text)], [20, 5])
            self.assertEqual([board.set_line("android", "CPU", m, chat) for m in ("decode_tps", "prefill_tps", "ttft_ms")], [5, 80, 40])
            self.assertEqual([board.set_line("android", "CPU", m, text) for m in ("decode_tps", "prefill_tps", "ttft_ms")], [10, 10, 10])
            for task, metric, speed, near in ((chat, "ttft_ms", 13, True), (chat, "ttft_ms", 20, False), (chat, "ttft_ms", 30, False), (chat, "decode_tps", 30, False), (text, "ttft_ms", 20, False)):
                pair = [(arm, {**cell("android", arm, (v - .1, v, v + .1), task, ttft_ms=str(60000 / v))[1], "launches": [f"2026-12-20T0{t}:00:00Z" for t in times]})
                        for arm, v, times in (("litert-lm-cpu", 10, (1, 4)), ("llama.cpp-cpu", speed, (2, 3)))]
                words = board.not_ranked("android", task, *pair, metric)
                self.assertEqual("no more than 40 % apart, and one program has been that far from itself here inside one set of runs" in words, near, (task, metric, speed, words))
                self.assertFalse(any("different sessions" in w for w in words), words)
                if near:
                    self.assertIsNone(board.order("android", task, *pair, metric))

    def test_a_form_that_ran_in_another_task_alone_is_said_once_and_never_called_measured_here(self):
        """llama.cpp's lighter file ran in the 1,024 / 256 task and not in the 1K text: what it may gain there takes a small lead, a larger one stands, and both say where it ran."""
        line = {"id": "light", "name": "the lighter file", "package": "-", "release": "b13368"}
        note = board.form_answers.Note(line, "the lighter file", None, "")
        form = lambda plat, task, one, metric: board.form_answers.Answer(1.157, [line], [note], True) if one[0] == "llama.cpp" and metric == "decode_tps" else board.form_answers.Answer(1, [], [])  # noqa: E731
        words = "another public form of llama.cpp may be faster here too (the lighter file): it was measured in another task"
        with patch.object(board, "form_answer", form):
            for ours, want in ((112, None), (130, 0)):
                pair = [(arm, board.with_questions(cell("mac", arm, (v - .1, v, v + .1), LONG, cold=False, minutes=range(n, 9, 2), os_version="27.0")[1], {}, []))
                        for n, (arm, v) in enumerate((("litert-lm", ours), ("llama.cpp", 100)))]
                got = board.order("mac", LONG, *pair)
                said = board.order_notes("mac", LONG, *pair, "decode_tps") if got else board.not_ranked("mac", LONG, *pair)
                self.assertEqual((got and got[0], [s for s in said if "lighter" in s]), (want, [words + "; the lead is larger" if got else words]), said)
            self.assertEqual(board.form_notes("mac", LONG, pair[1], "decode_tps"), ["another public form of llama.cpp may be faster (the lighter file); not measured here yet"])     # the number by itself

    def test_a_size_that_nobody_measured_is_in_no_words(self):
        """A bound is a calculation: the note names the form and no number. A size that its maker or another model gave is said with where it comes from."""
        line = {"id": "light", "name": "the lighter file", "package": "-", "release": "b13368"}
        for by, words in (("bound", "; not measured here yet"), ("maker", "; its maker says up to 1.15 times as fast; not measured here yet"),
                          ("elsewhere", "; with another model, text, phone or release it was up to 1.15 times as fast; not measured here yet")):
            got = board.form_answers.Answer(1, [], [board.form_answers.Note(line, "the lighter file", 1.15, by)])
            with patch.object(board, "form_answer", lambda *args: got):
                self.assertEqual(board.form_notes("mac", LONG, cell("mac", "llama.cpp", [100] * 3, LONG), "decode_tps"),
                                 ["another public form of llama.cpp may be faster (the lighter file)" + words])

    def test_what_other_programs_cost_on_a_processor_goes_by_machine_engine_and_threads(self):
        """The slower side owes the largest loss on record for its machine, engine, threads, number, task and cores, times the usual 5 %; the faster one owes nothing."""
        line = lambda threads, number, cost, engine="litert-lm": dict(platform="mac", machine="Mac16,9", engine=engine, threads=threads, number=number, task="1K and longer",  # noqa: E731
                                                                      reading="whole machine", cores_from="2.5", cores_to="4", launches="7", cost_pct=cost)
        costs = [line("default", "reply", "7"), line("default", "prompt", "20"), line("4", "reply", "30"), line("default", "reply", "90", "executorch")]

        def pair(lead, slow="2.6", fast="", top=.1, threads="", task=LONG, **more):
            out = [cell("mac", arm, (v - .1, v, v + up), task, **{"ttft_ms": str(first), "harness_stamp": "2026-07-30-protocol-r4", "device": "Mac16,9", "cpu_threads": threads, "beside_cores": c or "0",
                                                                  "beside_read": "whole machine", **more})
                   for arm, v, first, c, up in (("litert-lm-cpu", 21, 1000 + 10 * lead, slow, top), ("llama.cpp-cpu", 21 * (1 + lead / 100), 1000, fast, .1))]
            return [(arm, {**a, "launches": a["launches"] * 2}) for arm, a in out]
        with patch.object(board, "_beside_costs", lambda path: costs):
            for lead, more, metric, want in (
                    (12, {}, "decode_tps", None), (13, {}, "decode_tps", 1), (13, {"fast": "2.6"}, "decode_tps", 1),       # 1.05 x 1.07
                    (25, {}, "ttft_ms", None), (27, {}, "ttft_ms", 1),                                                     # 1.05 x 1.2
                    (6, {"slow": "", "fast": "2.6"}, "decode_tps", 1), (6, {"slow": "", "fast": "9.2"}, "ttft_ms", 1),     # beside the faster one
                    (36, {"threads": "4"}, "decode_tps", None), (37, {"threads": "4"}, "decode_tps", 1),                   # another number of threads, another size
                    (95, {"threads": "8"}, "decode_tps", None), (95, {"slow": "4.0"}, "decode_tps", None), (95, {"device": "Mac14,3"}, "decode_tps", None),     # no size on record
                    (95, {"prompt_tokens": "19", "task": SHORT}, "decode_tps", None),
                    (13, {"top": 1.5}, "decode_tps", None), (13, {"top": 1.5, "slow": ""}, "decode_tps", 1)):              # its fastest launch with the loss added reaches the other side
                two = pair(lead, **more)
                task = more.get("task", LONG)
                self.assertEqual([(board.order("mac", task, *x, metric) or [None])[0] for x in (two, two[::-1])], [want, want and 1 - want], (lead, more, metric))
                self.assertEqual(any("other programs" in w for w in board.not_ranked("mac", task, *two, metric)), want is None, (lead, more, metric))
            self.assertIn("other programs ran beside a launch (2.6 cores), and a lead of 12.4 % or less proves nothing then", board.not_ranked("mac", LONG, *pair(12)))
            self.assertEqual(board.order_words("mac", LONG, *pair(13), names=("A", "B")), "B is faster (same bits); other programs ran beside A; the lead is larger than what they are known to cost")
            self.assertEqual(board.order_words("mac", LONG, *pair(13, slow="", fast="2.6"), names=("A", "B")), "B is faster (same bits); other programs ran beside B; it was faster all the same")
            says = "⚠ other programs ran beside a launch (2.6 cores); its reply is called the slower one only where the other leads by more than {} %, its prompt speed and first token {}"
            for threads, words in (("", says.format(12.4, "only where the other leads by more than 26 %")), ("4", says.format(36.5, "never")),
                                   ("8", "⚠ other programs ran beside a launch (2.6 cores); never called the slower one")):
                self.assertEqual(board.beside_mark("mac", *pair(12, threads=threads)[0]), words)

    def test_fewer_than_half_of_the_launches_beside_other_programs_need_no_measured_loss(self):
        """They count as infinitely fast on the slower side and as infinitely slow on the faster one. The middle launch is then still one that ran alone."""
        def pair(mine, beside, its=(1150, 1157, 1160), its_beside=(), plat="windows", arms=("litert-lm-cpu", "llama.cpp"), **more):
            passes = (True, False, False) if plat == "mac" else (False,)        # a launch on a Mac makes a first pass and later ones
            return [(arm, board.arm_row([row(plat, arm, NATIVE, cold, v, len(passes) * i + n, **{**FOUR, **more, "prefill_tps": str(v), "ttft_ms": str(1e6 / v), "beside_cores": c})
                                         for i, (v, c) in enumerate(zip(values, [*cores, *[""] * len(values)])) for n, cold in enumerate(passes)]))
                    for arm, values, cores in zip(arms, (mine, its), (beside, its_beside))]
        two, quiet = ["1.04", "1.09"], ["0.4"] * 7
        seven = (176.8, 177.1, 177.4, 178.2, 177.8, 178.9, 178.6)        # the laptop's processor, Qwen3 0.6B, 1,024 / 256, the prompt
        for says, cores, want in (("two of seven", two + quiet[:5], 1), ("three", two + ["1.0"] + quiet[:4], 1), ("four: the middle one had them", two * 2 + quiet[:3], None),
                                  ("two, and one that was not read", two + [""] + quiet[:4], 1), ("two, and two that were not read", two + ["", ""] + quiet[:3], None),
                                  ("all", two * 3 + ["1.0"], None), ("none", quiet, 1), ("nothing on record", [], 1)):
            for metric in board.SPEEDS:
                one = pair(seven, cores, **({"harness_stamp": "2026-07-30-protocol-r4"} if metric == "ttft_ms" else {}))     # one clock for both first tokens
                self.assertEqual([(board.order("windows", NATIVE, *x, metric) or [None])[0] for x in (one, one[::-1])], [want, want and 1 - want], (says, metric))
                self.assertEqual(any("other programs" in w for w in board.not_ranked("windows", NATIVE, *one, metric)), want is None, (says, metric))
        for launches, beside, want in ((3, 1, 1), (4, 1, 1), (4, 2, None), (5, 2, 1), (6, 3, None)):       # exactly half is not fewer than half
            self.assertEqual((board.order("windows", NATIVE, *pair(seven[:launches], (two * 2)[:beside] + quiet[:launches - beside])) or [None])[0], want, (launches, beside))
        # with three of seven beside, the middle one can be the fastest that ran alone: the usual distance counts from there, whatever the number shown is
        scattered = (170, 171, 172, 176, 177, 178, 300)
        for its, want in (((310, 311, 312), None), ((320, 321, 322), 1)):
            self.assertEqual((board.order("windows", NATIVE, *pair(scattered, two + ["1.0"] + quiet[:4], its)) or [None])[0], want, its)
        # on a Mac's GPU either side owes something, and beyond four cores the slower one could not be named at all
        gpu = dict(plat="mac", arms=("mlx-swift", "llama.cpp"))
        for cores in ("1.4", "9"):
            for mine, beside, its, its_beside, want in (((100, 101, 102), (cores, "", "0.1"), (107, 108, 109), (), None), ((100, 101, 102), (cores, "0.1", "0.1"), (108, 109, 110), (), 1),
                                                        ((100, 101, 102), (), (107, 108, 109), (cores, "0.1", "0.1"), 1), ((100, 101, 102), (), (107, 108, 109), (cores, cores, "0.1"), None),
                                                        ((100, 101, 102), (), (90, 108, 109), ("0.1", cores, "0.1"), None)):
                self.assertEqual((board.order("mac", NATIVE, *pair(mine, beside, its, its_beside, **gpu)) or [None])[0], want, (cores, mine, beside, its, its_beside))
        # Even the comparison that allows a busy launch must survive a fall within launches.
        slow, fast = pair((100, 101, 102), ("9", "0.1", "0.1"), (108, 109, 110), **gpu)
        slow[1]["fall"]["decode_tps"] = 1.08
        self.assertIsNone(board.order("mac", NATIVE, slow, fast))
        self.assertIn("pass to pass", board.order_words("mac", NATIVE, slow, fast))
        one = pair(seven, two + quiet[:5])
        self.assertEqual(board.order_words("windows", NATIVE, *one, "prefill_tps", names=("A", "B")),
                         "B is faster (same bits); other programs ran beside 2 of the 7 launches of A, and the order holds whatever they would have shown alone; "
                         "A had 7 launches of 1 counted pass and B had 3 launches of 1 counted pass")
        self.assertEqual(board.beside_mark("windows", *one[0]), "⚠ other programs ran beside a launch (1.1 cores); called the slower one only where that would hold however fast 2 of its 7 launches had been alone")
        self.assertEqual(board.beside_mark("windows", *pair(seven, two * 2 + quiet[:3])[0]), "⚠ other programs ran beside a launch (1.1 cores); never called the slower one")
        self.assertLess(board.doubt("windows", NATIVE, *one), 1.2)

    def test_a_quiet_whole_mac_has_its_order_and_colour(self):
        def number(runtime, speed, load):
            rows = [row("mac", runtime, LONG, n == 0, speed, 4 * i + n, **FOUR, device="Mac16,9", cpu_threads="4",
                        beside_read="whole machine", beside_cores=str(cores)) for i, cores in enumerate(load) for n in range(4)]
            return runtime, board.arm_row(rows)

        fast = number("llama.cpp-cpu", 40, [1, 2, 1])
        for loads, wins in (([2.49] * 3, True), ([3.2] * 3, True), ([9, 1, 2], True), ([9, 9, 2], False)):
            slow = number("litert-lm-cpu", 20, loads)
            self.assertEqual(bool(board.order("mac", LONG, slow, fast)), wins)
            self.assertEqual(bool(board.beside_mark("mac", *slow)), max(loads) >= 2.5)
            if max(loads) < 2.5:
                self.assertEqual(board.ranks("mac", LONG, dict(a=slow, b=fast)), {"b": "best"})
                self.assertNotIn("other programs", " ".join(board.row_notes("mac", LONG, slow)).lower())
        old = fast[0], dict(fast[1], campaign="old", beside_read="counted passes")
        self.assertIsNone(board.order("mac", LONG, slow, old))
        self.assertIn(board.LOAD_UNKNOWN, board.not_ranked("mac", LONG, slow, old))
        self.assertFalse(board.held_back("mac", LONG, slow, "decode_tps", old))

    def test_the_table_of_what_other_programs_cost(self):
        """devices/beside-cost.tsv: every line names its launches, and one with fewer than five of them counts for nothing."""
        with open(board.BESIDE_COST_TSV, encoding="utf-8", newline="") as fh:
            lines = list(csv.DictReader((x for x in fh if not x.startswith("#")), delimiter="\t"))
        counted = board._beside_costs(board.BESIDE_COST_TSV)
        self.assertEqual(counted, [x for x in lines if int(x["launches"]) >= 5])
        self.assertLess(len(counted), len(lines))
        for x in lines:
            self.assertIn(x["number"], ("reply", "prompt"))
            self.assertIn(x["task"], ("1K and longer", "short chat", "any"))
            self.assertEqual(x["engine"], board._engine(x["engine"] + "-cpu"))
            self.assertLessEqual(board.cores_beside(x["platform"], "CPU"), float(x["cores_from"]))
            self.assertLess(float(x["cores_from"]), float(x["cores_to"]))
            self.assertGreaterEqual(float(x["cost_pct"]), 0)
            self.assertTrue(x["threads"] == "default" or int(x["threads"]) > 0)
        keys = [tuple(x[k] for k in ("platform", "machine", "engine", "threads", "number", "task", "cores_from")) for x in lines]
        self.assertEqual(len(set(keys)), len(keys))

    def test_one_table_says_from_how_many_cores_on_other_programs_count(self):
        """devices/other-programs.tsv: the check before a run and an order read the same number, through one function."""
        self.assertEqual([board.cores_beside(*x) for x in (("mac", "CPU"), ("mac", "GPU"), ("mac", "NPU"), ("windows", "integrated GPU"), ("linux", "CPU"), ("ios", "GPU"))], [.5, 1, 1, 1, .5, 1])

    def test_a_side_that_started_warmer_gets_back_what_that_was_measured_to_cost(self):
        """On an Android phone's CPU: only the side that is behind, from 3 °C on, and not where its own launches began as far apart."""
        first, second = ("litert-lm-cpu", {"records": ["a"], "device": "phone"}), ("llama.cpp", {"records": ["b"], "device": "phone"})
        for mine, its, more in (([36, 36, 36.1], [29.4, 29.8], 6.4), ([31, 31], [29, 29], 0), ([29, 29], [36, 36], 0), ([30, 36], [29, 31], 0), ([], [29, 29], 0)):
            with patch.object(board, "_start_temperatures", lambda records: {("a",): mine, ("b",): its}[records]):
                self.assertAlmostEqual(board._warmer_by("android", first, second), more)
                self.assertEqual((board._warmer_by("mac", first, second), board._warmer_by("android", ("litert-lm-gpu", first[1]), ("llama.cpp-gpu", second[1]))), (0, 0))
        with patch.object(board, "_warmer_by", lambda *x: 6.4):      # the table names a phone as the records do
            self.assertEqual([board._warm_start_effect("android", (first[0], {"device": name}), second, "decode_tps") is None for name in ("SM-S942Q", "Pixel 8a (DDP akita-35)", "Pixel 11 Pro", "Pixel 9")],
                             [False, True, True, True])
        lines = {("phone", "decode_tps"): [(3, 10), (6, 20)], ("phone", "ttft_ms"): [(3, 10)]}
        with patch.object(board, "_warm_start_lines", lambda path: lines), patch.object(board, "_warmer_by", lambda plat, one, beside: 6.4 if one is first else 0), \
                patch.object(board, "shown_device", lambda device: device):
            self.assertEqual([round(x, 3) if x else x for x in (board._warm_start_effect("android", *pair, metric) for pair, metric in (
                ((first, second), "decode_tps"), ((first, second), "ttft_ms"), ((first, second), "prefill_tps"), ((second, first), "decode_tps")))], [1.25, 1.1, None, 1])
            self.assertEqual([board._warm_start_words("android", first, second, metric).split("), and ")[-1] for metric in ("decode_tps", "prefill_tps")],
                             ["9 of 10 rows measured here lost no more than 20 % by that", "what that costs on this phone was not measured"])
        # on a phone of which nobody knows it, no lead is large enough: not even one past the largest change between two sets of runs
        pair = [cell("android", arm, (v - .1, v, v + .1), device="phone", day=day, pass_state=FIRST) for arm, v, day in (("litert-lm-cpu", 10, 23), ("llama.cpp", 90, 21))]
        table = {("phone", "CPU", SHORT, "decode_tps"): (1.5, frozenset(board.condition_name(w) for w in board._blocked("android", SHORT, *pair, "decode_tps")))}
        for known, warmer, want in ((lines, 6.4, True), ({}, 6.4, False), ({}, 0, True)):
            with patch.object(board, "_conditions", lambda path: table), patch.object(board, "_warm_start_lines", lambda path: known), patch.object(board, "_unread_start", lambda *x: (1, "")), \
                    patch.object(board, "_warmer_by", lambda plat, one, beside: warmer if one[0] == "litert-lm-cpu" else 0):
                self.assertEqual(board.beyond_conditions("android", SHORT, *pair) is not None, want, (known, warmer))

    def test_the_name_of_a_condition(self):
        for words, name in (("not timed in the same state (first pass / after a full pass)", "not timed in the same state, after a full pass and first pass"),
                            ("not timed in the same state (after a full pass / first pass)", "not timed in the same state, after a full pass and first pass"),
                            ("a reply ended before its token limit (reply of 90 tokens (counted) / reply of 128 tokens)", "a reply ended before its token limit"),
                            ("one of the two phones is in a device lab: another phone (a phone in a device lab / )", "one of the two phones is in a device lab"),
                            ("measured on different days", "measured on different days")):
            self.assertEqual(board.condition_name(words), name)

    def test_the_notes_beside_a_row(self):
        """Every sentence comes from one place, stands by itself, and a row with nothing to say has none."""
        def notes(plat, arm, line=(), task=SHORT, **more):
            one = cell(plat, arm, (20, 20.1, 20.2), task, **more)
            return board.row_notes(plat, task, one, [one, *line])
        self.assertEqual([notes("mac", "mlx-swift"), notes("ios", "litert-lm", thermal_initial="nominal"), notes("windows", "llama.cpp")], [[], [], []])
        log = {"beside_read": "counted passes"}
        self.assertEqual(notes("mac", "mlx-swift", beside_cores="2.6", **log), ["Other programs kept up to 2.6 CPU cores busy while it was timed."])
        self.assertEqual(notes("mac", "mlx-swift", beside_cores="0.9", **log), [])
        self.assertEqual(notes("mac", "mlx-swift", beside_cores="1.2", beside_read="before the start"), ["Other programs kept up to 1.2 CPU cores busy just before one of its runs."])
        # beside the numbers it is compared with: about as many, more, by a look only, on another place of the same computer
        for arm, cores, read, alike in (("llama.cpp", "2.5", "counted passes", True), ("llama.cpp", "0.1", "counted passes", False), ("llama.cpp", "2.5", "before the start", False),
                                        ("litert-lm-cpu", "0.1", "counted passes", None)):
            other = cell("mac", arm, (30, 30.1, 30.2), NATIVE, beside_cores=cores, beside_read=read)
            self.assertEqual(notes("mac", "mlx-swift", [other], beside_cores="2.6", **log)[0].endswith("busy while it was timed, and about as many beside every number it is compared with."), bool(alike), (arm, cores))
        self.assertEqual(notes("ios", "litert-lm", cold=True, thermal_initial="fair"), ["A run started when the phone was warm already (heat state fair)."])
        capped = cell("android", "litert-lm-cpu", (20, 20.1, 20.2), NATIVE, cpu_cap_start_drop_pct="12.0")
        self.assertIn("The clock ceiling of the processor stood at 88 % of its maximum when a run started.", board.row_notes("android", NATIVE, capped))
        with patch.object(board, "known_low", lambda *x: "more threads than cores (8 on 4)"):
            self.assertIn("This number may read too low: more threads than cores (8 on 4).", board.row_notes("android", NATIVE, capped))
        for more, says in (({"cache_launches": True}, "Each of these launches also built the engine's file cache, so it is in no order."),
                           ({"login_launches": (1, 3)}, "Somebody logged into the PC during 1 of these 3 launches.")):
            arm, a = cell("windows", "llama.cpp", (20, 20.1, 20.2), NATIVE)
            self.assertEqual(board.row_notes("windows", NATIVE, (arm, {**a, **more})), [says])

    def test_other_programs_beside_a_side_ask_for_a_larger_lead(self):
        mac, pc, cpu = ((1.0, 10), (1.952, 10), (2.0, 16), (3.9, 16), (4.1, None)), ((1.0, None), (2.0, None)), ((0.5, None), (1.952, None))
        for plat, arms, loads, task in (("mac", ("mlx-swift", "llama.cpp"), mac, NATIVE), ("mac", ("mlx-swift", "llama.cpp"), mac, SHORT),
                                        ("windows", ("litert-lm-gpu", "llama.cpp-vulkan"), pc, NATIVE), ("windows", ("litert-lm-cpu", "llama.cpp"), cpu, NATIVE)):
            for cores, behind in (("", 0), (f"{loads[0][0] - 0.004:.3f}", 0), *loads):
                why, few = f"other programs ran beside a launch ({float(cores or 0):.1f} cores)", ", and a lead of {} % or less proves nothing then"
                # beside the slower side, the faster one, both: how large its lead has to be (None: no lead is enough)
                for busy, asks in (((0,), behind), ((1,), 0 if loads is cpu else behind and 10 if behind is not None else 10), ((0, 1), behind)):      # on a processor the faster one owes nothing
                    for lead in (9.5, 10.5, 15.5, 16.5, 95):
                        stands = asks is not None and lead > asks
                        pair = [cell(plat, arm, (v - .1, v, v + .1), task, beside_cores=cores if i in busy else "") for i, (arm, v) in enumerate(zip(arms, (21, 21 * (1 + lead / 100))))]
                        pair = [(arm, {**a, "launches": a["launches"] * 2}) for arm, a in pair]
                        got = [board.order(plat, task, *x) for x in (pair, pair[::-1])]
                        self.assertEqual(got, [(1, board.SAME_BITS), (0, board.SAME_BITS)] if stands else [None, None], (plat, arms, cores, busy, lead))
                        words = [w for w in board.not_ranked(plat, task, *pair) if "other programs" in w]
                        self.assertEqual(bool(words), not stands, (plat, arms, cores, busy, lead))
                        if busy != (0, 1) and words:
                            self.assertEqual(words, [why + (few.format(asks) if asks else "")])
                        end = {(0,): "; other programs ran beside A; the lead is larger than what they are known to cost", (1,): "; other programs ran beside B; it was faster all the same"}.get(busy)
                        if stands and end:
                            self.assertEqual(board.order_words(plat, task, *pair, names=("A", "B")).endswith(end), behind != 0)
        # a short chat's prompt is over in a moment, and beside other programs it came up to 13.3 % later: its first token takes 25 %, its reply 10 %
        for cores, late, stands in (("", 120, [1, 1]), ("1.4", 120, [1, None]), ("1.4", 124, [1, None]), ("1.4", 126, [1, 1]), ("3.5", 126, [1, 1]), ("4.2", 300, [None, None])):
            pair = [cell("mac", arm, (v - .1, v, v + .1), SHORT, ttft_ms=str(first), harness_stamp="2026-07-30-protocol-r4", beside_cores=c)
                    for arm, v, first, c in (("mlx-swift", 21, late, cores), ("litert-lm", 25, 100, ""))]
            self.assertEqual([(board.order("mac", SHORT, *pair, metric) or [None])[0] for metric in ("decode_tps", "ttft_ms")], stands, (cores, late))
            self.assertEqual([any("other programs" in w for w in board.not_ranked("mac", SHORT, *pair, metric)) for metric in ("decode_tps", "ttft_ms")], [x is None for x in stands], (cores, late))
        # both sides in the log of the counted passes: what ran beside both asks nothing, only what the slower side had more
        for arms, task, slow, fast, lead, stands in ((("mlx-swift", "llama.cpp"), NATIVE, "2.6", "2.5", 6, True), (("mlx-swift", "llama.cpp"), NATIVE, "2.6", "0.1", 6, False),
                                                     (("mlx-swift", "llama.cpp"), NATIVE, "2.6", "1.5", 9.5, False), (("mlx-swift", "llama.cpp"), NATIVE, "2.6", "1.5", 10.5, True),
                                                     (("mlx-swift", "llama.cpp"), NATIVE, "2.6", "0.5", 15.5, False), (("mlx-swift", "llama.cpp"), NATIVE, "2.6", "0.5", 16.5, True),
                                                     (("mlx-swift", "llama.cpp"), NATIVE, "0.1", "2.6", 9.5, False), (("mlx-swift", "llama.cpp"), NATIVE, "0.1", "2.6", 10.5, True), (("mlx-swift", "llama.cpp"), NATIVE, "1.7", "2.6", 6, True), (("mlx-swift", "llama.cpp"), NATIVE, "4.5", "4.4", 95, False)):
            pair = [cell("mac", arm, (v - .1, v, v + .1), task, beside_cores=c, beside_read="counted passes") for arm, v, c in zip(arms, (21, 21 * (1 + lead / 100)), (slow, fast))]
            pair = [(arm, {**a, "launches": a["launches"] * 2}) for arm, a in pair]
            self.assertEqual([board.order("mac", task, *x) for x in (pair, pair[::-1])], [(1, board.SAME_BITS), (0, board.SAME_BITS)] if stands else [None, None], (slow, fast, lead))
            words = [w for w in board.not_ranked("mac", task, *pair) if "other programs" in w]
            self.assertEqual([w.split(", and a lead")[0] for w in words], [] if stands else [f"other programs ran beside a launch ({max(slow, fast)} cores, {min(slow, fast)} beside the other side)"], (slow, fast, lead))
            if stands and (slow, fast) in (("2.6", "2.5"), ("0.1", "2.6")):
                says = {"2.6": "; other programs ran beside B (2.5 cores, 2.6 beside the other side); other programs ran beside A (2.6 cores, 2.5 beside the other side)",
                        "0.1": "; other programs ran beside B (2.6 cores, 0.1 beside the other side); it was faster all the same"}[slow]
                self.assertEqual(board.order_words("mac", task, *pair, names=("A", "B")), f"B is faster (same bits){says}")
        # no difference off a Mac, whatever a row says: beside the slower side no lead is enough
        for plat, arms, task in ((p, arms, t) for p, t in (("windows", NATIVE), ("linux", SHORT)) for arms in (("litert-lm-cpu", "llama.cpp-cpu"), ("litert-lm-gpu", "llama.cpp-gpu"))):
            pair = [cell(plat, arm, (v - .1, v, v + .1), task, beside_cores=c, beside_read="counted passes") for arm, v, c in zip(arms, (21, 42), ("2.6", "2.5"))]
            pair = [(arm, {**a, "launches": a["launches"] * 2}) for arm, a in pair]
            self.assertIsNone(board.order(plat, task, *pair), (plat, arms))
            self.assertTrue(any("other programs" in w for w in board.not_ranked(plat, task, *pair)), (plat, arms))
        # not in one set of runs, or one side by a look only: each side by what ran beside it
        for other in ({"campaign": "results/raw/2026-12-22-fixture-mac"}, {"beside_read": "before the start"}):
            pair = [cell("mac", arm, (v - .1, v, v + .1), NATIVE, **{"beside_cores": c, "beside_read": "counted passes", **more})
                    for arm, v, c, more in (("mlx-swift", 21, "2.6", {}), ("llama.cpp", 22.3, "2.5", other))]
            self.assertIsNone(board.order("mac", NATIVE, *pair), other)
            self.assertTrue(any("other programs" in w for w in board.not_ranked("mac", NATIVE, *pair)), other)
        # near each other with as much beside both: they are no reason
        near = [cell("mac", arm, (20.9, 21, 21.1), NATIVE, beside_cores="2.6", beside_read="counted passes") for arm in ("mlx-swift", "llama.cpp")]
        self.assertEqual([w for w in board.not_ranked("mac", NATIVE, *near) if "other programs" in w], [])
        # a side with a clear lead that something else stops: its other programs are no reason, and nothing says that its lead is small
        fast, slow = cell("mac", "mlx-swift", (40, 41, 42), NATIVE, beside_cores="2.1"), cell("mac", "llama.cpp", (20, 20.5, 21), NATIVE)
        self.assertEqual(board.not_ranked("mac", NATIVE, fast, (slow[0], {**slow[1], "builds": 2})), ["the launches of one side are not one build"])
        # each number stands by itself. Qwen3 4B on a PC's GPU: LiteRT-LM's reply is 6.6 % faster, and only llama.cpp's prompt was still rising
        lite = cell("windows", "litert-lm-gpu", (144.9, 145.1, 145.3), NATIVE, prefill_tps="900", ttft_ms="1100")
        for prompt, first in (("700", "1400"), ("1200", "800")):
            rival = cell("windows", "llama.cpp-cuda", (136, 136.2, 136.4), NATIVE, prefill_tps=prompt, ttft_ms=first)
            for what, stops in ((None, ()), ("prefill_tps", ("prefill_tps", "ttft_ms")), ("ttft_ms", ("prefill_tps", "ttft_ms")), ("decode_tps", ("decode_tps",))):
                late = rival[0], {**rival[1], "rising": {what: 7} if what else {}, "first_token_clock": lite[1]["first_token_clock"]}
                for metric in board.SPEEDS:
                    calm = board.order("windows", NATIVE, lite, (late[0], {**late[1], "rising": {}}), metric)
                    self.assertIsNotNone(calm, metric)
                    self.assertEqual(board.order("windows", NATIVE, lite, late, metric), None if metric in stops and calm[0] == 0 else calm, (prompt, what, metric))
        # still getting faster and other programs beside it: the line says both
        a = ("llama.cpp", {**cell("mac", "llama.cpp", (40, 41, 42), NATIVE, beside_cores="1.5")[1], "rising": {"decode_tps": 7}})
        self.assertEqual(board.order_words("mac", NATIVE, a, cell("mac", "mlx-swift", (20, 21, 22), NATIVE), names=("A", "B")),
                         "A is faster (same bits); A was still getting faster; it was faster all the same; other programs ran beside A; it was faster all the same")
        # only the launches that count are asked
        rows = [row("mac", "mlx-swift", NATIVE, False, 20, n, beside_cores=cores, first_ever=first) for n, (cores, first) in enumerate((("1.9", "True"), ("0.21", ""), ("0.3", "")))]
        self.assertEqual(board.arm_row(rows)["beside_cores"], 0.3)
        # the line says when it is one look only, of the launch with the most
        for read, says in ((("", ""), "1.4 cores)"), (("before the start", "counted passes"), "1.4 cores)"), (("counted passes", "before the start"), "1.4 cores, seen just before it)"),
                           (("counted passes", "before and after"), "1.4 cores, seen just before or after it)")):
            a = board.arm_row([row("mac", "mlx-swift", NATIVE, False, 20 + n / 10, n, beside_cores=cores, beside_read=r) for n, (cores, r) in enumerate(zip(("0.3", "1.4"), read))])
            self.assertEqual([why for why, *_ in board.held_back("mac", NATIVE, ("mlx-swift", a), "decode_tps")], ["other programs ran beside a launch (" + says])
        # each platform's own fields
        for conditions, want in (({"busyOthers": ["du:52%", "mds_stores:103%"]}, 1.55), ({"busyOthers": []}, 0), ({"busyCoresBeforeLaunch": 0.6251}, 0.625),
                                 ({"busyOthers": ["du:52%"], "busyCoresBeforeLaunch": 2.9}, 2.9), ({}, None),
                                 ({"hostCpu": {"busyPercent": {str(n): 1 for n in range(16)}}, "hostBefore": {"cpuBusyPercent": 3.1, "processorTimePercent": 9}, "hostAfter": {"cpuBusyPercent": 2}}, 0.496),
                                 # the older job read another counter, which stands far above the programs' own time
                                 ({"hostCpu": {"busyPercent": {str(n): 1 for n in range(16)}}, "hostBefore": {"cpuBusyPercent": 26}, "hostAfter": {"cpuBusyPercent": 20}}, None)):
            self.assertEqual(build_summary.beside_cores_of({"conditions": conditions}), want, conditions)

    def test_a_computer_that_loses_a_tenth_in_small_steps(self):
        for plat in ("linux", "windows"):
            for last, expected in ((90, .90), (91, .91 if plat == "linux" else None)):
                rows = [row(plat, "llama.cpp", NATIVE, n == 0, speed, n if plat == "linux" else 0,
                            launch_pass=str(n + 1)) for n, speed in enumerate((100, 94, 92, last))]
                got = bench_common.slowed_down(rows, rows[1:], "decode_tps")
                self.assertEqual(got and got[0], expected)
                self.assertIsNone(bench_common.slowed_down(rows, rows[1:3], "decode_tps"))

    def test_a_smaller_fall_on_linux_takes_every_run_of_every_start(self):
        def read(third):
            rows = [row("linux", "llama.cpp", NATIVE, n == 0, speed, timestamp=f"2026-12-23T0{i}:0{n}:00Z")
                    for i, speeds in enumerate([(100, 98, 97, 95)] * 2 + [third]) for n, speed in enumerate(speeds)]
            return bench_common.slowed_down(rows, [r for r in rows if r["cold_run"] == "False"], "decode_tps")
        self.assertEqual(read((100, 98, 97, 95))[0], .95)
        self.assertIsNone(read((100, 98, 97, 95.1)))
        for speeds in ((100, 97, 97, 94), (100, 97, 98, 94), (80, 98, 99, 95)):
            self.assertIsNone(read(speeds), speeds)

    def test_the_slow_first_run_of_a_start_does_not_hide_a_steady_fall_on_linux(self):
        for plat, found in (("linux", .957), ("mac", None), ("windows", None)):
            rows = [row(plat, "llama.cpp", NATIVE, n == 0, speed, timestamp=f"2026-12-23T0{i}:0{n if plat != 'windows' else 0}:00Z")
                    for i in range(3) for n, speed in enumerate((80, 94, 92, 90))]
            got = bench_common.slowed_down(rows, [r for r in rows if r["cold_run"] == "False"], "decode_tps")
            self.assertEqual(got and round(got[0], 3), found, plat)

    def test_a_device_that_slowed_down_within_its_launches(self):
        """An order holds for the best and for the last counted pass of a launch in which one of them read below 0.9 of the pass before it."""
        def number(plat, arm, passes, task=NATIVE, **extra):
            """(arm, arm_row result) of three launches; passes: the reply speeds of one, the first of them cold."""
            rows = [row(plat, arm, task, n == 0, v + launch / 100, timestamp=f"2026-12-23T0{launch}:{n if plat in ('mac', 'ios') else 0:02d}:00Z", **{**FOUR, **extra})
                    for launch in (1, 2, 3) for n, v in enumerate(passes)]
            return arm, board.arm_row(rows)

        def bench(before, counted):
            """llama-bench on a phone's GPU: the repetitions of a launch are one row."""
            return cell("android", "llama.cpp-gpu", [counted, counted + .01, counted + .02], NATIVE, cold=False, decode_tps_before=str(before), bench_pass="prefill 1 of 5; decode 2 of 5")
        said = "one side slowed down during its runs: the counted pass is 21 % slower than the pass before it"
        lite = lambda v: cell("android", "litert-lm-gpu", [v, v + .01, v + .02], NATIVE, cold=False)  # noqa: E731
        # the Galaxy S26's GPU, Gemma 4 E2B: llama.cpp fell from 24.6 to 19.5 within each launch, LiteRT-LM read 22
        for rival, want, why in ((22, None, [said]), (30, 0, []), (19.4, None, [said]), (15, 1, [])):
            pair = lite(rival), bench(24.6, 19.5)
            for one, two, turn in ((*pair, False), (*pair[::-1], True)):
                got = board.order("android", NATIVE, one, two)
                self.assertEqual(got and got[0], want if want is None or not turn else 1 - want, (rival, turn))
                self.assertEqual(board.not_ranked("android", NATIVE, one, two), why, (rival, turn))
        self.assertIn("slowed down during its runs", board.order_words("android", NATIVE, lite(30), bench(24.6, 19.5), names=("LiteRT-LM", "llama.cpp")))
        # the row says it too, and a row that held its speed does not
        slower = lambda one: [n for n in board.row_notes("android", NATIVE, one) if "slowed" in n]  # noqa: E731
        self.assertEqual([slower(bench(24.6, 19.5)), slower(bench(19.5, 19.5)), slower(lite(22))], [["The device slowed down during its runs: the counted reply is 21 % slower than the one before it."], [], []])
        # one that gets faster, and one that falls by less than a tenth, ask nothing
        for before in (15, 19.5, 21.5):
            self.assertEqual(bench(before, 19.5)[1]["slowed"], {})
            self.assertEqual(board.order("android", NATIVE, lite(22), bench(before, 19.5))[0], 0)
        # the passes of a launch as rows of their own: the first one is slow because it is the first; then 40, 36, 30: best 40, middle 36, last 30
        for plat in ("mac", "ios"):
            falling = number(plat, "llama.cpp", [20, 40, 36, 30])
            fall, best, last = falling[1]["slowed"]["decode_tps"]
            self.assertEqual([round(x, 2) for x in (fall, *best, *last)], [.83, 1.11, 1.11, 1.11, .83, .83, .83])
            for rival, want in ((44, 0), (38, None), (33, None), (28, 1)):
                got = board.order(plat, NATIVE, number(plat, "mlx-swift", [rival - 1, rival, rival, rival]), falling)
                self.assertEqual(got and got[0], want, (plat, rival))
            # a first pass that was the fastest counts as the pass before
            self.assertEqual(round(number(plat, "llama.cpp", [40, 30, 30, 30])[1]["slowed"]["decode_tps"][1][0], 2), 1.33)
            self.assertEqual(number(plat, "llama.cpp", [20, 30, 36, 40])[1]["slowed"], {})
        # the ends are those of the launches' passes, not the range of all runs made wider: the best passes of three launches are 40, 42 and 44
        rows = [row("ios", "llama.cpp", NATIVE, n == 0, v, timestamp=f"2026-12-23T0{i}:{n:02d}:00Z", **FOUR) for i, k in enumerate((1, 1.05, 1.1)) for n, v in enumerate((20 * k, 40 * k, 36 * k, 30 * k))]
        falling = "llama.cpp", board.arm_row(rows)
        self.assertEqual([(round(v, 1), [round(x, 1) for x in span]) for v, span in board._ends("ios", NATIVE, falling, "decode_tps")],
                         [(37.8, [36, 39.6, 9]), (31.5, [30, 33, 9]), (42, [40, 44, 9])])
        self.assertEqual(board.order("ios", NATIVE, number("ios", "mlx-swift", [47, 48, 48, 48]), falling)[0], 0)
        # a time to the first token turns the other way, and has to be more than 10 ms longer besides: 19 ms after 13 is no slower phone
        first = lambda *passes: board.arm_row(  # noqa: E731
            [row("ios", "llama.cpp", SHORT, n == 0, timestamp=f"2026-12-23T0{i}:{n:02d}:00Z", **{**FOUR, "ttft_ms": str(v), "prompt_tokens": "20", "gen_tokens": "128"}) for i in (1, 2, 3) for n, v in enumerate(passes)])
        self.assertNotIn("ttft_ms", first(90, 13, 19, 19)["slowed"])
        self.assertEqual([round(v, 2) for v in first(900, 100, 130, 130)["slowed"]["ttft_ms"][1]], [1.3, 1.3, 1.3])
        self.assertEqual([round(end[0]) for end in board._ends("ios", SHORT, ("llama.cpp", first(900, 100, 130, 130)), "ttft_ms")], [130, 130, 100])
        # a pass that ended badly is no pass before; ExecuTorch on the Mac starts its program for every pass
        self.assertEqual(number("mac", "executorch-mlx", [40, 30, 30, 30])[1]["slowed"], {})
        # but for a launch of several passes ("+passes"): its four records are one launch, twelve are three, and the first two may end within one second
        for stamp, launches, want in (("+passes", 1, (.67, 1.5, .975)), ("+passes", 3, (.67, 1.5, .975)), ("", 1, None), ("", 3, None)):
            rows = [row("mac", "executorch-xnnpack", NATIVE, n == 0, v, timestamp=f"2026-12-23T0{i}:{max(n - 1, 0):02d}:00Z", **{**FOUR, "harness_stamp": "executorch-mac-v1-2026-10-08" + stamp}) for i in range(launches) for n, v in enumerate((50, 60, 40, 39))]
            for order in (rows, rows[::-1]):
                got = bench_common.slowed_down(order, [r for r in rows if r["cold_run"] == "False"], "decode_tps")
                self.assertEqual(got and tuple(round(v, 3 if n else 2) for n, v in enumerate((got[0], got[1][0], got[2][0]))), want, (stamp, launches))
        # a phone that recovered on its last pass: no lower end above the number
        self.assertEqual([round(v, 2) for v in number("ios", "llama.cpp", [40, 30, 32, 35])[1]["slowed"]["decode_tps"][2]], [1, 1, 1])
        # one launch of three is not the middle of them
        rows = [row("ios", "llama.cpp", NATIVE, n == 0, v, timestamp=f"2026-12-23T0{i}:{n:02d}:00Z", **FOUR) for i, a in enumerate(([20, 30, 20], [20, 30, 30], [20, 30, 30])) for n, v in enumerate(a)]
        self.assertEqual(board.arm_row(rows)["slowed"], {})

    def test_the_start_of_the_clock_decides_and_not_its_fall(self):
        def rows(starts, falls, device="SM-S942Q"):
            return [row("android", "litert-lm-cpu", SHORT, True, v, i, device=device, cpu_capped="true", cpu_cap_drop_pct=str(f), cpu_cap_start_drop_pct=str(s))
                    for i, (v, s, f) in enumerate(zip((40, 41, 42), starts, falls))]
        def shown(rows, a):
            a = {**a, "arm": "litert-lm-cpu", "platform": "android", "task": SHORT, "engine": "v1", "cpu_capped_counted": f"{a['cpu_capped_counted_n']}/{len(rows)}"}
            return render_dashboard.cap_mark(a)
        # a free start: every launch counts, and the largest fall is shown
        a = board.arm_row(free := rows((0, 5, 0), (16.2, 63.2, 40)))
        self.assertEqual((a["n"], a["cold_median"], a["cpu_capped_n"]), (3, 41, 0))
        self.assertEqual(shown(free, a), "◇ cpu-capped, counted (free at the start), max drop 63.2 % (3 of 3 runs)")
        self.assertNotIn("ceiling_fell", board.cell_row(free))
        # a lowered start, or none on record: the line stays, and the cell shows them with the note alone
        for starts in ((5.1, 6, 7), ("", "", "")):
            low = rows(starts, (16.2, 63.2, 40))
            self.assertEqual((board.arm_row(low)["n"], board.cell_row(low)["ceiling_fell"]), (0, board.CEILING_NOTE), starts)
        self.assertEqual(board.arm_row(rows((0, "", ""), (40, 40, 40)))["n"], 1)
        # a lab's phone was held down from the start, and the note says at how much
        for starts, words in (((28.3, 34, 28.3), "66 to 72"), ((28.3,) * 3, "72")):
            lab = rows(starts, (28.3, 53, 34), "SM-S942U1 (DDP m1q-36)")
            a, note = board.cell_row(lab), f"the lab's phone started with its big cores' clock ceiling at {words} % of the maximum"
            self.assertEqual((board.arm_row(lab)["n"], a["n"], a["ceiling_fell"]), (0, 3, note))
            self.assertEqual(shown(lab, a), f"⚠ {note}, no order (3 of 3 runs)")
            self.assertIn(note, board.not_ranked("android", SHORT, ("litert-lm-cpu", a), ("llama.cpp", a)))

    def test_a_token_count_that_is_not_recorded_leaves_no_order(self):
        for key, what in (("prompt_tokens", "prompt"), ("gen_tokens", "reply")):
            for missing in ((1,), (0, 1)):
                pair = [cell("mac", arm, v, NATIVE, **({key: ""} if i in missing else {})) for i, (arm, v) in enumerate((("mlx-swift", (20, 21, 22)), ("llama.cpp", (40, 41, 42))))]
                for metric in board.SPEEDS:
                    self.assertIn(f"the number of the {what}'s tokens was not recorded", board.not_ranked("mac", NATIVE, *pair, metric))
                    self.assertIsNone(board.order("mac", NATIVE, *pair, metric))
                self.assertEqual(board.unlike("mac", NATIVE, *pair), [])        # no mark beside the numbers

    def test_an_order_needs_two_files_that_anybody_can_get(self):
        """models/public-files.tsv: grade 1 can be fetched, grade 2 made again, grade 3 neither. The same for every runtime, LiteRT-LM's own exports too."""
        head = public_files.COLUMNS
        line = lambda **v: "\t".join(str({**dict.fromkeys(head, "-"), **v}[k]) for k in head)  # noqa: E731
        hub = {"repository": "org/open", "revision": "0a1b2c", "since": "2026-10-01"}
        sha = {k: k * 64 for k in "abcdef0123456789"}
        table = [line(sha256=sha["a"], file="open.bin", grade=1, **hub), line(sha256=sha["b"], file="made.bin", grade=2, command="python3 export.py", made_again="another person, 2026-12-20"),
                 line(sha256=sha["c"], file="ours.bin", grade=3), line(sha256=sha["d"], file="asked.bin", grade=3, repository="org/by-approval"),
                 # one name, two contents: the second from the 20th on; and a repository that is the model (MLX)
                 line(sha256=sha["e"], file="sub/named.bin", grade=1, **hub), line(sha256=sha["f"], file="sub/named.bin", grade=3, **{**hub, "since": "2026-12-20"}),
                 # records that name no repository, or only a file of the model's folder; and one whose file nobody can tell
                 line(sha256=sha["7"], file="macos/x.aimodel/main.mlirb", grade=1, run_as="core-ai/x, core-ai/x-again", **hub), line(grade="?", run_as="core-ai/lost"),
                 line(sha256=sha["8"], file="cpu/int4/model.onnx", grade=1, run_as="org/open/genai_config.json", **hub),
                 # a repository that shows its sums only after a login
                 line(sha256="-", file="gated.bin", grade=1, known_by=public_files.NO_SUMS, **{**hub, "repository": "org/gated"}),
                 line(sha256=sha["1"], file="model.safetensors", grade=1, **{**hub, "repository": "Org/Whole"}),
                 # a newer export of the same weights: timed and public, timed and not public, no faster, not timed, timed at another place
                 *(line(sha256=sha[k], file=f"old{k}.bin", grade=1, **hub, newer_form=form, newer_public=public, newer_on=on, newer_prompt=prompt, newer_reply=reply)
                   for k, form, public, on, prompt, reply in (("2", "new.bin", "yes", "GPU", "1.0", "1.4"), ("3", "new.bin", "no", "GPU", "1.4", "-"), ("4", "new.bin", "yes", "GPU", "1.04", "1.05"),
                                                              ("5", "new.bin", "yes", "-", "-", "-"), ("6", "new.bin", "yes", "CPU", "1.4", "1.4")))]

        def number(arm, value, key="", stored=True, **file):
            file = {"model_id": "org/open", "model_file": "", "model_sha256": sha.get(key, key), **file}
            return cell("mac", arm, [value * .999, value, value * 1.001], SHORT, prompt_tokens="21", gen_tokens="128", source="results/raw/x/y.json" if stored else "", **file)
        said = lambda one: [n for n in board.row_notes("mac", SHORT, one) if "this file" in n.lower() or "export" in n]  # noqa: E731
        ours, unknown, older = "the model file of one side is not published", "whether anybody can download the model file of one side is not known", "an older export of this model"
        with tempfile.TemporaryDirectory(prefix="public-files-") as tmp, patch.object(public_files, "not_public", NOT_PUBLIC), patch.object(public_files, "TABLE", os.path.join(tmp, "files.tsv")):
            write = lambda *lines: pathlib.Path(public_files.TABLE).write_text("\n".join(["\t".join(head), *lines]) + "\n")  # noqa: E731
            write(*table)
            public_files.load.cache_clear()
            self.addCleanup(public_files.load.cache_clear)
            bits = patch.object(board, "bits_apart", lambda a, b: [])
            with bits:
                for arms in (("litert-lm", "llama.cpp"), ("llama.cpp", "litert-lm"), ("executorch-mlx", "mlx-swift"), ("mlx-swift", "core-ai")):
                    for key, want in (("a", ""), ("b", ""), ("c", ours), ("d", ours), ("9", unknown)):
                        pair = number(arms[0], 200, key), number(arms[1], 100, "a")
                        for one, two, lead in ((*pair, 0), (*pair[::-1], 1)):
                            self.assertEqual((board.order("mac", SHORT, one, two) or [None])[0], None if want else lead, (arms, key))
                            self.assertEqual([w for w in board.not_ranked("mac", SHORT, one, two) if "model file of one side" in w], [want] if want else [])
                    self.assertEqual(said(number(arms[0], 200, "c")), ["This file is not published, so nobody else can measure it, and it is in no order."])
                    self.assertEqual(said(number(arms[0], 200, "9")), ["Whether anybody can download this file is not known, and it is in no order."])
                    self.assertEqual(said(number(arms[0], 200, "a")), [])
                    self.assertEqual([board.file_note("mac", *number(arms[0], 200, key)) for key in "a9c"], ["", public_files.NOT_KNOWN, public_files.NOT_PUBLISHED])
                    # one of the two files behind a number is ours
                    self.assertIsNone(board.order("mac", SHORT, number(arms[0], 200, f"{sha['a']} / {sha['c']}"), number(arms[1], 100, "a")))
                # a run on somebody's own machine has its files at hand (compare.py); so has a made-up record
                mine = tuple((arm, dict(a, own_run=True)) for arm, a in (number("litert-lm", 200, "c"), number("llama.cpp", 100, "9")))
                self.assertEqual(board.order("mac", SHORT, *mine), (0, board.SAME_BITS))
                self.assertEqual(board.order("mac", SHORT, number("litert-lm", 200, "c", stored=False), number("llama.cpp", 100, "a")), (0, board.SAME_BITS))
                # an older export keeps its number and its order, and the order says nothing about the runtimes: only after a run in turns at that place
                for key, want in (("2", older), ("3", older + "; a newer export of the same weights ran faster in our trial and is not published"), ("4", ""), ("5", ""), ("6", "")):
                    pair = number("litert-lm", 200, key), number("llama.cpp", 100, "a")
                    self.assertEqual(board.order("mac", SHORT, *pair), (0, board.AS_PUBLISHED if want else board.SAME_BITS), key)
                    self.assertEqual(said(pair[0]), [want[0].upper() + want[1:] + "."] if want else [])
                    self.assertEqual(want in board.order_words("mac", SHORT, *pair, names=("A", "B")), True)
                    self.assertEqual("1.4" in board.order_words("mac", SHORT, *pair, names=("A", "B")), False)
            # a record without a sha256: by the repository, the name and the day
            for key, day, changed in (("e", "2026-12-21", True), ("f", "2026-10-10", False), ("", "2026-12-19", True),
                                      ("", "2026-12-20", False), ("a", "2026-10-10", False), ("9", "2026-12-19", False)):
                self.assertEqual(public_files.replaced("org/open", "named.bin", sha.get(key, ""), day), public_files.REPLACED if changed else "")
            named = lambda model, name, day: (public_files.find(model, name, "", day) or {}).get("sha256", "")[:1]  # noqa: E731
            self.assertEqual([named("org/open/a_name_of_ours", "named.bin", d) for d in ("2026-09-30", "2026-10-01", "2026-12-19", "2026-12-20")], ["", "e", "e", "f"])
            self.assertEqual([named("org/open", n, "2026-12-01") for n in ("org_open_named.bin", "sub", "other.bin")], ["e", "e", ""])
            self.assertEqual([named(m, "", "2026-12-01") for m in ("org/whole", "org/none")], ["1", ""])
            self.assertEqual([named(m, n, "2026-12-01") for m, n in (("core-ai/x", ""), ("core-ai/x-again", "main.mlirb"), ("org/open", "genai_config.json"), ("org/gated", "gated.bin"))], ["7", "7", "8", "-"])
            self.assertEqual([public_files.not_public(*file, "2026-12-01") for file in (("core-ai/x", "", ""), ("org/gated", "gated.bin", ""), ("core-ai/lost", "", ""), ("core-ai/none", "", ""))],
                             ["", "", public_files.NOT_KNOWN, public_files.NOT_KNOWN])
            write(line(sha256=sha["a"], grade=1, run_as="core-ai/x", file="a", **hub), line(sha256=sha["b"], grade=1, run_as="core-ai/y, core-ai/x", file="b", **hub))
            public_files.load.cache_clear()
            self.assertRaises(public_files.Broken, public_files.load, public_files.TABLE)       # one id, two files
            # "not published" is said of a file with weights alone, never because of the name of a settings file that a record has
            there = False, [("cpu/int4/model.onnx", sha["8"], "2026-10-01", "0a1b2c")]
            for name, sum_, grade in (("genai_config.json", "", "?"), ("tokenizer.model", "", "?"), ("config.json", "", "?"), ("", "", "?"), ("gone.pte", "", "3"), ("gone.gguf", "", "3"), ("genai_config.json", sha["9"], "3"),
                                      ("int4", "", "1"), ("model.onnx", "", "1"), ("int4", sha["8"], "1")):
                self.assertEqual([x["grade"] for x in public_files.lines_of("org/open", [("org/open", name, sum_, "2026-12-01")], there)], [grade], (name, sum_))
            self.assertEqual([x["grade"] for x in public_files.lines_of("org/open", [("org/open", "", "", "2026-12-01")], (None, []))], ["3"])       # nobody can see the repository
            # an export of our own that is public after all: its line stays, whatever --refresh would write of a record that says "own-export"
            fetched = dict.fromkeys(head, "-") | {**hub, "sha256": sha["a"], "file": "own.pte", "grade": "1", "run_as": "own-export/own"}
            asked = [("own-export/own", "own.pte", s, "2026-12-24") for s in (sha["a"], "")]
            again = public_files.lines_of("own-export/own", asked, (None, []))
            self.assertEqual([x["grade"] for x in again], ["3", "3"])
            for lines in ([fetched, *again], [*again, fetched]):
                public_files.write(public_files.TABLE, lines)
                public_files.load.cache_clear()
                self.assertEqual([public_files.find(*x)["grade"] for x in asked], ["1", "1"])
            # a table with its header alone takes no order away without a word: it stops whoever asks
            write()
            public_files.load.cache_clear()
            self.assertRaises(public_files.Broken, board.order, "mac", SHORT, number("litert-lm", 200, "a"), number("llama.cpp", 100, "a"))
            # a line that does not say what its grade needs is no line
            for bad in (dict(grade=1, sha256=sha["a"]), dict(grade=2, sha256=sha["a"], command="x"), dict(grade=1, sha256="-", **hub), dict(grade=4), dict(grade=3, newer_reply="1.4")):
                write(line(**bad))
                public_files.load.cache_clear()
                self.assertRaises(public_files.Broken, public_files.load, public_files.TABLE)

    def test_the_gap_of_an_order_comes_from_one_table(self):
        """ORDER_LINES: how far the launches of two sides have to lie apart, by how many a side has. Switched off, the table is not even read."""
        head = "platform device device_id processor task metric state launches_a_side gap_pct".split()
        mac = lambda *v: ("mac", "Mac", "FIXTURE-MAC", "GPU", *v)  # noqa: E731
        table = [mac(NATIVE, "decode_tps", "after a full pass", n, gap) for n, gap in ((1, "20.0"), (2, "12.0"), (3, "7.0"), (4, "5.0"))]
        table += [mac(NATIVE, "decode_tps", "any", 3, "99.0"), mac(NATIVE, "prefill_tps", "any", 3, "30.0"), mac(NATIVE, "prefill_tps", "any", 2, "no order"),
                  mac("any", "decode_tps", "any", 3, "11.0"), mac("any", "ttft_ms", "any", 3, "6.0"),
                  ("any", "any phone", "", "GPU", NATIVE, "decode_tps", "any", 3, "9.0"), ("any", "any computer", "", "GPU", NATIVE, "decode_tps", "any", 3, "13.0"),
                  ("linux", "Linux", "", "GPU", NATIVE, "decode_tps", "any", 3, "8.0")]
        arms = lambda plat: ("mlx-swift", "llama.cpp") if plat in ("mac", "ios") else ("litert-lm-gpu", "llama.cpp-gpu")  # noqa: E731

        def number(plat, arm, launches, metric="decode_tps", **extra):
            """(arm, arm_row result) of launches, each with a value or with its three counted passes; on the Mac and the iPhone a cold pass before them."""
            rows = [row(plat, arm, NATIVE, n == 0, timestamp=f"2026-12-23T{launch:02d}:{n if plat in ('mac', 'ios') else 0:02d}:00Z", **{**FOUR, metric: str(([v[0], *v] if isinstance(v, list) else [v] * 4)[n]), **extra})
                    for launch, v in enumerate(launches) for n in range(4)]
            return arm, board.arm_row(rows)

        def pair(ours, theirs, plat="mac", other=(), **extra):
            return number(plat, arms(plat)[0], ours, **extra), number(plat, arms(plat)[1], theirs, **{**extra, **dict(other)})
        even = lambda gap, n, m=None: ([100 + gap] * n, [100] * (m or n))  # noqa: E731
        with tempfile.TemporaryDirectory(prefix="order-lines-") as tmp:
            path = pathlib.Path(tmp, "order-lines.tsv")
            with patch.object(board, "ORDER_LINES_TSV", str(path)):
                self.assertFalse(board.ORDER_LINES)
                self.assertEqual(board.order("mac", NATIVE, *pair(*even(6, 3))), (0, board.SAME_BITS))       # no such file yet, and nobody asks for it
                path.write_text("\n".join("\t".join(map(str, r)) for r in [head, *table]) + "\n")
                with patch.object(board, "ORDER_LINES", True):
                    # the launches of the side that has fewer decide; more than four are four
                    cases = [(even(*v), want) for *v, want in ((19, 1, None), (21, 1, 0), (11, 2, None), (13, 2, 0), (6, 3, None), (8, 3, 0), (6, 4, 0), (6, 6, 0), (4, 6, None), (13, 4, 1, None), (13, 4, 2, 0))]
                    # not the medians, the ends that face each other: 110 against 104 is 5.8 %, 112 against 104 is 7.7 %
                    cases += [(([110, 120, 121], [100, 101, 104]), None), (([112, 120, 121], [100, 101, 104]), 0)]
                    # the ends of a single launch are its counted passes; of two launches each is its middle pass
                    cases += [(([[122, 126, 130]], [[90, 100, 103]]), None), (([[125, 126, 130]], [[90, 100, 103]]), 0), (([[100, 113, 130]] * 2, [[90, 100, 115]] * 2), 0)]
                    for (ours, theirs), want in cases:
                        one, two = pair(ours, theirs)
                        for x, y, turn in ((one, two, False), (two, one, True)):
                            got = board.order("mac", NATIVE, x, y)
                            self.assertEqual(got and got[0], want if want is None or not turn else 1 - want, (ours, theirs, turn))
                    self.assertEqual(board.not_ranked("mac", NATIVE, *pair(*even(13, 4, 1))),
                                     ["measured with 1 launch on one side, and the slowest launch of the faster side is not more than 20 % ahead of the fastest of the other"])
                    self.assertEqual(board.not_ranked("mac", NATIVE, *pair(*even(13, 2))), [])
                    # a state of its own before "any"; a number that a listed task lacks; a task that is not listed; a device that is not
                    gap = lambda plat, task, metric, n=3: board._gap(plat, task, *pair(*even(5, n), plat), metric)  # noqa: E731
                    self.assertEqual([gap("mac", NATIVE, m) for m in ("decode_tps", "prefill_tps", "ttft_ms")], [7, 30, math.inf])
                    self.assertEqual([gap("mac", LONG, m) for m in ("decode_tps", "prefill_tps", "ttft_ms")], [11, math.inf, 6])
                    self.assertEqual([gap(p, NATIVE, "decode_tps") for p in ("ios", "android", "windows", "linux")], [9, 9, 13, 8])
                    self.assertEqual(gap("mac", NATIVE, "prefill_tps", 2), math.inf)
                    self.assertIn("with 2 launches on one side no lead is enough here: two runs of one program lie too far apart, or nobody knows how far",
                                  board.not_ranked("mac", NATIVE, *pair(*even(50, 2), metric="prefill_tps"), "prefill_tps"))
                    # where the table keeps small models and large ones apart, the class of each side decides; "not known": all as without the table, its launches too
                    sizes = ("Qwen3-0.6B-4bit", "gemma-4-E2B-it", "LFM2-700M", "LFM2.5-350M-Q4_K_M", "core-ai/qwen3-1.7b-gpu"), ("Qwen3-4B-4bit", "gemma-4-E4B-it", "Qwen3.5-9B-MLX-8bit", "Qwen3.5-35B-A3B", "moonshine-tiny", "a-4bit-model")
                    self.assertEqual([{board._size_class(m) for m in names} for names in sizes], [{"below 4B"}, {"4B class"}])
                    split = [("ios", "iPhone", "FIXTURE-IOS", "GPU", NATIVE, "decode_tps", "any", n, gap, models) for n, gap, models in ((3, "7.0", "below 4B"), (3, "not known", "4B class"), (1, "no order", "below 4B"), (1, "not known", "4B class"))]
                    path.write_text("\n".join("\t".join(map(str, r)) for r in [(*head, "models"), *table, *split]) + "\n")
                    board._order_lines.cache_clear()
                    self.addCleanup(board._order_lines.cache_clear)
                    for model, launches, gap, leads in (("org/M-2B", 3, 7, None), ("org/M-4B", 3, None, 0), ("org/M-2B", 1, math.inf, None), ("org/M-4B", 1, None, 0)):
                        two = pair(*even(6, launches), "ios", model_id=model)
                        with patch.object(board, "_own_files", lambda *x: ""):
                            self.assertEqual((board._gap("ios", NATIVE, *two, "decode_tps"), (board.order("ios", NATIVE, *two) or [None])[0]), (gap, leads), (model, launches))
                            with patch.object(board, "ORDER_LINES", False):
                                self.assertEqual((board.order("ios", NATIVE, *two) or [None])[0], 0)
                    # two sessions are not in the table: all as without it
                    apart = pair(*even(8, 3), other={"campaign": "another"})
                    on = board.order("mac", NATIVE, *apart), board.not_ranked("mac", NATIVE, *apart)
                    with patch.object(board, "ORDER_LINES", False):
                        self.assertEqual((board.order("mac", NATIVE, *apart), board.not_ranked("mac", NATIVE, *apart)), on)
                    self.assertIsNone(on[0])

    def test_the_same_question_with_more_around_it(self):
        """A model file or a runtime may wrap the same question in more text, 21 tokens in one and 63 in another. The side with the longer prompt
        may lead as ever; the side with the shorter one only beyond what the difference can do at most."""
        def leads(task, metric, short, long, plat="mac", counts=(21, 63), **other):
            """Which side has the order (0 = the shorter prompt), and whether the reason names the two lengths; the same with the sides turned round."""
            gen = "128" if task == SHORT else "256"
            one, two = (cell(plat, arm, [v * .999, v, v * 1.001], task, metric=metric, prompt_tokens=str(n), gen_tokens=gen,
                             harness_stamp="2026-07-30-protocol-r4", **({"prompt_version": w} if w else {}))
                        for arm, v, n, w in ((other.get("short_arm", "mlx-swift"), short, counts[0], ""), ("llama.cpp", long, counts[1], other.get("wording", ""))))
            got, back = board.order(plat, task, one, two, metric), board.order(plat, task, two, one, metric)
            self.assertEqual(got and got[0], back and 1 - back[0])
            # an order says that the two prompts were not of one length
            said = [w for w in board.order_notes(plat, task, one, two, metric) if "prompt tokens and" in w]
            self.assertEqual(len(said), int(bool(got) and "" not in counts and board.prompts_unlike(*counts)), (got, counts, said))
            self.assertTrue(all(f"{n:,}" in w for w in said for n in counts), said)
            return got and got[0], any("prompt of 21 tokens" in w or f"prompt of {counts[0]} tokens" in w for w in board.not_ranked(plat, task, one, two, metric))
        # 1. the first token: later by at most the ratio of the lengths, here 3; of 30 and 34 tokens it is 2, for they may be one step of 32 and two
        for short, long, want in ((100, 235, (0, False)), (100, 220, (None, True)), (100, 120, (None, True)), (100, 85, (1, False))):
            self.assertEqual(leads(SHORT, "ttft_ms", short, long, counts=(30, 34)), want, (short, long))
        # LiteRT-LM's files have prompt graphs of several lengths: the shorter prompt never leads there, the longer one does
        for short, long, want in ((100, 9000, (None, True)), (9000, 100, (1, False))):
            for arm in ("litert-lm", "core-ai"):
                self.assertEqual(leads(SHORT, "ttft_ms", short, long, short_arm=arm), want, (arm, short, long))
        # what one runtime and file was seen to do between two lengths: ONNX Runtime on a CPU keeps no bound, whichever number it is
        for arm, metric, want in (("onnxruntime-genai-cpu", "ttft_ms", (math.inf, 1)), ("onnxruntime-genai-cpu", "prefill_tps", (math.inf, 3)), ("onnxruntime-genai-webgpu", "ttft_ms", (3.27, 1)),
                                  ("llama.cpp-cpu", "ttft_ms", (3.27, 1)), ("llama.cpp-cpu", "prefill_tps", (1.09, 3))):
            for side, other, effect in ((21, 63, want), (63, 21, (1, 1)), (63, 64, (1, 1))):
                got = board._text_effect("mac", (arm, {"prompt_tokens": side}), ("mlx-swift", {"prompt_tokens": other}), metric)
                self.assertEqual([round(v, 6) for v in got], [round(v, 6) for v in effect], (arm, metric, side, other))
        for short, long, want in ((100, 350, (0, False)), (100, 330, (None, True)), (100, 200, (None, True)), (100, 85, (1, False)), (100, 98, (None, True))):
            self.assertEqual(leads(SHORT, "ttft_ms", short, long), want, (short, long))
        # 2. the speed of the prompt: higher by at most the ratio, here 1.25 (one launch a side takes 10 % on this text); the shorter prompt that is ahead stays ahead
        for short, long, want in ((1000, 1400, (1, False)), (1000, 1280, (None, True)), (1000, 1200, (None, True)), (1200, 1000, (0, False)), (1150, 1000, (None, True))):
            self.assertEqual(leads(LONG, "prefill_tps", short, long, counts=(320, 400)), want, (short, long))
        # 3. the reply: slower by REPLY_LOSS for every 100 tokens more, on the Mac's GPU 1.1 % for 42
        for short, long, want in ((108, 100, (0, False)), (105.8, 100, (None, True)), (100, 105.8, (1, False)), (100, 102, (None, False))):
            self.assertEqual(leads(SHORT, "decode_tps", short, long), want, (short, long))
        # a place without a figure: the shorter prompt never leads, the longer one does
        with patch.dict(board.REPLY_LOSS, clear=True):
            self.assertEqual([leads(SHORT, "decode_tps", *v) for v in ((300, 100), (100, 108))], [(None, True), (1, False)])
        # two versions of one text, 17 tokens apart, are one text: 1.3 % on the prompt, .5 % on the reply, one step more on the first token
        for metric, short, long, want in (("ttft_ms", 1000, 2330, 0), ("ttft_ms", 1000, 2200, None), ("ttft_ms", 1060, 1000, 1), ("decode_tps", 107, 100, 0), ("decode_tps", 105.3, 100, None),
                                          ("prefill_tps", 1000, 1130, 1), ("prefill_tps", 1000, 1110, None), ("prefill_tps", 1200, 1000, 0)):
            self.assertEqual(leads(LONG, metric, short, long, counts=(1338, 1355), wording="noref-2026-10-19")[0], want, (metric, short, long))
        # 4. two texts, or a length that is not on record: no order, whoever leads
        for metric, values in (("ttft_ms", (100, 900)), ("ttft_ms", (900, 100)), ("decode_tps", (300, 100)), ("decode_tps", (100, 300))):
            self.assertIsNone(leads(LONG, metric, *values, counts=(1338, 1355), wording="another text")[0], (metric, values))
            self.assertIsNone(leads(LONG, metric, *values, counts=(1338, ""), wording="noref-2026-10-19")[0], (metric, values))
            self.assertEqual(leads(LONG, metric, *values, counts=(1300, 1300 + board.FRAME_TOKENS)), (None, True), (metric, values))
            self.assertIsNone(leads(SHORT, metric, *values, counts=(21, ""))[0], (metric, values))
            self.assertIsNotNone(leads(LONG, metric, *values, counts=(1300, 1300))[0], (metric, values))

    def test_a_forced_first_token_of_litert_lm_is_no_time_by_the_apps_clock(self):
        # the engine makes it from the prompt's time and a mean reply step; the other side's is the first token as the app saw it
        app = {"harness_stamp": "2026-07-30-protocol-r4"}
        for plat in ("mac", "ios"):
            pair = [cell(plat, arm, v, NATIVE, metric="ttft_ms", **app, **more) for arm, v, more in (
                ("litert-lm", (300, 301, 302), {"first_step_ms": "", "prefill_tps": "3600"}), ("llama.cpp", (290, 291, 292), {}))]
            self.assertIsNone(board.order(plat, NATIVE, *pair, "ttft_ms"), plat)
            self.assertTrue(board.not_ranked(plat, NATIVE, *pair, "ttft_ms"), plat)

    def test_a_reply_whose_two_clocks_disagree_is_in_no_order(self):
        why = "the two clocks of one side's reply disagree: its engine's speed and its tokens by the wall clock are more than 10 % apart"
        for wall, want in (("100", False), ("92", False), ("", False), ("90", True), ("47", True), ("212", True)):
            pair = cell("mac", "mlx-swift", (40, 41, 42), LONG), cell("mac", "litert-lm", (100, 100, 100), LONG, decode_tps_wall=wall)
            self.assertEqual(why in board.not_ranked("mac", LONG, *pair), want, wall)
            self.assertEqual(board.order("mac", LONG, *pair) is None, want, wall)
            self.assertFalse(why in board.not_ranked("mac", LONG, *pair, "prefill_tps"))

    @patch.object(board, "_pin", lambda platform, runtime: "v0.22.0")
    def test_which_of_two_sets_of_one_release_gives_the_number(self):
        """By three grades (the planned launches, three answers, fewer), whenever it ran; of one grade in one round the one in turns, then the newer."""
        def runs(plat, arm, name, hour, launches, release="v0.21.0", passes=1, task=LONG, **more):
            return [dict(row(plat, arm, task, i == 0, 20 + i / 10, i, **more), campaign=name, engine_version=release, timestamp=f"2026-12-{20 + hour // 24}T{hour % 24:02}:{10 * n:02}:00Z")
                    for n in range(launches) for i in range(passes)]
        phone, mac = functools.partial(runs, "android", "litert-lm-cpu"), functools.partial(runs, "mac", "litert-lm", passes=4)
        chat = {"task": SHORT}
        capped = {**chat, "cpu_capped": "true", "cpu_cap_drop_pct": "40", "cpu_cap_start_drop_pct": "40"}       # a clock that was low when all three launches began: held out, and yet a cut night of one does not hide them
        failed = [dict(r, text_check="FAIL:empty") for r in phone("k", 60, 1)]
        self.assertTrue(board.text_fail_flags(failed[0]))
        for sets, turned, want in (
                ([phone("a", 1, 3), phone("k", 5, 2)], "", "a"), ([phone("a", 1, 3), phone("k", 90, 1)], "k", "a"), ([phone("a", 1, 3), phone("k", 5, 3)], "", "k"), ([phone("a", 1, 6), phone("k", 5, 3)], "", "k"),
                ([phone("a", 1, 3), phone("k", 5, 2) + failed], "", "k"), ([phone("a", 1, 3), phone("k", 5, 2) + failed], "a", "a"), ([phone("a", 1, 3), phone("k", 5, 2, harness_stamp="another way")], "a", "k"), ([phone("a", 1, 3), phone("k", 5, 2, release="v0.22.0")], "a", "k"),
                ([phone("a", 1, 2), phone("k", 5, 2)], "", "k"), ([phone("a", 1, 2), phone("k", 5, 2)], "a", "a"), ([phone("a", 1, 3), phone("k", 5, 3)], "a", "a"), ([phone("a", 1, 3), phone("k", 5, 3)], "ak", "k"),
                ([phone("a", 1, 3), phone("k", 37, 3)], "a", "a"), ([phone("a", 1, 3), phone("k", 38, 3)], "a", "k"), ([mac("a", 1, 2), mac("k", 5, 1)], "", "a"), ([mac("a", 1, 2), mac("k", 90, 1)], "", "a"),
                ([mac("a", 1, 1), mac("k", 5, 1)], "", "k"), ([mac("a", 1, 1), mac("k", 5, 1)], "a", "a"), ([mac("a", 1, 2), mac("k", 5, 2)], "a", "a"), ([mac("a", 1, 2), mac("k", 5, 1, context_tokens="4096")], "a", "k"),
                ([mac("a", 1, 1), mac("k", 90, 1, passes=3)], "", "a"), ([mac("a", 1, 1), mac("k", 90, 1)], "a", "k"), ([mac("a", 1, 2), mac("k", 5, 1) + mac("k", 6, 1, passes=2)], "", "a"),
                ([phone("a", 1, 3, **capped), phone("k", 30, 1, **chat)], "", "a"), ([phone("a", 1, 3, **capped), phone("k", 30, 2, **chat)], "", "k"),
                ([phone("a", 1, 3, **capped), phone("k", 30, 1, **capped)], "", "a"), ([phone("a", 1, 3, **chat), phone("b", 20, 3, **capped), phone("k", 30, 1, **chat)], "", "a")):
            with patch.object(board, "_ran_in_turns", lambda s: s[0]["campaign"] in turned):
                self.assertEqual({r["campaign"] for r in board.latest_session([r for s in sets for r in s])[0]}, {want}, [(s[0]["platform"], len(s), s[0]["timestamp"], turned) for s in sets])
        mine, turns = mac("a", 1, 2), {"2026-12-20T01:05:00Z", "2026-12-20T01:08:00Z"}
        for beside, want in (({"mlx-swift": turns}, True), ({"mlx-swift": {"2026-12-20T01:20:00Z", "2026-12-20T01:30:00Z"}}, False), ({"litert-lm": turns, "litert-lm-cpu": turns}, False), ({}, False)):
            key = "a", mine[0]["device"], LONG, board.logical_model(mine[0]["model_id"]).split(" (")[0]
            with patch.object(board, "_launches_of_sets", lambda: {key: {(arm, ""): times for arm, times in beside.items()}}):
                self.assertEqual(board._ran_in_turns(mine), want, beside)
        # a launch in front, as one that builds a cache, then the turns: package, rival, rival, package
        rival = [dict(r, runtime="llama.cpp", timestamp=t) for r, t in zip(mac("a", 1, 2)[::4], ("2026-12-20T01:10:00Z", "2026-12-20T01:15:00Z"))]
        for times, want in ((("01:01", "01:05", "01:22"), True), (("01:05", "01:22"), True), (("01:01", "01:03", "01:05"), False), (("01:05", "01:22", "01:30"), True)):
            with patch.object(board, "_launches_of_sets", lambda: {key: {("litert-lm", "on"): {f"2026-12-20T{t}:00Z" for t in times}}}):
                self.assertEqual(board._ran_in_turns(rival), want, times)

    def test_a_phones_row_of_a_repository_of_several_models_runs_in_turns_with_its_own_model(self):
        """The record names the repository alone, so the file says which model it is."""
        ours = [row("android", "litert-lm-gpu", NATIVE, True, minute=t, model_id="litert-community/Qwen3-1.7B") for t in (1, 10)]
        theirs = [row("android", "llama.cpp-gpu", NATIVE, True, minute=t, **PURE) for t in (4, 7)]
        for rival, want in ((theirs, True), ([dict(r, model_file="Qwen3-4B-Q4_0-pure.gguf") for r in theirs], False)):
            board._launches_of_sets.cache_clear()
            self.addCleanup(board._launches_of_sets.cache_clear)
            with patch.object(board, "load", return_value=ours + rival):
                self.assertEqual(board._ran_in_turns(ours), want, rival[0]["model_file"])

    def test_attention_programs_take_their_own_turns(self):
        mine = [row("android", "litert-lm-gpu", NATIVE, True, minute=t, **FOUR) for t in (1, 3, 6, 8)]
        other = [row("android", "llama.cpp-gpu", NATIVE, True, minute=t, **Q4_0) for t in (2, 4, 5, 7)]
        self.addCleanup(board._launches_of_sets.cache_clear)
        for stamp in ("", "+onchip-attention"):
            board._launches_of_sets.cache_clear()
            for r in other[2:]:
                r["harness_stamp"] = "cli" + stamp
            with patch.object(board, "load", return_value=mine + other):
                self.assertEqual(board._ran_in_turns(mine), not stamp)

    def test_two_windows_programs_do_not_take_turns_as_one(self):
        def runs(arm, times, stamp):
            return [row("windows", arm, NATIVE, True, minute=t, model_id="org/Qwen3-0.6B", harness_stamp=stamp) for t in times]

        mine = runs("llama.cpp", (1, 4), "cli")
        ours = runs("litert-lm-cpu", (2,), "cli")
        package = runs("litert-lm-cpu", (3,), "cli+package")
        again = [dict(ours[0], timestamp=mine[-1]["timestamp"], made_again="again")]
        board._launches_of_sets.cache_clear()
        self.addCleanup(board._launches_of_sets.cache_clear)
        with patch.object(board, "load", return_value=mine + ours + package + again):
            self.assertFalse(board._ran_in_turns(mine))
            self.assertEqual(len(next(iter(board._launches_of_sets().values()))), 3)

        board._launches_of_sets.cache_clear()
        with patch.object(board, "load", return_value=mine + ours + runs("litert-lm-cpu", (2, 3), "cli+package")):
            self.assertTrue(board._ran_in_turns(mine))

    def test_two_releases_of_one_runtime_do_not_take_turns_as_one(self):
        mine = [row("android", "litert-lm-cpu", NATIVE, True, minute=t, **FOUR) for t in (1, 10)]
        self.addCleanup(board._launches_of_sets.cache_clear)
        for release, want in (("b2", False), ("b1", True)):
            other = [row("android", "llama.cpp", NATIVE, True, minute=t, engine_version=v, **PURE)
                     for t, v in ((4, "b1"), (5, release))]
            board._launches_of_sets.cache_clear()
            with patch.object(board, "load", return_value=mine + other):
                self.assertEqual(board._ran_in_turns(mine), want)

    def test_two_files_of_one_runtime_do_not_take_turns_as_one(self):
        def runs(arm, times, file):
            return [row("mac", arm, NATIVE, True, minute=t, model_id="org/Qwen3-0.6B", model_file=file) for t in times]

        mine = runs("litert-lm", (1, 4), "a.litertlm")
        self.addCleanup(board._launches_of_sets.cache_clear)
        for beside, want in ((runs("llama.cpp", (2,), "q4_0.gguf") + runs("llama.cpp", (3,), "q4_k_m.gguf"), False), (runs("llama.cpp", (2, 3), "q4_0.gguf"), True)):
            board._launches_of_sets.cache_clear()
            with patch.object(board, "load", return_value=mine + beside):
                self.assertEqual(board._ran_in_turns(mine), want)

    @patch.object(board, "_pin", lambda platform, runtime: "v0.22.0")
    def test_a_later_part_of_the_week_leaves_the_row_to_the_launches_in_turns(self):
        """A Mac's week: Qwen3 4B, two launches in turns with llama.cpp and MLX on its first day, one more launch of the same release in another folder days later. The row and its orders stay
        those of the first day; a newer release takes the row with one launch."""
        def part(name, day, launches, arm="litert-lm", release="v0.21.0", first=0, speed=110.0):
            return [dict(row("mac", arm, LONG, i == 0, speed + n + i / 10, model_id="litert-community/Qwen3-4B" if arm == "litert-lm" else "org/Qwen3-4B", model_file="qwen3_4b_mixed_int4.litertlm" if arm == "litert-lm" else "q.gguf"),
                         campaign=name, engine_version=release, timestamp=f"2026-12-{day}T01:{first + 10 * n:02}:0{i}Z") for n in range(launches) for i in range(4)]
        week = part("first day", 28, 2) + part("first day", 28, 2, "llama.cpp", "b13368", 5, 90.0)
        ours, theirs = ([r for r in week if r["runtime"] == arm] for arm in ("litert-lm", "llama.cpp"))
        for later in (part("part k", 29, 1), part("part k", 31, 1)):
            a = board.arm_row(ours + later)
            self.assertEqual((a["campaign"], a["warm_n"], a["warm"]), ("first day", 6, board.arm_row(ours)["warm"]))
            self.assertEqual(*(board.order("mac", LONG, ("litert-lm", x), ("llama.cpp", board.arm_row(theirs))) for x in (a, board.arm_row(ours))))
        self.assertEqual(board.arm_row(ours + part("part k", 29, 1, release="v0.22.0"))["campaign"], "part k")

    def test_of_two_equal_sets_of_one_morning_the_one_in_turns_stands(self):
        """Two synthetic sessions. Only the first ran in turns with llama.cpp, so it supplies the number."""
        def part(name, times, speeds):
            return [dict(row("android", "litert-lm-cpu", SHORT, True, v, device="Test phone (DDP lab-35)", model_id="litert-community/Qwen3-0.6B"), campaign=name, engine_version="v0.19.0", timestamp=f"2026-11-04T{t}:00Z")
                    for t, v in zip(times, speeds)]
        first, second = part("file-ab", ("01:03", "01:18"), (10, 12)), part("engine-ab", ("02:08", "02:11"), (8, 10))
        beside = {(name, first[0]["device"], SHORT, board.logical_model("litert-community/Qwen3-0.6B").split(" (")[0]): {("llama.cpp", ""): {f"2026-11-04T{t}:00Z" for t in times}}
                  for name, times in (("file-ab", ("00:58", "01:23")), ("engine-ab", ("01:57",)))}
        for sets, want in ((beside, ("file-ab", 11)), ({}, ("engine-ab", 9))):
            with patch.object(board, "_launches_of_sets", lambda: sets):
                a = board.arm_row(first + second)
            self.assertEqual((a["campaign"], round(a["cold_median"], 3)), want)

    @patch.object(board, "_pin", lambda platform, runtime: "v0.22.0")
    def test_a_set_that_waited_until_the_phone_was_cool_never_takes_a_row(self):
        """Galaxy S26, CPU, LFM3 1.7B, 23 December 2026: three launches that waited for 28.5 °C read 40.3, three of the same day that did not read 36.5, and those give the number,
        with fewer launches too. Without them the cooled ones stand, and say so. The next release shows its own number whatever it did."""
        def part(name, hour, speeds, version="v0.21.0", **more):
            return [dict(row("android", "litert-lm-cpu", NATIVE, True, v, device="SM-S942Q", model_id="litert-community/LFM3-1.7B-LiteRT"), campaign=name, engine_version=version,
                         timestamp=f"2026-12-23T{hour:02d}:{n * 5:02d}:00Z", **more) for n, v in enumerate(speeds)]
        cool = {"run_flags": "left-to-cool"}
        waited, usual = part("cool", 9, (40.1, 40.3, 40.6), **cool), part("gpu", 3, (36.4, 36.5, 36.9))
        words = "the phone was left to cool before the start"
        for rows, want, said in ((waited + usual, 36.5, False), (waited + usual[:1], 36.4, False), (waited + part("gpu", 12, (36.4, 36.5, 36.9)), 36.5, False),
                                 (waited, 40.3, True), (waited + [dict(r, run_flags="engine-exit-1") for r in usual], 40.3, True), (waited + part("older", 3, (36.4, 36.5, 36.9), "v0.20.0"), 40.3, True),
                                 (part("newer", 9, (50, 50.1, 50.2), "v0.22.0", **cool) + usual, 50.1, True)):
            with patch.object(board, "_launches_of_sets", dict):
                a = board.arm_row(rows)
            self.assertEqual((a["cold_median"], a["cooled"]), (want, said))
            self.assertEqual(words in board.beside_mark("android", "litert-lm-cpu", a), said)
            self.assertEqual("The phone was left to cool before the start." in board.row_notes("android", NATIVE, ("litert-lm-cpu", a)), said)
        self.assertIn(words, board.MARK_LEGEND)
        self.assertIn("its launches waited until the phone was cool", board.arm_row(waited + usual)["newer_set"])

    def test_a_set_of_which_every_launch_built_the_caches_keeps_its_number_and_is_held_against_nothing(self):
        """Synthetic GPU launches of LiteRT-LM: each launch compiled the GPU's programs before it read its prompt. The point of a history has the number with these words, no step goes to it or from it, and it
        never takes the place of a set with a launch that counts. arm_row by itself leaves such launches out."""
        def night(day, speeds, built=0, arm="litert-lm-gpu", version="v0.18.0", **more):
            return [dict(row("android", arm, SHORT, True, v, n, device="Test phone", mem_peak_mb="900", mem_resident_peak_mb="900", mem_resident_median_mb="800", **{**FOUR, **more}), campaign=f"results/raw/{day}", engine_version=version,
                         timestamp=f"2026-12-{day}T01:{n:02d}:00Z", first_ever=str(n < built)) for n, v in enumerate(speeds)]
        compiled = "every launch compiled its GPU programs first"
        self.assertEqual([board.cache_words(*x) for x in (("android", "litert-lm-gpu"), ("android", "llama.cpp-gpu"), ("android", "litert-lm-cpu"), ("mac", "litert-lm"), ("android", "llama.cpp-npu"))],
                         [compiled, compiled, "every launch prepared the model's weights first", "every launch prepared the model's weights first", "every launch built the engine's file cache first"])
        for speeds, built, flags, want, marked in (((8, 8.1, 8.2), 3, {}, 8.1, True), ((8, 8.1, 8.2), 1, {}, 8.15, False), ((8, 8.1, 8.2), 0, {}, 8.1, False), ((8, 8.1, 8.2), 2, {}, 8.2, False),
                                                   ((8, 8.1, 8.2), 3, {"text_check": "FAIL:empty"}, None, False)):
            rows = night(20, speeds, built, **flags)
            a = board.history_row(rows)
            self.assertEqual((a["cold_median"] and round(a["cold_median"], 2), bool(a.get("cache_launches")), a["cold_n"]), (want, marked, 0 if want is None else 3 if marked else 3 - built), (built, flags))
            self.assertEqual((a["mem_peak"], a["mem_apart"]) if marked else (), (900, board.CACHE_BUILT) if marked else ())
            self.assertEqual(board.arm_row(rows)["cold_median"], None if marked else a["cold_median"])
        # one launch failed and the others built the caches: the point says that a launch failed
        self.assertIsNone(board.history_row(night(20, (8, 8.1), 2) + [dict(r, timestamp="2026-12-20T02:00:00Z", text_check="FAIL:empty") for r in night(20, (8,))])["cold_median"])
        # the row of a table: one launch that counts goes before three that built the caches, also an older one; another release or file has a number of its own
        old, new = night(10, (9,)), night(20, (8, 8.1, 8.2), 3)
        for rows, day in ((old + new, "10"), (new, "20"), (night(10, (9,), version="v0.16.0") + new, "20"), (night(10, (9,), model_file="other.litertlm") + new, "20"), (night(10, (9, 9.1), 2) + new, "20")):
            a = board.cell_row(rows)
            self.assertEqual((a["campaign"][-2:], bool(a.get("cache_launches"))), (day, day == "20"))
        self.assertTrue(board.cell_row(old + new)["newer_set"].endswith("does not give this number: " + compiled))
        # no order in any table, and no step in the weekly watch
        pair = [(arm, board.history_row(night(20, speeds, built, arm=arm))) for arm, speeds, built in (("litert-lm-gpu", (8, 8.1, 8.2), 3), ("llama.cpp-gpu", (40, 41, 42), 0))]
        self.assertIsNone(board.order("android", SHORT, *pair))
        self.assertTrue(any("also built the engine's file cache" in w for w in board.not_ranked("android", SHORT, *pair)))
        import regression_watch
        rows = [r for day, speed, built, version in ((1, 20, 0, "v0.16.0"), (8, 10, 3, "v0.17.0"), (15, 15, 0, "v0.18.0"), (22, 5, 3, "v0.18.0"), (29, 14.9, 0, "v0.18.0")) for r in night(f"{day:02d}", (speed, speed + .01, speed + .02), built, version=version)]
        model = regression_watch.model_row(FOUR["model_id"])
        cfg = {"metric_keys": ["decode_tps", "prefill_tps", "mem_peak_mb"], "better": {"decode_tps": "higher", "prefill_tps": "higher", "mem_peak_mb": "lower"}, "models": [model], "tasks": [SHORT], "backend": {"android litert-lm-gpu": "GPU"}}
        cell_ = {"platform": "android", "arm": "litert-lm-gpu", "model_id": FOUR["model_id"], "file": "", "task": SHORT, "ctx": "", "ctx_on": {}, "exclude": "", "only": None, "exclude_on": {}, "source": "x", "line": ""}
        points = regression_watch.build_series([cell_], [{"device": "Test phone", "platform": "android", "keys": []}], rows, cfg)[0][0]["points"]
        self.assertEqual([(p["campaign"], round(p["decode_tps"]), p["n"], p["status"], p["cache_words"]) for p in points],
                         [("01", 20, 3, "measured", ""), ("08", 10, 3, "measured", compiled), ("15", 15, 3, "measured", ""), ("22", 5, 3, "measured", compiled), ("29", 15, 3, "measured", "")])
        self.assertEqual([p["vs_prev"]["decode_tps"] and p["vs_prev"]["decode_tps"]["prev_campaign"] for p in points], [None, None, "01", None, "15"])
        self.assertEqual({key for p in points if p["cache_words"] for key, vp in p["vs_prev"].items() if vp}, set())

    def test_the_replies_of_the_mac_and_the_iphones_are_read_by_one_clock(self):
        """llama.cpp and MLX divide all tokens by one step less, LiteRT-LM counts the step of the first token: every table and order there reads reply_tps, once. A phone's or a PC's row,
        a row without that column and llama.cpp's older builds, whose reply clock starts before the first token, keep the engine's number."""
        def launch(platform, arm, tps, reply, wall="", **more):
            return [dict(row(platform, arm, NATIVE, n == 0, tps + n, device={"mac": "Mac16,9", "ios": "iPhone19,2"}.get(platform, "Pixel 8a"), reply_tps=str(reply + n) if reply else "",
                             decode_tps_wall=str(wall), **{**FOUR, **more}), timestamp=f"2026-12-20T01:0{n}:00Z") for n in range(4)]
        for platform, arm, tps, reply, wall, want in (("mac", "llama.cpp", 200, 190, 190, 192), ("ios", "mlx-swift", 200, 190, "", 192), ("mac", "mlx-lm", 200, 190, "", 192), ("mac", "litert-lm", 180, 190, 190, 192),
                                                      ("mac", "llama.cpp", 200, 190, 220, 202), ("mac", "litert-lm", 180, 190, 220, 192), ("mac", "llama.cpp", 200, None, "", 202), ("windows", "llama.cpp", 200, 190, "", 202)):
            rows = launch(platform, arm, tps, reply, wall)
            for given in (rows, [prompt_clock.one_clock(r) for r in rows], [prompt_clock.one_clock(prompt_clock.one_clock(r)) for r in rows]):
                a = board.arm_row(given)
                self.assertEqual((a["warm"], a["ranges"]["decode_tps"][:2]), (want, [want - 1, want + 1]), (platform, arm, wall))
            self.assertEqual({r["decode_tps"] for r in rows}, {str(tps + n) for n in range(4)})       # the rows themselves stay as they were read
        one = prompt_clock.one_clock(launch("mac", "llama.cpp", 200, 190)[0])
        self.assertEqual((one["decode_tps"], one[prompt_clock.ENGINE_REPLY]), ("190", "200"))
        self.assertEqual(board.arm_row(launch("android", "llama.cpp", 200, 190, pass_state=FULL, cpu_cap_start_drop_pct="0"))["cold_median"], 200)

    def test_a_list_whose_every_engine_waited_is_a_kind_of_its_own(self):
        """Its numbers take their rows and have an order with each other, and none with a number that did not wait. One engine, or one launch, without the wait and nothing of that holds."""
        def night(name, day, ours, its, waits=(True,) * 6):
            """Two engines in turns, three launches each: ours, its, its, ours, ours, its."""
            speeds = {"litert-lm-cpu": iter(ours), "llama.cpp": iter(its)}
            return [dict(row("android", arm, NATIVE, True, next(speeds[arm]), device="Test phone", pass_state=FULL, cpu_cap_start_drop_pct="0", **FOUR), campaign=name, timestamp=f"2026-12-{day}T01:{5 * n:02d}:00Z",
                         run_flags="left-to-cool" if waits[n] else "") for n, arm in enumerate(("litert-lm-cpu", "llama.cpp", "llama.cpp", "litert-lm-cpu", "litert-lm-cpu", "llama.cpp"))]

        def shown(rows):
            """(the folder of each engine's number, who is ahead, why nobody is) as the page has it."""
            with patch.object(board, "load", lambda name: rows), patch.object(board, "_launches_of_sets", dict):
                board._cooled_lists.cache_clear()
                pair = [(arm, board.arm_row([r for r in rows if r["runtime"] == arm])) for arm in ("litert-lm-cpu", "llama.cpp")]
            return [a["campaign"] for _, a in pair], (board.order("android", NATIVE, *pair) or [None])[0], [w for w in board.not_ranked("android", NATIVE, *pair) if "left to cool" in w], pair
        self.addCleanup(board._cooled_lists.cache_clear)
        usual, cool = night("usual", 23, (20, 20.1, 20.2), (30, 30.1, 30.2), (False,) * 6), ((22, 22.1, 22.2), (33, 33.1, 33.2))
        self.assertEqual(shown(usual)[:3], (["usual"] * 2, 1, []))
        folders, who, why, pair = shown(usual + night("all", 24, *cool))
        self.assertEqual((folders, who, why), (["all"] * 2, 1, []))
        self.assertTrue(all(board.COOLED_WORDS in board.beside_mark("android", *x) for x in pair))
        # one launch that did not wait, or one engine: the older number stays, on both sides or on the one that waited alone
        for waits in ((True,) * 5 + (False,), (False,) + (True,) * 5):
            self.assertEqual(shown(usual + night("part", 24, *cool, waits))[0], ["usual"] * 2, waits)
        self.assertEqual(shown(usual + night("one", 24, *cool, (True, False, False, True, True, False)))[0], ["usual", "one"])
        # a night of all engines, and one engine whose newer number did not wait: no order, whatever the lead is
        for speeds in ((60, 60.1, 60.2), (900, 901, 902)):
            alone = [r for r in night("later", 25, speeds, (1, 1, 1), (False,) * 6) if r["runtime"] == "litert-lm-cpu"]
            folders, who, why, pair = shown(night("all", 24, *cool) + alone)
            self.assertEqual((folders, who, why), (["later", "all"], None, [board.COOLED_ONE_SIDE]), speeds)
        # a usual night after it takes the rows back
        self.assertEqual(shown(night("all", 24, *cool) + night("usual", 25, (20, 20.1, 20.2), (30, 30.1, 30.2), (False,) * 6))[:3], (["usual"] * 2, 1, []))

    def test_a_set_without_a_pass_that_its_place_reads_never_stands(self):
        """An iPhone's number is one of later passes: the one launch after an install, of a newer version too, does not empty the cell, and the details name it."""
        def sitting(plat, arm, name, version, day, passes, launches=1, **more):
            return [dict(row(plat, arm, SHORT, i == 0, 38 + i / 10, i, **more), campaign=name, engine_version=version, timestamp=f"2026-12-{day}T01:{n:02}:00Z") for n in range(launches) for i in range(passes)]
        full, first = sitting("ios", "mlx-swift", "full", "60bd0d7880c8", 14, 4), sitting("ios", "mlx-swift", "install", "ca661dc6885f", 24, 1)
        words = "a newer set of runs, of 2026-12-24 with ca661dc6885f, does not give this number: it made first passes only, and this number is one of later passes"
        for rows in (full + first, first + full):
            a = board.arm_row(rows)
            self.assertEqual(({r["campaign"] for r in board.latest_session(rows)[0]}, a["warm"], a["newer_set"]), ({"full"}, board.arm_row(full)["warm"], words))
        self.assertEqual([{r["campaign"] for r in board.latest_session(rows)[0]} for rows in (first, full + sitting("ios", "mlx-swift", "new", "ca661dc6885f", 24, 2), full + [dict(r, text_check="FAIL:empty") for r in sitting(
            "ios", "mlx-swift", "failed", "ca661dc6885f", 24, 4)], sitting("android", "litert-lm-gpu", "old", "v0.19.0", 14, 1, 3) + sitting("android", "litert-lm-gpu", "new", "v0.21.0", 24, 1))], [{"install"}, {"new"}, {"failed"}, {"new"}])

    def test_a_set_in_which_the_clock_held_stands_before_one_in_which_it_fell(self):
        """On a phone's CPU: one launch with the clock's ceiling held goes before any number of launches of which one fell by more than 15 %; between two alike the launches decide."""
        def runs(name, day, falls, arm="litert-lm-cpu", device="Pixel 8a", start=0, **more):
            return [dict(row("android", arm, NATIVE, True, 10 + n, n, device=device, cpu_capped=str(fall > 0).lower(), cpu_cap_drop_pct=str(fall), cpu_cap_start_drop_pct=str(start), **{**FOUR, **more}),
                         campaign=name, timestamp=f"2026-10-{day}T01:{n:02}:00Z") for n, fall in enumerate(falls)]
        another = {"model_file": "another.litertlm"}
        for older, newer, want in (
                (runs("fell", 20, (35, 22, 34)), runs("held", 23, (0,)), "held"), (runs("held", 20, (0,)), runs("fell", 23, (35, 22, 34)), "held"), (runs("held", 20, (0, 0)), runs("fell", 23, (0, 0, 22)), "held"),
                (runs("two", 20, (0, 0)), runs("one", 23, (15,)), "two"), (runs("older", 20, (20, 20)), runs("newer", 23, (30, 30)), "newer"), (runs("other", 20, (0, 0), **another), runs("fell", 23, (30, 30)), "fell"),
                (runs("held", 20, (0, 0, 0), "litert-lm-gpu"), runs("gpu", 23, (30, 30, 30), "litert-lm-gpu"), "gpu"),
                (runs("held", 20, (0, 0), device="Pixel 8a (DDP akita-35)"), runs("low from the start", 23, (42, 42), device="Pixel 8a (DDP akita-35)", start=40), "low from the start")):
            for rows in (older + newer, newer + older):
                self.assertEqual({r["campaign"] for r in board.latest_session(rows, board.on_lab_phone(rows[0]))[0]}, {want}, (older[0]["campaign"], newer[0]["campaign"]))
        self.assertEqual(board.arm_row(runs("held", 20, (0,)) + runs("fell", 23, (35, 22, 34)))["newer_set"],
                         "a newer set of runs, of 2026-10-23, does not give this number: the clock's ceiling fell by more than 15 % during its launches")
        for arm in ("litert-lm-cpu", "litert-lm-cpu-ynnpack"):
            some = runs("fell", 20, (25, 26), arm) + runs("held", 23, (0, 0), arm)
            self.assertEqual(({r["campaign"] for r in board.latest_session(some)[0]}, board.arm_row(some)["cold_median"]),
                             ({"held"}, 10.5), arm)

    @patch.object(board, "_pin", lambda platform, runtime: "v0.22.0")
    def test_a_newer_set_that_ran_its_plan_keeps_the_row(self):
        """Two launches do not take the row from three, nor do three of which one built the engine's cache: that one counts for nothing. Three that failed do, and the row says so."""
        def sitting(name, day, launches, built=0, version="v0.21.0"):
            return [dict(row("android", "litert-lm-gpu", SHORT, True, 42 + n / 10, n), campaign=name, engine_version=version, timestamp=f"2026-12-{day}T01:{n:02}:00Z", first_ever=str(n < built)) for n in range(launches)]
        three, cut = sitting("three", 14, 3), "a newer set of runs, of 2026-12-24, does not give this number: "
        for newer, want, launches, words in ((sitting("k", 24, 3, 1), "three", 3, cut + "2 of its 3 passes count (it was the first run after an install)"), ([dict(r, text_check="FAIL:empty") for r in sitting("k", 24, 3)], "k", 0, ""), (sitting("k", 24, 2), "three", 3, cut + "it has fewer launches or passes"), (sitting("k", 24, 3, 3), "three", 3, cut + "every launch compiled its GPU programs first"),
                                             (sitting("k", 24, 3), "k", 3, ""), (sitting("k", 24, 1, 0, "v0.22.0"), "k", 1, "")):
            a = board.arm_row(three + newer)
            self.assertEqual(({r["campaign"] for r in board.latest_session(three + newer)[0]}, a["cold_n"], a["newer_set"]), ({want}, launches, words))
        # With only one counted launch the newer set gives way to the older pair.
        for arm, device, before, one in (("litert-lm-cpu", "SM-S942Q", (30.1, 29.9), 29.92), ("litert-lm-cpu-ynnpack", "Test phone", (10, 12), 14)):
            older, newer = ([dict(row("android", arm, NATIVE, True, v or 5, n, device=device), campaign=name, engine_version="v0.19.0", timestamp=f"2026-10-{day}T01:{n:02}:00Z", first_ever=str(v is None))
                             for n, v in enumerate(values)] for name, day, values in (("before", 20, (None, *before)), ("after", 23, (None, None, one))))
            a = board.arm_row(older + newer)
            self.assertEqual((a["campaign"], a["cold_n"], round(a["cold_median"], 2)), ("before", 2, round(sum(before) / 2, 2)), arm)

    def test_the_newest_release_stands_whatever_ran_last(self):
        def sitting(plat, arm, version, day, value):
            return [dict(r, campaign=f"{version}-{day}", engine_version=version, timestamp=f"2026-12-{day}T01:0{i}:00Z")
                    for i in range(3) for r in [row(plat, arm, SHORT, True, value + i, i)]]
        for plat, arm, old, new in (("android", "llama.cpp", "b9999", "b13368"), ("android", "llama.cpp-gpu", "b11469-snapdragon", "b13368-snapdragon"),
                                    ("windows", "llama.cpp-gpu", "b11721-win-vulkan-x64", "b13368-win-vulkan-x64"),
                                    ("windows", "llama.cpp-cuda", "b11721-win-cuda-13.4-x64", "b13368-win-cuda-13.3-x64"),
                                    ("android", "litert-lm-gpu", "v0.9.0", "v0.21.0")):
            for rows in (sitting(plat, arm, new, 21, 20) + sitting(plat, arm, old, 22, 40), sitting(plat, arm, old, 21, 40) + sitting(plat, arm, new, 22, 20)):
                self.assertEqual({r["engine_version"] for r in board.latest_session(rows)[0]}, {new})
            # a build under a label stays behind every release; two builds of one release go by time
            for label in ("main@1dadd00c", new + "-mine"):
                self.assertEqual({r["engine_version"] for r in board.latest_session(sitting(plat, arm, old, 21, 20) + sitting(plat, arm, label, 22, 40))[0]}, {old})
        self.assertEqual(board.latest_session(sitting("windows", "llama.cpp-cuda", "b13368-win-cuda-13.4-x64", 21, 20)
                                              + sitting("windows", "llama.cpp-cuda", "b13368-win-cuda-13.3-x64", 22, 20))[1], "2026-12-22")
        # names without a release number go by time, as before
        self.assertEqual(board.latest_session(sitting("mac", "mlx-swift", "f" * 40, 21, 20) + sitting("mac", "mlx-swift", "0" * 40, 22, 20))[1], "2026-12-22")

    def test_a_night_for_two_versions_gives_no_table_its_number(self):
        """A phone's night with two versions of one runtime has no other runtime in it. Its number of the old version is newer than the
        one of the weekly sitting, and an order on a phone's processor needs both sides from one set of runs."""
        week, night, first = (f"results/raw/2026-12-{day}-dashboard-v1-s26-{name}-android" for day, name in ((20, "t"), (22, "repeat"), (23, "repeat-first")))

        INT4, Q4 = FOUR["model_file"], "m-Q4_K_M.gguf"

        def runs(arm, values, campaign, minutes, version="v1", **extra):
            return [row("android", arm, NATIVE, False, v, timestamp=f"{campaign[12:22]}T01:{m:02d}:00Z", campaign=campaign, engine_version=version,
                        model_id=FOUR["model_id"], model_file=Q4 if arm == "llama.cpp" else INT4,
                        cpu_capped="true", cpu_cap_drop_pct="12", cpu_cap_start_drop_pct="0",
                        harness_stamp="cli+llama-bench-d1024", device="SM-S942Q", **extra) for v, m in zip(values, minutes)]
        other = "llama.cpp", board.arm_row(runs("llama.cpp", (20, 21), week, (5, 9)))
        weekly, again = runs("litert-lm-cpu", (40, 41), week, (0, 10)), runs("litert-lm-cpu", (50, 51, 52), night, (0, 10, 20))
        for rows in (weekly, weekly + again, weekly + again + runs("litert-lm-cpu", (60, 61, 62), first, (0, 10, 20))):
            ours = "litert-lm-cpu", board.arm_row(rows)
            self.assertEqual((ours[1]["campaign"], ours[1]["warm"]), (week, 40.5))
            self.assertEqual(board.unlike("android", NATIVE, ours, other), [])
        # where the weekly sitting has no number of this version and file, the night's one stands
        for name, rows in (("no other sitting", []), ("another version", runs("litert-lm-cpu", (40, 41), week, (0, 10), "v0")),
                           ("a check run", weekly[:1]), ("its runs ended badly", [dict(r, run_flags="WRONG_EXIT") for r in weekly])):
            self.assertEqual(board.arm_row(rows + again)["campaign"], night, name)
        # a computer's second morning runs the other runtime again too: its newest sitting stands
        pc = [[dict(r, platform="windows", campaign=c, timestamp=f"{c[:10]}T01:{i:02d}:00Z") for i, r in enumerate(again)]
              for c in ("2026-12-20-dashboard-v1-windows", "2026-12-22-dashboard-v1-repeat-windows")]
        self.assertEqual(board.latest_session(pc[0] + pc[1])[1], "2026-12-22")

    def test_three_passes_of_one_launch_are_not_three_launches(self):
        # the passes of a launch carry one time, the start of the launch, in every stored record of a phone and of the PC
        for plat, arms in (("android", ("litert-lm-gpu", "llama.cpp-gpu")), ("windows", ("litert-lm-gpu", "llama.cpp-cuda")),
                                 ("windows", ("litert-lm-cpu", "llama.cpp"))):
            for launches, want in ((1, "one side has fewer than 3 launches"), (2, "one side has fewer than 3 launches"), (3, None)):
                pair = [(arm, board.arm_row([row(plat, arm, NATIVE, False, v + p / 10, timestamp=f"2026-12-23T01:{n}{i}:00Z", **FOUR)
                                             for n in range(launches) for p in range(3)])) for i, (arm, v) in enumerate(zip(arms, (40, 30)))]
                self.assertEqual([len(a["launches"]) for _, a in pair], [launches] * 2)
                self.assertEqual(board.order(plat, NATIVE, *pair) is None, bool(want), (plat, launches))
                self.assertEqual(want in board.not_ranked(plat, NATIVE, *pair) if want else board.not_ranked(plat, NATIVE, *pair) == [], True)

    def test_a_change_of_a_version_needs_the_start_of_an_order(self):
        """On a phone's CPU; one function says it for two runtimes and for two versions of one."""
        def why(a, b, arm="litert-lm-cpu", plat="android", lab=False):
            sides = [{"cpu_start_drops": x, "lab_phone": lab, "start_heat": x if plat == "ios" else []} for x in (a, b)]
            return board.slowed_start(plat, arm, *sides, one_job=False)
        lowered = "the processor's clock was already lowered at the start"
        self.assertEqual([why([0, 0], [0, 5]), why([0, 0], [0, 5.1]), why([28, 28], [28, 28])], ["", lowered, lowered])
        self.assertEqual(why(None, [0, 0]), "the processor's clock at the start was not recorded")
        self.assertEqual([why([28.3, 28.3], [27, 28.3], lab=True), why([28.3, 28.3], [26, 28.3], lab=True)],
                         ["", "the lab phone did not hold the processor's clock alike"])
        with patch.object(board, "_lab_jobs", lambda a: a["jobs"]):
            same, other = ({"cpu_start_drops": [28, 28], "lab_phone": True, "jobs": {job}} for job in ("a", "b"))
            self.assertEqual([board.slowed_start("android", "litert-lm-cpu", same, b, one_job=one) for b in (same, other) for one in (True, False)],
                             ["", "", "not known to be measured inside one job on one phone of the lab", ""])
        self.assertEqual([why(["nominal"], [heat], plat="ios") for heat in ("nominal", "fair")], ["", "a launch did not start at the heat state nominal (fair)"])
        self.assertEqual([why([0, 0], [30, 30], "litert-lm-gpu"), why(None, None, "litert-lm-gpu"), why([0, 0], [30, 30], plat="mac")], [""] * 3)

    def test_the_later_passes_alone(self):
        """A phone's text cell reads the first pass of each launch; both speeds of the later ones are there when somebody asks."""
        rows = [row("android", "litert-lm-cpu", LONG, cold, decode, minute=m, prefill_tps=str(prompt + m))
                for m in range(3) for cold, decode, prompt in ((True, 20, 300), (False, 24, 400))]
        first, later = board.arm_row(rows), board.arm_row(rows, later=True)
        self.assertEqual((first["cold_median"], first["prefill"], later["warm"], later["prefill"]), (20, 301, 24, 401))
        self.assertEqual((board.first_full_pass("android", LONG, first), board.first_full_pass("android", LONG, later)), (True, False))

    def test_a_prompt_clock_that_stopped_early_is_in_no_order(self):
        """llama.cpp in the Mac app before 2026-12-05 22:27 UTC (run_flags.PROMPT_CLOCK_EARLY): the rate is no number, and no
        other llama.cpp row with the same fault is held against it either."""
        def side(speed, flag=""):
            return "llama.cpp", board.arm_row([row("mac", "llama.cpp", LONG, False, minute=m, prefill_tps=str(speed + m), run_flags=flag)
                                               for m in range(3)])
        early = board.run_flags.PROMPT_CLOCK_EARLY
        self.assertEqual(board.order("mac", LONG, side(200), side(100), "prefill_tps")[0], 0)
        self.assertIsNone(side(200, early)[1]["prefill_ordered"])
        # beside runs with a right clock it is left out of the row's own prompt speed too, not only out of the order
        mixed = board.arm_row([row("mac", "llama.cpp", LONG, False, minute=m, prefill_tps=speed, run_flags=flag)
                               for m, (speed, flag) in enumerate([("100", ""), ("900", early), ("120", "")])])
        self.assertEqual(mixed["prefill"], 110)
        for other in (side(100, early), side(100)):
            self.assertIsNone(board.order("mac", LONG, side(200, early), other, "prefill_tps"))

    def test_a_lab_phone_is_another_phone(self):
        ours, lab = "SM-S942Q", "SM-S942U1 (DDP m1q-36)"
        for arms in (("litert-lm-gpu", "llama.cpp-gpu"), ("litert-lm-npu", "llama.cpp-npu")):
            for devices, ok in (((ours, lab), False), ((lab, ours), False), ((ours, ours), True), ((lab, lab), True)):
                pair = [cell("android", arm, v, NATIVE, cold=False, device=d) for arm, v, d in zip(arms, ([20, 21, 22], [40, 41, 42]), devices)]
                self.assertEqual(board.order("android", NATIVE, *pair) is not None, ok, (arms, devices))
                self.assertEqual(any("another phone" in w for w in board.not_ranked("android", NATIVE, *pair)), not ok)
        # a sitting on one phone never stands in for a shorter one on the other
        full, short = ([row("android", "litert-lm-gpu", SHORT, True, 20 + i, i, campaign=c, device=d, timestamp=f"2026-12-{day}T01:0{i}:00Z") for i in range(n)]
                       for c, d, day, n in (("lab", lab, 21, 3), ("own", ours, 23, 2)))
        self.assertEqual(board.arm_row(full + short)["campaign"], "own")

    def test_a_reply_that_goes_round_in_circles_is_in_no_order(self):
        sound = "On-device AI keeps the data on the phone, answers without a network, costs nothing for each request and starts at once. " \
                "A camera can name a plant, a microphone can turn speech into text, and a keyboard can finish a sentence while nobody listens."
        loop = "The given text is a series of paragraphs, each containing a sentence. " * 12
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp, patch.object(board, "ROOT", tmp):
            for cached in (board._raw_file, board._whole_reply, board._loops):
                cached.cache_clear()
                self.addCleanup(cached.cache_clear)
            def side(arm, values, text, how):
                """how: the reply lies whole in the record, in a file beside it, in one named from the repository, between other lines of a log, or only its
                first 200 characters are there"""
                name = f"{arm}-{len(text)}-{how}"
                folder = pathlib.Path(tmp, "raw")
                folder.mkdir(exist_ok=True)
                pathlib.Path(tmp if how == "repository" else folder, name + ".txt").write_text(
                    f"I 00:00 executorch\n{text}\nPyTorchObserver {{}}\n" + "x" * 999 if how == "log" else text)
                pathlib.Path(folder, name + ".json").write_text(json.dumps({"runtime": arm, "outputSample": text if how == "whole" else text[:200],
                                                                         "provenance": {"stdoutLog" if how == "log" else "decodedText": name + ".txt"} if how in ("beside", "repository", "log") else {}}))
                return cell("mac", arm, values, LONG, source="raw/" + name + ".json", **FOUR)
            why = "one reply went round in circles"
            for mine, its, how, want in ((sound, loop, "whole", True), (sound, loop, "repository", True), (sound, loop, "log", True), (sound, loop, "beside", True),
                                         (loop, sound, "beside", True), (sound, sound, "whole", False), (sound, sound, "log", False),
                                         (loop, loop, "beside", False), (sound, loop, "cut", False)):
                pair = side("mlx-swift", (20, 21, 22), mine, how), side("llama.cpp", (40, 41, 42), its, how)
                self.assertEqual(why in board.not_ranked("mac", LONG, *pair), want, (how, want))
                self.assertEqual(board.order("mac", LONG, *pair), None if want else (1, board.SAME_BITS), (how, want))
                self.assertEqual(board.unlike("mac", LONG, *pair), [])
            # an old log gives back the prompt in the place of the reply, and the prompt repeats itself
            self.assertEqual([board._not_the_prompt(t) for t in ("[1] Lorem ipsum dolor sit amet " * 9, "1. Real-time", None)], [None, "1. Real-time", None])
            # a task of forced tokens has no reply to read
            self.assertFalse(any("circles" in w for w in board.not_ranked("mac", NATIVE, *pair)))

    def test_a_reply_that_thinks_first_keeps_its_orders(self):
        starts = {"tag": ("<think>\nOkay", "[Start thinking]\nOkay", "[thought]\nOkay"),
                  "thought": ("Okay, the user is asking", "Okay, let's tackle this", "Thinking Process:\n1.", "We need to answer user", "The user wants 25",
                              "\nHmm, the user is asking", "\nWe need to generate 25 distinct things"),
                  "answer": ("1. Real-time", "Okay, here is a list", "We need better phones", "</think>\n\nThe word", "Imagine a phone")}
        def side(arm, value, text, plat="mac", task=LONG, sample=True, metric="decode_tps"):
            board._raw_file.cache_clear(), board._reply_starts.cache_clear(), board._whole_reply.cache_clear(), board._loops.cache_clear()
            pathlib.Path(board.ROOT, arm + ".txt").write_text(text)
            pathlib.Path(board.ROOT, arm + ".json").write_text(json.dumps({"runtime": arm, "outputSample": text, "provenance": {}} if sample else
                                                                          {"runtime": arm, "provenance": {"decodedText": arm + ".txt"}}))
            return cell(plat, arm, (value, value, value), task, metric=metric, source=arm + ".json", **({} if metric == "decode_tps" else {"decode_tps": "50", "harness_stamp": "2026-07-30-protocol-r4"}))
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp, patch.object(board, "ROOT", tmp):
            for cached in (board._raw_file, board._whole_reply, board._reply_starts, board._loops):
                self.addCleanup(cached.cache_clear)
            for kind, texts in starts.items():
                for text in texts:
                    for sample in (True, False):        # an Android record has no sample: the text beside it is read
                        a = side("litert-lm", 40, text, sample=sample)[1]
                        self.assertEqual(board._reply_starts(tuple(a["records"])), {kind}, text)
                        self.assertEqual(board.thinking_note(a), "" if kind == "answer" else "this runtime's reply begins with its reasoning")
            self.assertEqual(board.thinking_note({"records": [("", "")]}), "")
            for ours in starts:
                for theirs in starts:
                    pair = side("litert-lm", 40, starts[ours][0]), side("mlx-swift", 60, starts[theirs][0])
                    self.assertEqual([board.order("mac", LONG, *pair), board.not_ranked("mac", LONG, *pair)], [(1, board.SAME_BITS), []], (ours, theirs))
            # a tag kept back: four steps at 50 a second are 80 ms, and the first token of that side may have come so much earlier
            words = "one engine keeps the tag of the thought back: its first token may have come 80 ms before its first text"
            for ours, theirs, ms, ahead in (("thought", "tag", 475, None), ("thought", "tag", 505, 1), ("thought", "answer", 475, None), ("thought", "thought", 475, 1),
                                            ("tag", "answer", 475, 1), ("answer", "tag", 475, 1), ("thought", "tag", 380, 0)):
                pair = side("litert-lm", ms, starts[ours][0], metric="ttft_ms"), side("mlx-swift", 400, starts[theirs][0], metric="ttft_ms")
                for one, other, want in (pair + (ahead,), pair[::-1] + (None if ahead is None else 1 - ahead,)):
                    got = board.order("mac", LONG, one, other, "ttft_ms")
                    self.assertEqual(got and got[0], want, (ours, theirs, ms))
                    remark = [f"one side thinks before it answers ({' / '.join('answers at once' if x == 'answer' else 'thinks first' for x in ((ours, theirs) if one is pair[0] else (theirs, ours)))})"
                              ] if theirs == "answer" else []
                    self.assertEqual(board.not_ranked("mac", LONG, one, other, "ttft_ms"), [words, *remark] if want is None else [], (ours, theirs, ms))
            # no reply on record is not known: that engine may be the one that keeps the tag back
            def unread(arm, ms):
                arm = side(arm, ms, "", metric="ttft_ms")
                pathlib.Path(board.ROOT, arm[0] + ".json").write_text(json.dumps({"runtime": arm[0], "provenance": {}}))
                board._raw_file.cache_clear(), board._reply_starts.cache_clear()
                return arm
            words = "no reply of litert-lm could be read, and that engine may keep the tag of a thought back: its first token may have come 80 ms before its first text"
            for theirs, ms, ahead in (("tag", 475, None), ("answer", 475, None), ("tag", 505, 1), ("thought", 475, 1), ("tag", 380, 0)):
                other = side("mlx-swift", 400, starts[theirs][0], metric="ttft_ms")
                pair = unread("litert-lm", ms), other
                got = board.order("mac", LONG, *pair, "ttft_ms")
                self.assertEqual(got and got[0], ahead, (theirs, ms))
                self.assertEqual(board.not_ranked("mac", LONG, *pair, "ttft_ms"), [words] if ahead is None else [], (theirs, ms))
            # one side thinks and the other answers at once: a remark, and a reason only where the prompts are unlike too
            for ours, theirs in (("thought", "answer"), ("tag", "answer"), ("answer", "tag")):
                said = " / ".join("answers at once" if x == "answer" else "thinks first" for x in (ours, theirs))
                pair = side("litert-lm", 900, starts[ours][0], metric="ttft_ms"), side("mlx-swift", 400, starts[theirs][0], metric="ttft_ms")
                self.assertEqual(board.order("mac", LONG, *pair, "ttft_ms")[0], 1)
                self.assertIn(("B thinks before it answers, A answers at once" if ours == "answer" else "A thinks before it answers, B answers at once"),
                              board.order_words("mac", LONG, *pair, "ttft_ms", names=("A", "B")))
                self.assertNotIn("thinks", board.order_words("mac", LONG, *pair, "decode_tps", names=("A", "B")))
                counts = [x[1]["prompt_tokens"] for x in pair]
                for more, ahead in ((.009, True), (.02, False)):
                    other = pair[0][0], dict(pair[0][1], prompt_tokens=counts[1] * (1 - more))
                    self.assertEqual(bool(board.order("mac", LONG, other, pair[1], "ttft_ms")), ahead, (ours, theirs, more))
                    self.assertEqual(f"one side thinks before it answers ({said})" in board.not_ranked("mac", LONG, other, pair[1], "ttft_ms"), not ahead)
            # the other platforms' engines time the token themselves
            pair = side("litert-lm-gpu", 475, starts["thought"][0], "windows", metric="ttft_ms"), side("llama.cpp-gpu", 400, starts["tag"][0], "windows", metric="ttft_ms")
            self.assertEqual(board._hidden_tag_ms("windows", LONG, *pair, "ttft_ms"), 0)

    def of_records(self, plat, arm, task, records, **extra):
        """(arm, arm_row result) of the runs of these raw records, which a row names by their path, as a comparison's rows do."""
        name = os.path.join(self.folder, f"{arm}-{len(os.listdir(self.folder))}.jsonl")
        with open(name, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(d) + "\n" for d in records)
        rows = [row(plat, arm, task, False, d["metrics"]["decodeTokensPerSecond"], i, source=name, source_record=f"line:{i + 1}", **{
            "prefill_tps": str(d["metrics"]["promptTokensPerSecond"]), "first_step_max_ms": "9" if arm == "litert-lm" else "", "first_step_ms": "", **FOUR, **extra})
            for i, d in enumerate(records)]
        return arm, board.arm_row(rows)

    def raw_records(self):
        """An empty folder for of_records()."""
        folder = tempfile.TemporaryDirectory(prefix="same-state-")
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def test_orders_name_the_launches_of_this_number(self):
        def side(arm, speed, launches, missing=()):
            return arm, board.arm_row([row("mac", arm, LONG, i == 0, speed, 5 * n + i, **FOUR,
                                           prefill_tps="" if (n, i) in missing else str(10 * speed))
                                       for n, count in enumerate(launches) for i in range(count + 1)])

        first = side("llama.cpp", 80, (3, 3))
        other = side("mlx-swift", 20, (3,))
        words = "A had 2 launches of 3 counted passes and B had 1 launch of 3 counted passes"
        self.assertEqual(board.order_notes("mac", LONG, first, other, "decode_tps", ("A", "B")), [words])
        self.assertIn(words, board.order_words("mac", LONG, first, other, names=("A", "B")))
        self.assertEqual(board.order_notes("mac", LONG, first, other, "decode_tps", ("MLX", "MLX")),
                         ["the first row had 2 launches of 3 counted passes and the second row had 1 launch of 3 counted passes"])
        # One pass of the second launch lacks a prompt speed, then the whole launch does. Both still count for the reply.
        for missing, how in ((((1, 2),), "2 launches with 2 and 3 counted passes"), (((1, 1), (1, 2), (1, 3)), "1 launch of 3 counted passes")):
            other = side("mlx-swift", 20, (3, 3), missing)
            self.assertEqual(board.order_notes("mac", LONG, first, other, "decode_tps"), [])
            self.assertEqual(board.order_notes("mac", LONG, first, other, "prefill_tps"), [
                f"llama.cpp had 2 launches of 3 counted passes and MLX had {how}"])

    def test_the_rows_already_give_both_counts(self):
        def phone(arm, value, n, context):
            return cell("android", arm, [value] * n, NATIVE, cold=False, cpu_capped="true", cpu_cap_drop_pct="8", context_tokens=context)
        lite = phone("litert-lm-gpu", 100, 4, "2048")
        for context in ("1280", ""):
            pair = lite, phone("llama.cpp-gpu", 20, 3, context)
            self.assertIsNotNone(board.order("android", NATIVE, *pair))
            notes = board.order_notes("android", NATIVE, *pair, "decode_tps")
            self.assertEqual(sum("cpu-capped" in n for n in notes), 2)
            self.assertEqual([n for n in notes if "cpu-capped" not in n], [] if context else [
                "llama.cpp reserved a context of 1,280 tokens for this task and LiteRT-LM reserved 2,048"])

    def test_llama_bench_can_give_several_passes_in_one_record(self):
        rows = [row("windows", "llama.cpp", NATIVE, False, 40, i, **FOUR, decode_tps_counted="39 40 41") for i in range(3)]
        self.assertEqual(board.pass_counts(board.arm_row(rows), "decode_tps"), [3, 3, 3])

    def test_a_prompt_and_a_reply_in_two_launches_on_windows(self):
        def launch(phase, load):
            return {"phase": phase, "hostCpu": {"busyPercent": {"0": 0, "1": 0, "_Total": 0}},
                    "hostBefore": {"cpuBusyPercent": load, "processorTimePercent": 0}, "hostAfter": {"cpuBusyPercent": 100}}
        record = {"conditions": {"launches": [launch("prefill", 25), launch("decode", 80)]}}
        self.assertEqual(build_summary.beside_cores_of(record), 2)
        self.assertEqual(build_summary.beside_cores_of(record, before="prefill_tps"), 0.5)
        self.assertEqual(build_summary.beside_cores_of(record, before="decode_tps"), 1.6)

    def test_the_charge_before_the_counted_passes(self):
        self.raw_records()

        def side(arm, speed, level):
            record = {"device": {"systemName": "iOS", "batteryLevel": level},
                      "metrics": {"decodeTokensPerSecond": speed, "promptTokensPerSecond": 800, "batteryDeltaPercent": 1}}
            return self.of_records("ios", arm, NATIVE, [record] * 3)

        first = side("llama.cpp", 100, .79)
        for level, wanted in ((.49, ["the lowest battery level at the start of a counted pass was 80 % for llama.cpp and 50 % for MLX"]),
                              (.79, []), (None, [])):
            other = side("mlx-swift", 20, level)
            self.assertEqual(board.order_notes("ios", NATIVE, first, other, "decode_tps"), wanted)

    def test_what_ran_just_before_a_launch(self):
        self.raw_records()

        def side(arm, speed, before, during="0.3"):
            record = {"conditions": {} if before is None else {"busyOthers": [f"others:{before}%"]},
                      "metrics": {"decodeTokensPerSecond": speed, "promptTokensPerSecond": 800}}
            return self.of_records("mac", arm, NATIVE, [record] * 3, beside_read="counted passes", beside_cores=during)

        def notes(first, second, during="0.3"):
            two = side("llama.cpp", 100, first, during), side("mlx-swift", 20, second)
            self.assertIsNotNone(board.order("mac", NATIVE, *two))
            return board.order_notes("mac", NATIVE, *two, "decode_tps")

        self.assertEqual(notes(170, 90), ["other programs used up to 1.7 cores just before a launch of llama.cpp, less than one before MLX's"])
        self.assertEqual(notes(100, 220), ["other programs used up to 2.2 cores just before a launch of MLX, up to 1.0 before llama.cpp's"])
        for first, second in ((99, 0), (170, 125), (170, None)):
            self.assertEqual(notes(first, second), [])
        self.assertEqual(notes(170, 0, "1.5"), [])     # held_back and the row already say it

    def test_a_speed_that_does_not_fit_the_time_of_its_runs_is_in_no_order(self):
        """What an engine says of its speeds beside the clock of the program that ran it, for each engine and both tasks."""
        self.raw_records()
        unfit, late = "the speeds of one side do not fit the time its runs took", "the side with the higher prompt speed was not ahead with its first text"
        clocks = (unfit, late, "the two clocks of one side's reply disagree: its engine's speed and its tokens by the wall clock are more than 10 % apart")

        def side(arm, task, prompt=8000, reply=100, says=1, says_prompt=1, rest=.002, stamp="+litert-one-engine", runs=3, clock=True, odd=0):
            """rest: s of the call, or before the first text, that are neither prompt nor reply; odd: so many of the runs took a second more"""
            out = []
            for i in range(runs):
                metrics = {"promptTokenCount": 1024, "generatedTokenCount": 256, "promptTokensPerSecond": prompt * says * says_prompt, "decodeTokensPerSecond": (reply + i / 10) * says,
                           "harnessStamp": "r4" + stamp}
                if clock and task == NATIVE:
                    metrics["wallSeconds"] = 1024 / prompt + 256 / (reply + i / 10) + rest + (i < odd)
                elif clock:
                    metrics.update(promptTokensPerSecondWallClock=1024 / (1024 / prompt + rest), decodeTokensPerSecondWallClock=reply + i / 10)
                out.append({"runtime": arm, "metrics": metrics})
            return self.of_records("mac", arm, task, out, harness_stamp="r4" + stamp, decode_tps_wall="" if task == NATIVE else str(reply))
        for one, other in (("llama.cpp", "mlx-swift"), ("mlx-swift", "llama.cpp"), ("litert-lm", "llama.cpp"), ("llama.cpp", "litert-lm"), ("mlx-swift", "litert-lm")):
            for task in (NATIVE, LONG):
                for how, prompt, reply in (
                        (dict(says=1.5), None, None), (dict(says=2), None, None), (dict(says=4), None, None), (dict(says=1000), None, None),
                        (dict(says_prompt=2), None, "near"), (dict(says_prompt=40), None, "near"),
                        # honest: truly faster, truly slower, and a first text that came as late as in the slowest stored run
                        (dict(prompt=16000, reply=200), 1, 1), (dict(prompt=12000, reply=130), 1, 1), (dict(prompt=4000, reply=50), 0, 0),
                        (dict(prompt=16000, reply=200, rest=.013), 1, 1), (dict(prompt=1000, reply=20, rest=.1 if task == LONG else .013), 0, 0),
                        # one run of three in which the machine stood still for a second
                        (dict(prompt=16000, reply=200, odd=1), 1, 1),
                        # no clock in the record itself: nothing is said (the reply of the long text has its second clock in the summary)
                        (dict(says=2, clock=False), 1, 1 if task == NATIVE else None)):
                    pair = side(other, task), side(one, task, **how)
                    for metric, want in (("prefill_tps", prompt), ("decode_tps", reply)):
                        got, why = board.order("mac", task, *pair, metric), board.not_ranked("mac", task, *pair, metric)
                        self.assertEqual(got and got[0], want if want != "near" else None, (one, other, task, how, metric, why))
                        self.assertEqual(board.order("mac", task, *pair[::-1], metric) is None, got is None, (one, other, task, how, metric))
                        self.assertEqual(any(w in clocks for w in why), want is None, (one, other, task, how, metric, why))
        # the older program's LiteRT-LM call made its engine too: its time says nothing of the speeds
        for stamp, said in (("", False), ("+litert-one-engine", True)):
            pair = side("litert-lm", NATIVE, prompt=16000, rest=1.5, stamp=stamp), side("llama.cpp", NATIVE)
            self.assertEqual(unfit in board.not_ranked("mac", NATIVE, *pair, "prefill_tps"), said, stamp)
        # the first token of the benchmark is the engine's own number too
        self.assertIn(unfit, board.not_ranked("mac", NATIVE, side("mlx-swift", NATIVE, says=2), side("llama.cpp", NATIVE), "ttft_ms"))
        # a tag that LiteRT-LM keeps back makes its first text up to four steps late, and its prompt all the same faster
        def thinking(arm, prompt, first, text):
            return self.of_records("mac", arm, LONG, [{"runtime": arm, "outputSample": text, "metrics": {
                "promptTokenCount": 1024, "generatedTokenCount": 256, "promptTokensPerSecond": prompt, "decodeTokensPerSecond": 100, "promptTokensPerSecondWallClock": 1024 / first}}] * 3)
        for text, first, want in (("Okay, the user is asking", .125, 1), ("Okay, the user is asking", .17, None), ("<think>\nOkay", .125, None), ("<think>\nOkay", .115, 1)):
            pair = thinking("llama.cpp", 8000, .13, "<think>\nOkay"), thinking("litert-lm", 12000, first, text)
            got = board.order("mac", LONG, *pair, "prefill_tps")
            self.assertEqual([got and got[0], late in board.not_ranked("mac", LONG, *pair, "prefill_tps")], [want, want is None], (text, first))
        # a Mac that reads 100 times as fast as it writes, both engines with their first text 18 steps after the prompt: honest, and the order stands
        quick = side("llama.cpp", LONG, prompt=10000, rest=.18), side("mlx-swift", LONG, prompt=20000, rest=.12)
        self.assertEqual([board._second_clock(LONG, tuple(x[1]["records"]))[0] for x in quick], [set(), set()])
        self.assertEqual(board.order("mac", LONG, *quick, "prefill_tps"), (1, board.SAME_BITS))
        # Core AI's call holds the pause that the app makes before the request. A real pass of each model (2026-12-24), then with a wrong speed: what is left beyond the pause still speaks
        def core_ai(prompt, reply, wall, runtime="core-ai", **more):
            metrics = {"promptTokenCount": 1024, "generatedTokenCount": 256, "promptTokensPerSecond": prompt, "decodeTokensPerSecond": reply, "wallSeconds": wall, "harnessStamp": "r4", **more}
            return board._second_clock(NATIVE, tuple(self.of_records("mac", runtime, NATIVE, [{"runtime": runtime, "metrics": metrics}] * 3, harness_stamp="r4", decode_tps_wall="")[1]["records"]))[0]
        read = {"prefill_tps", "ttft_ms"}
        for prompt, reply, wall in ((9111.793, 461.3956, .718887), (4519.1997, 282.3586, 1.185302)):
            self.assertEqual([core_ai(prompt, reply, wall), core_ai(1.5 * prompt, reply, wall), core_ai(prompt, 1.5 * reply, wall)], [set(), read, read | {"decode_tps"}])
            self.assertEqual(core_ai(prompt, reply, wall + .05, wallSecondsBeforeRequest=.1), set())
            self.assertEqual(core_ai(prompt, reply, wall + .05), read)
        self.assertEqual(core_ai(9111.793, 461.3956, .718887, "mlx-swift"), read)       # no other engine has that pause
        # a chat's few tokens have no prompt speed, so their clock is not asked
        self.assertEqual(board._second_clock(SHORT, tuple(side("mlx-swift", NATIVE)[1]["records"])), (set(), None))

    def test_the_lead_has_to_hold_by_the_clock_around_the_call(self):
        self.raw_records()

        def engine(name, speed, says=1, extra=0, timed=False, metric=None, task=NATIVE):
            metrics = {"promptTokenCount": 1024, "generatedTokenCount": 256, "promptTokensPerSecond": 256 * speed * (1 if metric == "decode_tps" else says),
                       "decodeTokensPerSecond": 64 * speed * (1 if metric in ("prefill_tps", "ttft_ms") else says)}
            call = {"runtime": name, "metrics": metrics}
            if timed:
                call.update(conditions={"runSeconds": 8 / speed + extra}, provenance={"instrument": "llama-server"})
            else:
                metrics.update(wallSeconds=8 / speed + extra)
            return self.of_records("mac", name, task, [call] * 3, harness_stamp="test-protocol-r4", ttft_ms=str(4000 / speed / says))

        text = engine("llama.cpp", 1.06, extra=.018, timed=True, task=LONG), engine("mlx-swift", 1, task=LONG)
        self.assertEqual(board.order("mac", LONG, *text), (0, board.SAME_BITS))
        other = engine("mlx-swift", 1)
        for metric in board.SPEEDS:
            pair = engine("llama.cpp", 1, 1.1, metric=metric), other
            self.assertIsNone(board.order("mac", NATIVE, *pair, metric))
            self.assertIn("0.364 s", board.order_words("mac", NATIVE, *pair, metric))
            for speed, says, extra, timed in ((1, 1.1, 0, False), (1.08, 1, 0, False), (1.06, 1, .018, True)):
                pair = engine("llama.cpp", speed, says, extra, timed), other
                for who, sides in enumerate((pair, pair[::-1])):
                    with self.subTest(speed=speed, metric=metric, who=who):
                        got = board.order("mac", NATIVE, *sides, metric)
                        if says > 1:
                            self.assertIsNone(got)
                            self.assertIn("0.727 s", board.order_words("mac", NATIVE, *sides, metric))
                            self.assertEqual(board.by_numbers("mac", NATIVE, *sides, metric)[0], "open")
                        else:
                            self.assertEqual(got, (who, board.SAME_BITS))

    def test_only_the_cost_of_this_call_comes_off(self):
        self.raw_records()

        def call(seconds, program="", **extra):
            return {"runtime": "mlx-swift", "conditions": {"instrument": program}, "metrics": {
                "promptTokenCount": 1024, "generatedTokenCount": 256, "promptTokensPerSecond": 1024,
                "decodeTokensPerSecond": 128, "wallSeconds": 3 + seconds, **extra}}

        def rest(*calls):
            _, a = self.of_records("mac", "mlx-swift", NATIVE, calls)
            return board._left_over(NATIVE, tuple(a["records"]))

        program = "mlx-swift MLXRuntime.nativeBenchmark via yardstick"
        self.assertAlmostEqual(rest(call(.25, wallSecondsBeforeRequest=.15), call(.4), call(-.3)), .1)
        self.assertAlmostEqual(rest(call(.006, program)), 0)
        self.assertAlmostEqual(rest(call(.106, program)), .106 - .00625)
        self.assertAlmostEqual(rest(call(.006)), .006)
        self.assertAlmostEqual(rest(call(-.01), call(.02)), .01)

    def test_passes_that_rest_or_belong_to_another_launch(self):
        def launch(plat, arm, passes, **extra):
            rows = [row(plat, arm, NATIVE, n == 1, v, n, ttft_ms=str(100000 / v), **FOUR, **extra)
                    for n, v in enumerate(passes, 1)]
            if plat == "windows":
                for n, r in enumerate(rows, 1):
                    r.update(timestamp=rows[0]["timestamp"], counted_pass=str(len(rows)), launch_pass=str(n))
            return board.arm_row(rows)["fall"]

        slow = (100, 94, 92, 90)
        for plat, arm in (("windows", "llama.cpp-gpu"), ("linux", "llama.cpp"), ("ios", "mlx-swift")):
            for metric in ("ttft_ms", "decode_tps"):
                self.assertAlmostEqual(launch(plat, arm, slow)[metric], 100 / 92)
                self.assertEqual(launch(plat, arm, slow, run_settings="rest=120")[metric], 1)
                self.assertEqual(launch(plat, arm, (100, 94, 94, 90))[metric], 1)
                self.assertAlmostEqual(launch(plat, arm, (75, 94, 92, 90, 80))[metric], 94 / 92)

    def test_the_reply_has_to_lead_by_both_wall_clocks(self):
        other = cell("mac", "mlx-swift", [100] * 3, LONG, decode_tps_wall="100")
        for wall, ahead in ((106 * .92, False), (103, False), (106, True)):
            one = cell("mac", "llama.cpp", [106] * 3, LONG, decode_tps_wall=str(wall))
            self.assertEqual(bool(board.order("mac", LONG, one, other)), ahead)
            if not ahead:
                self.assertIn("by the wall clock", board.order_words("mac", LONG, one, other))
                self.assertEqual(board.by_numbers("mac", LONG, one, other)[0], "open")

    def test_a_fall_from_pass_to_pass(self):
        falling, steady, cold = (100, 94, 92, 90), (100,) * 4, (75, 100, 100, 100)

        def side(arm, speed, launches):
            return arm, board.arm_row([row("mac", arm, NATIVE, n == 0, speed * v, 4 * i + n, **FOUR)
                                       for i, passes in enumerate(launches) for n, v in enumerate(passes)])

        fast = side("mlx-swift", 1, [steady] * 3)
        slow = side("llama.cpp", 1, [falling] * 3)
        for pair in ((fast, slow), (slow, fast)):
            self.assertIsNone(board.order("mac", NATIVE, *pair))
            self.assertIn("pass to pass", board.order_words("mac", NATIVE, *pair))
            self.assertEqual(board.by_numbers("mac", NATIVE, *pair)[0], "open")
        self.assertEqual(board.order("mac", NATIVE, side("mlx-swift", 1.08, [falling] * 3), slow), (0, board.SAME_BITS))
        self.assertEqual(board.order("mac", NATIVE, fast, side("llama.cpp", .92, [cold] * 3)), (0, board.SAME_BITS))
        flat = (92,) * 4
        for launches, held in (([falling, flat], True), ([falling, flat, falling], False)):
            self.assertEqual(bool(board.order("mac", NATIVE, fast, side("llama.cpp", 1, launches))), held)

    def test_a_run_that_compare_timed_itself(self):
        """A card that reads the prompt in 33 ms and writes for 500 ms. A request can only add time to that."""
        prompt_only = {"prefill_tps", "ttft_ms"}
        server, package = ("llama.cpp-cuda", "llama-server"), ("litert-lm-gpu", "litertlm_package_bench.py")
        for (runtime, instrument), prompt, whole, unfit in (
                (server, 0.033, 0.533, set()), (server, 0.033, 0.573, set()), (server, 0.033, 0.60, prompt_only), (server, 0.0825, 0.533, prompt_only),
                (server, 0.033, 0.653, {*prompt_only, "decode_tps"}), (package, 0.033, 0.533, set()), (package, 0.033, 0.573, prompt_only)):
            record = {"runtime": runtime, "provenance": {"instrument": instrument}, "conditions": {"runSeconds": whole}, "metrics": {
                "promptTokenCount": 1024, "promptTokensPerSecond": 1024 / prompt, "generatedTokenCount": 256, "decodeTokensPerSecond": 512}}
            with self.subTest(runtime=runtime, prompt=prompt, whole=whole), patch.object(board, "_records", return_value=[record] * 3):
                self.assertEqual(board._second_clock.__wrapped__(NATIVE, ()), (unfit, None))


    def test_the_newer_text_takes_the_older_ones_place_only_as_a_whole(self):
        """Gemma answers the older 2K text too briefly. Its newer text stands as soon as every runtime of the row has it in one set of runs."""
        older, newer = "long-context-2048-gen256", board.NEWER_TEXT_TASK["long-context-2048-gen256"]

        def cell(arm, task, day, passes=3, **more):
            return [row("mac", arm, task, i == 0, 30 + i / 10, campaign=f"results/raw/2026-12-{day}-fixture-mac", timestamp=f"2026-12-{day}T01:{i:02d}:00Z", **more) for i in range(passes + 1)]
        old = cell("litert-lm", older, "07") + cell("llama.cpp", older, "08")
        ours, theirs = cell("litert-lm", newer, "24"), cell("llama.cpp", newer, "24")
        for rows, want in ((old, older), (old + ours, older), (old + ours + theirs, newer), (ours, newer),
                           (cell("litert-lm", older, "07") + ours, newer),                                             # one runtime alone
                           (cell("litert-lm", older, "07") + ours + theirs, newer),
                           (old + ours + cell("llama.cpp", newer, "25"), older),                                       # each on a day of its own
                           (old + ours + cell("llama.cpp", newer, "24", text_check="FAIL:refusal"), older),            # its reply failed the check
                           (old + ours + cell("llama.cpp", newer, "24", passes=1), older),                             # a check run
                           (old + cell("llama.cpp", older, "09", text_check="FAIL:refusal") + ours + theirs, newer),
                           (cell("litert-lm", older, "07") + cell("mlx-swift", older, "07", text_check="FAIL:refusal") + ours, newer)):      # it had no number with the older text either
            with self.subTest(rows=[(r["runtime"], r["task"][-5:], r["campaign"][-14:-12]) for r in rows[::4]]):
                got, line = board.text_shown(rows)
                self.assertEqual((got, bool(line)), (want, want == newer))

    def test_runs_that_lie_far_apart_by_the_width_of_their_place(self):
        """5 % on a computer and an iPhone, 10 % on an Android phone's CPU, 20 % (reply) and 30 % (prompt, first token) on its GPU (methodology/widths.tsv)."""
        for plat, arm, metric, last, far in (
                ("mac", "llama.cpp", "decode_tps", 104, False), ("mac", "llama.cpp", "decode_tps", 107, True), ("ios", "mlx-swift", "decode_tps", 107, True), ("windows", "llama.cpp-cuda", "decode_tps", 107, True),
                ("android", "llama.cpp", "decode_tps", 107, False), ("android", "llama.cpp", "decode_tps", 112, True), ("android", "litert-lm-gpu", "decode_tps", 118, False),
                ("android", "litert-lm-gpu", "decode_tps", 122, True), ("android", "litert-lm-gpu", "prefill_tps", 122, False), ("android", "litert-lm-gpu", "prefill_tps", 132, True),
                ("mac", "llama.cpp", "ttft_ms", 107, False), ("mac", "llama.cpp", "ttft_ms", 111, True)):       # a first token by more than 10 ms besides
            a = {"shown_ranges": {metric: [100, last, 3]}, "task": LONG}
            with self.subTest(plat=plat, arm=arm, metric=metric, last=last):
                self.assertEqual(board.runs_apart(plat, arm, a, metric), (100, last) if far else ())
                self.assertEqual(board.apart_mark(plat, arm, a, metric), f" ⚠ runs 100 to {last}" if far else "")
        self.assertEqual([board.runs_apart("mac", "llama.cpp", {"shown_ranges": {"decode_tps": ends}, "task": LONG}) for ends in (None, [50, 100, 1])], [(), ()])      # no run, or one
        with chat_widths():
            for metric, last, text, chat in (("prefill_tps", 175, (100, 175), ()), ("ttft_ms", 135, (100, 135), ()), ("decode_tps", 108, (), (100, 108))):      # a short chat has widths of its own
                for task, want in ((LONG, text), (SHORT, chat)):
                    with self.subTest(metric=metric, task=task):
                        self.assertEqual(board.runs_apart("android", "llama.cpp", {"shown_ranges": {metric: [100, last, 3]}, "task": task}, metric), want)

    def test_the_two_ends_beside_a_number_are_those_of_the_number_that_is_shown(self):
        """An order reads a prompt speed by a clock of its own (prompt_speed), and its ends once stood beside the engine's number: 7,889 with "runs 6,976 to 7,633"."""
        cells = {}
        with open(os.path.join(board.ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                cells.setdefault(tuple(r[k] for k in ("platform", "device", "runtime", "model_id", "model_file", "task")), []).append(r)
        lost, other_clock = [], 0
        for key, rows in cells.items():
            a = board.cell_row(rows)
            shown = {"decode_tps": a["cold_median"] if a["prefill_regime"] == "cold" else a["warm"], "prefill_tps": a["prefill"], "ttft_ms": a["ttft"]}
            for metric, value in shown.items():
                ends = a["shown_ranges"][metric]
                if bool(value) != bool(ends) or value and not ends[0] <= value <= ends[1]:
                    lost.append((key, metric, value, ends))
            other_clock += a["shown_ranges"]["prefill_tps"] != a["ranges"]["prefill_tps"]
        self.assertEqual(lost, [])
        self.assertGreater(other_clock, 100)       # else this test shows nothing

    def test_a_restless_mac_still_gets_its_answer(self):
        """Small programs beside every run, a browser at 5 %: the order stands, on the GPU and on the CPU."""
        for busy, said in ((["Browser:5%"], False), (["Browser:5%", "WindowServer:20%", "launchd:4%"], False), (["compiler:780%"], True)):
            beside = str(build_summary.beside_cores_of({"conditions": {"busyOthers": busy}}))
            for slow, fast in (("mlx-swift", "llama.cpp"), ("llama.cpp-cpu", "litert-lm-cpu")):
                pair = [cell("mac", arm, (v, v + .1, v + .2), NATIVE, beside_cores=beside) for arm, v in ((slow, 20), (fast, 22))]
                self.assertEqual(any("other programs" in w for w in board.not_ranked("mac", NATIVE, *pair)), said, (busy, slow))
                if slow == "mlx-swift":
                    self.assertEqual(board.order("mac", NATIVE, *pair), None if said else (1, board.SAME_BITS), busy)

    def test_what_only_the_raw_record_says(self):
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp, patch.object(board, "ROOT", tmp):
            board._raw_file.cache_clear()
            self.addCleanup(board._raw_file.cache_clear)
            pathlib.Path(tmp, "a.jsonl").write_text(json.dumps({"id": "x", "conditions": {"ddp": {"jobId": "j"}}}) + "\n\n" + json.dumps({"n": 2}) + "\n")
            pathlib.Path(tmp, "b.json").write_text(json.dumps({"n": 3}))
            self.assertEqual(board._records({"records": [("a.jsonl", "line:3"), ("b.json", ""), ("", "")]}), [{"n": 2}, {"n": 3}])
            self.assertEqual(board._lab_jobs({"records": [("a.jsonl", "x")]}), {"j"})
            self.assertEqual(board._records({"records": [("gone.json", "")]}), [])

    def test_a_file_that_nobody_measured_takes_no_order_away_and_is_said(self):
        def line(ours, theirs, asked=None):
            same = dict(cpu_cap_start_drop_pct="0", harness_stamp="cli+llama-bench-d1024")
            rival = cell("android", "llama.cpp", theirs, NATIVE, cold=False, minutes=(0, 3), **same)
            return {"ours": cell("android", "litert-lm-cpu", ours, NATIVE, cold=False, minutes=(1, 2), **same),
                    "llama.cpp": (rival[0], dict(rival[1], open=asked or {}))}
        judge = lambda got: (board.ranks("android", NATIVE, got),  # noqa: E731
                             board.not_ranked("android", NATIVE, got["ours"], got["llama.cpp"]))
        got = line([60, 61], [30, 31])
        self.assertEqual(judge(got), ({"ours": "best"}, []))
        self.assertTrue(board.order_words("android", NATIVE, got["ours"], got["llama.cpp"]).endswith("; " + board.UNTRIED_FILE))
        self.assertEqual([board.beside_mark("android", *x) for x in got.values()], ["", board.UNTRIED_MARK])
        self.assertEqual([board.UNTRIED_FILE + ", so it takes no order away." in [n[0].lower() + n[1:] for n in board.row_notes("android", NATIVE, x)] for x in got.values()], [False, True])
        self.assertNotIn("Q4_0", board.order_words("android", NATIVE, *line([30, 31], [60, 61]).values()))        # it is ahead with this file already
        self.assertEqual(judge(line([30, 31], [60, 61])), ({"llama.cpp": "best"}, []))
        # the caller's file knows how much
        asked = {"decode_tps": {"times": 1.5, "words": ["its other file"], "llama_file": True}}
        self.assertEqual(judge(line([60, 61], [30, 31], asked)), ({"ours": "best"}, []))
        self.assertEqual(judge(line([60, 61], [42, 43], asked)), ({}, ["its other file"]))
        self.assertEqual(board.beside_mark("android", *line([60, 61], [42, 43], asked)["llama.cpp"]), "")
        # another question of the caller's counts by itself, one that shuts the number out too, and the sentence stays
        for times, want in ((1.5, ({"ours": "best"}, [])), (2.5, ({}, ["a newer build"])), (None, ({}, ["a newer build"]))):
            got = line([60, 61], [30, 31], {"decode_tps": {"times": times, "words": ["a newer build"]}})
            self.assertEqual(judge(got), want, times)
            self.assertEqual(board.beside_mark("android", *got["llama.cpp"]), board.UNTRIED_MARK)
        self.assertEqual(board.ranks("android", NATIVE, line([30, 31], [60, 61], {"decode_tps": {"times": None, "words": ["x"]}})), {})
        # the Q4_0 file itself may be called slower; an iPhone's processor has the same question under another name
        for plat, arm, file, asks in (("android", "llama.cpp", PURE, False), ("android", "llama.cpp", EIGHT, True), ("ios", "llama.cpp-cpu", EIGHT, True),
                                      ("ios", "llama.cpp-cpu", Q4_0, False), ("ios", "llama.cpp", EIGHT, False), ("android", "llama.cpp-gpu", EIGHT, False)):
            self.assertEqual(bool(board._untried_file(plat, *cell(plat, arm, [30, 31], NATIVE, cold=False, **file))), asks, (plat, arm))

    def test_the_bits_of_a_file(self):
        def of(mid, name):
            entry = board._bits({"model_id": mid, "model_file": name})
            return entry and "/".join(board.model_bits.group_width(entry, g) for g in ("body", "head", "embedding"))
        for mid, name, want in (
                # with the repository's name in front, as the phones' runner writes it, and a quantization behind the repository
                ("litert-community/Qwen3-1.7B", "litert-community_Qwen3-1.7B_Qwen3_1.7B.litertlm", "8/8/8"),
                ("litert-community/Qwen3-1.7B", "litert-community_Qwen3-1.7B_Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm", "4/4/4"),
                ("unsloth/Qwen3-1.7B-GGUF/Q4_K_M", "Qwen3-1.7B-Q4_K_M.gguf", "mixed/6/6"),
                ("mlx-community/Qwen3-1.7B-4bit", "", "4/4/4"),
                # a name is not enough
                ("org/m", "m-4bit.safetensors", None), ("org/m", "", None)):
            self.assertEqual(of(mid, name), want, name)
        self.assertEqual([board.bits_words(x) for x in (Q4_0, EIGHT, UNREAD)],
                         ["body 4, output 6, embedding 6 bits", "body 8, output 8, embedding 8 bits", "bits not known"])
        # the sha256 of a record decides alone: another file under the same name has its own bits, or none that are known
        eight = next(k for k, e in board._known_bits()[0].items() if e["read_from"].endswith("/Qwen3-1.7B-Q8_0.gguf"))
        for sha, want in (("", "body 4, output 4, embedding 4 bits"), (eight, "body 8, output 8, embedding 8 bits"), ("0" * 64, "bits not known"),
                          (f"{eight} / {'0' * 64}", "bits not known")):
            self.assertEqual(board.bits_words(dict(FOUR, model_sha256=sha)), want)
        self.assertEqual([board.arm_row([row("mac", "x", LONG, False, model_sha256=s) for s in two])["model_sha256"] for two in ("aa", "ab")],
                         ["a", "a / b"])
        # one file on both sides, though nobody read its bits; not two files behind each number
        for sha, want in (("0" * 64, []), (f"{'0' * 64} / {'1' * 64}", None), ("", None)):
            self.assertEqual(board.bits_apart(dict(UNREAD, model_sha256=sha), dict(UNREAD, model_sha256=sha)), want)
        self.assertIsNone(board.bits_apart(dict(UNREAD, model_sha256="0" * 64), dict(UNREAD, model_sha256="1" * 64)))
        self.assertEqual(board.bits_apart(FOUR, PURE), [])
        self.assertEqual(board.bits_apart(FOUR, EIGHT), ["body 4 vs 8", "output 4 vs 8", "embedding 4 vs 8"])
        self.assertIsNone(board.bits_apart(FOUR, UNREAD))
        # one file with a mixed body has the same bits as itself, whoever runs it
        mixed = {"model_id": "litert-community/gemma-4-E2B-it-litert-lm", "model_file": "gemma-4-E2B-it.litertlm"}
        self.assertEqual(board.bits_apart(mixed, dict(mixed)), [])

    def test_the_heavier_of_two_files_of_the_same_bits(self):
        LIGHT = {"model_id": "litert-community/Qwen3-1.7B", "model_file": "Qwen3_1.7B.litertlm"}        # 8.014 bits a weight, EIGHT has 8.5
        self.assertEqual([round(board._step_bits(board._bits(file)), 2) for file in (LIGHT, EIGHT)], [8.01, 8.50])

        def pair(ours, theirs, metric="decode_tps"):
            return [cell("mac", arm, (v - 0.1, v, v + 0.1), LONG, metric=metric, **file) for arm, v, file in (("mlx-swift", ours, LIGHT), ("llama.cpp", theirs, EIGHT))]
        for ours, theirs, order in ((107, 100, (0, board.SAME_BITS)), (100, 107, (1, board.SAME_BITS)), (100, 103, None)):
            two = pair(ours, theirs)
            self.assertEqual(board.order("mac", LONG, *two), order, (ours, theirs))
            self.assertEqual(board.not_ranked("mac", LONG, *two), [])
        self.assertEqual(board.order("mac", LONG, *pair(107, 100, "prefill_tps"), "prefill_tps"), None)
        self.assertEqual(board.order("mac", LONG, *pair(111, 100, "prefill_tps"), "prefill_tps"), (0, board.SAME_BITS))
        a, b = (cell("mac", arm, (v, v, v), LONG, **file) for arm, v, file in (("mlx-swift", 107, FOUR), ("llama.cpp", 100, Q4_0)))
        self.assertEqual(board.order("mac", LONG, a, b), (0, board.AS_PUBLISHED))
        # the output counts, an embedding table that is only looked up does not; experts
        group = lambda weights, bpw, **widths: {"weights": weights, "bpw": bpw, "width": "8", "widths": widths or {"8": 1.0}}  # noqa: E731
        entry = {"read_from": "org/m/m.gguf", "groups": {"body": group(3, 8), "embedding": group(1, 16), "head": group(1, 12)}}
        self.assertEqual(board._step_bits(entry), 9)
        for name, share, want in (("org/m-35B-A3B/f", 0.99, None), ("org/m-35B-A3B/f", 0.9994, 9), ("org/m-35B/f", 0.99, 9), ("org/m-A2.5B-GGUF/f", 0.5, None)):
            entry.update(read_from=name)
            entry["groups"]["body"]["widths"] = {"8": share, "32": 1 - share}
            self.assertEqual(board._step_bits(entry), want, name)
        with patch.object(board, "_step_bits", return_value=None):
            two = pair(107, 100)
            self.assertEqual(board.order("mac", LONG, *two), (0, board.SAME_BITS))
            self.assertEqual(board.not_ranked("mac", LONG, *two), [])

    def test_ahead_beyond_the_spread(self):
        def got(a, b, metric="decode_tps"):
            arm = "llama.cpp-gpu" if metric == "ttft_ms" else "litert-lm-gpu"      # LiteRT-LM's forced passes do not time it
            line = {k: cell("android", arm, v, NATIVE, cold=False, metric=metric) for k, v in (("a", a), ("b", b))}
            return board.ranks("android", NATIVE, line, metric)
        self.assertEqual(got([30, 31, 32], [20, 21, 22]), {"a": "best"})
        self.assertEqual(got([30, 31, 32], [20, 21, 22], "prefill_tps"), {"a": "best"})
        self.assertEqual(got([40, 41, 42], [20, 21, 22], "ttft_ms"), {"b": "best"})
        self.assertEqual(got([30, 31, 32], [20, 21]), {})             # three passes a side
        self.assertEqual(got([20, 30, 30], [25, 26, 26]), {})         # the ranges overlap
        self.assertEqual(got([34, 50, 60], [31, 32, 33]), {"a": "best"})  # the runs' own scatter is no condition
        self.assertEqual(got([21] * 3, [20] * 3), {})                 # the medians have to be more than 5 % apart
        self.assertEqual(got([21.1] * 3, [20] * 3), {"a": "best"})
        self.assertEqual(got([0.012] * 3, [0.011] * 3), {})           # the same number as shown
        self.assertEqual(got([20] * 3, [30] * 3, "ttft_ms"), {})      # the first token: more than 10 ms besides
        self.assertEqual(got([20] * 3, [31] * 3, "ttft_ms"), {"a": "best"})
        # three in a line: no best while the first two are not told apart
        line = {k: cell("android", "litert-lm-gpu", v, NATIVE, cold=False) for k, v in
                (("a", [30, 31, 32]), ("b", [31, 32, 33]), ("c", [10, 10, 11]))}
        self.assertEqual(board.ranks("android", NATIVE, line), {})
        # an unlike number takes no rank and leaves none; the two others are still told apart by order
        line = {"a": line["a"], "b": cell("android", "llama.cpp-gpu", [50, 51, 52], NATIVE, cold=True), "c": line["c"]}
        self.assertEqual(board.ranks("android", NATIVE, line), {})
        self.assertEqual(board.order("android", NATIVE, line["a"], line["c"]), (0, board.SAME_BITS))

    def test_a_number_in_no_order_stands_in_the_way_of_the_fastest(self):
        """A reply that repeats itself is in no order, and its number may still be the highest one, or the first token the earliest."""
        side = lambda arm, v, metric="decode_tps", **extra: cell("android", arm, [v] * 3, NATIVE, cold=False, metric=metric, **extra)  # noqa: E731
        two = {"b": side("llama.cpp-gpu", 30), "c": side("llama.cpp-gpu", 20)}
        for value, above in ((40, {"a": ["the reply repeats itself"]}), (30, {"a": ["the reply repeats itself"]}), (29, {})):
            line = {"a": side("litert-lm-gpu", value, run_flags="reply-repeats-itself"), **two}
            self.assertEqual(board.ranks("android", NATIVE, line), {"b": "best"})
            self.assertEqual(board.fastest("android", NATIVE, line), ("b", above), value)
        # the same number as the page shows it, without decimals
        line = {"a": side("litert-lm-gpu", 299.8, run_flags="reply-repeats-itself"), "b": side("llama.cpp-gpu", 300.2), "c": two["c"]}
        self.assertEqual([board.fastest("android", NATIVE, line, digits=d)[1] != {} for d in (0, 1)], [True, False])
        # the lower, the better
        first = {"b": side("llama.cpp-gpu", 600, "ttft_ms"), "c": side("llama.cpp-gpu", 900, "ttft_ms")}
        for value, stands in ((500, True), (700, False)):
            best, above = board.fastest("android", NATIVE, {"a": side("llama.cpp-gpu", value, "ttft_ms", run_flags="reply-repeats-itself"), **first}, "ttft_ms")
            self.assertEqual((best, list(above)), ("b", ["a"] * stands))

    def test_the_order_takes_its_prompt_speed_from_one_place(self):
        numbers = lambda: {k: cell("android", "litert-lm-gpu", v, NATIVE, cold=False, metric="prefill_tps")  # noqa: E731
                           for k, v in (("a", [300, 310, 320]), ("b", [200, 210, 220]))}
        self.assertEqual(board.ranks("android", NATIVE, numbers(), "prefill_tps"), {"a": "best"})
        with patch.object(board, "prompt_speed", lambda r: prompt_clock.Speed(*[1e5 / float(r["prefill_tps"])] * 4)):
            line = numbers()
        self.assertEqual(board.ranks("android", NATIVE, line, "prefill_tps"), {"b": "best"})
        self.assertEqual([a["prefill"] for _, a in line.values()], [310, 210])   # what the tables show stays
        # no order is read from a prompt rate the tables leave out
        early = [board.prompt_speed(row("mac", "llama.cpp", NATIVE, False, run_flags=f)) for f in ("", "cpu-capped", "prompt-clock-early")]
        self.assertEqual([s and s.value for s in early], [100, 100, None])

    def test_an_order_holds_for_the_whole_span(self):
        # [low, shown, high] of each number, a rate unless said; what an open question may turn out to be
        for name, spans, want, metric in (
                ("1a", ([80, 100, 100], [90] * 3), {}, "decode_tps"),
                ("1b", ([80, 100, 100], [70] * 3), {0: "best"}, "decode_tps"),
                ("2a", ([100] * 3, [90, 90, 153]), {}, "decode_tps"),
                ("2b", ([100] * 3, [50, 50, 85]), {0: "best"}, "decode_tps"),
                ("2c", ([100] * 3, [50, 50, math.inf]), {}, "decode_tps"),
                ("2c above", ([100] * 3, [120, 120, math.inf]), {1: "best"}, "decode_tps"),
                ("3a", ([80, 100, 170], [90] * 3), {}, "decode_tps"),
                ("3b", ([80, 100, 170], [75] * 3), {0: "best"}, "decode_tps"),
                ("3c", ([80, 100, 170], [200] * 3), {1: "best"}, "decode_tps"),
                ("4a", ([80, 100, 100], [70, 70, 119]), {}, "decode_tps"),
                ("4b", ([80, 100, 120], [70, 90, 110]), {}, "decode_tps"),
                ("5", ([80, 100, 100], [90] * 3, [40] * 3), {}, "decode_tps"),
                ("6", ([130, 100, 100], [120] * 3), {}, "ttft_ms"),
                ("6 best", ([100, 100, 50], [80] * 3), {}, "ttft_ms")):
            line = {}
            for k, (low, shown, high) in enumerate(spans):
                arm, a = cell("android", "llama.cpp-gpu", [shown] * 3, NATIVE, cold=False, metric=metric)
                worse, times = (low / shown, shown / high) if metric == "ttft_ms" else (shown / low, high / shown)
                line[k] = arm, dict(a, open={metric: {"worse": worse, "times": times, "words": [f"question {k}"]}})
            self.assertEqual(board.ranks("android", NATIVE, line, metric), want, name)
            # and the reason is named exactly where the question, not the runs, leaves two numbers without an order
            if len(line) == 2:
                self.assertEqual(bool(board.not_ranked("android", NATIVE, line[0], line[1], metric)), not want, name)

    def test_open_questions_come_from_the_callers_file(self):
        tmp = tempfile.TemporaryDirectory(prefix="same-state-")
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name) / "questions.json"
        phone = {"runtime": "LiteRT-LM", "platform": "android", "device_display": "Phone", "backend": "CPU", "task": NATIVE,
                 "model": "Model", "model_id": "org/model", "regime": "warm", "engine": "v0.21.0", "captured": "2026-12-23"}

        def ask(line, cell_=phone):
            path.write_text(json.dumps({"holds": [line]}))
            return board.with_questions({}, cell_, board.read_questions(path))["open"]
        line = {"which": {"runtimes": ["LiteRT-LM"], "backends": ["CPU"], "from": "v0.20.2"}, "words": "measured again",
                "times": {"decode_tps": 3, "ttft_ms": 1.8}}
        self.assertEqual(ask(line), {"decode_tps": {"times": 3, "words": ["measured again"]},
                                     "ttft_ms": {"times": 1.8, "words": ["measured again"]}})
        self.assertEqual(ask(line, dict(phone, engine="v0.20.1")), {})
        self.assertEqual(ask(line, dict(phone, engine="main-20261220")), {})
        self.assertEqual(ask(line, dict(phone, backend="GPU")), {})
        self.assertEqual(ask(dict(line, which={"measured_before": "2026-12-23"})), {})
        shut = {"which": {"tasks": [NATIVE]}, "compare": False, "metrics": ["prefill_tps"], "words": "another clock"}
        self.assertEqual(ask(shut), {"prefill_tps": {"times": None, "words": ["another clock"]}})
        ours = cell("android", "litert-lm-gpu", [30, 31, 32], NATIVE, cold=False, metric="prefill_tps")
        held = ours[0], dict(ours[1], open=ask(shut))
        self.assertEqual(board.ranks("android", NATIVE, {0: held, 1: ours}, "prefill_tps"), {})
        self.assertEqual(board.not_ranked("android", NATIVE, held, ours, "prefill_tps"), ["another clock"])
        # a table beside the file names single numbers; a newer measurement drops its row
        (path.parent / "numbers.tsv").write_text(
            "device_display\tmodel_id\truntime\tbackend\ttask\tmeasured\tmetrics\tfault\twhy\n"
            f"Phone\torg/model\tLiteRT-LM\tCPU\t{NATIVE}\t2026-12-23\tdecode_tps\tdrain\tx\n")
        listed = dict(line, which={"list": "numbers.tsv", "faults": ["drain"]})
        self.assertEqual(list(ask(listed)), ["decode_tps"])
        self.assertEqual(ask(listed, dict(phone, captured="2026-12-24")), {})
        # what llama.cpp's faster file was measured to give
        self.assertEqual(ask(dict(line, llama_file=True))["ttft_ms"], {"times": 1.8, "words": ["measured again"], "llama_file": True})
        # an older export: no span, but a word on what an order says
        path.write_text(json.dumps({"holds": [{"which": {"models": ["Model"]}, "older_export": True, "words": "older"}]}))
        asked = board.read_questions(path)
        self.assertEqual([board.with_questions({}, dict(phone, model=m), asked) for m in ("Model", "Another")],
                         [{"open": {}, "older_export": True}, {"open": {}, "older_export": False}])
        # a line that cannot be read whole stops the reader, and so do a key, a filter or a filter's word that is not known
        for bad in (dict(line, which={"phones": ["x"]}), dict(line, which={}), dict(line, times={"memory": 2}),
                    dict(line, kind="side"), dict(line, times={}, compare=False, metrics=["decode_tps"], kind="else"),
                    dict(line, times={"decode_tps": 0.5}), dict(line, words=""), dict(line, colour="red"), dict(line, times={"decode_tps": 1}),
                    dict(line, worse={"prefill_tps": 2}), dict(line, worse={"decode_tps": 1}),
                    dict(line, which={"runtimes": "LiteRT-LM"}), dict(line, which={"platforms": ["phone"]}), dict(line, which={"in_turn": ["no"]}),
                    dict(line, which={"bits": [4]}), dict(line, which={"from": "main"}), dict(line, which={"past_limit": "yes"}),
                    dict(line, which={"faults": ["drain"]}), dict(line, which={"tasks": [NATIVE], "except": [{"phones": ["x"]}]}),
                    dict(line, which={"tasks": [NATIVE], "except": [{"list": "numbers.tsv", "faults": ["drain"]}]})):
            with self.assertRaises(ValueError, msg=bad):
                ask(bad)
        # a line whose size is no number is a note: it stops nothing and asks nothing, and stderr names it; so is a name in `once` that has no line
        for good, says in ((dict(line, times={"decode_tps": "any"}), "read as a note"), (dict(line, times={"decode_tps": math.inf}), "read as a note"), (dict(line, once=["gone"]), "no line has the name gone")):
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual("decode_tps" in ask(good), "once" in good)
            self.assertIn(says, err.getvalue())
        # held against nothing because it was only not measured beside the others, or (the default) because something is wrong with it
        shut = {**{k: v for k, v in line.items() if k not in ("times", "worse")}, "compare": False, "metrics": ["decode_tps"]}
        self.assertEqual([ask({**shut, **kind})["decode_tps"].get("side", False) for kind in ({"kind": "side"}, {"kind": "turn"}, {})], [True, False, False])
        with self.assertRaises(KeyError):       # a caller's cell without a field that is asked for
            ask(dict(line, which={"quants": ["Q4_0"]}))

    def questions(self, *lines):
        """read_questions of lines in the form of a caller's own file: name, who and why beside what an order reads."""
        with tempfile.TemporaryDirectory(prefix="same-state-") as tmp:
            path = pathlib.Path(tmp) / "not_ranked.json"
            path.write_text(json.dumps({"about": "x", "holds": [dict({"who": "x", "why": "{decode_tps}", "words": x["name"]}, **x) for x in lines]}))
            return board.read_questions(path)

    def test_the_pages_file_is_read_as_it_is(self):
        chat = lambda plat, arm, cold=False, **extra: (arm, board.arm_row([row(plat, arm, SHORT, cold, v, i, **{  # noqa: E731
            **FOUR, "device": "SM-S942Q", "quantization": "Q4_K_M", "timestamp": f"2026-12-23T01:0{i}:00Z", **extra}) for i, v in enumerate((20, 21, 22))]))
        cell_of = lambda plat, one, task=SHORT: board.question_cell(plat, task, *one)  # noqa: E731
        held = lambda which, plat, one, task=SHORT: "decode_tps" in board.with_questions(  # noqa: E731
            one[1], cell_of(plat, one, task), self.questions({"name": "x", "which": which, "times": {"decode_tps": 1.5}}))["open"]
        rival = chat("android", "llama.cpp", engine_version="b11469-snapdragon", gen_tokens="128", cpu_cap_start_drop_pct="0")
        self.assertEqual({k: v for k, v in cell_of("android", rival).items() if k not in ("model_id", "device_display")}, {
            "runtime": "llama.cpp", "platform": "android", "backend": "CPU", "task": SHORT, "model": "Qwen 3 1.7B", "engine": "b11469-snapdragon",
            "captured": "2026-12-23", "regime": "warm" if board.REGIME["android"] == "warm" else "cold", "quant": "Q4_K_M", "bits": "4", "source": "records",
            "in_turn": "yes", "decode_from_empty": False, "reply_past_limit": False})
        for which, want in (({"quants": ["Q4_K_M"]}, True), ({"quants": ["Q4_0"]}, False), ({"bits": ["4"]}, True), ({"bits": ["8"]}, False),
                            ({"sources": ["records"]}, True), ({"sources": ["issue 1"]}, False), ({"in_turn": ["yes"]}, True),
                            ({"models": ["Qwen3-1.7B"]}, True), ({"models": ["Qwen3-0.6B"]}, False), ({"devices": ["Galaxy S26"]}, True),
                            ({"past_limit": True}, False), ({"past_limit": False}, True),
                            ({"backends": ["CPU"], "except": [{"quants": ["Q4_K_M"], "models": ["Qwen3-1.7B"]}]}, False),
                            ({"backends": ["CPU"], "except": [{"quants": ["Q4_K_M"], "models": ["Qwen3-4B"]}]}, True),
                            # builds of llama.cpp, with a word behind them or without; releases are in no range of builds
                            ({"before": "b13098"}, True), ({"before": "b11469"}, False), ({"from": "b11469"}, True), ({"from": "b11470"}, False),
                            ({"before": "v0.21.0"}, False), ({"from": "v0.1.0"}, False)):
            self.assertEqual(held(which, "android", rival), want, which)
        self.assertEqual([board._release(v) for v in ("b13098", "b11469-snapdragon", "v0.21.0", "b12a34f", "main-20261220", "", None)],
                         [(13098,), (11469,), (0, 21, 0)] + [None] * 4)
        # an iPhone's name is the schedule's; a number off a phone's CPU says nothing of turns; a reply that ran on; an 8-bit file by its bits
        phone = chat("ios", "litert-lm", device="iPhone19,2", gen_tokens="558", quantization="INT4", **{k: v for k, v in EIGHT.items()})
        got = cell_of("ios", phone)
        self.assertEqual([got[k] for k in ("device_display", "backend", "in_turn", "reply_past_limit", "bits", "runtime")], ["iPhone 18 Pro", "GPU", "", True, "8", "LiteRT-LM"])
        self.assertEqual(cell_of("windows", chat("windows", "litert-lm-gpu-igpu"))["backend"], "GPU")
        self.assertEqual([cell_of("mac", chat("mac", "mlx-swift", quantization=q, **UNREAD))["bits"] for q in ("Q8_0", "INT4 (mixed, blockwise gs32)", "bf16")],
                         ["8", "4", "mixed"])

    def test_what_a_line_of_the_pages_file_does_to_an_order(self):
        def ends(one, *lines, metric="decode_tps", plat="mac", task=LONG):
            asked = board.with_questions(one[1], board.question_cell(plat, task, *one), self.questions(*lines))
            return asked["open"].get(metric)
        ours = cell("mac", "litert-lm", [100, 101, 102], LONG, metric="ttft_ms", harness_stamp="2026-07-30-protocol-r4")
        both = {"which": {"tasks": [LONG]}, "always": True}
        # a factor of 1 says something and moves nothing; how many times worse it may be does
        self.assertIsNone(ends(ours, dict(both, name="a", times={"ttft_ms": 1}), metric="ttft_ms"))
        self.assertEqual(ends(ours, dict(both, name="a", times={"ttft_ms": 1}, worse={"ttft_ms": 1.5}), metric="ttft_ms"), {"times": 1, "words": ["a"], "worse": 1.5})
        self.assertEqual(ends(ours, dict(both, name="a", times={"ttft_ms": 2}), dict(both, name="b", times={"ttft_ms": 1}, worse={"ttft_ms": 1.5}),
                              metric="ttft_ms"), {"times": 2, "words": ["a", "b"], "worse": 1.5})
        for v, want in ((140, None), (170, (0, board.SAME_BITS))):      # 101 ms, at the worst 151.5
            rival = cell("mac", "mlx-swift", [v] * 3, LONG, metric="ttft_ms", harness_stamp="2026-07-30-protocol-r4")
            held = ours[0], board.with_questions(ours[1], board.question_cell("mac", LONG, *ours), self.questions(
                dict(both, name="a", which={"runtimes": ["LiteRT-LM"]}, times={"ttft_ms": 1}, worse={"ttft_ms": 1.5})))
            self.assertEqual(board.order("mac", LONG, held, rival, "ttft_ms"), want)
        # what a rule here answers is no question any more: the line may stand in the file and takes no order that the rule allows
        for name, metric, left in (("first-run", "decode_tps", None), ("first-run-gpu-older", "ttft_ms", None), ("windows-same-run", "decode_tps", None),
                                   ("first-step-mac-e2b", "prefill_tps", None), ("first-step-mac-e2b", "ttft_ms", None),
                                   ("mac-other-clock", "prefill_tps", None), ("mac-npu-other-clock", "ttft_ms", None), ("phone-cpu-again", "decode_tps", None),
                                   ("phone-cpu-same-bits", "decode_tps", None), ("empty-context", "decode_tps", None), ("reply-ended", "decode_tps", None),
                                   ("first-runner", "decode_tps", {"times": 3, "words": ["first-runner"]})):
            line = {"name": name, "which": {"tasks": [LONG]}, "times": {metric: 3}}
            self.assertEqual(ends(ours, line, metric=metric), left, name)
            self.assertEqual(list(self.questions(line)[0]["rule"]), [] if left else [metric], name)
        # what llama.cpp's Q4_0 file was measured to give answers the question that is always open on a phone's CPU
        self.assertTrue(self.questions({"name": "llama-other-file-gemma", "which": {"quants": ["Q4_K_M"]}, "times": {"decode_tps": 1.2}})[0]["llama_file"])
        # words for the caller alone
        self.questions({"name": "a", "which": {"tasks": [LONG]}, "compare": False, "metrics": ["decode_tps"], "once": ["b"], "words_here": "x"},
                       {"name": "b", "which": {"tasks": [LONG]}, "times": {"decode_tps": 2}, "second_pass": True})
        self.questions({"name": "a", "which": {"tasks": [LONG]}, "times": {"decode_tps": 2}, "since": "2026-12-23", "ends": "once it has run", "reason": "x"})
        # a line that only says something, and a lead that a rule here asks for in its own way
        self.assertIsNone(ends(ours, {"name": "a", "which": {"tasks": [LONG]}, "times": {"decode_tps": 1}, "always": True, "note": True}))
        self.assertIsNone(ends(ours, {"name": "reply-ended", "which": {"tasks": [LONG]}, "times": {"decode_tps": 1}, "always": True, "lead": {"decode_tps": 1.1}}))
        for more in ({"times": {"decode_tps": 2}, "note": True}, {"times": {"decode_tps": 1}, "always": True, "lead": {"decode_tps": 1.1}}):
            with self.assertRaises(ValueError, msg=more):
                self.questions({"name": "a", "which": {"tasks": [LONG]}, **more})
        with self.assertRaises(ValueError):     # one name, one line
            self.questions(*[{"name": "a", "which": {"tasks": [LONG]}, "times": {"decode_tps": 2}}] * 2)

    def test_the_record_says_which_file_of_a_release_ran(self):
        """A newer release beside the pinned one is stamped with the release alone; its record names the build."""
        a = {"engine": "b13642", "records": [("results/raw/s/1.json", "")]}
        for build, name in (("b13642-snapdragon", "b13642-snapdragon"), ("b13642", "b13642"), ("", "b13642")):
            with patch.object(board, "_raw_file", lambda source, b=build: {"": {"conditions": {"engineBuild": b}}}):
                self.assertEqual(board._engine_build(a), name, build)

    def test_the_screen_does_not_call_unlike_numbers_comparable(self):
        said = lambda alike: compare_screen.verdict([], compare_screen.Checks([], []), alike=alike)[1]  # noqa: E731
        self.assertIn("can be compared", said(True))
        self.assertIn("Not every two", said(False))

    def test_the_headline_pool_names_the_state(self):
        # a LiteRT-LM session with both iterations: a text task headlines the first, the protocol task the second
        both = [(True, 20.0), (False, 30.0)]
        text = board.arm_row([row("android", "litert-lm-gpu", SHORT, c, v, i) for i, (c, v) in enumerate(both)])
        self.assertEqual((text["cold_state"], text["warm_state"]), (FIRST, FULL))
        self.assertEqual(board.headline_state("android", SHORT, text), FIRST)
        forced = board.arm_row([row("android", "litert-lm-gpu", NATIVE, c, v, i) for i, (c, v) in enumerate(both)])
        self.assertEqual(board.headline_state("android", NATIVE, forced), FULL)
        # a run without a number, and one the pool leaves out, name no state
        rows = [row("android", "llama.cpp", SHORT, True), row("android", "llama.cpp", SHORT, False, decode="", minute=1)]
        self.assertEqual(board.arm_row(rows)["warm_state"], "")

    def test_a_check_run_does_not_replace_a_full_sitting(self):
        def sitting(day, values, plat="mac", arm="mlx-swift", task=SHORT, cold=False, name="", **extra):
            """One launch with a first pass and a counted pass a value; on Android a launch a value."""
            first = [row(plat, arm, task, True, 9, timestamp=f"2026-12-{day}T01:00:00Z")] if plat in ("mac", "ios") else []
            runs = first + [row(plat, arm, task, cold, v, timestamp=f"2026-12-{day}T01:0{i + 1}:00Z") for i, v in enumerate(values)]
            return [dict(r, campaign=name or f"sitting {day}", **{"model_file": "a", "engine_version": "v0.21.0", **extra}) for r in runs]
        got = lambda *sittings, **k: (a := board.arm_row([r for s in sittings for r in s], **k))["campaign"][-2:] + f" {a['n']}"  # noqa: E731
        full, check = sitting(21, [30, 31, 32]), sitting(23, [40, 41])
        self.assertEqual([got(full, check), got(check, full), got(check)], ["21 4", "21 4", "23 3"])
        self.assertEqual(board.arm_row(full + check)["date"], "2026-12-21")
        # a newer full one does, and of two that are not full the newest stands
        self.assertEqual([got(full, sitting(23, [40, 41, 42])), got(sitting(20, [30, 31, 32]), full, check), got(sitting(21, [30, 31]), sitting(23, [40]))],
                         ["23 4", "21 4", "23 2"])
        # a sitting with too few counted launches is not full; a full sitting whose replies failed stays the newest
        # the launch that built the cache makes none full, on any platform: three launches with it are two that count
        def built(day, values, plat, arm):
            runs = [r for i, v in enumerate(values) for r in sitting(day, [v], plat, arm, cold=True, first_ever=str(i == 0))]
            return [dict(r, timestamp=f"2026-12-{day}T0{i}:00:00Z") for i, r in enumerate(runs)]
        for plat, arm in (("windows", "litert-lm-gpu"), ("windows", "llama.cpp-cuda"), ("android", "litert-lm-gpu")):
            older = [dict(r, first_ever="") for r in built(21, [30, 31, 32], plat, arm)]
            self.assertEqual([got(older, built(23, v, plat, arm)) for v in ([9, 40, 41, 42], [9, 40, 41], [9, 40])], ["23 3", "21 3", "21 3"], (plat, arm))
        for bad in ({"text_check": "FAIL:loop"}, {"run_flags": "engine-exit-1"}, {"backend_registered": "false"}, {"decode_tps": ""}):
            failed, good = sitting(23, [40, 41, 42], **bad), sitting(23, [40, 41, 42])
            a = board.arm_row(full + failed)
            self.assertEqual((a["campaign"][-2:], a["warm"], a["cold_median"]), ("23", None, None), bad)
            self.assertEqual(got(full, good[:-1] + failed[-1:])[:2], "23", bad)                        # one of three failed
            self.assertEqual(got(full, failed[:-1])[:2], "21", bad)                                    # failed, and too short
        # an older engine, an older file, or a file replaced under its name does not come back
        for old in ({"engine_version": "v0.20.1"}, {"engine_version": "abc123"}, {"model_file": "b"}, {"model_sha256": "1" * 64}):
            self.assertEqual(got(sitting(21, [30, 31, 32], **old), [dict(r, model_sha256="2" * 64) for r in check]), "23 3", old)
        self.assertEqual(got(full, [dict(r, model_sha256="2" * 64) for r in check]), "21 4")     # an older record names no sha256
        # a phone's CPU takes two launches, its GPU three passes; what a lab phone's option lets in counts for the choice too
        phone = lambda day, values, arm="litert-lm-cpu", **extra: sitting(day, values, "android", arm, cold=True, **extra)  # noqa: E731
        self.assertEqual([got(phone(21, [30, 31, 32]), phone(23, v)) for v in ([40], [40, 41], [40, 41, 42])], ["21 3", "21 3", "23 3"])
        self.assertEqual(got(phone(21, [30, 31, 32], "litert-lm-gpu"), phone(23, [40, 41], "litert-lm-gpu")), "21 3")
        gpu = lambda day, values, **extra: phone(day, values, "litert-lm-gpu", **extra)  # noqa: E731
        for bad in ({"text_check": "FAIL:loop"}, {"run_flags": "engine-exit-1"}, {"backend_registered": "false"}):      # an older sitting that failed stands in for none
            self.assertEqual([got(gpu(21, [30, 31, 32], **bad), gpu(23, [40, 41])), got(gpu(21, [30, 31, 32]), gpu(22, [35, 36, 37], **bad), gpu(23, [40, 41]))],
                             ["23 2", "21 3"], bad)
        capped = phone(23, [40, 41], cpu_capped="true", cpu_cap_drop_pct="28")
        self.assertEqual([got(phone(21, [30, 31]), capped, include_cpu_capped=c) for c in (False, True)], ["21 2", "21 2"])      # the ceiling held there
        self.assertEqual([got([dict(r, cpu_capped="true", cpu_cap_drop_pct="28") for r in phone(21, [30, 31])], capped[:1], include_cpu_capped=c) for c in (False, True)], ["21 0", "21 2"])
        # first passes, however many, never stand in for later ones; later ones do for later ones
        forced = lambda day, cold, warm: ([row("ios", "litert-lm", NATIVE, True, v, timestamp=f"2026-12-{day}T0{i}:00:00Z", campaign=f"sitting {day}") for i, v in enumerate(cold)]  # noqa: E731
                                          + [row("ios", "litert-lm", NATIVE, False, v, timestamp=f"2026-12-{day}T09:0{i}:00Z", campaign=f"sitting {day}") for i, v in enumerate(warm)])
        self.assertEqual([got(forced(21, [30, 31, 32], w), forced(23, [40], [41, 42])) for w in ([], [33, 34, 35])], ["23 3", "21 6"])
        # what counts here is what arm_row pools
        for s in (full, check, capped, sitting(23, [1, 2], text_check="FAIL:x")):
            self.assertEqual(sum(map(board._counts, s)), board.arm_row(s)["n"])

    def test_the_anchor_row_is_no_second_launch_of_its_runtime(self):
        """Every session of a Mac and an iPhone begins with an anchor row of three passes. Where the same row runs again with four,
        the number is that of the four, in every order of the two launches; a later session with the anchor alone changes nothing."""
        def launch(day, hour, *speeds, plat="mac", arm="mlx-swift", name="", **extra):
            return [row(plat, arm, SHORT, i == 0, v, timestamp=f"2026-12-{day}T{hour:02}:0{i}:00Z", campaign=name or f"sitting {day}",
                        **{"model_file": "a", "engine_version": "v0.21.0", **extra}) for i, v in enumerate(speeds)]
        for plat in ("mac", "ios"):
            anchor, own, later = launch(24, 1, 9, 50, 52, plat=plat), launch(24, 2, 9, 30, 31, 32, plat=plat), launch(25, 1, 9, 60, 61, plat=plat)
            for rows in (anchor + own, own + anchor, launch(24, 3, 9, 50, 52, plat=plat) + own, anchor + own + later):
                a = board.arm_row(rows)
                self.assertEqual((a["campaign"], a["warm"], a["warm_n"], a["ranges"]["decode_tps"]), ("sitting 24", 31, 3, [30, 32, 3]), plat)
            # a session with the anchor alone keeps it, two launches of four passes stay two, and a failed pass was made all the same
            self.assertEqual((board.arm_row(anchor)["warm"], board.arm_row(anchor)["warm_n"]), (51, 2))
            self.assertEqual(board.arm_row(own + launch(24, 3, 9, 40, 41, 42, plat=plat))["warm_n"], 6)
            failed = own[:-1] + [dict(own[-1], text_check="FAIL:loop")]
            self.assertEqual((board.arm_row(anchor + failed)["warm"], board.arm_row(anchor + failed)["warm_n"]), (30.5, 2))
            # a launch of four that died in its third looks like the anchor; it stays, and the row says that a run failed
            for flag in ("timeout", "run raised: x", "stop-hang"):
                died = launch(24, 3, 9, 40, 41, plat=plat)
                died[-1]["run_flags"] = flag
                a = board.arm_row(anchor + own + died)
                self.assertEqual((a["run_ended_n"], a["run_ended_flags"], a["warm_n"]), (1, flag, 4), plat)
            # a launch that was cut off without a word goes too, and one whose first pass is not on record is read by the passes it has
            self.assertEqual(board.arm_row(own + launch(24, 3, 9, 50, plat=plat))["warm_n"], 3)
            self.assertEqual(board.arm_row(own[1:] + launch(24, 3, 9, 50, 52, plat=plat))["warm"], 31)
        # ExecuTorch on the Mac starts its program for every pass, and other platforms are not touched
        for plat, arm in (("mac", "executorch-mlx"), ("android", "litert-lm-gpu"), ("linux", "litert-lm")):
            rows = launch(24, 1, 9, 50, 52, plat=plat, arm=arm) + launch(24, 2, 9, 30, 31, 32, plat=plat, arm=arm)
            self.assertEqual(board.without_short_launches(rows), rows, plat)

    def test_a_sitting_with_both_ways_of_forced_passes_is_read_on_one_engine(self):
        one = "2026-07-30-protocol-r4" + prompt_clock.ONE_ENGINE
        rows = [row("mac", "litert-lm", NATIVE, False, v, i, harness_stamp=s) for i, (v, s) in enumerate(
            ((50, one), (60, ""), (51, one), (61, ""), (52, one), (62, "")))]
        a = board.arm_row(rows)
        self.assertEqual((a["warm"], a["warm_n"], a["warm_state"]), (51, 3, FULL))

    def test_launches_of_two_and_of_five_passes_never_share_a_number(self):
        """Two jobs of one day on Windows can write into one folder: the number is that of the launches of five passes alone."""
        def launch(minute, *speeds):
            return [row("windows", "litert-lm-gpu", LONG, n == 0, v, minute, source=f"{minute}.jsonl", launch_pass=str(n + 1), counted_pass=str(len(speeds)), **FOUR)
                    for n, v in enumerate(speeds)]
        short, long = launch(1, 20, 50) + launch(2, 21, 51), launch(3, 22, 100, 101, 102, 103)
        for rows in (short + long, long + short):
            a = board.arm_row(rows)
            self.assertEqual((a["warm"], a["cold_median"], len(a["launches"])), (101, 22, 1))
        self.assertEqual(board.arm_row(short)["cold_median"], 20.5)     # by themselves they are read by the first pass
        # where the middle of the long one is not whole, there is no number, and the short ones do not step in
        self.assertIsNone(board.arm_row(short + [dict(r, run_flags="engine-exit-1") for r in long])["warm"])

    def test_a_number_that_is_known_to_read_low_says_it_by_itself(self):
        """On a Mac's CPU too, where the words for other programs go by how many cores they took: none may be on record."""
        low = "a release that reads a long prompt too slowly"
        with patch.object(board, "known_low", lambda *x: low):
            for cores, more in (("", ""), ("0.2", ""), ("1.2", ""), ("3.2", "(3.2 cores); never called the slower one")):
                mark = board.beside_mark("mac", *cell("mac", "litert-lm-cpu", (20, 20.1, 20.2), SHORT, day="2026-12-25" if cores else "2026-12-21", beside_cores=cores, beside_read=cores and "whole machine"))
                self.assertTrue(mark.startswith(f"⚠ {low}; never called the slower one"), mark)
                self.assertEqual((mark.count("⚠"), mark.endswith(more)), (2 if more else 1, True), mark)

    def test_the_pools_behind_each_number(self):
        """A caller can read the runs behind each number from arm_row's own variables, by
        name, at its return. Each is the list of the runs' values, empty where there is none."""
        def pools(rows):
            found = {}
            def at_return(frame, event, arg):
                if event == "return" and frame.f_code is board.arm_row.__code__:
                    found.update(frame.f_locals)
            before = sys.getprofile()
            sys.setprofile(at_return)
            try:
                a = board.arm_row(rows)
            finally:
                sys.setprofile(before)
            return a, {name: found[name] for name in ("warm", "cold", "prefill", "ttft", "mem", "mem_peak")}
        a, found = pools([row("mac", "litert-lm", LONG, n == 0, 20 + n, minute=n, ttft_ms=str(100 + n)) for n in range(4)])
        self.assertEqual((found["warm"], found["cold"], found["prefill"], found["ttft"]), ([21, 22, 23], [20], [100, 100, 100], [101, 102, 103]))
        self.assertEqual(a["ttft"], 102)
        self.assertEqual({type(v) for v in pools([row("mac", "llama.cpp", LONG, n == 0, 20, minute=n) for n in range(4)])[1].values()}, {list})
        # five passes a launch: one value for each launch in all of them, the middle one of its passes 2 to 4
        five = [dict(row("windows", "litert-lm-cpu", SHORT, n == 1, 20 + n, minute=m, ttft_ms=str(100 + n)), source=f"launch {m}", counted_pass="5", launch_pass=str(n))
                for m in range(3) for n in range(1, 6)]
        a, found = pools(five)
        self.assertEqual((found["warm"], found["prefill"], found["ttft"], a["ttft"]), ([23] * 3, [100] * 3, [103] * 3, 103))
        # first tokens of two clocks: the list has the newest run's clock only, as the number does
        a, found = pools([row("mac", "litert-lm", LONG, n == 0, 20, minute=n, ttft_ms=str(100 + n), ttft_clock="" if n < 2 else "program") for n in range(4)])
        self.assertEqual((found["ttft"], a["ttft"]), ([102, 103], 102.5))

    def test_the_version_pattern(self):
        """A caller takes the numbers of a match apart by itself, so a llama.cpp build is no match here."""
        self.assertEqual([bool(board._VERSION_TAG.match(v)) for v in ("v0.21.0", "0.21.0", "b13368", "b13368-win-cpu-x64", "main")],
                         [True, True, False, False, False])
        self.assertEqual([board._release_numbers(v) for v in ("v0.21.0", "b13368", "b13368-win-cpu-x64", "main")], [[0, 21, 0], [13368], [13368], None])

    def test_release_stars_leave_the_colours_and_never_give_an_order(self):
        other = cell("mac", "llama.cpp", [100] * 3, LONG, **PURE)
        for engine in ("", "1.0.0-10-gbd3c539", "nightly", "v1.2.0-tag-only", "0.21.0.dev123", "main-abcdef123",
                       "head-deadbeef", "own-next-12345678", "60bd0d7880c82980f9481f8be78862e9b63c58a3"):
            excluded = cell("mac", "mlx-swift", [300] * 3, LONG, engine_version=engine)
            for speed, winner in ((40, 1), (200, 0)):
                one = cell("mac", "litert-lm", [speed] * 3, LONG, engine_version=engine)
                marks = board.row_marks("mac", LONG, {0: one, 1: other, 2: excluded}, outside={2: "reply failed"})
                self.assertEqual(marks.marks, {winner: "best", 2: "grey"})
                self.assertEqual(board.release_mark(excluded[1]), "*", engine)
                self.assertEqual(marks.pairs[0, 1], "numbers")
                self.assertEqual(board.release_mark(one[1]), "*", engine)
                self.assertIn(board.NO_RELEASE, board.why_none("mac", LONG, one, other))
                self.assertIsNone(board.order("mac", LONG, one, other))
                self.assertEqual(board.by_numbers("mac", LONG, one, other), ("open", None, False))
                self.assertIsNone(board.fastest("mac", LONG, {0: one, 1: other})[0])
        for engine in ("v0.21.0", "b13368-win-cuda-13.5-x64", "ca661dc6885f8603e911746838b60d312439a368"):
            ours = cell("mac", "litert-lm", [200] * 3, LONG, engine_version=engine, engine_artifact="built from the release")
            self.assertEqual(board.release_mark(ours[1]), "")
            self.assertEqual(board.order("mac", LONG, ours, other), (0, board.SAME_BITS))

    def test_two_releases_keep_their_order_beside_a_nightly(self):
        line = {0: cell("mac", "litert-lm", [100] * 3, LONG), 1: cell("mac", "llama.cpp", [50] * 3, LONG, **PURE),
                2: cell("mac", "core-ai", [200] * 3, LONG, engine_version="nightly", **PURE)}
        self.assertEqual(board.ranks("mac", LONG, line), {0: "best"})
        self.assertEqual(board.fastest("mac", LONG, line), (0, {}))

    def test_star_under_each_dashboard_table(self):
        name = "android litert-lm org/litert-lm-gpu native-benchmark-1024x256 backend=gpu context-tokens=2048\n"
        record = row("android", "litert-lm-gpu", NATIVE, False, 20, engine_version="main-abcdef123")
        for table in self.dashboard([record], name)[1:]:
            self.assertIn("20.0*", table)
            self.assertEqual(table.count(board.BUILD_NOTE), 2)
        for table in self.dashboard([dict(record, engine_version="v0.21.0")], name)[1:]:
            self.assertNotIn(board.BUILD_NOTE, table)

    def test_leaderboard_marks_unlike_rows_only(self):
        rows = [row("android", "litert-lm-gpu", SHORT, True, 21.5), row("android", "llama.cpp-gpu", SHORT, True, 22.5),
                row("mac", "litert-lm", SHORT, False, 201.5, run_settings="sampler=model file: temperature 0.6"), row("mac", "llama.cpp", SHORT, False, 202.5, engine_version="nightly")]
        with patch.object(board, "load", lambda name: rows if name == "device-runs.csv" else []), \
             patch.object(board, "structural_exclusions", lambda: {}), \
             patch.object(board, "beside_tags", lambda: ({}, {})), \
             patch.object(board, "logical_model", lambda mid: "Model"):
            text = board.generate()
        self.assertIn(f"| — | 21.5 ≠ {FIRST} |", text)
        self.assertIn(f"| — | 22.5 ≠ {START_UP} |", text)
        self.assertEqual(text.count(board.DRAW_NOTE), 1)
        self.assertIn("<br>tokens drawn as the model file asks: temperature 0.6", text)
        self.assertIn("| 201.5 | — |", text)
        self.assertIn("| 202.5* | — |", text)
        self.assertEqual(text.count(board.BUILD_NOTE), 1)

    def dashboard(self, rows, cells):
        tmp = tempfile.TemporaryDirectory(prefix="same-state-")
        self.addCleanup(tmp.cleanup)
        summary, matrix = os.path.join(tmp.name, "device-runs.csv"), os.path.join(tmp.name, "fixture.cells")
        with open(summary, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=build_summary.DEVICE_FIELDS)
            w.writeheader()
            w.writerows(rows)
        with open(matrix, "w") as fh:
            fh.write(cells)
        with patch.object(render_dashboard, "SUMMARY_CSV", summary), patch.object(render_dashboard, "ROOT", tmp.name), \
             patch.object(render_dashboard_html, "SUMMARY_CSV", summary), \
             patch.object(render_dashboard, "logical_model", lambda mid: "Model"):
            today = datetime.date(2026, 12, 23)
            out, _ = render_dashboard.build(matrix, os.path.join(tmp.name, "no-schedule.json"), 10, today)
            md = render_dashboard.render_md(out, matrix, 10, today)
            page = render_dashboard_html.render(json.loads(json.dumps(out)), {}, "2026-12-23T00:00:00", 10, [], False, "")
        return {c["arm"]: c for c in out}, md, page

    def test_dashboards_mark_a_cold_row_beside_llama_bench(self):
        cells = ("android litert-lm org/litert-lm-gpu native-benchmark-1024x256 backend=gpu context-tokens=2048\n"
                 "android llama.cpp org/llama.cpp native-benchmark-1024x256\n")
        rival = row("android", "llama.cpp", NATIVE, False, 32.5)
        out, md, page = self.dashboard(
            [row("android", "litert-lm-gpu", NATIVE, True, 31.5, context_tokens="2048"), rival], cells)
        self.assertEqual({a: c["state_mark"] for a, c in out.items()},
                         {"litert-lm-gpu": f"≠ {FIRST}", "llama.cpp": f"≠ {FULL} {board.UNTRIED_MARK}"})
        self.assertRegex(md, rf"31\.5[^|]* ≠ {FIRST}")
        self.assertRegex(md, rf"32\.5[^|]* ≠ {FULL}")
        self.assertIn(f"<span class=\"flag\">≠ {FIRST}</span>", page)
        # the same cell with its warm-up pass stands beside llama-bench without a mark
        out, md, page = self.dashboard(
            [row("android", "litert-lm-gpu", NATIVE, False, 33.5, context_tokens="2048"), rival], cells)
        self.assertEqual({c["state_mark"] for c in out.values()}, {"", board.UNTRIED_MARK})
        self.assertNotRegex(md, r"3[23]\.5[^|]*≠")
        self.assertNotIn("<span class=\"flag\">≠", page)

    def test_weekly_lists_give_a_protocol_cell_one_state(self):
        # the newest session gives a cell its number, so two weekly lists of one phone that run a cell in two states
        # would turn its mark on and off with the order of the nights; and llama-bench always has its warm-up pass
        schedule = json.loads((ROOT / "ops" / "dashboard-v1" / "schedule.json").read_text())
        for key, device in schedule["devices"].items():
            files = [e["cells"] for part in ("split", "parts", "extra_cells") for e in device.get(part) or []]
            regimes = {}
            for path in files:
                for line in (ROOT / path).read_text().splitlines():
                    if not line.startswith("android litert-lm ") or " native-benchmark-1024x256 " not in line:
                        continue
                    _, _, model, task, *rest = line.split("#")[0].split()
                    opts = dict(o.split("=", 1) for o in rest)
                    if opts.get("backend") in ("cpu", "gpu"):
                        cell = model, opts["backend"], opts.get("ynnpack"), opts.get("file"), opts.get("context-tokens")
                        regimes.setdefault(cell, set()).add(opts.get("regime", "cold"))
            self.assertLessEqual({r for found in regimes.values() for r in found}, {"warm"}, (key, regimes))

    def test_model_benchmark_warm_up_is_read_from_its_log(self):
        def console(warm_up):
            blocks = "".join(f"{label}:\n\tavg (us):       {us}\n\tavg (tokens/s): {tps}\n\tp50 (us):       {us}\n"
                             f"\tstddev (us):    0\n\tn:              {n} * {per} token(s)\n"
                             for label, us, tps, n, per in (("Prompt processing (time to first token)", 2e6, 512, 1, 1024),
                                                            ("Token generation", 5e4, 20, 255, 1),
                                                            ("Token sampling", 250, 4000, 1, 1)))
            return ("Batch size: 1, prompt tokens: 1024, tokens to generate: 256\nModel Creation Latency: 1500.25 ms\n"
                    f"First Warmup AppendTokenSequences Latency: {warm_up}\n" + blocks)
        cold, warmed = console("N/A (--warmup=0)"), console("2310.5 ms")
        read = parsers.parse_ortgenai_model_benchmark
        self.assertEqual(read(cold, 1024, 256)[2], [])
        metrics, report, flags = read(warmed, 1024, 256, warmups=1)
        self.assertEqual((flags, report["first_warmup_prefill_ms"]), ([], 2310.5))
        self.assertEqual(metrics, read(cold, 1024, 256)[0])  # the warm-up enters no number
        self.assertEqual(read(cold, 1024, 256, warmups=1)[2], ["warmup-mismatch"])
        self.assertEqual(read(warmed, 1024, 256)[2], ["warmup-mismatch"])


class FirstFullPassTest(unittest.TestCase):
    PACKAGE = "a1"      # a checksum that engine-pins.json gives for Google's own package
    read_packages = staticmethod(board._windows_packages.__wrapped__)

    def setUp(self):
        packages = patch.object(board, "_windows_packages", lambda path: {self.PACKAGE})
        packages.start()
        self.addCleanup(packages.stop)

    def test_a_windows_program_is_ours_as_long_as_no_package_holds_it(self):
        """The next release that is built here has a checksum that no table knows."""
        def one(program, arm="litert-lm-cpu", plat="windows", value=50, model="Qwen3-0.6B"):
            return arm, board.arm_row([row(plat, arm, LONG, n == 0, value, timestamp=f"2026-12-23T0{m}:00:00Z", model_id=f"org/{model}", prefill_tps=str(value), ttft_ms=str(value),
                                           engine_artifact=f"engine.exe sha256:{program}" if program else "", launch_pass=str(n + 1), counted_pass="5", source="one.jsonl")
                                       for m in range(3) for n in range(5)])
        lacks, note = board.WINDOWS_BUILD["CPU"][1], board.WINDOWS_BUILD["GPU"][1]
        said = lambda *x, **more: board._our_build(more.get("plat", "windows"), one(*x, **more))[1]  # noqa: E731
        self.assertEqual([said("b2"), said(self.PACKAGE), said("")], [lacks, "", ""])
        for metric in ("decode_tps", "prefill_tps", "ttft_ms"):
            for value in (50, 9):       # ahead or behind
                pair = one("b2", value=value), one("00ff", arm="llama.cpp", value=20)
                for these in (pair, pair[::-1]):
                    self.assertIsNone(board.order("windows", LONG, *these, metric), (metric, value))
                    self.assertIn(lacks, board.not_ranked("windows", LONG, *these, metric))
        for arm in ("litert-lm-gpu", "litert-lm-gpu-igpu"):       # the row says it, the order stays
            self.assertEqual([said("b2", arm=arm), said(self.PACKAGE, arm=arm), board._build_lacks("windows", one("b2", arm=arm), "decode_tps")], [note, "", ""])
        for free in (dict(plat="linux"), dict(plat="android"), dict(plat="mac"), dict(arm="llama.cpp"), dict(arm="litert-lm-npu")):
            self.assertEqual(said("b2", **free), "", free)

    def test_the_packages_are_read_from_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, key = pathlib.Path(tmp, "engine-pins.json"), "litert_lm_advanced_main_windows_sha256"
            self.assertEqual(self.read_packages(str(path)), set(), "a small tree has no such file")
            path.write_text(json.dumps({"litert-lm": {"v9.1.0": {key: "b2", "built_with": "bazel"}}, "litert-lm-package": {
                "v9.1.0": {"sha256": "a1", "library_sha256": "a2"}, "v9.2.0": {"sha256": "a3"}}}), encoding="utf-8")
            self.assertEqual(self.read_packages(str(path)), {"a1", "a2", "a3"})
        entries = os.path.join(board.ROOT, "windows", "engine-pins.json")
        with open(entries, encoding="utf-8") as fh:
            built_here = {e[key] for e in json.load(fh)["litert-lm"].values() if "windows/build_litert_lm.ps1" in e.get("built_with", "")}
        self.assertTrue(built_here)
        self.assertFalse(built_here & self.read_packages(entries), "a build of ours is no package")

    def test_a_build_of_ours_that_its_makers_package_beats_has_no_order(self):
        with open(os.path.join(board.ROOT, "windows", "engine-pins.json"), encoding="utf-8") as fh:
            ours = json.load(fh)["litert-lm"]["v0.21.0"]["litert_lm_advanced_main_windows_sha256"]
        def side(arm, value, model, program):
            """Three launches of five passes, all three numbers of a pass alike."""
            return arm, board.arm_row([
                row("windows", arm, LONG, n == 0, value, timestamp=f"2026-12-23T0{m}:00:00Z", model_id=f"org/{model}", prefill_tps=str(value), ttft_ms=str(value),
                    engine_artifact=f"engine.exe sha256:{program}", launch_pass=str(n + 1), counted_pass="5", source="one.jsonl") for m in range(3) for n in range(5)])
        def pair(model, program=ours, arm="litert-lm-cpu", rival="llama.cpp", fast=50):
            return [side(arm, fast, model, program), side(rival, 20, model, "00ff")]
        words = "our own build; Google's Windows package ran in turns with our build. With its weight cache kept it read 1,024 tokens 1.3 to 1.9 times as fast on Gemma 4, Qwen3 0.6B and the 8-bit file of Qwen3 1.7B. With Qwen3 4B the prompt speeds were within 1 %. The package replied 1.4 to 3 times as fast on these Qwen3 files across the two tasks. This row shows our build because it has no full set of package runs"
        for metric in ("decode_tps", "prefill_tps", "ttft_ms"):
            for model in ("Qwen3-0.6B", "Qwen3-4B", "Qwen3-1.7B", "gemma-4-E2B-it"):       # models with different gains
                for fast in (50, 9):    # ahead or behind
                    for one, other in (pair(model, fast=fast), pair(model, fast=fast)[::-1]):
                        self.assertIsNone(board.order("windows", LONG, one, other, metric), (metric, model, fast))
                        self.assertIn(words, board.not_ranked("windows", LONG, one, other, metric))
            # another program, the maker's package among them, and the GPU: nothing is held for this reason
            for free in (pair("Qwen3-0.6B", program="a1"), pair("Qwen3-0.6B", program=""),
                         pair("Qwen3-0.6B", arm="litert-lm-gpu", rival="llama.cpp-gpu")):
                self.assertNotIn(words, board.not_ranked("windows", LONG, *free, metric))
        metric = "decode_tps"
        self.assertEqual(board.order("windows", LONG, *pair("Qwen3-0.6B", program="a1"))[0], 0)
        self.assertEqual(board._ends("windows", LONG, pair("Qwen3-4B")[0], metric)[0][0], 50)    # the number stays
        with tempfile.TemporaryDirectory() as tmp:      # a line can name its models
            path = pathlib.Path(tmp, "builds.tsv")
            path.write_text(f"program\tplace\tmodels\torder\twhy\n{ours}\tCPU\t*\tstays\tanother\n{ours}\tCPU\tQwen3-0.6B,Qwen 3 4B\tnone\tits reason\n", encoding="utf-8")
            with patch.object(board, "OUR_BUILDS_TSV", str(path)):
                self.assertEqual([board._our_build("windows", pair(m)[0]) for m in ("Qwen3-0.6B", "Qwen3-4B", "Qwen3-1.7B")], [("none", "its reason")] * 2 + [("stays", "another")])
                self.assertEqual([board._build_lacks("windows", pair(m)[0], metric) for m in ("Qwen3-0.6B", "Qwen3-1.7B")], ["its reason", ""])
            self.assertEqual(board._our_builds(os.path.join(tmp, "none.tsv")), {})
        # the file itself: every line fits a stored number, for one that fits none does nothing
        with open(os.path.join(board.ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            there = {(s, board.place(r["platform"], r["runtime"])) for r in csv.DictReader(fh) for s in re.findall(r"[0-9a-f]{64}", r["engine_artifact"])}
        for program, lines in board._our_builds(board.OUR_BUILDS_TSV).items():
            for where, _, then, why in lines:
                self.assertIn((program, where), there)
                self.assertIn(then, ("none", "stays"))
                self.assertRegex(why, r"^[a-z].+[^.;]$")

    def test_a_package_that_is_no_faster_or_not_measured_takes_no_order_and_is_named_beside_the_number(self):
        """2026-12-24: the laptop's GPU rows of LiteRT-LM run our own build. Google's package takes the same time for the whole task on the NVIDIA GPU, and we have not measured it on the Intel GPU: the order stays, and the row says it."""
        with open(os.path.join(board.ROOT, "windows", "engine-pins.json"), encoding="utf-8") as fh:
            ours = json.load(fh)["litert-lm"]["v0.21.0"]["litert_lm_advanced_main_windows_sha256"]
        def side(arm, value, program, asked=None):
            a = board.arm_row([row("windows", arm, LONG, n == 0, value, timestamp=f"2026-12-23T0{m}:00:00Z", model_id="org/Qwen3-0.6B", prefill_tps=str(value), ttft_ms=str(value),
                                   engine_artifact=f"engine.exe sha256:{program}", launch_pass=str(n + 1), counted_pass="5", source="one.jsonl") for m in range(3) for n in range(5)])
            return arm, dict(a, open={"decode_tps": asked}) if asked else a
        metric = "decode_tps"
        for unit, words in (("gpu", "Our own build; on this GPU Google's Windows package takes the same time for the whole 1,024 / 256 task, measured in turns with two models."),
                            ("gpu-igpu", "Our own build; Google's Windows package has not been measured on this GPU yet.")):
            mine, free, rival = side(f"litert-lm-{unit}", 50, ours), side(f"litert-lm-{unit}", 50, "a1"), side("llama.cpp-gpu" if unit == "gpu" else "llama.cpp-igpu", 20, "00ff")
            if board.place("windows", mine[0]) != board.place("windows", rival[0]):
                continue
            self.assertEqual(board.order("windows", LONG, mine, rival, metric), board.order("windows", LONG, free, rival, metric))
            self.assertEqual(board.order("windows", LONG, mine, rival, metric)[0], 0)
            self.assertFalse([w for w in board.not_ranked("windows", LONG, mine, rival, metric) if "own build" in w])
            self.assertIn(words, board.row_notes("windows", LONG, mine, [mine, rival]))
            self.assertNotIn(words, board.row_notes("windows", LONG, free, [free, rival]))
        # on the CPU there is no order, but where the gain was measured for this very number the lead decides: 2.5 times stand against 2.11, 2 times do not
        for lead, want in ((2.5, 1), (2, None)):
            rival = side("llama.cpp", 20 * lead, "00ff")
            for asked, then in ((None, None), ({"times": None, "words": ["x"], "package": True}, None), ({"times": 2.11, "words": ["x"]}, None), ({"times": 2.11, "words": ["x"], "package": True}, want)):
                got = board.order("windows", LONG, side("litert-lm-cpu", 20, ours, asked), rival, metric)
                self.assertEqual(got and got[0], then, (lead, asked))

    def test_the_first_full_pass_never_counts(self):
        """What an engine does at load is no full pass, and a cell that holds both kinds is not sure."""
        for task, warm, state, first in (("long-context-1024-gen256", 3, board.FIRST_PASS, True), ("short-chat", 0, board.START_UP_RUN, True),
                                         ("native-benchmark-1024x256", 0, board.FIRST_PASS, True), ("native-benchmark-1024x256", 3, board.FULL_PASS, False),
                                         ("native-benchmark-1024x256", 3, f"{FIRST} / {FULL}", True), ("short-chat", 0, "", False)):
            a = {"warm_n": warm, "warm_state": state if task.startswith("native") and warm else board.FULL_PASS, "cold_state": state}
            self.assertIs(board.first_full_pass("android", task, a), first, (task, warm, state))


if __name__ == "__main__":
    unittest.main()

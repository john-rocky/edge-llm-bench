#!/usr/bin/env python3
"""Device-free checks of the text-check-rule and the cpu-cap-rule on the summary -> arm_row ->
dashboard path (CI: leaderboard-check).

A run whose decoded text failed the Android runner's text check (record
conditions.textCheck status FAIL) stays a row of results/summary/device-runs.csv — column
text_check — and pools into no number: render_leaderboard.arm_row drops it the way it drops
a firstEver run, and render_dashboard renders a cell left without a headline for that
reason as "text-fail" with the reason, never the rate (methodology/fairness-rules.md). A run
during which the phone capped a CPU the engine ran on (record protocolFlags cpu-capped; column
cpu_capped) is kept out the same way when the ceiling fell by more than the line (column
cpu_cap_drop_pct above render_leaderboard.CPU_CAP_MAX_DROP_PCT), and a cell left without a
headline for that reason renders as "cpu-capped": no valid run, with the count; a run whose
ceiling fell less pools, and the number carries the count. On an Android NPU or GPU arm
(render_leaderboard.CPU_CAP_EXEMPT_ARMS) or an Android long-input CPU task a capped run pools
whatever the fall, and the number carries the count and the largest fall. A llama.cpp side build's run whose own
device lines did not show the cell's NPU / GPU device (protocolFlags backend-not-registered;
column backend_registered), and its cell reads only its own arm's rows.
The executorch arm's rows (docs/executorch-arm-v1.md) carry their delegate in the arm on every
platform (executorch-xnnpack, …): the cells file's backend= and the runners' records name the
same arm, and validate_cells keeps such a row to an own export with its recipe alias.

Fixtures live in temp dirs; results/ is neither read nor written.

  python3 scripts/test_render_rules.py
"""
import argparse
import base64
from contextlib import redirect_stdout
import csv
import datetime
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import warnings

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_common  # noqa: E402
import build_summary  # noqa: E402
import litertlm_npu_mac  # noqa: E402
import render_dashboard  # noqa: E402
import render_dashboard_html  # noqa: E402
import render_leaderboard  # noqa: E402
import run_windows_matrix  # noqa: E402
import session_check  # noqa: E402
import version_pins  # noqa: E402
import validate_cells  # noqa: E402
from render_leaderboard import arm_row  # noqa: E402
from test_widths import chat_widths  # noqa: E402

OFF = "FAIL:text-empty-or-degenerate"
TODAY = datetime.date(2026, 10, 6)
FIELDS = ["source", "campaign", "platform", "timestamp", "runtime", "schema_version",
          "engine_version", "engine_stamped", "engine_artifact", "model_id", "model_file", "quantization", "task",
          "prompt_version", "harness_stamp", "decode_tps", "decode_tps_wall", "prefill_tps", "prompt_tokens",
          "gen_tokens", "ttft_ms", "mem_footprint_median_mb", "mem_resident_median_mb",
          "energy_j_per_tok", "thermal_initial", "thermal_final", "battery_state", "cold_run",
          "first_ever", "context_tokens", "device", "os_version", "mem_footprint_peak_mb",
          "mem_resident_peak_mb", "text_check"]
# appended after text_check on 2026-10-07 (cpu-cap-rule)
CPU_FIELDS = ["cpu_capped", "cpu_max_freq"]
# appended after them the same day (a llama.cpp side build's device lines)
BACKEND_FIELDS = ["backend_registered"]
# appended on 2026-10-08 (the cpu-cap-rule line)
DROP_FIELDS = ["cpu_cap_drop_pct"]
MEMORY_FIELDS = ["mem_total_median_mb", "mem_total_peak_mb", "mem_external_median_mb", "mem_external_peak_mb",
                 "mem_overlap_at_total_peak_mb"]
CAP_START_FIELDS = ["cpu_cap_start_drop_pct"]
# appended on 2026-12-23 (same-pass-rule; scripts/test_same_pass.py)
BENCH_FIELDS = ["bench_pass", "prefill_tps_mean", "decode_tps_mean"]
# appended on 2026-12-23 (LiteRT-LM's first output token after the prompt)
FIRST_STEP_FIELDS = ["first_step_ms", "first_step_warm_ms", "first_step_max_ms", "ttft_left_out"]
# appended on 2026-12-23: the passes of a text launch (cold-warm-split, same-state-rule; scripts/test_second_pass.py)
PASS_FIELDS = ["counted_pass", "launch_pass", "launch_index"]
# appended on 2026-12-23 (scripts/test_one_engine.py)
STATE_FIELDS = ["pass_state", "ttft_clock"]
# appended on 2026-12-23: other programs beside a launch on Windows
BESIDE_FIELDS = ["beside_cores", "beside_read", "beside_host_cores", "beside_gpu_pct"]
# appended on 2026-12-23: how a run was started on an Android phone's cores (_cores_and_threads)
SETUP_FIELDS = ["cpu_mask", "cpu_threads"]
# before source_record: the GPU memory of an Android GPU run, behind its counter (android/bench/gpu_memory.py)
GPU_MEMORY_FIELDS = ["gpu_mem_counter", "gpu_mem_peak_mb", "gpu_mem_not_resident_mb"]
# appended on 2026-12-23: the library that did the arithmetic of a LiteRT-LM run on the CPU
LIBRARY_FIELDS = ["cpu_library"]
# appended on 2026-12-23 (where the token counts of llama.cpp's text runs come from; scripts/test_llama_lengths.py)
LENGTH_FIELDS = ["prompt_tokens_from", "gen_tokens_from"]
WORD_FIELDS = ["start_to_first_word_ms"]
# behind them: what a phone's launch of LiteRT-LM did with the engine's file cache, by its log (2026-12-24)
CACHE_FIELDS = ["engine_cache", "engine_cache_from"]
# appended on 2026-12-23: the repetition of llama-bench before the one that counts (slowed_down)
# the last two appended on 2026-12-24: the three repetitions whose middle one a computer's number is (scripts/test_bench_middle.py)
BEFORE_FIELDS = ["decode_tps_before", "prefill_tps_counted", "decode_tps_counted"]
# appended on 2026-12-23: what the bench set for the engine (scripts/test_same_way.py)
SETTINGS_FIELDS = ["run_settings"]
# appended on 2026-12-23: how the time to the first token came about, and one rule for the reply speed of every runtime
FIRST_TOKEN_FIELDS = ["ttft_how", "ttft_least_ms", "ttft_most_ms", "ttft_engine_ms"]
REPLY_FIELDS = ["first_step_in_reply_ms", "reply_tps", "reply_least_tps", "reply_most_tps"]
# appended on 2026-12-23: what an engine does with the question before its own clock starts
QUESTION_FIELDS = ["ttft_before_ms"]
REPEAT_FIELDS = ["made_again"]
# appended on 2026-12-24, behind source_record: which system the device ran (scripts/test_device_system.py)
SYSTEM_FIELDS = ["security_patch", "os_build"]


render_leaderboard.fastest_forms.TABLE = "none"      # the records here are made up, and the repository's own table says nothing of them


def setUpModule():
    # the scripts under test read with json.load(open(...)) and leave the file to the
    # collector; unittest's default filter would print a ResourceWarning per fixture
    warnings.simplefilter("ignore", ResourceWarning)
    unittest.addModuleCleanup(patch.stopall)
    patch.object(render_leaderboard.public_files, "not_public", return_value="").start()      # the made-up records name files that no table has


def row(decode, cold=True, text_check="", first_ever=False, runtime="litert-lm-gpu",
        model_id="org/model", minute=0, campaign="results/raw/2026-10-06-fixture-android"):
    """One device-runs.csv row as csv.DictReader returns it (every value a string)."""
    return {
        "source": f"{campaign}/app-path-android/r{minute}.json", "campaign": campaign,
        "platform": "android", "timestamp": f"2026-10-06T06:{minute:02d}:00Z",
        "runtime": runtime, "schema_version": "1", "engine_version": "v0.16.0",
        "engine_artifact": "fixture-sha", "model_id": model_id,
        "quantization": "INT4 (fixture)", "task": "long-context-1024-gen256",
        "harness_stamp": "2026-08-android-cli-v1",
        "decode_tps": "" if decode is None else str(decode), "decode_tps_wall": "",
        "prefill_tps": "1000.0", "prompt_tokens": "1339", "gen_tokens": "256",
        "ttft_ms": "1400.0", "mem_footprint_median_mb": "", "mem_resident_median_mb": "800.0",
        "energy_j_per_tok": "", "thermal_initial": "nominal", "thermal_final": "nominal",
        "battery_state": "charging", "cold_run": str(cold),
        "first_ever": "True" if first_ever else "", "context_tokens": "2048",
        "device": "FIXTURE-PHONE", "os_version": "16", "mem_footprint_peak_mb": "",
        "mem_resident_peak_mb": "830.0", "text_check": text_check,
    }


def session(cold, warm, text, model_id="org/model", runtime="litert-lm-gpu"):
    """Three two-iteration launches (cold, warm) after a firstEver launch; text[i] is the
    text_check of launch i+1 (both iterations of one launch share the verdict here)."""
    rows = [row(cold[0] - 1, True, text[0], True, runtime, model_id, 0),
            row(warm[0], False, text[0], False, runtime, model_id, 1)]
    for i, (c, w) in enumerate(zip(cold[1:], warm[1:]), 1):
        rows += [row(c, True, text[i], False, runtime, model_id, 2 * i),
                 row(w, False, text[i], False, runtime, model_id, 2 * i + 1)]
    return rows


class ArmRow(unittest.TestCase):
    def test_every_run_failed_the_text_check(self):
        a = arm_row(session([25.7, 25.5, 26.0], [25.7, 26.1, 26.0], [OFF] * 3))
        self.assertIsNone(a["warm"])
        self.assertIsNone(a["cold_median"])
        self.assertEqual((a["n"], a["warm_n"], a["cold_n"]), (0, 0, 0))
        self.assertEqual(a["text_fail_n"], 5)        # the firstEver run was never in the pool
        self.assertEqual(a["text_checked_n"], 5)
        self.assertEqual(a["text_fail_flags"], "the reply was empty or only broken characters, so the model did not run correctly here")
        self.assertIsNone(a["prefill"])              # no metric of a failed run survives
        self.assertIsNone(a["mem"])
        self.assertEqual(a["campaign"], "results/raw/2026-10-06-fixture-android")

    def test_partial_failure_pools_the_rest(self):
        a = arm_row(session([30.0, 30.0, 10.0], [31.0, 31.0, 9.0], ["PASS", "PASS", OFF]))
        self.assertEqual(a["cold_median"], 30.0)
        self.assertEqual(a["cold_n"], 1)
        self.assertEqual(a["warm"], 31.0)            # median of 31.0 / 31.0; the failed 9.0 is out
        self.assertEqual(a["warm_n"], 2)
        self.assertEqual((a["n"], a["text_fail_n"], a["text_checked_n"]), (3, 2, 5))
        # two warm iterations fail with different flags: the flags are the union, the
        # pools are the runs left (warm 20.0; cold 21.0 / 22.0)
        mixed = session([20.0, 21.0, 22.0], [20.0, 21.0, 22.0], ["PASS"] * 3)
        mixed[-1]["text_check"] = "FAIL:text-empty-or-degenerate"
        mixed[-3]["text_check"] = "FAIL:reply-without-its-prompt"
        a = arm_row(mixed)
        self.assertEqual(a["text_fail_flags"], "the prompt did not reach the model, the reply was empty or only broken characters, so the model did not run correctly here")
        self.assertEqual((a["warm"], a["warm_n"], a["cold_median"], a["cold_n"]), (20.0, 1, 21.5, 2))

    def test_a_summary_without_the_column_and_an_unchecked_cell(self):
        rows = session([30.0, 30.0, 31.0], [31.0, 31.0, 32.0], [""] * 3)
        a = arm_row(rows)
        b = arm_row([{k: v for k, v in r.items() if k != "text_check"} for r in rows])
        self.assertEqual(a, b)                       # pre-2026-10-06 summaries read the same
        self.assertEqual((a["text_fail_n"], a["text_checked_n"], a["text_fail_flags"]), (0, 0, ""))
        self.assertEqual(a["cold_median"], 30.5)


class FileMadeForTheGpu(unittest.TestCase):
    """A number of LiteRT-LM on a CPU says so where the page of its model names the file for the GPU (render_leaderboard.FOR_THE_GPU)."""
    WRONG, RIGHT = (f"litert-community_LFM3-1.7B-LiteRT_LFM3-1.7B_mixed_int4_{x}ekv2048.litertlm" for x in ("gpu_", ""))
    SAID = "ran with the file made for the GPU"

    def rows(self, file, runtime="litert-lm-cpu"):
        return [dict(r, model_file=file) for r in session([30.0] * 3, [31.0] * 3, ["PASS"] * 3, runtime=runtime)]

    def test_the_words_stand_beside_the_number(self):
        both = "litert-community_Hy-MT3-1.8B_Hy-MT3-1.8B_int8_gpu_composite_v0200.litertlm"
        for file, runtime, said in ((self.WRONG, "litert-lm-cpu", self.SAID), ("LFM3-1.7B_mixed_int4_gpu_ekv2048.litertlm", "litert-lm-cpu", self.SAID),
                                    (self.WRONG, "litert-lm-cpu-xnnpack", self.SAID), (self.WRONG, "litert-lm-gpu", ""),
                                    (self.RIGHT, "litert-lm-cpu", ""), (both, "litert-lm-cpu", ""), ("", "litert-lm-cpu", "")):
            with self.subTest(file=file, runtime=runtime):
                a = arm_row(self.rows(file, runtime))
                self.assertEqual([render_leaderboard.beside_words(a, side) for side in ("cold", "warm")], [said] * 2)

    def test_some_of_the_runs(self):
        self.assertEqual(render_leaderboard.file_words(self.rows(self.WRONG)[:2] + self.rows(self.RIGHT)[:1]), "2 of 3 runs " + self.SAID)

    def test_the_number_keeps_its_order(self):
        """The words are no reason against an order: with them and without them the same is said of the number."""
        wrong, right = (arm_row(self.rows(file)) for file in (self.WRONG, self.RIGHT))
        for a in (wrong, right):
            self.assertEqual((a["cold_told"], a["cold_stopped"], a["cold_median"]), ("", "", 30.0))
            self.assertEqual(render_leaderboard.held_back("android", "long-context-1024-gen256", ("litert-lm-cpu", a), "decode_tps"), [])

    def test_every_stored_file_is_known(self):
        """A file with "gpu" in its name behind a CPU run is in one of the two lists: whoever adds one reads the model's page first."""
        lists = render_leaderboard.FOR_THE_GPU + render_leaderboard.FOR_BOTH
        with open(os.path.join(build_summary.ROOT, "results", "summary", "device-runs.csv"), newline="", encoding="utf-8") as fh:
            stored = {os.path.basename(r["model_file"]) for r in csv.DictReader(fh) if r["runtime"].startswith("litert-lm-cpu")}
        self.assertEqual({f for f in stored if "gpu" in f.lower() and not bench_common.file_is(f, lists)}, set())

    def test_cpu_file_labels_without_a_stored_run(self):
        for name, expected in (
                ("MiniCPM-OCR-1.0-VL_int8_gpu_composite_v0200.litertlm", self.SAID),
                ("Qwen3.5-2B_int8_fp16_gpu_composite_v0200.litertlm", self.SAID),
                ("Qwen3.5-4B_mixed_int4_fp16_gpu_composite_v0200.litertlm", self.SAID),
                ("Hy-MT3-1.8B_int8_gpu_composite_v0200.litertlm", "")):
            with self.subTest(name=name):
                self.assertEqual(render_leaderboard.file_words(self.rows(name)), expected)

    def test_no_list_runs_such_a_file_on_a_cpu(self):
        """Only explicit same-file comparisons measure a GPU file on the CPU."""
        from ynnpack_onoff import LIST
        found = set()
        for path in pathlib.Path(build_summary.ROOT, "matrices").glob("*.cells"):
            for line in path.read_text(encoding="utf-8").splitlines():
                words = line.split()
                if words[1:2] == ["litert-lm"] and "backend=cpu" in words:
                    file = next((w[5:] for w in words if w.startswith("file=")), words[2].split("/")[-1] + ".litertlm")
                    if any(name.endswith(os.path.basename(file)) for name in render_leaderboard.FOR_THE_GPU):
                        found.add(path.name)
        self.assertEqual({name for name in found if not LIST.fullmatch(name)},
                         {"catalog-x13-gpu-vs-cpu-s26.cells", "catalog-x13-gpu-vs-cpu-pixel8a.cells"})


class ModelsWithoutARow(unittest.TestCase):
    def test_one_line_names_every_listed_model_that_has_no_row(self):
        import model_list
        listed = {"models": [{"name": "Shown", "files": [{"repo": "org/shown"}]},
                             {"name": "Absent", "files": [{"repo": "org/absent"}]},
                             {"name": "Gone", "files": [{"repo": "org/gone"}], "retired": "2026-01-01"}]}
        with patch.object(model_list, "load", return_value=listed):
            self.assertEqual(render_dashboard.no_row_line([{"model_id": "org/shown/Q4_K_M"}]),
                             "No row on this page for 1 of the 2 models in models/tracked-models.json: Absent")
            self.assertIsNone(render_dashboard.no_row_line([{"model_id": "org/shown"}, {"model_id": "org/absent"}]))

    def test_a_model_that_leaves_the_model_list_leaves_the_rows_too(self):
        import model_list
        listed = model_list.load()
        self.assertEqual(model_list.coverage(listed), [])
        cells = render_dashboard.DEFAULT_CELLS
        with open(os.path.join(render_dashboard.ROOT, cells)) as fh:
            ids = {line.split()[2] for line in fh if line.strip() and not line.startswith("#")}
        left = next(m for m in listed["models"] if any(model_list.covers(m, model_id) for model_id in ids))
        listed["models"].remove(left)
        self.assertIn(os.path.basename(cells), " ".join(model_list.coverage(listed)))


class LeaderboardColumns(unittest.TestCase):
    """Every speed, time and memory column of LEADERBOARD.md is the median of its session's runs, never one launch."""
    def rows(self, platform, runtime, model_id):
        """Three launches, a cold and a warm pass each. The median is the middle launch: neither the first, the last nor the mean."""
        out = []
        for i, (cold, warm, prompt, first, memory) in enumerate(
                ((30, 52, 300, 90, 800), (21, 51, 210, 50, 700), (10, 50, 100, 20, 500))):
            for n, speed in enumerate((cold, warm)):
                out.append(dict(row(speed, n == 0, "", False, runtime, model_id, 2 * i + n), platform=platform,
                                task=render_leaderboard.HEADLINE_TASK, device=f"FIXTURE-{platform}", prefill_tps=str(prompt),
                                ttft_ms=str(first), mem_resident_median_mb=str(memory)))
        return out

    def test_a_phone_lists_each_file_of_a_model_collection(self):
        repo = "org/collection"
        files = ("Qwen3-1.7B-Q4_0.gguf", "Qwen3-1.7B-Q8_0.gguf", "Qwen3-4B-Q4_0.gguf")
        rows = [dict(r, model_file=file, decode_tps=str(speed))
                for file, speed in zip(files, (31, 24, 12)) for r in self.rows("android", "llama.cpp", repo)]
        with patch.object(render_leaderboard, "load", lambda name: rows if name == "device-runs.csv" else []):
            text = render_leaderboard.generate()
        shown = [line for line in text.splitlines() if f"`{repo}`" in line]
        self.assertEqual(len(shown), 3)
        self.assertIn("**Qwen 3 1.7B**", text)
        self.assertIn("| Qwen 3 4B |", text)
        for speed in ("31.0", "24.0", "12.0"):
            self.assertTrue(any(speed in line for line in shown), shown)

    def test_model_names_survive_two_files_in_one_slot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "models.cells")
            with open(path, "w") as fh:
                for name in ("Qwen3-1.7B/a", "Qwen3-1.7B/b", "Qwen3-4B/c"):
                    fh.write(f"android llama.cpp org/collection short-chat file={name}.gguf\n")
            cells = render_dashboard.load_cells(path)
        self.assertEqual([c["model"] for c in cells], ["Qwen 3 1.7B", "Qwen 3 1.7B", "Qwen 3 4B"])

    def test_the_cold_column_is_the_median_of_three_launches(self):
        rows = [r for platform, runtime, model_id in (
            ("android", "litert-lm-gpu", "org/two"), ("android", "litert-lm-cpu", "org/two"), ("android", "litert-lm-gpu", "org/one"),
            ("mac", "mlx-swift", "org/two"), ("mac", "llama.cpp", "org/two"), ("mac", "mlx-swift", "org/one"))
            for r in self.rows(platform, runtime, model_id)]
        with patch.object(render_leaderboard, "load", lambda name: rows if name == "device-runs.csv" else []):
            text = render_leaderboard.generate()
        self.assertIn("cold = median of the session's cold runs", text)
        tables = [[c.strip() for c in line.split("|")[1:-1]] for line in text.splitlines() if line.startswith("|") and "`org/" in line]
        both, single = [t for t in tables if len(t) == 12], [t for t in tables if len(t) == 8]
        self.assertEqual((len(both), len(single)), (4, 2))
        for t in both:      # warm, cold, prompt, first token, memory
            self.assertEqual([t[i].split()[0] for i in (4, 5, 7, 8, 9)], ["51.0", "21.0", "210.0", "50.0", "700.0"], t)
        for t in single:
            self.assertEqual([t[i].split()[0] for i in (5, 6)], ["51.0", "21.0"], t)

    def test_a_row_without_a_counted_launch_says_why(self):
        """LEADERBOARD.md shows the middle of the launches that did not count with the note, and never a dash without a word."""
        rows = {arm: [dict(r, first_ever="", cpu_capped="false") for r in self.rows("android", arm, "org/two")] for arm in ("litert-lm-cpu", "litert-lm-gpu", "llama.cpp", "executorch-xnnpack")}
        for r in rows["litert-lm-cpu"]:
            r.update(cpu_capped="true", cpu_cap_drop_pct="40.0")
        for r in rows["litert-lm-gpu"]:
            r["first_ever"] = "True"
        for r in rows["llama.cpp"]:
            r["text_check"] = OFF
        with patch.object(render_leaderboard, "load", lambda name: sum(rows.values(), []) if name == "device-runs.csv" else []):
            text = render_leaderboard.generate()
        line = {arm: next(row for row in text.splitlines() if row.startswith(f"| {arm} (")) for arm in rows}
        for arm, cold, words in (("litert-lm-cpu", "21.0", "⚠ the clock's ceiling fell by more than 15 % during these launches, no order"),
                                 ("litert-lm-gpu", "21.0", "⚠ each of these launches also built the engine's file cache, no order"),
                                 ("llama.cpp", "—", "✕ left out: the reply was empty or only broken characters, so the model did not run correctly here (6 of 6 runs)"), ("executorch-xnnpack", "21.0", "")):
            self.assertEqual(line[arm].split("|")[6].split()[0], cold, arm)
            self.assertIn(words, line[arm])
        self.assertNotIn("no order", line["executorch-xnnpack"])

    def test_every_row_names_its_place_and_the_places_stand_apart(self):
        """The CPU's 90 is the best number of the table and stands below the GPU's 40: numbers of two places are in no order."""
        speeds = {"litert-lm": 50, "mlx-swift": 40, "executorch-xnnpack": 90, "litert-lm-cpu": 30, "core-ai-ane": 70}
        rows = [dict(r, decode_tps=str(speeds[arm])) for arm in speeds for r in self.rows("mac", arm, "org/two")]
        rows += [r for arm in ("llama.cpp", "litert-lm-npu") for r in self.rows("android", arm, "org/two")] + self.rows("ios", "llama.cpp-cpu", "org/two")
        with patch.object(render_leaderboard, "load", lambda name: rows if name == "device-runs.csv" else []):
            text = render_leaderboard.generate()
        self.assertEqual([[c.strip() for c in line.split("|")[1:3]][len(line.split("|")) < 13] for line in text.splitlines() if "`org/two`" in line], [
            "litert-lm (GPU)", "mlx-swift (GPU)", "executorch-xnnpack (CPU)", "litert-lm-cpu (CPU)", "core-ai-ane (Neural Engine)",
            "llama.cpp-cpu (CPU)", "llama.cpp (CPU)", "litert-lm-npu (NPU)"])

    def test_mlx_is_named_by_its_package_while_only_one_has_rows(self):
        for arms, said in ((("mlx-swift", "llama.cpp"), True), (("mlx-swift", "mlx-lm"), False), (("mlx-swift", "mlx-lm v0.33.0"), False), (("llama.cpp",), False)):
            rows = [r for arm in arms for r in self.rows("mac", arm, "org/two")]
            with patch.object(render_leaderboard, "load", lambda name: rows if name == "device-runs.csv" else []):
                text = render_leaderboard.generate()
                self.assertEqual("The tables below show no measurements from its Python package (mlx-lm)." in text, said, arms)
                self.assertEqual("two forms of one runtime" in text, len({arm.split(" ")[0] for arm in arms} & {"mlx-swift", "mlx-lm"}) == 2, arms)

    def test_the_guides_say_what_has_no_row_only_while_that_is_so(self):
        """The tables lose the sentence on MLX's Python package by themselves (mlx_words). These three pages are written by hand."""
        rows = any(r["runtime"].split(" ")[0] == "mlx-lm" for r in render_leaderboard.load("device-runs.csv"))
        for name in ("README.md", "docs/compare.md", "docs/weekly-on-your-mac.md"):
            with open(os.path.join(render_leaderboard.ROOT, name), encoding="utf-8") as fh:
                said = "(mlx-lm) is in this repository yet" in " ".join(fh.read().split())
            self.assertFalse(said and rows, f"{name}: there are rows of mlx-lm now, so take out the sentence that says there are none")

    def test_the_charts_print_the_same_number(self):
        with patch.dict(sys.modules, {"matplotlib": MagicMock(), "matplotlib.pyplot": MagicMock()}), patch("os.makedirs"):
            sys.modules.pop("generate_charts", None)
            import generate_charts
            sys.modules.pop("generate_charts", None)
            rows = [dict(r, device=generate_charts.DEV["android"]) for r in self.rows("android", "litert-lm-gpu", "org/one")]
            other = [dict(r, device="Other phone") for r in rows]
            self.assertEqual(generate_charts.cell_num(other, "android", "litert-lm-gpu", "org/one"), "—")
            self.assertEqual(generate_charts._cell_line(rows, "blue", "LiteRT", "android", "litert-lm-gpu", "org/one")[1], "21.0")
            self.assertEqual(generate_charts.cell_num(rows, "android", "litert-lm-gpu", "org/one"), "21.0")
            for plat, field in (("android", "cold_median"), ("mac", "warm")):      # the mark stands where LEADERBOARD.md has it: at the number that orders are read from
                a = {"cold_median": 40.0, "warm": 40.0, "shown_ranges": {"decode_tps": [30.0, 60.0, 3]}, "task": "short-chat"}
                with patch.object(generate_charts, "cell", lambda *key: a):
                    marked = [f for f in ("cold_median", "warm") if generate_charts._cell_line([], "blue", "LiteRT", plat, "litert-lm-gpu", "org/one", f)[2].endswith("⚠ runs 30.0 to 60.0")]
                self.assertEqual(marked, [field])


class SummaryColumn(unittest.TestCase):
    def test_a_session_that_does_not_count_says_why(self):
        with tempfile.TemporaryDirectory() as root:
            for name, text in (("no", '{"admitted": false, "reason": "too  slow"}'), ("silent", '{"admitted": false}'), ("blank", '{"admitted": false, "reason": " "}'), ("yes", '{"admitted": true}'), ("broken", "{")):
                os.makedirs(os.path.join(root, name, "app-path-android"))
                with open(os.path.join(root, name, "SESSION.json"), "w", encoding="utf-8") as fh:
                    fh.write(text)
            got = {name: build_summary.session_rejected_of(os.path.join(root, name, "app-path-android", "run.json"), {})
                   for name in ("no", "silent", "blank", "yes", "broken", "absent")}
        self.assertEqual(got, {"no": "too slow", "silent": "no reason given", "blank": "no reason given", "yes": None, "broken": None, "absent": None})

    def test_text_check_column_three_values(self):
        records = {
            "pass.json": {"textCheck": {"status": "PASS", "flags": []}},
            "fail.json": {"textCheck": {"status": "FAIL", "flags": ["text-empty-or-degenerate",
                                                                    "text-off-task-screen"]}},
            "unchecked.json": {},
        }
        with tempfile.TemporaryDirectory(prefix="render-rules-summary-") as tmp:
            folder = os.path.join(tmp, "results", "raw", "2026-10-06-fixture-android", "app-path-android")
            os.makedirs(folder)
            for i, (name, cond) in enumerate(records.items()):
                with open(os.path.join(folder, name), "w") as fh:
                    json.dump({"schemaVersion": 1, "id": f"fixture-{i}", "runtime": "litert-lm-gpu",
                               "timestamp": f"2026-10-06T06:0{i}:00Z", "task": "long-context-1024-gen256",
                               "model": {"id": "org/model"},
                               "device": {"systemName": "Android", "modelIdentifier": "FIXTURE-PHONE"},
                               "conditions": {"contextTokens": 2048, **cond},
                               "metrics": {"decodeTokensPerSecond": 25.0, "coldRun": True}}, fh)
            # a record whose conditions is not a dict reads as unchecked, never crashes
            with open(os.path.join(folder, "odd.json"), "w") as fh:
                json.dump({"id": "fixture-odd", "timestamp": "2026-10-06T06:09:00Z", "conditions": None,
                           "metrics": {"decodeTokensPerSecond": 1.0}}, fh)
            out = os.path.join(tmp, "summary")
            os.makedirs(out)
            with patch.object(build_summary, "ROOT", tmp), patch.object(build_summary, "OUT", out):
                path, n = build_summary.build_device()
            with open(path, newline="") as fh:
                got = list(csv.DictReader(fh))
                fh.seek(0)
                header = next(csv.reader(fh))
        self.assertEqual(n, 4)
        # appended: every earlier column keeps its place (text_check, then the CPU cap pair,
        # then backend_registered, then the cap's drop, then memory, then initial cap drop, then the run's flags,
        # then the llama-bench repetition, the times of single steps and the place of the launch)
        self.assertEqual(header, FIELDS + CPU_FIELDS + BACKEND_FIELDS + DROP_FIELDS + MEMORY_FIELDS + CAP_START_FIELDS
                         + ["run_flags"] + BENCH_FIELDS + ["model_sha256", "model_disk_mb", "model_bytes", "mem_peak_since_start_mb", "mem_way", "mem_state"] + FIRST_STEP_FIELDS
                         + PASS_FIELDS + STATE_FIELDS + BESIDE_FIELDS + SETUP_FIELDS + GPU_MEMORY_FIELDS
                         + LIBRARY_FIELDS + LENGTH_FIELDS + WORD_FIELDS + ["session_rejected"] + CACHE_FIELDS + BEFORE_FIELDS + SETTINGS_FIELDS
                         + FIRST_TOKEN_FIELDS + REPLY_FIELDS + QUESTION_FIELDS + ["beside"] + REPEAT_FIELDS + ["source_record"] + SYSTEM_FIELDS)
        by_name = {os.path.basename(r["source"]): r["text_check"] for r in got}
        self.assertEqual(by_name, {"pass.json": "PASS",
                                   "fail.json": "FAIL:text-empty-or-degenerate",
                                   "unchecked.json": "", "odd.json": ""})

    def test_cpu_cap_drop_reads_the_engines_cpus(self):
        # cpu_cap_drop_of: the largest fall over the policies of the engine's CPUs, in
        # run_cell.cpu_conditions's order (allowed list, else launch mask, else every CPU)
        freq = {"policy0": {"min": 1500, "hw": 1800, "cpus": "0-3"},
                "policy4": {"min": 2160, "hw": 2400, "cpus": "4-7"},
                "policy8": {"min": 3000, "hw": 3000, "cpus": "8"}}

        def drop(**cond):
            return build_summary.cpu_cap_drop_of({"conditions": dict(cpuMaxFreqMHz=freq, **cond)})
        self.assertEqual(drop(cpusAllowedList="4-7"), "10.0")              # policy0's 16.7 is not the engine's
        self.assertEqual(drop(cpusAllowedList="0-8"), "16.7")
        self.assertEqual(drop(cpusAllowedList="8"), "0.0")                 # read, none of the engine's fell
        self.assertEqual(drop(cpuAffinity="taskset f0"), "10.0")           # no allowed list: the launch mask
        self.assertEqual(drop(cpuAffinity="none"), "16.7")                 # neither: every CPU
        self.assertEqual(drop(), "16.7")
        # flagged, but the last allowed list shows no fall (the runner flags against every list
        # it read): the fall over every policy
        self.assertEqual(drop(cpusAllowedList="8", protocolFlags=["cpu-capped"]), "16.7")
        self.assertEqual(build_summary.cpu_cap_drop_of({"conditions": {"exitCode": 0}}), "")   # not read
        self.assertEqual(build_summary.cpu_cap_drop_of({"conditions": None}), "")


class Dashboard(unittest.TestCase):
    CELLS = ("android litert-lm org/model long-context-1024-gen256 backend=gpu context-tokens=2048\n"
             "android litert-lm org/model long-context-1024-gen256 backend=cpu context-tokens=2048\n"
             "android llama.cpp org/gguf long-context-1024-gen256 context-tokens=2048\n"
             "android litert-lm org/other long-context-1024-gen256 backend=gpu context-tokens=2048 "
             "exclude=fixture-reason\n")

    def render(self, extra_cells="", extra_rows=(), rejected=()):
        rows = (session([25.7, 25.5, 26.0], [25.7, 26.1, 26.0], [OFF] * 3)
                + session([30.0, 30.0, 10.0], [31.0, 31.0, 9.0], ["PASS", "PASS", OFF], runtime="litert-lm-cpu")
                + [row(19.4, True, "", False, "llama.cpp", "org/gguf", m) for m in (40, 41, 42)]
                + session([5.0, 5.0, 5.0], [5.0, 5.0, 5.0], [OFF] * 3, model_id="org/other")
                + list(extra_rows))
        tmp = tempfile.TemporaryDirectory(prefix="render-rules-dashboard-")
        self.addCleanup(tmp.cleanup)
        summary = os.path.join(tmp.name, "device-runs.csv")
        with open(summary, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS + CPU_FIELDS + BACKEND_FIELDS + DROP_FIELDS)
            w.writeheader()
            w.writerows(rows)
        cells = os.path.join(tmp.name, "fixture.cells")
        with open(cells, "w") as fh:
            fh.write(self.CELLS + extra_cells)
        for campaign in rejected:
            os.makedirs(os.path.join(tmp.name, campaign))
            with open(os.path.join(tmp.name, campaign, "SESSION.json"), "w") as fh:
                json.dump({"admitted": False}, fh)
        with patch.object(render_dashboard, "SUMMARY_CSV", summary), \
             patch.object(render_dashboard, "ROOT", tmp.name), \
             patch.object(render_dashboard_html, "SUMMARY_CSV", summary):
            out, _ = render_dashboard.build(cells, os.path.join(tmp.name, "no-schedule.json"), 10, TODAY)
            md = render_dashboard.render_md(out, cells, 10, TODAY)
            jcells = json.loads(json.dumps(out))
            history = render_dashboard_html.history_rows(jcells)
            page = render_dashboard_html.render(jcells, {}, "2026-10-06T00:00:00", 10, history, False, "")
        return {(c["arm"], c["model_id"]): c for c in out}, md, history, page

    def test_helper_grid_has_its_own_marks_and_scale(self):
        line = self.CELLS.splitlines()[0]
        extra = [row(speed, runtime="litert-lm-gpu-drafter-" + mode) for mode, speed in (("off", 30), ("on", 60))]
        plain, _, _, alone = self.render()
        cells, md, _, page = self.render(f"{line} drafter=off\n{line} drafter=on\n", extra)
        self.assertEqual([cells[k]["state_mark"] for k in plain], [c["state_mark"] for c in plain.values()])
        self.assertEqual(page.split('<table class="grid">')[1].split("</table>")[0],
                         alone.split('<table class="grid">')[1].split("</table>")[0])
        for text, heading in ((md, "### "), (page, "<h3>")):
            ordinary, helpers = text.split(heading + "With and without a helper model")
            self.assertNotIn("-drafter-", ordinary.split(heading)[-1])
            self.assertIn("-drafter-on", helpers)
            self.assertIn("-drafter-off", helpers)

    def test_a_model_outside_the_lists_makes_no_cell(self):
        out, *shown = self.render(extra_rows=session([7.5, 7.5, 7.5], [7.5, 7.5, 7.5], ["PASS"] * 3, model_id="org/unlisted"))
        self.assertEqual({model_id for _, model_id in out}, {"org/model", "org/gguf", "org/other"})
        self.assertNotIn("unlisted", str(shown))

    def test_status_text_fail_and_the_partial_cell(self):
        out, md, history, page = self.render()
        gpu = out[("litert-lm-gpu", "org/model")]
        self.assertEqual(gpu["status"], "text-fail")
        self.assertEqual(gpu["reason"], "not counted: the reply was empty or only broken characters, so the model did not run correctly here (5 of 5 runs)")
        self.assertIsNone(gpu["decode_tps"])
        self.assertEqual((gpu["n"], gpu["text_fail"]), (0, "5/5"))
        self.assertEqual(gpu["campaign"], "results/raw/2026-10-06-fixture-android")
        cpu = out[("litert-lm-cpu", "org/model")]
        self.assertEqual((cpu["status"], cpu["decode_tps"], cpu["n"], cpu["text_fail"]),
                         ("measured", 30.0, 1, "2/5"))
        llama = out[("llama.cpp", "org/gguf")]
        self.assertEqual((llama["status"], llama["decode_tps"], llama["text_fail"]), ("measured", 19.4, ""))
        # an exclude= cell keeps its structural reason; the text rule never re-labels it
        self.assertEqual(out[("litert-lm-gpu", "org/other")]["status"], "excluded")

        self.assertIn("— (not counted: the reply was empty or only broken characters, so the model did not run correctly here (5 of 5 runs))", md)
        self.assertIn("2 of 4 cells measured, 1 excluded with a reason, 1 failed the text check", md)
        self.assertIn("not counted: the reply was empty or only broken characters, so the model did not run correctly here (5 of 5 runs)", page)
        self.assertNotIn("25.7", md.split("### ")[1].split("<details>")[0])   # the rate never shows
        # history: no row for the session the text check emptied, "k/N" on the kept one
        self.assertEqual({(h["arm"], h["model_id"]): h["text_fail"] for h in history},
                         {("litert-lm-cpu", "org/model"): "2/5", ("llama.cpp", "org/gguf"): ""})

    def test_a_release_measured_beside_the_pin_never_fills_the_pinned_cell(self):
        task, line = "long-context-1024-gen256", "android litert-lm org/new long-context-1024-gen256 backend=gpu context-tokens=2048"
        rows = [row(20.0, model_id="org/new", minute=m) for m in range(3)]
        for m, r in enumerate([row(90.0, model_id="org/new", minute=10 + m) for m in range(3)]):
            # after the pinned runs, in the same session, by its GPU build
            r.update(engine_version="v0.18.0",
                     source=f"{r['campaign']}/app-path-android/litert-lm-gpu_org_new_{task}__besidev0.18.0__ctx2048_t{m}.json")
            rows.append(r)
        beside = f"{line} engine-build=v0.18.0-pregpu beside=v0.18.0\n"
        for extra, want in ((line + "\n" + beside, {"litert-lm-gpu": 20.0, "litert-lm-gpu v0.18.0": 90.0}),
                            (line + "\n", {"litert-lm-gpu": 20.0})):    # the pin has moved, or the line is gone
            out = self.render(extra, rows)[0]
            self.assertEqual({arm: c["decode_tps"] for (arm, model), c in out.items() if model == "org/new"}, want)
        # the leaderboard's lines too
        page = [dict(r, task=render_leaderboard.HEADLINE_TASK, source=r["source"].replace(task, render_leaderboard.HEADLINE_TASK))
                for r in rows]
        for claims, seen in (({("android", "litert-lm-gpu", "org/new"): [("v0.18.0", {})]}, True), ({}, False)):
            with patch.object(render_leaderboard, "load", lambda name: page if name == "device-runs.csv" else []), \
                 patch.object(render_leaderboard, "beside_tags", lambda claims=claims: (claims, {})):
                text = render_leaderboard.generate()
            self.assertEqual(("90.0" in text, "20.0" in text), (seen, True))

    def test_a_changed_context_changes_over_on_each_device_by_itself(self):
        task = "short-chat"
        line = f"ios litert-lm org/moved {task} context-tokens=2048 context-was=672\n"

        def runs(decode, context, campaign, device):
            return [dict(row(decode, cold, model_id="org/moved", runtime="litert-lm", minute=m, campaign=f"results/raw/{campaign}"),
                         platform="ios", task=task, context_tokens=context, device=device, timestamp=f"{campaign[:10]}T06:{m:02d}:00Z")
                    for m, cold in enumerate((True, False, False))]
        rows = [*runs(20.0, "672", "2026-10-03-one-ios", "PHONE-1"), *runs(30.0, "672", "2026-10-04-two-ios", "PHONE-2")]
        again = [runs(25.0, "2048", "2026-10-05-one-ios", "PHONE-1"), runs(35.0, "2048", "2026-10-06-two-ios", "PHONE-2")]
        for more, want in (([], {"PHONE-1": (20.0, "672"), "PHONE-2": (30.0, "672")}),
                           (again[0], {"PHONE-1": (25.0, "2048"), "PHONE-2": (30.0, "672")}),
                           (again[1], {"PHONE-1": (20.0, "672"), "PHONE-2": (35.0, "2048")}),
                           (again[0] + again[1], {"PHONE-1": (25.0, "2048"), "PHONE-2": (35.0, "2048")})):
            with self.subTest(want):
                _, _, history, page = self.render(line, rows + more)
                self.assertEqual({h["device"]: (h["decode_tps"], h["context_tokens"]) for h in history if h["model_id"] == "org/moved"}, want)
                self.assertEqual({f"ctx {c}" in page for _, c in want.values()}, {True})
        # a row that runs no more: a reason that keeps the last number keeps it with the older allocation too, another reason leaves none
        for why, want in (("another-public-file-of-this-model-runs-here", {"PHONE-1": (20.0, "672"), "PHONE-2": (30.0, "672")}),
                          ("ple-bundle-needs-engine-patch", {})):
            with self.subTest(why):
                _, _, history, _ = self.render(line.replace("\n", f" exclude={why}\n"), rows)
                self.assertEqual({h["device"]: (h["decode_tps"], h["context_tokens"]) for h in history if h["model_id"] == "org/moved"}, want)

    def test_a_changed_context_keeps_the_older_number_until_the_new_one_is_in(self):
        task = "long-context-1024-gen256"
        line = f"android litert-lm org/moved {task} backend=gpu context-tokens=4096"

        def runs(decode, context, campaign, text=""):
            return [dict(row(decode, model_id="org/moved", minute=m, campaign=f"results/raw/{campaign}", text_check=text),
                         context_tokens=context, timestamp=f"{campaign[:10]}T06:{m:02d}:00Z") for m in range(3)]
        before, after = runs(20.0, "2048", "2026-10-04-older-android"), runs(50.0, "4096", "2026-10-05-newer-android")
        failed, later = runs(50.0, "4096", "2026-10-05-newer-android", OFF), runs(60.0, "4096", "2026-10-06-third-android", OFF)
        beside = [dict(r, engine_version="v0.18.0", source=f"{r['campaign']}/app-path-android/litert-lm-gpu_org_moved_{task}"
                                                           f"__besidev0.18.0__ctx4096_t{m}.json") for m, r in enumerate(after)]
        older, newer = ("measured", 20.0, "2048"), ("measured", 50.0, "4096")
        for name, extra, rows, rejected, want in (
                ("not measured again yet", " context-was=2048", before, (), older),
                ("the text check left no number", " context-was=2048", before + failed, (), older),
                ("the session was not admitted", " context-was=2048", before + after, ("results/raw/2026-10-05-newer-android",), older),
                ("a newer release ran beside it", " context-was=2048", before + beside, (), older),
                ("measured again", " context-was=2048", before + after, (), newer),
                ("and again, without a number", " context-was=2048", before + after + later, (), ("text-fail", None, "4096")),
                ("without the option the row is empty at once", "", before, (), ("missing", None, "4096"))):
            with self.subTest(name):
                out, _, history, _ = self.render(f"{line}{extra}\n", rows, rejected)
                c = out[("litert-lm-gpu", "org/moved")]
                self.assertEqual((c["status"], c["decode_tps"], c["context_tokens"]), want)
                self.assertEqual({(h["decode_tps"], h["context_tokens"]) for h in history if h["model_id"] == "org/moved"},
                                 {want[1:]} if want[1] else {newer[1:]} if want[0] == "text-fail" else set())

    def test_context_was_needs_another_context(self):
        for opts, good in (("context-tokens=2048 context-was=672", True), ("context-was=672", False),
                           ("context-tokens=2048 context-was=2048", False), ("context-tokens=2048 context-was=0", False),
                           ("context-tokens=2048 context-was=672 beside=v0.18.0", False)):
            with self.subTest(opts), tempfile.TemporaryDirectory(prefix="render-rules-context-") as tmp:
                path = os.path.join(tmp, "one.cells")
                with open(path, "w") as fh:
                    fh.write(f"ios litert-lm org/model short-chat {opts}\n")
                errors = [e for e in validate_cells.validate_file(path)[0] if "context-was" in e]
                self.assertEqual(not errors, good, errors)

    def test_a_llama_cpp_gpu_build_beside_the_pin_has_a_cell_of_its_own(self):
        task, line = "long-context-1024-gen256", "android llama.cpp org/gguf long-context-1024-gen256 backend=gpu file=g.gguf engine-build="
        rows = [row(20.0, runtime="llama.cpp-gpu", model_id="org/gguf", minute=m) for m in range(3)]
        rows += [row(90.0, runtime="llama.cpp-gpu", model_id="org/gguf", minute=10 + m) for m in range(3)]
        for m, r in enumerate(rows):
            new = m > 2
            r.update(engine_version="b300-snapdragon" if new else "b100-snapdragon", task=task, model_file="g.gguf",
                     source=f"{r['campaign']}/app-path-android/llama.cpp-gpu_org_gguf_{task}{'__besideb300' if new else ''}_t{m}.json")
        # runs of the new build that no line beside asked for: not the pinned build's numbers either
        rows += [dict(rows[-1], timestamp=rows[-1]["timestamp"].replace(":12:", f":2{m}:"),
                      source=rows[0]["source"].replace("_t0.", f"_t9{m}.")) for m in range(4)]
        cells = f"{line}b100-snapdragon\n{line}b300-snapdragon beside=b300\n"
        out = self.render(cells, rows)[0]
        self.assertEqual({arm: c["decode_tps"] for (arm, model), c in out.items() if arm.startswith("llama.cpp-gpu")},
                         {"llama.cpp-gpu": 20.0, "llama.cpp-gpu b300": 90.0})
        claims = {("android", "llama.cpp-gpu", "org/gguf"): [("b300", {}), ("b200", {})]}
        self.assertEqual([render_leaderboard.beside_label(r, "android", (claims, {})) for r in (rows[0], rows[-1])],
                         ["llama.cpp-gpu", "llama.cpp-gpu b300"])

    def test_a_release_beside_the_pin_on_a_machine_of_its_own_never_fills_the_pinned_cell(self):
        for platform, options, build in (("windows", "context-tokens=2048", "{}-win-cpu-x64"), ("linux", f"file=m.gguf revision={'a' * 40}", "{}")):
            line = f"{platform} llama.cpp org/new short-chat {options}"
            rows = []
            for n, (rate, tag, name) in enumerate([(20.0, "b13368", "")] * 3 + [(90.0, "b99999", "__besideb99999")] * 3):
                r = row(rate, runtime="llama.cpp", model_id="org/new", minute=n, campaign=f"results/raw/2026-10-06-fixture-{platform}")
                # the Windows column counts cold runs, the Linux column warm ones
                rows.append(dict(r, platform=platform, device=f"FIXTURE-{platform}", task="short-chat", model_file="m.gguf",
                                 engine_version=build.format(tag), cold_run=str(platform == "windows"),
                                 source=f"{r['campaign']}/llama.cpp_org_new_short-chat{name}.jsonl"))
            for extra, want in ((f"{line}\n{line} beside=b99999\n", {"llama.cpp": 20.0, "llama.cpp b99999": 90.0}),
                                (line + "\n", {"llama.cpp": 20.0})):    # the pin has moved, or the line is gone
                with self.subTest(platform=platform, beside="beside" in extra):
                    out = self.render(extra, rows)[0]
                    self.assertEqual({arm: c["decode_tps"] for (arm, model), c in out.items() if model == "org/new"}, want)

    def pinned(self, tag):
        """The registry of a tree with every pin on this release."""
        lock = {"arms": {"litert-lm": {block: {"tag": tag} for block in ("mac", "ios", "android")}, "llama.cpp": {"tag": tag},
                         "mlx-swift-lm": {"revision": "a" * 40}}}
        pins = {f"{platform}_pins": {"litert-lm": tag, "llama.cpp": tag} for platform in ("android", "windows")}
        render_leaderboard._pin.cache_clear()
        self.addCleanup(render_leaderboard._pin.cache_clear)
        return patch.object(version_pins, "on_disk", lambda *_: (pins, lock))

    def test_a_pin_that_goes_back_takes_the_pinned_row_with_it(self):
        def runs(platform, runtime, *days):
            return [dict(row(20.0, runtime=runtime, minute=m, campaign=f"results/raw/2026-10-0{day}-week-{platform}"), platform=platform,
                         engine_version=version, timestamp=f"2026-10-0{day}T00:0{m}:00Z") for day, version in days for m in range(3)]
        def shown(rows):
            return {(r["engine_version"], r["timestamp"][:10]) for r in render_leaderboard.latest_session(rows)[0]}
        for old, new, form in (("v0.21.0", "v0.22.0", "{}"), ("b13368", "b99999", "{}"), ("b13368", "b99999", "{}-win-cpu-x64")):
            for platform in ("windows",) if "win" in form else ("android", "ios", "mac", "windows", "linux"):
                runtime = "litert-lm" if old[0] == "v" else "llama.cpp"
                before, after = form.format(old), form.format(new)
                with self.subTest(platform=platform, runtime=runtime):
                    week, back = runs(platform, runtime, (1, before), (2, after)), runs(platform, runtime, (1, before), (2, after), (3, before))
                    with self.pinned(new):
                        self.assertEqual(shown(week), {(after, "2026-10-02")})
                        self.assertEqual(shown(back), {(after, "2026-10-02")})      # an older release measured later never comes back
                    with self.pinned(old):
                        self.assertEqual(shown(week), {(before, "2026-10-01")})
                        self.assertEqual(shown(back), {(before, "2026-10-03")})
                        self.assertEqual(shown(week[3:]), {(after, "2026-10-02")})  # the line of the new release itself
        with self.pinned("v9.1"):
            self.assertEqual(shown(runs("mac", "litert-lm", (1, "v9.1.0"), (2, "v9.1.1"))), {("v9.1.0", "2026-10-01")})
            self.assertFalse(render_leaderboard.newer_release("b13368", "v0.21.0"))     # a build number and a release number
        # as before: a hash goes by time, and so does the newest release of an engine without a pin
        with self.pinned("b13368"):
            self.assertEqual(shown(runs("mac", "mlx-swift", (1, "a" * 40), (2, "b" * 40))), {("b" * 40, "2026-10-02")})
            self.assertEqual(shown(runs("android", "llama.cpp-gpu", (1, "b13368-snapdragon"), (2, "b99999-snapdragon"))),
                             {("b99999-snapdragon", "2026-10-02")})

    def test_a_release_that_the_pin_left_again_stands_in_no_pinned_row(self):
        """A week on v0.22.0, its runs named as those of any pinned release, on a phone, and for one model the only runs there are."""
        task = "long-context-1024-gen256"
        def week(version, rate, model, day):
            return [dict(row(rate, model_id=model, minute=m, campaign=f"results/raw/2026-10-0{day}-week-android"), engine_version=version,
                         timestamp=f"2026-10-0{day}T00:0{m}:00Z") for m in range(3)]
        rows = week("v0.21.0", 20.0, "org/new", 1) + week("v0.22.0", 90.0, "org/new", 2) + week("v0.22.0", 80.0, "org/only", 2)
        line = "android litert-lm {} {} backend=gpu context-tokens=2048\n"
        lists = line.format("org/new", task) + line.format("org/only", task)
        beside = lists.replace("\n", " engine-build=v0.22.0-pregpu beside=v0.22.0\n")
        page = [dict(r, task=render_leaderboard.HEADLINE_TASK) for r in rows]
        for pin, extra, want in (
                ("v0.22.0", lists, {("litert-lm-gpu", "org/new"): 90.0, ("litert-lm-gpu", "org/only"): 80.0}),
                ("v0.21.0", lists, {("litert-lm-gpu", "org/new"): 20.0, ("litert-lm-gpu", "org/only"): None}),
                ("v0.21.0", lists + beside, {("litert-lm-gpu", "org/new"): 20.0, ("litert-lm-gpu v0.22.0", "org/new"): 90.0,
                                             ("litert-lm-gpu", "org/only"): None, ("litert-lm-gpu v0.22.0", "org/only"): 80.0})):
            with self.subTest(pin=pin, beside=extra != lists), self.pinned(pin):
                out = self.render(extra, rows)[0]
                self.assertEqual({key: c["decode_tps"] for key, c in out.items() if key[1] in ("org/new", "org/only")}, want)
                claims = {("android", "litert-lm-gpu", model): [("v0.22.0", {})] for model in ("org/new", "org/only") if extra != lists}
                with patch.object(render_leaderboard, "load", lambda name: page if name == "device-runs.csv" else []), \
                     patch.object(render_leaderboard, "beside_tags", lambda claims=claims: (claims, {})):
                    text = render_leaderboard.generate()
                self.assertEqual([number in text for number in ("20.0", "90.0", "80.0")], [number in want.values() for number in (20.0, 90.0, 80.0)])

    @chat_widths()
    def test_every_run_cpu_capped_gives_a_number_without_an_order(self):
        # Simulate a cap past the line in every run. Show the middle value with a warning.
        record = {"conditions": {"cpuMaxFreqMHz": {"policy0": {"min": 1800, "hw": 1800, "cpus": "0-3"},
                                                    "policy4": {"min": 1440, "hw": 2400, "cpus": "4-7"}},
                                 "cpusAllowedList": "4-7", "protocolFlags": ["cpu-capped"]}}
        self.assertEqual(build_summary.cpu_cap_of(record), ("true", "p0 1800/1800 p4 1440/2400"))
        self.assertEqual(build_summary.cpu_cap_drop_of(record), "40.0")
        record["conditions"]["protocolFlags"] = []
        # caps read, no flag (the runner found no policy of the engine's CPUs below hw)
        self.assertEqual(build_summary.cpu_cap_of(record)[0], "false")
        self.assertEqual(build_summary.cpu_cap_of({"conditions": {"exitCode": 0}}), ("", ""))   # not read
        capped = [dict(row(v, True, "", False, "llama.cpp", "org/capped", m), cpu_capped="true",
                       cpu_max_freq="p0 1800/1800 p4 1440/2400 p8 3000/3000", cpu_cap_drop_pct="40.0",
                       task="short-chat")
                  for m, v in ((50, 4.0), (51, 4.4), (52, 3.6))]
        a = arm_row(capped)
        self.assertEqual((a["cold_median"], a["n"], a["cpu_capped_n"], a["cpu_capped_counted_n"],
                          a["cpu_read_n"]), (None, 0, 3, 0, 3))
        self.assertIsNone(a["prefill"])              # no metric of a capped run survives
        # a summary built before the line (no cpu_cap_drop_pct) keeps every flagged run out
        self.assertEqual(arm_row([{k: v for k, v in r.items() if k != "cpu_cap_drop_pct"}
                                  for r in capped]), a)
        out, md, history, page = self.render(
            "android llama.cpp org/capped short-chat context-tokens=2048\n", capped)
        c = out[("llama.cpp", "org/capped")]
        mark = "⚠ the clock's ceiling fell by more than 15 % during these launches, max drop 40.0 %, no order (3 of 3 runs)"
        self.assertEqual((c["status"], c["reason"], c["decode_tps"], c["n"], c["cpu_capped"], c["cpu_capped_counted"], render_dashboard.cap_mark(c)),
                         ("measured", "", 4.0, 3, "0/3", "3/3", mark))
        self.assertEqual(c["campaign"], "results/raw/2026-10-06-fixture-android")   # the session stays the evidence
        grid = [ln for ln in md.split("### `short-chat`")[1].split("<details>")[0].splitlines()
                if ln.startswith("| **") and "ceiling fell" in ln]
        self.assertEqual(len(grid), 1)
        self.assertIn(f"4.0 ⚠ not tried with a Q4_0 file ⚠ runs 3.60 to 4.40 {mark}", grid[0])
        text = "3 of 5 cells measured (1 only with launches whose clock ceiling was more than 15 % down, in no order (⚠)), 1 excluded with a reason, 1 failed the text check"
        self.assertIn(text, md)
        self.assertIn(text, page)
        self.assertIn('flag warn">the clock&#x27;s ceiling fell by more than 15 % during these launches, max drop 40.0 %, no order (3 of 3 runs)', page)
        self.assertNotIn(("llama.cpp", "org/capped"), {(h["arm"], h["model_id"]) for h in history})
        # one launch within the line, and the others stay out; none left by another rule, and the cell stays empty
        for change, want in (({"cpu_cap_drop_pct": "14.9"}, (4.0, 1, False)), ({"cpu_capped": "false"}, (4.0, 1, False)), ({}, (4.0, 3, True))):
            a = render_leaderboard.cell_row([dict(capped[0], **change)] + capped[1:])
            self.assertEqual((a["cold_median"], a["cold_n"], bool(a.get("ceiling_fell"))), want)
        self.assertIsNone(render_leaderboard.cell_row([dict(r, text_check=OFF) for r in capped])["cold_median"])
        # no order with it, on either side
        rival = arm_row([dict(r, runtime="litert-lm-cpu", decode_tps="33", cpu_capped="false", cpu_cap_drop_pct="0") for r in capped])
        for pair in ((("llama.cpp", a), ("litert-lm-cpu", rival)), (("litert-lm-cpu", rival), ("llama.cpp", a))):
            self.assertIsNone(render_leaderboard.order("android", "short-chat", *pair))
            self.assertIn("the clock's ceiling fell by more than 15 % during the launches of one side", render_leaderboard.not_ranked("android", "short-chat", *pair))
        # the cells without a capped run read as before
        self.assertEqual(out[("litert-lm-gpu", "org/model")]["status"], "text-fail")
        self.assertEqual(out[("litert-lm-cpu", "org/model")]["cpu_capped"], "")

    def test_a_cell_of_cache_building_launches_says_so(self):
        built = [dict(row(v, True, "", True, "llama.cpp", "org/built", m), task="short-chat", cpu_capped="false") for m, v in ((50, 4.0), (51, 4.4))]
        line, cell = "android llama.cpp org/built short-chat context-tokens=2048\n", ("llama.cpp", "org/built")
        out, md, _, page = self.render(line, built)
        c, why = out[cell], "each of these launches also built the engine's file cache, no order"
        self.assertEqual((c["status"], c["decode_tps"], c["n"], c["cache_launches"]), ("measured", 4.2, 2, True))
        self.assertIn(f"⚠ {why}", md)
        self.assertIn("flag warn\">" + why.replace("'", "&#x27;"), page)
        # one other launch that counts, or that only the clock's line holds out, and they stay out
        numbers = lambda rows: ((a := render_leaderboard.cell_row(rows))["cold_median"], a["cold_n"], bool(a.get("ceiling_fell")), a.get("cache_launches", False))  # noqa: E731
        fell = {"cpu_capped": "true", "cpu_cap_drop_pct": "40.0"}
        other = dict(row(9.0, True, "", False, "llama.cpp", "org/built", 52), task="short-chat")
        self.assertEqual([numbers(built + [other]), numbers(built + [dict(other, **fell)]), numbers([dict(r, **fell) for r in built])],
                         [(9.0, 1, False, False), (9.0, 1, True, False), (4.2, 2, True, True)])
        rival = arm_row([dict(r, runtime="litert-lm-cpu", decode_tps="33", first_ever="") for r in built])
        pair = ("llama.cpp", render_leaderboard.cell_row(built)), ("litert-lm-cpu", rival)
        for one, two in (pair, pair[::-1]):
            self.assertIsNone(render_leaderboard.order("android", "short-chat", one, two))
            self.assertIn("each of the launches of one side also built the engine's file cache", render_leaderboard.not_ranked("android", "short-chat", one, two))
        # another launch that failed is not hidden by them
        c = self.render(line, built + [dict(other, text_check=OFF)])[0][cell]
        self.assertEqual((c["status"], c["decode_tps"]), ("text-fail", None))
        # not even that: their text failed
        c = self.render(line, [dict(r, text_check=OFF) for r in built])[0][cell]
        self.assertEqual((c["status"], c["decode_tps"], c["reason"]), ("no-decode", None, "measured, but no launch can be counted: each one was the first after an install or built the engine's file cache"))

    def test_a_launch_with_another_fault_never_fills_an_empty_cell(self):
        """cell_row takes a launch whose one fault is the clock's line or the file cache: not one that also ended badly, lost a pass,
        never got the question, failed the text check or ran on another device."""
        def cell(*launches):
            a = render_leaderboard.cell_row([dict(row(v, True, "", False, "llama.cpp", "org/m", m), **{"task": "short-chat", "cpu_capped": "false", **more}) for m, (v, more) in enumerate(launches, 50)])
            return a["cold_median"], a["cold_n"]
        capped, cache = {"cpu_capped": "true", "cpu_cap_drop_pct": "40.0"}, {"first_ever": "True"}
        other_faults = [{"run_flags": f} for f in ("engine-exit-1", "timeout", "benchmark-iteration-count-2-expected-3", "two-pass-launch-failed", "reply-without-its-prompt")]
        other_faults += [{"text_check": OFF}, {"runtime": "litert-lm-gpu", "backend_registered": "false"}]
        for one in (capped, cache, {**capped, **cache}):
            self.assertEqual(cell((20, one), (30, one)), (25.0, 2), one)        # alone, they are the number
            for fault in other_faults:
                with self.subTest(one=one, fault=fault):
                    self.assertEqual(cell((20, {**one, **fault}), (30, {**one, **fault})), (None, 0))
        # beside whole launches that only the clock's line holds out, a failed one stays out and those are the number;
        # beside launches that built the cache it is what the cell says
        self.assertEqual(cell((20, capped), (99, {**capped, "run_flags": "engine-exit-1"})), (20.0, 1))
        self.assertEqual(cell((20, cache), (99, {"run_flags": "engine-exit-1"})), (None, 0))

    def test_a_cap_within_the_line_pools_marked(self):
        # the line (render_leaderboard.CPU_CAP_MAX_DROP_PCT, 15): the Galaxy S26 Qwen3 1.7B
        # short-chat runs of 2026-10-08, the prime cluster capped 11.7-14.2 % -> the three
        # runs pool and the number carries the count; the boundary itself counts
        self.assertEqual(render_leaderboard.CPU_CAP_MAX_DROP_PCT, 15)
        shallow = [dict(row(v, True, "", False, "onnxruntime-genai-cpu", "org/shallow", m),
                        cpu_capped="true", cpu_max_freq=f"p0 3628.8/3628.8 p6 {low}/4742.4",
                        cpu_cap_drop_pct=drop, task="short-chat", context_tokens="2048")
                   for m, v, low, drop in ((53, 41.4, 4070.4, "14.2"), (54, 41.9, 4185.6, "11.7"),
                                           (55, 41.1, 4070.4, "15.0"))]
        a = arm_row(shallow)
        self.assertEqual((a["cold_median"], a["cold_n"], a["cpu_capped_n"], a["cpu_capped_counted_n"],
                          a["cpu_read_n"]), (41.4, 3, 0, 3, 3))
        # one run past the line leaves the pool; the other two stay, counted
        mixed = [dict(r) for r in shallow]
        mixed[2]["cpu_cap_drop_pct"] = "15.1"
        b = arm_row(mixed)
        self.assertEqual((b["cold_median"], b["cold_n"], b["cpu_capped_n"], b["cpu_capped_counted_n"]),
                         (41.65, 2, 1, 2))
        cells = ("android onnxruntime-genai org/shallow short-chat backend=cpu context-tokens=2048\n"
                 "android onnxruntime-genai org/mixed short-chat backend=cpu context-tokens=2048\n")
        mixed = [dict(r, model_id="org/mixed") for r in mixed]
        out, md, history, page = self.render(cells, shallow + mixed)
        c = out[("onnxruntime-genai-cpu", "org/shallow")]
        self.assertEqual((c["status"], c["decode_tps"], c["n"], c["cpu_capped"], c["cpu_capped_counted"]),
                         ("measured", 41.4, 3, "0/3", "3/3"))
        m = out[("onnxruntime-genai-cpu", "org/mixed")]
        self.assertEqual((m["status"], m["decode_tps"], m["n"], m["cpu_capped"], m["cpu_capped_counted"]),
                         ("measured", 41.65, 2, "1/3", "2/3"))
        self.assertEqual(render_dashboard.cap_mark(c), "◇ cpu-capped ≤15 % (3 of 3 runs)")
        grid = "\n".join(ln for ln in md.split("### `short-chat`")[1].split("<details>")[0].splitlines()
                         if ln.startswith("| **"))
        self.assertIn("| 41.4 ◇ cpu-capped ≤15 % (3 of 3 runs) |", grid)
        self.assertIn("| 41.6 ◇ cpu-capped ≤15 % (2 of 3 runs) |", grid)
        self.assertIn("4 of 6 cells measured (2 with runs cpu-capped ≤15 %, ◇), 1 excluded with a reason, "
                      "1 failed the text check", md)
        self.assertIn("◇ cpu-capped ≤15 % (3 of 3 runs)", page)
        self.assertIn("4 of 6 cells measured (2 with runs cpu-capped ≤15 %, ◇)", page)
        hist = {h["model_id"]: h["cpu_capped_counted"] for h in history if h["arm"] == "onnxruntime-genai-cpu"}
        self.assertEqual(hist, {"org/shallow": "3/3", "org/mixed": "2/3"})
        # a cell whose runs were read uncapped carries no mark
        self.assertEqual(render_dashboard.cap_mark(dict(c, cpu_capped_counted="0/3")), "")

    def test_an_accelerator_arm_counts_a_deep_cap(self):
        # the accelerator arms (2026-10-08, render_leaderboard.CPU_CAP_EXEMPT_ARMS):
        # a Galaxy S26 llama.cpp NPU cell whose three runs fell as the arm's protocol launches
        # of 2026-10-08 did, both clusters capped past the line (53.0-58.3 %) -> the three runs
        # pool, counted, and the number carries the largest drop; the arm decides, not the row
        npu = [dict(row(v, True, "PASS", False, "llama.cpp-npu", "org/gguf", m), cpu_capped="true",
                    cpu_max_freq=f"p0 2227.2/3628.8 p6 {low}/4742.4", cpu_cap_drop_pct=drop,
                    backend_registered="true")
               for m, v, low, drop in ((56, 50.0, 2227.2, "53.0"), (57, 51.0, 1977.6, "58.3"),
                                       (58, 49.0, 2227.2, "53.0"))]
        a = arm_row(npu)
        self.assertEqual((a["cold_median"], a["cold_n"], a["cpu_capped_n"], a["cpu_capped_counted_n"],
                          a["cpu_read_n"]), (50.0, 3, 0, 3, 3))
        self.assertEqual(a["cpu_capped_counted_max_drop"], 58.3)
        # Short-chat has no long-context exemption, so these runs depend on the accelerator exemption.
        short_chat = [dict(r, task="short-chat") for r in npu]
        # Its prompt is too short for a speed (prompt_clock), so what an order of the prompt is read from differs, and nothing else.
        prompt = ("prefill_ordered", "prompt_ends", "prompt_words", "ranges", "task")
        self.assertEqual(*({k: v for k, v in arm.items() if k not in prompt} for arm in (arm_row(short_chat), a)))
        self.assertTrue(render_leaderboard.shallow_cap(npu[1]))
        self.assertFalse(render_leaderboard.shallow_cap(dict(npu[1], task="short-chat"), arm="llama.cpp"))
        self.assertTrue(render_leaderboard.shallow_cap({k: v for k, v in npu[1].items() if k != "runtime"},
                                                       arm="llama.cpp-gpu"))
        self.assertFalse(render_leaderboard.shallow_cap(dict(npu[1], cpu_capped="false")))
        # a summary built before the drop column: the flagged runs still count, the drop unknown
        old = arm_row([{k: v for k, v in r.items() if k != "cpu_cap_drop_pct"} for r in npu])
        self.assertEqual((old["cold_n"], old["cpu_capped_counted_n"], old["cpu_capped_counted_max_drop"]),
                         (3, 3, None))
        cells = ("android llama.cpp org/gguf long-context-1024-gen256 backend=npu "
                 "engine-build=b11469-snapdragon context-tokens=2048\n")
        out, md, history, page = self.render(cells, npu)
        c = out[("llama.cpp-npu", "org/gguf")]
        self.assertEqual((c["status"], c["decode_tps"], c["n"], c["cpu_capped"], c["cpu_capped_counted"],
                          c["cpu_capped_counted_max_drop"]), ("measured", 50.0, 3, "0/3", "3/3", 58.3))
        mark = "◇ cpu-capped, counted (accelerator arm), max drop 58.3 % (3 of 3 runs)"
        self.assertEqual(render_dashboard.cap_mark(c), mark)
        self.assertEqual(render_dashboard.cap_mark(dict(c, cpu_capped_counted_max_drop=None)),
                         "◇ cpu-capped, counted (accelerator arm), max drop not recorded (3 of 3 runs)")
        grid = "\n".join(ln for ln in md.split("<details>")[0].splitlines() if ln.startswith("| **"))
        self.assertIn(f"| 50.0 {mark} |", grid)
        self.assertIn("3 of 5 cells measured (1 with runs cpu-capped on an accelerator arm, counted, ◇), "
                      "1 excluded with a reason, 1 failed the text check", md)
        self.assertIn(mark, page)
        self.assertIn("3 of 5 cells measured (1 with runs cpu-capped on an accelerator arm, counted, ◇)", page)
        self.assertEqual({h["model_id"]: h["cpu_capped_counted"] for h in history if h["arm"] == "llama.cpp-npu"},
                         {"org/gguf": "3/3"})

    def test_a_lab_phone_counts_its_capped_cpu_runs_beside_the_mark(self):
        # a shared lab phone holds its CPU clock down from the start of every run (Galaxy S26 unit m1q-36, 2026-12-23:
        # 28.3 % in every run), so past the line it would never have a CPU number: a surface that shows the mark counts them
        held = [dict(row(v, False, "", False, "llama.cpp", "org/gguf", m), device="SM-S942U1 (DDP m1q-36)",
                     task="native-benchmark-20x128", cpu_capped="true", cpu_cap_drop_pct="28.3", cpu_cap_start_drop_pct="28.3")
                for m, v in ((1, 20.0), (2, 21.0), (3, 22.0))]
        self.assertTrue(render_leaderboard.on_lab_phone(held[0]))
        own = [dict(r, device="SM-S942Q") for r in held]
        self.assertFalse(render_leaderboard.on_lab_phone(own[0]))
        for rows, want in ((held, (21.0, 3, 0, 3, 28.3, True)), (own, (None, 0, 3, 0, None, False))):
            a = arm_row(rows, include_cpu_capped=render_leaderboard.on_lab_phone(rows[0]))
            self.assertEqual((a["warm"], a["n"], a["cpu_capped_n"], a["cpu_capped_counted_n"], a["cpu_capped_counted_max_drop"],
                              a["cpu_capped_counted_static"]), want)
        # without the option the line stands on a lab phone too
        self.assertEqual(arm_row(held)["cpu_capped_n"], 3)

    def test_an_apple_cpu_row_is_the_cpu_arm(self):
        # Mac and iPhone LiteRT-LM rows with backend=cpu are the litert-lm-cpu arm (the records'
        # stamp); without backend= they stay the bare GPU arm (2026-10-19: the iOS branch was missing).
        # An iOS ynnpack=1 CPU row stamps litert-lm-cpu-ynnpack (run_ddp_ios_lm.lay_out) so it never
        # pools with XNNPACK CPU runs.
        for plat in ("mac", "ios"):
            self.assertEqual(render_dashboard.arm_of(plat, "litert-lm", {"backend": "cpu"}), "litert-lm-cpu")
            self.assertEqual(render_dashboard.arm_of(plat, "litert-lm", {}), "litert-lm")
            self.assertEqual(render_dashboard.arm_of(plat, "llama.cpp", {"backend": "cpu"}), "llama.cpp-cpu")
            self.assertEqual(render_dashboard.arm_of(plat, "llama.cpp", {}), "llama.cpp")
        self.assertEqual(
            render_dashboard.arm_of("ios", "litert-lm", {"backend": "cpu", "ynnpack": "1"}),
            "litert-lm-cpu-ynnpack",
        )

    def test_exclusions_name_only_explicit_cpu_overrides(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(render_leaderboard, "ROOT", tmp):
            matrices = pathlib.Path(tmp) / "matrices"
            matrices.mkdir()
            (matrices / "test.cells").write_text("".join(
                f"android litert-lm org/m short-chat backend=cpu engine-build=a {opt} exclude=memory\n"
                for opt in ("", "ynnpack=0", "ynnpack=1")))
            self.assertEqual(render_leaderboard.structural_exclusions(), {
                "android": {(arm, "org/m", "short-chat", "memory") for arm in
                            ("litert-lm", "litert-lm-cpu-xnnpack", "litert-lm-cpu-ynnpack")}})

    def test_explicit_xnnpack_keeps_the_default_cpu_results_separate(self):
        arm = "litert-lm-cpu-xnnpack"
        cells = "android litert-lm org/model long-context-1024-gen256 backend=cpu engine-build=a ynnpack=0 context-tokens=2048\n"
        rows = [row(42.0, runtime=arm, minute=i) for i in (21, 22, 23)]
        out, md, _, _ = self.render(cells, rows)
        self.assertIn(arm, md)
        self.assertEqual(out[(arm, "org/model")]["decode_tps"], 42.0)
        self.assertEqual(out[("litert-lm-cpu", "org/model")]["decode_tps"], 30.0)

    def test_a_cpu_arm_keeps_the_line(self):
        # the exemption is a list of arm names (render_leaderboard.CPU_CAP_EXEMPT_ARMS): the arms an
        # Android cells row names for an NPU or GPU backend, and no CPU arm -> a CPU arm's
        # short-chat run capped 50 % stays out of every pool, as before
        exempt = render_leaderboard.CPU_CAP_EXEMPT_ARMS
        accel = {render_dashboard.arm_of("android", rt, {"backend": b})
                 for rt, b in (("llama.cpp", "npu"), ("llama.cpp", "gpu"), ("litert-lm", "npu"),
                               ("litert-lm", "gpu"), ("executorch", "vulkan"), ("executorch", "qnn"))}
        self.assertEqual(set(exempt), accel)
        cpu_arms = {render_dashboard.arm_of("android", rt, opts)
                    for rt, opts in (("llama.cpp", {}), ("litert-lm", {"backend": "cpu"}),
                                     ("executorch", {"backend": "xnnpack"}),
                                     ("onnxruntime-genai", {"backend": "cpu"}))} | {"litert-cpu"}
        self.assertEqual(cpu_arms, {"llama.cpp", "litert-lm-cpu", "executorch-xnnpack",
                                    "onnxruntime-genai-cpu", "litert-cpu"})
        self.assertFalse(cpu_arms & exempt)
        for arm in sorted(cpu_arms):
            capped = [dict(row(v, True, "", False, arm, "org/cpu", m), cpu_capped="true",
                           cpu_max_freq="p0 1814.4/3628.8 p6 2371.2/4742.4", cpu_cap_drop_pct="50.0",
                           task="short-chat")
                      for m, v in ((60, 4.0), (61, 4.4), (62, 3.6))]
            a = arm_row(capped)
            self.assertEqual((a["cold_median"], a["cold_n"], a["cpu_capped_n"], a["cpu_capped_counted_n"],
                              a["cpu_capped_counted_max_drop"]), (None, 0, 3, 0, None), arm)

    def test_android_long_input_cpu_counts_a_deep_cap(self):
        capped = [dict(row(v, runtime="llama.cpp", model_id="org/long", minute=m),
                       cpu_capped="true", cpu_cap_drop_pct=drop)
                  for m, v, drop in ((50, 20.5, "50.0"), (51, 21.5, "21.0"))]
        for r in capped:
            self.assertTrue(render_leaderboard.shallow_cap(r))
        a = arm_row(capped)
        self.assertEqual((a["cold_median"], a["cold_n"], a["cpu_capped_n"], a["cpu_capped_counted_n"],
                          a["cpu_capped_counted_max_drop"]), (21.0, 2, 0, 2, 50.0))
        self.assertEqual(arm_row(capped, include_cpu_capped=True), a)
        out, md, history, page = self.render(
            "android llama.cpp org/long long-context-1024-gen256 context-tokens=2048\n", capped)
        c = out[("llama.cpp", "org/long")]
        self.assertEqual((c["status"], c["decode_tps"], c["cpu_capped"], c["cpu_capped_counted"],
                          c["cpu_capped_counted_max_drop"]), ("measured", 21.0, "0/2", "2/2", 50.0))
        mark = "◇ cpu-capped, counted (long input), max drop 50.0 % (2 of 2 runs)"
        self.assertEqual(render_dashboard.cap_mark(c), mark)
        self.assertEqual(render_dashboard.cap_mark(dict(c, include_cpu_capped=True)), mark)
        self.assertIn(f"| 21.0 ⚠ not tried with a Q4_0 file {mark} |", md)
        self.assertIn(mark, page)
        self.assertIn("1 with runs cpu-capped on an Android long-input CPU task, counted, ◇", md)
        self.assertEqual({h["model_id"]: h["cpu_capped_counted"] for h in history if h["model_id"] == "org/long"},
                         {"org/long": "2/2"})

    def test_long_input_task_is_a_fixed_input_of_1024_tokens_or_more(self):
        self.assertEqual(render_leaderboard.LONG_INPUT_TOKENS, 1024)
        for task in ("long-context-1024-gen256", "long-context-2048-gen256-noref", "long-context-31744-gen256",
                     "native-benchmark-1024x256", "native-benchmark-1025x256", "native-benchmark-31744x256"):
            with self.subTest(task=task):
                self.assertTrue(render_leaderboard.is_long_input_task(task))
        for task in ("short-chat", "native-benchmark-128x256", "native-benchmark-1023x256",
                     "long-context-512-gen256", "long-contextual-1024-gen256", "not-long-context-1024-gen256",
                     "long-context-", "", None):
            with self.subTest(task=task):
                self.assertFalse(render_leaderboard.is_long_input_task(task))
        # both names are the same rule
        self.assertIs(render_leaderboard.is_android_long_context, render_leaderboard.is_android_long_input)

    def test_android_long_input_exception_covers_cpu_arms_and_tasks(self):
        for arm, version in (("llama.cpp", "b13368"), ("litert-lm-cpu", "v0.21.0"), ("executorch-xnnpack", "v1.5.1"),
                             ("onnxruntime-genai-cpu", "onnxruntime-genai 0.17.0 (release aar) + onnxruntime-android 1.27.0"), ("litert-cpu", "v0.21.0")):
            for task in ("long-context-1024-gen256", "long-context-2048-gen256", "native-benchmark-1024x256"):
                if arm == "litert-cpu" and task.startswith("native-benchmark-"):
                    continue    # not an engine of the protocol task
                with self.subTest(arm=arm, task=task):
                    r = dict(row(20.0, runtime=arm), engine_version=version, task=task, cpu_capped="true", cpu_cap_drop_pct="50.0")
                    self.assertTrue(render_leaderboard.shallow_cap(r))
                    a = arm_row([r])
                    self.assertEqual((a["cold_median"], a["cold_n"], a["cpu_capped_n"],
                                      a["cpu_capped_counted_n"], a["cpu_capped_counted_max_drop"]),
                                     (20.0, 1, 0, 1, 50.0))

    def test_a_capped_protocol_run_counts_from_the_floor_of_its_engine_on(self):
        """An older release's capped run keeps the 15 % line: it would stand as the engine's number of today."""
        def fell(arm, version, task="native-benchmark-1024x256", drop="50.0"):
            return dict(row(20.0, runtime=arm), engine_version=version, task=task, cpu_capped="true", cpu_cap_drop_pct=drop)
        ort = "onnxruntime-genai %s (release aar) + onnxruntime-android 1.27.0"
        for arm, below, at_or_above in (
                ("litert-lm-cpu", ("v0.18.0", "v0.20.9", "v0.9.0", "head-lm2ef6baeb-rtd469ea48", "main@b7c40ea81", ""), ("v0.21.0", "v0.21.1", "v0.100.0", "v1.0.0")),
                ("litert-lm-cpu-ynnpack", ("v0.20.0",), ("v0.21.0",)), ("llama.cpp", ("b8999", "b12986", "b13367"), ("b13368", "b13369", "b100000")),
                ("executorch-xnnpack", ("v1.5.0",), ("v1.5.1", "v1.6.0")), ("onnxruntime-genai-cpu", (ort % "0.16.2",), (ort % "0.17.0", ort % "0.18.0")),
                ("another-engine-cpu", ("v9.0.0",), ())):
            for version in below + at_or_above:
                with self.subTest(arm=arm, version=version):
                    a = arm_row([fell(arm, version)])
                    self.assertEqual((a["n"], a["cpu_capped_n"]), (1, 0) if version in at_or_above else (0, 1))
                    # within the line, and in the long-context prompts, every version counts
                    self.assertEqual(arm_row([fell(arm, version, drop="15.0")])["n"], 1)
                    self.assertEqual(arm_row([fell(arm, version, "long-context-1024-gen256")])["n"], 1)
        # on the dashboard: one old run and one of the floor
        line, cell = "android litert-lm org/model native-benchmark-1024x256 backend=cpu\n", ("litert-lm-cpu", "org/model")
        c = self.render(line, [fell("litert-lm-cpu", "v0.18.0")])[0][cell]
        self.assertEqual((c["status"], c["decode_tps"], c["engine"], c["cpu_capped"], c["ceiling_fell"]), ("measured", 20.0, "v0.18.0", "0/1", render_leaderboard.CEILING_NOTE))
        c = self.render(line, [fell("litert-lm-cpu", "v0.18.0"), fell("litert-lm-cpu", "v0.21.0")])[0][cell]
        self.assertEqual((c["status"], c["decode_tps"], c["engine"]), ("measured", 20.0, "v0.21.0"))
        self.assertIn("counted (long input), max drop 50.0 % (1 of 1 runs)", render_dashboard.cap_mark(c))

    def long_speed(self, runtime="llama.cpp", context="7424", file="m.gguf", **more):
        return [dict(row(v, runtime=runtime, minute=m), task="native-benchmark-7168x256", cold_run="False", context_tokens=context,
                     engine_version="v1.0.0", model_file=file, **more) for m, v in enumerate((20.0, 21.0, 22.0), 10)]

    def long_answer(self, runtime="llama.cpp", text="PASS", engine="v1.0.0", context="8192", file="m.gguf", **more):
        return [dict(row(20.0, runtime=runtime, minute=1), task="long-context-8192-gen256", text_check=text, engine_version=engine,
                     context_tokens=context, model_file=file, **more)]

    def test_long_input_speeds_of_4k_and_more_count_a_deep_fall(self):
        for task in ("native-benchmark-3072x256", "native-benchmark-31744x256", "long-context-32768-gen256"):
            self.assertTrue(render_leaderboard.is_long_input_task(task), task)

    def test_long_context_answer_speaks_for_its_own_file_context_and_version(self):
        def open_(answers, speed=None):
            got = render_leaderboard.long_context_answer(speed or self.long_speed(), answers)
            words = {w for q in got["open"].values() for w in q["words"]}
            self.assertEqual(words, {got["answer"]} if got["open"] else set())
            self.assertTrue(all(q["times"] is None for q in got["open"].values()))
            return got["shown"], got["answer"], bool(got["open"])
        self.assertEqual(open_(self.long_answer()), (True, "answer passed", False))
        self.assertEqual(open_(self.long_answer(text=OFF)), (False, "answer failed: the reply was empty or only broken characters, so the model did not run correctly here (1 of 1 runs)", True))
        # the Mac runs each answer four times: one failed, unchecked or crashed run is enough
        self.assertEqual(open_(self.long_answer() + self.long_answer(text=OFF)),
                         (False, "answer failed: the reply was empty or only broken characters, so the model did not run correctly here (1 of 2 runs)", True))
        self.assertEqual(open_(self.long_answer() + self.long_answer(text="")), (True, "its answer was not checked", True))
        self.assertEqual(open_(self.long_answer() + self.long_answer(run_flags="engine-exit-139")),
                         (True, "its answer run ended badly: engine-exit-139", True))
        self.assertEqual(open_(self.long_answer(run_flags="cpu-capped")), (True, "answer passed", False))
        # a row that was made again: the replies of the second try are read, and an unread first try asks for nothing then; one that was read counts
        def tries(first, second):
            return [dict(a, source="cell.jsonl.attempt1") for a in self.long_answer(text=first)] + [dict(a, source="cell.jsonl") for a in self.long_answer(text=second)]
        self.assertEqual(open_(tries("", "PASS")), (True, "answer passed", False))
        self.assertEqual(open_(tries("", "")), (True, "its answer was not checked", True))
        self.assertEqual([open_(tries(*t))[0] for t in (("", OFF), (OFF, "PASS"))], [False, False])
        # an answer from another device than the row's speaks for nothing
        self.assertEqual(open_([dict(a, backend_registered="false") for a in self.long_answer()]),
                         (True, "its answer run ended badly: backend-not-registered", True))
        for answers, words in (([], "no answer at this length"),
                               (self.long_answer(file="other.gguf"), "the only answer is from another model file"),
                               (self.long_answer(context="16384"), "the only answer is from a context of 16384 tokens"),
                               (self.long_answer(engine="v0.9.0"), "the only answer is from another version (v0.9.0)"),
                               (self.long_answer(text=""), "its answer was not checked"),
                               (self.long_answer(run_flags="prompt-token-count-mismatch"),
                                "its answer run ended badly: prompt-token-count-mismatch"),
                               (self.long_answer(runtime="litert-lm-cpu"), "no answer at this length"),
                               (self.long_answer(device="ANOTHER-PHONE"), "no answer at this length")):
            with self.subTest(words=words):
                self.assertEqual(open_(answers), (True, words, True))
        # the right answer beside wrong ones, and a wrong file's failure beside a right answer
        self.assertEqual(open_(self.long_answer(context="16384") + self.long_answer())[1:], ("answer passed", False))
        self.assertEqual(open_(self.long_answer(file="other.gguf", text=OFF) + self.long_answer())[1:], ("answer passed", False))
        # a run that built the engine's cache has no speed that counts, but its text does
        self.assertEqual(open_([dict(a, first_ever="True") for a in self.long_answer(text=OFF)])[0], False)

    def test_long_context_answer_takes_the_context_of_the_speed(self):
        # LiteRT-LM and MLX record the context of the speed; only llama-bench sizes its own (P + D)
        speed = self.long_speed("litert-lm-cpu", context="16384")
        answer = render_leaderboard.long_context_answer
        self.assertFalse(answer(speed, self.long_answer("litert-lm-cpu", context="16384"))["open"])
        self.assertEqual(answer(speed, self.long_answer("litert-lm-cpu"))["answer"], "the only answer is from a context of 8192 tokens")
        self.assertTrue(answer(self.long_speed("litert-lm-cpu", context="7424"), self.long_answer("litert-lm-cpu"))["open"])
        self.assertEqual(answer([], self.long_answer()), {"shown": False, "failed": [], "answer": "not measured", "open": {}})

    def test_long_answer_is_asked_of_a_benchmark_at_a_long_input_alone(self):
        speed, replies = self.long_speed(), self.long_answer()
        ask, answers = render_leaderboard.long_answer, render_leaderboard.long_answers(speed + replies)
        self.assertEqual(answers, {8192: replies})      # 7K in, and the text that fills the 8K
        self.assertEqual(ask(speed, answers)["answer"], "answer passed")
        mismatch = {8192: [dict(r, model_sha256="b" * 64) for r in replies]}
        self.assertEqual(ask([dict(r, model_sha256="a" * 64) for r in speed], mismatch)["answer"], "the only answer is from another model file")
        self.assertEqual(ask(speed, {7168: replies})["answer"], "answer passed")     # a text of as many tokens
        self.assertEqual(ask(speed, {4096: replies})["answer"], "no answer at this length")
        for task in ("native-benchmark-1024x256", "short-chat", "long-context-8192-gen256"):
            self.assertIsNone(ask([dict(r, task=task) for r in speed], answers), task)
        self.assertIsNone(ask([], answers))

    def test_long_context_answer_reaches_the_one_order(self):
        def numbers(answers):
            out = []
            for runtime, by in (("litert-lm-gpu", 2), ("llama.cpp-gpu", 1)):
                rows = [dict(r, decode_tps=str(float(r["decode_tps"]) * by), gen_tokens="256", prompt_tokens="7168",
                             harness_stamp=f"cli+llama-bench-d{7168}", model_disk_mb="600")      # the reply starts after the prompt
                        for r in self.long_speed(runtime, context="8192")]
                a = arm_row(rows)
                a["open"] = render_leaderboard.long_context_answer(rows, answers(runtime))["open"]
                out.append((runtime, a))
            return ("android", "native-benchmark-7168x256", *out)
        self.assertEqual(render_leaderboard.order(*numbers(self.long_answer))[0], 0)
        failed = "answer failed: the reply was empty or only broken characters, so the model did not run correctly here (1 of 1 runs)"
        for answers, words in ((lambda runtime: [], "no answer at this length"),
                               (lambda runtime: self.long_answer(runtime, text=OFF), failed),
                               (lambda runtime: self.long_answer(runtime, text=OFF if runtime == "llama.cpp-gpu" else "PASS"), failed)):
            with self.subTest(words=words):
                self.assertIsNone(render_leaderboard.order(*numbers(answers)))
                self.assertIn(words, render_leaderboard.not_ranked(*numbers(answers)))

    def long_line(self, answers, speed=2, **more):
        """Two runtimes with the same file at one length, the first one `speed` times as fast."""
        rows = []
        for runtime, by in (("litert-lm-gpu", speed), ("llama.cpp-gpu", 1)):
            rows += [dict(r, decode_tps=str(float(r["decode_tps"]) * by), prefill_tps=str(300 * by), ttft_ms=str(9000 / by), gen_tokens="256",
                          prompt_tokens="7168", harness_stamp=f"cli+llama-bench-d{7168}", model_disk_mb="600", model_sha256="a" * 64, **more)
                     for r in self.long_speed(runtime, context="8192")] + answers(runtime)
        return rows

    def test_dashboard_checks_the_answer_before_showing_a_long_speed(self):
        cells = "android litert-lm org/long native-benchmark-7168x256 backend=gpu context-tokens=8192 regime=warm\n"
        speed = self.long_speed("litert-lm-gpu", context="8192", prompt_tokens="7168")
        for check, words in (("PASS", "answer passed"), (OFF, "answer failed"), ("", "no answer at this length")):
            reply = self.long_answer("litert-lm-gpu", text=check) if check else []
            out, md, history, page = self.render(cells, [dict(r, model_id="org/long", engine_version="v0.21.0") for r in speed + reply])
            cell = out["litert-lm-gpu", "org/long"]
            self.assertEqual(cell["decode_tps"], None if check == OFF else 21.0)
            self.assertEqual(any(h["model_id"] == "org/long" for h in history), check != OFF)
            self.assertIn(words, md)
            self.assertIn(words, page)

    def test_long_input_table_orders_by_the_one_function(self):
        rows = self.long_line(self.long_answer)
        one, other = render_leaderboard.long_input_rows(rows)
        self.assertEqual([(r["runtime"], r["tokens_in"], r["decode_tps"], r["prefill_tps"], r["ttft_ms"], r["answer"]) for r in (one, other)],
                         [("litert-lm-gpu", 7168, 42.0, None, None, "answer passed"), ("llama.cpp-gpu", 7168, 21.0, 300.0, 9000.0, "answer passed")])
        self.assertEqual(render_leaderboard.order(one["platform"], one["task"], one["number"], other["number"], digits=1), (0, render_leaderboard.SAME_BITS))
        # LiteRT-LM's prompt speed and first token have one sure end here: its first token was not timed, nothing says how long it took
        self.assertEqual((one["rank"], other["rank"]), ({"decode_tps": "best"}, {}))
        text = "\n".join(render_leaderboard.long_input_lines(rows))
        self.assertIn("| 600.0 or less, first token not timed (engine reports 600.0) | 42.0 fastest ⚠spread 10% | 11,947 or more, first token not timed | answer passed |", text)
        self.assertIn("| 300.0 (no order because LiteRT-LM's first output token was not timed, and nothing on record says how long it took: its prompt speed is an "
                      "estimate, 600.0 tok/s or less) | 21.0 ⚠spread 10% | 9000.0 | answer passed |", text)
        # files that are not known to have the same bits: no runtime is called faster
        self.assertEqual([r["rank"] for r in render_leaderboard.long_input_rows([dict(r, model_sha256="") for r in rows])], [{}, {}])

    def test_long_input_table_shows_no_speed_beside_a_failed_answer(self):
        failed = "answer failed: the reply was empty or only broken characters, so the model did not run correctly here (1 of 1 runs)"
        rows = self.long_line(lambda runtime: self.long_answer(runtime, text=OFF if runtime == "litert-lm-gpu" else "PASS"))
        rows = [dict(r, gen_tokens="200") if r["runtime"] == "litert-lm-gpu" else r for r in rows]      # no number, so nothing is unlike it
        one, other = render_leaderboard.long_input_rows(rows)
        self.assertEqual((one["decode_tps"], one["prefill_tps"], one["ttft_ms"], one["answer"], one["mark"]), (None, None, None, failed, ""))
        self.assertEqual((other["decode_tps"], other["rank"], other["answer"], other["mark"]), (21.0, {}, "answer passed", ""))
        line = next(x for x in render_leaderboard.long_input_lines(rows) if f"| {render_leaderboard.with_place('android', 'litert-lm-gpu')} |" in x)
        self.assertIn(f"| — (answer failed) | — (answer failed) | — (answer failed) | {failed} |", line)
        self.assertEqual((one["between"], set(one["why"].values())), ({}, {"answer failed"}))
        # no answer: the speed stands with the words, and nobody is called faster
        for r in render_leaderboard.long_input_rows(self.long_line(lambda runtime: [])):
            self.assertEqual((bool(r["decode_tps"]), r["rank"], r["answer"]), (True, {}, "no answer at this length"))

    def test_long_input_table_never_shows_the_best_end_of_a_range_alone(self):
        """A prompt speed that the engine did not time lies between two values: the row has both, and no single number that a page could take."""
        rows = self.long_line(self.long_answer)
        ends = {"prompt_ends": ((5659.6, [5640, 5680, 3]), (8683.8, [8600, 8700, 3]), (8683.8, [8600, 8700, 3])), "ttft_ends": ((542.8, [1, 2, 3]), (353.8, [1, 2, 3])),
                "prompt_words": ["between 5,659.6 and 8,683.8"], "ttft_words": ["between 354 and 543"], "prefill": 8683.8, "prefill_ordered": 8607.0, "ttft": 356.9}
        read = render_leaderboard.cell_row
        with patch.object(render_leaderboard, "cell_row", lambda rs, *more: {**read(rs, *more), **(ends if rs[0]["runtime"] == "litert-lm-gpu" else {})}):
            one, other = render_leaderboard.long_input_rows(rows)
            line = next(x for x in render_leaderboard.long_input_lines(rows) if f"| {render_leaderboard.with_place('android', 'litert-lm-gpu')} |" in x)
        self.assertEqual((one["prefill_tps"], one["ttft_ms"], one["between"]), (None, None, {"prefill_tps": (5659.6, 8683.8), "ttft_ms": (353.8, 542.8)}))
        self.assertEqual((other["prefill_tps"], other["ttft_ms"], other["between"]), (300.0, 9000.0, {}))
        self.assertIn("| 5,660–8,684 fastest, first token not timed (engine reports 8683.8) |", line)
        self.assertIn("| 353.8–542.8, first token not timed |", line)

    def test_long_input_table_shows_the_prompt_speed_its_order_is_read_from(self):
        """LiteRT-LM reports 5,000 tok/s and a first token after 1,454 ms; with its first step, 300 ms by the record, it is 4,134.7 and 1,733.6. Every phone
        record from v0.21.0 on times that step."""
        rows = [r if not r["task"].startswith("native-benchmark") else
                dict(r, prefill_tps="5000", ttft_ms="1454", first_step_ms="300") if r["runtime"].startswith("litert-lm") else
                dict(r, prefill_tps="4600", ttft_ms="1558.3") for r in self.long_line(self.long_answer)]
        one, other = render_leaderboard.long_input_rows(rows)
        self.assertEqual([(round(r["prefill_tps"], 1), round(r["ttft_ms"], 1), r["between"]) for r in (one, other)],
                         [(4134.7, 1733.6, {}), (4600.0, 1558.3, {})])
        # These speeds are closer than the limit for this task. The reason must travel with the numbers.
        for r in (one, other):
            self.assertNotIn("prefill_tps", r["rank"])
            self.assertIn("no more than 30 % apart", r["why"]["prefill_tps"])
        text = "\n".join(render_leaderboard.long_input_lines(rows))
        self.assertIn("| 4134.7 (no order because", text)
        self.assertIn("(engine reports 5000.0) | 42.0 fastest", text)
        self.assertIn("| 4600.0 (no order because", text)

    def test_long_input_table_names_an_unknown_prompt_clock(self):
        rows = [dict(r, runtime="fixture-gpu") for r in self.long_line(self.long_answer) if r["runtime"] == "llama.cpp-gpu"]
        one, = render_leaderboard.long_input_rows(rows)
        self.assertIsNone(one["prefill_tps"])
        self.assertNotIn("prefill_tps", one["rank"])
        self.assertIn(render_leaderboard.prompt_clock.UNKNOWN_CLOCK, "\n".join(render_leaderboard.long_input_lines(rows)))

    def test_long_input_table_says_what_the_other_tables_say_beside_a_reply_speed(self):
        rows, read = self.long_line(self.long_answer), render_leaderboard.cell_row
        for more, word in (({"spread": 9.0}, " ⚠spread 9%"), ({"warm_noted": "a note", "cold_noted": "a note"}, " (a note)")):
            for runtime in ("litert-lm-gpu", "llama.cpp-gpu"):
                with patch.object(render_leaderboard, "cell_row", lambda rs, *x: {**read(rs, *x), "spread": 0, **(more if rs[0]["runtime"] == runtime else {})}):
                    found = [x.split(" | ")[9] for x in render_leaderboard.long_input_lines(rows) if x.startswith("| FIXTURE") and word in x]
                self.assertEqual(found, ["42.0 fastest" + word if runtime == "litert-lm-gpu" else "21.0" + word])

    def test_long_input_table_has_every_length_of_the_lists_and_no_shorter_one(self):
        import long_inputs
        for n in long_inputs.LENGTHS:
            rows = [dict(r, task=n.speed, context_tokens=str(n.context)) for r in self.long_speed("litert-lm-gpu")]
            rows += [dict(r, task=n.answers, context_tokens=str(n.context)) for r in self.long_answer("litert-lm-gpu")]
            self.assertEqual([(r["task"], r["answer"]) for r in render_leaderboard.long_input_rows(rows)], [(n.speed, "answer passed")])
        self.assertEqual(render_leaderboard.long_input_lines([dict(r, task="native-benchmark-1024x256") for r in rows]), [])

    def test_long_input_table_says_how_far_the_clock_fell(self):
        # such a run counts at any fall, with the deepest one beside the number (cpu-cap-rule)
        rows = [dict(r, engine_version="v0.21.0", cpu_capped="true", cpu_cap_drop_pct="41.0") for r in self.long_speed("litert-lm-cpu", context="8192")]
        got, = render_leaderboard.long_input_rows(rows + self.long_answer("litert-lm-cpu", engine="v0.21.0"))
        self.assertEqual((got["decode_tps"], got["answer"]), (21.0, "answer passed"))
        self.assertIn("counted (long input), max drop 41.0 % (3 of 3 runs)", got["mark"])

    def test_long_input_exception_is_android_only(self):
        capped = dict(row(20.0, runtime="llama.cpp"), cpu_capped="true", cpu_cap_drop_pct="50.0")
        for platform in ("mac", "ios", "windows"):
            with self.subTest(platform=platform):
                r = dict(capped, platform=platform)
                self.assertFalse(render_leaderboard.shallow_cap(r))
                a = arm_row([r])
                self.assertEqual((a["n"], a["cpu_capped_n"], a["cpu_capped_counted_n"],
                                  a["cpu_capped_counted_max_drop"]), (0, 1, 0, None))
                self.assertTrue(render_leaderboard.shallow_cap(r, include_cpu_capped=True))
                shallow = dict(r, cpu_cap_drop_pct="15.0")
                self.assertTrue(render_leaderboard.shallow_cap(shallow))
                a = arm_row([shallow])
                self.assertEqual((a["cold_median"], a["cold_n"], a["cpu_capped_n"],
                                  a["cpu_capped_counted_n"], a["cpu_capped_counted_max_drop"]),
                                 (20.0, 1, 0, 1, 15.0))
        for task in ("short-chat", "native-benchmark-128x256", "long-contextual-1024-gen256",
                     "not-long-context-1024-gen256", "", None):
            with self.subTest(task=task):
                self.assertFalse(render_leaderboard.shallow_cap(dict(capped, task=task)))

    def test_an_old_number_says_how_many_days_ago_it_was_measured(self):
        captured = datetime.date.fromisoformat(self.render()[0][("llama.cpp", "org/gguf")]["captured"])
        for days, words in ((10, None), (11, "last measured 11 days ago")):
            with self.subTest(days=days), patch.object(sys.modules[__name__], "TODAY", captured + datetime.timedelta(days=days)):
                out, md, _, page = self.render()
                self.assertEqual(out[("llama.cpp", "org/gguf")]["age_days"], days)
                for text in (md, page):
                    self.assertEqual(f"({words})" in text, bool(words))         # beside the day in the detail table
                self.assertEqual(f" · {words}" in md, bool(words))              # in the grid
                self.assertEqual(f'<span class="flag stale">{words}</span>' in page, bool(words))
                self.assertNotRegex(md, r"· stale|\(stale\)")
                self.assertNotRegex(page, r">stale<|\(stale\)")
        said = render_dashboard.last_measured
        self.assertEqual([said({"stale": True, "age_days": 1}), said({"stale": False, "age_days": 1})], ["last measured 1 day ago", ""])
        self.assertEqual(said({"stale": True, "captured": "2026-10-06"}), "last measured on 2026-10-06")    # a file from before age_days

    def test_prompt_speed_of_a_cell_runs_to_the_first_token(self):
        """One number where a clock read the first output token, two where the run's own clock bounds it, the sure end where nothing does,
        and a short chat's number as it was. The rate that LiteRT-LM itself reports, 1,000, leaves the token out."""
        def runs(model, **more):
            return [dict(r, pass_state=render_leaderboard.FULL_PASS, **more) for r in session([30.0] * 3, [31.0] * 3, ["PASS"] * 3, model_id=model)]
        cells = "".join(f"android litert-lm org/{name} {task} backend=gpu context-tokens=2048\n" for name, task in (
            ("timed", "long-context-1024-gen256"), ("between", "long-context-1024-gen256"), ("unknown", "long-context-1024-gen256"), ("chat", "short-chat")))
        more = [f for f in ("first_step_ms", "first_step_max_ms", "pass_state") if f not in FIELDS]
        with patch.dict(globals(), FIELDS=FIELDS + more):
            out, md, history, page = self.render(cells, runs("org/timed", first_step_ms="300") + runs("org/between", first_step_max_ms="300", engine_version="v0.17.0")
                                                 + runs("org/unknown") + runs("org/chat", task="short-chat", prompt_tokens="20"))
        got = {name: out["litert-lm-gpu", f"org/{name}"] for name in ("timed", "between", "unknown", "chat")}
        self.assertEqual({c["prefill_tps"] for c in got.values()}, {1000.0}, "the old field keeps its meaning")
        self.assertEqual([round(got["timed"][k], 1) for k in ("prefill_low", "prefill_high")], [817.0, 817.0])      # 1,339 tokens in 1,339 + 300 ms
        low, high = got["between"]["prefill_low"], got["between"]["prefill_high"]
        self.assertEqual(round(low, 1), 817.0)
        self.assertEqual(high, 1000.0, "the upper bound is the rate without any first step")
        for name, words in (("timed", "817.0 (engine reports 1000.0)"), ("between", f"817.0–{high:,.1f} (engine reports 1000.0)"),
                            ("unknown", "1000.0 or less (first token not timed)"), ("chat", "1000.0")):
            with self.subTest(name=name):
                line = next(x for x in md.splitlines() if f"| `org/{name}` |" in x)
                self.assertIn(f" | {words} | ", line)
                self.assertIn(f"<td class=\"n\">{render_dashboard_html.esc(words)}</td>", next(x for x in page.splitlines() if f"<code>org/{name}</code>" in x))
                (past,) = [h for h in history if h["model_id"] == f"org/{name}"]
                self.assertEqual((past["prefill_low"], past["prefill_high"], past["prefill_note"]),
                                 tuple(round(v, 2) if isinstance(v, float) else v or "" for v in (got[name][k] for k in ("prefill_low", "prefill_high", "prefill_note"))))
        tip, _ = render_dashboard_html.grid_entry(got["unknown"], got["unknown"]["decode_tps"])
        self.assertIn("prefill 1000.0 tok/s or less (first token not timed)", tip)
        for text in (md, page):
            self.assertEqual(text.count("the prompt has too few tokens for a speed"), 1, "once, under the short chat's table")
        self.assertIn(" | 1000.0 (the engine's own, first pass) | ", next(x for x in md.splitlines() if "| `org/gguf` |" in x))

    def test_a_replaced_file_is_named_beside_its_number(self):
        words = render_leaderboard.public_files.REPLACED
        plain = self.render()
        with patch.object(render_leaderboard.public_files, "replaced", lambda model_id, *file: words if model_id == "org/gguf" else ""):
            out, md, _, page = self.render()
        self.assertEqual([c["file_note"] for c in out.values()].count(words), 1)
        self.assertEqual(md.count(f" ({words})"), 2)                                    # in the grid and in the detail table
        self.assertEqual(md.replace(f" ({words})", ""), plain[1])                      # and nothing else moves
        self.assertEqual((page.count(f'<span class="flag">{words}</span>'), page.count(f" ({words})")), (1, 1))

    def test_csv_carries_the_status_and_the_column(self):
        out, md, _, _ = self.render()
        with tempfile.TemporaryDirectory(prefix="render-rules-csv-") as tmp:
            render_dashboard.write_outputs(list(out.values()), md, os.path.join(tmp, "D.md"), tmp)
            with open(os.path.join(tmp, "dashboard-v1.csv"), newline="") as fh:
                got = {(r["arm"], r["model_id"]): r for r in csv.DictReader(fh)}
        # appended last: the text-check and CPU-cap counts, then (2026-10-08) a warm cell's cold_tps, then (2026-12-23) the
        # runs that ended badly, why a cell has no time to first token, the first passes' prefill and TTFT, what was still getting faster,
        # what the replies say of the number, the time from the program's start to the first word, the highest memory value since the start and
        # why the memory is compared with nothing, that nobody timed the first token, and what it is
        self.assertEqual(render_dashboard.CSV_FIELDS[-24:], ["text_fail", "cpu_capped", "cpu_capped_counted", "cold_tps",
                                                             "run_ended", "pass_state", "state_mark", "ttft_left_out",
                                                             "cold_prefill_tps", "cold_ttft_ms", "still_rising",
                                                             "reply_note", "text_left_out", "faster_form", "start_to_first_word_ms", "prefill_apart", "file_note",
                                                             "mem_peak_since_start_mb", "mem_apart", "ttft_estimate", "ttft_about", "prefill_low", "prefill_high", "prefill_note"])
        self.assertEqual(got[("litert-lm-gpu", "org/model")]["status"], "text-fail")
        self.assertEqual(got[("litert-lm-gpu", "org/model")]["decode_tps"], "")
        self.assertEqual(got[("litert-lm-cpu", "org/model")]["text_fail"], "2/5")


class SideBuild(unittest.TestCase):
    """A llama.cpp side build on the NPU / GPU (arms llama.cpp-npu / llama.cpp-gpu): the
    summary's backend_registered column, arm_row leaving a run whose device lines did not
    show the cell's device out of every pool, and the dashboard reading the npu cell from
    its own arm's rows — never the CPU arm's, whose cells row has no backend=."""

    def test_backend_registered_column_pool_and_cell(self):
        flagged = {"conditions": {"backendRegistered": [], "protocolFlags": ["backend-not-registered"]}}
        shown = {"conditions": {"backendRegistered": ["load_tensors: offloaded 29/29 layers to GPU"]}}
        self.assertEqual([build_summary.backend_registered_of(r) for r in (flagged, shown, {"conditions": {}}, {})],
                         ["false", "true", "", ""])
        npu = [dict(row(v, True, "PASS", False, "llama.cpp-npu", "org/gguf", m), backend_registered=b,
                    task="short-chat", context_tokens="")
               for m, v, b in ((60, 73.1, "true"), (61, 20.0, "false"), (62, 74.9, "true"))]
        a = arm_row(npu)
        self.assertEqual((a["cold_median"], a["cold_n"], a["n"], a["backend_off_n"]), (74.0, 2, 2, 1))
        b = arm_row(npu[:1] + npu[2:])   # the same session without the flagged run: the same pool
        pool = ("cold_median", "cold_n", "cold_spread", "n", "prefill", "ttft", "mem", "mem_peak")
        self.assertEqual({k: a[k] for k in pool}, {k: b[k] for k in pool})
        cpu = [dict(row(v, True, "", False, "llama.cpp", "org/gguf", m), task="short-chat", context_tokens="",
                    backend_registered="") for m, v in ((70, 30.0), (71, 31.0))]
        with tempfile.TemporaryDirectory(prefix="render-rules-side-") as tmp:
            summary = os.path.join(tmp, "device-runs.csv")
            with open(summary, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=FIELDS + CPU_FIELDS + BACKEND_FIELDS, extrasaction="ignore")
                w.writeheader()
                w.writerows(npu + cpu)
            cells = os.path.join(tmp, "fixture.cells")
            with open(cells, "w") as fh:
                fh.write("android llama.cpp org/gguf short-chat\n"
                         "android llama.cpp org/gguf short-chat backend=npu engine-build=b11469-snapdragon\n"
                         "android llama.cpp org/gguf short-chat backend=gpu engine-build=b11469-snapdragon\n")
            with patch.object(render_dashboard, "SUMMARY_CSV", summary), \
                 patch.object(render_dashboard, "ROOT", tmp):
                out, _ = render_dashboard.build(cells, os.path.join(tmp, "no-schedule.json"), 10, TODAY)
        got = {c["arm"]: (c["status"], c["decode_tps"], c["n"]) for c in out}
        self.assertEqual(got, {"llama.cpp": ("measured", 30.5, 2), "llama.cpp-npu": ("measured", 74.0, 2),
                               "llama.cpp-gpu": ("missing", None, 0)})



class ExecuTorchArm(unittest.TestCase):
    """executorch rows: backend= is the arm (executorch-<backend>) for the Android runner,
    the campaign driver and the dashboard alike; validate_cells keeps a row to an own export
    with its delegate, recipe alias and the export's allocation."""

    ROW = ("{plat} executorch own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048 {task} "
           "backend={backend} local=1 file=Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte "
           "recipe=et1.5.1-xnnpack-8da4w-g128-emb8{extra}\n")

    def cells(self, text):
        tmp = tempfile.TemporaryDirectory(prefix="render-rules-et-")
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "et.cells")
        with open(path, "w") as fh:
            fh.write(text)
        return path, tmp.name

    def test_the_arm_carries_the_delegate(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                        "android", "bench"))
        import run_campaign
        import run_cell
        for plat in ("android", "mac", "ios"):
            self.assertEqual(render_dashboard.arm_of(plat, "executorch", {"backend": "xnnpack"}), "executorch-xnnpack")
        self.assertEqual(render_dashboard.arm_of("android", "executorch", {"backend": "vulkan"}), "executorch-vulkan")
        self.assertEqual(run_cell.arm_name("executorch", "xnnpack"), "executorch-xnnpack")
        self.assertEqual(run_campaign.arm_of({"runtime": "executorch", "opts": {"backend": "qnn"}}), "executorch-qnn")
        self.assertTrue(run_cell.capture_stem("executorch", "xnnpack", "own-export/m", "short-chat")
                        .startswith("executorch-xnnpack_own-export_m_short-chat"))
        # the other runtimes' arms read as before
        self.assertEqual(render_dashboard.arm_of("mac", "litert-lm", {"backend": "gpu"}), "litert-lm")
        self.assertEqual(render_dashboard.arm_of("android", "llama.cpp", {}), "llama.cpp")

    def test_validate_cells_rows(self):
        good = (self.ROW.format(plat="android", task="short-chat", backend="xnnpack", extra="")
                + self.ROW.format(plat="android", task="long-context-1024-gen256", backend="xnnpack",
                                  extra=" context-tokens=2048")
                + self.ROW.format(plat="mac", task="short-chat", backend="xnnpack", extra=" runs=4")
                + self.ROW.format(plat="ios", task="short-chat", backend="xnnpack",
                                  extra=" context-tokens=2048 runs=4"))
        path, _ = self.cells(good)
        self.assertEqual(validate_cells.validate_file(path), ([], []))
        bad = {
            self.ROW.format(plat="android", task="short-chat", backend="gpu", extra=""): "backend=<qnn|vulkan|xnnpack>",
            self.ROW.format(plat="mac", task="short-chat", backend="vulkan", extra=""): "backend=<coreml|metal|mlx|xnnpack>",
            # the iPhone app links XNNPACK (project-executorch.yml; the lab build
            # project-ddp-executorch.yml also MLX) and records the cell's context-tokens= as the
            # run's allocation
            self.ROW.format(plat="ios", task="short-chat", backend="coreml", extra=" context-tokens=2048"):
                "backend=<mlx|xnnpack>",
            self.ROW.format(plat="ios", task="short-chat", backend="xnnpack", extra=""):
                "an ios executorch row needs context-tokens=",
            self.ROW.format(plat="ios", task="short-chat", backend="xnnpack", extra=" context-tokens=2048 runs=1"):
                "runs>=2",
            self.ROW.format(plat="android", task="long-context-1024-gen256", backend="xnnpack", extra=""):
                "needs context-tokens=",
            self.ROW.format(plat="android", task="long-context-1024-gen256", backend="xnnpack",
                            extra=" context-tokens=4096"): "the export allocates 2048",
            self.ROW.format(plat="mac", task="short-chat", backend="xnnpack", extra=" runs=1"): "runs>=2",
            self.ROW.format(plat="android", task="short-chat", backend="xnnpack", extra="").replace(
                "recipe=et1.5.1-xnnpack-8da4w-g128-emb8", "recipe=int4"): "not a bare bit width",
            self.ROW.format(plat="android", task="short-chat", backend="xnnpack", extra="").replace(
                " local=1", ""): "local=1 file=<name>.pte",
        }
        for line, want in bad.items():
            path, _ = self.cells(line)
            errors, _ = validate_cells.validate_file(path)
            self.assertTrue(any(want in e for e in errors), f"{want!r} not in {errors} for {line.strip()}")

    def test_the_dashboard_reads_the_arms_rows(self):
        mid = "own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048"
        et = [dict(row(v, True, "PASS", False, "executorch-xnnpack", mid, m), task="short-chat", model_file=mid.split("/")[1] + ".pte")
              for m, v in ((80, 124.5), (81, 135.0), (82, 120.0))]
        et.append(dict(row(999.0, True, "PASS", False, "executorch-xnnpack", mid, 84), task="short-chat",
                       model_file="another-export.pte"))   # another file of the same repo: not this row's number
        other = [dict(row(30.0, True, "PASS", False, "executorch-vulkan", mid, 83), task="short-chat")]
        path, tmp = self.cells(self.ROW.format(plat="android", task="short-chat", backend="xnnpack", extra="")
                               + self.ROW.format(plat="android", task="short-chat", backend="qnn", extra=""))
        summary = os.path.join(tmp, "device-runs.csv")
        with open(summary, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS + CPU_FIELDS)
            w.writeheader()
            w.writerows(et + other)
        with patch.object(render_dashboard, "SUMMARY_CSV", summary), patch.object(render_dashboard, "ROOT", tmp):
            out, _ = render_dashboard.build(path, os.path.join(tmp, "no-schedule.json"), 10, TODAY)
        got = {c["arm"]: (c["status"], c["decode_tps"], c["n"]) for c in out}
        self.assertEqual(got, {"executorch-xnnpack": ("measured", 124.5, 3), "executorch-qnn": ("missing", None, 0)})


class IPhoneBackend(unittest.TestCase):
    def test_validate_iphone_llama_backend(self):
        native = "native-benchmark-1024x256"
        backend_rule = "ios llama.cpp rows (backend=cpu|gpu)"
        cases = (
            (f"ios llama.cpp org/model {native}", None),
            (f"ios llama.cpp org/model {native} backend=cpu", None),
            (f"ios llama.cpp org/model {native} backend=gpu", None),
            (f"ios llama.cpp org/model {native} backend=npu", backend_rule),
            ("ios llama.cpp org/model short-chat", None),
            ("ios llama.cpp org/model short-chat backend=cpu", None),
            ("ios llama.cpp org/model short-chat backend=gpu", None),
            ("ios llama.cpp org/model short-chat backend=npu", backend_rule),
            (f"ios mlx-swift org/model {native}", None),
            (f"ios mlx-swift org/model {native} backend=cpu", backend_rule),
            (f"ios mlx-swift org/model {native} backend=gpu", backend_rule),
            (f"mac llama.cpp org/model {native}", None),
            (f"mac llama.cpp org/model {native} backend=gpu", backend_rule),
            (f"android llama.cpp org/model {native}", None),
            (f"android llama.cpp org/model {native} backend=cpu", "android llama.cpp takes backend=npu|gpu"),
        )
        with tempfile.TemporaryDirectory(prefix="validate-ios-backend-") as tmp:
            cells = pathlib.Path(tmp, "iphone.cells")
            for row, error in cases:
                with self.subTest(row=row):
                    cells.write_text(row + "\n")
                    errors, warnings = validate_cells.validate_file(cells)
                    if error is None:
                        self.assertEqual((errors, warnings), ([], []))
                    else:
                        self.assertTrue(any(error in message for message in errors), errors)


class IPhoneRest(unittest.TestCase):
    """cool-wait= on the iPhone's CPU text rows: every engine rests between its passes, for the same time."""
    TEXT = "long-context-1024-gen256"

    def errors(self, *rows):
        with tempfile.TemporaryDirectory(prefix="validate-ios-rest-") as tmp:
            cells = pathlib.Path(tmp, "iphone.cells")
            cells.write_text("\n".join(rows) + "\n")
            return validate_cells.validate_file(cells)[0]

    def test_the_cpu_rows_of_a_file_rest_alike(self):
        litert = f"ios litert-lm litert-community/Qwen3-4B/int8 {self.TEXT} backend=cpu"
        ort = f"ios onnxruntime-genai onnx-community/Qwen3-4B-ONNX {self.TEXT} backend=cpu context-tokens=2048 file=a revision=" + "0" * 40
        small = f"ios onnxruntime-genai onnx-community/Qwen3-0.6B-ONNX {self.TEXT} backend=cpu context-tokens=2048 file=a revision=" + "0" * 40
        self.assertEqual(self.errors(litert, ort, small), [])
        self.assertEqual(self.errors(litert + " cool-wait=240", ort + " cool-wait=240", small + " cool-wait=120"), [])
        self.assertTrue(any("on some of the ios CPU text rows only" in e for e in self.errors(litert + " cool-wait=240", ort)))
        self.assertTrue(any("for the same model" in e for e in
                            self.errors(litert + " cool-wait=240", ort + " cool-wait=120", small + " cool-wait=120")))

    def test_a_gpu_text_row_takes_no_rest(self):
        self.assertTrue(any("cool-wait= is for" in e for e in self.errors(
            f"ios litert-lm litert-community/Qwen3-4B {self.TEXT} cool-wait=60")))
        self.assertEqual(self.errors("ios litert-lm litert-community/Qwen3-4B native-benchmark-1024x256 cool-wait=60"), [])

    def test_the_runner_hands_it_to_the_app_and_the_record_keeps_it(self):
        root = pathlib.Path(__file__).resolve().parents[1]
        self.assertIn('extra+=(--cool-wait "$rest_s")', (root / "scripts/bench_matrix_iphone.sh").read_text())
        app = (root / "ios/BenchmarkApp/Sources/BenchmarkApp.swift").read_text()
        self.assertEqual(app.count("rested = w.waited"), 2)       # the text loop and the native loop
        self.assertIn("restBeforeSeconds: rested", app)
        schema = json.loads((root / "schema/result.v1.json").read_text())
        self.assertIn("restBeforeSeconds", json.dumps(schema["properties"]["conditions"]["properties"]))


class ProtocolRegime(unittest.TestCase):
    """A protocol cell (native-benchmark-*: one launch of an engine's own benchmark entry, its first
    call cold, the rest warm) headlines the protocol's regime on every platform and for
    every arm: the warm median where its session has warm runs, the cold median only where it has
    none (render_dashboard.headline_regime); a warm protocol cell carries its cold first-call median
    beside it (cold_tps). A text-task cell keeps its platform's regime."""

    CELLS = ("mac core-ai core-ai/m-stock-ctx2048 native-benchmark-1024x256 backend=ane context-tokens=2048\n"
             "mac litert-lm org/model native-benchmark-1024x256 context-tokens=2048\n"
             "mac litert-lm org/model long-context-1024-gen256 context-tokens=2048\n"
             "android llama.cpp org/gguf native-benchmark-1024x256\n"
             "android litert-lm org/model native-benchmark-1024x256 backend=gpu context-tokens=2048\n"
             "android litert-lm org/model long-context-1024-gen256 backend=gpu context-tokens=2048\n")

    @staticmethod
    def prow(decode, cold, plat, runtime, model_id, minute, task="native-benchmark-1024x256"):
        r = row(decode, cold, "", False, runtime, model_id, minute,
                campaign=f"results/raw/2026-10-08-fixture-{plat}")
        r.update(platform=plat, task=task, device=f"FIXTURE-{plat.upper()}")
        return r

    def test_headline_regime(self):
        hr = render_dashboard.headline_regime
        both, cold_only, warm_only = {"warm_n": 3, "cold_n": 1}, {"warm_n": 0, "cold_n": 2}, {"warm_n": 3, "cold_n": 0}
        for plat in ("mac", "ios", "android"):
            self.assertEqual(hr(plat, "native-benchmark-1024x256", both), "warm")
            self.assertEqual(hr(plat, "native-benchmark-1024x256", warm_only), "warm")
            self.assertEqual(hr(plat, "native-benchmark-1024x256", cold_only), "cold")
        # a text task reads its platform's regime whatever its pools hold
        self.assertEqual(hr("android", "long-context-1024-gen256", both), "cold")
        self.assertEqual(hr("mac", "long-context-1024-gen256", cold_only), "warm")

    def test_the_dashboard_reads_protocol_cells_by_the_rule(self):
        p = self.prow
        rows = ([p(50.9, True, "mac", "core-ai-ane", "core-ai/m-stock-ctx2048", 0)]       # trial 0
                + [p(v, False, "mac", "core-ai-ane", "core-ai/m-stock-ctx2048", m)          # trials 1..3
                   for m, v in ((1, 51.8), (2, 52.0), (3, 51.9))]
                # an older sitting: one benchmark() call per launch, every record cold
                + [p(v, True, "mac", "litert-lm", "org/model", m) for m, v in ((10, 60.0), (11, 62.0))]
                + [p(v, m == 20, "mac", "litert-lm", "org/model", m, "long-context-1024-gen256")
                   for m, v in ((20, 40.0), (21, 44.0), (22, 45.0), (23, 46.0))]
                # llama-bench: in-process repeats, recorded warm
                + [p(v, False, "android", "llama.cpp", "org/gguf", m) for m, v in ((30, 20.0), (31, 21.0))]
                # one launch with --runs 3: call 1 cold, calls 2..3 warm
                + [p(v, m == 40, "android", "litert-lm-gpu", "org/model", m)
                   for m, v in ((40, 30.0), (41, 33.0), (42, 34.0))]
                + [p(v, m == 50, "android", "litert-lm-gpu", "org/model", m, "long-context-1024-gen256")
                   for m, v in ((50, 25.0), (51, 28.0))])
        tmp = tempfile.TemporaryDirectory(prefix="render-rules-protocol-")
        self.addCleanup(tmp.cleanup)
        summary = os.path.join(tmp.name, "device-runs.csv")
        with open(summary, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDS + CPU_FIELDS + BACKEND_FIELDS + DROP_FIELDS)
            w.writeheader()
            w.writerows(rows)
        cells = os.path.join(tmp.name, "fixture.cells")
        with open(cells, "w") as fh:
            fh.write(self.CELLS)
        with patch.object(render_dashboard, "SUMMARY_CSV", summary), \
             patch.object(render_dashboard, "ROOT", tmp.name):
            out, _ = render_dashboard.build(cells, os.path.join(tmp.name, "no-schedule.json"), 10, TODAY)
            md = render_dashboard.render_md(out, cells, 10, TODAY)
        got = {(c["platform"], c["arm"], c["task"][:6]): (c["regime"], c["decode_tps"], c["n"], c["cold_tps"])
               for c in out}
        self.assertEqual(got, {
            # warm trials 1..3, the cold trial 0 beside them
            ("mac", "core-ai-ane", "native"): ("warm", 51.9, 3, 50.9),
            # no warm run in the session: the cold median, nothing beside it
            ("mac", "litert-lm", "native"): ("cold", 61.0, 2, None),
            ("mac", "litert-lm", "long-c"): ("warm", 45.0, 3, None),
            ("android", "llama.cpp", "native"): ("warm", 20.5, 2, None),
            ("android", "litert-lm-gpu", "native"): ("warm", 33.5, 2, 30.0),
            ("android", "litert-lm-gpu", "long-c"): ("cold", 25.0, 1, None),
        })
        # the grid says when a cell reads another regime than its device's header
        grid = md.split("<details>")
        self.assertIn("| 61.0 (cold) |", grid[0])
        self.assertTrue(any("20.5 (warm)" in g for g in grid))
        self.assertTrue(any("51.9 (cold first call 50.9)" in g for g in grid))


class CoverageTable(unittest.TestCase):
    """The table in results/summary/README.md says what is measured from the rows of device-runs.csv alone."""

    def lines(self, *rows):
        import coverage_table
        return [line.strip("| ").split(" | ") for line in coverage_table.section(rows).splitlines() if line.startswith("| ") and "---" not in line]

    @staticmethod
    def run_of(runtime, model="alpha", platform="android", device="SM-S942Q", **more):
        return dict(row(30, False, runtime=runtime, model_id=f"org/{model}"), model_file="", platform=platform, device=device, **more)

    def test_a_cell_counts_the_models_that_have_a_run_that_counts(self):
        run = self.run_of
        self.assertEqual(self.lines(
            run("litert-lm-gpu"), run("litert-lm-gpu"), run("litert-lm-npu"),
            run("litert-lm-gpu", "beta", device="SM-S942U1 (DDP m1q-36)", timestamp="2026-10-07T06:00:00Z"),    # a lab phone, one row with the own one
            run("litert-lm-cpu", text_check=OFF), run("litert-lm-cpu", decode_tps="", prefill_tps=""),          # no number: the CPU is not in the cell
            run("litert-lm-cpu", text_check=OFF, device="Pixel 8a"),                                            # nothing that counts: no line
            run("llama.cpp"), run("llama.cpp", platform="mac", device="Mac16,9"), run("newer-gpu", platform="mac", device="Mac16,9"),
            run("litert-lm", platform="ios", device="iPhone17,1 (DDP iphone16pro-18-3)"),
            run("litert-lm-gpu", platform="windows", device="A laptop"), run("litert-lm-gpu-igpu", platform="windows", device="A laptop")), [
                ["Device", "LiteRT-LM", "llama.cpp", "newer-gpu", "Newest run"],
                ["Galaxy S26", "GPU 2, NPU 1", "CPU 1", "–", "2026-10-07"],
                ["iPhone 16 Pro", "GPU 1", "–", "–", "2026-10-06"],
                ["Mac Studio (M4 Max)", "–", "GPU 1", "GPU 1", "2026-10-06"],
                ["A laptop", "GPU 1, integrated GPU 1", "–", "–", "2026-10-06"]])

    def test_a_capped_run_of_a_lab_phone_counts(self):
        run, more = self.run_of, {"task": "native-benchmark-1024x256", "cpu_capped": "true", "cpu_cap_drop_pct": "40.0"}
        self.assertEqual(self.lines(
            run("litert-lm-cpu", device="SM-S938U1 (DDP pa3q-35)", **more),
            run("litert-lm-cpu", **more), run("litert-lm-cpu", "beta")), [      # our own phone, this test, an older release: only beta counts
                ["Device", "LiteRT-LM", "Newest run"], ["Galaxy S25 Ultra", "CPU 1", "2026-10-06"], ["Galaxy S26", "CPU 1", "2026-10-06"]])

    def test_a_build_without_a_release_number_counts_only_where_no_release_ran_the_file_in_that_test(self):
        run, nightly = self.run_of, {"engine_version": "main-25016d6ef", "timestamp": "2026-10-07T06:00:00Z"}
        built = dict(run("litert-lm-cpu"), first_ever="True")       # the release ran it, and no run of it counts
        self.assertEqual(self.lines(built, run("litert-lm-cpu", **nightly), run("litert-lm-gpu", "beta")), [
            ["Device", "LiteRT-LM", "Newest run"], ["Galaxy S26", "GPU 1", "2026-10-06"]])
        for more in ({"model": "beta"}, {"task": "short-chat"}):        # another file, another test
            self.assertEqual(self.lines(built, run("litert-lm-cpu", **{**nightly, **more}), run("litert-lm-gpu", **nightly)), [
                ["Device", "LiteRT-LM", "Newest run"], ["Galaxy S26", "CPU 1, GPU 1", "2026-10-07"]])

    def test_tasks_without_a_text_speed_have_a_table_of_their_own(self):
        run, none = self.run_of, {"decode_tps": "", "prefill_tps": ""}
        self.assertEqual(self.lines(
            run("litert-lm-gpu", task="asr-rtf-some-set", **none), run("litert-lm-cpu", task="asr-rtf-some-set", **none),
            run("litert-lm-gpu", task="asr-rtf-some-set", platform="ios", device="iPhone19,2", **none),
            run("litert-cpu", task="tts-rtf-some-text", device="Pixel 11 Pro", **none), run("litert-cpu", task="tts-rtf-some-text", device="Pixel 8a", **none),
            run("litert-lm-gpu", task="a-new-task", **none)), [
                ["Device", "Newest run"], ["Task", "Runtime", "Devices"],
                ["[Speech recognition](../../docs/asr-rtf-v1.md), `asr-rtf-*`", "LiteRT-LM", "Galaxy S26: CPU, GPU; iPhone 18 Pro: GPU"],
                ["[Speech output](../../docs/tts-rtf-v1.md), `tts-rtf-*`", "LiteRT", "Pixel 8a: CPU; Pixel 11 Pro: CPU"],
                ["`a-new-task`", "LiteRT-LM", "Galaxy S26: GPU"]])

    def test_the_pages_it_names_are_there(self):
        import coverage_table
        top = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for _, _, about in coverage_table.OTHER_TASKS:
            self.assertTrue(os.path.isfile(os.path.join(top, about)), about)


class CliAndUpstreamAdditions(unittest.TestCase):
    """CLI flags (--raw-dir, --out-dir, --summary-csv, --cells, --include-cpu-capped) and
    Windows matrix / cells validation."""

    def test_build_summary_cli_raw_dir_out_dir_and_windows(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-cli-") as tmp:
            # 1) Empty raw dir produces a header-only device-runs.csv matching DEVICE_FIELDS
            empty_raw = os.path.join(tmp, "empty-raw")
            empty_out = os.path.join(tmp, "empty-out")
            os.makedirs(empty_raw)
            with patch.object(build_summary, "ROOT", tmp):
                self.assertIsNone(build_summary.main(["--raw-dir", empty_raw, "--out-dir", empty_out]))
            with open(os.path.join(empty_out, "device-runs.csv"), newline="") as fh:
                reader = csv.reader(fh)
                self.assertEqual(next(reader), build_summary.DEVICE_FIELDS)
                self.assertEqual(list(reader), [])
            # the table of what is measured is part of this repository's own summary only
            def readme(folder):
                with open(os.path.join(folder, "README.md"), encoding="utf-8") as fh:
                    return fh.read()
            head = "## Which runtime is measured on which device\n"
            self.assertNotIn(head, readme(empty_out))
            self.assertNotIn("beside-failures.csv", os.listdir(empty_out))
            self.assertIn("`beside-failures.csv` (omitted with `--raw-dir`)", readme(empty_out))
            own = os.path.join(tmp, "own")
            os.makedirs(own)
            with open(os.path.join(own, "coverage.md"), "w") as fh:
                fh.write("the file it was\n")
            with patch.object(build_summary, "ROOT", tmp), patch.object(build_summary, "OUT", own):
                build_summary.main([])
            self.assertEqual(sorted(os.listdir(own)), ["README.md", "beside-failures.csv", "device-runs.csv", "history.csv", "own-past.json", "quality.csv"])
            # the same text with the table in it: whoever reads the list of files or the notes by their lines finds them
            files, table, notes = re.fullmatch(f"(.*?)({head}.*?)## What the files hold\n\n(.*)", readme(own), re.S).groups()
            self.assertEqual(files + notes, readme(empty_out))
            self.assertIn("| Device | Newest run |\n", table)

            # 2) Two-level --raw-dir (repeatable per parent) reads <raw-dir>/<campaign>/*.jsonl and
            #    app-path*/device-jsonl JSONs while ignoring deeper .jsonl files (e.g. DDP collections).
            raw_root = os.path.join(tmp, "custom-raw")
            win_root = os.path.join(raw_root, "qwen3.5", "windows")
            and_root = os.path.join(raw_root, "qwen3.5", "android")
            win_camp = os.path.join(win_root, "2026-10-29-windows")
            and_camp = os.path.join(and_root, "2026-10-29-android", "app-path-android")
            os.makedirs(os.path.join(win_camp, "ddp"))
            os.makedirs(and_camp)
            with open(os.path.join(win_camp, "ddp", "collection.jsonl"), "w") as fh:
                fh.write(json.dumps({
                    "id": "ddp-col-1", "model": "string-model", "device": "string-device",
                    "metrics": {"decodeTokensPerSecond": 999.0},
                }) + "\n")
            with open(os.path.join(win_camp, "litert-lm-gpu_org_model_short-chat.jsonl"), "w") as fh:
                fh.write(json.dumps({
                    "schemaVersion": 1, "id": "win-rec-1", "runtime": "litert-lm-gpu",
                    "engineVersion": "21f113ea6eba", "timestamp": "2026-10-29T10:00:00Z",
                    "task": "short-chat", "model": {"id": "org/model", "quantization": "wi4b32_afp32"},
                    "device": {"systemName": "Windows", "modelIdentifier": "Precision 7960"},
                    "conditions": {"contextTokens": 2048, "textCheck": {"status": "PASS", "flags": []}},
                    "metrics": {"decodeTokensPerSecond": 182.5, "promptTokensPerSecond": 1400.0,
                                "firstTokenLatencyMS": 35.0, "memoryPeakResidentMB": 910.0, "coldRun": True},
                }) + "\n")
            with open(os.path.join(and_camp, "r1.json"), "w") as fh:
                json.dump({
                    "schemaVersion": 1, "id": "and-rec-1", "runtime": "litert-lm-cpu-ynnpack",
                    "engineVersion": "21f113ea6eba", "timestamp": "2026-10-29T10:05:00Z",
                    "task": "short-chat", "model": {"id": "org/model", "quantization": "wi4b32_afp32"},
                    "device": {"systemName": "Android", "modelIdentifier": "SM-S942U",
                               "ddp": {"deviceId": "m1q-36"}},
                    "conditions": {"contextTokens": 2048, "protocolFlags": ["cpu-capped"],
                                   "cpuMaxFreqMHz": {"policy6": {"min": 3100, "hw": 4742, "cpus": "6-7"}},
                                   "cpusAllowedList": "6-7",
                                   "textCheck": {"status": "PASS", "flags": []}},
                    "metrics": {"decodeTokensPerSecond": 29.4, "coldRun": True},
                }, fh)
            out_dir = os.path.join(tmp, "custom-summary")
            with patch.object(build_summary, "ROOT", tmp):
                build_summary.main(["--raw-dir", win_root, "--raw-dir", and_root, "--out-dir", out_dir])
            with open(os.path.join(out_dir, "device-runs.csv"), newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 2)
            got = {r["platform"]: r for r in rows}
            self.assertEqual(set(got), {"windows", "android"})
            self.assertEqual(got["windows"]["device"], "Precision 7960")
            self.assertEqual(got["windows"]["campaign"], "2026-10-29-windows")
            self.assertEqual(got["android"]["campaign"], "2026-10-29-android")
            self.assertEqual(got["android"]["cpu_cap_drop_pct"], "34.6")

    def test_include_cpu_capped_pools_deep_cpu_cap_with_warning_badge(self):
        # Synthetic short-chat CPU runs with a 40 % drop and no recorded starting ceiling.
        # By default the cell shows an unranked median. --include-cpu-capped pools the runs with a warning.
        capped = [dict(row(v, True, "PASS", False, "litert-lm-cpu-ynnpack", "org/model", m),
                       cpu_capped="true", cpu_max_freq="p0 1800/1800 p4 1440/2400",
                       cpu_cap_drop_pct="40.0", task="short-chat", context_tokens="2048")
                  for m, v in ((10, 31.2), (11, 32.0), (12, 30.8))]
        with tempfile.TemporaryDirectory(prefix="render-rules-inccap-") as tmp:
            summary = os.path.join(tmp, "device-runs.csv")
            with open(summary, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=FIELDS + CPU_FIELDS + BACKEND_FIELDS + DROP_FIELDS)
                w.writeheader()
                w.writerows(capped)
            cells = os.path.join(tmp, "ddp.cells")
            with open(cells, "w") as fh:
                fh.write("android litert-lm org/model short-chat backend=cpu ynnpack=1 "
                         "engine-build=side context-tokens=2048\n")
            no_sched = os.path.join(tmp, "no-schedule.json")

            # Default: excluded under cpu-cap-rule, and CSV headers match main byte-for-byte
            def_dir = os.path.join(tmp, "dash-def")
            self.assertEqual(render_dashboard.main([
                "--cells", cells, "--summary-csv", summary, "--raw-dir", tmp,
                "--schedule", no_sched, "--md", os.path.join(def_dir, "DASHBOARD.md"),
                "--out-dir", def_dir,
            ]), 0)
            out_def = json.load(open(os.path.join(def_dir, "dashboard-v1.json")))["cells"]
            self.assertEqual((out_def[0]["status"], out_def[0]["decode_tps"], out_def[0]["ceiling_fell"]), ("measured", 31.2, render_leaderboard.CEILING_NOTE))
            with open(os.path.join(def_dir, "dashboard-v1.csv"), newline="") as fh:
                self.assertEqual(next(csv.reader(fh)), render_dashboard.CSV_FIELDS)
            self.assertEqual(render_dashboard_html.main([
                "--json", os.path.join(def_dir, "dashboard-v1.json"),
                "--summary-csv", summary, "--raw-dir", tmp,
                "--out", os.path.join(def_dir, "dashboard-v1.html"),
                "--history", os.path.join(def_dir, "dashboard-v1-history.csv"),
            ]), 0)
            with open(os.path.join(def_dir, "dashboard-v1-history.csv"), newline="") as fh:
                self.assertEqual(next(csv.reader(fh)), render_dashboard_html.HISTORY_FIELDS)

            # Opt-in --include-cpu-capped via CLI: render_dashboard -> render_dashboard_html
            out_dir = os.path.join(tmp, "dash")
            md_path = os.path.join(out_dir, "DASHBOARD.md")
            html_path = os.path.join(out_dir, "dashboard-v1.html")
            hist_path = os.path.join(out_dir, "dashboard-v1-history.csv")
            self.assertEqual(render_dashboard.main([
                "--cells", cells, "--summary-csv", summary, "--raw-dir", tmp,
                "--schedule", no_sched, "--md", md_path, "--out-dir", out_dir,
                "--include-cpu-capped",
            ]), 0)
            payload = json.load(open(os.path.join(out_dir, "dashboard-v1.json")))
            self.assertTrue(payload.get("include_cpu_capped"))
            c = payload["cells"][0]
            self.assertEqual((c["status"], c["decode_tps"], c["n"], c["cpu_capped_counted"]),
                             ("measured", 31.2, 3, "3/3"))
            want_mark = "⚠ cpu-capped >15 %, counted (--include-cpu-capped), max drop 40.0 % (3 of 3 runs)"
            self.assertEqual(render_dashboard.cap_mark(c), want_mark)
            dash_csv = list(csv.DictReader(open(os.path.join(out_dir, "dashboard-v1.csv"), newline="")))
            self.assertEqual(dash_csv[0]["cpu_capped_counted_max_drop"], "40.0")

            md = open(md_path).read()
            self.assertIn(want_mark, md)
            self.assertIn("`--include-cpu-capped` active", md)
            self.assertIn("1 with runs cpu-capped >15 % on a CPU arm, counted (--include-cpu-capped, ⚠)", md)

            self.assertEqual(render_dashboard_html.main([
                "--json", os.path.join(out_dir, "dashboard-v1.json"),
                "--summary-csv", summary, "--raw-dir", tmp,
                "--out", html_path, "--history", hist_path,
            ]), 0)
            page = open(html_path).read()
            self.assertIn("--include-cpu-capped active", page)
            self.assertIn("flag warn\">cpu-capped &gt;15 %, counted (--include-cpu-capped), max drop 40.0 % (3 of 3 runs)",
                          page)
            hist = list(csv.DictReader(open(hist_path, newline="")))
            self.assertEqual(len(hist), 1)
            self.assertEqual(
                (hist[0]["arm"], hist[0]["decode_tps"], hist[0]["cpu_capped_counted"],
                 hist[0]["cpu_capped_counted_max_drop"]),
                ("litert-lm-cpu-ynnpack", "31.2", "3/3", "40.0"),
            )

    def test_validate_windows_cells(self):
        good = (
            "windows litert-lm org/model short-chat backend=cpu ynnpack=1 context-tokens=2048\n"
            "windows litert-lm org/model long-context-1024-gen256 backend=gpu context-tokens=2048\n"
            "windows llama.cpp org/gguf short-chat context-tokens=2048\n"
            "windows llama.cpp org/gguf long-context-1024-gen256 backend=gpu context-tokens=2048\n"
            "windows llama.cpp org/gguf short-chat backend=cuda context-tokens=2048\n"
            # one GPU row on each GPU: two cells (the adapter is part of the cell's identity), not a duplicate
            "windows litert-lm org/model short-chat backend=gpu context-tokens=2048\n"
            "windows litert-lm org/model short-chat backend=gpu adapter=igpu context-tokens=2048\n"
        )
        with tempfile.TemporaryDirectory(prefix="render-rules-wincells-") as tmp:
            p = os.path.join(tmp, "win.cells")
            with open(p, "w") as fh:
                fh.write(good)
            # windows rows are exempt from --catalog just like android rows
            self.assertEqual(validate_cells.validate_file(p, catalog={"litert-lm": [], "llama.cpp": []}),
                             ([], []))
            bad = {
                "windows mlx-swift org/model short-chat context-tokens=2048\n":
                    "windows v1 rows are litert-lm or llama.cpp",
                "windows litert-lm org/model short-chat context-tokens=2048\n":
                    "windows litert-lm needs backend=cpu|gpu",
                "windows llama.cpp org/gguf short-chat backend=cpu context-tokens=2048\n":
                    "windows llama.cpp takes no backend= (CPU), backend=gpu (the Vulkan asset) or backend=cuda",
                "windows litert-lm org/model short-chat backend=cuda context-tokens=2048\n":
                    "backend='cuda' (want cpu|gpu|npu)",
                "android llama.cpp org/gguf short-chat backend=cuda engine-build=b1\n":
                    "backend='cuda' (want cpu|gpu|npu)",
                "windows litert-lm org/model short-chat backend=gpu ynnpack=1 context-tokens=2048\n":
                    "ynnpack= is read for android litert-lm rows and mac / ios / windows litert-lm backend=cpu rows only",
                "windows litert-lm org/model short-chat backend=cpu ynnpack=0 context-tokens=2048\n":
                    "flags take only =1",
                "windows litert-lm org/model short-chat backend=gpu\n":
                    "windows rows need context-tokens=",
                "windows litert-lm org/model endurance-chat-10m backend=gpu context-tokens=2048\n":
                    "windows v1 supports prompt tasks and native-benchmark-<P>x<D> only",
                "windows litert-lm org/model native-benchmark-1024x256 backend=npu file=m.litertlm\n":
                    "a windows native-benchmark row runs on the CPU or a GPU",
                "windows llama.cpp org/gguf native-benchmark-1024x256 context-tokens=2048\n":
                    "no context-tokens= on a windows llama.cpp native-benchmark row",
                "windows litert-lm org/model native-benchmark-1024x256 backend=gpu\n":
                    "windows rows need context-tokens=",
                "windows litert-lm org/model short-chat backend=gpu regime=warm context-tokens=2048\n":
                    "regime=warm is an android litert-lm native-benchmark-<P>x<D> row, or a windows one",
                "mac litert-lm org/model native-benchmark-1024x256 regime=warm\n":
                    "and the Windows one (scripts/run_windows_matrix.py) only",
                # adapter= names the GPU of a litert-lm GPU row, and only the integrated one so far
                "windows litert-lm org/model short-chat backend=cpu adapter=igpu context-tokens=2048\n":
                    "adapter= names the GPU of a windows litert-lm backend=gpu row only",
                "windows llama.cpp org/gguf short-chat backend=gpu adapter=igpu context-tokens=2048\n":
                    "adapter= names the GPU of a windows litert-lm backend=gpu row only",
                "windows litert-lm org/model short-chat backend=gpu adapter=dgpu context-tokens=2048\n":
                    "adapter='dgpu' (want igpu)",
                "android litert-lm org/model short-chat backend=gpu adapter=igpu\n":
                    "adapter= is a windows litert-lm backend=gpu row's word only",
            }
            for line, want in bad.items():
                with open(p, "w") as fh:
                    fh.write(line)
                errors, _ = validate_cells.validate_file(p)
                self.assertTrue(any(want in e for e in errors), f"{want!r} not in {errors} for {line.strip()}")

    def test_windows_matrix_runner_plan_and_records_to_dashboard(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winrun-") as tmp:
            cells_path = os.path.join(tmp, "win.cells")
            with open(cells_path, "w") as fh:
                fh.write(
                    "windows litert-lm org/model short-chat backend=cpu ynnpack=1 context-tokens=2048 runs=2\n"
                    "windows llama.cpp org/gguf short-chat backend=gpu context-tokens=2048 runs=2\n"
                    "windows llama.cpp org/gguf short-chat backend=cuda context-tokens=2048 runs=2\n"
                    "windows litert-lm org/model short-chat backend=gpu adapter=igpu context-tokens=2048 runs=2\n"
                )
            litert_file = os.path.join(tmp, "model.litertlm")
            gguf_file = os.path.join(tmp, "model-Q4_0.gguf")
            for fpath in (litert_file, gguf_file):
                with open(fpath, "wb") as fh:
                    fh.write(b"x" * 1024)
            pins = run_windows_matrix.load_pins()
            vk_label = run_windows_matrix.pinned_label(pins, "gpu")
            vk_pin = pins[vk_label]
            cuda_label = run_windows_matrix.pinned_label(pins, "cuda")
            cuda_pin = pins[cuda_label]
            litert_sha = "ab" * 32
            extra_pins_path = os.path.join(tmp, "extra-pins.json")
            with open(extra_pins_path, "w") as fh:
                json.dump({"windows_litert-lm": {
                    "21f113ea6eba": {"litert_lm_advanced_main_windows_sha256": litert_sha},
                }}, fh)

            def fake_executor(plan, campaign_dir, args):
                inv = "inv-1"
                logs = campaign_dir / "host-logs" / inv
                logs.mkdir(parents=True, exist_ok=True)
                binaries = {run_windows_matrix.LITERT_EXE: litert_sha}
                for k, v in run_windows_matrix.llama_server_files(vk_pin).items():
                    binaries[f"llama-gpu/{k}"] = v
                for k, v in run_windows_matrix.llama_server_files(cuda_pin).items():
                    binaries[f"llama-cuda/{k}"] = v
                (logs / "host.json").write_text(json.dumps({
                    "model": "Precision 7960 Tower", "os": "Windows 11 Pro",
                    "cpu": "Intel Xeon w7-3455", "gpus": [{"name": "NVIDIA RTX 4090"}],
                    "memoryBytes": 64 * 2**30, "binaries": binaries,
                }))
                reply = ("Local on-device AI runs privately offline on your phone or workstation "
                         "without sending sensitive prompts to any cloud server.")
                litert_console = (
                    "I0000 00:00:1.0 1 litert_lm_lib.cc:1] Choose backend: cpu\n"
                    "max_tokens: 2048\nenable_ynnpack: 1\n"
                    "INFO: delegates/ynnpack/ynnpack_delegate.cc:1\n"
                    "I0000 00:00:1.1 1 litert_lm_lib.cc:2] Running single-turn conversation\n"
                    f"{reply}\n"
                    "BenchmarkInfo:\n  Time to first token: 0.050 s\n"
                    "  Prefill Turn 1: Processed 24 tokens in 20.0ms duration.\n"
                    "  Prefill Speed: 1200.0 tokens/sec\n"
                    "  Decode Turn 1: Processed 32 tokens in 400.0ms duration.\n"
                    "  Decode Speed: 80.0 tokens/sec\n"
                    "I0000 00:00:1.6 1 litert_lm_lib.cc:2] Running single-turn conversation\n"
                    f"{reply}\n"
                    "BenchmarkInfo:\n  Time to first token: 0.045 s\n"
                    "  Prefill Turn 1: Processed 24 tokens in 18.0ms duration.\n"
                    "  Prefill Speed: 1333.3 tokens/sec\n"
                    "  Decode Turn 1: Processed 32 tokens in 380.0ms duration.\n"
                    "  Decode Speed: 84.2 tokens/sec\n"
                )

                def server_console(log, first, second):
                    """A llama-server launch's log (run_job.ps1 Write-ServerLog): two answers, then the server's own log."""
                    out = "===TWO_PASS launch 1.0===\n===TWO_PASS ready 2.0===\n"
                    for n, (prompt, reply_tps) in enumerate((first, second), 1):
                        events = [{"choices": [{"delta": {"content": reply}}]}, {
                            "choices": [{"delta": {}, "finish_reason": "length"}],
                            "timings": {"cache_n": 0, "prompt_n": 24, "prompt_ms": 24000 / prompt, "prompt_per_second": prompt,
                                        "predicted_n": 32, "predicted_ms": 31000 / reply_tps, "predicted_per_second": reply_tps}}]
                        out += (f"===TWO_PASS pass {n} start {n + 1}.0 ceilings===\n===TWO_PASS pass {n} end {n + 1}.9===\n"
                                f"===TWO_PASS answer {n}===\n" + "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n")
                    return f"{out}===TWO_PASS server log===\n{log}===TWO_PASS stopped 1 ok===\n"

                llama_console = server_console(
                    "load_backend: using device Vulkan0 (NVIDIA RTX 4090)\n"
                    "load_tensors: Vulkan0 model buffer size = 512.00 MiB\n"
                    "load_tensors: offloaded 29/29 layers to GPU\n",
                    (250.0, 190.5), (2500.0, 195.5))
                cuda_console = server_console(
                    "ggml_cuda_init: found 1 CUDA devices (Total VRAM: 24564 MiB):\n"
                    "  Device 0: NVIDIA RTX 4090, compute capability 8.9, VMM: yes, VRAM: 24564 MiB\n"
                    "llama_prepare_model_devices: using device CUDA0 (NVIDIA RTX 4090) (0000:01:00.0) - 23000 MiB free\n"
                    "load_tensors: CUDA0 model buffer size = 512.00 MiB\n"
                    "load_tensors: offloaded 29/29 layers to GPU\n",
                    (3000.0, 200.5), (3100.0, 210.5))
                # the integrated GPU's run as the host's log carries it, run 1 the one that wrote the GPU caches
                igpu_console = litert_console.replace(
                    "Choose backend: cpu\nmax_tokens: 2048\nenable_ynnpack: 1\n"
                    "INFO: delegates/ynnpack/ynnpack_delegate.cc:1\n",
                    "Choose backend: gpu\nmax_tokens: 2048\n"
                    "I0000 00:00:1.05 1 environment.cc:526] Selected adapter: Intel(R) Graphics, arch=xe-3lpg, "
                    "vendor=intel, backend=Direct3D 12, adapterType=Integrated GPU\n"
                    "INFO: [gpu_registry.cc:121] Statically linked GPU accelerator registered.\n")
                self.assertNotEqual(igpu_console, litert_console)
                for r_idx, console in (("r00", litert_console), ("r01", llama_console), ("r02", cuda_console),
                                       ("r03", igpu_console)):
                    for run_i in (1, 2):
                        meta = {
                            "exitCode": 0, "timedOut": False,
                            # PowerShell Get-Date -Format o local offset with 7 fractional digits.
                            "start": f"2026-10-29T21:00:0{run_i}.1234567+09:00",
                            "elapsedSeconds": 1.2, "peakWorkingSetBytes": 800 * 2**20,
                            "command": "test.exe",
                        }
                        if r_idx == "r03":
                            meta.update(gpuPreference="GpuPreference=1;", gpuPreferenceRemoved=True,
                                        gpuCacheWrite=run_i == 1, gpuCachePurge=[])
                        (logs / f"{r_idx}_run{run_i}.json").write_text(json.dumps(meta))
                        (logs / f"{r_idx}_run{run_i}.log").write_text(console)
                clean, total = run_windows_matrix.write_records(
                    plan, campaign_dir, inv, litert_label="21f113ea6eba", pins=pins)
                # Also verify an unregistered litert_label lands as unknown (...).
                unpinned_dir = pathlib.Path(tmp) / "unpinned-camp"
                shutil.copytree(campaign_dir, unpinned_dir)
                run_windows_matrix.write_records(
                    plan, unpinned_dir, inv, litert_label="unpinned-label", pins=pins,
                    litert_pins={})
                unpinned_rec = json.loads(
                    (unpinned_dir / "litert-lm-cpu-ynnpack_org_model_short-chat.jsonl")
                    .read_text().splitlines()[-1]
                )
                self.assertTrue(unpinned_rec["engineVersion"].startswith("unknown ("))
                # the plan's launch of the igpu row carries what run_job.ps1 reads
                igpu_launch = plan.job["launches"][3]
                self.assertEqual((igpu_launch["adapter"], igpu_launch["gpuPreference"], igpu_launch["modelFile"]),
                                 ("igpu", "GpuPreference=1;", "model.litertlm"))
                self.assertIn("--preferred_device_substr=Intel", igpu_launch["args"])
                return 0 if clean == total == 8 else 1

            run_windows_matrix.register_executor("fake-lab", fake_executor)
            try:
                raw_dir = os.path.join(tmp, "raw")
                with patch.dict(os.environ, {
                    "BENCH_RAW_ROOT": raw_dir,
                    "BENCH_EXTRA_PINS": extra_pins_path,
                }):
                    rc = run_windows_matrix.main([
                        cells_path, "--executor", "fake-lab", "--campaign", "2026-10-29-win",
                        "--litert-label", "21f113ea6eba",
                        "--model-file", f"litert-lm:org/model={litert_file}",
                        "--model-file", f"llama.cpp:org/gguf={gguf_file}",
                    ])
                self.assertEqual(rc, 0)
            finally:
                run_windows_matrix.EXECUTORS.pop("fake-lab", None)

            litert_recs = [
                json.loads(ln) for ln in open(
                    os.path.join(
                        raw_dir, "2026-10-29-win",
                        "litert-lm-cpu-ynnpack_org_model_short-chat.jsonl",
                    )
                ) if ln.strip()
            ]
            llama_recs = [
                json.loads(ln) for ln in open(
                    os.path.join(
                        raw_dir, "2026-10-29-win",
                        "llama.cpp-gpu_org_gguf_short-chat.jsonl",
                    )
                ) if ln.strip()
            ]
            cuda_recs = [
                json.loads(ln) for ln in open(
                    os.path.join(raw_dir, "2026-10-29-win", "llama.cpp-cuda_org_gguf_short-chat.jsonl")
                ) if ln.strip()
            ]
            igpu_recs = [
                json.loads(ln) for ln in open(
                    os.path.join(raw_dir, "2026-10-29-win", "litert-lm-gpu-igpu_org_model_short-chat.jsonl")
                ) if ln.strip()
            ]
            self.assertEqual({r["runtime"] for r in igpu_recs}, {"litert-lm-gpu-igpu"})
            self.assertEqual(igpu_recs[0]["conditions"]["gpuAdapter"],
                             "Intel(R) Graphics, arch=xe-3lpg, vendor=intel, backend=Direct3D 12, "
                             "adapterType=Integrated GPU")
            self.assertEqual(igpu_recs[0]["conditions"]["gpuPreference"], "GpuPreference=1;")
            self.assertEqual([r["metrics"].get("firstEver", False) for r in igpu_recs], [True, False, False, False])
            self.assertEqual(cuda_recs[0]["engineVersion"], cuda_label)
            self.assertEqual(cuda_recs[0]["conditions"]["ggmlDevice"], "CUDA0")
            self.assertIn("Device 0: NVIDIA RTX 4090, compute capability 8.9",
                          cuda_recs[0]["conditions"]["backendRegistered"])
            self.assertEqual([r["metrics"].get("firstEver", False) for r in cuda_recs], [True, False, False, False])
            self.assertEqual(litert_recs[0]["engineVersion"], "21f113ea6eba")
            self.assertEqual(litert_recs[0]["timestamp"], "2026-10-29T12:00:01Z")
            self.assertEqual(
                litert_recs[0]["model"]["quantization"],
                "unrecorded (artifact name carries no quant label)",
            )
            self.assertEqual(llama_recs[0]["model"]["quantization"], "Q4_0")

            sum_dir = os.path.join(tmp, "summary")
            dash_dir = os.path.join(tmp, "dash")
            with patch.object(build_summary, "ROOT", tmp):
                build_summary.main(["--raw-dir", raw_dir, "--out-dir", sum_dir])
            self.assertEqual(render_dashboard.main([
                "--cells", cells_path, "--summary-csv", os.path.join(sum_dir, "device-runs.csv"),
                "--raw-dir", raw_dir, "--schedule", os.path.join(tmp, "no-sched.json"),
                "--md", os.path.join(dash_dir, "DASHBOARD.md"), "--out-dir", dash_dir,
            ]), 0)
            j = json.load(open(os.path.join(dash_dir, "dashboard-v1.json")))
            by_arm = {c["arm"]: (c["status"], c["decode_tps"], c["n"]) for c in j["cells"]}
            # two passes a run: the cell reads the first one, of the runs after the one that built the caches (firstEver)
            self.assertEqual(by_arm, {
                "litert-lm-cpu-ynnpack": ("measured", 80.0, 1),
                "llama.cpp-gpu": ("measured", 190.5, 1),
                "llama.cpp-cuda": ("measured", 200.5, 1),
                # the dashboard keys the igpu row by the arm its records carry: a cell of its own
                "litert-lm-gpu-igpu": ("measured", 80.0, 1),
            })
            self.assertEqual({c["arm"]: (c["regime"], c["cold_tps"]) for c in j["cells"]}, {
                arm: ("cold", None) for arm in ("litert-lm-cpu-ynnpack", "litert-lm-gpu-igpu", "llama.cpp-gpu", "llama.cpp-cuda")})
            with open(os.path.join(sum_dir, "device-runs.csv"), newline="") as fh:
                marks = [(r["cold_run"], r["first_ever"]) for r in csv.DictReader(fh) if r["runtime"] == "litert-lm-gpu-igpu"]
            self.assertEqual(marks, [("True", "True"), ("False", "True"), ("True", ""), ("False", "")])


class WindowsRunnerRows(unittest.TestCase):
    """The windows rows as a real machine meets them: a Gemma 4 GGUF, several files of one model id."""

    def cells(self, tmp, text):
        path = os.path.join(tmp, "win.cells")
        with open(path, "w") as fh:
            fh.write(text)
        return path

    def test_gemma4_gguf_thinking_off_is_one_cmd_safe_word(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-wingguf-") as tmp:
            cells = self.cells(tmp, "windows llama.cpp unsloth/gemma-4-E2B-it-GGUF short-chat backend=gpu "
                                    "file=gemma-4-E2B-it-Q4_K_M.gguf context-tokens=2048\n")
            specs = run_windows_matrix.parse_model_specs(
                ["llama.cpp:unsloth/gemma-4-E2B-it-GGUF=gemma-4-E2B-it-Q4_K_M.gguf:3106738272"])
            plan = run_windows_matrix.plan_job([cells], "c", run_windows_matrix.load_pins(), specs)
            args = run_windows_matrix.lab_args(plan.rows[0], "gemma-4-E2B-it-Q4_K_M.gguf", 128)
        at = args.index("--chat-template-kwargs")
        self.assertEqual(args[at + 1], r'"{\"enable_thinking\":false}"')
        self.assertNotIn("--device", args)
        # the row's llama-server gets the switch in its request, not on its command line
        self.assertNotIn("--chat-template-kwargs", plan.job["launches"][0]["args"])
        self.assertEqual(run_windows_matrix.server_request(plan.rows[0], "gemma-4-E2B-it-Q4_K_M.gguf")["chat_template_kwargs"],
                         {"enable_thinking": False})

    def test_other_metacharacters_still_refused(self):
        row = run_windows_matrix.WinRow(0, "litert-lm", "cpu", "org/m", "short-chat", 1, 2048, False, "litert-lm-cpu")
        with self.assertRaisesRegex(ValueError, "metacharacter"):
            run_windows_matrix.lab_args(row, "a&b.litertlm", 128)

    def test_file_picks_among_the_files_of_one_id(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winfile-") as tmp:
            cells = self.cells(tmp, (
                "windows litert-lm org/m short-chat backend=cpu file=m.litertlm context-tokens=2048\n"
                "windows litert-lm org/m short-chat backend=gpu file=m-gpu.litertlm context-tokens=2048\n"))
            specs = run_windows_matrix.parse_model_specs(
                ["litert-lm:org/m=m.litertlm:10", "litert-lm:org/m=m-gpu.litertlm:20"])
            plan = run_windows_matrix.plan_job([cells], "c", run_windows_matrix.load_pins(), specs)
            self.assertEqual(sorted((m["name"], m["bytes"]) for m in plan.job["models"]),
                             [("m-gpu.litertlm", 20), ("m.litertlm", 10)])
            self.assertIn("--model_path={model:m-gpu.litertlm}", plan.job["launches"][1]["args"])
            self.assertFalse(any(a.startswith("--enable_ynnpack") for a in plan.job["launches"][0]["args"]))
            # a row that names no file cannot pick among two
            bare = self.cells(tmp, "windows litert-lm org/m short-chat backend=cpu context-tokens=2048\n")
            with self.assertRaisesRegex(ValueError, "--model-file"):
                run_windows_matrix.plan_job([bare], "c", run_windows_matrix.load_pins(), specs)

    def test_two_files_of_one_arm_model_task_refused(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winstem-") as tmp:
            cells = self.cells(tmp, (
                "windows litert-lm org/m short-chat backend=gpu file=a.litertlm context-tokens=2048\n"
                "windows litert-lm org/m short-chat backend=gpu file=b.litertlm context-tokens=2048\n"))
            with self.assertRaisesRegex(ValueError, "share a capture file"):
                run_windows_matrix.load_rows([cells])

    def test_the_record_states_the_thread_count_its_log_states(self):
        head = "I0000 00:00:1.0 1 litert_lm_lib.cc:728] Choose backend: cpu\nnumber_of_threads: 4\nmax_tokens: 2048\n"
        with tempfile.TemporaryDirectory(prefix="render-rules-winthreads-") as tmp:
            clean, recs = self.records(tmp, "backend=cpu file=m.litertlm context-tokens=2048", head)
        self.assertEqual(clean, 1)
        self.assertEqual(recs[0]["conditions"]["threads"], 4)
        self.assertEqual(run_windows_matrix.engine_threads("x n_threads = 16 (n_threads_batch = 16) / 16"), 16)
        self.assertEqual(run_windows_matrix.engine_threads("no such line"), "engine default")

    def test_windows_cpu_refuses_explicit_ynnpack_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            cells = self.cells(tmp, "windows litert-lm org/m short-chat backend=cpu context-tokens=2048 ynnpack=0\n")
            with self.assertRaisesRegex(ValueError, "flags take only =1"):
                run_windows_matrix.load_rows([cells])

    def test_cpu_ynnpack_request_and_partitions(self):
        y = ("VERBOSE: Replacing 3 out of 3 node(s) with delegate (YNNPackDelegate) node, "
             "yielding 1 partitions for subgraph 0 (decode).\n")
        x = y.replace("YNNPackDelegate", "TfLiteXNNPackDelegate")
        for option, suffix, flag, request, echo, lines, kernels, flagged in (
                ("", "", None, "default", "auto", y, "ynnpack", False),
                ("", "", None, "default", None, y, "ynnpack", True),
                ("", "", None, "default", None, x, "xnnpack", False),
                ("ynnpack=1", "-ynnpack", "true", "on", None, "", "unknown", True),
                ("ynnpack=1", "-ynnpack", "true", "on", "1", x + y, "ynnpack", False)):
            with self.subTest(option=option, echo=echo), tempfile.TemporaryDirectory() as tmp:
                planned_line = f"windows litert-lm org/m short-chat backend=cpu context-tokens=2048 {option}"
                cells = self.cells(tmp, planned_line + "\n")
                planned, = run_windows_matrix.load_rows([cells])
                self.assertEqual(planned.arm, "litert-lm-cpu" + suffix)
                opts = validate_cells.parse_line(planned_line)[-1]
                self.assertEqual(render_dashboard.arm_of("windows", "litert-lm", opts), planned.arm)
                args = run_windows_matrix.lab_args(planned, "m.litertlm", 128)
                self.assertEqual([a for a in args if a.startswith("--enable_ynnpack")],
                                 [f"--enable_ynnpack={flag}"] if flag else [])
                settings = f"enable_ynnpack: {echo}\n" if echo else ""
                log = "max_tokens: 2048\n" + settings + lines + self.ITERATION * 2
                _, c, _, off = run_windows_matrix._launch_fields(planned, log, {"budget": 128})
                self.assertEqual(off, flagged)
                self.assertEqual(c["ynnpackRequested"], request)
                self.assertEqual(c["ynnpackMode"], echo)
                self.assertIs(c["enableYnnpack"], request == "on")
                self.assertEqual(c["cpuKernels"], kernels)
                self.assertEqual(c["ynnpackLines"], {"ops": 0, "partitions": lines.count(y)})

    def test_npu_row_runs_the_bundle_on_its_own_cache(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winnpu-") as tmp:
            cells = self.cells(tmp, "windows litert-lm org/m short-chat backend=npu file=m_intel_PTL.litertlm\n")
            specs = run_windows_matrix.parse_model_specs(["litert-lm:org/m=m_intel_PTL.litertlm:10"])
            plan = run_windows_matrix.plan_job([cells], "c", run_windows_matrix.load_pins(), specs)
            args = plan.job["launches"][0]["args"]
            self.assertIn("--backend=npu", args)
            self.assertIn("--litert_dispatch_lib_dir={tool_dir}", args)
            self.assertFalse([a for a in args if a.startswith("--max_num_tokens")])
            self.assertFalse([a for a in args if a.startswith("--use_hw_cache_update_for_npu")])
            # no file: nothing says which SoC's bundle; an allocation: a bundle has none to set
            for bad, want in (("backend=npu", "needs file="),
                              ("backend=npu file=m.litertlm context-tokens=2048", "no context-tokens=")):
                path = self.cells(tmp, f"windows litert-lm org/m short-chat {bad}\n")
                with self.assertRaisesRegex(ValueError, want):
                    run_windows_matrix.load_rows([path])

    # One engine process as the host's logs carry it (the line forms of LiteRT-LM v0.19.0's Windows tool).
    ITERATION = (
        "I0000 00:00:2.0 1 litert_lm_lib.cc:1310] Running single-turn conversation\n"
        "On-device AI means the model runs on your own phone or laptop, not on a server far away, so your words "
        "stay with you and the answers come back even with no network at all.\n"
        "I0000 00:00:3.0 1 litert_lm_lib.cc:461] BenchmarkInfo:\n"
        "  Time to first token: 0.26 s\n"
        "  Prefill Turns (Total 1 turns):\n"
        "    Prefill Turn 1: Processed 20 tokens in 231.7962ms duration.\n"
        "      Prefill Speed: 86.28 tokens/sec.\n"
        "  Decode Turns (Total 1 turns):\n"
        "    Decode Turn 1: Processed 128 tokens in 3.2842774s duration.\n"
        "      Decode Speed: 38.97 tokens/sec.\n")

    def records(self, tmp, row, head, model="m.litertlm", mid="org/m", start="2026-11-05T20:00:00.0000000+09:00",
                metas=({},), task="short-chat", reply=ITERATION):
        """write_records over fake host logs of one row, one run per metas entry (its fields over the defaults):
        (clean runs, the row's records)."""
        cells = self.cells(tmp, f"windows litert-lm {mid} {task} {row} runs={len(metas)}\n")
        specs = run_windows_matrix.parse_model_specs([f"litert-lm:{mid}={model}:10"])
        plan = run_windows_matrix.plan_job([cells], "c", run_windows_matrix.load_pins(), specs)
        camp = pathlib.Path(tmp) / "c"
        logs = camp / "host-logs" / "inv"
        logs.mkdir(parents=True)
        (logs / "host.json").write_text(json.dumps({"model": "PC", "os": "Windows 11", "cpu": "x", "binaries": {}}))
        for k, extra in enumerate(metas, 1):
            (logs / f"r00_run{k}.json").write_text(json.dumps({
                "exitCode": 0, "timedOut": False, "start": start, "elapsedSeconds": 10,
                "peakWorkingSetBytes": 1 << 30, "command": "tool", "before": {"quietGate": "quiet"},
                "after": {"cpuBusyPercent": 3}, **extra}))
            (logs / f"r00_run{k}.log").write_text(head + reply + reply)
        clean, _ = run_windows_matrix.write_records(plan, camp, "inv", litert_pins={}, harness="test")
        with open(camp / f"{plan.rows[0].stem}.jsonl") as fh:
            return clean, [json.loads(line) for line in fh]

    def test_a_question_about_something_else_does_not_ask_for_the_subject_of_the_short_chat(self):
        reply = self.ITERATION.replace("On-device AI means the model runs on your own phone or laptop, not on a server far away, so your words "
                                       "stay with you and the answers come back even with no network at all.",
                                       "The train was moving for 249 minutes, after taking away the two stops of twelve and nine minutes on the way.")
        self.assertNotIn("phone", reply)
        head = "I0000 00:00:1.0 1 litert_lm_lib.cc:728] Choose backend: cpu\nnumber_of_threads: 4\nmax_tokens: 2048\n"
        for task, clean in (("short-chat-sums-gen256", 1), ("short-chat", 0)):
            with self.subTest(task=task), tempfile.TemporaryDirectory(prefix="render-rules-topic-") as tmp:
                self.assertEqual(self.records(tmp, "backend=cpu file=m.litertlm context-tokens=2048", head, task=task, reply=reply)[0], clean)

    def test_the_mobile_schema_label_is_for_e2b_and_e4b_only(self):
        # Gemma 4 12B's .litertlm is 4 bits in every weight group (models/file-bits.json); its records say INT4 (QAT)
        mobile = ("wNa8o8 (int2/int4/int8 + int8 activations, QAT)", True)
        for arm in ("litert-lm", "litert-lm-cpu", "litert-lm-gpu"):
            for size, want in (("E2B", mobile), ("E4B", mobile), ("12B", ("INT4 (QAT)", False))):
                mid = f"litert-community/gemma-4-{size}-it-litert-lm"
                self.assertEqual(bench_common.corrected_quant(arm, mid, "INT4 (QAT)"), want, (arm, size))

    def test_a_file_replaced_on_the_hub_carries_the_replacements_label(self):
        # litert-community/Qwen3-0.6B's dynamic INT4 file was replaced under the same name on 2026-10-31
        # (bench_common.REPLACED_FILE_LABELS): a Windows run of it from that UTC date on carries the new content's
        # label in its record, a run before it the file name's label (run_cell.guess_quant)
        mid, fname = "litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
        old = run_windows_matrix.run_cell.guess_quant(fname)
        new = [lb for m, f, _since, carried, lb in bench_common.REPLACED_FILE_LABELS if (m, f) == (mid, fname)
               and old in carried][0]
        head = "I0000 00:00:1.0 1 litert_lm_lib.cc:728] Choose backend: cpu\nnumber_of_threads: 4\nmax_tokens: 2048\n"
        for start, want in (("2026-11-07T03:00:00.0000000+09:00", new), ("2026-10-31T08:00:00.0000000+09:00", old)):
            with tempfile.TemporaryDirectory(prefix="render-rules-winrepl-") as tmp:
                clean, recs = self.records(tmp, f"backend=cpu file={fname} context-tokens=2048", head, model=fname,
                                           mid=mid, start=start)
            self.assertEqual(clean, 1)
            self.assertEqual(recs[0]["model"]["quantization"], want, start)
        # the summary's correction reads a windows row as it reads an android one, on both arms; a mac row keeps the
        # label its catalog wrote
        for arm in ("litert-lm-cpu", "litert-lm-gpu", "litert-lm-gpu-igpu"):
            row = {"platform": "windows", "timestamp": "2026-11-06T18:00:00Z", "model_file": fname}
            self.assertEqual(bench_common.corrected_quant(arm, mid, old, row), (new, True))
            self.assertEqual(bench_common.corrected_quant(arm, mid, new, row), (new, False))
            self.assertEqual(bench_common.corrected_quant(arm, mid, old, dict(row, platform="mac")), (old, False))

    def test_the_hub_int4_label_on_the_iphone_18_pro(self):
        mid = "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32"
        fname = "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
        old = "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-graph build 2026-08-04)"
        new = "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-composite export; Hub file of 2026-10-31)"
        row = {"platform": "ios", "device": "iPhone19,2", "timestamp": "2026-12-01T15:55:44Z", "model_file": fname}
        for arm in ("litert-lm", "litert-lm-cpu"):
            with self.subTest(arm=arm):
                self.assertEqual(bench_common.corrected_quant(arm, mid, old, row), (new, True))
                for outside in (dict(row, timestamp="2026-11-30T23:59:59Z"),
                                dict(row, device="iPhone18,1"),
                                dict(row, platform="mac", device="Mac15,7"),
                                dict(row, model_file="Qwen3-0.6B.litertlm")):
                    self.assertEqual(bench_common.corrected_quant(arm, mid, old, outside), (old, False))
                self.assertEqual(bench_common.corrected_quant(arm, mid, "", row), ("", False))
                self.assertEqual(bench_common.corrected_quant(arm, "litert-community/Qwen3-0.6B", old, row), (old, False))
        self.assertEqual(bench_common.corrected_quant("litert-lm-gpu", mid, old, row), (old, False))
        self.assertEqual(bench_common.corrected_quant("litert-lm-cpu", mid, old, dict(row, platform="windows")),
                         (old, False))

    def test_the_hub_int4_label_on_the_mac_studio(self):
        mid = "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32"
        fname = "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
        old = "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-graph build 2026-08-04)"
        new = "INT4 (dynamic, block-32 weights, activations FP32, FP16 on a GPU; GPU-composite export; Hub file of 2026-10-31)"
        row = {"platform": "mac", "device": "Mac16,9", "timestamp": "2026-12-05T04:00:00Z", "model_file": fname}
        self.assertEqual(bench_common.corrected_quant("litert-lm", mid, old, row), (new, True))
        self.assertEqual(bench_common.corrected_quant("litert-lm-cpu", mid, old, row), (old, False))
        for outside in (dict(row, timestamp="2026-10-27T04:00:00Z"), dict(row, device="Mac15,7"),
                        dict(row, model_file="Qwen3-0.6B.litertlm")):
            self.assertEqual(bench_common.corrected_quant("litert-lm", mid, old, outside), (old, False))

    def test_an_older_record_reads_with_the_label_in_its_current_words(self):
        # a record keeps the label it was written with; the summary's row and the number's label say today's words,
        # and no label a runner writes now is one of the old ones
        pairs = [bench_common.REWORDED_LABELS[0],
                 ("INT4 (dynamic; GPU-composite export, external weights; Hub file of 2026-10-31)",
                  "INT4 (dynamic; GPU-composite export; Hub file of 2026-10-31)"),
                 ("INT4 (dynamic; 2026-08-05 graph, local candidate)", "INT4 (dynamic; 2026-08-05 graph, not on the Hub)"),
                 # the engine computes in FP16 on a GPU, whatever the file's name says
                 ("INT4 (dynamic, FP32 " + "act; CPU-recipe file)", "INT4 (dynamic, activations FP32, FP16 on a GPU; CPU-recipe file)"),
                 ("INT8 (dynamic, FP32 " + "act)", "INT8 (dynamic, activations FP32, FP16 on a GPU)"),
                 # but in FP32 where the file declares it
                 ("INT8 (FP32 " + "act; GPU-composite export 2026-11-05 65aafa4, Hub file's metadata, fp32 declared, not on the Hub)",
                  "INT8 (activations FP32; GPU-composite export 2026-11-05 65aafa4, Hub file's metadata, fp32 declared, not on the Hub)"),
                 ("int8 dynamic; with llm_model_type qwen3, local candidate", "int8 dynamic; with llm_model_type qwen3, not on the Hub")]
        for old, new in pairs:
            with self.subTest(old=old):
                record = {"runtime": "litert-lm-npu", "engineVersion": "0.21.0", "task": "short-chat", "timestamp": "2026-12-20T00:00:00Z",
                          "model": {"id": "org/m", "file": "m.litertlm", "quantization": old}, "device": {"systemName": "macOS"},
                          "metrics": {"decodeTokensPerSecond": 50.0, "coldRun": False}}
                row = build_summary.device_row("results/raw/c/app-path-native/x.json", record, {}, campaign="results/raw/c")
                self.assertEqual(row["quantization"], new)
                self.assertEqual(record["model"]["quantization"], old)
                self.assertEqual(bench_common.corrected_quant("litert-lm-npu", "org/m", old), (new, False))
                self.assertEqual(bench_common.current_label(new), new)
        with open(os.path.join(render_leaderboard.ROOT, "ios", "BenchmarkApp", "Sources", "Models", "ModelCatalog.swift"), encoding="utf-8") as fh:
            apple = re.findall(r'(?:quantization|displayName): "([^"]+)"', fh.read())
        written = [litertlm_npu_mac.QUANT, *(label for *_, label in bench_common.REPLACED_FILE_LABELS),
                   *run_windows_matrix.run_cell.ANDROID_QUANT_LABELS.values(), *apple]
        self.assertGreater(len(apple), 100)
        for label in written:
            self.assertEqual(bench_common.current_label(label), label)
        self.assertEqual(litertlm_npu_mac.QUANT, pairs[0][1])
        for none in (None, ""):
            self.assertEqual(bench_common.current_label(none), none)

    def test_a_runs_host_reads_pass_into_each_of_its_records(self):
        # run_job.ps1 (2026-11-07) writes the SSH connections sshd accepted during the engine process and the logical
        # processors' counters over it: every iteration record of the run carries both as the job wrote them, a null
        # count with its reason too, and a run an older job script wrote carries neither key
        head = "I0000 00:00:1.0 1 litert_lm_lib.cc:728] Choose backend: cpu\nnumber_of_threads: 4\nmax_tokens: 2048\n"
        ssh = {"accepted": 2, "atSeconds": [12.5, 42.6]}
        cpu = {"seconds": 61.2, "busyPercent": {"0,0": 97.1, "_Total": 40.2}, "performancePercent": {"0,0": 88.0},
               "performanceLimitPercent": {"0,0": 100.0}, "performanceLimitFlags": {}}
        unread = ({"accepted": None, "reason": "the OpenSSH/Operational log was not read: x"},
                  {"reason": "Processor Information not read: y"})
        with tempfile.TemporaryDirectory(prefix="render-rules-winhost-") as tmp:
            clean, recs = self.records(tmp, "backend=cpu file=m.litertlm context-tokens=2048", head,
                                       metas=({"sshConnections": ssh, "hostCpu": cpu},
                                              {"sshConnections": unread[0], "hostCpu": unread[1]}, {}))
        self.assertEqual(clean, 3)
        runs = {}
        for r in recs:
            runs.setdefault(r["conditions"]["launchID"], []).append(r["conditions"])
        read, unreadable, older = runs.values()
        self.assertTrue(read and unreadable and older)
        for c in read:
            self.assertEqual((c["sshConnections"], c["hostCpu"]), (ssh, cpu))
        for c in unreadable:
            self.assertEqual((c["sshConnections"], c["hostCpu"]), unread)
        for c in older:
            self.assertNotIn("sshConnections", c)
            self.assertNotIn("hostCpu", c)
        # recorded, never judged: neither read adds a flag
        self.assertEqual({f for c in read + unreadable for f in c["protocolFlags"]}, set())

    def test_a_runs_engine_qos_passes_into_each_of_its_records(self):
        # run_job.ps1 (2026-11-09) writes what -EngineQos did to the run's engine process: every iteration record
        # of the run carries it as the job wrote it, the runs that set nothing too, and a run an older job script wrote
        # carries no key; never a flag
        head = "I0000 00:00:1.0 1 litert_lm_lib.cc:728] Choose backend: cpu\nnumber_of_threads: 4\nmax_tokens: 2048\n"
        states = (
            {"mode": "alt", "state": "high", "engineStartToSetSeconds": 0.041,
             "readBack": {"controlMask": 1, "stateMask": 0}},
            {"mode": "alt", "state": "none"},
            {"mode": "on", "state": "no-pid"},
            {"mode": "on", "state": "error", "engineStartToSetSeconds": 0.052,
             "error": "SetProcessInformation: Windows error 87"},
        )
        with tempfile.TemporaryDirectory(prefix="render-rules-winqos-") as tmp:
            clean, recs = self.records(tmp, "backend=cpu file=m.litertlm context-tokens=2048", head,
                                       metas=tuple({"engineQos": q} for q in states) + ({},))
        self.assertEqual(clean, 5)
        runs = {}
        for r in recs:
            runs.setdefault(r["conditions"]["launchID"], []).append(r["conditions"])
        got = list(runs.values())
        self.assertEqual([len(conds) for conds in got], [2] * 5)
        for conds, want in zip(got, states):
            self.assertEqual([c["engineQos"] for c in conds], [want, want])
        for c in got[4]:
            self.assertNotIn("engineQos", c)
        self.assertEqual({f for conds in got for c in conds for f in c["protocolFlags"]}, set())

    NPU_HEAD = ("I0000 00:00:1.0 1 litert_lm_lib.cc:728] Choose backend: npu\nmax_tokens: 0\n"
                "RegisterAccelerator: ptr=000001C4D6DD87A0, name=NpuAccelerator\n"
                "INFO: [invocation_context.cc:297] OpenVINO partition '(unnamed)' using device: NPU\n")

    def test_npu_records_hold_the_device_not_an_allocation(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winnpurec-") as tmp:
            clean, recs = self.records(tmp, "backend=npu file=gemma-4-E2B-it_intel_PTL.litertlm", self.NPU_HEAD,
                                       model="gemma-4-E2B-it_intel_PTL.litertlm")
        self.assertEqual(clean, 1)
        cond = recs[0]["conditions"]
        self.assertEqual(cond["protocolFlags"], [])
        self.assertEqual(cond["contextTokens"], "aot-fixed-4096")
        self.assertIn("OpenVINO partition '(unnamed)' using device: NPU", cond["backendRegistered"])
        self.assertEqual(cond["hostBefore"], {"quietGate": "quiet"})
        self.assertEqual(cond["hostAfter"], {"cpuBusyPercent": 3})
        self.assertIn("Intel PTL NPU bundle", recs[0]["model"]["quantization"])

    def test_npu_record_of_a_bundle_on_another_device_is_flagged(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winnpuoff-") as tmp:
            clean, recs = self.records(tmp, "backend=npu file=other.litertlm",
                                       self.NPU_HEAD.replace("device: NPU", "device: CPU"), model="other.litertlm")
        self.assertEqual(clean, 0)
        self.assertIn("backend-not-registered", recs[0]["conditions"]["protocolFlags"])
        self.assertEqual(recs[0]["conditions"]["contextTokens"], "aot-fixed (cache length unrecorded)")

    def test_gpu_record_on_the_other_adapter_is_flagged(self):
        head = ("I0000 00:00:1.0 1 litert_lm_lib.cc:728] Choose backend: gpu\nmax_tokens: 2048\n"
                "I0000 00:00:1.5 1 environment.cc:526] Selected adapter: Intel(R) Graphics, vendor=intel, "
                "backend=Direct3D 12, adapterType=Integrated GPU\n"
                "INFO: [gpu_registry.cc:121] Statically linked GPU accelerator registered.\n")
        with tempfile.TemporaryDirectory(prefix="render-rules-wingpuoff-") as tmp:
            clean, recs = self.records(tmp, "backend=gpu file=m.litertlm context-tokens=2048", head)
        self.assertEqual(clean, 0)
        cond = recs[0]["conditions"]
        self.assertTrue(cond["backendOffReason"].startswith("Selected adapter: Intel"))
        self.assertIn("backend-not-registered", cond["protocolFlags"])
        self.assertEqual(cond["gpuAccelerator"], "static-source")
        self.assertTrue(cond["gpuAdapter"].startswith("Intel(R) Graphics"))
        self.assertIsNone(cond["gpuPreference"])

    GPU_HEAD = ("I0000 00:00:1.0 1 litert_lm_lib.cc:728] Choose backend: gpu\nmax_tokens: 2048\n"
                "I0000 00:00:1.5 1 environment.cc:526] Selected adapter: {adapter}\n"
                "INFO: [gpu_registry.cc:121] Statically linked GPU accelerator registered.\n")
    INTEL = "Intel(R) Graphics, arch=xe-3lpg, vendor=intel, backend=Direct3D 12, adapterType=Integrated GPU"
    NVIDIA = ("NVIDIA GeForce RTX 5080 Laptop GPU, arch=blackwell, vendor=nvidia, backend=Direct3D 12, "
              "adapterType=Discrete GPU")
    APPLIED = {"gpuPreference": "GpuPreference=1;", "gpuPreferenceRemoved": True}

    def test_adapter_row_is_its_own_arm_with_the_preference_in_its_launch(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winadapter-") as tmp:
            cells = self.cells(tmp, (
                "windows litert-lm org/m short-chat backend=gpu file=m.litertlm context-tokens=2048\n"
                "windows litert-lm org/m short-chat backend=gpu adapter=igpu file=m.litertlm context-tokens=2048\n"))
            specs = run_windows_matrix.parse_model_specs(["litert-lm:org/m=m.litertlm:10"])
            plan = run_windows_matrix.plan_job([cells], "c", run_windows_matrix.load_pins(), specs)
            # the same exe and file on two GPUs: two arms, two capture files (no "share a capture file" refusal)
            self.assertEqual([r.arm for r in plan.rows], ["litert-lm-gpu", "litert-lm-gpu-igpu"])
            dflt, igpu = plan.job["launches"]
            self.assertEqual((dflt["adapter"], dflt["modelFile"]), ("", "m.litertlm"))
            self.assertNotIn("gpuPreference", dflt)
            self.assertEqual((igpu["adapter"], igpu["gpuPreference"], igpu["modelFile"]),
                             ("igpu", "GpuPreference=1;", "m.litertlm"))
            self.assertIn("--preferred_device_substr=NVIDIA", dflt["args"])
            self.assertIn("--preferred_device_substr=Intel", igpu["args"])
            self.assertEqual([a for a in dflt["args"] if "preferred_device" not in a],
                             [a for a in igpu["args"] if "preferred_device" not in a])
            # the dashboard reads the cells file to the same arms
            self.assertEqual([render_dashboard.arm_of(*validate_cells.parse_line(ln)[0:2], validate_cells.parse_line(ln)[4])
                              for ln in open(cells).read().splitlines()], ["litert-lm-gpu", "litert-lm-gpu-igpu"])
            # adapter= on a row that is not a LiteRT-LM GPU row stops the plan
            bad = self.cells(tmp, "windows litert-lm org/m short-chat backend=cpu adapter=igpu file=m.litertlm "
                                  "context-tokens=2048\n")
            with self.assertRaisesRegex(ValueError, "adapter= is igpu on a litert-lm backend=gpu row only"):
                run_windows_matrix.load_rows([bad])

    def test_igpu_record_holds_the_adapter_its_log_selected(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winigpu-") as tmp:
            clean, recs = self.records(tmp, "backend=gpu adapter=igpu file=m.litertlm context-tokens=2048",
                                       self.GPU_HEAD.format(adapter=self.INTEL), metas=(self.APPLIED,))
        self.assertEqual(clean, 1)
        cond = recs[0]["conditions"]
        self.assertEqual((recs[0]["runtime"], cond["gpuAdapter"], cond["gpuPreference"]),
                         ("litert-lm-gpu-igpu", self.INTEL, "GpuPreference=1;"))
        self.assertEqual(cond["protocolFlags"], [])
        self.assertNotIn("backendOffReason", cond)

    def test_igpu_record_on_another_gpu_or_without_its_preference_is_not_counted(self):
        cases = (
            # the log selected the discrete GPU: the run measured that GPU
            (self.GPU_HEAD.format(adapter=self.NVIDIA), self.APPLIED, "Selected adapter: NVIDIA", "backend-not-registered"),
            # no adapter line: nothing says which GPU ran
            (self.GPU_HEAD.replace("I0000 00:00:1.5 1 environment.cc:526] Selected adapter: {adapter}\n", ""),
             self.APPLIED, "no Selected adapter: line", "backend-not-registered"),
            # the job script read no preference back (an older run_job.ps1, or the value did not stick): whatever
            # its log selected, the run is not a run of the cell
            (self.GPU_HEAD.format(adapter=self.INTEL), {}, "no GpuPreference=1; on the tool", "gpu-preference-not-applied"),
        )
        first = []
        for i, (head, meta, reason, flag) in enumerate(cases):
            with tempfile.TemporaryDirectory(prefix="render-rules-winigpuoff-") as tmp:
                clean, recs = self.records(tmp, "backend=gpu adapter=igpu file=m.litertlm context-tokens=2048", head,
                                           metas=(meta,))
            self.assertEqual(clean, 0, i)
            cond = recs[0]["conditions"]
            self.assertIn(flag, cond["protocolFlags"], i)
            self.assertIn("backend-not-registered", cond["protocolFlags"], i)
            if reason:
                self.assertTrue(cond["backendOffReason"].startswith(reason), (i, cond.get("backendOffReason")))
            first.append(recs[0])
        # the summary carries each as backend_registered false, which arm_row keeps out of the pool
        self.assertEqual([build_summary.backend_registered_of(r) for r in first], ["false"] * 3)
        self.assertEqual(arm_row([{"first_ever": "False", "cold_run": "True", "decode_tps": "40.0", "prefill_tps": "",
                                   "ttft_ms": "", "backend_registered": "false", "engine_version": "v", "campaign": "c",
                                   "timestamp": "2026-11-07T00:00:00Z", "runtime": "litert-lm-gpu-igpu",
                                   "model_id": "org/m", "quantization": "q", "mem_footprint_median_mb": "",
                                   "mem_resident_median_mb": "", "platform": "windows", "task": "short-chat"}])["n"], 0)

    def test_a_run_that_writes_the_gpu_caches_is_first_ever_wherever_it_falls(self):
        # run 2 found no GPU cache of its file (the job removed them when the adapter changed): it compiled and wrote
        # them, so its first conversation is the cache build, not the engine's speed
        with tempfile.TemporaryDirectory(prefix="render-rules-wincachewrite-") as tmp:
            clean, recs = self.records(tmp, "backend=gpu adapter=igpu file=m.litertlm context-tokens=2048",
                                       self.GPU_HEAD.format(adapter=self.INTEL),
                                       metas=(dict(self.APPLIED, gpuCacheWrite=True),
                                              dict(self.APPLIED, gpuCacheWrite=True,
                                                   gpuCachePurge=["m.litertlm_1_10_mldrift_program_cache.bin"]),
                                              dict(self.APPLIED, gpuCacheWrite=False)))
        self.assertEqual(clean, 3)
        self.assertEqual([(r["metrics"].get("firstEver", False), r["conditions"]["iterationIndex"]) for r in recs],
                         [(True, 1), (False, 2), (True, 1), (False, 2), (False, 1), (False, 2)])
        self.assertEqual(recs[2]["conditions"]["gpuCachePurge"], ["m.litertlm_1_10_mldrift_program_cache.bin"])
        self.assertNotIn("gpuCachePurge", recs[4]["conditions"])

    def rows_records(self, tmp, lines, specs, head, metas):
        """write_records over fake host logs of a plan of several rows (lines: the cells file's), one run per
        metas[row id] entry (its fields over the defaults), every log the head and two iterations: (clean runs,
        {row id: the row's records})."""
        cells = self.cells(tmp, "".join(f"{line}\n" for line in lines))
        plan = run_windows_matrix.plan_job([cells], "c", run_windows_matrix.load_pins(),
                                           run_windows_matrix.parse_model_specs(specs))
        camp = pathlib.Path(tmp) / "c"
        logs = camp / "host-logs" / "inv"
        logs.mkdir(parents=True)
        (logs / "host.json").write_text(json.dumps({"model": "PC", "os": "Windows 11", "cpu": "x", "binaries": {}}))
        for row in plan.rows:
            for k, extra in enumerate(metas[row.row_id], 1):
                (logs / f"{row.row_id}_run{k}.json").write_text(json.dumps({
                    "exitCode": 0, "timedOut": False, "start": "2026-11-05T20:00:00.0000000+09:00",
                    "elapsedSeconds": 10, "peakWorkingSetBytes": 1 << 30, "command": "tool", **extra}))
                (logs / f"{row.row_id}_run{k}.log").write_text(head + self.ITERATION + self.ITERATION)
        clean, _ = run_windows_matrix.write_records(plan, camp, "inv", litert_pins={}, harness="test")
        recs = {}
        for row in plan.rows:
            with open(camp / f"{row.stem}.jsonl") as fh:
                recs[row.row_id] = [json.loads(line) for line in fh]
        return clean, recs

    CPU_HEAD = "I0000 00:00:1.0 1 litert_lm_lib.cc:728] Choose backend: cpu\nnumber_of_threads: 4\nmax_tokens: 2048\n"

    def test_a_row_after_a_clean_row_of_its_arm_file_and_context_is_not_first_ever(self):
        # two rows of one arm, model file and context in one job (their tasks differ): the first row's clean run built
        # the engine caches that the second row's runs read, so only the first row's run 1 is the cache build
        row = "backend=cpu file=m.litertlm context-tokens=2048 runs=2"
        lines = [f"windows litert-lm org/m {task} {row}" for task in ("short-chat", "long-context-1024-gen256")]
        with tempfile.TemporaryDirectory(prefix="render-rules-winsamekey-") as tmp:
            clean, recs = self.rows_records(tmp, lines, ["litert-lm:org/m=m.litertlm:10"], self.CPU_HEAD,
                                            {"r00": ({}, {}), "r01": ({}, {})})
        self.assertEqual(clean, 4)
        self.assertEqual({(r["runtime"], r["model"]["file"], r["conditions"]["contextTokens"])
                          for rows in recs.values() for r in rows}, {("litert-lm-cpu", "m.litertlm", 2048)})
        self.assertEqual({k: [(r["metrics"].get("firstEver", False), r["conditions"]["iterationIndex"]) for r in rows]
                          for k, rows in recs.items()},
                         {"r00": [(True, 1), (False, 2), (False, 1), (False, 2)],
                          "r01": [(False, 1), (False, 2), (False, 1), (False, 2)]})

    def test_a_run_after_an_unclean_run_of_its_row_is_first_ever_whatever_ran_before(self):
        # the second row's run 1 exited 1, so no clean run has built its file's caches yet: its run 2 is still the
        # cache build, though the first row (another file) ran clean before it
        lines = [f"windows litert-lm org/{m} short-chat backend=cpu file={m}.litertlm context-tokens=2048 runs={n}"
                 for m, n in (("a", 1), ("b", 2))]
        specs = [f"litert-lm:org/{m}={m}.litertlm:10" for m in ("a", "b")]
        with tempfile.TemporaryDirectory(prefix="render-rules-winunclean-") as tmp:
            clean, recs = self.rows_records(tmp, lines, specs, self.CPU_HEAD,
                                            {"r00": ({},), "r01": ({"exitCode": 1}, {})})
        self.assertEqual(clean, 2)
        self.assertIn("engine-exit-1", recs["r01"][0]["conditions"]["protocolFlags"])
        self.assertEqual({k: [(r["metrics"].get("firstEver", False), r["conditions"]["iterationIndex"]) for r in rows]
                          for k, rows in recs.items()},
                         {"r00": [(True, 1), (False, 2)],
                          "r01": [(True, 1), (False, 2), (True, 1), (False, 2)]})


class WindowsSshExecutor(unittest.TestCase):
    """scripts/windows_ssh_executor.py with its transport faked: the job goes up, its logs come down as records."""

    EXE_SHA, DLL_SHA = "a" * 64, "b" * 64

    def run_job(self, tmp, invocation=None, label="v", host_exe_sha=EXE_SHA, runs=1):
        import windows_ssh_executor as ex
        cells = os.path.join(tmp, "win.cells")
        with open(cells, "w") as fh:
            fh.write(f"windows litert-lm org/m short-chat backend=npu file=m_intel_PTL.litertlm runs={runs}\n")
        specs = run_windows_matrix.parse_model_specs(["litert-lm:org/m=m_intel_PTL.litertlm:10"])
        plan = run_windows_matrix.plan_job([cells], "c", run_windows_matrix.load_pins(), specs)
        seen = {"commands": [], "job": None, "waits": []}
        # the build's own registry entry, as build_litert_lm.ps1 writes it beside the tool
        extra = os.path.join(tmp, "pins-v.json")
        with open(extra, "w") as fh:
            json.dump({"windows_litert-lm": {"v": {"engine_version": "v0.19.0", "dll_files": {"x.dll": self.DLL_SHA},
                                                  "litert_lm_advanced_main_windows_sha256": self.EXE_SHA}}}, fh)

        def fake_ssh(command, timeout=300, check=True, runner=None):
            del timeout, check, runner
            seen["commands"].append(command)
            if "Win32_Process" in command:
                out = "0\n"
            elif "Get-FileHash" in command and "'FILE '" in command:
                out = f"FILE litert_lm_advanced_main_windows.exe {host_exe_sha}\nFILE x.dll {self.DLL_SHA}\n"
            elif "job.log" in command:
                raise AssertionError("the wait reads job.log through one ssh() per read again")
            else:
                out = ""
            return subprocess.CompletedProcess([], 0, out, "")

        def fake_stream(command, idle_seconds=None, popen=None):
            del idle_seconds, popen
            seen["waits"].append(command)
            yield from ["WAITING 2026-11-07T16:00:00 from line 0", "LOG [t] job c: 1 launches", "WAITSTAT 3 12 0.4 0",
                        "JOBDONE OK"]

        def fake_up(local, remote, runner=None):
            del remote, runner
            if pathlib.Path(local).is_dir():
                seen["job"] = json.loads((pathlib.Path(local) / "job.json").read_text())

        def fake_down(remote, local, runner=None):
            del runner
            logs = pathlib.Path(local) / remote.rsplit("\\", 1)[1]
            logs.mkdir(parents=True, exist_ok=True)
            (logs / "host.json").write_text(json.dumps({"model": "PC", "binaries": {}}))
            (logs / "r00_run1.json").write_text(json.dumps({
                "exitCode": 0, "timedOut": False, "start": "2026-11-05T20:00:00.0000000+09:00",
                "peakWorkingSetBytes": 1 << 30, "command": "tool"}))
            (logs / "r00_run1.log").write_text(WindowsRunnerRows.NPU_HEAD + WindowsRunnerRows.ITERATION * 2)

        args = argparse.Namespace(dry_run=False, litert_label=label, extra_catalog=None, engines_dir=None)
        env = {"BENCH_WINDOWS_ROOT": r"C:\b", "BENCH_WINDOWS_MODEL_DIR": r"C:\m", "BENCH_WINDOWS_INVOCATION": invocation or "",
               "BENCH_EXTRA_PINS": extra}
        with patch.dict(os.environ, env), patch.object(ex, "ssh", fake_ssh), patch.object(ex, "scp_up", fake_up), \
                patch.object(ex, "scp_down", fake_down), patch.object(ex, "ssh_stream", fake_stream):
            rc = ex.run(plan, pathlib.Path(tmp) / "c", args)
        return rc, seen, plan

    def test_job_lands_as_records(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winssh-") as tmp:
            rc, seen, plan = self.run_job(tmp)
            self.assertEqual(rc, 0)
            self.assertEqual(seen["job"]["launches"][0]["env"], {"Path": r"C:\b\engines\openvino;%PATH%"})
            started = [c for c in seen["commands"] if "Win32_Process" in c]
            self.assertEqual(len(started), 1)
            self.assertIn("-PurgeEngineCaches", started[0])
            # the start removes an earlier start's job.done in its own session, and the wait is one session
            self.assertRegex(started[0], r"^Remove-Item -LiteralPath 'C:\\b\\logs\\[^']+\\job\.done' "
                                         r"-ErrorAction SilentlyContinue; \$r = Invoke-CimMethod ")
            self.assertEqual(len(seen["waits"]), 1)
            with open(pathlib.Path(tmp) / "c" / f"{plan.rows[0].stem}.jsonl") as fh:
                recs = [json.loads(line) for line in fh]
            self.assertEqual(len(recs), 2)
            self.assertEqual(recs[0]["provenance"]["harness"], "scripts/windows_ssh_executor.py")
            self.assertEqual(recs[0]["conditions"]["protocolFlags"], [])

    def test_a_job_the_host_stopped_early_is_not_a_clean_sitting(self):
        # job.done says OK (a restart stops the job through its finally) but one run of the two planned came back
        with tempfile.TemporaryDirectory(prefix="render-rules-winstopped-") as tmp:
            out = io.StringIO()
            with redirect_stdout(out):
                rc, _, plan = self.run_job(tmp, runs=2)
            self.assertEqual(rc, 1)
            self.assertIn("== 1/1 runs clean", out.getvalue())
            self.assertIn("1 of 2 planned runs did not run on the host", out.getvalue())
            self.assertIn("retake it under a new --campaign", out.getvalue())
            with open(pathlib.Path(tmp) / "c" / f"{plan.rows[0].stem}.jsonl") as fh:
                self.assertEqual(len([json.loads(line) for line in fh]), 2)  # run 1's records are still written

    def test_the_gpu_read_interval_goes_to_the_job_and_a_bad_one_stops_before_the_host(self):
        started = lambda seen: [c for c in seen["commands"] if "Win32_Process" in c][0]
        for value in ("5", "0"):
            with tempfile.TemporaryDirectory(prefix="render-rules-wingpu-") as tmp:
                with patch.dict(os.environ, {"BENCH_WINDOWS_GPU_SAMPLE_SECONDS": value}):
                    rc, seen, _ = self.run_job(tmp)
                self.assertEqual(rc, 0)
                self.assertIn(f" -GpuSampleSeconds {value}", started(seen))
        with tempfile.TemporaryDirectory(prefix="render-rules-wingpu-") as tmp:
            rc, seen, _ = self.run_job(tmp)  # unset: the job's own default, no word on the command line
            self.assertEqual(rc, 0)
            self.assertNotIn("-GpuSampleSeconds", started(seen))
        with tempfile.TemporaryDirectory(prefix="render-rules-wingpu-") as tmp:
            with patch.dict(os.environ, {"BENCH_WINDOWS_GPU_SAMPLE_SECONDS": "5s"}):
                with self.assertRaises(RuntimeError) as cm:
                    self.run_job(tmp)
            self.assertIn("BENCH_WINDOWS_GPU_SAMPLE_SECONDS='5s'", str(cm.exception))
            self.assertFalse((pathlib.Path(tmp) / "c" / "host-logs").exists())

    def test_the_engine_qos_goes_to_the_job_and_a_bad_one_stops_before_the_host(self):
        started = lambda seen: [c for c in seen["commands"] if "Win32_Process" in c][0]
        for value in ("on", "off", "alt"):
            with tempfile.TemporaryDirectory(prefix="render-rules-winqos-") as tmp:
                with patch.dict(os.environ, {"BENCH_WINDOWS_ENGINE_QOS": value}):
                    rc, seen, _ = self.run_job(tmp)
                self.assertEqual(rc, 0)
                self.assertIn(f" -EngineQos {value}", started(seen))
        with tempfile.TemporaryDirectory(prefix="render-rules-winqos-") as tmp:
            rc, seen, _ = self.run_job(tmp)  # unset: the job's own default (on), no word on the command line
            self.assertEqual(rc, 0)
            self.assertNotIn("-EngineQos", started(seen))
        with tempfile.TemporaryDirectory(prefix="render-rules-winqos-") as tmp:
            with patch.dict(os.environ, {"BENCH_WINDOWS_ENGINE_QOS": "high"}):
                with self.assertRaises(RuntimeError) as cm:
                    self.run_job(tmp)
            self.assertIn("BENCH_WINDOWS_ENGINE_QOS='high'", str(cm.exception))
            self.assertFalse((pathlib.Path(tmp) / "c" / "host-logs").exists())

    def test_the_job_sets_high_qos_on_the_engine_right_after_finding_it(self):
        # 2026-11-09. run_job.ps1 runs only on the Windows host, so this reads its text: on by default, the value
        # Microsoft's SetProcessInformation page gives for High QoS, the type compiled before the first run and not for
        # off, alt's runs fixed by row and run, the set right after the job finds the engine and before the run's loop,
        # and the result in the run's JSON
        text = (pathlib.Path(__file__).resolve().parent.parent / "windows" / "run_job.ps1").read_text(encoding="utf-8")
        self.assertIn('[ValidateSet("on", "off", "alt")][string]$EngineQos = "on",', text)
        self.assertIn("s.Version = 1; s.ControlMask = 1; s.StateMask = 0;", text)
        self.assertIn("SetProcessInformation(h, 4, ref s, size)", text)
        self.assertIn("if ($EngineQos -eq \"off\" -or ('BenchEngineQos' -as [type])) { return }", text)
        main = text[text.index("$job = Get-Content"):]
        self.assertLess(main.index("Initialize-EngineQos"), main.index("Invoke-Run $x.launch $x.row $x.run "))
        self.assertLess(main.index("Initialize-EngineQos"), main.index("Invoke-Undisturbed "))
        body = text[text.index("function Invoke-Run"):]
        self.assertIn('$qosWanted = ($EngineQos -eq "on") -or (($EngineQos -eq "alt") -and '
                      '((($RowIndex + $RunIndex) % 2) -eq 1))', body)
        find = "$engine = Find-Engine $shell.Id (Split-Path $tool -Leaf)"
        found = body.index(find)
        qos = body.index('if ($engine) { $qos = Set-EngineQos $engine } else { $qos.state = "no-pid" }')
        loop = body.index("while (-not $shell.HasExited)")
        self.assertLess(found, qos)
        self.assertLess(qos, loop)
        self.assertEqual(body[found + len(find):qos].split(), ["if", "($qosWanted)", "{"])
        self.assertIn("engineQos             = $qos", body[loop:])

    def test_a_gpu_row_waits_two_seconds_after_the_gpu_read_before_its_engine(self):
        # run_job.ps1 runs only on the Windows host, so this reads the order of its steps from the script's text
        # (windows/README.md, Run and Reproducibility)
        text = (pathlib.Path(__file__).resolve().parent.parent / "windows" / "run_job.ps1").read_text(encoding="utf-8")
        self.assertIn("[int]$AfterGpuReadSeconds = 2,", text)
        body = text[text.index("function Invoke-Run"):]
        self.assertIn("$gpuRow = Test-OnGpu $Launch", body)
        self.assertIn('function Test-OnGpu($Launch) { return ([string]$Launch.tool).Split("@")[0] -in "llama-gpu", "llama-cuda" -or '
                      '($Launch.args -join " ") -match "--backend=gpu" }', text)
        read = body.index("gpu = Get-GpuSample }")
        wait = body.index("if ($gpuRow) { Start-Sleep -Seconds $AfterGpuReadSeconds }")
        engine = body.index('$shell = Start-Process -FilePath "$env:SystemRoot\\System32\\cmd.exe"')
        self.assertLess(read, wait)
        self.assertLess(wait, engine)
        for other_read in ("Get-GpuSample", "Get-GpuMemoryMiB", "nvidia-smi"):
            self.assertNotIn(other_read, body[wait:engine])
        self.assertLess(body.index("$gpuReadToStart = [math]::Round($sinceGpuRead.Elapsed.TotalSeconds, 3)", wait), engine)
        self.assertIn("gpuReadToStartSeconds = $gpuReadToStart", body[engine:])

    def test_the_quiet_gate_reads_the_processes_cpu_time_and_records_the_total_counters(self):
        # 2026-11-10. run_job.ps1 runs only on the Windows host, so this reads its text: the gate's CPU is the CPU
        # time every process used over a one-second window (TotalProcessorTime, the Idle process left out, all logical
        # processors = 100), three reads in a row under the same line; the _Total counters are read once right after the
        # gate and go into the run's before, beside the gate's outcome (windows/README.md, Run)
        text = (pathlib.Path(__file__).resolve().parent.parent / "windows" / "run_job.ps1").read_text(encoding="utf-8")
        self.assertIn("[int]$QuietCpuPercent = 25,", text)
        self.assertIn("function Get-CpuBusyPercent([double]$Seconds = 1)", text)
        busy = text[text.index("function Get-CpuBusyPercent"):]
        busy = busy[:busy.index("\n}\n")]
        self.assertIn("$p.TotalProcessorTime.TotalMilliseconds", busy)
        self.assertIn("if ($p.Id -eq 0) { continue }", busy)
        self.assertIn("[Environment]::ProcessorCount", busy)
        self.assertNotIn("PerfOS_Processor", busy)
        wait = text[text.index("function Wait-Quiet"):]
        wait = wait[:wait.index("\n}\n")]
        self.assertIn("$busy = @(1..3 | ForEach-Object { Get-CpuBusyPercent })", wait)
        self.assertIn("if ($cpu -lt $QuietCpuPercent -and $gpu -lt $QuietGpuMiB -and $engOk)", wait)
        body = text[text.index("function Invoke-Run"):]
        gate = body.index("$gate = $(if ($Undisturbed) { \"quiet\" } elseif ($want) { Wait-Quiet -Engines } else { Wait-Quiet })")
        self.assertEqual(body[gate:].split("\n")[1].strip(), "$counters = Get-ProcessorCounters")
        before = body[body.index("$before = [ordered]@{"):body.index("gpu = Get-GpuSample }")]
        for key in ("quietGate = $gate", "processorTimePercent = $counters.processorTimePercent",
                    "idleTimePercent = $counters.idleTimePercent", "cpuBusyPercent = Get-CpuBusyPercent"):
            self.assertIn(key, before)

    def test_a_resumed_job_keeps_the_caches_and_its_records_are_written_once(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winresume-") as tmp:
            rc, seen, _ = self.run_job(tmp, invocation="inv1")
            self.assertEqual(rc, 0)
            self.assertNotIn("-PurgeEngineCaches", [c for c in seen["commands"] if "Win32_Process" in c][0])
            rc, seen, _ = self.run_job(tmp, invocation="inv1")
            self.assertEqual(rc, 2)
            self.assertEqual(seen["commands"], [])
            self.assertEqual(seen["waits"], [])

    def test_a_label_the_registries_do_not_hold_is_refused_before_the_host_is_touched(self):
        import windows_ssh_executor as ex
        with tempfile.TemporaryDirectory(prefix="render-rules-winlabel-") as tmp:
            with self.assertRaises(RuntimeError) as cm:
                self.run_job(tmp, label="v0.19.0-mine")
            self.assertIn("BENCH_EXTRA_PINS", str(cm.exception))
            self.assertIn("windows/README.md", str(cm.exception))
            with self.assertRaises(RuntimeError):
                self.run_job(tmp, label="unknown")  # the runner's default label
        self.assertTrue(callable(ex.check_litert_build))

    def test_a_host_build_that_is_not_the_label_is_refused_before_the_job(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-winsha-") as tmp:
            seen_box = {}
            try:
                self.run_job(tmp, host_exe_sha="c" * 64)
            except RuntimeError as exc:
                seen_box["error"] = str(exc)
            self.assertIn("litert_lm_advanced_main_windows.exe", seen_box.get("error", ""))
            self.assertIn("not the build of --litert-label 'v'", seen_box.get("error", ""))
            self.assertFalse((pathlib.Path(tmp) / "c" / "host-logs").exists())

    def test_rows_without_litert_lm_skip_the_build_check(self):
        import windows_ssh_executor as ex
        with tempfile.TemporaryDirectory(prefix="render-rules-winnolitert-") as tmp:
            cells = os.path.join(tmp, "llama.cells")
            with open(cells, "w") as fh:
                fh.write("windows llama.cpp unsloth/gemma-4-E2B-it-GGUF short-chat file=g.gguf context-tokens=2048 runs=1\n")
            specs = run_windows_matrix.parse_model_specs(["llama.cpp:unsloth/gemma-4-E2B-it-GGUF=g.gguf:10"])
            plan = run_windows_matrix.plan_job([cells], "c", run_windows_matrix.load_pins(), specs)

            def no_ssh(*a, **k):
                raise AssertionError("the check must not reach the host for rows without LiteRT-LM")
            ex.check_litert_build(plan, "unknown", runner=no_ssh)


class WindowsSshWait(unittest.TestCase):
    """windows_ssh_executor.wait_job: one SSH session on the host until job.done, opened again after a drop, and the
    unreachable limit; ssh_stream, the session's transport, with a local process in place of ssh."""

    LOG_DIR = r"C:\b\logs\inv"

    @staticmethod
    def script_of(command):
        """The host script inside an encoded command line."""
        return base64.b64decode(command.rsplit(" ", 1)[1]).decode("utf-16-le")

    def wait(self, sessions):
        """wait_job over fake sessions (each a list of lines; an exception in it ends that session with it; the last
        list stands for every later session); returns (the result or the exception, the host scripts, the sleeps,
        stdout)."""
        import windows_ssh_executor as ex
        scripts, sleeps, now = [], [], [0.0]

        def stream(command):
            scripts.append(self.script_of(command))
            lines = sessions[min(len(scripts), len(sessions)) - 1]

            def session():
                for line in lines:
                    if isinstance(line, Exception):
                        raise line
                    yield line
            return session()

        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds

        out = io.StringIO()
        with redirect_stdout(out):
            try:
                result = ex.wait_job(self.LOG_DIR, stream=stream, sleep=sleep, clock=lambda: now[0])
            except RuntimeError as exc:
                result = exc
        return result, scripts, sleeps, out.getvalue()

    def test_the_wait_is_one_session_until_job_done(self):
        result, scripts, sleeps, out = self.wait([[
            "WAITING 2026-11-07T16:00:00 from line 0", "LOG [t1] job c: 2 launches", "ALIVE", "LOG [t2] r00_run1 exit=0",
            "WAITSTAT 40 200 0.52 0", "JOBDONE OK"]])
        self.assertEqual(result, "OK")
        self.assertEqual(len(scripts), 1)
        self.assertEqual(sleeps, [])
        self.assertIn("$skip = 0", scripts[0])
        self.assertIn(r"$log = 'C:\b\logs\inv\job.log'; $done = 'C:\b\logs\inv\job.done'", scripts[0])
        for wmi in ("Cim", "Wmi", "Win32_"):  # the loop reads two files and nothing else
            self.assertNotIn(wmi, scripts[0])
        self.assertEqual([ln for ln in out.splitlines() if ln.startswith("  host: ")],
                         ["  host: [t1] job c: 2 launches", "  host: [t2] r00_run1 exit=0"])
        self.assertIn("1 SSH session(s); the last one's loop read job.log and job.done 40 times over 200 s with "
                      "0.52 s of CPU", out)

    def test_a_dropped_session_is_opened_again_from_the_next_line(self):
        import windows_ssh_executor as ex
        result, scripts, sleeps, out = self.wait([
            ["WAITING t from line 0", "LOG a", "LOG b", RuntimeError("ssh winpc: exit 255: Connection reset")],
            ["WAITING t from line 2", "LOG c", "WAITSTAT 3 15 0.1 0", "JOBDONE FAILED model file missing"]])
        self.assertEqual(result, "FAILED model file missing")
        self.assertEqual([("$skip = 0" in scripts[0]), ("$skip = 2" in scripts[1])], [True, True])
        self.assertEqual(sleeps, [ex.WAIT_RECONNECT_SECONDS])
        self.assertEqual([ln for ln in out.splitlines() if ln.startswith("  host: ")],
                         ["  host: a", "  host: b", "  host: c"])
        self.assertIn("session 1 ended: ssh winpc: exit 255", out)
        self.assertIn("2 SSH session(s)", out)

    def test_a_session_whose_loop_ends_by_itself_is_opened_again(self):
        import windows_ssh_executor as ex
        result, scripts, sleeps, _ = self.wait([["WAITING t from line 0", "LOG a", "SESSIONEND"],
                                                ["WAITING t from line 1", "WAITSTAT 1 1 0 0", "JOBDONE OK"]])
        self.assertEqual(result, "OK")
        self.assertIn("$skip = 1", scripts[1])
        self.assertEqual(sleeps, [ex.WAIT_RECONNECT_SECONDS])

    def test_the_host_unreachable_past_the_limit_stops_the_wait(self):
        import windows_ssh_executor as ex
        result, scripts, sleeps, _ = self.wait([[RuntimeError("ssh winpc: exit 255: Operation timed out")]])
        self.assertIsInstance(result, RuntimeError)
        self.assertIn(f"host unreachable for {ex.UNREACHABLE_LIMIT_SECONDS} s: ssh winpc: exit 255", str(result))
        # as before the one session: one try every WAIT_RECONNECT_SECONDS until the limit has passed
        self.assertEqual(set(sleeps), {ex.WAIT_RECONNECT_SECONDS})
        self.assertEqual(len(scripts), ex.UNREACHABLE_LIMIT_SECONDS // ex.WAIT_RECONNECT_SECONDS + 2)

    def test_error_text_from_the_host_does_not_count_as_reaching_it(self):
        import windows_ssh_executor as ex
        result, _, _, _ = self.wait([["At line:3 char:5", "+ CategoryInfo : ParserError",
                                      RuntimeError("ssh winpc: exit 1: ParserError")]])
        self.assertIsInstance(result, RuntimeError)
        self.assertIn(f"host unreachable for {ex.UNREACHABLE_LIMIT_SECONDS} s", str(result))

    def local(self, script):
        """A popen for ssh_stream that runs script with sh in place of ssh."""
        procs = []

        def popen(argv, **kwargs):
            self.assertEqual(argv[0], "ssh")
            self.assertIn("ServerAliveInterval=30", argv)
            proc = subprocess.Popen(["sh", "-c", script], **kwargs)
            procs.append(proc)
            return proc
        return popen, procs

    def test_ssh_stream_yields_lines_as_they_come_and_raises_on_a_failed_exit(self):
        import windows_ssh_executor as ex
        popen, _ = self.local(r"printf 'WAITING x\r\nLOG a\r\nLOG b'")
        self.assertEqual(list(ex.ssh_stream("c", idle_seconds=10, popen=popen)), ["WAITING x", "LOG a", "LOG b"])
        popen, _ = self.local(r"printf 'LOG a\r\n'; echo 'an error' 1>&2; exit 3")
        got = []
        with self.assertRaises(RuntimeError) as cm:
            for line in ex.ssh_stream("c", idle_seconds=10, popen=popen):
                got.append(line)
        self.assertEqual(got, ["LOG a", "an error"])
        self.assertIn("exit 3: LOG a | an error", str(cm.exception))

    def test_ssh_stream_closes_a_session_that_sends_nothing(self):
        import windows_ssh_executor as ex
        popen, procs = self.local("printf 'WAITING x\\n'; exec sleep 100")
        for idle in (0.5, 5, 50):       # on a busy computer the first line itself may take longer than the first of them
            got = []
            with self.assertRaises(RuntimeError) as cm:
                for line in ex.ssh_stream("c", idle_seconds=idle, popen=popen):
                    got.append(line)
            self.assertIsNotNone(procs[-1].poll())
            if got:
                break
        self.assertEqual(got, ["WAITING x"])
        self.assertIn(f"nothing came for {idle} s", str(cm.exception))
        self.assertIsNotNone(procs[0].poll())


class BandwidthRegistry(unittest.TestCase):
    PC = "Stealth 16 AI+ B3WI (Core Ultra 9 386H / RTX 5080 Laptop)"

    def test_each_arm_of_a_pc_with_two_memories_is_counted_from_its_own(self):
        for arm in ("litert-lm-cpu", "litert-lm-gpu-igpu", "litert-lm-npu", "llama.cpp"):
            self.assertEqual(bench_common.bandwidth_ceiling(self.PC, arm)[:2], (89.6, "derived-from-vendor-spec"), arm)
        for arm in ("litert-lm-gpu", "llama.cpp-gpu", "llama.cpp-cuda"):
            self.assertEqual(bench_common.bandwidth_ceiling(self.PC, arm)[:2], (896, "vendor"), arm)
        self.assertEqual(bench_common.bandwidth_ceiling(self.PC, "another-gpu"), (None, "unregistered", ""))
        # a device with one memory: whatever the arm
        self.assertEqual(bench_common.bandwidth_ceiling("Mac16,9", "llama.cpp-cpu")[0], 546)

    def test_every_arm_of_the_windows_matrix_has_its_memory(self):
        cells = render_dashboard.load_cells(os.path.join(render_dashboard.ROOT, "matrices", "dashboard-windows-v1.cells"))
        arms = {c.get("base_arm", c["arm"]) for c in cells}      # a newer release beside the pinned one runs on the same processor
        self.assertIn("litert-lm-gpu-igpu", arms)
        self.assertEqual([arm for arm in sorted(arms) if not bench_common.bandwidth_ceiling(self.PC, arm)[0]], [])

    def test_the_share_is_of_the_ceiling_and_not_of_what_our_program_read(self):
        model, file = "unsloth/Qwen3-4B-GGUF", "Qwen3-4B-Q4_K_M.gguf"
        for arm, gbps in (("llama.cpp", 89.6), ("llama.cpp-cuda", 896)):
            used = bench_common.bandwidth_utilization(27.0, arm, model, self.PC, "windows", file)
            self.assertAlmostEqual(used["pct"], 27.0 * used["bytes"] / (gbps * 1e9) * 100)

    def test_every_row_of_the_windows_matrix_has_the_size_of_the_file_it_ran(self):
        # the size that the PC's records of November 2026 give for each LiteRT-LM file
        ran = {"Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm": 343490560, "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm": 977184032,
               "Qwen3_1.7B.litertlm": 1754890240, "qwen3_4b_mixed_int4.litertlm": 2272935936, "gemma-4-E2B-it.litertlm": 2588147712,
               "gemma-4-E4B-it.litertlm": 3659530240, "gemma-4-E2B-it_intel_PTL.litertlm": 2948333568}
        cells = render_dashboard.load_cells(os.path.join(render_dashboard.ROOT, "matrices", "dashboard-windows-v1.cells"))
        for c in cells:
            arm, file = c.get("base_arm", c["arm"]), c["opts"]["file"]
            used = bench_common.bandwidth_utilization(10.0, arm, c["model_id"], self.PC, "windows", file, "2026-11-10")
            self.assertIsNotNone(used, (c["arm"], file))
            if file in ran:
                self.assertEqual(used["artifact_bytes"], ran[file], (c["arm"], file))
                self.assertTrue(used["streamed"], (c["arm"], file))

    def test_the_size_is_that_of_the_content_that_ran(self):
        older, newer = "181938105e0eefd105961417e8da75903eacda102c4fce9ce90f50b97139a63c", "3bbd6af6e175fec302cf1a0ebbbf13a0dd15a446215e20abec980042d9f27415"
        model, file = "litert-community/gemma-4-E2B-it-litert-lm", "gemma-4-E2B-it.litertlm"
        def size(arm, device, platform, day, sha256=""):
            entry = bench_common.artifact_entry(arm, model, platform, file, day, device=device, sha256=sha256)
            return entry and (entry["bytes"], entry["streamed_bytes"])
        for arm in ("litert-lm-cpu", "litert-lm-gpu"):
            for day in ("2026-11-10", "2026-12-14", "2026-12-22"):      # the day does not decide
                self.assertEqual(size(arm, "SM-S942Q", "android", day, older), (2588147712, 777983264), (arm, day))
                self.assertEqual(size(arm, "SM-S942Q", "android", day, newer), (2481831936, 778143884), (arm, day))
            used = bench_common.bandwidth_utilization(10.0, arm, model, "SM-S942Q", "android", file, "2026-12-22", sha256=newer)
            self.assertEqual((used["artifact_bytes"], used["bytes"]), (2481831936, 778143884))
            # a content nobody read, and two contents behind one number
            self.assertIsNone(size(arm, "SM-S942Q", "android", "2026-12-22", "f" * 64))
            self.assertIsNone(size(arm, "SM-S942Q", "android", "2026-12-22", f"{older} / {newer}"))
        # no sha256: known until the Hub replaced the file, then only where the records gave the size or the revision
        for arm, device, platform, known in (("litert-lm", "Mac16,9", "mac", True), ("litert-lm-cpu", "Mac16,9", "mac", True), ("litert-lm", "Mac15,7", "mac", False),
                                             ("litert-lm", "iPhone18,1", "ios", False)):
            self.assertEqual(size(arm, device, platform, "2026-12-13"), (2588147712, 777983264), (arm, platform))
            self.assertEqual(size(arm, device, platform, "2026-12-20"), (2481831936, 778143884) if known else None, (arm, device))
        for arm in ("litert-lm-cpu", "litert-lm-gpu", "litert-lm-gpu-igpu"):
            self.assertEqual(size(arm, self.PC, "windows", "2026-11-10"), (2588147712, 777983264), arm)
            self.assertEqual(size(arm, self.PC, "windows", "2026-12-22"), (2481831936, 778143884), arm)

    def test_a_size_that_nothing_says_is_said_to_be_not_known(self):
        self.assertEqual(render_dashboard.size_words({"status": "measured", "size_known": False}), "size not known")
        self.assertEqual(render_dashboard.size_words({"status": "measured", "size_known": True}), "")
        self.assertEqual(render_dashboard.size_words({"status": "missing"}), "")

    def test_a_dated_entry_is_found_where_the_matrix_names_no_file(self):
        # the Mac Studio's and the iPhone 18 Pro's Gemma rows since 2026-12-15, on the GPU and on the CPU
        with open(bench_common.ARTIFACT_BYTES_JSON) as fh:
            dated = [e for e in json.load(fh)["artifacts"] if e.get("since") and e.get("platform") in ("mac", "ios")]
        self.assertTrue(any(e["arm"] == "litert-lm-cpu" for e in dated) and any(e["platform"] == "ios" for e in dated))
        for e in dated:
            name = render_dashboard.session_name(e["platform"], e["arm"], e["files"][0])
            got = bench_common.artifact_entry(e["arm"], e["model_id"], e["platform"], "", e["since"], device=e.get("device") or "", session_file=name)
            self.assertEqual((got or {}).get("bytes"), e["bytes"], (e["arm"], e["platform"], e["files"]))

    def test_the_sizes_are_read_once_for_each_state_of_the_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "artifact-bytes.json")
            for size, much in ((7, ""), (8, " ")):
                pathlib.Path(path).write_text(json.dumps({"sizes": {"a": {"bytes": size}}}) + much)
                with patch.object(bench_common, "ARTIFACT_BYTES_JSON", path), patch.object(bench_common, "_load_json", wraps=bench_common._load_json) as read:
                    self.assertEqual([bench_common.size_by_sha256(x) for x in ("a", "b", "a")], [size, None, size])
                self.assertEqual(read.call_count, 1)
            with patch.object(bench_common, "ARTIFACT_BYTES_JSON", os.path.join(tmp, "none.json")):
                self.assertIsNone(bench_common.size_by_sha256("a"))

    def test_what_our_program_read_stands_beside_the_ceiling(self):
        read, card = bench_common.bandwidth_beside(self.PC)
        self.assertTrue(read.startswith("Read by our own program on 2026-12-23, best of 15 windows: 80.4 GB/s with 12 threads (mean 79.8)."))
        self.assertIn("RTX 5080 Laptop GPU has its own memory", card)
        self.assertEqual(bench_common.bandwidth_beside("Mac16,9"), [])
        self.assertEqual(bench_common.bandwidth_beside("no such device"), [])


class ArtifactRegistry(unittest.TestCase):
    def test_the_mac_studio_dated_entry_requires_its_device_and_file(self):
        model = "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32"
        file = "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
        args = ("litert-lm", model, "mac")
        new = bench_common.artifact_entry(*args, file, "2026-12-05", device="Mac16,9")
        self.assertEqual((new["bytes"], new["streamed_bytes"]), (343490560, 335504520))
        self.assertEqual(bench_common.artifact_entry(*args, "", "2026-12-05", device="Mac16,9",
                                                     session_file=file), new)
        old = bench_common.artifact_entry(*args, file, "2026-10-27", device="Mac16,9")
        self.assertEqual(old["bytes"], 344437808)
        self.assertNotIn("since", old)
        self.assertEqual(bench_common.artifact_entry(*args, file, "2026-12-05", device="Mac15,7"), old)
        self.assertEqual(bench_common.artifact_entry(*args, file, "2026-12-05"), old)
        self.assertEqual(bench_common.artifact_entry(*args, "", "2026-12-05", device="Mac16,9",
                                                     session_file="another.litertlm"), old)

    def test_a_processor_row_of_a_replaced_file_has_the_size_of_its_day(self):
        model, file = "litert-community/Qwen3-0.6B/dynamic_wi4b32_afp32", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
        for day, size in (("2026-09-18", 344437808), ("2026-09-20", 344437808), ("2026-09-21", 344671744), ("2026-10-19", 344671744), ("2026-10-30", 344671744),
                          ("2026-10-31", 343490560), ("2026-12-21", 343490560)):
            for platform in ("mac", "ios"):
                with self.subTest(day=day, platform=platform):
                    self.assertEqual(bench_common.artifact_entry("litert-lm-cpu", model, platform, file, day)["bytes"], size)
                    self.assertEqual(bench_common.artifact_entry("litert-lm-cpu", model, platform, "", day, session_file=file)["bytes"], size)

    def test_a_row_that_names_its_content_is_looked_up_by_it_and_not_by_its_day(self):
        file, e2b, e4b = "gemma-4-%s-it.litertlm", "litert-community/gemma-4-E2B-it-litert-lm", "litert-community/gemma-4-E4B-it-litert-lm"
        registry = bench_common._load_json(bench_common.ARTIFACT_BYTES_JSON)
        contents = {(e["model_id"], e["bytes"]): e["sha256"] for e in registry["artifacts"] + registry["contents"] if e.get("sha256")}
        for model, name, old, new in ((e2b, file % "E2B", (2588147712, 777983264), (2481831936, 778143884)),
                                      (e4b, file % "E4B", (3659530240, 2197937652), (3486040064, 2198098244))):
            for arm, platform in (("litert-lm-cpu", "windows"), ("litert-lm-gpu", "windows"), ("litert-lm-cpu", "linux"),
                                  ("litert-lm-gpu", "android"), ("litert-lm", "mac"), ("litert-lm-metal", "mac"), ("litert-lm", "ios")):
                for day in ("2026-11-10", "2026-12-23"):
                    look = lambda **content: bench_common.artifact_entry(arm, model, platform, name, day, **content)  # noqa: E731
                    with self.subTest(model=model, arm=arm, platform=platform, day=day):
                        for size, step in (old, new):
                            for found in (look(sha256=contents[model, size]), look(file_bytes=size), look(sha256=contents[model, size], file_bytes=1)):
                                self.assertEqual((found["bytes"], found["streamed_bytes"]), (size, step))
                        # a third content of the same name: no size, and no share of the bandwidth, instead of another content's
                        self.assertIsNone(look(sha256="0" * 64))
                        self.assertIsNone(look(file_bytes=2500000000))
            self.assertIsNone(bench_common.bandwidth_utilization(60.0, "litert-lm-gpu", model, "SM-S942Q", "android", name, "2026-12-23",
                                                                 sha256="0" * 64))
        # a file whose entries name no content is looked up as before
        named = {(e["arm"], e["model_id"]) for e in registry["artifacts"] if e.get("sha256")}
        args = next((e["arm"], e["model_id"], e.get("platform") or "mac", e["files"][0]) for e in registry["artifacts"]
                    if (e["arm"], e["model_id"]) not in named and not e.get("since") and e.get("files"))
        self.assertIsNotNone(bench_common.artifact_entry(*args), args)
        self.assertEqual(bench_common.artifact_entry(*args, sha256="0" * 64), bench_common.artifact_entry(*args))

    def test_one_content_has_one_size_wherever_it_is_registered(self):
        sizes = {}
        for e in bench_common._load_json(bench_common.ARTIFACT_BYTES_JSON)["artifacts"]:
            if e.get("sha256"):
                sizes.setdefault(e["sha256"], set()).add((e["bytes"], e.get("streamed_bytes")))
        self.assertGreaterEqual(len(sizes), 10)
        self.assertEqual({sha: s for sha, s in sizes.items() if len(s) > 1}, {})

    def test_a_cell_hands_on_the_one_content_its_counted_runs_name(self):
        runs = lambda *named: arm_row([dict(row(30.0, minute=i), task="short-chat", model_sha256=s, model_bytes=b)  # noqa: E731
                                       for i, (s, b) in enumerate(named)])["content"]
        self.assertEqual(runs(("a" * 64, ""), ("a" * 64, "")), {"sha256": "a" * 64, "file_bytes": 0})
        self.assertEqual(runs(("", "2481831936")), {"sha256": "", "file_bytes": 2481831936})
        self.assertEqual(runs(("a" * 64, ""), ("b" * 64, "")), {})
        self.assertEqual(runs(("a" * 64, ""), ("", "")), {})

    def test_a_record_without_a_size_gets_the_one_listed_for_its_sha256(self):
        listed, name = "f85156f26c564155117de1e435c57b77828bf6b3d40eb2a051fefb0a661aea9c", "Qwen3-4B-ET1.5.1-mlx-4w-emb8-ctx2048"
        size = lambda **model: build_summary.device_row("results/raw/s/1.json", {  # noqa: E731
            "metrics": {"coldRun": True}, "model": {"id": f"own-export/{name}", "file": f"{name}.pte", **model}}, {})["model_bytes"]
        self.assertEqual(size(sha256=listed), 2527502976)
        self.assertIsNone(size(sha256="0" * 64))        # another content under the same name
        self.assertIsNone(size())
        self.assertEqual(size(sha256=listed, bytes=5), 5)       # what the record says itself comes first
        # a size alone says nothing of what a step reads: no bandwidth from it
        self.assertIsNone(bench_common.bandwidth_utilization(120.2, "executorch-mlx", f"own-export/{name}", "Mac16,9", "mac", f"{name}.pte",
                                                             sha256=listed, file_bytes=2527502976))

    def test_a_dated_entry_without_device_applies_as_before(self):
        args = ("litert-lm-gpu", "litert-community/Qwen3-0.6B", "android",
                "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "2026-12-05")
        entry = bench_common.artifact_entry(*args)
        self.assertEqual(entry["bytes"], 343490560)
        self.assertEqual(bench_common.artifact_entry(*args, device="SM-S942Q"), entry)
        self.assertEqual(bench_common.artifact_entry(*args, device="Pixel 8a"), entry)

    def test_gguf_lookup_requires_the_registered_file_on_each_backend(self):
        model = "unsloth/Qwen3.5-0.8B-GGUF"
        registered = "Qwen3.5-0.8B-Q4_0.gguf"
        for arm in ("llama.cpp", "llama.cpp-gpu", "llama.cpp-npu"):
            for name in (registered, f"/data/local/tmp/{model.replace('/', '_')}_{registered}"):
                with self.subTest(arm=arm, name=name):
                    self.assertEqual(bench_common.artifact_entry(arm, model, "android", name)["bytes"], 507154688)
            for name in ("Qwen3.5-0.8B-Q4_K_M.gguf", "another-" + registered):
                with self.subTest(arm=arm, name=name):
                    self.assertIsNone(bench_common.artifact_entry(arm, model, "android", name))
                    self.assertIsNone(bench_common.bandwidth_utilization(64.583804, arm, model,
                                                                         "SM-S942Q", "android", name))

    def test_onnx_bandwidth_with_the_directory_name_kept_by_the_summary(self):
        folder = "onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128"
        args = (256.7, "onnxruntime-genai-cpu", "onnx-community/Qwen3-0.6B-ONNX", "Mac16,9", "mac")
        entry = bench_common.artifact_entry(args[1], args[2], "mac", folder)
        for name in (folder, os.path.basename(folder)):
            share = bench_common.bandwidth_utilization(*args, name, sha256=entry["sha256"])
            self.assertEqual(bench_common.fmt_bw(share), "24.7%")
            self.assertIsNone(bench_common.bandwidth_utilization(*args, name, sha256="0" * 64))
        for other in ("cpu_and_mobile", "other/" + os.path.basename(folder), "webgpu-int4-kld-block-32"):
            self.assertIsNone(bench_common.bandwidth_utilization(*args, other))

    def test_a_mixture_of_experts_has_no_share_of_the_bandwidth(self):
        """A token reads only the experts that were picked, so the size of the file says nothing about it."""
        for e in bench_common._load_json(bench_common.ARTIFACT_BYTES_JSON)["artifacts"]:
            repo = e["source"].partition(":")[2] if e.get("source", "").startswith("hf:") else "/".join(e["model_id"].split("/")[:2])
            with self.subTest(model=e["model_id"], file=e["files"][:1]):
                self.assertEqual(bool(e.get("experts")), render_leaderboard.mixture_of_experts("/".join([repo, *e["files"][:1]])))
        for arm, model, file in (("llama.cpp", "ggml-org/Inkling-2-Mini-GGUF/Inkling-2-Mini-Q8_0", "Inkling-2-Mini-Q8_0.gguf"),
                                 ("litert-lm", "litert-community/Inkling-2-Mini/Inkling-2-Mini_int8", "Inkling-2-Mini_int8.litertlm")):
            entry = bench_common.artifact_entry(arm, model, "mac", file)
            self.assertGreater(entry["bytes"], 27e9)
            self.assertIsNone(bench_common.artifact_bytes(arm, model, "mac", file))
            self.assertIsNone(bench_common.bandwidth_utilization(40.0, arm, model, "Mac16,9", "mac", file, sha256=entry["sha256"]))

    def test_onnx_directory_selects_its_registered_components(self):
        folder = "onnxruntime/cpu_and_mobile/cpu-int4-kld-block-128"
        args = ("onnxruntime-genai-cpu", "onnx-community/Qwen3-4B-ONNX", "android")
        self.assertIsNotNone(bench_common.artifact_entry(*args, folder))
        self.assertIsNone(bench_common.artifact_entry(*args, folder + "-other"))


class ReliabilityAdditions(unittest.TestCase):
    def test_logical_models_apple_llama_cpu_windows_tags_and_start_cap(self):
        # 1) Logical model grouping collapses org-specific LFM3 1.7B and Qwen 3.8 27B IDs
        self.assertEqual(bench_common.logical_model("litert-community/LFM3-1.7B"), "LFM3 1.7B")
        self.assertEqual(bench_common.logical_model("LiquidAI/LFM3-1.7B-GGUF"), "LFM3 1.7B")
        self.assertEqual(bench_common.logical_model("mlx-community/LFM3-1.7B-4bit"), "LFM3 1.7B")
        self.assertEqual(bench_common.logical_model("litert-community/Qwen3.8-27B"), "Qwen 3.8 27B")
        self.assertEqual(bench_common.logical_model("unsloth/Qwen3.8-27B-GGUF"), "Qwen 3.8 27B")

        # 2) Apple llama.cpp CPU rows must select the requested backend in the runner.
        with tempfile.TemporaryDirectory(prefix="render-rules-apple-llama-") as tmp:
            cells = pathlib.Path(tmp, "apple.cells")
            cells.write_text("ios llama.cpp LiquidAI/LFM3-1.7B-GGUF short-chat backend=cpu\n")
            self.assertEqual(validate_cells.validate_file(cells), ([], []))
            for task in ("short-chat", "native-benchmark-1024x256"):
                cells.write_text(f"mac llama.cpp LiquidAI/LFM3-1.7B-GGUF {task} backend=cpu\n")
                self.assertEqual(validate_cells.validate_file(cells), ([], []))

        # 3) Windows pinned_label defaults to b13368 and supports explicit --llama-tag / BENCH_WIN_LLAMA_TAG
        pins = run_windows_matrix.load_pins()
        self.assertEqual(run_windows_matrix.pinned_label(pins, ""), "b13368-win-cpu-x64")
        self.assertEqual(run_windows_matrix.pinned_label(pins, "gpu"), "b13368-win-vulkan-x64")
        self.assertEqual(run_windows_matrix.pinned_label(pins, "cuda"), "b13368-win-cuda-13.5-x64")
        self.assertEqual(run_windows_matrix.pinned_label(pins, "gpu", llama_tag="b11721"), "b11721-win-vulkan-x64")
        with patch.dict(os.environ, {"BENCH_WIN_LLAMA_TAG": "b11721"}):
            self.assertEqual(run_windows_matrix.pinned_label(pins, ""), "b11721-win-cpu-x64")
        with self.assertRaises(ValueError):
            run_windows_matrix.pinned_label(pins, "gpu", llama_tag="b00000")

        # 4) cpu_cap_start_drop_of + cap_mark distinguish static-from-start vs mid-run throttle
        rec_static = {"conditions": {
            "cpuMaxFreqMHz": {"policy6": {"min": 3398.4, "start": 3398.4, "hw": 4742.4, "cpus": "6-7"}},
            "cpusAllowedList": "6-7", "protocolFlags": ["cpu-capped"],
        }}
        rec_midrun = {"conditions": {
            "cpuMaxFreqMHz": {"policy6": {"min": 1747.2, "start": 3398.4, "hw": 4742.4, "cpus": "6-7"}},
            "cpusAllowedList": "6-7", "protocolFlags": ["cpu-capped"],
        }}
        self.assertEqual(build_summary.cpu_cap_drop_of(rec_static), "28.3")
        self.assertEqual(build_summary.cpu_cap_start_drop_of(rec_static), "28.3")
        self.assertEqual(build_summary.cpu_cap_drop_of(rec_midrun), "63.2")
        self.assertEqual(build_summary.cpu_cap_start_drop_of(rec_midrun), "28.3")
        self.assertEqual(build_summary.cpu_cap_start_drop_of({"conditions": {
            "cpuMaxFreqMHz": {"policy6": {"min": 3398.4, "hw": 4742.4, "cpus": "6-7"}},
        }}), "")

        static_rows = [dict(row(30.0, True, "PASS", False, "llama.cpp", "org/m", m),
                            cpu_capped="true", cpu_cap_drop_pct="28.3", cpu_cap_start_drop_pct="28.3",
                            task="short-chat")
                       for m in (1, 2, 3)]
        midrun_rows = [dict(row(20.0, True, "PASS", False, "litert-lm-cpu-ynnpack", "org/m", m),
                            cpu_capped="true", cpu_cap_drop_pct="63.2", cpu_cap_start_drop_pct="28.3",
                            task="short-chat")
                       for m in (4, 5, 6)]
        a_static = arm_row(static_rows, include_cpu_capped=True)
        a_midrun = arm_row(midrun_rows, include_cpu_capped=True)
        self.assertEqual((a_static["cpu_capped_counted_max_drop"], a_static["cpu_capped_counted_start_drop"]),
                         (28.3, 28.3))
        self.assertEqual((a_midrun["cpu_capped_counted_max_drop"], a_midrun["cpu_capped_counted_start_drop"]),
                         (63.2, 28.3))
        self.assertEqual(
            render_dashboard.cap_mark({
                "arm": "llama.cpp", "cpu_capped_counted": "3/3",
                **a_static,
            }),
            "⚠ cpu-capped >15 %, counted (--include-cpu-capped), static 28.3 % from start (3 of 3 runs)",
        )
        self.assertEqual(
            render_dashboard.cap_mark({
                "arm": "litert-lm-cpu-ynnpack", "cpu_capped_counted": "3/3",
                **a_midrun,
            }),
            "⚠ cpu-capped >15 %, counted (--include-cpu-capped), max drop 63.2 % (start 28.3 %, 3 of 3 runs)",
        )

    def test_deep_cap_label_uses_each_counted_run(self):
        for starts, expected in (
            (("30.0", "30.0"), "static 30.0 % from start (2 of 2 runs)"),
            (("30.0", "0.0"), "max drop 30.0 % (start 30.0 %, 2 of 2 runs)"),
            (("30.0", ""), "max drop 30.0 % (2 of 2 runs)"),
        ):
            with self.subTest(starts=starts):
                rows = [dict(row(20.0, True, "PASS", False, "llama.cpp", "org/m", i),
                             cpu_capped="true", cpu_cap_drop_pct="30.0", cpu_cap_start_drop_pct=start,
                             task="short-chat")
                        for i, start in enumerate(starts, 1)]
                pooled = arm_row(rows, include_cpu_capped=True)
                cell = dict(pooled, arm="llama.cpp", cpu_capped_counted="2/2")
                self.assertEqual(render_dashboard.cap_mark(cell),
                                 "⚠ cpu-capped >15 %, counted (--include-cpu-capped), " + expected)


class WindowsCudaRow(unittest.TestCase):
    """The llama.cpp CUDA row (backend=cuda): its own arm, tool dir and release asset, the CUDA runtime zip beside it."""

    MAIN, CUDART = b"main zip", b"cudart zip"
    CLI, CUDA_DLL, RT_DLL, SERVER = "c" * 64, "d" * 64, "e" * 64, {"llama-server.exe": "b" * 64}

    def pins(self):
        def sha(data):
            return hashlib.sha256(data).hexdigest()
        return {
            "vk": {"flavor": "vulkan", "artifact": "v.zip", "url": "https://example.invalid/v.zip", "size": 1,
                   "sha256": "f" * 64, "llama_cli_sha256": self.CLI, "llama_server_files": self.SERVER,
                   "dll_files": {"ggml-vulkan.dll": "a" * 64}},
            "cu": {"flavor": "cuda", "artifact": "llama-cuda.zip", "url": "https://example.invalid/llama-cuda.zip",
                   "size": len(self.MAIN), "sha256": sha(self.MAIN),
                   "cudart": {"artifact": "cudart.zip", "url": "https://example.invalid/cudart.zip",
                              "size": len(self.CUDART), "sha256": sha(self.CUDART)},
                   "llama_cli_sha256": self.CLI, "llama_server_files": self.SERVER,
                   "dll_files": {"ggml-cuda.dll": self.CUDA_DLL, "cudart64_13.dll": self.RT_DLL}},
        }

    def plan(self, tmp, rows):
        cells = os.path.join(tmp, "win.cells")
        with open(cells, "w") as fh:
            fh.write("".join(f"windows llama.cpp org/gguf short-chat {r} file=g.gguf context-tokens=2048 runs=1\n"
                             for r in rows))
        specs = run_windows_matrix.parse_model_specs(["llama.cpp:org/gguf=g.gguf:10"])
        return run_windows_matrix.plan_job([cells], "c", self.pins(), specs)

    def test_the_cuda_row_is_its_own_arm_and_tool_on_the_gpu_rows_words(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-wincuda-") as tmp:
            plan = self.plan(tmp, ["backend=gpu", "backend=cuda"])
        self.assertEqual([(r.arm, r.tool) for r in plan.rows],
                         [("llama.cpp-gpu", "llama-gpu"), ("llama.cpp-cuda", "llama-cuda")])
        self.assertEqual(plan.job["engines"], {"llama-gpu": "v.zip", "llama-cuda": "llama-cuda.zip"})
        vk, cu = (launch["args"] for launch in plan.job["launches"])
        self.assertEqual(vk, cu)
        self.assertNotIn("--device", cu)
        self.assertIn("-ngl", cu)

    def record(self, tmp, console, binaries):
        plan = self.plan(tmp, ["backend=cuda"])
        camp = pathlib.Path(tmp) / "c"
        logs = camp / "host-logs" / "inv"
        logs.mkdir(parents=True)
        (logs / "host.json").write_text(json.dumps({"model": "PC", "binaries": binaries}))
        (logs / "r00_run1.json").write_text(json.dumps({
            "exitCode": 0, "timedOut": False, "start": "2026-11-06T23:00:00.0000000+09:00", "elapsedSeconds": 5,
            "peakWorkingSetBytes": 1 << 30, "command": "llama-server.exe"}))
        (logs / "r00_run1.log").write_text(console)
        clean, _ = run_windows_matrix.write_records(plan, camp, "inv", pins=self.pins(), harness="test")
        with open(camp / f"{plan.rows[0].stem}.jsonl") as fh:
            return clean, json.loads(fh.readline())

    def console(self, device="CUDA0"):
        reply = "On-device AI keeps your words on your own laptop and answers with no network at all."
        event = {"choices": [{"delta": {"content": reply}, "finish_reason": "stop"}], "timings": {
            "cache_n": 0, "prompt_n": 19, "prompt_ms": 12.7, "prompt_per_second": 1500.0,
            "predicted_n": 21, "predicted_ms": 100.0, "predicted_per_second": 200.0}}
        answers = "".join(f"===TWO_PASS answer {n}===\ndata: {json.dumps(event)}\n\ndata: [DONE]\n" for n in (1, 2))
        return ("===TWO_PASS launch 1.0===\n===TWO_PASS ready 2.0===\n"
                "===TWO_PASS pass 1 start 2.1 ceilings===\n===TWO_PASS pass 1 end 2.3===\n"
                f"===TWO_PASS pass 2 start 2.3 ceilings===\n===TWO_PASS pass 2 end 2.5===\n{answers}===TWO_PASS server log===\n"
                "ggml_cuda_init: found 1 CUDA devices (Total VRAM: 16303 MiB):\n"
                "  Device 0: NVIDIA GeForce RTX 5080 Laptop GPU, compute capability 12.0, VMM: yes, VRAM: 16303 MiB\n"
                "0.00.178.886 I cmn  common_param: system_info: n_threads = 16 (n_threads_batch = 16) / 16 | "
                "CUDA : ARCHS = 860,890,1200 | USE_GRAPHS = 1 | CPU : SSE3 = 1 |\n"
                f"llama_prepare_model_devices: using device {device} (NVIDIA GeForce RTX 5080 Laptop GPU) "
                "(0000:01:00.0) - 15232 MiB free\n"
                f"load_tensors:      {device} model buffer size =  1407.73 MiB\n"
                "load_tensors: offloaded 36/36 layers to GPU\n===TWO_PASS stopped 1 ok===\n")

    def host_files(self, **drop):
        files = {f"llama-cuda/{k}": v for k, v in run_windows_matrix.llama_server_files(self.pins()["cu"]).items()}
        return {k: v for k, v in files.items() if k.split("/", 1)[1] not in drop.get("names", ())}

    def test_a_cuda_record_names_its_device_and_the_witness_reads_the_runtime_dlls(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-wincudarec-") as tmp:
            clean, rec = self.record(tmp, self.console(), self.host_files())
        self.assertEqual(clean, 1)
        self.assertEqual((rec["runtime"], rec["engineVersion"]), ("llama.cpp-cuda", "cu"))
        cond = rec["conditions"]
        self.assertEqual((cond["ggmlDevice"], cond["protocolFlags"]), ("CUDA0", []))
        self.assertIn("Device 0: NVIDIA GeForce RTX 5080 Laptop GPU, compute capability 12.0", cond["backendRegistered"])
        self.assertIn("CUDA : ARCHS = 860,890,1200", cond["backendRegistered"])
        self.assertTrue(rec["metrics"]["firstEver"])
        with tempfile.TemporaryDirectory(prefix="render-rules-wincudart-") as tmp:
            _, rec = self.record(tmp, self.console(), self.host_files(names=("cudart64_13.dll",)))
        self.assertEqual(rec["engineVersion"], "unknown (cudart64_13.dll unmatched in cu)")

    def test_a_cuda_row_that_ran_on_vulkan_is_flagged(self):
        with tempfile.TemporaryDirectory(prefix="render-rules-wincudavk-") as tmp:
            clean, rec = self.record(tmp, self.console(device="Vulkan0"), self.host_files())
        self.assertEqual(clean, 0)
        self.assertIsNone(rec["conditions"]["ggmlDevice"])
        self.assertIn("backend-not-registered", rec["conditions"]["protocolFlags"])

    def test_fetch_engines_fetches_the_cuda_runtime_zip_beside_its_own(self):
        pins, fetched = self.pins(), []
        body = {pins["cu"]["url"]: self.MAIN, pins["cu"]["cudart"]["url"]: self.CUDART}

        def fetch(url, dest):
            fetched.append(url)
            pathlib.Path(dest).write_bytes(body[url])

        with tempfile.TemporaryDirectory(prefix="render-rules-wincudafetch-") as tmp, redirect_stdout(io.StringIO()):
            out = run_windows_matrix.fetch_engines(pathlib.Path(tmp), pins, ["cu"], fetch=fetch)
            self.assertEqual([p.name for p in out["cu"]], ["llama-cuda.zip", "cudart.zip"])
            self.assertEqual([p.read_bytes() for p in out["cu"]], [self.MAIN, self.CUDART])
            run_windows_matrix.fetch_engines(pathlib.Path(tmp), pins, ["cu"], fetch=fetch)
            self.assertEqual(len(fetched), 2)  # both verified on disk: nothing fetched again
            out["cu"][1].unlink()  # the runtime zip gone: the dir moves aside and both come again
            run_windows_matrix.fetch_engines(pathlib.Path(tmp), pins, ["cu"], fetch=fetch)
            self.assertEqual(len(fetched), 4)
            body[pins["cu"]["cudart"]["url"]] = b"tampered!!"
            with self.assertRaisesRegex(ValueError, "cudart.zip did not match its pin"):
                run_windows_matrix.fetch_engines(pathlib.Path(tmp) / "other", pins, ["cu"], fetch=fetch)
            self.assertFalse(list((pathlib.Path(tmp) / "other").rglob("*.download")))

    def stage(self, listings):
        """windows_ssh_executor.stage_llama with the host faked: each file listing it asks for is the next of
        `listings` (the names whose pinned sha256 the host holds). -> (scp targets, PowerShell commands)"""
        import windows_ssh_executor as ex
        pins, ups, commands = self.pins(), [], []
        want = run_windows_matrix.llama_files(pins["cu"])

        def fake_ssh(command, timeout=300, check=True, runner=None):
            del timeout, check, runner
            commands.append(command)
            out = ""
            if command.startswith("foreach ($n in "):
                out = "".join(f"FILE {n} {want[n]}\n" for n in listings.pop(0))
            return subprocess.CompletedProcess([], 0, out, "")

        plan = run_windows_matrix.Plan(rows=[], models={}, labels={"llama-cuda": "cu"}, job={})
        zips = {"cu": [pathlib.Path("/m/llama-cuda.zip"), pathlib.Path("/m/cudart.zip")]}
        with patch.dict(os.environ, {"BENCH_WINDOWS_ROOT": r"C:\b"}), patch.object(ex, "ssh", fake_ssh), \
                patch.object(ex, "scp_up", lambda local, remote, runner=None: ups.append(remote)), \
                patch.object(ex.rwm, "load_pins", lambda: pins), \
                patch.object(ex.rwm, "fetch_engines", lambda *a, **k: zips), redirect_stdout(io.StringIO()):
            ex.stage_llama(plan, argparse.Namespace(engines_dir=None))
        return ups, commands

    def test_stage_puts_both_zips_in_the_cuda_dir_and_checks_every_pinned_file(self):
        everything = ["llama-cli.exe", "ggml-cuda.dll", "cudart64_13.dll"]
        # only llama-cli.exe matches (b11721's three assets carry one exe): the dir is staged, both zips
        ups, commands = self.stage([["llama-cli.exe"], everything])
        self.assertEqual(ups, [r"C:\b\engines\llama-cuda\llama-cuda.zip", r"C:\b\engines\llama-cuda\cudart.zip"])
        self.assertEqual(len([c for c in commands if "Expand-Archive" in c]), 2)
        ups, _ = self.stage([everything])  # every pinned file on the host already: nothing goes up
        self.assertEqual(ups, [])
        import windows_ssh_executor as ex
        with self.assertRaisesRegex(RuntimeError, r"cudart64_13\.dll differ from cu after staging"):
            self.stage([[], ["llama-cli.exe", "ggml-cuda.dll"]])
        self.assertTrue(callable(ex.host_mismatch))


class ThreadRows(unittest.TestCase):
    def test_a_row_with_a_set_number_of_threads_has_the_size_of_the_plain_cpu_row(self):
        entry = next(e for e in bench_common._load_json(bench_common.ARTIFACT_BYTES_JSON)["artifacts"]
                     if e["arm"] == "litert-lm-cpu" and e.get("sha256") and not e.get("since") and not e.get("platform"))
        args = (entry["model_id"], "", entry["resolved_files"][0], "2026-12-23")
        for arm in ("litert-lm-cpu-threads8", "litert-lm-cpu-threads16"):
            self.assertEqual(bench_common.artifact_entry(arm, *args, sha256=entry["sha256"]),
                             bench_common.artifact_entry("litert-lm-cpu", *args, sha256=entry["sha256"]))
            self.assertTrue(bench_common.artifact_entry(arm, *args, sha256=entry["sha256"]))


class FileInAFolder(unittest.TestCase):
    def test_a_gguf_in_a_folder_of_its_repository_is_found_by_its_file_name(self):
        files = ["Qwen3.8-27B/Qwen3.8-27B-Q4_0-head.gguf"]
        self.assertTrue(bench_common._artifact_matches("Qwen3.8-27B-Q4_0-head.gguf", "org/repo", files))
        self.assertFalse(bench_common._artifact_matches("model.onnx", "org/repo", ["cpu-int4/model.onnx"]))


class OldReportsTest(unittest.TestCase):
    def test_history_csv_repeats_no_verdict_of_a_rule_that_is_gone(self):
        """It holds both numbers of a pair as the report has them."""
        with tempfile.TemporaryDirectory() as folder:
            report = pathlib.Path(folder, "results", "regression-reports", "2026-08-01-made-up")
            report.mkdir(parents=True)
            (report / "verdicts.json").write_text(json.dumps({"baseline": "engine:v1.0.0", "candidate": "engine:v1.1.0", "verdicts": [
                {"mode": "device", "verdict": word, "cell": "a phone", "metric": "decode_tps", "base_median": 100, "cand_median": 120, "raw_delta_pct": 20.0}
                for word in ("IMPROVED", "OK", "INFO-ONLY", "UNRELIABLE")]}))
            with patch.object(build_summary, "ROOT", folder):
                path, count = build_summary.build_history(out_dir=folder)
            with open(path, newline="") as fh:
                rows = list(csv.DictReader(fh))
        self.assertEqual((count, {row["verdict"] for row in rows}), (4, {build_summary.NOT_DECIDED}))
        self.assertEqual({(row["base_median"], row["cand_median"], row["raw_delta_pct"]) for row in rows}, {("100", "120", "20.0")})


if __name__ == "__main__":
    unittest.main(verbosity=2)

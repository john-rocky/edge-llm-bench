#!/usr/bin/env python3
"""Offline contracts for the p1024 / d256 / ctx-2048 cells (task long-context-1024-gen256)
of the dashboard job, and for the Android runner's gate on their two-iteration launches.

Nothing touches adb: launches, sleeps and thermal reads are mocked; the gate is the real
scripts/cell_gate.py. The weekly set covers the original 1024-only files with the
current Android GPU build and the 2026-12-19 additions in parts t and u.
"""
import contextlib
import hashlib
import importlib.util
import io
import itertools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

# the form before the same-state-rule, which BENCH_TWO_PASS=0 still runs; test_two_pass.py checks the default
os.environ["BENCH_TWO_PASS"] = "0"
import parsers
import run_campaign as campaign
import run_cell as cell

ROOT = Path(cell.ROOT)
TASK = "long-context-1024-gen256"
CTX = 2048
BUDGET = 256
WEEKLY = ROOT / "matrices/dashboard-text-v1.cells"
HALVES = {h: ROOT / f"matrices/dashboard-text-v1-android-{h}.cells" for h in ("t", "qwen06", "qwen17", "e2b", "qwen4b-short", "qwen4b-long", "b2")}
# rows of two other lists stand in the phones' parts too (schedule.json in_parts)
GUESTS = [ROOT / f"matrices/{f}.cells" for f in ("dashboard-executorch-v1-android", "dashboard-ortgenai-v1-android-ort")]
ONLY_1024 = [ROOT / "matrices/dashboard-longctx1024-v1.cells"] + [
    ROOT / f"matrices/dashboard-longctx1024-v1-android-{h}.cells" for h in ("a", "b1", "b2")]
GATE = ROOT / "scripts/cell_gate.py"
# the build the weekly GPU rows name (android/engine-pins.json), so that a pin move changes no line here
GPU_BUILD = cell.load_pins()["android_pins"]["litert-lm"] + "-pregpu"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


VALIDATE = load_module("validate_cells", ROOT / "scripts/validate_cells.py")


def rows(path):
    """(line, platform, runtime, model id, task, opts) per active or excluded row."""
    out = []
    for raw in Path(path).read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            out.append((line, *VALIDATE.parse_line(line)))
    return out


def pinned_rows(path):
    """rows() without the beside=<tag> rows: a beside row is a pinned row run on a newer release
    (docs/dashboard-cells-v1.md), not a row of the set the twin and inventory checks define; the pinned row
    it copies is checked there, and the mirror checks still see every row."""
    return [r for r in rows(path) if not r[5].get("beside")]


def android_cell(line):
    parts = line.split()
    return {"runtime": parts[1], "model_id": parts[2], "task": parts[3],
            "opts": dict(kv.split("=", 1) for kv in parts[4:])}


# ------------------------------------------------------------------ the task

class TaskContract(unittest.TestCase):
    def test_prompt_matches_the_swift_task_and_its_budget(self):
        generator = load_module("prompt_generator", ROOT / "scripts/gen_task_prompts.py")
        swift = (ROOT / "ios/BenchmarkApp/Sources/Benchmark/Tasks/LongContextTask.swift").read_text()
        raw_lorem = re.search(r'let lorem = """\n(.*?)\n\s*"""', swift, re.S).group(1)
        lorem = "".join(line.strip().removesuffix("\\") for line in raw_lorem.splitlines())
        # the tail since 2026-10-19: LongContextTask.norefTail (the 2K ladder's -noref sentence),
        # which the task appends as "\n\n" + tail
        noref = swift.split("static let norefTail = ")[1].split("\n\n")[0]
        tail = "".join(json.loads('"' + s + '"') for s in re.findall(r'"((?:\\.|[^"\\])*)"', noref))
        per_block = int(re.search(r"tokensPerBlock = (\d+)", swift).group(1))
        registry = (ROOT / "ios/BenchmarkApp/Sources/Benchmark/BenchmarkTask.swift").read_text()
        definition = re.search(r'LongContextTask\(id: "' + TASK + r'"(.*?)\)', registry, re.S).group(1)
        self.assertIn("forceLongOutput: true", definition)
        self.assertIn("tail: LongContextTask.norefTail", definition)
        self.assertNotIn("blocks:", definition)          # the block count is the estimate
        target = int(re.search(r"targetTokens: (\d+)", definition).group(1))
        blocks = max(1, target // per_block)
        self.assertEqual(blocks, 18)
        self.assertEqual(tail, generator.NOREF_TAIL)
        expected = "\n".join([f"[{i}] {lorem}" for i in range(blocks)] + ["\n\n" + tail])
        text, budget = generator.PROMPTS[TASK]
        self.assertEqual(text.encode(), expected.encode())
        self.assertEqual((ROOT / "prompts/text" / f"{TASK}.txt").read_bytes(), expected.encode())
        self.assertEqual(budget, int(re.search(r"maxTokens: (\d+)", definition).group(1)))
        self.assertEqual(budget, BUDGET)
        budgets = dict(line.split("\t") for line in (ROOT / "prompts/text/budgets.tsv").read_text().splitlines())
        self.assertEqual(int(budgets[TASK]), BUDGET)
        # the text's version: the Swift task's, the generator's and the drivers' sidecar agree
        version = re.search(r'promptVersion: "([^"]+)"', definition).group(1)
        versions = dict(line.split("\t") for line in (ROOT / "prompts/text/versions.tsv").read_text().splitlines())
        self.assertEqual((version, generator.VERSIONS[TASK], versions[TASK]), ("noref-2026-10-19",) * 3)
        self.assertEqual(cell.prompt_version(TASK), "noref-2026-10-19")

    def test_a_protocol_launch_parses_clean_and_overruns_are_flagged(self):
        def iteration(p, g, rate):
            return (f"BenchmarkInfo:\n  Time to first token: 0.9 s\n"
                    f"  Prefill Turn 1: Processed {p} tokens in 1s duration.\n"
                    f"    Prefill Speed: {p}.0 tokens/sec.\n"
                    f"  Decode Turn 1: Processed {g} tokens in 1s duration.\n"
                    f"    Decode Speed: {rate} tokens/sec.\n")
        clean = f"executor_settings:\nmax_tokens: {CTX}\n" + iteration(1339, 256, 40.0) + iteration(1339, 256, 41.0)
        samples, check = parsers.context_prompt_results(clean, CTX, BUDGET)
        self.assertEqual(check["protocolFlags"], [])     # 1,339 + 256 fits the 2,048 allocation
        self.assertEqual([s["promptTokenCount"] for s in samples], [1339, 1339])
        over = clean.replace("Processed 256", "Processed 257", 1)
        self.assertIn("iteration-1-output-budget-exceeded",
                      parsers.context_prompt_results(over, CTX, BUDGET)[1]["protocolFlags"])


# ------------------------------------------------------------------ the cells

class CellsContract(unittest.TestCase):
    TWIN_RUNTIMES = ("litert-lm", "llama.cpp", "mlx-swift", "mlx-lm", "executorch", "onnxruntime-genai")
    # On the Mac's CPU the reply of Qwen3 0.6B to the 1K text repeats itself, so no 1K group stands beside this short chat.
    CHAT_ALONE = "qwen3-0.6b-cpu-chat"

    def test_every_short_chat_row_has_one_1024_twin(self):
        weekly = pinned_rows(WEEKLY)
        twins = [r for r in weekly if r[4] == TASK]
        paired = set()        # the anchor and the row of its model that the table reads share one 1024 row
        for line, plat, rt, mid, task, opts in weekly:
            if task != "short-chat":
                continue
            # one arm = runtime + backend (Android litert cpu and gpu share the model id)
            # and one file: a phone can run another file of the model than its neighbours (exclude-on=)
            matches = [t for t in twins if t[1:4] == (plat, rt, mid)
                       and all(t[5].get(key) == opts.get(key) for key in ("backend", "file"))]
            if rt not in self.TWIN_RUNTIMES or opts.get("turns") == self.CHAT_ALONE and rt in ("litert-lm", "llama.cpp"):
                self.assertEqual(matches, [], f"no 1024 row for {rt}: {line}")
                continue
            self.assertEqual(len(matches), 1, line)
            paired.add(matches[0][0])
            twin = matches[0][5]
            # the anchor keeps its file when the rows of its model move to another one: then only its 1024 row is left out
            for key in ("backend", "engine-build", "file", "cooldown") + (() if opts.get("anchor") else ("exclude",)):
                self.assertEqual(twin.get(key), opts.get(key), f"{key}: {matches[0][0]}")
            self.assertNotIn("anchor", twin)               # the anchor stays the short-chat cell
            self.assertEqual(twin.get("runs"), "3" if rt == "mlx-lm" else None)      # its program warms up before the runs that it counts
            if rt in ("mlx-swift", "mlx-lm"):              # MLX grows its cache: no flag
                self.assertNotIn("context-tokens", twin)
            else:
                self.assertEqual(twin.get("context-tokens"), str(CTX))
        self.assertEqual({t[0] for t in twins}, paired)
        # The original 69 pairs, three arms per added model, including excluded MLX pairs, and the second GPU file of LFM3-1.7B
        # that the Mac runs beside the older one. Then LiteRT-LM and llama.cpp on the Mac's CPU: three rows of Qwen3 1.7B, two of 4B.
        # Then MLX's Python package and llama.cpp's Q4_0 file on the Mac's GPU, for three sizes of Qwen3.
        # Then llama.cpp's Q4_0 file on the Galaxy S26, for four models, and there LiteRT-LM's newer GPU file of LFM3 1.7B.
        # Then the files that llama.cpp runs on the iPhone in place of the older ones, for five models.
        # Then the files that LiteRT-LM and llama.cpp run on the Mac's GPU in place of the older ones, for three sizes of Gemma 4.
        # Then the files that ExecuTorch ran on the Mac's GPU before its present ones, for three sizes of Qwen3: excluded, for their last numbers.
        # Three more pairs keep the last numbers of the mlx-community Qwen3 files on the iPhone.
        self.assertEqual(len(twins), 69 + 3 * (2 + 2 + 4) + 1 + 3 + 2 + 2 * 3 + 4 + 1 + 5 + 2 * 3 + 3 + 3)

    def test_weekly_rows_are_the_1024_set(self):
        def alone(row):       # as a row that runs in no turns
            return re.sub(r" turns=\S+", "", row)
        weekly = {alone(r[0]) for r in pinned_rows(WEEKLY) if r[4] == TASK}
        # The standalone 1024 files retain their original Android GPU build and the Mac's 300 s rest.
        def now(row):
            row = re.sub(r"(?<=engine-build=)v[0-9.]+-pregpu", GPU_BUILD, row)
            return row.replace("cooldown=300", "cooldown=60") if row.startswith("mac ") else row
        defined = {now(r[0])
                   for path in ONLY_1024 for r in rows(path) if r[4] == TASK}
        for part, count in (("android-t", 8), ("ios-t", 6), ("mac-t", 7), ("mac-u", 8)):
            platform, part = part.split("-")[0], ROOT / f"matrices/dashboard-text-v1-{part}.cells"
            added = [alone(r[0]) for r in pinned_rows(part) if r[1] == platform and r[4] == TASK]
            self.assertEqual(len(added), count)
            defined.update(added)
        self.assertEqual(weekly, defined)

    def test_android_halves_mirror_the_parent(self):
        parent = [r[0] for r in rows(WEEKLY) if r[1] == "android"]
        union = []
        guests = {r[0] for path in GUESTS for r in rows(path) if "anchor" not in r[5]}
        for half, path in HALVES.items():
            lines = [r[0] for r in rows(path) if r[0] not in guests]
            self.assertTrue(set(lines) <= set(parent), half)
            anchors = [r for r in rows(path) if r[5].get("anchor") == "1"]
            self.assertEqual(len(anchors), 1, half)
            union += [line for line in lines if "anchor=1" not in line]
        self.assertEqual(sorted(union), sorted(line for line in parent if "anchor=1" not in line))
        # a model's 1024 rows run in the part that pushes its short-chat files; Qwen3 4B has a part for each task
        together = {**{h: [f] for h, f in HALVES.items() if not h.startswith("qwen4b-")},
                    "qwen4b": [f for h, f in HALVES.items() if h.startswith("qwen4b-")]}
        for half, paths in together.items():
            half_rows = [r for path in paths for r in rows(path) if r[0] not in guests]
            models = {r[3] for r in half_rows if r[4] == "short-chat" and "anchor" not in r[5]}
            if half == "qwen06":
                models.add("unsloth/Qwen3-0.6B-GGUF")   # the anchor model's own 1024 row
            self.assertEqual({r[3] for r in half_rows if r[4] == TASK}, models, half)


# ------------------------------------------------------------------ the Android launch

class AndroidLaunchContract(unittest.TestCase):
    def android_1024(self):
        return [android_cell(r[0]) for r in rows(WEEKLY) if r[1] == "android" and r[4] == TASK]

    def test_litert_rows_run_the_two_iteration_path_with_the_256_budget(self):
        cells = [c for c in self.android_1024() if c["runtime"] == "litert-lm"]
        # a row beside a pinned one (beside=<tag>) launches as it does, on its own build
        # 15 pinned rows: LFM3 1.7B has two files for the GPU, one for the Galaxy S26 and one for the other phones
        self.assertEqual(len([c for c in cells if not c["opts"].get("beside")]), 15)
        for c in cells:
            o = c["opts"]
            tag = o.get("beside")
            self.assertEqual(o.get("engine-build"),
                             (f"{tag}-pregpu" if tag else GPU_BUILD) if o["backend"] == "gpu" else tag)
            model = f"{cell.DEV_DIR}/models/{c['model_id'].replace('/', '_')}_{o['file']}"
            prompt = f"{cell.DEV_DIR}/prompts/{TASK}.txt"
            # a GPU row on a side build (engine-build=) runs that build's tool and reads the
            # model through the build's own link (run_cell.side_model_path)
            engine_dir = f"{cell.ENGINES_DIR}/{o['engine-build']}" if o.get("engine-build") else None
            if engine_dir:
                model = cell.side_model_path(engine_dir, model)
            command, binary, sampler, note = cell.engine_command(
                "litert-lm", o["backend"], model, TASK, prompt, BUDGET, None, int(o["context-tokens"]),
                engine_dir=engine_dir, engine_build=o.get("engine-build"))
            self.assertEqual(binary, "litert_lm_advanced_main")
            self.assertEqual(note, CTX)
            for flag in (f"--backend={o['backend']}", f"--model_path={model}", f"--input_prompt_file={prompt}",
                         f"--max_num_tokens={CTX}", f"--max_output_tokens={BUDGET}", "--num_iterations=2",
                         "--benchmark_prefill_tokens=0", "--benchmark_decode_tokens=0", "--use_session=false"):
                self.assertIn(flag, command)
            # Qwen3.5 runs with thinking off (2026-12-19); the other files' command is unchanged
            if "qwen3.5" in c["model_id"].lower():
                self.assertTrue(command.endswith(" --enable_thinking=false --speculative_decoding=off"))
            else:
                self.assertNotIn("--enable_thinking", command)
            stem = cell.capture_stem("litert-lm", o["backend"], c["model_id"], TASK, o["file"], CTX)
            self.assertTrue(stem.endswith(f"__ctx{CTX}_file" + hashlib.sha256(o["file"].encode()).hexdigest()))
            self.assertEqual(campaign.records_per_launch(c), 2)
            planned, planned_binary, _ = campaign.planned_command(c)
            self.assertTrue(planned.endswith(command))
            self.assertEqual(planned_binary, binary)

    def test_llama_rows_allocate_2048_and_write_one_record(self):
        cells = [c for c in self.android_1024() if c["runtime"] == "llama.cpp"]
        # 11 pinned rows: one a model, and for four models one with the file that the Galaxy S26 runs in its place;
        # each may have its beside=<tag> twin (the same launch on a newer release)
        self.assertEqual(len([c for c in cells if not c["opts"].get("beside")]), 11)
        for c in cells:
            model = f"{cell.DEV_DIR}/models/{c['model_id'].replace('/', '_')}_{c['opts']['file']}"
            prompt = f"{cell.DEV_DIR}/prompts/{TASK}.txt"
            # Gemma 4 (2026-10-19) and Qwen3.5 (2026-12-19) run with thinking off, every other family
            # the template's default
            off = any(f in c["model_id"].lower() for f in ("gemma-4", "qwen3.5"))
            think = " --chat-template-kwargs '{\"enable_thinking\":false}'" if off else ""
            # LFM3's GGUF file names a repeat penalty, which llama.cpp takes
            sampler = "greedy, repeat penalty 1.1 from the model file" if "LFM3" in model else "greedy"
            self.assertEqual(cell.engine_command("llama.cpp", None, model, TASK, prompt, BUDGET, None, CTX),
                             (f"./llama-cli -m {model} -t 4 -c {CTX} -f {prompt} -n {BUDGET} "
                              f"--temp 0 --top-p 1 -st{think} --spec-type none", "llama-cli", sampler, CTX))
            self.assertEqual(campaign.records_per_launch(c), 1)
            self.assertIn(f"__ctx{CTX}_file", cell.capture_stem("llama.cpp", None, c["model_id"], TASK,
                                                                c["opts"]["file"], CTX))

    def test_qwen35_thinking_flag_only_on_builds_that_take_it(self):
        for build, ok in ((None, True), ("v0.21.0-pregpu", True), ("v0.22.1", True), ("v0.19.0-pregpu", False),
                          ("public-0.19.0-20261029", False), ("native-pregpu", False)):
            self.assertEqual(cell.litert_thinking_flag_ok(build), ok, build)
        model = f"{cell.DEV_DIR}/models/litert-community_Qwen3.5-0.8B_Qwen3.5-0.8B_mixed48_h1024.litertlm"
        prompt = f"{cell.DEV_DIR}/prompts/{TASK}.txt"
        on = cell.engine_command("litert-lm", "cpu", model, TASK, prompt, BUDGET, None, CTX)[0]
        old = cell.engine_command("litert-lm", "cpu", model, TASK, prompt, BUDGET, None, CTX,
                                  engine_dir="/data/local/tmp/x", engine_build="v0.19.0-pregpu")[0]
        self.assertEqual(cell.litert_chat_conditions(on), {"thinking": False})
        self.assertEqual(cell.litert_chat_conditions(old), {})

    def test_minicpm5_thinks_on_both_engines(self):
        """The same-bits table compares LiteRT-LM and llama.cpp on one model: both sides think, as the model does by
        itself, and the records of both say so (without the rule LiteRT-LM's file answers at once)."""
        for name in ("dashboard-samebits-v1-android.cells", "dashboard-tracked-onchange-v1-android.cells"):
            seen = set()
            for line, plat, rt, mid, task, opts in rows(ROOT / "matrices" / name):
                if plat != "android" or "minicpm5" not in (mid + opts.get("file", "")).lower():
                    continue
                command, binary, _ = campaign.planned_command(android_cell(line))
                model = f"{cell.DEV_DIR}/models/{mid.replace('/', '_')}_{os.path.basename(opts['file'])}"
                if rt == "llama.cpp":
                    self.assertTrue(command.endswith(" -st " + cell.llama_thinking_flags(True) + " --spec-type none"), command)
                    self.assertIs(cell.llama_chat_conditions(model)["thinking"], True)
                else:
                    self.assertTrue(command.endswith(" --enable_thinking=true --speculative_decoding=off"), command)
                    self.assertEqual(cell.litert_chat_conditions(command), {"thinking": True})
                seen.add(rt)
            self.assertEqual(seen, {"litert-lm", "llama.cpp"}, name)
        # a MiniCPM model of another family keeps its template's default
        for other in ("litert-community/MiniCPM-V-4.7-1B", "litert-community/MiniCPM-OCR-1.0", "unsloth/Qwen3-0.6B-GGUF"):
            self.assertEqual((cell.thinking(other), cell.litert_thinking_flag(other)), (None, ""), other)

    def test_short_chat_rows_run_one_advanced_iteration(self):
        for line, plat, rt, mid, task, opts in rows(WEEKLY):
            if plat != "android" or rt != "litert-lm" or task != "short-chat":
                continue
            c = android_cell(line)
            self.assertEqual(campaign.records_per_launch(c), 1)
            planned, binary, _ = campaign.planned_command(c)
            self.assertEqual(binary, "litert_lm_advanced_main")
            self.assertIn("--max_output_tokens=128 --num_iterations=1 --async=false --benchmark "
                          "--benchmark_prefill_tokens=0 --benchmark_decode_tokens=0 --use_session=false", planned)
            self.assertNotIn("--max_num_tokens", planned)

    def test_dry_run_plan_lists_the_1024_cells_without_a_device(self):
        with patch.dict(os.environ, {"ROUNDS": "1"}), \
             patch.object(sys, "argv", ["run_campaign.py", str(HALVES["qwen06"]), "--dry-run"]), \
             patch.object(campaign.subprocess, "run", side_effect=AssertionError("subprocess forbidden")), \
             patch.object(campaign.subprocess, "call", side_effect=AssertionError("subprocess forbidden")), \
             patch.object(campaign, "thermal_status", side_effect=AssertionError("device forbidden")), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(campaign.main(), 0)
        plan = [json.loads(line) for line in output.getvalue().splitlines()]
        long = [p for p in plan if TASK in p.get("cell", "") and "beside=" not in p["cell"] and not p["cell"].startswith("executorch")]
        self.assertEqual(len(long), 4)      # the plan without a phone names the rows of every phone
        # a row beside a pinned one (beside=<tag>) runs right after it, or after the row of another release beside it, in every round; the
        # anchor's own one runs in the rounds, next to the row it is compared with, because the anchor runs before them
        anchor = "llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat "
        beside = [(before, p) for before, p in zip(plan, plan[1:]) if "beside=" in p.get("cell", "")]
        for before, p in beside:
            if p["cell"].startswith(anchor) and not before["cell"].startswith(anchor):
                self.assertTrue(before["cell"].startswith("litert-lm-cpu litert-community/Qwen3-0.6B short-chat "), before["cell"])
            else:
                self.assertEqual(*(re.sub(r" beside=\S+", "", one["cell"]) for one in (before, p)))
        self.assertTrue(any(p["cell"].startswith(anchor) for _, p in beside))
        for p in long:
            self.assertIn(f"context-tokens={CTX}", p["cell"])
            if p["binary"] == "litert_lm_advanced_main":
                self.assertIn(f"--max_num_tokens={CTX} --max_output_tokens={BUDGET} --num_iterations=2",
                              p["command"])
            else:
                self.assertIn(f"-c {CTX} -f {cell.DEV_DIR}/prompts/{TASK}.txt -n {BUDGET}", p["command"])


# ------------------------------------------------------------------ the gate

PAIRED = {"runtime": "litert-lm", "model_id": "litert-community/Qwen3-0.6B", "task": TASK,
          "opts": {"backend": "gpu", "file": "qwen3_0_6b_mixed_int4.litertlm", "context-tokens": str(CTX)}}
STEM = cell.capture_stem("litert-lm", "gpu", PAIRED["model_id"], TASK, PAIRED["opts"]["file"], CTX)


STATES = itertools.repeat("nominal")     # the thermal state each launch starts in


def write_launch(folder, minute, cold, warm, tag):
    """One launch as run_cell's context-prompt path stores it: two records, iteration 1
    cold and iteration 2 warm, one stem, one stamp."""
    state = next(STATES)
    for iteration, rate in ((1, cold), (2, warm)):
        rec = {"schemaVersion": 1, "task": TASK, "timestamp": f"2026-10-06T01:{minute:02d}:00Z",
               "capture": tag,
               "metrics": {"decodeTokensPerSecond": rate, "coldRun": iteration == 1,
                           "initialThermalState": state, "promptTokenCount": 1339,
                           "generatedTokenCount": 256},
               "conditions": {"iterationIndex": iteration, "regime": "cold" if iteration == 1 else "warm"}}
        name = f"{STEM}_2026-10-06T01-{minute:02d}-00.000000_run1_iter{iteration}.json"
        (folder / name).write_text(json.dumps(rec))


class PairedGate(unittest.TestCase):
    def gated(self, first, retry):
        """apply_gate on a three-launch capture `first`; a retry writes `retry`.
        -> (live records, quarantined records, FLAGGED.txt, relaunch count)"""
        tmp = tempfile.TemporaryDirectory(prefix="longctx1024-gate-")
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name)
        minutes = iter(range(60))
        for cold, warm in first:
            write_launch(folder, next(minutes), cold, warm, "first")

        def relaunch(cell_, out_dir, runs, *args, **kwargs):
            self.assertEqual(runs, 3)
            for cold, warm in retry:
                write_launch(Path(out_dir), next(minutes), cold, warm, "retry")
            return 0

        with patch.object(campaign, "run_cell_once", side_effect=relaunch) as launches, \
             patch.object(campaign.time, "sleep"), \
             patch.object(campaign, "wait_nominal", return_value="nominal"), \
             contextlib.redirect_stdout(io.StringIO()):
            campaign.apply_gate(PAIRED, str(folder), 3)
        live = [json.loads(p.read_text()) for p in sorted(folder.glob(STEM + "_*.json"))]
        quarantined = sorted(folder.glob("*.json.attempt1"))
        flagged = folder / "FLAGGED.txt"
        return live, quarantined, flagged.read_text() if flagged.exists() else "", launches.call_count

    def test_a_flagged_capture_is_replaced_whole(self):
        # cold 10 beside 30 / 30: COLLAPSE on the launch that matters
        live, quarantined, flagged, relaunched = self.gated(
            [(30.0, 31.0), (30.0, 31.0), (10.0, 31.0)], [(29.0, 30.0), (30.0, 31.0), (31.0, 31.5)])
        self.assertEqual(relaunched, 1)
        self.assertEqual(len(quarantined), 6)               # both records of all three launches
        self.assertEqual(len(live), 6)
        self.assertEqual({r["capture"] for r in live}, {"retry"})   # nothing of the first capture pools
        self.assertEqual(flagged, "")

    def test_warm_spread_alone_is_information(self):
        first = [(30.0, 30.0), (30.5, 30.0), (31.0, 40.0)]  # cold within 3 %, warm 33 % apart
        live, quarantined, flagged, relaunched = self.gated(first, [])
        self.assertEqual((relaunched, len(quarantined), len(live), flagged), (0, 0, 6, ""))
        with tempfile.TemporaryDirectory(prefix="longctx1024-auto-") as tmp:
            for minute, (cold, warm) in enumerate(first):
                write_launch(Path(tmp), minute, cold, warm, "first")
            files = sorted(str(p) for p in Path(tmp).glob("*.json"))
            auto = subprocess.run([sys.executable, str(GATE), "--runs", "3"] + files,
                                  capture_output=True, text=True).stdout
            cold = subprocess.run([sys.executable, str(GATE), "--runs", "3", "--basis", "cold"] + files,
                                  capture_output=True, text=True).stdout
        self.assertTrue(auto.startswith("SPREAD"), auto)    # the old reading: 1.5 launches, two warm values
        self.assertEqual(cold.strip(), "OK")

    def test_level_is_read_on_the_cold_records(self):
        # the retry is uniformly slow on its cold iteration while its warm one looks normal
        live, quarantined, flagged, relaunched = self.gated(
            [(30.0, 30.0), (30.0, 30.0), (9.0, 30.0)], [(12.0, 30.0), (12.0, 30.0), (13.0, 30.0)])
        self.assertEqual((relaunched, len(quarantined), len(live)), (1, 6, 6))
        self.assertIn("retry='LEVEL 40'", flagged)

    def test_a_retry_far_under_its_level_is_not_only_hot_or_uneven(self):
        first = [(20.0, 20.0), (20.0, 20.0), (4.0, 20.0)]
        for retry, states, said in (
                ([(2.0, 20.0), (2.2, 20.0), (1.8, 20.0)], ("nominal", "light", "light"), "LEVEL 10"),
                ([(19.0, 20.0), (3.0, 20.0), (2.0, 20.0)], ("nominal",) * 3, "LEVEL 15"),
                ([(19.0, 20.0), (18.0, 20.0), (18.5, 20.0)], ("nominal", "light", "light"), "HOT nominal,light,light"),
                ([(19.0, 20.0), (18.0, 20.0), (4.0, 20.0)], ("nominal",) * 3, "COLLAPSE 22")):
            with self.subTest(said), patch.object(sys.modules[__name__], "STATES", iter(["nominal"] * 3 + list(states))):
                self.assertIn(f"retry='{said}'", self.gated(first, retry)[2])

    def test_a_capture_slow_from_its_first_run_is_measured_again(self):
        """Against the cell's last sitting: same phone, same engine version, half its speed."""
        phone, engine, slow, usual = "Phone A", "v2", [7.0, 7.2, 7.4], [20.0, 21.0, 22.0]
        day, day_before = "2026-12-15-dashboard-v1-a-x-android", "2026-12-08-dashboard-v1-a-x-android"

        def write(raw, camp, rates, minute, on, version):
            folder = raw / camp / "app-path-android"
            folder.mkdir(parents=True, exist_ok=True)
            for i, rate in enumerate(rates):
                rec = {"task": TASK, "timestamp": f"{camp[:10]}T01:{minute + i:02d}:00Z", "engineVersion": version, "device": {"modelIdentifier": on},
                       "metrics": {"decodeTokensPerSecond": rate, "coldRun": True, "initialThermalState": "nominal"}}
                (folder / f"{STEM}_{camp[:10]}T01-{minute + i:02d}-00.000000_run1_iter1.json").write_text(json.dumps(rec))
            return folder

        def gated(first, retry, earlier=day_before, before=usual, on=phone, version=engine, today=day, held=False, back=None, between=None):
            with tempfile.TemporaryDirectory(prefix="level-") as tmp:
                raw = Path(tmp)
                write(raw, earlier, before, 0, on, version)
                if between:
                    write(raw, between, slow, 0, "Phone B", version)
                if held or back:
                    (raw / earlier / "REVIEW.md").write_text("held")
                if back:      # committed without these rows; their files stay on this machine
                    (raw / earlier / "WITHHELD.txt").write_text(f"# rows\n{back}: its speed fell\n")
                folder = write(raw, today, first, 0, phone, engine)
                cell_ = {**PAIRED, "opts": dict(PAIRED["opts"])}
                with patch.object(campaign, "run_cell_once", side_effect=lambda *a, **k: write(raw, today, retry, 30, phone, engine)) as again, \
                     patch.object(campaign, "records_per_launch", return_value=1), patch.object(campaign.time, "sleep"), \
                     patch.object(campaign, "wait_nominal", return_value="nominal"), contextlib.redirect_stdout(io.StringIO()):
                    campaign.apply_gate(cell_, str(folder), 3)
                flagged = folder / "FLAGGED.txt"
                return again.call_count, flagged.read_text() if flagged.exists() else ""

        self.assertEqual(gated(slow, usual), (1, ""))                       # back at its speed: the number stands without a mark
        count, flagged = gated(slow, slow)
        self.assertEqual(count, 1)
        self.assertIn("first='LEVEL 34' retry='LEVEL 34'", flagged)         # as slow again: kept, and said
        count, flagged = gated(slow, usual, between="2026-12-12-dashboard-v1-a-lab-y-android")       # another phone's folder, newer than this one's last
        self.assertEqual((count, flagged), (1, ""))
        row = f"{campaign.arm_of(PAIRED)} {PAIRED['model_id']} {TASK}"
        self.assertEqual(gated(slow, usual, back=row.replace(TASK, "short-chat")), (1, ""))       # only another row of that sitting was held back
        for name, case in {
                "more than half": dict(first=[11.0, 11.2, 11.4]),
                "this row held back": dict(back=row),
                "another phone": dict(on="Phone B"),
                "another engine version": dict(version="v1"),
                "a held sitting": dict(held=True),
                "the same day": dict(earlier="2026-12-15-dashboard-v1-a-w-android"),
                "another phone's folder": dict(earlier="2026-12-08-dashboard-v1-b-x-android"),
                "an anchor phase": dict(earlier="2026-12-08-dashboard-v1-a-x-anchor-android"),
                "a stopped sitting": dict(earlier="2026-12-08-dashboard-v1-a-x-stopped-android"),
                "a campaign outside the weekly job": dict(today="2026-12-15-by-itself-android"),
                "an anchor phase of today": dict(today="2026-12-15-dashboard-v1-a-x-anchor-android")}.items():
            with self.subTest(name):
                self.assertEqual(gated(case.pop("first", slow), usual, **case), (0, ""))

    def test_a_rerun_rests_as_long_as_its_row_asks(self):
        first, retry = [(30.0, 31.0), (30.0, 31.0), (10.0, 31.0)], [(29.0, 30.0)] * 3
        for asked, between, before in ((None, 120, 180), ("60", 120, 180), ("150", 150, 180), ("300", 300, 300)):
            row = {**PAIRED, "opts": {**PAIRED["opts"], **({"cooldown": asked} if asked else {})}}
            with self.subTest(asked), tempfile.TemporaryDirectory(prefix="rest-") as tmp, patch.dict(campaign.LAUNCH_WALL, {}, clear=True):
                folder, minutes, cmds, slept = Path(tmp), iter(range(60)), [], []
                for cold, warm in first:
                    write_launch(folder, next(minutes), cold, warm, "first")

                def launched(cmd, *args, **kwargs):
                    if "run_cell.py" not in cmd[1]:
                        return run(cmd, *args, **kwargs)
                    cmds.append(cmd)
                    for cold, warm in retry:
                        write_launch(folder, next(minutes), cold, warm, "retry")
                    return SimpleNamespace(returncode=0, stdout="", stderr="")

                run = subprocess.run
                with patch.object(campaign.subprocess, "run", side_effect=launched), patch.object(campaign.subprocess, "call", side_effect=lambda *a, **k: launched(*a, **k).returncode), \
                     patch.object(campaign.time, "sleep", side_effect=slept.append), \
                     patch.object(campaign, "wait_nominal", return_value="nominal"), contextlib.redirect_stdout(io.StringIO()) as said:
                    campaign.apply_gate(row, tmp, 3)
                    self.assertEqual(campaign.rerun_block_s(row, 3), 3 * 300.0 + 2 * between)
                self.assertEqual([c[c.index("--cooldown") + 1] for c in cmds], [str(between)])
                self.assertEqual(slept[:1], [before])
                self.assertIn(f"cooldown {before}s, re-run once", said.getvalue())

    def test_gate_command_carries_the_basis_only_for_two_record_launches(self):
        cases = [
            (PAIRED, 2, True),
            ({**PAIRED, "runtime": "llama.cpp", "opts": {"file": "x.gguf", "context-tokens": str(CTX)}}, 1, False),
            ({**PAIRED, "task": "short-chat", "opts": {"backend": "gpu", "file": "x.litertlm"}}, 1, False),
            ({**PAIRED, "task": "native-benchmark-1024x256"}, 1, False),
            ({**PAIRED, "task": "endurance-chat-30m"}, 1, False),
        ]
        for c, per_launch, cold_basis in cases:
            self.assertEqual(campaign.records_per_launch(c), per_launch, c)
            with tempfile.TemporaryDirectory(prefix="longctx1024-cmd-") as tmp, \
                 patch.object(campaign.subprocess, "run", return_value=SimpleNamespace(stdout="OK\n")) as run:
                campaign.gate_verdict(c, tmp, 3)
            argv = run.call_args.args[0]
            self.assertEqual("--basis" in argv, cold_basis, c)
            if cold_basis:
                self.assertEqual(argv[argv.index("--basis") + 1], "cold")


if __name__ == "__main__":
    unittest.main(verbosity=2)

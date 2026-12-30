#!/usr/bin/env python3
"""drafter=on|off in a list: one text row with and without a helper model that guesses the next tokens (speculative decoding, MTP).

    python3 scripts/test_drafter.py [-v]

The two commands differ in the engine's own switch alone, the list check refuses a row that cannot run, a run whose log does not
show what its row asks for counts nowhere, and no table, order or rank takes one kind of row for the other. No device, no network.
"""
import contextlib
import csv
import datetime
import difflib
import hashlib
import http.client
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, *p) for p in (("scripts",), ("android", "bench"), ("android", "ddp"), ("scripts", "history_page"))]
from bench_common import ADAPTIVE_WORDS, HELPER_QUESTIONS, JAPANESE_TASK, TEXT_KINDS, drafter_of, plain_arm, share_of_rows  # noqa: E402
from gen_task_prompts import PROMPTS  # noqa: E402
import build_summary  # noqa: E402
import dashboard_job  # noqa: E402
import drafters  # noqa: E402
import helper_search  # noqa: E402
import model_files  # noqa: E402
import longctx_ab_report  # noqa: E402
import news  # noqa: E402
import page  # noqa: E402
import parsers  # noqa: E402
import prefetch_models  # noqa: E402
import records  # noqa: E402
import render_dashboard  # noqa: E402
import render_leaderboard as judge  # noqa: E402
import run_campaign  # noqa: E402
import run_cell  # noqa: E402
import run_flags  # noqa: E402
import session_check  # noqa: E402
import stored_reply  # noqa: E402
import standings  # noqa: E402
import test_history_page  # noqa: E402
import model_list  # noqa: E402
import validate_cells  # noqa: E402

TEXT = "long-context-1024-gen256"
LITERT = "litert-lm litert-community/gemma-4-E2B-it-litert-lm"
LITERT_ROW = f"android {LITERT} short-chat backend=gpu file=gemma-4-E2B-it.litertlm runs=1 drafter="
HELPER = "mtp-gemma-4-E2B-it.gguf"
LLAMA_ROW = (f"android llama.cpp unsloth/gemma-4-E2B-it-GGUF long-context-1024-gen256 file=gemma-4-E2B-it-Q4_K_M.gguf runs=1 "
             f"context-tokens=2048 drafter-file={HELPER} drafter=")
MAC_ROW = f"mac {LITERT} short-chat runs=2 drafter="
MLX_TARGET, MLX_HELPER = "mlx-community/Qwen3.5-4B-4bit", "mlx-community/Qwen3.5-4B-MTP-4bit"
MLX_ROW = f"mac mlx-swift {MLX_TARGET} short-chat runs=2 drafter-file={MLX_HELPER} drafter="

IOS_LITE = f"ios {LITERT} short-chat file=gemma-4-E2B-it.litertlm runs=3 drafter="
IOS_MLX = f"ios mlx-swift mlx-community/Qwen3.5-4B-MLX-4bit short-chat runs=3 drafter-file={MLX_HELPER} drafter="

# LiteRT-LM v0.21.0 runtime/engine/io_types.cc, PrintSummaryLine and the numbers of its own test (io_types_test.cc)
BLOCK = """\
BenchmarkInfo:
  Init Phases (1):
--------------------------------------------------
  Speculative Decoding (MTP):
    Rounds:            {rounds} (96.0% of decode steps)
    Acceptance rate:   {pct}% ({accepted} of {guessed} drafted tokens)
    Tokens per round:  {per_round} (64 emitted)
    Time per round:    41.00 ms (draft 9.00 ms, verify 32.00 ms)
    Plain decodes:     1 (incl. re-priming), 21.00 ms/step
--------------------------------------------------
"""
# llama-cli b13642 -lv 4 on Linux, with the helper model and without one
LLAMA_ON = ("1.21.741.356 I slot print_timing: id  0 | task 0 | draft acceptance = 0.58333 (   28 accepted /    48 generated), "
            "mean len =  2.87\n")
LLAMA_OFF = "0.26.137.043 I spec common_specu: no implementations specified for speculative decoding\n"


def write(folder, *rows, name="x.cells"):
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(rows) + "\n")
    return path


def differ(one, other):
    """The words that two commands do not share."""
    a, b = one.split(), other.split()
    return [(a[i:j], b[k:m]) for what, i, j, k, m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if what != "equal"]


class Fixture(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = scratch.name


class Commands(Fixture):
    def iphone(self, *rows, app="--litert-drafter --mlx-drafter --mlx-drafter-model", plan=""):
        path = write(self.dir, *rows)
        program = write(self.dir, app, name="app")
        done = subprocess.run(["bash", "scripts/bench_matrix_iphone.sh", "run", path], cwd=ROOT, capture_output=True,
                              text=True, timeout=120, env=dict(os.environ, DRY_RUN="1", TMPDIR=self.dir, CAMPAIGN="fixture",
                              BENCH_UDID="fixture", IPHONE_APP_BIN=program, CATALOG_JSON="", DRY_RUN_PLAN=plan))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = Path(done.stdout.splitlines()[0].split(": ", 1)[1])
        launches = [line.split(" -- ", 1)[1] for line in done.stdout.splitlines() if line.startswith("DRY-RUN xcrun ") and "--runtime " in line]
        return out, launches, re.findall(r"DRY-RUN record runtime: (.*)", done.stdout)

    def test_iphone_launches(self):
        for row, other in ((IOS_LITE, "on"), (IOS_LITE, "adaptive"), (IOS_MLX, "on")):
            rt, mid = row.split()[1:3]
            plain = f"--yardstick-autorun --runtime {rt} --model-id {mid} --task short-chat --runs 3"
            modes = ["off", other, other, "off"]
            out, launches, arms = self.iphone(*(row + m + " turns=chat" for m in modes[:2]), f"ios {rt} {mid} short-chat runs=3")
            flags = "--litert-drafter {}" if rt == "litert-lm" else "--mlx-drafter {} --mlx-drafter-model " + MLX_HELPER
            self.assertEqual(launches, [plain + " " + flags.format(m) for m in modes] + [plain])
            self.assertEqual(arms, [rt + "-drafter-" + m for m in modes] + [rt])
            stem = f"console_{rt}_{mid}_short-chat".replace("/", "_").replace(".", "_")
            self.assertCountEqual([p.name for p in out.glob("console_*")],
                                  [stem + suffix + ".txt" for suffix in ("", "_drafter-off", "_drafter-" + other)])

    def test_iphone_gate_in_turns(self):
        plan = write(self.dir, f"{LITERT} short-chat\t60\tHOT serious", name="plan.tsv")
        out, launches, _ = self.iphone(IOS_LITE + "off turns=pair", IOS_LITE + "on turns=pair", plan=plan)
        self.assertEqual(len(launches), 4)
        notes = (out / "session_provenance.txt").read_text()
        self.assertEqual(re.findall(r"no gate retry .* drafter=(\w+) verdict=HOT", notes), ["off", "on", "on", "off"])

    def test_iphone_failure_names_its_half(self):
        out, _, _ = self.iphone(IOS_LITE + "off", IOS_LITE + "on")
        next(out.glob("*_drafter-on.txt")).write_text("YARDSTICK_FATAL load failed\n")
        dev = {"platform": "iphone", "identifier": "iPhone17,1"}
        with unittest.mock.patch.object(dashboard_job, "sitting_rows", return_value=[]):
            failed = dashboard_job.failed_cells(str(out), str(Path(self.dir, "x.cells")), dev)
        self.assertEqual(failed, [(f"{LITERT} short-chat drafter=off", "the app printed no error"),
                                  (f"{LITERT} short-chat drafter=on", "load failed")])

    def test_iphone_old_app(self):
        import not_run
        for row, option in ((IOS_LITE, "litert-drafter"), (IOS_MLX, "mlx-drafter")):
            rt, mid = row.split()[1:3]
            out, launches, arms = self.iphone(row + "off", row + "on", app="--native-prompt --litert-sampler")
            self.assertEqual((launches, arms), ([], []))
            skipped = not_run.skip_lines((out / "SKIPPED.txt").read_text().splitlines())
            with unittest.mock.patch.object(dashboard_job, "sitting_rows", return_value=[]):
                left = dashboard_job.rows_not_run(str(out), str(Path(self.dir, "x.cells")), "iphone", "fixture")
            self.assertEqual([(r["cell"], r["why"]) for r in left],
                             [(f"{rt} {mid} short-chat drafter={mode}", not_run.TOO_OLD) for mode in ("off", "on")])
            for mode in ("on", "off"):
                (why, said), = skipped[rt + "-drafter-" + mode, mid, "short-chat", None, None]
                self.assertEqual(why, not_run.TOO_OLD)
                self.assertIn("update BenchmarkApp", said)
                self.assertIn("--" + option, said)

    def android(self, *rows):
        """The commands of a list by run_campaign.py --dry-run, and of each row by the run_cell.py call it makes."""
        path = write(self.dir, *rows)
        env = {**os.environ, "ROUNDS": "1"}
        done = subprocess.run([sys.executable, os.path.join(ROOT, "android/bench/run_campaign.py"), path, "--dry-run"],
                              env=env, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        planned = {line["cell"].split()[0]: line for line in map(json.loads, done.stdout.splitlines())}
        for cell in run_campaign.parse_cells(path)[1]:
            with unittest.mock.patch.object(run_campaign.subprocess, "call", return_value=0) as call, contextlib.redirect_stdout(io.StringIO()):
                run_campaign.run_cell_once(cell, self.dir, 1, 1, 1)
            alone = subprocess.run([*call.call_args.args[0], "--dry-run"], env={**env, "BENCH_ANDROID_SERIAL": "none"}, capture_output=True, text=True)
            self.assertEqual(alone.returncode, 0, alone.stderr)
            self.assertIn(planned[run_campaign.arm_of(cell)]["command"].split(" && ", 1)[1], json.loads(alone.stdout.splitlines()[-1])["command"])
        return planned

    def test_android_litert_lm(self):
        off, on = self.android(LITERT_ROW + "off", LITERT_ROW + "on").values()
        self.assertEqual(differ(off["command"], on["command"]), [(["--speculative_decoding=off"], ["--speculative_decoding=on"])])
        for row in (off, on):       # the likeliest token in both, said in the command
            self.assertEqual((row["command"].split().count("--sampler_top_k=1"), row["sampler"]), (1, "greedy"))

    def test_android_llama_cpp(self):
        off, on = self.android(LLAMA_ROW + "off", LLAMA_ROW + "on").values()
        helper = f"{run_cell.DEV_DIR}/models/unsloth_gemma-4-E2B-it-GGUF_{HELPER}"
        without, extra = [sum(side, []) for side in zip(*differ(off["command"], on["command"]))]
        self.assertEqual((without, sorted(extra)), (["none"], sorted(["-md", helper, "draft-mtp"])))
        for row in (off, on):       # its line on the helper model comes at verbosity 4
            self.assertIn(" -lv 4 ", row["command"])

    def test_the_mac(self):
        with open(os.path.join(self.dir, "yardstick"), "w") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(fh.name, 0o755)
        path = write(self.dir, MAC_ROW + "off", MAC_ROW + "on")
        done = subprocess.run(["bash", os.path.join(ROOT, "scripts/bench_matrix_mac.sh"), "run", path, "--dry-run"], capture_output=True,
                              text=True, env={**os.environ, "YS_BIN": fh.name, "CAMPAIGN": "test-drafter"})
        off, on = [line.split() for line in done.stdout.splitlines() if line.startswith("DRY-RUN ")]
        out, names = off.index("--output") + 1, [os.path.basename(x[-1]) for x in (off, on)]
        self.assertEqual(differ(" ".join(off[:out]), " ".join(on[:out])), [(["off"], ["on"])])
        self.assertIn("--litert-drafter off", " ".join(off))
        cells = [{"runtime": "litert-lm", "model_id": LITERT.split()[1], "task": "short-chat", "opts": {"runs": "2", "drafter": half}} for half in ("off", "on")]
        self.assertEqual(names, [dashboard_job.mac_capture_name(c) for c in cells])
        self.assertEqual(len(set(names)), 2)

    def test_plain_capture_start(self):
        self.assertEqual(validate_cells.mac_capture_name("litert-lm", "m", "short-chat", {"start": "2"}),
                         "litert-lm_m_short-chat_start2.jsonl")

    def test_the_mac_rung_recognises_the_programs_metal_build(self):
        row = MAC_ROW + "on"
        cells = dashboard_job.mac_rung_cells(write(self.dir, row))
        cell, = cells.values()
        name = dashboard_job.mac_capture_name(cell).replace(".jsonl", "_v0_21_0-metal.jsonl")
        run = dict(runtime="litert-lm-metal-drafter-on", model_id=cell["model_id"], task=cell["task"], device="test",
                   campaign="night", source=name, engine_version="v0.21.0", engine_artifact="gpu_accelerator=metal")
        with unittest.mock.patch.object(dashboard_job, "load_rows", return_value=[run]):
            self.assertEqual(dashboard_job.mac_rung_records("night", cells, "test"), set(cells))
            run["engine_artifact"] = ""
            self.assertFalse(dashboard_job.mac_rung_records("night", cells, "test"))

    def test_beside_captures_of_both_halves(self):
        for half in ("off", "on"):
            opts = {"drafter": half, "backend": "cpu"}
            cell = {"runtime": "litert-lm", "model_id": "org/model", "task": "short-chat", "opts": opts}
            record = {"runtime": render_dashboard.arm_of("mac", cell["runtime"], opts), "device": {"systemName": "macOS"},
                      "model": {"id": cell["model_id"]}, "task": cell["task"]}
            self.assertFalse(session_check.is_pair_capture(dashboard_job.mac_capture_name(cell), record))
            opts["beside"] = "v0.22.0"
            with self.subTest(half=half):
                self.assertTrue(session_check.is_pair_capture(dashboard_job.mac_capture_name(cell), record))

    def test_the_files_of_an_mlx_pair_are_fetched_ahead(self):
        path = write(self.dir, MLX_ROW + "off", MLX_ROW + "on")
        rows = prefetch_models.resolve_rows(Path(path), "mac", {("mlx-swift", MLX_TARGET): {"hfRepoId": MLX_TARGET}})
        self.assertEqual({row.target.repo for row in rows}, {MLX_TARGET, MLX_HELPER})
        self.assertEqual(dashboard_job.cells_repos([path]), {MLX_TARGET, MLX_HELPER})

    def test_retry_needs_each_missing_feature(self):
        nr = dashboard_job.not_run
        skips = []
        program = unittest.mock.Mock(path=Path(self.dir, "yardstick"))
        session = dict(platform="mac", not_run=skips)
        with unittest.mock.patch.object(dashboard_job.mac_program, "find", return_value=program):
            for reason, marker in (("program-too-old", JAPANESE_TASK), ("program-without-mlx-drafter", "--mlx-drafter-model")):
                line = f"SKIPPED mlx-swift m short-chat drafter=on reason={reason} (update yardstick)"
                entries, = nr.skip_lines([line]).values()
                with self.subTest(reason=reason):
                    self.assertEqual(entries[0][0], nr.TOO_OLD)
                skips.append(nr.entry("mac " + reason, "cell", nr.TOO_OLD, entries[0][1]))
                program.path.write_text("--native-prompt")
                with self.subTest(marker=marker):
                    self.assertFalse(dashboard_job.program_came(session))
                program.path.write_text(marker)
                self.assertEqual(dashboard_job.program_came(session), len(skips) == 1)
            program.path.write_text(JAPANESE_TASK + " --mlx-drafter-model")
            self.assertTrue(dashboard_job.program_came(session))

    def test_an_old_mac_program_refuses_mlx_pairs(self):
        path = write(self.dir, MLX_ROW + "off", MLX_ROW + "on")
        program = write(self.dir, "#!/bin/sh", "exit 0", name="yardstick")
        os.chmod(program, 0o755)
        done = subprocess.run(["bash", os.path.join(ROOT, "scripts/bench_matrix_mac.sh"), "run", path, "--dry-run"],
                              env={**os.environ, "YS_BIN": program, "CAMPAIGN": "test-mlx-drafter"},
                              capture_output=True, text=True, check=True)
        self.assertEqual(done.stderr.count("update yardstick to a build supporting --mlx-drafter"), 2)
        self.assertNotIn("--model-id", done.stdout)

    def test_old_mac_program_skips_the_new_task_and_adaptive(self):
        task = "short-chat-code-gen256"
        program = write(self.dir, "#!/bin/sh", "# --litert-drafter", "exit 0", name="yardstick")
        os.chmod(program, 0o755)
        new_row = MAC_ROW.replace(" short-chat ", f" {task} ")
        path = write(self.dir, new_row + "off", new_row + "on", MAC_ROW + "off", MAC_ROW + "adaptive")
        command = ["bash", os.path.join(ROOT, "scripts/bench_matrix_mac.sh"), "run", path, "--dry-run"]
        env = {**os.environ, "YS_BIN": program, "CAMPAIGN": "test-adaptive"}
        old = subprocess.run(command, env=env, capture_output=True, text=True, check=True)
        skips = [line for line in old.stderr.splitlines() if line.startswith("SKIPPED ")]
        self.assertEqual(len(skips), 3)
        self.assertTrue(all("update yardstick" in line for line in skips))
        self.assertEqual(sum(task in line for line in skips), 2)
        self.assertIn(" drafter=adaptive ", skips[-1].partition(" reason=")[0] + " ")
        self.assertEqual(old.stdout.count("DRY-RUN "), 1)
        with open(program, "a", encoding="utf-8") as fh:
            fh.write(f"# {JAPANESE_TASK}\n")
        new = subprocess.run(command, env=env, capture_output=True, text=True, check=True)
        self.assertEqual(new.stdout.count("DRY-RUN "), 4)
        self.assertIn("--litert-drafter adaptive", new.stdout)

    def test_mac_skips_and_failures_name_the_half_and_build(self):
        runner = Path(ROOT, "scripts/bench_matrix_mac.sh")
        script = runner.read_text().rsplit('case "${1:-}" in', 1)[0]
        script += """
DRY_RUN=0 first=1 turn_group=""
litert_library(){ echo v0.21.0-metal; }
weight_cache_room(){ return 1; }
run_capture(){ return 1; }
post_capture_gate(){ flag_loop DEGENERATE; }
run_cell 1 'litert-lm m short-chat drafter=on'
BENCH_LITERT_CACHE_KEEP=1
run_cell 1 'litert-lm m short-chat drafter=off engine-build=v0.20.0-metal'
run_cell 1 'litert-lm m short-chat drafter=on'
PATH="$OUT:$PATH"
echo '#!/bin/sh' > "$OUT/python3"
echo 'exit 75' >> "$OUT/python3"
chmod +x "$OUT/python3"
run_cell 1 'llama.cpp m short-chat drafter=off'
echo '#!/bin/sh' > "$OUT/python3"
run_capture(){ return 75; }
run_cell 1 'llama.cpp m short-chat drafter=on'
"""
        subprocess.run(["bash", "-c", script, str(runner)], check=True, capture_output=True,
                       env=dict(os.environ, BENCH_OUT_DIR=self.dir, BASE_COOLDOWN="0", BENCH_LITERT_CACHE_KEEP="0"))
        for file, halves in (("SKIPPED", ["on", "off", "off", "on"]), ("FAILURES", ["on"]), ("FLAGGED", ["on"])):
            lines = Path(self.dir, file + ".txt").read_text().splitlines()
            self.assertEqual(len(lines), len(halves))
            for line, half in zip(lines, halves):
                with self.subTest(line=line):
                    self.assertEqual(line.count("drafter=" + half), 1)
                    if "litert-lm" in line:
                        self.assertEqual(line.count("engine-build=" + ("v0.20.0" if half == "off" else "v0.21.0") + "-metal"), 1)

    def test_android_adaptive_uses_the_fixed_budget_and_the_engines_switch(self):
        row = LITERT_ROW.replace("short-chat", "short-chat-from-text-gen256")
        off, adaptive = self.android(row + "off", row + "adaptive").values()
        self.assertIn("--max_output_tokens=256", adaptive["command"])
        self.assertEqual(differ(off["command"], adaptive["command"]),
                         [(["--speculative_decoding=off"], ["--speculative_decoding=adaptive"])])
        self.assertEqual(run_cell.guessing_conditions(adaptive["command"]), {"speculativeDecoding": True})

    def test_a_row_without_the_word_is_as_before(self):
        plain = run_cell.engine_command("litert-lm", "gpu", "/m", "short-chat", "/p", 128, None, None)
        self.assertNotIn("--sampler_top_k", plain[0])
        self.assertTrue(plain[0].endswith(" --speculative_decoding=off"))
        self.assertEqual(run_cell.arm_name("litert-lm", "gpu"), "litert-lm-gpu")

    def test_a_task_or_a_build_that_cannot_is_refused(self):
        for runtime, task, build in (("litert-lm", "native-benchmark-1024x256", None), ("llama.cpp", "native-benchmark-1024x256", None),
                                     ("litert-lm", "short-chat", "v0.18.1"), ("litert-lm", "short-chat", "own-build")):
            with self.subTest(runtime=runtime, task=task, build=build), self.assertRaises(SystemExit):
                run_cell.engine_command(runtime, "gpu" if runtime == "litert-lm" else None, "/m", task, "/p", 128, None, 2048, engine_build=build,
                                        engine_dir=build and f"/e/{build}", drafter="on")

    def test_the_helper_file_is_one_of_the_rows_files_on_the_phone(self):
        path = write(self.dir, LLAMA_ROW + "off", LLAMA_ROW + "on")
        name = f"unsloth_gemma-4-E2B-it-GGUF_{HELPER}"
        self.assertIn(name, dashboard_job.android_names(path)[0])
        self.assertIn(f"{run_cell.DEV_DIR}/models/{name}", [copy.path for copy in dashboard_job.part_copies(path)])
        self.assertNotIn(name, " ".join(copy.path for copy in dashboard_job.part_copies(write(self.dir, LLAMA_ROW + "off"))))
        self.assertIn(HELPER, dashboard_job.cells_files_wanted([path])["unsloth/gemma-4-E2B-it-GGUF"])


class Questions(unittest.TestCase):
    def test_the_files_and_swift_use_the_same_text_and_budget(self):
        swift = (Path(ROOT) / "ios/BenchmarkApp/Sources/Benchmark/Tasks/ShortChatTask.swift").read_text(encoding="utf-8")
        texts = dict(re.findall(r'id: "(short-chat-[^"]+)".*?prompt: """\n(.*?)\n +"""', swift, re.S))
        self.assertEqual(set(texts), TEXT_KINDS.keys())
        self.assertIn("maxTokens: 256", swift)
        files = Path(ROOT) / "prompts/text"
        budgets = dict(line.split("\t") for line in (files / "budgets.tsv").read_text().splitlines())
        for task, literal in texts.items():
            text, budget = PROMPTS[task]
            self.assertEqual((textwrap.dedent(literal), budget), (text, 256), task)
            self.assertEqual((files / f"{task}.txt").read_bytes(), text.encode("utf-8"), task)
            self.assertEqual(budgets[task], "256")

    def test_the_reply_check_does_not_ask_for_the_old_topic(self):
        reply = "The train moved for 249 minutes after taking away the two stops."
        record = {"task": "short-chat-sums-gen256", "decodedText": reply, "metrics": {"promptTokenCount": 400}}
        self.assertEqual(stored_reply.flags("", record), [])
        self.assertEqual(stored_reply.flags("", {**record, "task": "short-chat"}), [stored_reply.OFF_TASK])
        self.assertIn(stored_reply.NO_PROMPT, stored_reply.flags("", {**record, "metrics": {"promptTokenCount": 20}}))

    def test_android_sends_the_japanese_question_as_utf8(self):
        text, budget = PROMPTS[JAPANESE_TASK]
        with unittest.mock.patch.object(run_cell, "adb", return_value="MISSING") as adb:
            device_path, found_budget = run_cell.push_prompt(JAPANESE_TASK, "phone")
        pushed = [args for args, serial in (call.args for call in adb.call_args_list) if args[0] == "push"]
        (action, local, remote), = pushed
        self.assertEqual((action, remote, found_budget), ("push", device_path, budget))
        self.assertEqual(Path(local).read_bytes(), text.encode("utf-8"))
        local, _ = run_cell.two_pass_files(JAPANESE_TASK, "fixture/model")["request"]
        headers, body = Path(local).read_bytes().split(b"\r\n\r\n", 1)
        self.assertIn(f"Content-Length: {len(body)}".encode("utf-8"), headers)
        self.assertIn(text.encode("utf-8"), body)

    def test_the_japanese_question_checks_language_length_and_repetition(self):
        japanese = "オンデバイスAIは、写真や文字をスマートフォンの中で処理します。クラウドに送らないので、電波の届かない場所でも使えます。例えば、撮った写真を人ごとに分けたり、次に打つ言葉を先に出したりします。"
        chinese = "端侧人工智能在手机上处理资料，所以无需把照片上传到云端。比如相册可以自己找出合照，键盘也能猜出接下来要输入的词。"
        english = "On-device artificial intelligence can process a photograph directly on your phone without sending private information to a server across the internet."
        loop = "スマートフォンの中のAIは便利です。" * 12
        thoughts = "We need to write in Japanese, in plain language. Four paragraphs, and at least five sentences in each of them.</think>"
        wrong = (["reply-wrong-language"],) * 3
        cases = ((japanese, [], [], []),
                 (thoughts + japanese, [], [], []),
                 (japanese + "</think>" + english, *wrong),
                 (english, *wrong),
                 (chinese, *wrong),
                 (loop, ["text-repetition-loop"], [stored_reply.REPEATS], ["reply-loop"]),
                 ("こんにちは。", ["text-empty-or-degenerate"], [stored_reply.BROKEN], ["reply-empty"]))
        for text, screen, stored, session in cases:
            with self.subTest(text=text):
                record = {"task": JAPANESE_TASK, "decodedText": text, "metrics": {"promptTokenCount": 150}}
                self.assertEqual(parsers.text_integrity(text, japanese=True)["flags"], screen)
                self.assertEqual(stored_reply.flags("", record), stored)
                self.assertEqual(session_check.reply_rules(text, check_topic=False, japanese=True), session)


INSIDE = "unsloth/Qwen3.5-2B-MTP-GGUF/Qwen3.5-2B-Q4_0"
ORNITH = "ornith-ai/Ornith-1.5-9B-GGUF/Ornith-1.5-9B-Q8_0"


class GeneratedRows(Fixture):
    def rows(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            drafters.main(["rows", *args])
        self.text = output.getvalue()
        return [validate_cells.parse_line(line) for line in self.text.splitlines() if line.startswith("mac ")]

    def test_qwen_list_passes_the_check(self):
        path = Path(self.dir, "pair.cells")
        self.assertEqual(self.rows("qwen3.5-4b", "--out", str(path)), [])
        self.assertEqual(validate_cells.validate_file(path)[0], [])
        self.rows("qwen3.5-4b")
        self.assertEqual(path.read_text(), self.text)
        self.assertIn("# litert-lm omitted: other tool only", self.text)

    def test_each_program_runs_both_halves_of_each_question(self):
        rows = self.rows("qwen3.5-4b")
        self.assertCountEqual([(rt, task, opts["drafter"]) for _, rt, _, task, opts in rows],
                              [(rt, task, half) for rt in ("mlx-swift", "mlx-vlm", "llama.cpp")
                               for task in HELPER_QUESTIONS for half in ("off", "on")])

    def test_lightest_registered_files_and_options(self):
        mlx = "mlx-community/Qwen3.5-4B-MLX-4bit"      # mlboydaisuke/Qwen3.5-4B-MLX-w4h8 is lighter and was made for this benchmark
        revision = next(f["revision"] for f in drafters.tracked_models()["qwen3.5-4b"]["files"] if f["repo"] == mlx)
        for _, rt, target, task, opts in self.rows("qwen3.5-4b"):
            self.assertEqual(opts["runs"], "4")
            self.assertEqual(opts.get("context-tokens"), None if rt == "mlx-vlm" else "2048")
            self.assertEqual(opts.get("context-was"), "672" if rt == "mlx-swift" and task == "short-chat" else None)
            if rt == "llama.cpp":
                self.assertEqual(target, "unsloth/Qwen3.5-4B-MTP-GGUF/Qwen3.5-4B-Q4_0")
                self.assertEqual(drafters.mac_gguf(target, inside=True)["bytes"], 2669209920)
                self.assertNotIn("drafter-file", opts)
            else:
                self.assertEqual((target, opts["drafter-file"]), (mlx, MLX_HELPER))
                self.assertEqual(opts.get("revision"), revision if rt == "mlx-vlm" else None)

    def test_programs_and_halves_take_turns(self):
        first = self.rows("qwen3.5-4b")[::6]
        self.assertEqual([task for _, _, _, task, _ in first], list(HELPER_QUESTIONS))
        self.assertEqual([rt for _, rt, _, _, _ in first], ["mlx-swift", "mlx-vlm", "llama.cpp"] * 2)
        self.assertEqual([opts["drafter"] for *_, opts in first], ["on", "off"] * 3)

    def test_plain_granite_runs_each_program_once(self):
        rows = self.rows("granite-4.2-3b", "--plain")
        self.assertCountEqual([(rt, task) for _, rt, _, task, _ in rows],
                              [(rt, task) for rt in ("litert-lm", "mlx-swift", "llama.cpp") for task in HELPER_QUESTIONS])
        self.assertNotIn("drafter=", self.text)
        self.assertNotIn("drafter-file=", self.text)
        path = write(self.dir, self.text)
        self.assertEqual(validate_cells.validate_file(path)[0], [])
        self.assertTrue(validate_cells.validate_file(write(self.dir, *self.text.splitlines()[:-1]))[0])

    def test_unknown_model_and_model_without_a_helper(self):
        for mid, why in (("no-such-model", "Unknown model"), ("granite-4.2-3b", "no registered helper")):
            done = subprocess.run([sys.executable, drafters.__file__, "rows", mid], capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stdout, len(done.stderr.splitlines())), (1, "", 1))
            self.assertIn(why, done.stderr)
            self.assertIn(mid, done.stderr)

    def test_all_models_need_a_helper_even_with_plain(self):
        self.rows("--plain")
        self.assertIn("# qwen3.5-2b\n", self.text)
        self.assertNotIn("# granite-4.2-3b\n", self.text)

    def test_a_published_helper_that_is_not_registered_is_named_so(self):
        self.rows("qwen3.5-2b")
        self.assertRegex(self.text, r"# mlx-swift omitted: published \(\S+\), not registered in models/drafters.json\n")

    def test_gguf_pair_uses_the_closest_helper_on_both_rows(self):
        table = drafters.load_table()
        repo, key = "ggml-org/gemma-4-E2B-it-GGUF", "mtp-gemma-4-E2B-it-Q4_0.gguf"
        entry = table["llama.cpp"][repo][key]
        table["llama.cpp"] = {repo: {key.replace("Q4", "Q8"): entry, key: entry}}
        with unittest.mock.patch.object(drafters, "load_table", return_value=table):
            rows = self.rows("gemma-4-e2b-it")
        self.assertEqual([opts["drafter-file"] for _, rt, _, _, opts in rows if rt == "llama.cpp"],
                         [key] * (2 * len(HELPER_QUESTIONS)))

    def test_a_tie_keeps_the_first_file(self):
        files = [f for f in drafters.tracked_models()["qwen3.5-4b"]["files"]
                 if f["repo"] in (MLX_TARGET, "mlx-community/Qwen3.5-4B-MLX-4bit")]
        self.assertEqual(files[0]["bytes"], files[1]["bytes"])
        for order in (files, files[::-1]):
            self.assertIs(drafters.row_target("mlx-swift", order, drafters.load_table(), None, False)[0], order[0])

    def test_the_fastest_listed_file_comes_first_and_under_four_bits_last(self):
        files = [dict(repo="a/A", file=name, bytes=size) for name, size in (("A-UD-Q2_K_XL.gguf", 1), ("A-Q4_0.gguf", 2), ("A-Q4_K_M.gguf", 3))]
        table = {"llama.cpp": {"a/A": {f["file"]: {"where": "inside"} for f in files}}}
        for fastest, name in ((None, "A-Q4_0.gguf"), ("a/A/A-Q4_K_M.gguf", "A-Q4_K_M.gguf"), ("b/B/B-Q4_0.gguf", "A-Q4_0.gguf")):
            self.assertEqual(drafters.row_target("llama.cpp", files, table, None, False, fastest)[0]["file"], name)
        self.assertEqual(drafters.row_target("llama.cpp", files[:1], table, None, False)[0]["file"], "A-UD-Q2_K_XL.gguf")

    def test_a_file_that_others_published_comes_before_one_made_here(self):
        ours = dict(repo="mlboydaisuke/edge-llm-bench-files", file="A/A-Q4_0-pure.gguf", bytes=1)
        theirs = [dict(repo="b/B", file="B-Q4_0.gguf", bytes=3), dict(repo="a/A", file="A-Q4_0.gguf", bytes=2)]
        table = {"llama.cpp": {f["repo"]: {f["file"]: {"where": "inside"}} for f in [ours, *theirs]}}
        for files, fastest, wanted in (([ours, *theirs], None, theirs[1]), ([ours], None, ours),
                                       ([ours, *theirs], "mlboydaisuke/edge-llm-bench-files/A/A-Q4_0-pure.gguf", ours)):
            self.assertIs(drafters.row_target("llama.cpp", files, table, None, False, fastest)[0], wanted)

    def test_two_mlx_helpers_need_a_choice(self):
        table = drafters.load_table()
        entries = table["mlx-swift"]["mlx-community/Qwen3.5-4B-MLX-4bit"]
        entries["other/helper"] = entries[MLX_HELPER]
        with unittest.mock.patch.object(drafters, "load_table", return_value=table):
            with self.assertRaisesRegex(SystemExit, "--helper OWNER/NAME"):
                self.rows("qwen3.5-4b")
            rows = self.rows("qwen3.5-4b", "--helper", "other/helper")
            self.assertEqual({opts["drafter-file"] for _, rt, _, _, opts in rows if rt == "mlx-swift"}, {"other/helper"})

    def test_first_chooses_an_mlx_helper_unless_named(self):
        table = drafters.load_table()
        repo = "mlx-community/Qwen3.5-4B-MLX-4bit"
        for program in ("mlx-vlm", "mlx-swift"):
            entries = table[program][repo]
            entries["other/helper"] = dict(entries[MLX_HELPER], first="https://example.org/model")
        with unittest.mock.patch.object(drafters, "load_table", return_value=table):
            for args, wanted in (((), "other/helper"), (("qwen3.5-4b", "--helper", MLX_HELPER), MLX_HELPER)):
                rows = self.rows(*args)
                self.assertEqual({(rt, opts["drafter-file"]) for _, rt, mid, _, opts in rows if mid == repo},
                                 {("mlx-vlm", wanted), ("mlx-swift", wanted)})

    def test_the_bits_of_a_model_file_with_its_helper_inside(self):
        bits = Path(self.dir) / "file-bits.json"
        bits.write_text(json.dumps({"a" * 64: {"read_from": "org/known/m.gguf"}}))
        inside = {name: dict(where="inside", revision="b" * 40, sha256=sha * 64) for name, sha in (("m.gguf", "a"), ("n.gguf", "c"))}
        table = {"llama.cpp": {"org/m": inside, "org/other": {"h.gguf": dict(where="beside", revision="b" * 40, sha256="d" * 64)}}}
        here = {"format": "gguf", "bpw": 4.5, "tied_head": True, "groups": {"body": {"weights": 9, "bpw": 4.5, "width": "4", "widths": {"4": 1.0}}}}
        read = {**here, "files": {"n.gguf": {"size": 9, "sha256": "c" * 64}}}
        for other in (here, {**here, "files": {"n.gguf": {"size": 9, "sha256": "e" * 64}}}, {**here, "files": {**read["files"], "o.gguf": {"size": 9, "sha256": "e" * 64}}}):
            with unittest.mock.patch.object(model_files, "BITS_FILE", bits), \
                    unittest.mock.patch.object(drafters.model_bits, "read_model", return_value=other), self.assertRaisesRegex(ValueError, "not the registered file"):
                drafters.read_bits(table)
        self.assertEqual(list(json.loads(bits.read_text())), ["a" * 64])
        with unittest.mock.patch.object(model_files, "BITS_FILE", bits), \
                unittest.mock.patch.object(drafters.model_bits, "read_model", return_value=read) as asked:
            self.assertEqual([ref for ref, _ in drafters.without_bits(table)], ["org/m/n.gguf"])
            drafters.read_bits(table)
            asked.assert_called_once_with("org/m/n.gguf", "b" * 40)
            self.assertEqual(drafters.without_bits(table), [])
        self.assertEqual(json.loads(bits.read_text())["c" * 64]["read_from"], "org/m/n.gguf")
        self.assertEqual(drafters.without_bits(drafters.load_table(drafters.TABLE)), [])

    def test_add_and_check_first_per_mlx_program(self):
        table = Path(self.dir, "drafters.json")
        table.write_text(json.dumps(drafters.load_table()))
        url = "https://example.org/model"
        entry = drafters.load_table()["mlx-swift"][MLX_TARGET][MLX_HELPER]
        with unittest.mock.patch.object(drafters, "TABLE", table), contextlib.redirect_stdout(io.StringIO()), \
                unittest.mock.patch.object(drafters, "mlx_entry", side_effect=lambda *args: dict(entry)):
            for program in ("mlx-vlm", "mlx-swift"):
                drafters.main(["add", program, MLX_TARGET, MLX_HELPER, "--first", url])
                self.assertEqual(drafters.load_table(table)[program][MLX_TARGET][MLX_HELPER]["first"], url)
            drafters.main(["check"])
            data = drafters.load_table(table)
            for address, why in ((url, "two helpers"), ("http://example.org", "https"), ("https://", "https")):
                data["mlx-vlm"][MLX_TARGET]["other/helper"] = dict(where="beside", first=address)
                table.write_text(json.dumps(data))
                with self.assertRaisesRegex(SystemExit, why):
                    drafters.main(["check"])

    def test_mlx_revision_is_required(self):
        for entry in ({}, {"revision": "a" * 39}, {"revision": "x" * 40}, {"revision": 7}):
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, "revision"):
                drafters.check_revisions({"mlx-vlm": {"org/m": {"org/h": entry}}})

    def test_add_refuses_a_second_revision(self):
        table = Path(self.dir, "drafters.json")
        entry = dict(where="beside", revision="a" * 40)
        old = json.dumps({"mlx-swift": {MLX_TARGET: {MLX_HELPER: entry}}})
        table.write_text(old)
        with unittest.mock.patch.object(drafters, "TABLE", table), \
                unittest.mock.patch.object(drafters, "mlx_entry", return_value=dict(entry, revision="b" * 40)), \
                self.assertRaisesRegex(SystemExit, "two revisions"):
            drafters.main(["add", "mlx-vlm", MLX_TARGET, MLX_HELPER])
        self.assertEqual(table.read_text(), old)

    def test_check_refuses_two_revisions_of_one_mlx_helper(self):
        table = drafters.load_table()
        for program in ("mlx-swift", "mlx-vlm"):
            table[program][MLX_TARGET] = {"owner/helper": dict(where="beside", revision="a" * 40)}
        drafters.check_revisions(table)
        table["mlx-vlm"][MLX_TARGET]["owner/helper"]["revision"] = "b" * 40
        path = Path(self.dir, "drafters.json")
        path.write_text(json.dumps(table))
        with unittest.mock.patch.object(drafters, "TABLE", path), self.assertRaisesRegex(SystemExit, "two revisions: a+ .* and b+ "):
            drafters.main(["check"])

    def test_litert_mode_comes_from_the_file(self):
        table, repo, name = drafters.load_table(), LITERT.split()[1], "gemma-4-E2B-it.litertlm"
        table["litert-lm"] = {repo: {name: dict(table["litert-lm"][repo][name], mode="adaptive")}}
        with unittest.mock.patch.object(drafters, "load_table", return_value=table):
            rows = self.rows("gemma-4-e2b-it")
        self.assertCountEqual([opts["drafter"] for _, rt, _, _, opts in rows if rt == "litert-lm"],
                              ["off", "adaptive"] * len(HELPER_QUESTIONS))

    def test_add_litert_mode(self):
        table = write(self.dir, "{}", name="drafters.json")
        repo, name = LITERT.split()[1], "gemma-4-E2B-it.litertlm"
        files = {name: dict(size=100, sha256="b" * 64)}
        with unittest.mock.patch.object(drafters, "TABLE", table), \
                unittest.mock.patch.object(drafters.model_bits, "hub_files", return_value=("a" * 40, files)), \
                unittest.mock.patch.object(drafters, "where", return_value="inside"):
            drafters.main(["add", "litert-lm", repo, name, "--mode", "adaptive"])
        self.assertEqual(drafters.load_table(table)["litert-lm"][repo][name]["mode"], "adaptive")

    def test_only_litert_has_a_mode(self):
        with contextlib.redirect_stderr(io.StringIO()) as error, self.assertRaises(SystemExit):
            drafters.main(["add", "llama.cpp", "owner/model", HELPER, "--mode", "adaptive"])
        self.assertIn("--mode is for LiteRT-LM only", error.getvalue())

    def test_rejected_list_leaves_no_output(self):
        path = Path(self.dir, "pair.cells")
        for options in ([], ["--out", str(path)]):
            with contextlib.redirect_stdout(io.StringIO()) as output, self.assertRaisesRegex(SystemExit, "duplicate cell"):
                drafters.main(["rows", "qwen3.5-4b", "qwen3.5-4b", *options])
            self.assertEqual(output.getvalue(), "")
            self.assertFalse(path.exists())


class ListCheck(Fixture):
    def errors(self, *rows):
        return validate_cells.validate_file(write(self.dir, *rows))[0]

    def test_a_task_without_a_prompt_file_has_no_server_or_python_pair(self):
        mid = "ggml-org/gemma-4-E2B-it-GGUF/gemma-4-E2B-it-Q4_0"
        opts = {"drafter": "on", "drafter-file": "mtp-gemma-4-E2B-it-Q4_0.gguf"}
        for task, refused in (("short-chat", False), ("long-context-512", True)):
            why = validate_cells.drafter_error("mac", "llama.cpp", mid, task, opts)
            self.assertEqual("budgets.tsv" in why, refused, why)

    def test_a_budget_does_not_supply_the_question(self):
        with unittest.mock.patch.object(validate_cells, "ROOT", self.dir):
            for program in ("llama.cpp", "mlx-vlm"):
                with self.subTest(program=program):
                    why = validate_cells.drafter_error("mac", program, "org/model", "short-chat", {"drafter": "off"})
                    self.assertIn("prompts/text/short-chat.txt", why)

    def test_two_files_cannot_share_a_mac_capture(self):
        models = ["maker/repo/file.1", "maker/repo/file_1"]
        rows = [f"mac litert-lm {model} short-chat runs=2 drafter={half}" for model in models for half in ("off", "on")]
        path = write(self.dir, *rows)
        errors, _ = validate_cells.validate_file(path, mac_week=models)
        self.assertEqual(len(errors), 2, errors)
        for error, first in zip(errors, (1, 2)):
            for word in (*models, f"{path}:{first}", f"{path}:{first + 2}"):
                self.assertIn(word, error)
        path = write(self.dir, *rows[:2], *(r + " context-tokens=2048" for r in rows[2:]))
        self.assertEqual(validate_cells.validate_file(path, mac_week=models)[0], [])

    def test_one_model_cannot_write_a_helper_capture_twice(self):
        rows = [MAC_ROW + mode + suffix for suffix in ("", " file=gemma-4-E2B-it.litertlm") for mode in ("off", "on")]
        self.assertEqual(sum("share the capture" in error for error in self.errors(*rows)), 2)

    def test_a_helper_half_is_never_an_anchor(self):
        for row in (MAC_ROW, LITERT_ROW, LLAMA_ROW, MLX_ROW):
            with self.subTest(row=row):
                self.assertIn("an anchor runs once", " ".join(self.errors(row + "off anchor=1", row + "on")))

    def test_a_pair_passes(self):
        for row in (LITERT_ROW, LLAMA_ROW, MAC_ROW, MLX_ROW):
            self.assertEqual(self.errors(row + "off", row + "on"), [])

    def test_mac_llama_list_and_prefetch_use_both_pins(self):
        pair = Path(ROOT, "matrices/mac-llama-helper.cells")
        off, on = pair.read_text().splitlines()
        self.assertEqual(self.errors(off, on), [])
        repo = "ggml-org/gemma-4-E2B-it-GGUF"
        model = drafters.mac_gguf(off.split()[2])
        helper = "mtp-" + model["file"]
        entry = drafters.load_table()["llama.cpp"][repo][helper]
        self.assertEqual([(row.target.repo, row.target.revision, row.target.primary) for row in prefetch_models.resolve_rows(pair, "mac", {})],
                         [(repo, model["revision"], model["file"]), (repo, entry["revision"], helper)] * 2)
        for row, why in ((off, "stands alone"), (on.replace(helper, "unknown.gguf"), "not a helper model"),
                         (on + " backend=cpu", "on the GPU"), (on + " beside=b14444", "pinned llama-server"),
                         (on.replace("short-chat-code-gen256", "native-benchmark-1024x256"), "needs a real text")):
            self.assertIn(why, " ".join(self.errors(row)))

    def test_mac_inside_pairs_prefetch_only_the_registered_file(self):
        for mid in (ORNITH, "unsloth/Qwen3.8-27B-GGUF/Qwen3.8-27B-Q4_0",
                    *(INSIDE.replace("2B", size) for size in ("2B", "4B", "9B"))):
            repo, name = mid.rsplit("/", 1)
            entry = drafters.load_table()["llama.cpp"][repo][name + ".gguf"]
            rows = [f"mac llama.cpp {mid} short-chat runs=4 context-tokens=2048 drafter={mode}" for mode in ("off", "on")]
            self.assertEqual(self.errors(*rows), [])
            plan = prefetch_models.resolve_rows(Path(write(self.dir, *rows)), "mac", {})
            self.assertEqual([(r.target.repo, r.target.primary, r.target.revision, r.estimate) for r in plan],
                             [(repo, name + ".gguf", entry["revision"], entry["bytes"])] * 2)
            if "MTP" in repo:
                file, = drafters.mac_pair(mid)
                self.assertEqual((file["thinking"], file["draftMax"], file["sha256"]), (False, 6, entry["sha256"]))
                self.assertEqual(drafters.tracked_id(mid, file["file"]), entry["model"])

    def test_mac_inside_lookup_is_exact_and_needs_no_size_for_a_listed_file(self):
        file = drafters.mac_gguf(ORNITH)
        repo, name = file["repo"], file["file"]
        entry = dict(where="inside", revision=file["revision"], sha256=file["sha256"])
        table = {"llama.cpp": {repo: {name: entry}}}
        self.assertEqual(drafters.mac_pair(ORNITH, table=table)[0]["bytes"], file["bytes"])
        table["llama.cpp"][repo] = {"other.gguf": entry, name: dict(entry, where="beside")}
        why = validate_cells.drafter_error("mac", "llama.cpp", ORNITH, "short-chat", dict(drafter="off"), drafter_table=table)
        self.assertIn(f"python3 scripts/drafters.py add llama.cpp {repo} {name}", why)

    def test_only_mac_pairs_can_use_an_unlisted_file_with_a_size_and_model(self):
        repo, stem = INSIDE.rsplit("/", 1)
        name = stem + ".gguf"
        table = drafters.load_table()
        entry = table["llama.cpp"][repo][name]
        row = f"mac llama.cpp {INSIDE} short-chat runs=2"
        self.assertIn("only for a drafter=off and drafter=on pair", " ".join(self.errors(row)))
        with self.assertRaisesRegex(ValueError, "absent from catalog"):
            prefetch_models.resolve_rows(Path(write(self.dir, row)), "mac", {})
        with self.assertRaisesRegex(ValueError, "no file"):
            drafters.mac_gguf(INSIDE)
        for field, value, why in (("model", None, "--model ID"), ("model", "unknown", "--model ID"),
                                  ("bytes", None, f"scripts/drafters.py add llama.cpp {repo} {name}"),
                                  ("sha256", "bad", "sha256"), ("revision", "main", "revision"), ("draftMax", 0, "draftMax")):
            edited = dict(entry)
            if value is None:
                del edited[field]
            else:
                edited[field] = value
            table["llama.cpp"][repo][name] = edited
            error = validate_cells.drafter_error("mac", "llama.cpp", INSIDE, "short-chat", dict(drafter="on"), drafter_table=table)
            self.assertIn(why, error)
        phone = dict(drafter="on", file=name)
        self.assertEqual(validate_cells.drafter_error("android", "llama.cpp", repo, "short-chat", phone,
                                                      drafter_table={"llama.cpp": {repo: {name: {"where": "inside"}}}}), "")

    def test_add_inside_gguf_keeps_its_size_limit_and_model(self):
        table = write(self.dir, "{}", name="drafters.json")
        repo, stem = INSIDE.rsplit("/", 1)
        name = stem + ".gguf"
        expected = drafters.load_table()["llama.cpp"][repo][name]
        info = {"size": expected["bytes"], "sha256": expected["sha256"]}
        with unittest.mock.patch.object(drafters, "TABLE", table), \
                unittest.mock.patch.object(drafters.model_bits, "hub_files", return_value=(expected["revision"], {name: info})), \
                unittest.mock.patch.object(drafters, "where", return_value="inside"):
            drafters.main(["add", "llama.cpp", repo, name, "--model", "qwen3.5-2b", "--draft-max", "6"])
        self.assertEqual(drafters.load_table(table)["llama.cpp"][repo][name], expected)

    def test_closest_sibling_in_bits(self):
        entry = dict(where="beside", bytes=12, revision="b" * 40, sha256="c" * 64)
        table = {"llama.cpp": {"owner/model": {f"mtp-model-Q{n}_0.gguf": entry for n in (4, 8)}}}
        model = "model-Q5_K_M.gguf"
        with self.assertRaisesRegex(ValueError, "closest helper is drafter-file=mtp-model-Q4_0.gguf"):
            drafters.gguf_helper("owner/model", "mtp-model-Q8_0.gguf", table, model)
        best = drafters.gguf_helper("owner/model", "mtp-model-Q4_0.gguf", table, model)
        self.assertEqual(best["repo"], "owner/model")

    def test_external_gguf_is_mac_only(self):
        target = "LiquidAI/LFM3-1.7B-GGUF"
        helper = "LiquidAI/LFM3-1.7B-DFlash2-GGUF/LFM3-1.7B-DFlash2-Q4_0.gguf"
        rows = [f"mac llama.cpp {target}/LFM3-1.7B-QAD-Q4_0 short-chat runs=2 drafter-file={helper} drafter={half}"
                for half in ("off", "on")]
        self.assertEqual(self.errors(*rows), [])
        path = write(self.dir, *rows)
        got = prefetch_models.resolve_rows(Path(path), "mac", {})
        repo, name = helper.rsplit("/", 1)
        self.assertEqual((got[1].target.repo, got[1].target.primary), (repo, name))
        self.assertEqual(dashboard_job.cells_files_wanted([path])[repo], [name])
        phone = f"android llama.cpp {target} short-chat file=LFM3-1.7B-Q8_0.gguf runs=2 drafter-file={helper} drafter=on"
        self.assertIn("only draft-mtp from the same repository", " ".join(self.errors(phone)))
        # a helper inside the file whose page asks for more guesses than the phone's program makes by itself
        inside = "android llama.cpp unsloth/Qwen3.5-4B-MTP-GGUF short-chat file=Qwen3.5-4B-Q4_0.gguf runs=2 drafter=on"
        self.assertIn("default number of guesses", " ".join(self.errors(inside)))

    def test_add_external_gguf_reads_the_helpers_repository(self):
        table = Path(self.dir, "drafters.json")
        table.write_text("{}")
        info = {"size": 70, "sha256": "b" * 64}
        with unittest.mock.patch.object(drafters, "TABLE", str(table)), \
                unittest.mock.patch.object(drafters.model_bits, "hub_files", return_value=("c" * 40, {"a.gguf": info})) as hub, \
                unittest.mock.patch.object(drafters, "where", return_value="beside"):
            drafters.main(["add", "llama.cpp", "maker/model", "other/helper/a.gguf", "--spec-type", "draft-dspark", "--draft-max", "7"])
        hub.assert_called_once_with("other/helper", "main")
        self.assertEqual(drafters.load_table(table)["llama.cpp"]["maker/model"]["other/helper/a.gguf"],
                         dict(where="beside", revision="c" * 40, bytes=70, sha256="b" * 64, specType="draft-dspark", draftMax=7))

    def test_mlx_vlm_list_words_and_pins(self):
        target = "mlx-community/Qwen3.5-4B-MLX-4bit"
        task = next(iter(TEXT_KINDS))
        row = f"mac mlx-vlm {target} {task} revision={'a' * 40} runs=3 drafter-file={MLX_HELPER}"
        path = write(self.dir, row + " drafter=off", row + " drafter=on")
        self.assertEqual(validate_cells.validate_file(path)[0], [])
        prefetched = prefetch_models.resolve_rows(Path(path), "mac", {})
        entry = drafters.load_table()["mlx-vlm"][target][MLX_HELPER]
        self.assertEqual([(r.target.repo, r.target.revision) for r in prefetched],
                         [(target, "a" * 40), (MLX_HELPER, entry["revision"])] * 2)
        for text, why in ((row, "needs drafter=on|off"), (row.replace("mac ", "ios ") + " drafter=on", "Mac-only"),
                          (row + " drafter=adaptive", "for LiteRT-LM only"), (row + " drafter=on", "stands alone"),
                          (row.replace(MLX_HELPER, "other/helper") + " drafter=on", "not a helper model"),
                          (row.replace("a" * 40, "main") + " drafter=on", "40-hex"),
                          (row.replace(task, "native-benchmark-1024x256") + " drafter=on", "needs a real text")):
            with self.subTest(row=text):
                self.assertIn(why, "\n".join(self.errors(text)))

    def test_each_kind_is_for_a_pair_with_room_for_a_plain_row(self):
        for task in TEXT_KINDS:
            row = MAC_ROW.replace("short-chat", task)
            plain = f"mac mlx-swift mlx-community/Qwen3-0.6B-4bit {task} runs=3"
            self.assertEqual(self.errors(row + "off", row + "on", plain), [], task)
            self.assertEqual(self.errors(row + "off", row + "adaptive"), [], task)
            for rows, words in (((plain,), "needs drafter= or a pair"), ((row + "adaptive",), "stands alone"),
                                ((row + "on", row + "adaptive"), "a pair needs drafter=off"),
                                ((row + "on", row + "off", row + "adaptive"), "all three drafter= modes")):
                self.assertTrue(any(words in e for e in self.errors(*rows)), (task, rows, self.errors(*rows)))

    def test_adaptive_needs_litert_lm(self):
        for row in (LLAMA_ROW, MLX_ROW):
            self.assertIn("drafter=adaptive is for LiteRT-LM only", "\n".join(self.errors(row + "adaptive")))

    def test_what_cannot_run_is_refused_with_the_reason(self):
        gguf = LLAMA_ROW.replace(f" drafter-file={HELPER}", "")
        for row, why in (
                (LITERT_ROW.replace("short-chat", "native-benchmark-1024x256") + "on", "needs a real text"),
                (LITERT_ROW.replace("gemma-4-E2B-it.litertlm", "gemma-4-E2B-it-other.litertlm") + "on", "holds no helper model"),
                (LITERT_ROW.replace(" runs=1", " runs=1 engine-build=v0.18.1") + "on", "older than the engine's words"),
                (gguf + "on", f"name the one beside it: drafter-file={HELPER}"),
                (LLAMA_ROW.replace(HELPER, "gemma-4-E2B-it-Q4_K_M.gguf") + "on", "not a helper model in models/drafters.json"),
                (LLAMA_ROW.replace(" drafter=", ""), "drafter-file= goes with drafter="),
                (LITERT_ROW + "yes", "want on|off"),
                (f"mac {LITERT.replace('gemma-4-E2B-it-litert-lm', 'Qwen3-0.6B')} short-chat runs=1 drafter=on", "holds no helper model"),
                ("mac llama.cpp unsloth/gemma-4-E2B-it-GGUF short-chat runs=1 drafter=on", "needs drafter-file=FILE.gguf"),
                (MLX_ROW.replace(f" drafter-file={MLX_HELPER}", "") + "on", "needs drafter-file=OWNER/NAME"),
                (MLX_ROW.replace(MLX_HELPER, "org/unknown") + "on", f"scripts/drafters.py add mlx-swift {MLX_TARGET} org/unknown"),
                (MLX_ROW.replace("short-chat", "quality") + "on", "needs a real text"),
                ("mac core-ai x/y short-chat runs=1 drafter=on", "has no such loop"),
                (f"ios {LITERT} short-chat runs=1 drafter=on", "drafter= needs file=")):
            with self.subTest(row=row):
                self.assertTrue(any(why in e for e in self.errors(row)), self.errors(row))

    def test_iphone_pairs(self):
        for row, other in ((IOS_LITE, "adaptive"), (IOS_LITE, "on"), (IOS_MLX, "on")):
            self.assertEqual(self.errors(row + "off", row + other), [])
            self.assertIn("stands alone", " ".join(self.errors(row + other)))
        for row in (IOS_LITE, MAC_ROW):
            self.assertEqual(self.errors(*(row + half + " backend=cpu" for half in ("on", "off"))), [])
        text = "drafter= needs a real text: the forced token counts say nothing of a guess, and LiteRT-LM refuses them with it"
        for row, why in (
                (IOS_LITE.replace("short-chat", "native-benchmark-1024x256"), text),
                (IOS_MLX.replace("short-chat", "endurance-chat-10m"), text),
                (IOS_LITE.replace("gemma-4-E2B-it.litertlm", "other.litertlm"), "other.litertlm holds no helper model by models/drafters.json"),
                (IOS_MLX.replace(MLX_HELPER, "other/helper"), "drafter-file=other/helper: not a helper model in models/drafters.json"),
                (IOS_MLX.replace("drafter-file=" + MLX_HELPER, ""), "needs drafter-file=OWNER/NAME on both halves"),
                (IOS_LITE.replace("runs=3", "drafter-file=other/helper"), "LiteRT-LM's helper model lies in the model's own file"),
                (IOS_LITE.replace("litert-lm ", "llama.cpp ", 1), "the app has no such loop")):
            self.assertIn(why, " ".join(self.errors(row + "on")))
        self.assertIn("drafter=adaptive is for LiteRT-LM only", " ".join(self.errors(IOS_MLX + "adaptive")))
        self.assertIn("sampler=file cannot run", " ".join(self.errors(IOS_LITE + "on sampler=file")))

    def test_one_half_alone_is_refused(self):
        for row in (LITERT_ROW, MAC_ROW, MLX_ROW):
            for half in ("on", "off"):
                self.assertTrue(any("stands alone" in e for e in self.errors(row + half)))
        longer = LITERT_ROW.replace("short-chat", "long-context-1024-gen256").replace(" runs=1", " runs=1 context-tokens=2048")
        self.assertEqual(sum("stands alone" in e for e in self.errors(LITERT_ROW + "on", longer + "off")), 2)

        with unittest.mock.patch.object(validate_cells, "drafter_files", return_value=[MLX_HELPER, "org/other"]):
            on = MLX_ROW.replace(MLX_HELPER, "org/other") + "on"
            self.assertEqual(sum("stands alone" in e for e in self.errors(MLX_ROW + "off", on)), 2)

    def test_the_macs_runner_gets_one_row_of_a_checked_list(self):
        for laid, code in (("1", 0), ("", 1)):      # BENCH_LIST_LAID: scripts/cloud_week/this_mac.py checked the whole list before
            done = subprocess.run([sys.executable, os.path.join(ROOT, "scripts/validate_cells.py"), write(self.dir, MAC_ROW + "on")],
                                  env={**os.environ, "BENCH_LIST_LAID": laid}, capture_output=True, text=True)
            self.assertEqual((done.returncode, "stands alone" in done.stdout), (code, not laid), done.stdout)

    def test_a_helper_repository_is_written_down_like_a_model_and_only_for_a_model_it_fits(self):
        target = {"model_type": "qwen3_5", "text_config": {"hidden_size": 2560, "vocab_size": 248320}}
        helper = {"model_type": "qwen3_5_mtp", "hidden_size": 2560, "vocab_size": 248320}
        commit, sha = "a" * 40, "b" * 64
        listing = {"config.json": {"size": 2, "sha256": None}, "model.safetensors": {"size": 100, "sha256": sha}}
        key = drafters.model_bits.content_key({"config.json": hashlib.sha256(b"{}").hexdigest(), "model.safetensors": sha})
        table = write(self.dir, "{}", name="drafters.json")
        args = ["add", "mlx-swift", MLX_TARGET, MLX_HELPER]
        with unittest.mock.patch.object(drafters.model_bits, "hub_files", return_value=(commit, listing)), \
                unittest.mock.patch.object(drafters.model_bits, "open_hub", side_effect=lambda url: io.BytesIO(b"{}")), \
                unittest.mock.patch.object(drafters.model_bits, "repo_json") as config, \
                unittest.mock.patch.object(drafters, "TABLE", table), contextlib.redirect_stdout(io.StringIO()):
            config.side_effect = [target, helper]
            drafters.main(args)
            revision = next(f["revision"] for f in drafters.tracked_models()["qwen3.5-4b"]["files"] if f["repo"] == MLX_TARGET)
            config.assert_any_call(MLX_TARGET, revision=revision)
            config.assert_called_with(MLX_HELPER, revision=commit)
            with open(table) as fh:
                self.assertEqual(json.load(fh)["mlx-swift"][MLX_TARGET][MLX_HELPER],
                                 {"where": "beside", "revision": commit, "sha256": key, "bytes": 100, "shards": 1})
            for name, value, why in (("model_type", "qwen3", "incompatible"), ("model_type", "gemma4_assistant", "require MLXVLM"),
                                     ("hidden_size", 4096, "hidden_size .* does not match"), ("vocab_size", 1, "vocab_size .* does not match")):
                config.side_effect = [target, {**helper, name: value}]
                with self.assertRaisesRegex(SystemExit, why):
                    drafters.main(args)

    def dspark(self, target, draft):
        with unittest.mock.patch.object(model_files, "weight_files", return_value=("b" * 40, {"weights": {"size": 15}}, {})), \
                unittest.mock.patch.object(model_files, "identity", return_value={"sha256": "a" * 64}), \
                unittest.mock.patch.object(drafters.model_bits, "repo_json", side_effect=[target, draft]):
            return drafters.mlx_entry("owner/target", "maker/helper", "main", "mlx-vlm")

    def test_a_helper_folder_has_the_key_of_the_files_that_a_run_fetches(self):
        weights, commit = {"model.safetensors": {"size": 9, "sha256": "a" * 64}}, "b" * 40
        for keys, expected in (({"sha256": "c" * 64}, "c"), ({"sha256": "c" * 64, "fetched_sha256": "d" * 64}, "d")):
            with unittest.mock.patch.object(model_files, "identity", return_value=keys):
                self.assertEqual(drafters.mlx_record("org/helper", commit, weights, weights)["sha256"], expected * 64)

    def test_a_record_names_no_folder_of_this_computer(self):
        file = Path(self.dir, "helper.gguf")
        file.write_bytes(b"x")
        named = run_cell.drafter_file_conditions("/data/helper.gguf", "org/repo", str(file), {"/data/helper.gguf": "a" * 64})
        self.assertEqual(named, {"where": "beside", "file": "helper.gguf", "sha256": "a" * 64})
        named = run_cell.drafter_file_conditions("/data/helper.gguf", "org/repo", "mtp-not-here.gguf", {})
        self.assertEqual(named, {"where": "beside", "repo": "org/repo", "file": "mtp-not-here.gguf"})

    def test_mlx_vlm_dspark_reads_both_places_for_the_target_depth(self):
        # Pairing fields of MiniCPM5-2B and LFM2.5-2.6B, including the helper's own depth.
        for kind, depth, vocab, architecture, fields in (
                ("llama", 42, 130560, "Qwen3DSparkModel", dict(num_target_layers=42, target_layer_ids=[1, 10, 20, 30, 39])),
                ("lfm2", 30, 128000, "Lfm2DSparkDraftModel", dict(markov_rank=256, dflash_config=dict(num_target_layers=30, target_layer_ids=[2, 9, 17, 21, 27])))):
            target = dict(model_type=kind, hidden_size=2048, num_hidden_layers=depth, vocab_size=vocab)
            draft = dict(model_type="qwen3", architectures=[architecture], hidden_size=2048, num_hidden_layers=5, vocab_size=vocab, **fields)
            self.assertEqual(self.dspark(target, draft), dict(where="beside", revision="b" * 40, sha256="a" * 64, bytes=15, shards=1))
            for key, reason in (("hidden_size", "hidden size"), ("num_hidden_layers", "target layers"), ("vocab_size", "vocabulary size")):
                with self.assertRaisesRegex(ValueError, reason):
                    self.dspark({**target, key: target[key] + 1}, draft)
            with self.assertRaisesRegex(ValueError, "incompatible"):
                self.dspark(target, dict(draft, architectures=[], dflash_config=None))

    def test_mlx_vlm_dspark_needs_rollback_and_valid_layers_even_without_a_target_depth(self):
        # K2 Horizon's speculators config has the backbone in transformer_layer_config.
        target = dict(hidden_size=4096, num_hidden_layers=36, vocab_size=250624)
        draft = dict(speculators_model_type="dspark", aux_hidden_state_layer_ids=[2, 10, 18, 26, 34],
                     transformer_layer_config=dict(model_type="qwen3", hidden_size=4096, num_hidden_layers=4, vocab_size=250624))
        for kind in ("k2_horizon", "lfm3"):
            with self.assertRaisesRegex(ValueError, "cannot take back guessed tokens.*" + kind):
                self.dspark(dict(target, model_type=kind), draft)
        for kind in ("qwen3", "gemma4", "qwen3_5", "gemma4_unified", "nanbeige"):
            self.assertEqual(self.dspark(dict(model_type=kind, text_config=target), draft)["where"], "beside")
        with self.assertRaisesRegex(ValueError, "outside"):
            self.dspark(dict(target, model_type="llama", num_hidden_layers=34), draft)

    def test_mlx_vlm_dflash_uses_the_target_layers(self):
        text = dict(hidden_size=2560, vocab_size=248320, num_hidden_layers=32)
        target = dict(model_type="qwen3_5", text_config=text)
        draft = dict(model_type="qwen3", architectures=["DFlashDraftModel"], hidden_size=2560, vocab_size=248320,
                     num_hidden_layers=6, num_target_layers=32, dflash_config=dict(block_size=16, target_layer_ids=[1, 5, 9, 13, 17, 21, 25, 29]))
        drafters.check_mlx(target, draft, "mlx-vlm")
        with self.assertRaisesRegex(ValueError, "DFlash.*target layers"):
            drafters.check_mlx(target, dict(draft, num_target_layers=36), "mlx-vlm")
        with self.assertRaisesRegex(ValueError, "DFlash.*outside"):
            drafters.check_mlx(target, dict(draft, dflash_config=dict(target_layer_ids=[32])), "mlx-vlm")
        for other in (dict(draft, dflash_config=None), dict(draft, speculators_model_type="eagle3"),
                      dict(speculators_model_type="dflash", architectures=["DFlashDraftModel"], transformer_layer_config=text)):
            with self.assertRaisesRegex(ValueError, "incompatible"):
                drafters.check_mlx(target, other, "mlx-vlm")
        with self.assertRaisesRegex(ValueError, "incompatible"):
            drafters.check_mlx(target, draft, "mlx-swift")

    def test_mlx_vlm_dflash2_needs_its_config_and_rollback(self):
        target = dict(model_type="qwen3_5", hidden_size=5120, vocab_size=248320, num_hidden_layers=64)
        metadata = dict(block_size=8, conv_group_size=16, conv_kernel_size=2, selector_rank=256, selector_top_k=16,
                        mask_token_id=248070, target_layer_ids=[5, 19, 33, 47, 61])
        draft = dict(model_type="qwen3", architectures=["DFlash2DraftModel"], hidden_size=5120, vocab_size=248320,
                     num_hidden_layers=5, num_target_layers=64, dflash_config=metadata)
        drafters.check_mlx(target, draft, "mlx-vlm")
        for fields, why in ((dict(vocab_size=1), "vocabulary"), (dict(hidden_size=2560), "hidden size"),
                            (dict(dflash_config=dict(metadata, target_layer_ids=[5, 5])), "increasing"),
                            (dict(dflash_config=dict(metadata, conv_group_size=0)), "conv_group_size")):
            with self.assertRaisesRegex(ValueError, "DFlash2.*" + why):
                drafters.check_mlx(target, {**draft, **fields}, "mlx-vlm")
        with self.assertRaisesRegex(ValueError, "cannot take back guessed tokens.*lfm3"):
            drafters.check_mlx(dict(target, model_type="lfm3"), draft, "mlx-vlm")
        spec = dict(speculators_model_type="dflash2", architectures=["DFlash2DraftModel"],
                    transformer_layer_config=target, aux_hidden_state_layer_ids=[5, 19, 33, 47, 61])
        with self.assertRaisesRegex(ValueError, "DFlash2.*dflash_config"):
            drafters.check_mlx(target, spec, "mlx-vlm")

    def test_mlx_vlm_registers_a_gemma_helper_by_its_backbone_width(self):
        target, helper, commit = "made-up/gemma-4", "made-up/gemma-4-assistant", "d" * 40
        model_config = Path(write(self.dir, json.dumps({"model_type": "gemma4",
                                                        "text_config": {"hidden_size": 1536, "vocab_size": 256000}}),
                                  name="target-config.json"))
        assistant = {"model_type": "gemma4_assistant", "backbone_hidden_size": 1536,
                     "text_config": {"hidden_size": 256, "vocab_size": 256000}}
        draft_config = Path(write(self.dir, json.dumps(assistant), name="helper-config.json"))
        table = write(self.dir, "{}", name="drafters.json")
        weights = {"model.safetensors": {"size": 15}}
        entry = {"where": "beside", "revision": commit, "bytes": 15, "shards": 1, "sha256": "e" * 64}

        def config(repo, revision="main"):
            self.assertEqual(revision, commit if repo == helper else "main")
            return json.loads((draft_config if repo == helper else model_config).read_text())

        with unittest.mock.patch.object(model_files, "weight_files", return_value=(commit, weights, {})), \
                unittest.mock.patch.object(model_files, "identity", return_value={"sha256": entry["sha256"]}), \
                unittest.mock.patch.object(drafters.model_bits, "repo_json", side_effect=config), \
                unittest.mock.patch.object(drafters, "TABLE", table), contextlib.redirect_stdout(io.StringIO()):
            drafters.main(["add", "mlx-vlm", target, helper])
            self.assertEqual(json.loads(Path(table).read_text()), {"mlx-vlm": {target: {helper: entry}}})
            for changed, why in (({"backbone_hidden_size": 2048}, "hidden_size 2048 does not match"),
                                 ({"model_type": "qwen3"}, "incompatible")):
                draft_config.write_text(json.dumps({**assistant, **changed}))
                with self.assertRaisesRegex(SystemExit, why):
                    drafters.main(["add", "mlx-vlm", target, helper])

    def test_a_file_that_the_mac_program_has_no_name_for(self):
        """Its row names it OWNER/NAME/<file without .litertlm>, or with its folder and the whole name (model_list.catalog_id)."""
        files = ["New-Model_int4.litertlm", "New-Model.4.litertlm", "deep/New-Model.4.litertlm"]
        table = {("litert-lm", "someone/New-Model-LiteRT", "inside"): files}
        with unittest.mock.patch.object(validate_cells, "drafter_files", lambda *of: table.get(of, [])):
            for file in files[::-1]:
                name = model_list.catalog_id({"runtime": "litert-lm", "repo": "someone/New-Model-LiteRT", "file": file}, {})
                row = f"mac litert-lm {name} short-chat runs=2 drafter="
                self.assertEqual(self.errors(row + "off", row + "on"), [], name)
            (error,) = self.errors(row.replace("_int4", "_int8") + "off", row.replace("_int4", "_int8") + "on")[:1]
            self.assertIn("New-Model_int8.litertlm holds no helper model", error)
            self.assertIn("scripts/drafters.py add litert-lm someone/New-Model-LiteRT New-Model_int8.litertlm", error)

    def test_the_table_is_read_from_the_files_headers(self):
        self.assertEqual(drafters.where(gguf(**{"general.architecture": "gemma4-assistant"})), "beside")
        self.assertEqual(drafters.where(gguf(NEXT, **{"general.architecture": "qwen35", "qwen35.nextn_predict_layers": 1})), "inside")
        self.assertEqual(drafters.where(gguf(**{"general.architecture": "qwen35", "qwen35.nextn_predict_layers": 1}),
                                        "mtp-Qwen3.5-4B-Q4_0.gguf"), "beside")
        self.assertEqual(drafters.where(gguf(**{"general.architecture": "dflash"})), "beside")
        self.assertIsNone(drafters.where(gguf(**{"general.architecture": "gemma4", "gemma4.block_count": 30})))
        with open(drafters.TABLE, encoding="utf-8") as fh:
            for repos in json.load(fh).values():
                for entry in (e for files in repos.values() for e in files.values()):
                    self.assertRegex(entry["revision"] + " " + entry["sha256"], r"^[0-9a-f]{40} [0-9a-f]{64}$")
                    self.assertIn(entry["where"], ("inside", "beside"))


BODY = "blk.0.ffn.weight"
NEXT = "blk.2.nextn.eh_proj.weight"


def gguf(*tensors, **values):
    text = lambda s: len(s).to_bytes(8, "little") + s.encode()      # noqa: E731
    pairs = b"".join(text(k) + ((8).to_bytes(4, "little") + text(v) if isinstance(v, str) else (4).to_bytes(4, "little") + v.to_bytes(4, "little"))
                     for k, v in values.items())
    data = b"GGUF" + (3).to_bytes(4, "little") + len(tensors).to_bytes(8, "little") + len(values).to_bytes(8, "little") + pairs
    for tensor in tensors:
        data += text(tensor) + struct.pack("<IQQIQ", 2, 1024, 1024, 2, 0)
    return unittest.mock.Mock(read=lambda pos, size: data[pos:pos + size])


def litert_file(section=True, tensors=False):
    """A small LiteRT-LM file with an Artisan decoder. Its drafter is a named section or lies among the decoder's tensors."""
    import model_bits_selftest as fixture

    def packed(fields, magic=b""):
        vtable, table = fixture.flat(fields)
        return struct.pack("<I", 4 + len(magic) + len(vtable)) + magic + vtable + table

    tensors = fixture.dense() | (fixture.weight("eevee.pre_proj", 64, 128, 8, fixture.I8) if tensors else {})
    graph = packed({2: [{0: [{1: kind, 2: i, 3: name} for i, (name, (kind, size)) in enumerate(tensors.items())]}],
                    4: [{2: size} for kind, size in tensors.values()]}, b"TFL3")
    sections = [{0: [{0: "model_type", 2: {0: name}}], 1: start, 2: start + len(graph), 3: 3}
                for name, start in [(drafters.model_bits.ARTISAN_SECTION, 512), ("tf_lite_mtp_drafter" if section else "tf_lite_metadata", 512 + len(graph))]]
    data = b"LITERTLM" + bytes(16) + struct.pack("<Q", 512) + packed({1: {0: sections}})
    return data.ljust(512, b"\0") + graph + bytes(8)


class Find(Fixture):
    def setUp(self):
        super().setUp()
        self.table = Path(self.dir, "drafters.json")
        self.table.write_text("{}")
        self.languages = Path(self.dir, "card-languages.tsv")
        self.languages.write_text("\t".join(drafters.LANGUAGE_COLUMNS) + "\n")
        self.cards, self.card_reads = {}, []
        self.words = Path(self.dir, "helper-words.tsv")
        self.words.write_text("\t".join(drafters.WORD_COLUMNS) + "\n")
        self.bits = Path(self.dir, "file-bits.json")
        self.bits.write_text("{}")
        self.models, self.repos, self.pages, self.heads = {}, {}, {}, {}
        self.queries, self.reads = [], []
        self.commit = "a" * 40
        self.mb = drafters.model_bits
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        for obj, key, value in [(drafters, "TABLE", self.table), (drafters, "WORDS_FILE", self.words), (drafters, "LANGUAGES_FILE", self.languages),
                                (model_files, "BITS_FILE", self.bits), (drafters, "tracked_models", lambda: self.models),
                                (self.mb, "hub_page", self.page), (self.mb, "HubFile", self.head),
                                (self.mb, "open_hub", self.open)]:
            self.stack.enter_context(unittest.mock.patch.object(obj, key, value))
        for cache in (drafters.model_index, drafters.inside_models, drafters.load_words, drafters.load_languages):
            cache.cache_clear()
            self.addCleanup(cache.cache_clear)

    def listed(self, program="llama.cpp", name="A-Q4_0.gguf", repo="pack/A", mid="a", **facts):
        sha = hashlib.sha256((repo + name).encode()).hexdigest()
        f = dict(repo=repo, file=name, runtime=program, revision=self.commit, sha256=sha, bytes=100)
        self.models.setdefault(mid, dict(id=mid, base="maker/" + mid.upper(), name=mid, files=[]))["files"].append(f)
        self.bits.write_text(json.dumps({**json.loads(self.bits.read_text()), sha: facts}))
        self.repos.setdefault(repo, {})
        return f

    def page(self, url, patient=True):
        from urllib.parse import urlsplit, parse_qs
        query = parse_qs(urlsplit(url).query)
        if "expand" in query:
            base = urlsplit(url).path.split("/models/")[1]
            self.card_reads.append(base)
            card = self.cards.get(base)
            if isinstance(card, Exception):
                raise card
            return {"cardData": card}, ""
        if "blobs" in query:
            repo = url.split("/models/")[1].split("/revision/")[0]
            self.reads.append(repo)
            return dict(sha=self.commit, siblings=self.siblings(repo)), ""
        key = query.get("author", query.get("filter"))[0]
        self.queries.append(key)
        return [dict(id=repo, siblings=self.siblings(repo), downloads=len(repo)) for repo in self.repos
                if key.startswith("base_model:") or repo.split("/")[0] == key], ""

    def siblings(self, repo):
        return [dict(rfilename=name, size=size, lfs=dict(sha256=sha)) for name, (size, sha) in self.repos[repo].items()]

    def head(self, repo, name, revision, size):
        self.reads.append((repo, name))
        source = self.heads[repo, name]
        if isinstance(source, Exception):
            raise source
        return source

    def open(self, url):
        self.reads.append(url)
        repo, name = "/".join(url.split("/")[3:5]), url.split("/")[-1]
        data = self.pages.get((repo, name), "")
        if isinstance(data, Exception):
            raise data
        return io.BytesIO(data.encode())

    def find(self, *args, status=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = drafters.main(["find", *args])
        self.assertEqual(code, status, err.getvalue())
        self.err = err.getvalue()
        return out.getvalue()

    def helper(self, repo="pack/A", name="mtp-A-Q4.gguf", size=10, **facts):
        self.repos.setdefault(repo, {})[name] = (size, "b" * 64)
        self.heads[repo, name] = gguf(**{"general.architecture": "a-assistant", **facts})
        return name

    def test_intake_remembers_both_formats_in_one_read(self):
        path = Path(self.dir, "a.litertlm")
        path.write_bytes(litert_file())
        known = {}
        with unittest.mock.patch.object(self.mb, "litertlm_sections", wraps=self.mb.litertlm_sections) as sections:
            model_files.remember(known, "litert", str(path), self.mb.read_model(str(path)))
            self.assertEqual(sections.call_count, 1)
        for section, tensors, helper in ((True, False, "inside"), (False, True, "inside"), (False, False, None)):
            path.write_bytes(litert_file(section, tensors))
            self.assertEqual(self.mb.read_model(str(path)).get("helper"), helper, (section, tensors))
        src = gguf(BODY, NEXT, **{"general.architecture": "a", "a.block_count": 3, "a.nextn_predict_layers": 1})
        with unittest.mock.patch.object(self.mb, "gguf_facts", wraps=self.mb.gguf_facts) as facts:
            model_files.remember(known, "gguf", "a.gguf", self.mb.read_gguf([src]))
            self.assertEqual(facts.call_count, 1)
        self.assertEqual([v["helper"] for v in known.values()], ["inside", "inside"])
        src.name = "mtp-A.gguf"
        self.assertNotIn("helper", self.mb.read_gguf([src]))

    def test_inside_needs_both_the_count_and_the_tensors(self):
        f = self.listed(helper="inside")
        for layers, tensors in [(1, [BODY]), (0, [BODY, NEXT])]:
            with self.subTest(layers=layers):
                src = gguf(*tensors, **{"general.architecture": "a", "a.block_count": 1, "a.nextn_predict_layers": layers})
                self.assertIsNone(drafters.where(src))
                self.assertNotIn("helper", self.mb.read_gguf([src]))
                self.heads[f["repo"], f["file"]] = src
                self.assertEqual(self.find("--reread", "--write"), "")
                self.assertNotIn("helper", json.loads(self.bits.read_text())[f["sha256"]])
        self.assertEqual(drafters.load_table(), {})

    def test_only_find_loads_the_search(self):
        code = """import sys, drafters
assert 'helper_search' not in sys.modules
drafters.main(['check'])
assert 'helper_search' not in sys.modules
try:
    drafters.main(['find', 'unknown-model'])
except SystemExit:
    pass
assert 'helper_search' in sys.modules
"""
        subprocess.run([sys.executable, "-c", code], cwd=Path(drafters.__file__).parent, check=True, capture_output=True)

    def test_reread_without_bits(self):
        f = self.listed("litert-lm", "a.litertlm")
        self.bits.write_text("{}")
        data = litert_file()
        self.heads["pack/A", f["file"]] = unittest.mock.Mock(read=lambda pos, size: data[pos:pos + size], prefetch=lambda at: None)
        self.assertIn("a.litertlm", self.find("a", "--reread", "--write"))
        self.assertEqual(json.loads(self.bits.read_text()), {})
        self.assertEqual(drafters.load_table()["litert-lm"]["pack/A"][f["file"]]["where"], "inside")

    def test_old_bits_dry_run_reread_and_adaptive(self):
        f = self.listed("litert-lm", "a.litertlm")
        data = litert_file()
        self.heads["pack/A", f["file"]] = unittest.mock.Mock(read=lambda pos, size: data[pos:pos + size], prefetch=lambda at: None)
        self.pages["pack/A", "README.md"] = "Run with --speculative_decoding=adaptive"
        before = self.bits.read_bytes()
        self.assertEqual(self.find(), "")
        self.assertFalse(self.queries or self.reads)
        self.assertIn("inside adaptive", self.find("--reread"))
        self.assertEqual(self.bits.read_bytes(), before)
        self.assertEqual(self.table.read_text(), "{}")
        self.find("--reread", "--write")
        self.assertEqual(json.loads(self.bits.read_text())[f["sha256"]]["helper"], "inside")
        self.assertEqual(drafters.load_table()["litert-lm"]["pack/A"][f["file"]]["mode"], "adaptive")
        self.reads.clear()
        self.assertEqual(self.find("--write"), "")
        self.assertFalse(self.reads)

    def test_a_file_replaced_by_one_without_a_helper_is_named(self):
        f = self.listed("litert-lm", "a.litertlm", helper="inside")
        self.find("--write")
        f.update(sha256="c" * 64)
        for bits in ({}, {f["sha256"]: {}}):
            self.bits.write_text(json.dumps(bits))
            for found, status in (("inside", 0), (None, 1)):
                with self.subTest(bits=bits, found=found), unittest.mock.patch.object(helper_search.Search, "listed_head", return_value=({}, found)):
                    self.find(status=status)
                    self.assertEqual("without a helper" in self.err, not found)

    def test_an_unlisted_gguf_that_lost_its_helper_is_named(self):
        self.listed("litert-lm", "a.litertlm")
        repo, name = "other/A", "a.gguf"
        old = dict(where="inside", model="a", revision="b" * 40, sha256="d" * 64, bytes=100)
        self.table.write_text(json.dumps({"llama.cpp": {repo: {name: old}}}))
        self.repos[repo] = {name: (100, "c" * 64)}
        self.heads[repo, name] = gguf(BODY, **{"general.architecture": "a"})
        self.find("--write", status=1)
        self.assertIn("other/A a.gguf was replaced by a file without a helper", self.err)
        self.assertEqual(drafters.load_table()["llama.cpp"][repo][name], old)

    def test_reread_gguf_reuses_the_head_and_the_content_key(self):
        f = self.listed()
        self.heads["pack/A", f["file"]] = gguf(BODY, NEXT, **{"general.architecture": "a", "a.nextn_predict_layers": 1})
        self.find("--reread", "--write")
        self.assertEqual(self.reads.count(("pack/A", f["file"])), 1)
        self.table.write_text("{}")
        self.heads.clear()
        self.queries.clear()
        self.assertIn("inside", self.find())
        self.assertFalse(self.queries)

    def test_only_named_or_active_models_and_mac_programs(self):
        self.listed(helper="inside")
        self.listed(repo="pack/B", mid="b", helper="inside")
        self.models["b"]["retired"] = True
        self.listed("executorch", "ignore.pte", repo="pack/C", mid="c", helper="inside")
        self.assertEqual(len(self.find().splitlines()), 1)
        self.assertTrue(self.find("b").startswith("b llama.cpp"))
        with self.assertRaisesRegex(SystemExit, "Unknown model"):
            self.find("missing")

    def test_only_a_model_name_and_helper_format_or_bits(self):
        base = "Qwen/Qwen3.5-4B"
        for name in ("Qwen3.5-4B-MTP-4bit", "Qwen_Qwen3.5-4B-draft-mlx-bf16", "Qwen3.5-4B-DSpark-GGUF"):
            self.assertTrue(helper_search.helper_name("a/" + name, base))
        for name in ("Uni-Merge-Qwen3.5-4B-mtp", "Qwen3.5-4B-heretic-MTP", "Qwen35-4B-MTP", "Qwen3.5-4B-4bit"):
            self.assertFalse(helper_search.helper_name("a/" + name, base))
        self.assertFalse(helper_search.helper_name("a/Ornith-1.5-35B-Draft-9B", "ornith-ai/Ornith-1.5-9B"))

    def test_architecture_proves_the_kind_and_both_dimensions_must_match(self):
        self.listed(embedding_length=16, vocab_size=32)
        self.helper(name="mtp-A-Q4.gguf", **{"general.architecture": "plain"})
        self.helper(name="mtp-A-Q5.gguf", **{"a-assistant.embedding_length_out": 17})
        self.helper(name="mtp-A-Q6.gguf", **{"a-assistant.vocab_size": 31})
        best = self.helper(name="mtp-A-Q8.gguf", **{"a-assistant.embedding_length_out": 16, "a-assistant.embedding_length": 8})
        self.find("--write")
        self.assertEqual(list(drafters.load_table()["llama.cpp"]["pack/A"]), [best])
        facts = {"general.architecture": "dflash"}
        self.assertIsNone(helper_search.gguf_spec(facts, "beside"))
        for key, spec in [("dflash.conv_kernel_size", "draft-dflash2"), ("dflash.has_confidence_head", "draft-dspark")]:
            self.assertEqual(helper_search.gguf_spec({**facts, key: 1}, "beside"), spec)

    def test_closest_for_each_file_in_a_shared_repo_and_then_stop(self):
        for width in (4, 8):
            self.listed(name=f"A-Q{width}.gguf", embedding_length=16)
            self.helper(name=f"mtp-A-Q{width}.gguf")
        self.helper("maker/A-MTP")
        self.find("--write")
        self.assertNotIn("maker/A-MTP", self.reads)
        self.assertEqual(sorted(self.queries), ["maker", "pack"])
        for width in (4, 8):
            f = f"A-Q{width}.gguf"
            entries = drafters.load_table()["llama.cpp"]["pack/A"]
            self.assertEqual([k for k, e in entries.items() if drafters.applies(e, f)], ["mtp-" + f])

    def test_account_order_before_width_and_one_search_per_account(self):
        self.listed(embedding_length=16)
        self.listed(repo="other/B", mid="b", embedding_length=16)
        self.helper("pack/A-MTP", "mtp-A-Q8.gguf")
        self.helper("maker/A-MTP")
        self.helper("other/A-MTP")
        self.assertIn("pack/A-MTP/mtp-A-Q8", self.find())
        self.assertEqual(self.queries.count("maker"), 1)
        del self.repos["pack/A-MTP"]
        self.assertIn("maker/A-MTP/", self.find("a"))
        del self.repos["maker/A-MTP"]
        self.assertIn("other/A-MTP/", self.find("a"))

    def test_keep_the_choice_renew_by_content_and_publish_once(self):
        self.listed(embedding_length=16)
        key = self.helper(name="mtp-A-Q8.gguf")
        self.words.write_text(self.words.read_text() + "a\tllama.cpp\tnone found\t2025-01-01\thttps://example.org\t\n")
        self.pages["pack/A", "README.md"] = "--draft-max 7"
        self.find("--write")
        self.assertEqual(drafters.check_words(self.words), 1)
        self.assertIn(f"published\t{datetime.date.today()}\thttps://huggingface.co/pack/A/blob/main/{key}", self.words.read_text())
        self.helper()
        self.commit = "d" * 40
        before = [path.stat().st_mtime_ns for path in (self.table, self.words, self.bits)]
        self.assertEqual(self.find("--write"), "")
        self.assertEqual(before, [path.stat().st_mtime_ns for path in (self.table, self.words, self.bits)])
        self.repos["pack/A"][key] = (12, "c" * 64)
        self.assertIn(key + " 7", self.find("--write"))
        self.assertEqual(self.words.stat().st_mtime_ns, before[1])
        self.assertEqual(drafters.load_table()["llama.cpp"]["pack/A"][key]["sha256"], "c" * 64)

    def test_mlx_programs_use_their_own_rules_and_the_smallest_fitting_helper(self):
        self.listed("mlx-swift", "", model_type="gemma4")
        self.pages["pack/A", "config.json"] = json.dumps(dict(model_type="gemma4", hidden_size=8, vocab_size=16))
        for size in (4, 5, 8):
            repo = f"maker/A-assistant-{size}bit"
            self.pages[repo, "config.json"] = json.dumps(dict(model_type="gemma4_assistant", backbone_hidden_size=8,
                                                              vocab_size=15 if size == 4 else 16))
            self.pages[repo, "README.md"] = "--draft-block-size 6"
            self.repos[repo] = {"config.json": (50, None), "model.safetensors": (size, "b" * 64)}
        self.find("--write")
        self.assertEqual(list(drafters.load_table()), ["mlx-vlm"])
        entry = drafters.load_table()["mlx-vlm"]["pack/A"]["maker/A-assistant-5bit"]
        self.assertEqual((entry["bytes"], entry["blockSize"]), (5, 6))
        self.assertFalse(any("8bit/resolve" in url for url in self.reads))
        self.assertEqual(sum(url.endswith("/config.json") for url in self.reads), 3)
        self.assertIn(f"https://huggingface.co/pack/A/resolve/{self.commit}/config.json", self.reads)

    def test_find_refuses_a_second_revision(self):
        old = json.dumps({"mlx-swift": {"other/model": {"maker/A-assistant-5bit": dict(where="beside", revision="b" * 40)}}})
        self.table.write_text(old)
        self.listed("mlx-swift", "", model_type="gemma4")
        self.pages["pack/A", "config.json"] = json.dumps(dict(model_type="gemma4", hidden_size=8, vocab_size=16))
        self.pages["maker/A-assistant-5bit", "config.json"] = json.dumps(dict(model_type="gemma4_assistant", backbone_hidden_size=8, vocab_size=16))
        self.repos["maker/A-assistant-5bit"] = {"config.json": (50, None), "model.safetensors": (5, "a" * 64)}
        self.assertIn("maker/A-assistant-5bit", self.find())
        with self.assertRaisesRegex(SystemExit, "two revisions"):
            self.find("--write")
        self.assertEqual(self.table.read_text(), old)

    def test_find_keeps_first_and_reports_a_second_helper_for_review(self):
        self.listed("mlx-swift", "", model_type="qwen3")
        target = dict(model_type="qwen3", hidden_size=2560, vocab_size=151936, num_hidden_layers=36)
        self.pages["pack/A", "config.json"] = json.dumps(target)
        repo = "maker/A-DFlash-b16"
        draft = dict(target, architectures=["DFlashDraftModel"], num_hidden_layers=5, num_target_layers=36,
                     block_size=16, dflash_config=dict(mask_token_id=151669, target_layer_ids=[1, 9, 17, 25, 33]))
        self.pages[repo, "config.json"] = json.dumps(draft)
        self.repos[repo] = {"config.json": (50, None), "model.safetensors": (10, "b" * 64)}
        self.find("--write")
        table = drafters.load_table()
        table["mlx-vlm"]["pack/A"][repo]["first"] = "https://example.org/model"
        drafters.save_table(table)
        self.repos[repo]["model.safetensors"] = (12, "c" * 64)
        other = "maker/A-DFlash2"
        self.pages[other, "config.json"] = json.dumps(dict(draft, architectures=["DFlash2DraftModel"], conv_kernel_size=2,
                                                          conv_group_size=16, selector_rank=256, selector_top_k=16))
        self.repos[other] = self.repos[repo]
        self.assertIn("review a mlx-vlm pack/A " + other, self.find("--write"))
        entries = drafters.load_table()["mlx-vlm"]["pack/A"]
        self.assertEqual(list(entries), [repo])
        self.assertEqual((entries[repo]["first"], entries[repo]["bytes"]), ("https://example.org/model", 12))

    def test_guesses_are_only_from_one_value_on_the_helpers_page(self):
        self.listed(embedding_length=16)
        self.helper("maker/A-MTP")
        self.pages["pack/A", "README.md"] = "--draft-max 11"
        self.pages["maker/A-MTP", "README.md"] = "--spec-draft-n-max 6\n--draft-max 6"
        self.assertIn(".gguf 6", self.find())
        self.pages["maker/A-MTP", "README.md"] += "\n--draft-max 5"
        self.assertIn("default", self.find())
        self.assertIn("[5, 6]", self.err)
        self.assertEqual(helper_search.settings("litert-lm", "", "adaptive learning rate"), {})

    def test_same_gguf_keeps_its_number_until_the_page_gives_one(self):
        self.listed(embedding_length=16)
        repo = "maker/A-MTP"
        self.helper(repo)
        self.pages[repo, "README.md"] = "--draft-max 7"
        self.find("--write")
        self.listed(repo="pack/A-8bit", embedding_length=16)
        for page, count in [("", 7), ("--draft-max 3 and --draft-max 6", 7), ("--draft-max 4", 4)]:
            self.pages[repo, "README.md"] = page
            self.assertTrue(self.find().strip().endswith(f".gguf {count}"))

    def test_prefer_the_registered_repository_only_within_its_group(self):
        self.listed("mlx-swift", "", model_type="gemma4")
        config = json.dumps(dict(model_type="gemma4", hidden_size=8, vocab_size=16))
        self.pages["pack/A", "config.json"] = config

        def assistant(repo, size):
            self.pages[repo, "config.json"] = json.dumps(dict(model_type="gemma4_assistant", backbone_hidden_size=8, vocab_size=16))
            self.repos[repo] = {"config.json": (50, None), "model.safetensors": (size, "b" * 64)}

        known = "maker/A-assistant-bf16"
        assistant(known, 16)
        self.pages[known, "README.md"] = "--draft-block-size 6"
        self.find("--write")
        self.listed("mlx-swift", "", "pack/A-8bit", model_type="gemma4")
        self.pages["pack/A-8bit", "config.json"] = config
        self.pages[known, "README.md"] += " or --draft-block-size 3"
        assistant("maker/A-assistant-4bit", 4)
        found = self.find()
        self.assertIn("a mlx-vlm pack/A-8bit " + known + " 6", found)
        self.assertIn("review a mlx-vlm pack/A maker/A-assistant-4bit", found)
        assistant("pack/A-assistant-8bit", 8)
        self.assertIn("pack/A-assistant-8bit default", self.find())

    def test_a_registered_helper_still_has_to_fit(self):
        self.listed(embedding_length=16)
        known = "maker/A-MTP"
        self.helper(known, **{"a-assistant.embedding_length": 16})
        self.pages[known, "README.md"] = "--draft-max 7"
        self.find("--write")
        self.listed(repo="pack/A-8bit", embedding_length=32)
        self.helper("maker/A-assistant", size=5)
        self.assertIn("maker/A-assistant/mtp-A-Q4.gguf default", self.find())

    def test_named_mlx_miss_explains_the_dimensions(self):
        self.listed("mlx-swift", "", model_type="gemma4")
        repo = "maker/A-assistant"
        self.repos[repo] = {"config.json": (50, None), "model.safetensors": (10, "b" * 64)}
        self.pages["pack/A", "config.json"] = json.dumps(dict(model_type="gemma4", hidden_size=8, vocab_size=16))
        self.pages[repo, "config.json"] = json.dumps(dict(model_type="gemma4_assistant", backbone_hidden_size=8, vocab_size=32))
        self.assertIn("vocabulary", self.find("a"))
        self.assertEqual(self.find(), "")

    def test_only_a_named_miss_reports_the_accounts_and_closest_failure(self):
        f = self.listed(embedding_length=16, vocab_size=32)
        self.helper("maker/AB-MTP")
        self.assertEqual(self.find(), "")
        self.assertIn("maker/AB-MTP", self.find("a"))
        self.assertIn("name", self.find("a"))
        self.helper(name="mtp-bad.gguf", **{"general.architecture": "plain"})
        self.assertIn("architecture", self.find("a"))
        for key, reason in [("embedding_length", "embedding length"), ("vocab_size", "vocabulary")]:
            name = self.helper(**{"a-assistant." + key: 17})
            line, = self.find("a").splitlines()
            for word in ("maker", "pack", name, reason):
                self.assertIn(word, line)
        self.heads[f["repo"], f["file"]] = gguf(BODY, **{"general.architecture": "a", "a.nextn_predict_layers": 1})
        self.assertIn("no .nextn. tensors", self.find("a", "--reread"))

    def test_top_three_outside_accounts_are_for_review_only(self):
        self.listed(embedding_length=16)
        for org in ("X", "YYYY", "ZZ", "WWW"):
            self.helper(org + "/A-MTP")
        rows = self.find("--write").splitlines()
        self.assertEqual([row.split()[4].split("/")[0] for row in rows], ["YYYY", "WWW", "ZZ"])
        self.assertEqual(self.table.read_text(), "{}")
        self.assertNotIn("X/A-MTP", self.reads)
        self.helper()
        self.queries.clear()
        self.find("--write")
        self.assertFalse(any(key.startswith("base_model:") for key in self.queries))

    def test_refusal_is_named_good_entries_are_written_and_the_next_start_retries(self):
        self.listed(helper="inside")
        self.listed(repo="pack/B", mid="b", embedding_length=16)
        key = self.helper("pack/B")
        good = self.heads["pack/B", key]
        self.heads["pack/B", key] = ConnectionError("offline")
        self.find("--write", status=1)
        self.assertIn("pack/B", self.err)
        self.assertEqual(list(drafters.load_table()["llama.cpp"]), ["pack/A"])
        self.heads["pack/B", key] = good
        self.assertTrue(self.find("--write").startswith("b llama.cpp"))

    def test_one_card_per_registered_model_and_retry_only_the_missing_one(self):
        for mid in ("a", "b", "c"):
            self.listed("litert-lm", mid + ".litertlm", "pack/" + mid, mid, helper="inside")
        self.listed("litert-lm", "other.litertlm", "pack/a", helper="inside")
        self.listed("mlx-swift", "", "pack/d", "d", model_type="other")
        self.cards = {"maker/A": {"language": ["en", "ja"]}, "maker/B": ConnectionError("offline")}
        self.find()
        self.assertFalse(self.card_reads)
        self.find("--write", status=1)
        self.assertCountEqual(self.card_reads, ["maker/A", "maker/B", "maker/C"])
        self.assertIn("maker/B", self.err)
        self.assertEqual(drafters.load_languages(), {"a": "yes", "c": "no list"})
        with self.assertRaisesRegex(SystemExit, "missing models: b"):
            drafters.main(["check"])
        self.cards["maker/B"] = {"language": ["en"]}
        self.card_reads.clear()
        self.find("a", "--write")
        self.find("--write")
        self.assertEqual(self.card_reads, ["maker/B"])
        self.assertEqual(drafters.language_rows(), {mid: [mid, word, str(datetime.date.today()), "https://huggingface.co/maker/" + mid.upper()]
                                                    for mid, word in zip("abc", ["yes", "no", "no list"])})
        self.cards["maker/B"] = {"language": []}
        self.pages["maker/C", "README.md"] = "Languages: English, Japanese and Korean."
        self.card_reads.clear()
        self.find("d", "--write", "--reread")
        self.assertCountEqual(self.card_reads, ["maker/A", "maker/B", "maker/C"])
        self.assertEqual([drafters.load_languages()[mid] for mid in "bc"], ["no list", "yes"])

    def test_card_languages_check(self):
        self.listed()
        header = self.languages.read_text()
        line = "a\tno\t2026-12-29\thttps://huggingface.co/maker/A\n"
        for bad, why in ((line * 2, "duplicate"), (line.replace("no", "maybe"), "unknown word"),
                         (line.replace("2026", "yesterday"), "YYYY-MM-DD"), (line.replace("https:", "x:"), "source"),
                         ("unknown" + line, "unknown model")):
            self.languages.write_text(header + bad)
            with self.assertRaisesRegex(SystemExit, why):
                drafters.main(["check"])

    def test_a_missing_page_is_asked_again(self):
        self.listed("litert-lm", "a.litertlm", helper="inside")
        for error in (ConnectionError("offline"), http.client.IncompleteRead(b"MTP", 9)):
            self.pages["pack/A", "README.md"] = error
            self.find("--write", status=1)
        self.pages["pack/A", "README.md"] = "MTP mode: adaptive"
        self.assertIn("adaptive", self.find("--write"))
        self.assertEqual(self.find("--write"), "")


class HelperWords(Fixture):
    def check(self, *lines):
        path = Path(self.dir, "helper-words.tsv")
        path.write_text("\t".join(drafters.WORD_COLUMNS) + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
        return subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "drafters.py"), "check", str(path)],
                              capture_output=True, text=True)

    def test_the_helper_words_check_refuses_each_wrong_line(self):
        gemma = ("gemma-4-e2b-it", "litert-lm", "published", "2026-12-28", "models/drafters.json", "")
        plain = ("qwen3-0.6b", "litert-lm", "none found", "2026-12-28", "models/drafters.json", "")
        mtp = ("qwen3.5-2b", "llama.cpp", *gemma[2:])
        for row, i, value, why in (
                (gemma, 0, "made-up", "unknown model"),
                (gemma, 1, "made-up", "unknown program"),
                (gemma, 2, "perhaps", "unknown word"),
                (gemma, 3, "", "YYYY-MM-DD"),
                (gemma, 3, "2026-02-30", "YYYY-MM-DD"),
                (gemma, 4, "", "source must be"),
                (gemma, 4, "models/missing.txt", "source must be"),
                (gemma, 2, "none found", "conflicts"),
                (gemma, 2, "other tool only", "conflicts"),
                (mtp, 2, "none found", "conflicts"),
                (plain, 2, "published", "needs a pair"),
                (plain, 2, "did not run here", "needs a note")):
            with self.subTest(row=row, column=drafters.WORD_COLUMNS[i], value=value):
                result = self.check("\t".join((*row[:i], value, *row[i + 1:])))
                self.assertEqual(result.returncode, 1, result)
                self.assertIn(why, result.stderr)
        result = self.check("\t".join(gemma), "\t".join((*gemma[:3], "2026-12-29", *gemma[4:])))
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate pair", result.stderr)

    def test_the_helper_words_check_takes_published_rows_with_a_reason(self):
        result = self.check("qwen3-0.6b\tllama.cpp\tpublished\t2026-12-28\tmodels/drafters.json\tWaiting for the file check.",
                            "qwen3-0.6b\texecutorch\tpublished\t2026-12-28\thttps://github.com/pytorch/executorch\t",
                            "qwen3-0.6b\tcore-ai\tdid not run here\t2026-12-28\tmodels/drafters.json\tThe file could not load.")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("3 model and program pairs", result.stdout)


class Logs(unittest.TestCase):
    def test_quoted_acceptance_is_not_a_measurement(self):
        for suffix in ("", "..."):
            reply = "draft acceptance = 0.5 (1 accepted / 2 generated), mean len = 1.5" + suffix
            self.assertEqual(parsers.drafted(reply), [None])
            text = "BenchmarkInfo:\n] Running single-turn conversation\n" + reply + "\nBenchmarkInfo:\n"
            self.assertEqual(parsers.drafted(text), [None, None])

    def test_what_the_helper_did_is_read_from_the_engines_lines(self):
        one = BLOCK.format(rounds=24, pct="55.6", accepted=40, guessed=72, per_round="2.67")
        two = BLOCK.format(rounds=30, pct="37.8", accepted=34, guessed=90, per_round="2.13")
        first = {"guessedTokens": 72, "acceptedTokens": 40, "acceptedPct": 55.6, "tokensPerRound": 2.67}
        self.assertEqual(parsers.drafted("reply\n" + one), [first])
        self.assertEqual(parsers.drafted(one + two), [first, {"guessedTokens": 90, "acceptedTokens": 34, "acceptedPct": 37.8, "tokensPerRound": 2.13}])
        self.assertEqual(parsers.drafted(one + "BenchmarkInfo:\n  Init Phases (1):\n"), [first, None])
        self.assertEqual(parsers.drafted(LLAMA_ON), [{"guessedTokens": 48, "acceptedTokens": 28, "acceptedPct": 58.3, "tokensPerRound": 2.87}])
        self.assertEqual(parsers.drafted(LLAMA_OFF), [None])

    def test_each_server_pass_has_its_own_counts(self):
        start = "===TWO_PASS pass 1 start 1===\n===TWO_PASS pass 2 start 2===\n===TWO_PASS server log===\n"
        second = LLAMA_ON.replace("task 0", "task 9").replace("28 accepted", "19 accepted")
        self.assertEqual([x["acceptedTokens"] for x in parsers.drafted(start + LLAMA_ON + second)], [28, 19])
        idle = "I slot print_timing: id  0 | task 0 | prompt eval time = 20 ms\n"
        self.assertEqual(parsers.drafted(start + idle + second), [None, parsers.drafted(second)[0]])
        self.assertEqual(parsers.drafter_flags(parsers.drafted(start + second), "on"), ["drafter-did-not-run"])

    def test_a_run_that_did_not_do_what_its_row_asks_is_flagged(self):
        on, off = parsers.drafted(LLAMA_ON), parsers.drafted(LLAMA_OFF)
        self.assertEqual([parsers.drafter_flags(on, "on"), parsers.drafter_flags(off, "off"), parsers.drafter_flags(off, None)], [[], [], []])
        self.assertEqual([parsers.drafter_flags(off, "on"), parsers.drafter_flags(on + off, "on")], [["drafter-did-not-run"]] * 2)
        self.assertEqual([parsers.drafter_flags(on, half) for half in ("off", None)], [["drafter-ran-unasked"]] * 2)

    def test_the_record_says_which_half_it_is(self):
        for runtime, backend, helper in (("litert-lm", "gpu", None), ("llama.cpp", None, "/m/h.gguf"), ("llama.cpp", None, None)):
            for half, want in (("on", True), ("off", False), (None, False)):
                command = run_cell.engine_command(runtime, backend, "/m", "short-chat", "/p", 128, None, None, drafter=half, drafter_dev=helper)[0]
                self.assertEqual(run_cell.guessing_conditions(command), {"speculativeDecoding": want}, command)

    def test_a_phone_pair_does_not_think(self):
        """Qwen3.5 4B thinks in an ordinary row on a phone. In a pair no program does, and the record says so."""
        gguf = "/m/Qwen3.5-4B-Q4_0.gguf"
        for half, thinks in ((None, True), ("off", False), ("on", False)):
            word = str(thinks).lower()
            for runtime, backend, file, two_pass, said in (
                    ("litert-lm", "gpu", "/m/Qwen3.5-4B.litertlm", False, f"--enable_thinking={word}"),
                    ("llama.cpp", None, gguf, False, '"enable_thinking":' + word), ("llama.cpp", None, gguf, True, {True: ".think.http", False: ".nothink.http"}[thinks])):
                with self.subTest(half=half, runtime=runtime, two_pass=two_pass):
                    command = run_cell.engine_command(runtime, backend, file, "short-chat", "/p/short-chat.txt", 128, None, None, two_pass=two_pass, drafter=half)[0]
                    self.assertIn(said, command)
            self.assertIs(run_cell.llama_chat_conditions(gguf, True, bool(half))["thinking"], thinks)
            request = Path(run_cell.two_pass_files("short-chat", gguf, None, bool(half))["request"][0]).read_bytes()
            self.assertIs(json.loads(request.partition(b"\r\n\r\n")[2])["chat_template_kwargs"]["enable_thinking"], thinks)

    def test_the_gate_checks_the_whole_reply(self):
        import cell_gate
        conditions = {"speculativeDecoding": True, "drafter": {"guessedTokens": 1, "passthroughReason": "stopped"}}
        for suffix, code in (("-drafter-on", 1), ("-drafter-adaptive", 0), ("", 0)):
            record = {"runtime": "litert-lm" + suffix, "conditions": conditions, "metrics": {"decodeTokensPerSecond": 10}}
            with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(io.StringIO()) as said:
                path = write(folder, json.dumps(record))
                self.assertEqual(cell_gate.main(["--runs", "1", "--jsonl", path]), code, said.getvalue())
                if code:
                    self.assertIn("drafter-did-not-run", said.getvalue())

    def test_the_runtime_names_the_half_that_was_asked_for(self):
        for half, conditions, flag in (("on", {}, "did-not-run"), ("on", {"speculativeDecoding": False}, "did-not-run"),
                                       ("off", {"speculativeDecoding": True}, "ran-unasked"),
                                       ("off", {"speculativeDecoding": True, "drafter": {"guessedTokens": 3}}, "ran-unasked"),
                                       ("adaptive", {}, "did-not-run")):
            with self.subTest(half=half, conditions=conditions):
                self.assertEqual(run_flags.flags_of({"runtime": "litert-lm-drafter-" + half, "conditions": conditions}), ["drafter-" + flag])

    def test_adaptive_can_be_quiet(self):
        arm = "litert-lm-gpu-drafter-adaptive"
        self.assertEqual(drafter_of(arm), "adaptive")
        self.assertEqual(build_summary.arm_of_record({"runtime": arm, "conditions": {"speculativeDecoding": True}}), arm)
        for drafts in ([None], [{"guessedTokens": 1}], [{"passthroughReason": "plain decode"}]):
            self.assertEqual(parsers.drafter_flags(drafts, "adaptive"), [])
            self.assertEqual(run_flags.flags_of({"runtime": arm, "conditions": {"speculativeDecoding": True, "drafter": drafts[0]}}), [])
        self.assertIsNone(share_of_rows(80, arm, "model", "device", "android", "", "", "", ""))

    def test_every_writers_record_is_held_to_it(self):
        """A record of another program than the Android runners: the flag is read from its fields."""
        did = {"guessedTokens": 9, "acceptedTokens": 3}
        for conditions, want in (({}, []), ({"speculativeDecoding": False}, []), ({"speculativeDecoding": True, "drafter": did}, []),
                                 ({"speculativeDecoding": True}, ["drafter-did-not-run"]),
                                 ({"speculativeDecoding": True, "drafter": {**did, "passthroughReason": "could not stage"}},
                                  ["drafter-did-not-run"]),
                                 ({"speculativeDecoding": True, "drafter": {**did, "passthroughReason":
                                     "MTP drafter state could not be normalized; continuation discarded"}}, []),
                                 ({"speculativeDecoding": True, "drafter": {"file": "h.gguf"}}, ["drafter-did-not-run"]),
                                 ({"speculativeDecoding": False, "drafter": did}, ["drafter-ran-unasked"]), ({"drafter": did}, ["drafter-ran-unasked"])):
            self.assertEqual(run_flags.flags_of({"conditions": conditions}), want)
        self.assertFalse(any(map(run_flags.counts, ("drafter-did-not-run", "drafter-ran-unasked"))))


class Apart(Fixture):
    """Made-up runs of one session: LiteRT-LM on the GPU as ever, the two halves of a pair, the one with a helper 1.6 times as fast, and
    two others on the GPU, one of them in the same state and with the same file, so that the plain rows have a proven fastest number."""

    def setUp(self):
        super().setUp()
        self.results = test_history_page.Results(self.dir)
        did = {"speculativeDecoding": True, "drafter": {"guessedTokens": 90, "acceptedTokens": 45, "acceptedPct": 50.0, "tokensPerRound": 2.5}}
        rows = [("litert-lm-gpu", 50.0, {}), ("litert-lm-gpu-drafter-off", 51.0, {"speculativeDecoding": False}), ("litert-lm-gpu-drafter-on", 80.0, did),
                ("litert-lm-webgpu", 40.0, {}), ("llama.cpp-gpu", 30.0, {})]
        self.sitting = self.results.session("2026-12-20", [(arm, "v0.21.0" if arm.startswith("litert") else "b13368", tps, 1000.0,
                                                            {"task": task, "cold": True, **conditions})
                                                           for task in (TEXT, judge.HEADLINE_TASK) for arm, tps, conditions in rows], run="0001")
        steps = unittest.mock.patch.object(judge, "_first_steps", lambda: judge.prompt_clock.FirstSteps([], judge.pass_state, judge.logical_model))
        steps.start()
        self.addCleanup(steps.stop)
        self.rows = records.read(self.results.path).rows
        self.arms = {arm: judge.arm_row([r for r in self.rows if (r["runtime"], r["task"]) == (arm, TEXT)]) for arm, *_ in rows}

    def test_a_newer_release_in_the_pairs_does_not_age_the_plain_rows(self):
        def marks():
            lines, last, *_ = news.judged_lines(records.read(self.results.path))
            standings.mark_newest(lines, last)
            return {(line["arm"], line["task"]): (line["newest"], line["outdated"]) for line in lines if not drafter_of(line["arm"])}
        before = marks()
        self.results.session("2026-12-21", [("llama.cpp-gpu-drafter-" + half, "b13400", 31.0, 1000.0, {"task": TEXT, "cold": True})
                                            for half in ("off", "on")], run="0002")
        self.assertEqual(marks(), before)

    def test_a_failed_half_is_not_the_plain_row(self):
        folder = Path(self.results.path, "raw", self.sitting)
        row = "litert-lm org/m short-chat backend=gpu"
        (folder / "FAILURES.txt").write_text(f"FAIL {row} drafter=on rc=1\nFAIL {row} rc=1\n")
        (folder / "SKIPPED.txt").write_text(f"SKIP {row} drafter=off reason=no file\n")
        found = records.read(self.results.path)
        self.assertEqual([f["arm"] for f in found.failed], ["litert-lm-gpu-drafter-on", "litert-lm-gpu"])
        self.assertEqual([f["arm"] for f in found.skipped], ["litert-lm-gpu-drafter-off"])

    def test_a_reason_cannot_change_the_half_or_build(self):
        folder = Path(self.results.path, "raw", self.sitting)
        old = "litert-lm-drafter-adaptive m short-chat reason=old (with drafter=adaptive)"
        reason = "reason=missing drafter=on backend=gpu beside=v9 engine-build=v0.21.0-metal"
        metal = "litert-lm m short-chat drafter=off engine-build=v0.21.0-metal"
        lines = ["SKIPPED " + row for row in (old, metal, "litert-lm m short-chat " + reason)]
        (folder / "SKIPPED.txt").write_text("\n".join(lines))
        (folder / "FAILURES.txt").write_text(f"FAIL {metal} {reason}\nFAIL llama.cpp-drafter-on m short-chat drafter=on\n")
        found = records.read(self.results.path)
        arms = ["litert-lm-drafter-adaptive", "litert-lm-metal-drafter-off", "litert-lm"]
        with self.subTest("skips"):
            self.assertEqual([(r["arm"], r["beside"]) for r in found.skipped], [(arm, None) for arm in arms])
        with self.subTest("failures"):
            self.assertEqual([r["arm"] for r in found.failed], [arms[1], "llama.cpp-drafter-on"])
        with self.subTest("not run"):
            self.assertEqual(list(dashboard_job.not_run.skip_lines(lines)), [(arm, "m", "short-chat", None, None) for arm in arms])

    def test_a_lone_half_is_no_pair(self):
        self.assertTrue(judge.has_pair(self.rows))
        for half in ("off", "on"):
            self.assertFalse(judge.has_pair(r for r in self.rows if drafter_of(r["runtime"]) in (None, half)))

    def test_a_pair_uses_the_file_name_on_the_page(self):
        off, on = [next(dict(r) for r in self.rows if drafter_of(r["runtime"]) == half) for half in ("off", "on")]
        off["model_file"] = "m.litertlm"
        on["model_file"] = on["model_id"].replace("/", "_") + "_" + off["model_file"]
        with self.subTest("Android"):
            self.assertTrue(judge.has_pair([off, on]))
            self.assertIn("| 1.57 |", "\n".join(judge.drafter_lines([off, on])))
        with self.subTest("no device"):
            self.assertFalse(judge.has_pair([dict(off, device=""), dict(off, runtime=on["runtime"], device="")]))
        with self.subTest("no file"):
            del off["model_file"], on["model_file"]
            self.assertTrue(judge.has_pair([off, on]))

    @unittest.mock.patch.object(drafters, "load_words", lambda: test_history_page.HELPER_WORDS)
    def test_a_mac_pair_alone_names_its_model_in_the_list_of_helpers(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "helper"))
        folder.rows = [r for r in folder.rows if drafter_of(r["runtime"])]
        for kind, text in (("Markdown", self.helper_markdown(folder)), ("HTML", page.render(news.compute(folder)))):
            with self.subTest(kind=kind):
                table = text.partition("Which models have a helper model")[2]
                self.assertIn("Gemma 4 E2B", table)
                self.assertIn("published (2026-12-28)", table)

    def test_the_files_of_one_model_have_one_name(self):
        with open(Path(judge.ROOT, "results/summary/device-runs.csv"), newline="") as fh:
            row = dict.fromkeys(next(csv.reader(fh)), "")
        row.update(platform="mac", device="Mac16,9", timestamp="2026-12-29T10:00:00Z", campaign="c", task=TEXT, decode_tps="50", cold_run="False",
                   gen_tokens="256", context_tokens="2048", source="x")
        files = (("llama.cpp", "b13368", INSIDE.replace("2B", "9B"), "Qwen3.5-9B-Q4_0.gguf"), ("mlx-vlm", "0.8.6", "mlx-community/Qwen3.5-9B-MLX-4bit", "a" * 40))
        folder = records.Folder("example/results")
        records.add_summary_rows(folder, [dict(row, runtime=f"{program}-drafter-{half}", engine_version=version, model_id=mid, model_file=file)
                                          for program, version, mid, file in files for half in ("off", "on")])
        self.assertEqual({line["model"] for line in standings.build_lines(folder)}, {"Qwen3.5 9B"})

    def test_no_number_pools_the_two(self):
        self.assertEqual({arm: (a["n"], round(a["cold_median"])) for arm, a in self.arms.items()},
                         {"litert-lm-gpu": (3, 50), "litert-lm-gpu-drafter-off": (3, 51), "litert-lm-gpu-drafter-on": (3, 80),
                          "litert-lm-webgpu": (3, 40), "llama.cpp-gpu": (3, 30)})

    def test_a_record_with_a_helper_never_goes_by_the_plain_name(self):
        """Whatever the program that wrote it calls itself."""
        record = self.results.record("litert-lm-gpu", "v0.21.0", 80.0, 1000.0, "2026-12-20T10:00:00Z", speculativeDecoding=True)
        self.assertEqual(build_summary.arm_of_record(record), "litert-lm-gpu-drafter-on")
        self.assertEqual(build_summary.arm_of_record({**record, "runtime": "litert-lm-gpu-drafter-on"}), "litert-lm-gpu-drafter-on")
        self.assertEqual(build_summary.arm_of_record({**record, "conditions": {"speculativeDecoding": False}}), "litert-lm-gpu")
        metal = build_summary.record_arm({**record, "runtime": "litert-lm-drafter-adaptive", "engineArtifact": "gpu_accelerator=metal",
                                          "device": {"systemName": "macOS"}})
        self.assertEqual((drafter_of(metal), plain_arm(metal)), ("adaptive", "litert-lm-metal"))

    def test_metal_halves_match_the_list(self):
        for half in ("on", "off", "adaptive"):
            opts = {"engine-build": "v0.21.0-metal", "drafter": half}
            name = build_summary.record_arm({"runtime": f"litert-lm-drafter-{half}", "engineArtifact": "gpu_accelerator=metal"})
            self.assertEqual(name, render_dashboard.arm_of("mac", "litert-lm", opts))

    def test_swift_failure_leaves_python_records_out(self):
        for suffix, option in (("", ""), ("-drafter-on", " drafter=on")):
            pair = [(arm, dict(runtime=arm + suffix, model={"id": "m"}, task="short-chat", device={"systemName": "macOS"}))
                    for arm in ("litert-lm", "litert-lm-python")]
            line = "FAIL litert-lm m short-chat exit=1" + option
            self.assertEqual(session_check.Check.row_records(line, pair), pair[:1])

    def test_a_metal_gate_line_finds_only_its_half_and_build(self):
        record = {"runtime": "litert-lm-drafter-on", "model": {"id": "m"}, "task": "short-chat", "device": {"systemName": "macOS"}}
        pair = [("one", record), ("two", dict(record, engineArtifact="gpu_accelerator=metal"))]
        line = "GATE_FAIL litert-lm m short-chat drafter=on"
        self.assertEqual(session_check.Check.row_records(line + " engine-build=v0.21.0-metal", pair), pair[1:])
        self.assertEqual(session_check.Check.row_records(line, pair), pair[:1])
        plain = "FAIL litert-lm m short-chat"
        self.assertFalse(session_check.Check.row_records(plain, pair))
        old = "FAIL litert-lm-drafter-on m short-chat reason=old drafter=off engine-build=v0.21.0-metal"
        self.assertEqual(session_check.Check.row_records(old, pair), pair[:1])

    def test_no_order_and_the_difference_is_named(self):
        for one, other, why in (("litert-lm-gpu-drafter-on", "litert-lm-gpu", "helper model that guesses the next tokens"),
                                ("litert-lm-gpu-drafter-on", "litert-lm-gpu-drafter-off", "helper model that guesses the next tokens"),
                                ("litert-lm-gpu-drafter-on", "llama.cpp-gpu", "helper model that guesses the next tokens"),
                                ("litert-lm-gpu-drafter-off", "litert-lm-gpu", "likeliest token each time")):
            for x, y in ((one, other), (other, one)):
                pair = [(arm, self.arms[arm]) for arm in (x, y)]
                self.assertIsNone(judge.order("android", TEXT, *pair))
                self.assertIn(why, judge.order_words("android", TEXT, *pair))

    def test_the_plain_rows_keep_their_rank(self):
        line = {arm: (arm, a) for arm, a in self.arms.items() if arm != "llama.cpp-gpu"}      # its start-up run is another state: no order
        self.assertEqual(judge.ranks("android", TEXT, line), {"litert-lm-gpu": "best"})

    def test_the_tables_show_the_pair_by_itself(self):
        def tables(rows):
            with unittest.mock.patch.object(judge, "load", lambda name: rows if name == "device-runs.csv" else []), \
                    unittest.mock.patch.object(judge, "_raw_file", lambda source: self.raw(source)):
                return judge.generate()
        plain = [r for r in self.rows if "drafter" not in r["runtime"]]
        with_pair, without = tables(self.rows), tables(plain)
        head = "## With and without a helper model\n"
        self.assertNotIn(head, without)
        main, own = with_pair.split(head)
        self.assertEqual(main.strip(), without.replace(judge.END, "").strip())
        lines = [[c.strip() for c in x.strip("|").split("|")] for x in own.splitlines() if "| litert-lm-gpu |" in x]
        self.assertEqual([(x[2], *x[4:11]) for x in lines],
                         [(HELPER_QUESTIONS[task], "51.0", "80.0 (with a helper model, set to on)", "1.57", "50 %", "2.5", count, "—")
                          for task, count in ((TEXT, "256 / 256"), (judge.HEADLINE_TASK, "100 / 100"))])

    @unittest.mock.patch.object(drafters, "load_words", lambda: test_history_page.HELPER_WORDS)
    def test_the_four_new_questions_only_have_helper_tables(self):
        runs = [("litert-lm-gpu-drafter-off", "v0.21.0", 51.0, False), ("litert-lm-gpu-drafter-adaptive", "v0.21.0", 80.0, True),
                ("llama.cpp-gpu", "b13368", 30.0, False)]
        self.results.session("2026-12-21", [(arm, build, speed, 1000.0, {"task": task, "cold": True, "speculativeDecoding": helped})
                                           for task in TEXT_KINDS for arm, build, speed, helped in runs], run="0002")
        folder = records.read(self.results.path)
        data = news.compute(folder)
        self.assertEqual({k[-1] for k in data["pairs"]} & TEXT_KINDS.keys(), TEXT_KINDS.keys())
        self.assertFalse({k[-1] for k in data["tables"]} & TEXT_KINDS.keys())
        shown = page.render(data)
        self.assertEqual(shown.count(f"80.0 <small>{ADAPTIVE_WORDS}</small>"), 4)
        self.assertEqual(shown.count("<td>not looked at yet</td>"), 4)
        with unittest.mock.patch.object(judge, "load", lambda name: folder.rows if name == "device-runs.csv" else []), \
                unittest.mock.patch.object(judge, "_raw_file", self.raw):
            main, pairs = judge.generate().split("## With and without a helper model")
        for task in TEXT_KINDS:
            self.assertNotIn(task, main)
            lines = [line for line in pairs.splitlines() if f"| {HELPER_QUESTIONS[task]} |" in line]
            self.assertEqual(len(lines), 2, lines)
            self.assertTrue(any("| 51.0 | 80.0 (" + ADAPTIVE_WORDS in line for line in lines), lines)
            self.assertTrue(any("| 30.0 | not looked at yet |" in line for line in lines), lines)

    raw = staticmethod(judge._raw_file.__wrapped__)      # without its cache: these files are written anew

    def asked(self):
        """What some helpers' pages ask for, apart from the register, which grows."""
        def pair(count, where="beside", **more):
            return {"helper.gguf": dict(where=where, draftMax=count, **more)}
        table = {"llama.cpp": {**{f"unsloth/Qwen3.5-{size}-MTP-GGUF": pair(6, "inside", model=f"qwen3.5-{size.lower()}") for size in ("2B", "4B", "9B")},
                               "openbmb/MiniCPM5-2B-GGUF": pair(7), "LiquidAI/LFM2.5-2.6B-GGUF": pair(10), "LiquidAI/LFM3-1.7B-GGUF": pair(15)}}
        change = unittest.mock.patch.object(drafters, "load_table", return_value=table)
        change.start()
        self.addCleanup(change.stop)

    def helper_markdown(self, folder):
        with unittest.mock.patch.object(judge, "load", lambda name: folder.rows if name == "device-runs.csv" else []), \
                unittest.mock.patch.object(judge, "_raw_file", self.raw):
            return judge.generate()

    def test_helper_columns_put_the_file_just_before_the_day(self):
        lines = judge.drafter_lines(self.rows)
        self.assertEqual(lines[4], "| device | model | question | program | without tok/s | with tok/s | with ÷ without | "
                         "guesses accepted | tokens a round | tokens written (without / with) | same text | "
                         "first token (ms) (without / with) | peak memory (MiB) (without / with) | file (+ helper) | day |")
        for line in lines[6:8]:
            self.assertEqual(line.count("|"), 16)
            self.assertTrue(line.endswith(f"| `{test_history_page.FILES['litert-lm'][1]}`, helper inside | 2026-12-20 |"), line)

    def test_programs_stand_together_under_the_tracked_name(self):
        rows = [dict(r, runtime=program + "-drafter-off", model_id=repo, model_file=file)
                for r in self.rows if drafter_of(r["runtime"]) == "off"
                for size, mlx in (("E2B", "e2b"), ("12B", "12B"))
                for program, repo, file in [
                    ("mlx-vlm", f"mlx-community/gemma-4-{mlx}-it-4bit", "a" * 40),
                    ("litert-lm", f"litert-community/gemma-4-{size}-it-litert-lm", f"gemma-4-{size}-it.litertlm")]]
        lines = [line.split(" | ")[1:4] for line in judge.drafter_lines(rows) if line.startswith("| ")]
        self.assertEqual(lines[1:], [[name, HELPER_QUESTIONS[task], program]
                                     for name in ("Gemma 4 12B", "Gemma 4 E2B")
                                     for task in (TEXT, judge.HEADLINE_TASK)
                                     for program in ("litert-lm", judge.MLX_VLM_NAME)])

    def test_an_untracked_model_keeps_its_name(self):
        mid = "fixture/Unknown-4bit"
        lines = judge.drafter_lines([dict(r, model_id=mid) for r in self.rows])
        self.assertIn(f"| {judge.logical_model(mid)} |", lines[6])

    def test_both_pages_choose_a_whole_pair(self):
        def run(mode, speed, version="v0.21.0", **settings):
            if mode == "on":
                settings["drafter"] = {"guessedTokens": 10}
            return ("litert-lm-gpu-drafter-" + mode, version, speed, 1000,
                    dict(cold=True, spread=0, speculativeDecoding=mode == "on", **settings))

        pair = [run("off", 30), run("on", 60)]
        cases = {
            "short": [pair, [run("off", 40), run("on", 90)]],
            "new release": [pair, [run("off", 40, "v0.22.0"), run("on", 90, "v0.22.0")]],
            "cache": [pair, [run("off", 40), run("on", 90)]],
            "half at the fixed release": [[run("off", 40, "v0.20.0"), *pair]],
            "label": [[run("off", 40), run("off", 30, "nightly"), run("on", 60, "nightly")]],
            "fit": [pair + [run("off", 10, contextTokens=1024), run("on", 90, contextTokens=1024)]],
            "release": [pair + [run("on", 90, "v0.22.0")]],
            "day": [[run("off", 10), run("on", 40)], pair, [run("on", 90)]],
            "pin": [pair, [run("off", 20, "v0.22.0"), run("on", 90, "v0.22.0")]],
            "length": [pair + [run("off", 10, contextTokens=4096), run("on", 90, contextTokens=4096)]],
            "prompt": [pair + [run("on", 90, promptVersion="other")]],
            "text": [pair + [run("on", 90, way="+text-prompt")]],
            "file": [pair + [run("on", 90, sha="a" * 64)]],
            "unpaired": [[pair[0], run("on", 90, promptVersion="other")]],
        }
        for case, days in cases.items():
            results = test_history_page.Results(os.path.join(self.dir, case))
            for day, rows in enumerate(days, 20):
                results.session(f"2026-12-{day}", rows)
            folder = records.read(results.path)
            later = [r for r in folder.rows if r["timestamp"].startswith("2026-12-21") and drafter_of(r["runtime"]) == "on"]
            if case in ("short", "new release"):
                for r in later[1:]:
                    folder.rows.remove(r)
            if case == "cache":
                for r in later:
                    r["first_ever"] = "True"
            if case == "fit":
                for r in folder.rows:
                    r["prompt_tokens"] = "800"
                    r["gen_tokens"] = "250" if drafter_of(r["runtime"]) == "on" else "200"
            pin = {"pin": "v0.21.0", "half at the fixed release": "v0.20.0"}.get(case)
            with unittest.mock.patch.object(judge, "_pin", return_value=pin):
                md = [line.split(" | ")[4:7] for line in judge.drafter_lines(folder.rows) if "| litert-lm-gpu |" in line]
                words = judge.helper_mode("litert-lm-gpu", "on")
                md = [[word.removesuffix(f" ({words})") for word in cells] for cells in md]
                html = page.render(news.compute(folder)).replace(f" <small>{words}</small>", "")
                shown = re.findall(r'<td class="left">litert-lm-gpu<small>[^<]*</small></td><td>([^<]*)</td><td>([^<]*)</td><td>([^<]*)</td>',
                                   re.sub(r"<sup>\d+</sup>", "", html))
                expected = [("30.0", "—", "—"), ("—", "90.0", "—")] if case == "unpaired" else [("30.0", "60.0", "2.00")]
                if case == "label":
                    md = [[word.rstrip("*") for word in cells] for cells in md]
                if case == "day":
                    self.assertEqual(re.findall(r"Measured (\d+ December 2026)", html), ["21 December 2026"] * 2)
                if case == "unpaired":
                    self.assertIn("—<sup>1</sup>", html)
                    self.assertIn("<li><sup>1</sup> No matching run beside it.</li>", html)
                for name, found in (("markdown", md), ("history", shown)):
                    with self.subTest(case=case, page=name):
                        self.assertCountEqual(map(tuple, found), expected)

    def test_flat_files_have_no_session(self):
        for campaign in ("flat", "raw"):
            rows = [dict(r, campaign=campaign) for r in self.rows if r["task"] == TEXT]
            with self.subTest(campaign=campaign):
                self.assertNotIn("| 51.0 | 80.0 ", "\n".join(judge.drafter_lines(rows)))

    def test_the_revision_and_guesses_are_those_of_the_timed_passes(self):
        rows = [r for r in self.rows if r["task"] == TEXT and drafter_of(r["runtime"])]
        first, second, third = [r for r in rows if drafter_of(r["runtime"]) == "on"]
        for r in (first, second, third):
            path = Path(judge.ROOT, r["source"])
            record = json.loads(path.read_text())
            record["modelRevision"] = "b" * 40
            if r is first:
                record["conditions"]["drafter"].update(acceptedTokens=0, tokensPerRound=1)
                r["decode_tps"] = ""
            path.write_text(json.dumps(record))
        with unittest.mock.patch.object(judge, "_raw_file", self.raw):
            line = next(line for line in judge.drafter_lines(rows) if "| litert-lm-gpu |" in line)
            with self.subTest("revision"):
                self.assertIn("| not one revision |", line)
            with self.subTest("speed"):
                self.assertIn("| 50 % | 2.5 |", line)
            Path(judge.ROOT, second["source"]).unlink()
            self.assertIn("| not one revision | — | — |", "\n".join(judge.drafter_lines(rows)))

    def test_a_rejected_run_can_still_name_its_helper(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "unused"), report={"guessedTokens": 0, "file": "draft.gguf"})
        self.assertIn("| `gemma-4-E2B-it.litertlm` + `draft.gguf` |", self.helper_markdown(folder))

    def test_a_helper_inside_the_model_file_is_named(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "inside"))
        self.assertIn("| `gemma-4-E2B-it.litertlm`, helper inside |", self.helper_markdown(folder))

    def test_only_litert_lm_implies_an_inside_helper_without_a_record_of_its_location(self):
        rows = [r for r in self.rows if drafter_of(r["runtime"])]
        self.assertIn("helper inside", "".join(judge.drafter_lines(rows)))
        rows = [dict(r, runtime=r["runtime"].replace("litert-lm", "mlx-swift"), model_id="fixture/Model-4bit", model_file="a" * 40) for r in rows]
        self.assertNotIn("helper inside", "".join(judge.drafter_lines(rows)))      # a record that forgot to name its helper

    def test_long_input_table_leaves_out_helper_runs(self):
        rows = [dict(r, task="native-benchmark-4096x256") for r in self.rows if drafter_of(r["runtime"]) and r["task"] == TEXT]
        self.assertEqual([r["runtime"] for r in judge.long_input_rows(rows)], [])

    def test_the_pin_is_the_plain_programs(self):
        with unittest.mock.patch.object(judge, "_pin", return_value="v0.21.0") as pin:
            judge.newer_than_pin({"platform": "mac", "runtime": "litert-lm-drafter-on", "engine_version": "v0.22.0"})
            pin.assert_called_once_with("mac", "litert-lm")

    def test_helper_columns_use_the_printed_first_token_and_peak(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "helper"))
        main, pair = self.helper_markdown(folder).split("## With and without a helper model", 1)
        self.assertIn("| 160.0 | 975.0 |", main)
        self.assertIn("| first token (ms) (without / with) | peak memory (MiB) (without / with) |", pair)
        self.assertIn("| 160.0 / 205.0 | 1240 / 1480 |", pair)

    def test_mac_helper_memory_needs_a_footprint(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "resident"))
        for r in folder.rows:
            if drafter_of(r["runtime"]) == "on":
                r.update(mem_footprint_peak_mb="", mem_footprint_median_mb="", mem_resident_peak_mb="777")
        self.assertIn("| 160.0 / 205.0 | 1240 / — |", self.helper_markdown(folder))
        self.assertIn("<td>160 / 205</td><td>1,240 / —</td>", page.render(news.compute(folder)))

    def test_helper_columns_show_missing_readings(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "helper"), missing=True)
        self.assertIn("| 160.0 / — (first token not timed) | 1240 / — |", self.helper_markdown(folder))

    def test_helper_columns_name_an_estimate_in_both_pages(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "helper"))
        for r in folder.rows:
            if drafter_of(r["runtime"]) == "on":
                r.update(ttft_how="estimate", ttft_least_ms="190", ttft_most_ms="235")
        self.assertIn("| 160.0 / 205.0 (estimate) |", self.helper_markdown(folder))
        with unittest.mock.patch.object(judge, "_raw_file", self.raw):
            self.assertIn("<td>160 / 205 (estimate)</td>", page.render(news.compute(folder)))

    def test_a_first_text_that_came_with_the_end_of_the_reply(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "helper"))
        for r in folder.rows:
            if drafter_of(r["runtime"]) == "on":
                r.update(ttft_ms="", first_step_ms="", first_step_max_ms="", ttft_left_out="first text held back: it came 255 average reply steps after the prompt")
        self.assertIn("| 160.0 / — (first text held back) |", self.helper_markdown(folder))
        with unittest.mock.patch.object(judge, "_raw_file", self.raw):
            self.assertIn("<td>160 / — (first text held back)</td>", page.render(news.compute(folder)))

    def test_helper_that_never_guessed_says_none_used(self):
        for n, (mode, report) in enumerate((("adaptive", {"guessedTokens": 0, "acceptedTokens": 0}),
                                            ("adaptive", {"passthroughReason": "no-draft"}),
                                            ("on", {"guessedTokens": 0, "acceptedTokens": 0}))):
            with self.subTest(mode=mode, report=report):
                folder = test_history_page.helper_example(os.path.join(self.dir, f"unused-{n}"), mode=mode, report=report)
                self.assertIn("| none used | — |", self.helper_markdown(folder))

    @unittest.mock.patch.object(drafters, "load_words", lambda: test_history_page.HELPER_WORDS)
    def test_helper_words_follow_the_pairs_and_name_unchecked_programs(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "helper"))
        _, after = self.helper_markdown(folder).split("## With and without a helper model", 1)
        pair, table = after.split("## Which models have a helper model", 1)
        self.assertIn("| 59.8 | other tool only (2026-12-28) |", pair)
        self.assertIn("| 45.0 | none found (2026-12-28) |", pair)
        self.assertIn("| model | LiteRT-LM | MLX | mlx-vlm | llama.cpp |", table)
        self.assertIn("| Gemma 4 E2B | published (2026-12-28) | other tool only (2026-12-28) | "
                      "published (2026-12-28) | not looked at yet |", table)
        self.assertEqual(sum(line.startswith("| Gemma 4 E2B |") for line in table.splitlines()), 1)

    @unittest.mock.patch.object(drafters, "load_words", lambda: test_history_page.HELPER_WORDS)
    def test_without_a_pair_no_table_names_a_helper(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "helper"))
        folder.rows = [r for r in folder.rows if r["task"] == "short-chat"]
        markdown = self.helper_markdown(folder)
        self.assertIn("Gemma 4 E2B", markdown)
        self.assertNotIn("## With and without a helper model", markdown)
        self.assertNotIn("## Which models have a helper model", markdown)

    @unittest.mock.patch.object(drafters, "load_languages", lambda: test_history_page.CARD_LANGUAGES)
    def test_card_notes_name_each_model_once_only_under_a_japanese_table(self):
        models = ("minicpm5-2b", "k2-horizon-7b", "gemma-4-e2b-it", "lfm3-1.7b", "qwen3-0.6b")
        rows = [dict(r, model_id=drafters.tracked_models()[mid]["base"], model_file="")
                for r in self.rows if drafter_of(r["runtime"]) == "off" and r["task"] == TEXT for mid in models]
        self.assertFalse(any(line.startswith("The model card") for line in judge.drafter_lines(rows)))
        lines = judge.drafter_lines([dict(r, task=JAPANESE_TASK) for r in rows])
        self.assertEqual([line for line in lines if line.startswith("The model card")],
                         ["The model cards for K2 Horizon 7B and MiniCPM5-2B list languages but not Japanese.",
                          "The model card for Gemma 4 E2B does not name the languages it writes."])

    def test_guides_explain_adaptive_mode_and_peak_memory(self):
        for path in ("docs/cloud-week.md", "matrices/README.md"):
            words = Path(ROOT, path).read_text()
            self.assertIn("the program decides when to use the helper", words)
            self.assertNotIn("the program uses the helper only while it helps", words)
        section = Path(ROOT, "docs/helper-models.md").read_text().split("## Read one question at a time")[1].split("##")[0]
        self.assertIn("The page also shows the peak memory of both runs in MB, first without the helper.", section)

    def test_the_same_helper_notes_stand_under_both_tables(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "helper"))
        markdown, shown = self.helper_markdown(folder), page.render(news.compute(folder))
        for note in ("“Without” is the same model file with the helper switched off or its separate file left out.",
                     "The words of the four questions were fixed on 2026-12-28, before any program was timed with them (prompts/text-kinds.md)."):
            self.assertIn(f"\n{note}\n", markdown)
            self.assertIn(f"<p>{page.esc(note)}</p>", shown)
        left_out = judge.helper_left_out()
        self.assertEqual([line.split(":")[0] for line in left_out],
                         ["Tool calls", "Changes to a given program", "Facts picked out of a text",
                          "mlx-lm", "ExecuTorch", "ONNX Runtime GenAI", "Core AI"])
        self.assertIn(f"\n{judge.HELPER_LEFT_OUT}:\n\n" + "\n".join(f"- {line}" for line in left_out) + "\n", markdown)
        self.assertIn(f"<details><summary>{judge.HELPER_LEFT_OUT}</summary><ul>" + "".join(f"<li>{page.esc(line)}</li>" for line in left_out), shown)

    def test_python_helper_notes(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "helper"), mode="adaptive")
        folder.rows = [dict(r, runtime=r["runtime"].replace("litert-lm", "litert-lm-python"))
                       for r in folder.rows if r["runtime"].startswith("litert-lm")]
        for text in (page.render(news.compute(folder)), "\n".join(judge.drafter_lines(folder.rows))):
            for words in ("litert-lm-python", "helper inside", "LiteRT-LM has speculative decoding set to adaptive",
                          "It counts the first step too"):
                with self.subTest(words=words):
                    self.assertTrue(words in text)

    def test_the_settings_name_the_litert_modes_that_ran(self):
        folder = test_history_page.helper_example(os.path.join(self.dir, "helper"), mode="adaptive")
        for modes in (("adaptive",), ("on", "adaptive")):
            if "on" in modes:
                folder.rows += [dict(r, runtime="litert-lm-drafter-on") for r in folder.rows if drafter_of(r["runtime"]) == "adaptive"]
            for text in (page.render(news.compute(folder)), "\n".join(judge.drafter_lines(folder.rows))):
                with self.subTest(modes=modes):
                    note = re.search(r"LiteRT-LM has speculative decoding [^.<]+", text)[0]
                    self.assertIn("adaptive", note)
                    self.assertEqual(" on" in note, "on" in modes)

    def test_the_settings_line_names_the_programs_of_the_table(self):
        table = {"mlx-vlm": {"mlx-community/gemma-4-e2b-it-4bit": {"a/helper": {"blockSize": 6}}, "mlx-community/gemma-4-31b-it-4bit": {"a/helper": {"blockSize": 6}},
                             "mlx-community/gemma-4-e4b-it-4bit": {"a/helper": {"blockSize": 4}}, "mlx-community/Qwen3.8-27B-4bit": {"a/helper": {}}}}
        with unittest.mock.patch.object(judge.drafters, "load_table", return_value=table):
            said = judge.helper_settings({"mlx-vlm"})
            self.assertIn("3 guesses with --draft-block-size 4 for Gemma 4 E4B", said)
            self.assertIn("5 guesses with --draft-block-size 6 for Gemma 4 31B, Gemma 4 E2B", said)
            self.assertIn("mlx-vlm sets the number of guesses a round itself, up to what the helper’s page asks for (", said)
            self.assertNotIn("LiteRT-LM", said)
        with unittest.mock.patch.object(judge.drafters, "load_table", return_value={"mlx-vlm": {}}):
            self.assertNotIn("--draft-block-size", judge.helper_settings({"mlx-vlm"}))
        folder = records.read(self.results.path)
        for text in (page.render(news.compute(folder)), "\n".join(judge.drafter_lines(folder.rows))):
            line, = set(re.findall(r"All questions ran with the same settings\.[^\n<]*", text))
            self.assertIn("LiteRT-LM has speculative decoding on", line)
            self.assertNotIn("mlx-vlm", line)
            self.assertIn("It counts the first step too", text)
        self.assertIn("llama.cpp can use a helper model too.", judge.helper_notes({"litert-lm"})[-2])
        self.assertNotIn("can use a helper model too", " ".join(judge.helper_notes({"llama.cpp"})))

    def test_both_tables_give_the_middle_counts_and_compare_every_whole_reply(self):
        reply = "On-device AI can process information on a phone. It keeps photos and other private files on that device."
        for source in sorted(Path(self.results.path, "raw", self.sitting, "app-path-android").glob("*drafter*.json")):
            record = json.loads(source.read_text(encoding="utf-8"))
            run = int(source.stem.rsplit("run", 1)[1])
            count = {1: 199, 2: 124, 3: 120}[run]
            record["metrics"]["generatedTokenCount"] = count
            on = drafter_of(record["runtime"]) == "on"
            if on and run == 1 and record["task"] == TEXT:
                record["decodedText"] = reply + " It also works offline."
            else:
                record["decodedText"] = reply
            source.write_text(json.dumps(record), encoding="utf-8")
        folder = records.read(self.results.path)
        with unittest.mock.patch.object(judge, "_raw_file", self.raw):
            markdown = "\n".join(judge.drafter_lines(folder.rows))
            shown = page.render(news.compute(folder))
        self.assertIn("| " + " | ".join(judge.HELPER_COLUMNS) + " |", markdown)
        for task, same in ((TEXT, "no"), (judge.HEADLINE_TASK, "yes")):
            line, = [line for line in markdown.splitlines() if f"| {HELPER_QUESTIONS[task]} |" in line]
            self.assertIn(f"| 50 % | 2.5 | 124 / 124 | {same} |", line)
            anchor = page.task_anchor(self.rows[0]["device"], "GPU", task)
            table = shown.split(f'id="{anchor}"', 1)[1].split(page.HELPER, 1)[1].split("</table>", 1)[0]
            self.assertIn(f"<td>50\u00a0%</td><td>2.5</td><td>124 / 124</td><td>{same}</td>", table)
        self.assertIn("from the prompt to the end of the reply", judge.HELPER_MEMORY)
        self.assertIn(judge.HELPER_TEXT_NOTE, markdown)
        self.assertIn(judge.HELPER_TEXT_NOTE, shown)

    def test_mlx_lm_memory_in_the_tables(self):
        results = test_history_page.Results(os.path.join(self.dir, "mlx-lm"))
        mac = {"modelIdentifier": "Mac16,9", "systemName": "macOS", "systemVersion": "27.0", "ddp": None}
        with unittest.mock.patch.dict(test_history_page.FILES, {arm: (MLX_TARGET, "", "4bit") for arm in ("mlx-lm", "mlx-swift")}):
            results.session("2026-12-21", [(arm, version, 51, 1000, {"task": "short-chat"})
                                           for arm, version in (("mlx-lm", "0.32.5"), ("mlx-swift", "0.33.0"))],
                            phone=mac, device="this-mac")
        for path in Path(results.path, "raw").glob("*/*/*_mlx-lm_*.json"):
            record = json.loads(path.read_text())
            m = record["metrics"]
            del m["memoryMedianResidentMB"], m["memoryPeakResidentMB"]
            m.update(memoryPeakAllocatedMB=1500, memoryMedianMB=1620, memoryPeakDuringDecodeMB=1780, memoryLifetimePeakMB=2100)
            path.write_text(json.dumps(record))
        results.summary()
        folder = records.read(results.path)
        with unittest.mock.patch.object(judge, "load", lambda name: folder.rows if name == "device-runs.csv" else []), \
                unittest.mock.patch.object(judge, "_raw_file", self.raw):
            main = judge.generate()
            self.assertIn("| 1620.0 |", next(line for line in main.splitlines() if "mlx-lm" in line and MLX_TARGET in line))
            self.assertIn(">1,780</a>", page.render(news.compute(folder)))
        cells = write(self.dir, f"mac mlx-lm {MLX_TARGET} short-chat runs=3")
        today = datetime.date(2026, 12, 21)
        rows, _ = render_dashboard.build(cells, os.path.join(self.dir, "schedule.json"), 10, today,
                                         summary_csv=os.path.join(results.path, "summary/device-runs.csv"), raw_dirs=[folder.raw])
        row, = rows
        self.assertEqual((row["mem_mb"], row["mem_peak_mb"], row["mem_peak_since_start_mb"]), (1620, 1780, 2100))
        self.assertIn("| 1620 | 1780 |", render_dashboard.render_md(rows, cells, 10, today))

    def test_mac_llama_server_rates_already_count_the_steps_after_the_first(self):
        rec = {"task": TEXT, "device": {"systemName": "macOS"},
               "metrics": {"generatedTokenCount": 64, "decodeTokensPerSecond": 8, "decodeTokensPerSecondWallClock": 7.875,
                           "stopReason": "length"}}
        self.assertTrue(build_summary.reply_counts_first_token(dict(rec, runtime="llama.cpp")))
        for half in ("on", "off"):
            self.assertFalse(build_summary.reply_counts_first_token(dict(rec, runtime="llama.cpp-drafter-" + half)))

    def test_mac_inside_is_named_once_on_both_pages_even_when_no_guess_ran(self):
        self.asked()
        name = "unknown.gguf"
        mapping = {("other/weights", name): "qwen3.5-2b"}
        for guesses in (0, 10):
            results = test_history_page.Results(os.path.join(self.dir, f"inside-{guesses}"))
            mac = {"modelIdentifier": "Mac16,9", "systemName": "macOS", "systemVersion": "27.0", "ddp": None}
            results.session("2026-12-21", [("llama.cpp-drafter-" + half, "b13368", 55, 1000,
                            dict(task=TEXT, program="llama-server", passState="after a full pass", source=("other/weights/unknown", name),
                                 speculativeDecoding=half == "on", drafter=dict(where="inside", guessedTokens=guesses if half == "on" else 0)))
                            for half in ("on", "off")], phone=mac, device="this-mac")
            folder = records.read(results.path)
            with unittest.mock.patch.object(drafters, "inside_models", return_value=mapping):
                markdown, data = self.helper_markdown(folder), news.compute(folder)
            self.assertIn("| Qwen3.5 2B |", markdown)
            self.assertEqual({row["model"] for rows in data["pairs"].values() for row in rows}, {"Qwen3.5 2B"})
            for words in (markdown, page.render(data)):
                self.assertIn(name + ", helper inside", words.replace("`", ""))
                self.assertNotIn(name + " + ", words.replace("`", ""))
                self.assertIn("6 for Qwen3.5 2B, Qwen3.5 4B, Qwen3.5 9B with the helper in the model file", words)
                self.assertIn("7 for MiniCPM5-2B", words)

    def test_a_shared_repository_names_the_models_of_its_files(self):
        table = {"llama.cpp": {"org/files": {"a.gguf": dict(where="beside", draftMax=7, targets=["one.gguf"]),
                                             "b.gguf": dict(where="beside", draftMax=10, targets=["two.gguf"])},
                               "org/Maker_Two-GGUF": {"b.gguf": dict(where="beside", draftMax=10)}}}
        known = {("org/files", "one.gguf"): "minicpm5-2b", ("org/files", "two.gguf"): "lfm2.5-2.6b", ("org/Maker_Two-GGUF", "b.gguf"): "lfm2.5-2.6b"}
        with unittest.mock.patch.object(drafters, "load_table", return_value=table), \
                unittest.mock.patch.object(drafters, "tracked_id", side_effect=lambda repo, file="": known[repo, file]):
            self.assertIn("(7 for MiniCPM5-2B; 10 for LFM2.5-2.6B)", judge.helper_settings({"llama.cpp"}))

    def test_mac_llama_numbers_only_in_the_helper_table(self):
        self.asked()
        results = test_history_page.Results(os.path.join(self.dir, "server"))
        mac = {"modelIdentifier": "Mac16,9", "systemName": "macOS", "systemVersion": "27.0", "ddp": None}
        helper = dict(guessedTokens=55, acceptedTokens=44, tokensPerRound=3.32, repo="org/model", file="mtp.gguf")
        for day in ("20", "21"):
            results.session("2026-12-" + day, [("llama.cpp" + suffix, "b13368", speed, 1000,
                            dict(task=task, program="llama-server", passState="after a full pass", **opts))
                            for task in (TEXT, "short-chat-code-gen256") for suffix, speed, opts in (
                                ("-drafter-on", 87, dict(speculativeDecoding=True, drafter=helper)),
                                ("-drafter-off", 53, dict(speculativeDecoding=False)))],
                            phone=mac, device="this-mac")
        folder = records.read(results.path)
        markdown = self.helper_markdown(folder)
        main, pairs = markdown.split("## With and without a helper model")
        self.assertEqual(pairs.count("| llama.cpp | 53.0 | 87.0 |"), 2)
        data = news.compute(folder)
        self.assertFalse(data["tables"])
        self.assertEqual(data["changes"], news.changes({}, data["last"]))
        shown = page.render(data)
        self.assertEqual(shown.count("<td>53.0</td><td>87.0</td>"), 2)
        for rows in data["pairs"].values():
            shown = shown.replace(page.drafter_table(data, rows), "")
        for other in (main, shown):
            for number in ("53.0", "87.0"):
                self.assertNotIn(number, other)
        for words in (pairs, page.render(data)):
            for phrase in ("llama-server, outside the app", "at most 3 guesses", "7 for MiniCPM5-2B", "10 for LFM2.5-2.6B",
                           "15 for LFM3-1.7B", "org/model/mtp.gguf"):
                self.assertIn(phrase, words)
        self.assertNotIn("outside the app", " ".join(judge.helper_notes({"llama.cpp"})))

    def test_mlx_vlm_speeds_have_their_own_name_on_both_pages(self):
        results = test_history_page.Results(os.path.join(self.dir, "mlx-vlm"))
        mac = {"modelIdentifier": "Mac16,9", "systemName": "macOS", "systemVersion": "27.0", "ddp": None}
        arm, label = "mlx-vlm", "mlx-vlm (runs on MLX)"
        helper = {"guessedTokens": 4, "acceptedTokens": 3, "tokensPerRound": 2.5, "repo": MLX_HELPER}
        runs = [(arm + "-drafter-off", "0.8.6", 51, 1000, {"speculativeDecoding": False}),
                (arm + "-drafter-on", "0.8.6", 80, 1000, {"speculativeDecoding": True, "drafter": helper}),
                ("mlx-swift", "0.33.0", 40, 1000, {})]
        task = next(iter(TEXT_KINDS))
        revision = "aB" * 20
        with unittest.mock.patch.dict(test_history_page.FILES, {arm: (MLX_TARGET, f"cache/snapshots/{revision}", "4bit")}):
            results.session("2026-12-21", [(a, v, tps, p, {"task": t, **c})
                                           for t in (TEXT, task) for a, v, tps, p, c in runs],
                            phone=mac, device="this-mac")
        for path in Path(results.path, "raw").glob("*/*/*_mlx-vlm-*.json"):
            record = json.loads(path.read_text())
            m = record["metrics"]
            del m["memoryMedianResidentMB"], m["memoryPeakResidentMB"]
            m.update(memoryPeakAllocatedMB=1500, memoryMedianMB=975,
                     memoryPeakDuringDecodeMB=1480 if record["conditions"]["speculativeDecoding"] else 1240)
            path.write_text(json.dumps(record))
        folder = records.read(results.path)
        with unittest.mock.patch.object(judge, "load", lambda name: folder.rows if name == "device-runs.csv" else []), \
                unittest.mock.patch.object(judge, "_raw_file", self.raw):
            main, pairs = judge.generate().split("## With and without a helper model")
        self.assertNotIn(arm, main)
        lines = [line for line in pairs.splitlines() if f"| {label} |" in line]
        self.assertEqual(len(lines), 2)
        for line in lines:
            self.assertIn(f"| `{MLX_TARGET}` + `{MLX_HELPER}` |", line)
            self.assertIn("| 50.8 | 79.7 | 1.57 |", line)       # 51 and 80 count 256 tokens for 255 steps
            self.assertIn("| 75 % | 2.5 |", line)
            self.assertIn("| 1240 / 1480 |", line)
        self.assertNotIn(arm, judge.SECOND_FORMS)
        data = news.compute(folder)
        self.assertFalse(any(arm in line["arm"] for rows in data["tables"].values() for row in rows for line in row["cells"].values()))
        self.assertEqual({line["arm"] for rows in data["pairs"].values() for row in rows for line in row["cells"].values()
                          if arm in line["arm"]}, {arm + "-drafter-off", arm + "-drafter-on"})
        shown = page.render(data)
        self.assertEqual(shown.count(f'<td class="left">{label}<small>{MLX_TARGET} + {MLX_HELPER}</small></td>'), 2)
        self.assertEqual(shown.count("<td>1,240 / 1,480</td>"), 2)
        self.assertIn(f"\n{judge.HELPER_MEMORY}\n", pairs)
        self.assertIn(f"<p>{page.esc(judge.HELPER_MEMORY)}</p>", shown)
        self.assertIn("<td>50.8</td><td>79.7</td>", shown)

    def test_the_page_gives_the_pair_a_table_of_its_own(self):
        """Every table of the plain rows, the first ones too, reads as if the pair had never run."""
        everything = news.compute(records.read(self.results.path))
        arms = {name: sorted(line["arm"] for rows in everything[name].values() for row in rows for line in row["cells"].values()) for name in ("tables", "pairs")}
        self.assertEqual(arms, {"tables": sorted(2 * ["litert-lm-gpu", "litert-lm-webgpu", "llama.cpp-gpu"]),
                                "pairs": sorted(2 * ["litert-lm-gpu-drafter-off", "litert-lm-gpu-drafter-on"])})
        shown = page.render(everything)
        blocks = [f"<p><b>With and without a helper model.</b> {page.HELPER}</p>{page.drafter_table(everything, rows)}" for rows in everything["pairs"].values()]
        self.assertEqual([shown.count(block) for block in blocks], [1, 1])
        self.assertTrue(all(page.HELPER in block and "51.0" in block and "80.0" in block for block in blocks))
        anchors = re.findall(r' id="([^"]*)"', shown)
        self.assertEqual(len(anchors), len(set(anchors)))       # each row's commands and runs are found by its own
        for block in blocks:
            shown = shown.replace(block, "")
        # Keep the record paths in the profile commands identical.
        full = os.path.join(self.dir, "full")
        os.rename(self.results.path, full)
        shutil.copytree(full, self.results.path, ignore=lambda folder, names: [n for n in names if "drafter" in n])
        alone = page.render(news.compute(records.read(self.results.path)))
        self.assertGreater(len(records.read(full).rows), len(records.read(self.results.path).rows))
        # The shared notes now describe the helper runs too. Compare all tables and their local notes.
        said = [text.split('<section id="meaning">')[0] for text in (shown, alone)]
        self.assertEqual(*said)
        self.assertNotIn(page.HELPER, said[0])

    def test_the_page_of_a_pair_alone(self):
        """A device on which nothing but the pair ran still has its section."""
        results = test_history_page.Results(os.path.join(self.dir, "alone"))
        results.session("2026-12-20", [(arm, "v0.21.0", tps, 1000.0, {"task": TEXT, "cold": True, "speculativeDecoding": tps > 60, **({"drafter": {"guessedTokens": 9}} if tps > 60 else {})})
                                       for arm, tps in (("litert-lm-gpu-drafter-off", 51.0), ("litert-lm-gpu-drafter-on", 80.0))], run="0001")
        shown = page.render(news.compute(records.read(results.path)))
        self.assertEqual(shown.count("<b>With and without a helper model.</b>"), 1)
        self.assertIn("80.0", shown)

    def test_a_lowered_cpu_clock_is_judged_as_on_the_plain_row(self):
        """The model runs on the GPU in both halves of a pair: a fall of the CPU's clock leaves their runs in."""
        for arm in ("litert-lm-gpu", "litert-lm-gpu-drafter-off", "litert-lm-gpu-drafter-on"):
            cell = {"arm": arm, "status": "measured", "cpu_capped_counted": "2/3", "cpu_capped_counted_max_drop": 30.0, "platform": "android", "task": "short-chat"}
            self.assertIn("accelerator arm", render_dashboard.cap_mark(cell))
            self.assertFalse(render_dashboard._is_deep_cpu_cap_counted(cell))
            self.assertIn("1 with runs cpu-capped on an accelerator arm", render_dashboard.cap_marked_text([cell]))
            self.assertIn("another processor", standings.cap_text({"arm": arm, "capped": (2, 30.0, False), "rows": [1, 2, 3],
                                                                           "runs": [{"capped": True}, {"capped": True}, {"capped": False}]}))
            folder = os.path.join(self.dir, arm, "app-path-android")
            os.makedirs(folder)
            ran = {"speculativeDecoding": True, "drafter": {"guessedTokens": 9}} if arm.endswith("-on") else {}
            record = self.results.record(arm, "v0.21.0", 50.0, 1000.0, "2026-12-20T10:00:00Z", protocolFlags=["cpu-capped"], **ran)
            with open(os.path.join(folder, "0.json"), "w", encoding="utf-8") as fh:
                json.dump(record, fh)
            row, = longctx_ab_report.load(os.path.dirname(folder), record["task"])
            self.assertEqual((row["decode"], row["flags"]), (50.0, ["◇cpu-capped"]))
        cpu = {"arm": "litert-lm-cpu", "status": "measured", "cpu_capped_counted": "2/3", "cpu_capped_counted_max_drop": 30.0, "platform": "android", "task": "short-chat"}
        self.assertNotIn("accelerator arm", render_dashboard.cap_mark(cpu))


if __name__ == "__main__":
    unittest.main()

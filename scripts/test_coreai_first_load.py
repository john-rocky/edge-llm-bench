#!/usr/bin/env python3
"""Run the Mac matrix with a stand-in yardstick and Core AI cache, even on Linux."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

RUNNER = Path(__file__).with_name("bench_matrix_mac.sh")
STOCK = "core-ai/qwen3-0.6b-stock-ctx2048"
GPU = "core-ai/qwen3-0.6b-gpu"
TEXT = "long-context-1024-gen256"
CHAT = "short-chat"
PROGRAM = r'''#!%s
import json, os, sys, time
from pathlib import Path
root = Path(os.environ["WORK"])
if sys.argv[1] == "version":
    (root / "version").touch()
    print("flavor=xcodebuild")
    sys.exit()
args = dict(zip(sys.argv[2::2], sys.argv[3::2]))
mid, runs = args["--model-id"], int(args["--runs"])
copy = Path(json.loads(os.environ["COPIES"])[mid])
with (root / "calls").open("a") as f:
    print(json.dumps([mid, runs, args["--task"], args["--output"], os.environ["HOME"]]), file=f)
with open(args["--output"], "a") as f:
    for _ in range(runs):
        print(json.dumps({"task": args["--task"]}), file=f)
mode = os.environ.get("MODE") if mid.endswith("2048") else ""
if mode == "error":
    sys.exit("error: " + os.environ["HOME"] + "/bad " + "x" * 256)
old = copy.exists() and (copy / "options/compiled").read_text() == "old"
if mode == "partial":
    copy.mkdir(parents=True)
if mode in ("both", "partial", "slow") or (mode == "old" and old) or (mode == "measured" and runs > 1):
    print('loadFailed("[warmup] nilError")', flush=True)
    if mode == "slow":
        time.sleep(4)
    print("end\n" * 8)
    sys.exit(1)
if not copy.exists():
    (copy / "options").mkdir(parents=True)
    (copy / "options/compiled").write_text("new")
'''


class FirstLoad(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.ys = self.home / "yardstick"
        self.notes = self.home / ".cache/edge-llm-bench/coreai-loads.tsv"
        self.cache = self.home / "Library/Caches/coreai-cache"
        self.models = self.home / "exports"
        self.copies = {}
        for mid, folder, byte in [(STOCK, "stock_qwen3_0_6b_ctx2048", b"a"), (GPU, "qwen3_0_6b_gpu", b"b")]:
            bundle = self.models / folder
            (bundle / "m.aimodel").mkdir(parents=True)
            (bundle / "metadata.json").write_text('{"assets":{"main":"m.aimodel"}}')
            digest = byte * 32
            (bundle / "m.aimodel/main.hash").write_bytes(digest)
            self.copies[mid] = str(self.cache / "26A1/yardstick" / digest.hex())
        self.copy = Path(self.copies[STOCK])
        for path, text in [(self.ys, PROGRAM % sys.executable),
                           (self.home / "ps", "#!/bin/sh\ncase \"$*\" in *pcpu*) echo '0 1 0 idle' ;; *) echo 'S idle' ;; esac\n"),
                           (self.home / "sw_vers", '#!/bin/sh\n[ "$1" = -buildVersion ] && echo 26A1 || echo macOS\n')]:
            path.write_text(text)
            path.chmod(0o755)
        self.env = dict(HOME=str(self.home), WORK=str(self.home), TMPDIR=str(self.home),
                        PATH=f"{self.home}:{os.environ['PATH']}", YS_BIN=str(self.ys), BASE_COOLDOWN="0",
                        BENCH_COREAI_MODELS_DIR=str(self.models), BENCH_LITERT_CACHE_DIR=str(self.home),
                        BENCH_LEG_MARK="0", GATE_RETRY="0", GUARD_WAIT="0", PYTHONDONTWRITEBYTECODE="1")
        self.calls = self.home / "calls"

    def old(self, copy=None):
        copy = copy or self.copy
        (copy / "options").mkdir(parents=True)
        asset = copy / "options/compiled"
        asset.write_text("old")
        for p in (copy, asset.parent, asset):
            os.utime(p, (1, 1))
        return asset

    def rows(self, *rows, dry=False, **env):
        cells = self.home / "m.cells"
        cells.write_text("".join(f"mac core-ai {mid} {task} runs=4 context-tokens=2048"
                                 + (" backend=ane" if mid == STOCK else "") + "\n"
                                 for mid, task in rows or [(STOCK, TEXT)]))
        self.out = self.home / "records"
        self.calls.unlink(missing_ok=True)
        command = ["bash", str(RUNNER), "run", str(cells)] + (["--dry-run"] if dry else [])
        done = subprocess.run(command, env={**self.env, "COPIES": json.dumps(self.copies),
                                           "BENCH_OUT_DIR": str(self.out), **env},
                              capture_output=True, text=True, timeout=120)
        self.log = done.stdout + done.stderr
        self.assertEqual(done.returncode, 0, self.log)
        self.launches = [json.loads(line) for line in self.calls.read_text().splitlines()] if self.calls.exists() else []
        for _, runs, task, path, _ in self.launches:
            if runs == 1:
                self.assertEqual(task, CHAT)
                self.assertNotIn(self.out, Path(path).parents)
                self.assertFalse(Path(path).exists())
        return [row[1] for row in self.launches]

    def again(self, **env):
        return self.rows(FORCE="1", **env)

    def failures(self):
        return (self.out / "FAILURES.txt").read_text().splitlines()

    def test_old_copy_can_work_and_stays_trusted(self):
        asset = self.old()
        self.assertEqual(self.rows(), [1, 4], self.log)
        self.assertIn("older than the program", self.log)
        self.assertEqual(asset.read_text(), "old")
        self.assertIn(self.copy.name, self.notes.read_text())
        self.assertEqual(self.again(), [4], self.log)

    def test_set_aside_only_this_copy_and_retry_once(self):
        self.old()
        others = [Path(self.copies[GPU]), self.cache / "26A1/other" / self.copy.name,
                  self.cache / "26A2/yardstick" / self.copy.name]
        keep = [self.old(p) for p in others]
        self.assertEqual(self.rows(MODE="old"), [1, 1, 4], self.log)
        aside, = self.copy.parent.glob(self.copy.name + ".set-aside-*")
        self.assertRegex(aside.name, r"\.set-aside-\d{8}-\d{6}$")
        self.assertIn(aside.name, self.log)
        for asset in keep + [aside / "options/compiled"]:
            self.assertEqual(asset.read_text(), "old")
        self.assertEqual(self.again(), [4])

    def test_both_fail_skip_later_row_and_continue(self):
        self.old()
        self.assertEqual(self.rows((STOCK, TEXT), (GPU, CHAT), (STOCK, CHAT), MODE="both"), [1, 1, 1, 4], self.log)
        self.assertEqual([r[0] for r in self.launches], [STOCK, STOCK, GPU, GPU])
        first, second = self.failures()
        self.assertTrue(first.startswith(f"FAIL core-ai {STOCK} {TEXT} (first load, exit 1): "))
        self.assertIn("[warmup] nilError", first)
        self.assertIn("after", first)
        self.assertIn(first.replace(TEXT, CHAT), second)
        self.assertIn("not tried again", second)
        self.assertNotIn(self.copy.name, self.notes.read_text())

    def test_no_copy_two_rows_one_load(self):
        self.assertEqual(self.rows((STOCK, TEXT), (STOCK, CHAT)), [1, 4, 4], self.log)
        self.assertIn("no compiled copy", self.log)
        self.assertEqual(len(list(self.out.glob("*.jsonl"))), 2)
        self.assertIn("main.hash=" + self.copy.name, (self.out / "session_provenance.txt").read_text())

    def test_program_bytes_change_even_with_same_date(self):
        self.rows()
        stamp = self.ys.stat().st_mtime_ns
        self.ys.write_text(self.ys.read_text() + "\n# new build\n")
        os.utime(self.ys, ns=(stamp, stamp))
        self.assertEqual(self.again(), [1, 4], self.log)
        self.assertIn("another build", self.log)

    def test_newest_file_or_directory_changes(self):
        asset = self.old()
        self.rows()
        for path, stamp in [(asset, 4), (asset.parent, 8), (asset.parent, 1)]:
            os.utime(path, (stamp, stamp))
            self.assertEqual(self.again(), [1, 4], self.log)
            self.assertEqual(self.again(), [4], self.log)
        future = time.time() + 1200
        os.utime(asset, (future, future))
        self.assertEqual(self.again(), [1, 4])
        self.assertEqual(self.again(), [1, 4])

    def test_first_load_created_a_partial_copy(self):
        self.assertEqual(self.rows(MODE="partial"), [1], self.log)
        self.assertTrue(self.copy.is_dir())
        self.assertIn("[warmup] nilError", self.failures()[0])
        self.assertFalse(self.notes.exists())

    def test_timeout_beats_nil_error(self):
        asset = self.old()
        self.assertEqual(self.rows(MODE="slow", COREAI_FIRST_LOAD_TIMEOUT="1", CELL_TIMEOUT="30"), [1], self.log)
        self.assertIn("(first load, exit 124): the load took longer than 1 s", self.failures()[0])
        self.assertTrue(asset.exists())

    def test_other_failure_has_short_reason_and_leaves_no_record(self):
        asset = self.old()
        self.assertEqual(self.rows(MODE="error"), [1], self.log)
        line, = self.failures()
        reason = line.split("): ")[1]
        self.assertIn("/bad", reason)
        self.assertNotIn(str(self.home), line)
        self.assertLessEqual(len(reason), 200)
        self.assertTrue(asset.exists())
        self.assertFalse(self.notes.exists())
        self.assertFalse(list(self.home.rglob("*.jsonl")))

    def test_gpu_and_overrides(self):
        copy = self.home / "custom/26A1/yardstick" / Path(self.copies[GPU]).name
        self.copies[GPU] = str(copy)
        self.old(copy)
        notes = self.home / "elsewhere/loads.tsv"
        self.env.update(BENCH_COREAI_CACHE_DIR=str(self.home / "custom"), BENCH_COREAI_LOADS=str(notes))
        self.assertEqual(self.rows((GPU, CHAT)), [1, 4], self.log)
        self.assertIn("older than the program", self.log)
        self.assertIn(copy.name, notes.read_text())
        self.assertFalse(self.notes.exists())
        self.assertEqual(self.rows((GPU, CHAT), FORCE="1"), [4])

    def test_comparison_always_loads_once_with_its_own_home(self):
        self.old()
        self.rows()
        before = self.notes.read_bytes()
        home = str(self.home / "comparison")
        self.env.update(BENCH_MODEL_HOME=home, HF_HOME=home, HF_HUB_CACHE=home)
        self.assertEqual(self.again(), [1, 4], self.log)
        self.assertEqual([r[-1] for r in self.launches], [home, home])
        self.assertEqual(self.again(MODE="old"), [1])
        self.assertTrue(self.copy.exists())
        self.assertEqual(self.notes.read_bytes(), before)

    def test_already_captured(self):
        self.rows()
        self.notes.unlink()
        self.assertEqual(self.rows(), [], self.log)
        self.assertIn("already captured", self.log)
        self.assertFalse(self.notes.exists())

    def test_dry_run_explains_both_decisions_without_changes(self):
        self.old()
        self.assertEqual(self.rows(dry=True), [])
        self.assertRegex(self.log, r"(?m)^DRY-RUN   .*first load.*older than the program")
        for path in (self.out, self.notes, self.home / "version"):
            self.assertFalse(path.exists())
        self.rows()
        before = self.notes.stat().st_mtime_ns
        self.assertEqual(self.rows(dry=True, FORCE="1"), [])
        self.assertRegex(self.log, r"(?m)^DRY-RUN   .*no first load.*already loaded")
        self.assertEqual(self.notes.stat().st_mtime_ns, before)

    def test_measured_nil_error_drops_only_its_note(self):
        self.rows((STOCK, TEXT), (GPU, CHAT))
        self.assertEqual(self.again(MODE="measured"), [4], self.log)
        self.assertNotIn(self.copy.name, self.notes.read_text())
        self.assertIn(Path(self.copies[GPU]).name, self.notes.read_text())
        self.assertEqual(self.again(), [1, 4])


if __name__ == "__main__":
    unittest.main()

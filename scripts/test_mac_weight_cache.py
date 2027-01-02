#!/usr/bin/env python3
"""LiteRT-LM's weight cache in the Mac runner (bench_matrix_mac.sh, build_weight_cache / drop_weight_caches), with a stand-in
program that keeps a cache as the engine does. No GPU, no model, no network (runs on Linux).

  python3 scripts/test_mac_weight_cache.py
"""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parent.parent
FILES = {"a/gemma": "gemma.litertlm", "b/qwen": "qwen.litertlm"}
PROGRAM = r'''#!%s
import json, os, sys, time
from pathlib import Path
if sys.argv[1] == "version":
    print("yardstick stand-in flavor=xcode-full"); sys.exit(0)
o = dict(zip(sys.argv[2::2], sys.argv[3::2]))
runs, rt, model, base = int(o["--runs"]), o["--runtime"], o["--model-id"], Path(os.environ["STANDIN"])
said = {"pid": os.getpid(), "launch": f"{rt} {model}", "runs": runs, "context": o.get("--context-tokens"), "native": o.get("--litert-native-benchmark")}
load, files = 0.1, %r
if rt == "litert-lm":
    folder = Path(os.environ["BENCH_LITERT_CACHE_DIR"])
    end = ".xnnpack_cache" if o.get("--litert-backend") == "cpu" else "_mldrift_weight_cache.bin"
    mine = folder / f"{files[model]}_1_2{end}"
    said["there"] = mine.exists()
    said["others"] = sorted(p.name for p in folder.iterdir() if p != mine and "-runner." not in p.name)
    if (base / "build-fails").exists() and runs == 1:
        print("error: no memory", file=sys.stderr); sys.exit(1)
    if (base / "build-is-cut-off").exists() and runs == 1:
        with mine.open("wb") as fh: fh.truncate(2 << 20)
        sys.exit(124)
    if not mine.exists():
        load = 2.5
        with mine.open("wb") as fh: fh.truncate(160 if (base / "no-cache").exists() else 5 << 20)
with (base / "launches").open("a") as fh: fh.write(json.dumps(said) + "\n")
if (base / "slow").exists() and runs > 1:
    keep = mine.open("rb"); time.sleep(60)
with open(o["--output"], "a") as fh:
    for k in range(runs):
        fh.write(json.dumps({"runtime": rt, "task": o["--task"], "model": {"id": model}, "metrics": {"loadTimeSeconds": load if k == 0 else 0}}) + "\n")
'''


class WeightCache(unittest.TestCase):
    GEMMA = "litert-lm a/gemma short-chat context-tokens=2048"
    QWEN = "litert-lm b/qwen long-context-1024-gen256 context-tokens=2048"
    LLAMA = "llama.cpp b/qwen short-chat"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo, self.caches, self.standin = self.root / "repo", self.root / "caches", self.root / "standin"
        shutil.copytree(REPO / "scripts", self.repo / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        for name in ("android/bench/parsers.py", "ops/beside-pins.json", "ops/dashboard-v1/schedule.json", "environment.lock.json"):
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / name, self.repo / name)
        for d in (self.caches, self.standin, self.root / "bin", self.root / "hub"):
            d.mkdir()
        self.program(self.standin / "yardstick", PROGRAM % (sys.executable, FILES))
        self.program(self.root / "bin" / "ps", "#!/bin/sh\ncase \"$*\" in *pcpu*) echo '0.0 1 0 init' ;; *) echo 'S init' ;; esac\n")     # whatever else this machine does
        self.program(self.root / "bin" / "sw_vers", "#!/bin/sh\necho 'ProductVersion: 27.0'\n")
        self.env = dict(os.environ, YS_BIN=str(self.standin / "yardstick"), STANDIN=str(self.standin), RUNS="4", BASE_COOLDOWN="0",
                        BENCH_LITERT_CACHE_DIR=str(self.caches), HF_HUB_CACHE=str(self.root / "hub"), GATE_RETRY="0", BENCH_LEG_MARK="0",
                        GUARD_WAIT="0", TMPDIR=str(self.root), PATH=f"{self.root / 'bin'}:{os.environ['PATH']}", BENCH_DISK_FLOOR_GB="0")
        for name in ("BENCH_LITERT_CACHE_KEEP", "BENCH_RAW_ROOT", "BENCH_MODEL_HOME", "ROUNDS", "FORCE"):
            self.env.pop(name, None)

    def program(self, path, text):
        path.write_text(text)
        path.chmod(0o755)

    def command(self, *rows):
        cells = self.root / "x.cells"
        cells.write_text("".join(f"mac {r}\n" for r in rows))
        return ["bash", str(self.repo / "scripts/bench_matrix_mac.sh"), "run", str(cells)]

    def run_rows(self, *rows, **env):
        p = subprocess.run(self.command(*rows), env={**self.env, "CAMPAIGN": "c", **env}, capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout[-3000:] + p.stderr[-3000:])
        return p.stdout

    def launches(self):
        path = self.standin / "launches"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def marks(self):
        out = {}
        for p in sorted((self.repo / "results/raw/c").glob("*.jsonl")):
            for line in p.read_text().splitlines():
                r = json.loads(line)
                out.setdefault(f"{r['runtime']} {r['model']['id']}", []).append(r["metrics"].get("firstEver"))
        return out

    def left(self):
        return sorted(p.name for p in self.caches.iterdir())

    def test_one_launch_builds_and_does_not_count(self):
        out = self.run_rows(self.GEMMA, self.LLAMA, self.QWEN)
        got = self.launches()
        self.assertEqual([(x["launch"], x["runs"]) for x in got],
                         [("litert-lm a/gemma", 1), ("litert-lm a/gemma", 4), ("llama.cpp b/qwen", 4), ("litert-lm b/qwen", 1), ("litert-lm b/qwen", 4)])
        self.assertEqual([x["there"] for x in got if "there" in x], [False, True, False, True])
        self.assertEqual([x["context"] for x in got[:2]], ["2048", "2048"], "the launch that builds has the row's own options")
        self.assertTrue(all(not x.get("others") for x in got), "never two caches on the disk")
        self.assertEqual(self.marks(), {"litert-lm a/gemma": [False] * 4, "llama.cpp b/qwen": [None] * 4, "litert-lm b/qwen": [False] * 4})
        self.assertLess(out.index("dropped a weight cache: " + str(self.caches / "gemma")), out.index("CELL llama.cpp"), "gone after the row")
        self.assertEqual(self.left(), [])
        self.assertEqual(sorted(p.name for p in self.root.glob("bench-*")), [], "no file of the runner stays")

    def test_two_files_in_turns_build_once_each(self):
        second = self.QWEN.replace("long-context-1024-gen256", "short-chat")
        self.run_rows(self.GEMMA + " turns=chat", second + " turns=chat")
        self.assertEqual([(x["launch"].split()[-1], x["runs"], x["there"]) for x in self.launches()],
                         [("a/gemma", 1, False), ("a/gemma", 4, True), ("b/qwen", 1, False),
                          ("b/qwen", 4, True), ("b/qwen", 4, True), ("a/gemma", 4, True)])
        self.assertEqual(self.left(), [])

    def test_rounds_keep_it(self):
        self.run_rows(self.GEMMA, self.LLAMA, ROUNDS="2")
        self.assertEqual([(x["launch"].split()[0], x["runs"]) for x in self.launches()],
                         [("litert-lm", 1), ("litert-lm", 4), ("llama.cpp", 4), ("llama.cpp", 4), ("litert-lm", 4)])
        self.assertEqual(self.marks()["litert-lm a/gemma"], [False] * 8)
        self.assertEqual(self.left(), [])

    def test_rounds_of_two_files(self):
        self.run_rows(self.GEMMA, self.QWEN, ROUNDS="2")
        got = [(x["launch"][-5:], x["runs"], x["there"], len(x["others"])) for x in self.launches()]
        self.assertEqual(got, [("gemma", 1, False, 0), ("gemma", 4, True, 0), ("/qwen", 1, False, 0), ("/qwen", 4, True, 0), ("/qwen", 4, True, 0),
                               ("gemma", 1, False, 0), ("gemma", 4, True, 0)])
        self.assertEqual(self.left(), [])

    def test_backends_and_the_forced_task(self):
        self.run_rows("litert-lm a/gemma native-benchmark-1024x256 context-tokens=2048", "litert-lm a/gemma short-chat backend=cpu context-tokens=2048")
        got = self.launches()
        self.assertEqual([(x["runs"], x["native"], x["there"], x["others"]) for x in got],
                         [(1, "1024x256", False, []), (4, "1024x256", True, []), (1, None, False, []), (4, None, True, [])])

    def test_what_was_there_stays(self):
        old = self.caches / "old_1_2_mldrift_weight_cache.bin"
        old.write_bytes(b"x")
        os.utime(old, (1, 1))
        self.run_rows(self.GEMMA)
        self.assertEqual(self.left(), [old.name])

    def test_an_open_file_stays(self):
        if not shutil.which("lsof"):
            self.skipTest("no lsof")
        cache = self.caches / "gemma.litertlm_1_2_mldrift_weight_cache.bin"
        reader = subprocess.Popen([sys.executable, "-c", "import sys, time\nwhile True:\n try: f = open(sys.argv[1]); break\n except OSError: time.sleep(.005)\ntime.sleep(60)",
                                   str(cache)])
        self.addCleanup(reader.wait)
        self.addCleanup(reader.kill)
        out = self.run_rows(self.GEMMA)
        self.assertIn("kept a weight cache that is open", out)
        self.assertEqual(self.left(), [cache.name])

    def test_a_stop_takes_it_away(self):
        (self.standin / "slow").touch()
        for whole in (True, False):       # the queue ends every process of a session; somebody may end the runner alone
            (self.standin / "launches").unlink(missing_ok=True)
            p = subprocess.Popen(self.command(self.GEMMA, self.QWEN), env=dict(self.env, CAMPAIGN="c", CELL_TIMEOUT="3"), stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            end = time.time() + 60
            while len(self.launches()) < 2 and time.time() < end:
                time.sleep(0.05)
            self.assertEqual(len([n for n in self.left() if "-runner." not in n]), 1, "the row's cache is there while it runs")
            os.killpg(p.pid, signal.SIGTERM) if whole else p.terminate()
            self.assertNotEqual(p.wait(timeout=30), 0)
            self.assertEqual(len(self.launches()), 2, "nothing is launched after the stop")
            self.assertEqual(self.left(), [])

    def test_a_stop_sent_again_while_lsof_works(self):
        lsof = shutil.which("lsof")
        if not lsof:
            self.skipTest("no lsof")
        self.program(self.root / "bin" / "lsof", f"#!/bin/sh\nsleep 1\nexec {lsof} \"$@\"\n")
        (self.standin / "slow").touch()
        p = subprocess.Popen(self.command(self.GEMMA), env=dict(self.env, CAMPAIGN="c", CELL_TIMEOUT="3"), stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        end = time.time() + 60
        while len(self.launches()) < 2 and time.time() < end:
            time.sleep(0.05)
        while p.poll() is None and time.time() < end:      # as compare_screen.end_session does it
            os.killpg(p.pid, signal.SIGTERM)
            time.sleep(0.2)
        self.assertEqual(self.left(), [])

    def test_a_killed_runner_leaves_it_to_the_next(self):
        weights = self.root / "hub/models--a--gemma/snapshots/r/gemma.litertlm"
        weights.parent.mkdir(parents=True)
        weights.write_bytes(b"x")
        old = self.caches / "gemma.litertlm_0_0_mldrift_weight_cache.bin"      # of the same file, from before
        old.write_bytes(b"x")
        os.utime(old, (1, 1))
        (self.standin / "slow").touch()
        p = subprocess.Popen(self.command(self.GEMMA), env=dict(self.env, CAMPAIGN="c"), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        end = time.time() + 60
        while len(self.launches()) < 2 and time.time() < end:
            time.sleep(0.05)
        other = self.caches / "mine.litertlm_1_2_mldrift_weight_cache.bin"      # another program's, written meanwhile
        other.write_bytes(b"x")
        mark = f"edge-llm-bench-runner.{p.pid}"
        out = self.run_rows(self.LLAMA, CAMPAIGN="d")
        self.assertNotIn("was killed", out, "a runner that still runs keeps its cache")
        # Stop just the runner. A group kill now stops the engine too, leaving no open cache to protect.
        p.kill()
        p.wait(timeout=30)
        built = "gemma.litertlm_1_2_mldrift_weight_cache.bin"
        self.assertEqual(self.left(), sorted([old.name, other.name, built, mark, mark + ".files"]))
        (self.standin / "slow").unlink()
        engine = next(x["pid"] for x in self.launches() if x["runs"] == 4)       # the engine still has the file open
        out = self.run_rows(self.LLAMA, CAMPAIGN="e")
        self.assertIn("kept a weight cache that is open", out)
        self.assertEqual(self.left(), sorted([old.name, other.name, built, mark, mark + ".files"]), "the notes stay as long as the cache")
        os.kill(engine, signal.SIGKILL)
        end = time.time() + 120
        while subprocess.run(["lsof", "-t", str(self.caches / built)], capture_output=True).stdout and time.time() < end:
            time.sleep(0.05)
        out = self.run_rows(self.LLAMA, CAMPAIGN="f")
        self.assertIn(f"a runner (pid {p.pid}) was killed", out)
        self.assertEqual(self.left(), sorted([old.name, other.name]))

    def test_a_failed_build_is_said_in_the_record(self):
        (self.standin / "build-fails").touch()
        out = self.run_rows(self.GEMMA)
        self.assertIn("this launch wrote the weight cache itself", out)
        self.assertEqual(self.marks(), {"litert-lm a/gemma": [True] * 4})
        self.assertEqual(self.left(), [])

    def test_half_a_cache_is_not_used(self):
        (self.standin / "build-is-cut-off").touch()
        self.run_rows(self.GEMMA)
        self.assertEqual([(x["runs"], x["there"]) for x in self.launches()], [(4, False)])
        self.assertEqual(self.marks(), {"litert-lm a/gemma": [True] * 4})
        self.assertEqual(self.left(), [])

    def test_an_engine_without_a_cache(self):
        (self.standin / "no-cache").touch()
        self.run_rows(self.GEMMA)
        self.assertEqual(self.marks(), {"litert-lm a/gemma": [False] * 4})

    def test_the_disk_floor(self):
        out = self.run_rows(self.GEMMA, self.LLAMA, BENCH_DISK_FLOOR_GB="99999999")
        self.assertIn("reason=no-room-for-the-weight-cache", out)
        self.assertEqual([x["launch"] for x in self.launches()], ["llama.cpp b/qwen"])
        (self.standin / "launches").unlink()
        shutil.rmtree(self.repo / "results")
        free = shutil.disk_usage(self.caches).free // 1024 // 10 ** 6      # as the runner counts: df's blocks of 1,024 bytes
        self.assertNotIn("no-room", self.run_rows(self.GEMMA, BENCH_DISK_FLOOR_GB=str(max(0, free - 5))))

    def test_the_weights_count_against_the_floor(self):
        weights = self.root / "hub/models--a--gemma/snapshots/r/gemma.litertlm"
        weights.parent.mkdir(parents=True)
        weights.write_bytes(b"x" * (30 << 20))
        self.program(self.root / "bin" / "df", "#!/bin/sh\necho 'Filesystem 1024-blocks Used Available Capacity Mounted'\necho 'd 1 1 10010000 1% /'\n")
        self.assertIn("reason=no-room", self.run_rows(self.GEMMA, BENCH_DISK_FLOOR_GB="10"))
        self.assertEqual(self.launches(), [])
        weights.write_bytes(b"x")
        shutil.rmtree(self.repo / "results")
        self.assertNotIn("no-room", self.run_rows(self.GEMMA, BENCH_DISK_FLOOR_GB="10", FORCE="1"))

    def test_a_caller_that_keeps_it(self):
        self.run_rows(self.GEMMA, BENCH_LITERT_CACHE_KEEP="1")
        self.assertEqual([x["runs"] for x in self.launches()], [4])
        self.assertEqual(self.marks(), {"litert-lm a/gemma": [None] * 4})
        self.assertEqual(len(self.left()), 1)

    def test_a_captured_row_builds_nothing(self):
        self.run_rows(self.GEMMA)
        self.run_rows(self.GEMMA)
        self.assertEqual([x["runs"] for x in self.launches()], [1, 4])


if __name__ == "__main__":
    unittest.main()

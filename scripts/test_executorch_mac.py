#!/usr/bin/env python3
"""Offline checks of scripts/executorch_mac.py: the runs of a cell are passes of one process where environment.lock.json pins the
program that makes them, else a launch each. A stand-in for the runner prints a recorded launch (android/bench/testdata/executorch, Linux x64); no engine and no model.

  python3 scripts/test_executorch_mac.py
"""
import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import pathlib
import re
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench_common  # noqa: E402
import executorch_mac as mac  # noqa: E402

ET = pathlib.Path(__file__).resolve().parents[1] / "android/bench/testdata/executorch"
QWEN = "linux-x86_64-two-pass-qwen3-0.6b-short-chat"
HOST = {"loadAverage": [2.0, 2.0, 2.0], "cpuSpeedLimit": None, "others": [], "thermal": "nominal"}


def ended_at(stdout):
    """When the recorded pass ended, as a record writes it."""
    at = float(re.search(r"ended_at=(\d+\.\d+)", stdout).group(1))
    return dt.datetime.fromtimestamp(at, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def launch_of(passes):
    """The recorded two-pass launch as one of `passes`, the way a build without the library's log prints it: (stdout, stderr)."""
    out = (ET / f"{QWEN}.stdout.txt").read_text(encoding="utf-8")
    first, second = out.index("ET_PASS pass=1"), out.index("ET_PASS pass=2")
    one = out[first:second]
    text = out[:first] + "".join(one.replace("pass=1 ", f"pass={n} ").replace("passes=2", f"passes={passes}")
                                 for n in range(1, passes + 1)) + f"ET_PASSES_END passes={passes}\n"
    return text, "".join(line for line in text.splitlines(True) if line.startswith("ET_PASS"))


class Passes(unittest.TestCase):
    def cell(self, runs, streams, exit_code=0, pinned=True, held=True, env=None, more=()):
        tmp = tempfile.TemporaryDirectory(prefix="et-mac-")
        self.addCleanup(tmp.cleanup)
        folder = pathlib.Path(tmp.name)
        for name, text in zip(("out", "err"), streams):
            (folder / name).write_text(text, encoding="utf-8")
        for name in ("llama_main", "et_llama_passes") if held else ("llama_main",):
            program = folder / name
            program.write_text(f"#!/bin/sh\necho \"{name} $*\" >> {folder}/calls\ncat {folder}/out\ncat {folder}/err >&2\nexit {exit_code}\n")
            program.chmod(program.stat().st_mode | stat.S_IXUSR)
        prompt = ET / "short-chat.qwen3-chat.txt"
        inputs = {"runner": "llama_main", "promptText": prompt.read_text(encoding="utf-8"), "prompt": str(prompt), "promptSha256": "p",
                  "promptManifest": {"hostPromptTokens": 19, "transformers": "x"}, "contextTokens": 2048, "contextSource": "recipe.json",
                  "hfRepo": "Qwen/Qwen3-0.6B", "hfRevision": "0" * 40, "alias": "alias", "label": "8da4w", "exporter": "export_llm",
                  "pte": "/m/x.pte", "pteSha256": "m", "recipePath": "/r/x.recipe.json", "recipeSha256": "r",
                  "tokenizer": "/r/tokenizer.json", "tokenizerSha256": "t"}
        output = folder / "cell.jsonl"
        argv = ["executorch_mac.py", "--model-id", "own-export/x", "--file", "x.pte", "--recipe", "alias", "--backend", "xnnpack",
                "--task", "short-chat", "--runs", str(runs), "--output", str(output), "--runner-dir", str(folder), *more]
        shas = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest() if (folder / name).is_file() else "f" * 64
                for name in ("llama_main", "et_llama_passes")}
        if not pinned:
            del shas["et_llama_passes"]
        rests = []
        with patch.object(sys, "argv", argv), patch.dict(os.environ, env or {}), \
             patch.object(mac, "pinned_sha", side_effect=lambda program, backend: shas.get(program)), patch.object(mac.parsers, "executorch_inputs", return_value=inputs), \
             patch.object(mac, "host_snapshot", return_value=HOST), patch.object(mac, "validate", return_value=None), \
             patch.object(mac, "device_info", return_value={"systemName": "macOS", "modelIdentifier": "Mac16,9"}), \
             patch.object(mac.time, "sleep", side_effect=rests.append), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as self.said:
            code = mac.main()
        rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
        self.rests, self.ended = rests, ended_at(streams[0]) if "ended_at=" in streams[0] else None
        return code, rows, (folder / "calls").read_text().splitlines()

    def test_four_runs_are_one_launch(self):
        code, rows, calls = self.cell(4, launch_of(4))
        self.assertEqual((code, len(calls), len(rows)), (0, 1, 4))
        self.assertTrue(calls[0].startswith("et_llama_passes ") and calls[0].endswith("--max_new_tokens 128 --passes 4"), calls)
        self.assertEqual([(r["status"], r["metrics"]["coldRun"], r["conditions"]["regime"], r["conditions"]["runIndex"]) for r in rows],
                         [("ok", True, "cold", 1)] + [("ok", False, "warm", n) for n in (2, 3, 4)])
        self.assertEqual({r["harnessStamp"] for r in rows}, {mac.PASSES_STAMP})
        self.assertEqual({r["provenance"]["rawLog"] for r in rows}, {rows[0]["provenance"]["rawLog"]})
        self.assertTrue(all(r["engineArtifact"].startswith("et_llama_passes sha256:") for r in rows))
        self.assertEqual({r["provenance"]["definitions"] for r in rows}, {mac.parsers.EXECUTORCH_DEFINITIONS["et_llama_passes"]})
        self.assertEqual((self.rests, {r["conditions"]["cpuThreadsPolicy"].split(" (")[0] for r in rows}), ([], {"engine heuristic"}))
        self.assertEqual({r["timestamp"] for r in rows}, {self.ended})      # the pass's own time, not that of the record
        self.assertEqual([r["metrics"]["generatedTokenCount"] for r in rows], [127] * 4)   # llama_main counts the steps after the first token

    def one_pass(self):
        out = launch_of(2)[0]
        return (out[out.index("\n") + 1:out.index("ET_PASS_END")] if out.startswith("ET_PASS ") else out), ""

    def test_without_the_program_each_run_is_a_launch(self):
        for case in ({"pinned": False}, {"env": {"ET_LAUNCH_PER_RUN": "1"}}, {"held": False}):
            code, rows, calls = self.cell(4, self.one_pass(), **case)
            self.assertEqual("does not hold et_llama_passes" in self.said.getvalue(), "held" in case, case)   # pinned, and not there: said
            self.assertEqual((code, len(calls), len(rows), self.rests), (0, 4, 4, [30, 30, 30]), case)
            self.assertEqual([call.startswith("llama_main ") and call.endswith(" --warmup") for call in calls], [False, True, True, True])
            self.assertEqual([(r["harnessStamp"], r["conditions"]["regime"]) for r in rows],
                             [(mac.STAMP, "cold")] + [(mac.STAMP, "warm")] * 3)

    def test_a_thread_count_is_passed_and_recorded(self):
        for case in ({"more": ("--cpu-threads", "12")}, {"env": {"ET_CPU_THREADS": "12"}}):
            code, rows, calls = self.cell(4, launch_of(4), **case)
            self.assertEqual((code, len(calls)), (0, 1))
            self.assertIn(" --cpu_threads 12 --passes 4", calls[0])
            self.assertEqual({(r["conditions"]["cpuThreads"], r["conditions"]["cpuThreadsPolicy"]) for r in rows}, {(12, "--cpu_threads 12")})

    def test_a_count_from_the_command_line_is_stamped(self):
        for runs, output, stamp in ((1, self.one_pass(), mac.STAMP), (4, launch_of(4), mac.PASSES_STAMP)):
            with self.subTest(runs=runs):
                code, rows, calls = self.cell(runs, output, env={"ET_CPU_THREADS": "12"}, more=("--cpu-threads", "8"))
                self.assertEqual((code, len(rows), len(calls)), (0, runs, 1))
                self.assertIn(" --cpu_threads 8", calls[0])
                self.assertEqual({r["runtime"] for r in rows}, {"executorch-xnnpack"})
                self.assertEqual({(r["conditions"]["cpuThreads"], r["conditions"]["cpuThreadsPolicy"]) for r in rows},
                                 {(8, "--cpu_threads 8")})
                self.assertEqual({(r["metrics"]["harnessStamp"], r["harnessStamp"]) for r in rows},
                                 {(stamp + "+threads-8", stamp + "+threads-8")})

    def test_without_a_command_line_count_the_stamp_is_unchanged(self):
        for env in ({"ET_CPU_THREADS": ""}, {"ET_CPU_THREADS": "12"}):
            with self.subTest(env=env):
                code, rows, calls = self.cell(4, launch_of(4), env=env)
                self.assertEqual(code, 0)
                self.assertEqual({(r["metrics"]["harnessStamp"], r["harnessStamp"]) for r in rows},
                                 {(mac.PASSES_STAMP, mac.PASSES_STAMP)})
                if env["ET_CPU_THREADS"]:
                    self.assertIn(" --cpu_threads 12", calls[0])
                else:
                    self.assertNotIn(" --cpu_threads", calls[0])
                    self.assertTrue(all("cpuThreads" not in r["conditions"] for r in rows))

    def test_one_run_is_the_makers_program(self):
        code, rows, calls = self.cell(1, self.one_pass())
        self.assertEqual((code, len(rows), rows[0]["harnessStamp"]), (0, 1, mac.STAMP))
        self.assertTrue(calls[0].startswith("llama_main ") and "--passes" not in calls[0], calls)

    def test_a_launch_of_four_passes_is_one_launch_in_the_tables(self):
        def rows_of(stamp):     # two launches of four passes; the last two passes of each end in one second and lie in the wrong order
            return [{"platform": "mac", "runtime": "executorch-xnnpack", "timestamp": f"2026-12-24T0{n}:00:0{min(k, 3)}Z", "cold_run": str(k == 1),
                     "decode_tps": str(100 * n + k), "harness_stamp": stamp, "text_check": "PASS"} for n in (1, 2) for k in (1, 2, 4, 3)]
        for stamp, launches in ((mac.PASSES_STAMP, 2), (mac.STAMP, 8)):
            for suffix in ("", "+threads-8"):
                self.assertEqual(len(bench_common._places(rows_of(stamp + suffix))), launches, stamp + suffix)
        same_second = [dict(r, timestamp=r["timestamp"][:-3] + "00Z") for r in reversed(rows_of(mac.PASSES_STAMP))]
        self.assertEqual([[n for n, _ in passes] for _, passes in bench_common._places(same_second)], [[1, 2, 3, 4]] * 2)

    def test_a_cut_launch_gives_no_good_run(self):
        out, err = launch_of(4)
        cut = out[:out.index("ET_PASS pass=3")]
        code, rows, _ = self.cell(4, (cut, err), exit_code=1)
        self.assertEqual((code, len(rows), {r["status"] for r in rows}), (1, 4, {"failed"}))
        code, rows, _ = self.cell(4, ("", ""), exit_code=1)
        self.assertEqual((code, len(rows), {r["status"] for r in rows}), (1, 4, {"failed"}))
        self.assertNotIn(None, rows[0]["provenance"].values())      # the schema takes no empty line for a statistic


if __name__ == "__main__":
    unittest.main()

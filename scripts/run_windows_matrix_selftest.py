#!/usr/bin/env python3
"""The Windows runner without a Windows PC: its native-benchmark-<P>x<D> rows (the plan, each arm's command line, and the
records written from saved engine logs, scripts/testdata/windows-native), llama.cpp's text rows (TextRows) and the rows of Google's
package (PackageRows). Exit 1 when anything differs.

  python3 scripts/run_windows_matrix_selftest.py

The saved logs: litert-*.console.txt carry the lines of litert_lm_advanced_main v0.21.0 with round numbers;
llama-*.console.txt are what llama-bench b13368, built from the tag's source, printed on a Linux CPU for the two command
lines below (the decode one with -t 4 -r 2 added). host.json's llama.cpp hashes were read from the b13368 archives, not from windows/engine-pins.json,
so a pin that changes no longer matches them.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import functools
import csv
import datetime
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import sys
import subprocess
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fastest_forms  # noqa: E402
import build_summary  # noqa: E402
import drafters  # noqa: E402
import hide_windows_account  # noqa: E402
import model_bits  # noqa: E402
import record_conditions  # noqa: E402
import render_dashboard  # noqa: E402
import render_leaderboard  # noqa: E402
import run_windows_matrix as rwm  # noqa: E402
import session_check  # noqa: E402
from run_windows_matrix import parsers, run_cell  # noqa: E402
import validate_cells  # noqa: E402
import which_unit  # noqa: E402
import windows_ssh_executor as ex  # noqa: E402

DATA = pathlib.Path(__file__).resolve().parent / "testdata" / "windows-native"
LIST = rwm.REPO / "matrices" / "dashboard-windows-native-v1.cells"
LITERT_LABEL = "v0.21.0"
LITERT_PINS = {LITERT_LABEL: {
    "engine_version": LITERT_LABEL,
    "litert_lm_advanced_main_windows_sha256": "00000000000000000000000000000000000000000000000000000000000000a1",
    "dll_files": {"webgpu_dawn.dll": "00000000000000000000000000000000000000000000000000000000000000a2"},
}}
fastest_forms.TABLE = "none"      # the records here are made up, and the repository's own table says nothing of them
TASK = "native-benchmark-1024x256"
LITERT_FILE = "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
GGUF = "Qwen3-0.6B-Q4_K_M.gguf"
SIX = f"""
windows litert-lm litert-community/Qwen3-0.6B {TASK} backend=cpu regime=warm runs=3 file={LITERT_FILE} context-tokens=2048
windows litert-lm litert-community/Qwen3-0.6B {TASK} backend=gpu regime=warm runs=3 file={LITERT_FILE} context-tokens=2048
windows litert-lm litert-community/Qwen3-0.6B {TASK} backend=gpu adapter=igpu regime=warm runs=3 file={LITERT_FILE} context-tokens=2048
windows llama.cpp unsloth/Qwen3-0.6B-GGUF {TASK} runs=3 file={GGUF}
windows llama.cpp unsloth/Qwen3-0.6B-GGUF {TASK} backend=cuda runs=3 file={GGUF}
windows llama.cpp unsloth/Qwen3-0.6B-GGUF {TASK} backend=gpu runs=3 file={GGUF}
"""
SPECS = [f"litert-lm:litert-community/Qwen3-0.6B={LITERT_FILE}:343490560",
         f"llama.cpp:unsloth/Qwen3-0.6B-GGUF={GGUF}:396705472"]

# What the host starts, per arm (BENCH_WINDOWS_ROOT C:\b, BENCH_WINDOWS_MODEL_DIR C:\m).
LITERT_HEAD = r"C:\b\engines\litert-v0.21.0\litert_lm_advanced_main_windows.exe"
LITERT_TAIL = (rf"--model_path=C:\m\{LITERT_FILE} --benchmark --benchmark_prefill_tokens=1024 "
               "--benchmark_decode_tokens=256 --async=false --max_num_tokens=2048 --num_iterations=5 --speculative_decoding=off")
COMMANDS = {
    "litert-lm-cpu": [("r00", rf"{LITERT_HEAD} --backend=cpu {LITERT_TAIL}")],
    "litert-lm-gpu": [("r01", rf"{LITERT_HEAD} --backend=gpu {LITERT_TAIL} --preferred_device_substr=NVIDIA")],
    "litert-lm-gpu-igpu": [("r02", rf"{LITERT_HEAD} --backend=gpu {LITERT_TAIL} --preferred_device_substr=Intel")],
    "llama.cpp": [
        ("r03-1-prefill", rf"C:\b\engines\llama-cpu\llama-bench.exe -m C:\m\{GGUF} -p 1024 -n 0 -o json -r 5"),
        ("r03-1-decode", rf"C:\b\engines\llama-cpu\llama-bench.exe -m C:\m\{GGUF} -p 0 -n 256 -d 1024 -o json -r 5")],
    "llama.cpp-cuda": [
        ("r04-1-prefill", rf"C:\b\engines\llama-cuda\llama-bench.exe -m C:\m\{GGUF} -p 1024 -n 0 -o json "
                          "-ngl 99 -r 5 --device CUDA0"),
        ("r04-1-decode", rf"C:\b\engines\llama-cuda\llama-bench.exe -m C:\m\{GGUF} -p 0 -n 256 -d 1024 -o json "
                         "-ngl 99 -r 5 --device CUDA0")],
    "llama.cpp-gpu": [
        ("r05-1-prefill", rf"GGML_VK_VISIBLE_DEVICES=0 C:\b\engines\llama-gpu\llama-bench.exe -m C:\m\{GGUF} "
                          "-p 1024 -n 0 -o json -ngl 99 -r 5 --device Vulkan0"),
        ("r05-1-decode", rf"GGML_VK_VISIBLE_DEVICES=0 C:\b\engines\llama-gpu\llama-bench.exe -m C:\m\{GGUF} "
                         "-p 0 -n 256 -d 1024 -o json -ngl 99 -r 5 --device Vulkan0")],
}
# The numbers the logs hold: (prefill tok/s, decode tok/s) of a launch, the middle one of its passes 2 to 4, and for LiteRT-LM
# the warmup iteration's. No pass but one has the middle value, and no mean is it (five_iterations, five_repetitions).
MEASURED = {"litert-lm-cpu": (400.0, 52.0), "litert-lm-gpu": (10000.0, 500.0), "litert-lm-gpu-igpu": (10000.0, 500.0),
            "llama.cpp": (128.334, 11.7)}
MEASURED["llama.cpp-cuda"] = MEASURED["llama.cpp-gpu"] = MEASURED["llama.cpp"]
WARMUP = {"litert-lm-cpu": (374.6, 50.0), "litert-lm-gpu": (8000.0, 300.0), "litert-lm-gpu-igpu": (8000.0, 300.0)}
VERSIONS = {"litert-lm-cpu": LITERT_LABEL, "litert-lm-gpu": LITERT_LABEL, "litert-lm-gpu-igpu": LITERT_LABEL,
            "llama.cpp": "b13368-win-cpu-x64", "llama.cpp-cuda": "b13368-win-cuda-13.5-x64",
            "llama.cpp-gpu": "b13368-win-vulkan-x64"}
NVIDIA = "NVIDIA GeForce RTX 5080 Laptop GPU"
HOST_ENV = {"BENCH_WINDOWS_ROOT": r"C:\b", "BENCH_WINDOWS_MODEL_DIR": r"C:\m",
            "BENCH_WINDOWS_LITERT_DIR": "litert-v0.21.0", "BENCH_WINDOWS_VK_DEVICES": "0"}


# what the passes 2 to 5 of a stand-in log are of the saved second one: 2 slower, 3 faster, 4 the same, 5 faster than all
PASSES = (0.9, 1.1, 1.0, 1.3)


def five_iterations(text: str, factors=PASSES) -> str:
    """A saved LiteRT-LM log of two iterations as one of five: its second BenchmarkInfo once for each of the factors."""
    marks = [m.start() for m in parsers.RE_BENCHMARK_INFO.finditer(text)]
    end = parsers.RE_AGGREGATED_BENCHMARK_INFO.search(text).start()

    def times(factor):
        faster = re.sub(r"(Speed: )([\d.]+)", lambda m: f"{m[1]}{float(m[2]) * factor:.2f}", text[marks[1]:end])
        return re.sub(r"(Time to first token: )([\d.]+)", lambda m: f"{m[1]}{float(m[2]) / factor:.2f}", faster)
    return text[:marks[1]] + "".join(map(times, factors)) + text[end:].replace("median of 2", f"median of {1 + len(factors)}")


def five_repetitions(name: str, text: str) -> str:
    """The saved llama-bench log with its own prompt repetitions (115.432, 128.334, 160.973, 154.491, 160.855: the middle one
    of the first three counts) or five for the reply (the middle one of the second to the fourth)."""
    return text if name != "llama-decode" else re.sub(r'"samples_ts": \[[^\]]*\]', '"samples_ts": [ 9.1, 11.9, 11.5, 11.7, 20.3 ]', text)


def saved(name: str) -> str:
    text = (DATA / f"{name}.console.txt").read_text(encoding="utf-8")
    return five_iterations(text) if name.startswith("litert") else five_repetitions(name, text)


def bench_on(text: str, device: str, backend: str, gpus: str) -> str:
    """A saved CPU llama-bench JSON with the device fields a GPU asset prints."""
    test = json.loads(text[text.index("[\n"):])
    test[0].update(devices=device, backends=backend, gpu_info=gpus, n_gpu_layers=99)
    return json.dumps(test, indent=2) + "\n"


def console_of(launch: dict) -> str:
    """The saved log of a launch of the six rows; a text row's server launch has none (TextRows writes its own)."""
    if launch.get("passes"):
        return ""
    if launch["tool"].startswith("google-"):
        return package_console(launch)
    if launch["tool"] != "litert":
        phase = launch["id"].rsplit("-", 1)[1]
        text = saved(f"llama-{phase}")
        return {"llama-cpu": text, "llama-gpu": bench_on(text, "Vulkan0", "Vulkan", NVIDIA),
                "llama-cuda": bench_on(text, "CUDA0", "CUDA", NVIDIA)}[launch["tool"].split("@")[0]]
    if "--backend=cpu" in launch["args"]:
        return saved("litert-cpu")
    text = saved("litert-gpu")
    if launch.get("adapter") != "igpu":
        return text
    return text.replace(f"{NVIDIA}, arch=blackwell, vendor=nvidia, backend=Direct3D 12, adapterType=Discrete GPU",
                        "Intel(R) Graphics, arch=xe-3lpg, vendor=intel, backend=Direct3D 12, "
                        "adapterType=Integrated GPU")


def model_of(launch: dict) -> list:
    """The model file a launch names, as run_job.ps1 finds it in the launch's words."""
    return [pathlib.PureWindowsPath(name).name for name in re.findall(r"\{model:([^}]+)\}", " ".join(launch["args"]))]


def sha_of(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="windows-native-")
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("BENCH_", "CAMPAIGN"))}
        env = patch.dict(os.environ, {**clean, **HOST_ENV}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.pins = rwm.load_pins()

    def cells(self, text: str) -> pathlib.Path:
        path = self.tmp / "rows.cells"
        path.write_text(text, encoding="utf-8")
        return path

    def plan(self, text: str = SIX, pins: dict | None = None):
        # the tag the saved host.json was read from, whatever tag windows_pins names by now
        return rwm.plan_job([self.cells(text)], "c", pins or self.pins, rwm.parse_model_specs(SPECS), llama_tag="b13368")

    def host_run(self, plan, logs: pathlib.Path, change=None) -> None:
        """The logs the host leaves for a plan, in the folder logs; change(launch, run, console, meta) ->
        (console, meta), or None for a launch that did not run."""
        logs.mkdir(parents=True)
        (logs / "host.json").write_text((DATA / "host.json").read_text(encoding="utf-8"), encoding="utf-8")
        at = datetime.datetime(2026, 12, 23, 10, 15, 0)
        caches = set()
        for launch in plan.job["launches"]:
            start = launch.get("firstRun", 1)
            for run in range(start, start + launch["runs"]):
                meta = {
                    "exitCode": 0, "timedOut": False, "start": at.strftime("%Y-%m-%dT%H:%M:%S") + ".5000000+09:00",
                    "elapsedSeconds": 10.25, "peakWorkingSetBytes": 1000 * 2**20 + run * 2**20,
                    "command": ex.dry_command(launch).rsplit("\\engines\\", 1)[-1],
                    "before": {"quietGate": "quiet"}, "after": {"cpuBusyPercent": 1.0},
                    "sshConnections": {"accepted": 0, "atSeconds": []}, "hostCpu": {"seconds": 10.25},
                    "engineQos": {"mode": "on", "state": "high"},
                    "gpuPreference": launch.get("gpuPreference"), "gpuCacheWrite": None, "gpuCachePurge": [],
                    "server": {"passes": launch["passes"], "why": "ok"} if launch.get("passes") else None,
                    "runnerForm": 2, "modelSha256": {model: sha_of(model) for model in model_of(launch)},
                }
                if launch["tool"] == "litert" and "--backend=gpu" in launch["args"]:
                    meta["gpuCacheWrite"] = launch["stem"] not in caches
                    caches.add(launch["stem"])
                out = (console_of(launch), meta)
                if change:
                    out = change(launch, run, *out)
                at += datetime.timedelta(seconds=30)
                if out is None:
                    continue
                (logs / f"{launch['id']}_run{run}.log").write_text(out[0], encoding="utf-8")
                (logs / f"{launch['id']}_run{run}.json").write_text(json.dumps(out[1]), encoding="utf-8")

    def records(self, text: str = SIX, change=None, pins: dict | None = None, name: str = "camp", unit=None):
        """-> (clean, total, planned, {arm: its records}), from the host's logs of the rows."""
        plan = self.plan(text)
        campaign = self.tmp / "raw" / name
        logs = campaign / "host-logs" / "inv"
        self.host_run(plan, logs, change)
        if unit:
            host = logs / "host.json"
            host.write_text(json.dumps(dict(rwm.read_json(host), unit=unit)), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as said:
            clean, total = rwm.write_records(plan, campaign, "inv", litert_label=LITERT_LABEL, pins=pins or self.pins,
                                             litert_pins=LITERT_PINS, harness=ex.HARNESS)
        self.said = said.getvalue()
        by_arm = {}
        for path in sorted(campaign.glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8").splitlines():
                rec = json.loads(line)
                self.assertEqual(path.name, f"{rec['runtime']}_{rec['model']['id'].replace('/', '_')}_{TASK}"
                                 + ("__prompt-text" if rec["conditions"].get("nativePrompt") == "text" else "")
                                 + ("__warm" if rec["runtime"].startswith("litert") else "") + ".jsonl")
                by_arm.setdefault(rec["runtime"], []).append(rec)
        self.campaign = campaign
        return clean, total, sum(row.runs for row in plan.rows), by_arm

    def check_numbers(self, by_arm: dict) -> None:
        """Every run of the six arms holds the saved logs' numbers and the pinned engine's label."""
        self.assertEqual(set(by_arm), set(MEASURED))
        for arm, recs in by_arm.items():
            self.assertEqual(len(recs), 3, arm)
            for rec in recs:
                m = rec["metrics"]
                self.assertEqual((m.get("promptTokensPerSecond"), m.get("decodeTokensPerSecond")), MEASURED[arm], arm)
                self.assertEqual((m.get("promptTokenCount"), m.get("generatedTokenCount")), (1024, 256), arm)
                self.assertEqual(rec["engineVersion"], VERSIONS[arm], arm)


class Planning(Case):
    def test_the_list(self):
        self.assertEqual(validate_cells.validate_file(str(LIST))[0], [])
        rows = [row for row in rwm.load_rows([LIST]) if not row.beside]     # a new release's rows stand behind the pinned ones they copy
        self.assertEqual(len(rows), 30)
        names = ["Qwen3-0.6B", "gemma-4-E2B", "Qwen3-1.7B", "Qwen3-4B", "gemma-4-E4B"]
        arms = ["litert-lm-cpu", "litert-lm-gpu", "litert-lm-gpu-igpu", "llama.cpp", "llama.cpp-cuda", "llama.cpp-gpu"]
        for i, row in enumerate(rows):
            self.assertIn(names[i // 6], row.model_id)  # a sitting cut short leaves whole models
            # three runs that count, and one before them where a run builds caches
            self.assertEqual((row.arm, row.runs, row.task), (arms[i % 6], 3 if row.arm == "llama.cpp" else 4, TASK))
            self.assertEqual((row.regime, row.ctx), ("warm", 2048) if row.runtime == "litert-lm" else ("cold", 0))
            # Qwen3 4B still runs on the local build, with four explicit threads.
            local = row.arm == "litert-lm-cpu" and not row.package
            self.assertEqual((row.threads, row.threads_prompt, row.cpu_threads), (4 if local else 0, 0, 0))
            self.assertEqual(row.passes, 4 if row.package or row.arm == "llama.cpp" else 0)

    def test_weekly_files_and_commands(self):
        import bench_common
        import measured_files
        import windows_week as ww
        files = measured_files.load_record()
        cpu = {}
        for path, size in ((LIST, 30), (LIST.with_name("dashboard-windows-v1.cells"), 31)):
            self.assertEqual(validate_cells.validate_file(str(path))[0], [])
            week = ww.Week({}, "fixture", {}, None)
            state = dict(id="week", llama_tag=rwm.default_llama_tag(), text_passes=ww.TEXT_PASSES)
            plan = week.plan_of(path, state)
            self.assertEqual(len([r for r in plan.rows if not r.beside]), size)
            for row in plan.rows:
                f = ww.model_file(row.model_id, row.file_opt)
                org, repo, *path_parts = row.model_id.split("/")
                pin = files[org + "/" + repo, "/".join([*path_parts, row.file_opt])]
                for key in ("bytes", "sha256", "revision"):
                    self.assertEqual(f[key], pin[key], row.file_opt)
                if row.runtime == "llama.cpp":
                    self.assertEqual(bench_common.artifact_entry(row.arm, row.model_id, "windows", row.file_opt)["bytes"], f["bytes"])
                    self.assertEqual(row.runs, 4 if row.backend else 3)
                    keep = row.two_launch and not row.backend and any(x in row.model_id for x in ("1.7B", "Qwen3-4B", "E4B"))
                    suffix = "Q4_K_M" if keep else "qat-UD-Q4_K_XL" if "gemma" in row.model_id else (
                        "Q4_0" if "0.6B" in row.model_id else "Q4_0-pure")
                    self.assertTrue(row.file_opt.endswith(suffix + ".gguf"))
                elif row.backend == "cpu":
                    if "Qwen3-4B" not in row.model_id:
                        self.assertTrue(row.package)
                    if "Qwen3-1.7B" in row.model_id:
                        self.assertEqual(row.file_opt, "Qwen3_1.7B.litertlm")
                    self.assertEqual((row.ctx, row.runs), (2048, 4))
                    self.assertEqual(cpu.setdefault(row.model_id, row.package), row.package)
                else:
                    self.assertFalse(row.package)
                if row.package or row.arm == "llama.cpp":
                    self.assertEqual(plan.passes_for(row), 4)
                    for launch in (x for x in plan.job["launches"] if x["stem"] == row.stem):
                        args = launch["args"]
                        if row.package:
                            self.assertIn("--threads=default", args)
                            self.assertEqual(args[args.index("--passes") + 1], "4")
                        elif row.native:
                            self.assertEqual(args[args.index("-r") + 1], "4")
                            self.assertNotIn("-t", args)
                        else:
                            self.assertEqual(launch["passes"], 4)
        with self.assertRaises(ValueError):
            validate_cells.parse_line(SIX.strip().splitlines()[0] + " passes=3")

    def test_launches(self):
        plan = self.plan()
        ids = [launch["id"] for launch in plan.job["launches"]]
        self.assertEqual(ids, ["r00", "r01", "r02"] + [
            f"{row}-{run}-{phase}" for row in ("r03", "r04", "r05") for run in (1, 2, 3)
            for phase in ("prefill", "decode")])
        self.assertEqual([launch["runs"] for launch in plan.job["launches"]], [3] * 3 + [1] * 18)
        self.assertEqual(plan.labels, {"llama-cpu": VERSIONS["llama.cpp"], "llama-cuda": VERSIONS["llama.cpp-cuda"],
                                       "llama-gpu": VERSIONS["llama.cpp-gpu"]})
        self.assertEqual(plan.job["launches"][2]["gpuPreference"], "GpuPreference=1;")
        self.assertNotIn("gpuPreference", plan.job["launches"][1])

    def test_command_lines(self):
        plan = self.plan()
        job = ex.job_for_host(plan, r"C:\b")
        by_id = {launch["id"]: ex.dry_command(launch) for launch in job["launches"]}
        for arm, lines in COMMANDS.items():
            for launch_id, line in lines:
                self.assertEqual(by_id[launch_id], line, arm)
        # every run of a row starts the same two commands
        for row in ("r03", "r04", "r05"):
            for phase in ("prefill", "decode"):
                self.assertEqual({by_id[f"{row}-{k}-{phase}"] for k in (1, 2, 3)}, {by_id[f"{row}-1-{phase}"]})

    def test_two_releases_are_started_alike(self):
        """Every engine and place, for both tasks: the launches of a pair are the same word for word, their variables, their GPU preference
        and their passes included, but for the folder of the program (and LiteRT-LM's own one for the model's caches)."""
        new = {"litert-lm": "v99.0.0", "llama.cpp": "b99999"}
        pins = {**self.pins, **{f"b99999-{label}": {**p, "tag": new["llama.cpp"]} for label, p in self.pins.items() if p["tag"] == "b13368"}}
        task = SIX.strip().splitlines()
        chat = [r.replace(TASK, "short-chat").replace(" regime=warm", "") + ("" if "context-tokens=" in r else " context-tokens=2048") for r in task]
        plan = self.plan("\n".join(line for r in task + chat for line in (r, f"{r} beside={new[r.split()[1]]}")), pins)
        launches = {row.row_id: [] for row in plan.rows}
        for launch in ex.job_for_host(plan, r"C:\b")["launches"]:
            row = launch["id"].split("-")[0]
            words = json.dumps({**launch, "command": ex.dry_command(launch)}).replace("\\\\", "/").replace(row, "row")
            for old, plain in ((f"/@{new['litert-lm']}/", "/"), (f":@{new['litert-lm']}/", ":"), (f'"@{new["litert-lm"]}/', '"'),
                               (f"litert-{new['litert-lm']}", "litert-v0.21.0")):
                words = words.replace(old, plain)
            for release in new.values():
                words = words.replace(f"__beside{release}", "").replace(f"@{release}", "")
            launches[row].append(words)
        self.assertEqual(len(plan.rows), 24)
        for pinned, beside in zip(plan.rows[::2], plan.rows[1::2]):
            self.assertEqual((pinned.cell, pinned.beside, beside.beside), (beside.cell, "", new[pinned.runtime]))
            self.assertTrue(launches[pinned.row_id])
            self.assertEqual(launches[pinned.row_id], launches[beside.row_id], pinned.stem)

    def test_rows_refused(self):
        for text, want in (
                (f"windows litert-lm o/m {TASK} backend=npu file=m.litertlm", "not on the NPU"),
                (f"windows litert-lm o/m {TASK} backend=gpu regime=warm", "needs context-tokens="),
                (f"windows llama.cpp o/m {TASK} context-tokens=2048", "llama-bench sizes its own context"),
                (f"windows llama.cpp o/m {TASK} regime=warm", "regime=warm is a litert-lm"),
                ("windows litert-lm o/m short-chat backend=gpu regime=warm context-tokens=2048", "regime=warm is a litert"),
                ("windows litert-lm o/m endurance-chat-10m backend=gpu context-tokens=2048", "only prompt tasks and native"),
                (f"windows litert-lm o/m {TASK} backend=gpu cpu-threads=8 context-tokens=2048", "cpu-threads="),
                (f"windows litert-lm o/m {TASK} backend=cpu cpu-threads=0 context-tokens=2048", "cpu-threads="),
                (f"windows llama.cpp o/m {TASK} cpu-threads=8", "cpu-threads="),
                (f"windows llama.cpp o/m {TASK} backend=cuda threads=8", "threads= is an option of"),
                (f"windows litert-lm o/m {TASK} backend=gpu threads=8 context-tokens=2048", "threads= is an option of"),
                (f"windows litert-lm o/m {TASK} backend=cpu threads=8 threads-prompt=16 context-tokens=2048", "threads-prompt= goes with"),
                (f"windows litert-lm o/m {TASK} backend=cpu threads=8 cpu-threads=8 context-tokens=2048", "two ways to say one thing"),
                (f"windows llama.cpp o/m {TASK} threads=17", "a whole number from 1 to 16"),
                (f"windows llama.cpp o/m {TASK} threads=0", "a whole number from 1 to 16"),
        ):
            with self.subTest(text), self.assertRaisesRegex(ValueError, want):
                rwm.load_rows([self.cells(text + "\n")])

    def test_label_without_llama_bench(self):
        pins = {k: {f: v for f, v in pin.items() if f != "llama_bench_files"} for k, pin in self.pins.items()}
        with self.assertRaisesRegex(ValueError, "lists no llama_bench_files"):
            self.plan(pins=pins)


class Host(Case):
    """The executor's side, with no host to ask: any ssh here is an error."""

    def setUp(self):
        super().setUp()
        for name in ("ssh", "scp_up", "scp_down"):
            p = patch.object(ex, name, side_effect=AssertionError(f"{name} called"))
            p.start()
            self.addCleanup(p.stop)

    def dry_run(self) -> str:
        args = argparse.Namespace(dry_run=True, litert_label=LITERT_LABEL, extra_catalog=None, engines_dir=None)
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(ex.run(self.plan(), self.tmp / "none", args), 0)
        return out.getvalue()

    def test_dry_run_prints_every_command_line(self):
        out = self.dry_run().splitlines()
        for lines in COMMANDS.values():
            for launch_id, line in lines:
                self.assertTrue([x for x in out if x.startswith(f"{launch_id} x") and line in x], launch_id)
        for name in HOST_ENV:
            del os.environ[name]
        self.assertIn("%USERPROFILE%\\bench\\engines\\litert\\", self.dry_run())

    def test_job_options(self):
        self.assertEqual(ex.job_options(), [])
        os.environ.update(BENCH_WINDOWS_BETWEEN_RUNS_SECONDS="5", BENCH_WINDOWS_QUIET_WAIT_MINUTES="3",
                          BENCH_WINDOWS_STOP_AT="2099-01-02T11:50", BENCH_WINDOWS_RUN_TIMEOUT_SECONDS="600")
        want = datetime.datetime(2099, 1, 2, 11, 50).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(ex.job_options(), ["-BetweenRunsSeconds", "5", "-QuietWaitMinutes", "3", "-StopAt", want])
        command = ex.run_job_command(r"C:\b\jobs\i", r"C:\b\logs\i", purge=True)
        self.assertIn(f" -BetweenRunsSeconds 5 -QuietWaitMinutes 3 -StopAt {want} -PurgeEngineCaches", command)
        self.assertEqual(ex.job_for_host(self.plan(), r"C:\b")["runTimeoutSeconds"], 600)
        for name, value in (("BENCH_WINDOWS_STOP_AT", "2026-01-01T09:00"), ("BENCH_WINDOWS_STOP_AT", "11:50"),
                            ("BENCH_WINDOWS_BETWEEN_RUNS_SECONDS", "5s")):
            with self.subTest(value), patch.dict(os.environ, {name: value}), self.assertRaisesRegex(RuntimeError, name):
                ex.job_options()
        with patch.dict(os.environ, {"BENCH_WINDOWS_RUN_TIMEOUT_SECONDS": "0"}), self.assertRaises(RuntimeError):
            ex.job_for_host(self.plan(), r"C:\b")

    def test_alternating_qos_is_refused(self):
        with patch.dict(os.environ, {"BENCH_WINDOWS_ENGINE_QOS": "alt"}), self.assertRaisesRegex(RuntimeError, "alt"):
            self.dry_run()

    def extra_pins(self, entries: dict) -> None:
        path = self.tmp / "pins.json"
        path.write_text(json.dumps(entries), encoding="utf-8")
        os.environ["BENCH_EXTRA_PINS"] = str(path)

    def whole_run(self, name: str, change=None, done: str = "OK") -> tuple:
        """ex.run with the host's side faked -> (rc, what it said, the campaign folder, the job's command line)."""
        self.extra_pins({"windows_litert-lm": {"build-of-the-test": LITERT_PINS[LITERT_LABEL]}})
        args = argparse.Namespace(dry_run=False, litert_label="build-of-the-test", extra_catalog=None, engines_dir=None)
        plan, campaign, started = self.plan(), self.tmp / name, []
        os.environ["BENCH_WINDOWS_INVOCATION"] = "inv"
        with (patch.object(ex, "ssh"), patch.object(ex, "scp_up"), patch.object(ex, "check_litert_build"),
              patch.object(ex, "stage_llama"), patch.object(ex, "wait_job", return_value=done),
              patch.object(ex, "start_detached", side_effect=lambda command, clear="": started.append(command)),
              patch.object(ex, "scp_down", side_effect=lambda remote, local: self.host_run(plan, local / "inv", change)),
              contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(said)):
            rc = ex.run(plan, campaign, args)
        return rc, said.getvalue(), campaign, started[0]

    def test_a_whole_run_and_one_that_was_stopped(self):
        def stopped(launch, run, console, meta):
            return None if launch["id"].startswith(("r04-3", "r05")) else (console, meta)
        os.environ["BENCH_WINDOWS_STOP_AT"] = "2099-01-02T11:50"
        for name, change, done, want_rc, want_runs in (("whole", None, "OK", 0, 18),
                                                       ("cut", stopped, "FAILED stopped before r04-3-prefill_run1", 1, 14)):
            rc, said, campaign, started = self.whole_run(name, change, done)
            self.assertEqual(rc, want_rc, said)
            self.assertRegex(started, r" -StopAt 2099-01-0\dT\d\d:50:00Z$")
            lines = [ln for path in campaign.glob("*.jsonl") for ln in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(lines), want_runs)
            self.assertIn(f"{want_runs}/{want_runs} runs clean", said)
            self.assertEqual("of 18 planned runs did not run" in said, name == "cut")

    def test_no_account_name_reaches_the_results(self):
        paths = saved("profile-paths")

        def named(launch, run, console, meta):
            return console + paths, {**meta, "command": r"C:\Users\jdoe\bench\engines" + "\\" + meta["command"]}
        rc, said, campaign, _ = self.whole_run("named", named)
        self.assertEqual(rc, 0, said)
        texts = {p: p.read_bytes().lower() for p in campaign.rglob("*") if p.is_file()}
        self.assertEqual(len([p for p in texts if p.suffix == ".jsonl"]), 6)
        self.assertEqual([p.name for p, t in texts.items() if b"jdoe" in t.replace(b"jdoestuff", b"")], [])
        rec = json.loads((campaign / f"litert-lm-cpu_litert-community_Qwen3-0.6B_{TASK}__warm.jsonl").read_text().splitlines()[0])
        self.assertTrue(rec["conditions"]["engineCommand"].startswith("C:\\Users\\USER\\bench\\engines\\"))
        self.assertIs(rec["conditions"]["speculativeDecoding"], False)
        self.assertNotIn("warning", said)
        # the name on its own is not changed, and the executor says where it stands
        rc, said, _, _ = self.whole_run("bare", lambda launch, run, console, meta: (console + paths + "by jdoe\n", meta))
        self.assertRegex(said, r"warning: \S+r00_run1\.log: the account name stands 1 time")

    def test_a_label_in_both_registries_stops_before_the_host(self):
        # setUp's ssh and scp raise when they are called, so these stop before the host hears of the job
        with open(rwm.PINS_PATH, encoding="utf-8") as fh:
            registry = json.load(fh)
        llama_only = "".join(line + "\n" for line in SIX.splitlines() if "llama.cpp" in line)
        for section, label in (("litert-lm", LITERT_LABEL), ("llama.cpp", "b13368-win-cpu-x64")):
            self.extra_pins({f"windows_{section}": {label: registry[section][label]}})
            for dry in (False, True):
                args = argparse.Namespace(dry_run=dry, litert_label=LITERT_LABEL, extra_catalog=None, engines_dir=None)
                with self.subTest(f"{section} dry_run={dry}"), self.assertRaisesRegex(SystemExit, "is already"):
                    ex.run(self.plan(llama_only), self.tmp / "none", args)
        self.assertFalse((self.tmp / "none").exists())

    def test_job_files_and_staging(self):
        plan = self.plan()
        ex.write_job(plan, self.tmp)
        job = json.loads((self.tmp / "job.json").read_text(encoding="utf-8"))
        self.assertEqual({launch["exe"] for launch in job["launches"] if launch["tool"] != "litert"}, {"llama-bench.exe"})
        self.assertEqual(list((self.tmp / "prompts").iterdir()), [])
        asked = []
        with (patch.object(rwm, "fetch_engines", return_value={}),
              patch.object(ex, "host_mismatch", side_effect=lambda d, want: asked.append((d, set(want))) or []),
              contextlib.redirect_stdout(io.StringIO())):
            ex.stage_llama(plan, argparse.Namespace(engines_dir=None))
        self.assertEqual(len(asked), 3)
        for _, names in asked:
            self.assertLessEqual({"llama-bench.exe", "llama-bench-impl.dll", "llama-cli.exe", "llama.dll"}, names)


OTHER_GGUF = "gemma-4-E2B-it-Q4_K_M.gguf"


class KeptRuns(Case):
    """A resumed job keeps the runs it has by their row number: each has to be the run its row would make today."""

    TEXT = f"windows llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat runs=2 context-tokens=2048 file={GGUF}\n"
    LITERT_TEXT = f"windows litert-lm litert-community/Qwen3-0.6B short-chat backend=cpu runs=2 context-tokens=2048 file={LITERT_FILE}\n"

    def logs_of(self, text: str, name: str, start=None) -> pathlib.Path:
        """The host's logs of a plan as run_job.ps1 writes them: a run's JSON names the tool alone, its start line in
        job.log the whole path; start(launch, line) edits that line."""
        plan = self.plan(text)
        logs = self.tmp / name / "host-logs" / "inv"
        prompts = patch.object(sys.modules[__name__], "console_of", return_value="") if text == self.TEXT else contextlib.nullcontext()
        with prompts:
            self.host_run(plan, logs, lambda launch, run, console, meta: (
                console, {**meta, "command": meta["command"].split("\\", 1)[1]}))
        lines = [f"[2026-12-23T10:15:00.5000000+09:00] {launch['id']}_run{run} start: {ex.dry_command(launch)}"
                 for launch in plan.job["launches"] for run in range(1, launch["runs"] + 1)]
        (logs / "job.log").write_text("\r\n".join([start(line) if start else line for line in lines]), encoding="utf-8")
        return logs

    def refused(self, plan, logs: pathlib.Path, *words, litert_dir: str = "litert-v0.21.0") -> None:
        """write_records stops, names what differs, and has written no record."""
        campaign = logs.parent.parent
        with self.assertRaises(RuntimeError) as stopped, contextlib.redirect_stdout(io.StringIO()):
            rwm.write_records(plan, campaign, "inv", litert_label=LITERT_LABEL, pins=self.pins, litert_pins=LITERT_PINS,
                              litert_dir=litert_dir)
        for word in words:
            self.assertIn(word, str(stopped.exception))
        self.assertEqual(list(campaign.glob("*.jsonl")), [])

    def test_the_same_rows_pass(self):
        logs = self.logs_of(SIX, "same")
        with contextlib.redirect_stderr(io.StringIO()) as warned:
            self.assertEqual(rwm.check_runs(self.plan(), logs, "litert-v0.21.0"), 27)
            self.assertEqual(rwm.check_runs(self.plan(), logs, "builds\\litert-v0.21.0\\"), 27)
            self.assertEqual(rwm.check_runs(self.plan(), logs), 27)
            self.assertEqual(rwm.check_runs(self.plan(self.TEXT), self.logs_of(self.TEXT, "text")), 2)
            self.assertEqual(rwm.check_runs(self.plan(self.LITERT_TEXT), self.logs_of(self.LITERT_TEXT, "litert-text")), 2)
        self.assertEqual(warned.getvalue(), "")

    def test_another_model_file(self):
        logs = self.logs_of(SIX, "model")
        other = SIX.replace(f"unsloth/Qwen3-0.6B-GGUF {TASK} runs", f"org/other {TASK} runs").replace(
            f"file={GGUF}", f"file={OTHER_GGUF}", 1)
        with patch.object(sys.modules[__name__], "SPECS", SPECS + [f"llama.cpp:org/other={OTHER_GGUF}:10"]):
            plan = self.plan(other)
        self.refused(plan, logs, "r03-2-decode_run1", f"model file is {GGUF}, the row's is {OTHER_GGUF}")

    def test_another_litert_folder(self):
        logs = self.logs_of(SIX, "folder")
        self.refused(self.plan(), logs, "r00_run1", "engine folder is litert-v0.21.0, the row's is litert-v0.22.0",
                     litert_dir="litert-v0.22.0")
        # an importer that does not know the folder: host.json holds one start's hashes, so the runs have to be of one
        logs = self.logs_of(SIX, "two", lambda line: line.replace("litert-v0.21.0", "litert") if "r02_run3" in line else line)
        self.refused(self.plan(), logs, "r02_run3: the run's engine folder is litert, the row's is litert-v0.21.0",
                     litert_dir="")

    def test_a_release_beside_the_pinned_one_has_a_folder_of_its_own(self):
        """As run_job.ps1 names them; windows_week_selftest.py runs two releases through a whole week."""
        tools = ("litert", "litert@v0.22.0", "llama-gpu", "llama-gpu@b99999")
        self.assertEqual([rwm.engine_folder(tool, "litert-v0.21.0") for tool in tools],
                         ["litert-v0.21.0", "litert-v0.22.0", "llama-gpu", "llama-gpu@b99999"])
        self.assertIn(f"\\engines\\litert-v0.22.0\\{rwm.LITERT_EXE}", ex.dry_command({"tool": "litert@v0.22.0", "args": []}))

    def test_another_backend_and_another_prompt(self):
        rows = [line for line in SIX.splitlines() if "llama.cpp" in line]
        logs = self.logs_of("\n".join(rows) + "\n", "order")
        self.refused(self.plan("\n".join(rows[::-1]) + "\n"), logs,
                     "r00-1-prefill_run1: the run's engine folder is llama-cpu, the row's is llama-gpu")
        logs = self.logs_of(self.LITERT_TEXT, "prompt")
        self.refused(self.plan(self.LITERT_TEXT.replace("short-chat", "long-context-1024-gen256")), logs,
                     "prompt file is short-chat.txt, the row's is long-context-1024-gen256.txt")

    def test_another_pass_count(self):
        for name, text in (("litert", self.LITERT_TEXT), ("server", self.TEXT)):
            with self.subTest(name):
                logs = self.logs_of(text, f"passes-{name}")
                three = rwm.plan_job([self.cells(text)], "c", self.pins, rwm.parse_model_specs(SPECS), llama_tag="b13368", passes=3)
                self.refused(three, logs, "r00_run1: the run's pass count is 2, the row's is 3")

    def test_another_request_to_llama_server(self):
        """No log names the text a llama-server got: the request in the job folder says it, before a job starts again."""
        logs = self.logs_of(self.TEXT, "request")
        plan, job = self.plan(self.TEXT), self.tmp / "job"
        job.mkdir()
        ex.write_job(plan, job)
        on_host = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (job / "requests").iterdir()}
        asked = []

        def mismatch(folder, want):
            asked.append(folder)
            return sorted(name for name, sha in want.items() if on_host.get(name) != sha)
        with (patch.object(ex, "ssh", return_value=argparse.Namespace(stdout="True\n")), patch.object(ex, "host_mismatch", mismatch),
              patch.object(ex, "bring_logs", side_effect=lambda remote, local: shutil.copytree(logs, local)),
              contextlib.redirect_stdout(io.StringIO())):
            ex.check_kept_runs(plan, r"C:\b\logs\inv", r"C:\b\jobs\inv")
            self.assertEqual(asked, [r"C:\b\jobs\inv\requests"])
            other = self.plan(self.TEXT.replace("short-chat", "long-context-1024-gen256"))
            with self.assertRaisesRegex(RuntimeError, r"r00\.json is missing or holds another request"):
                ex.check_kept_runs(other, r"C:\b\logs\inv", r"C:\b\jobs\inv")
            on_host.clear()
            with self.assertRaisesRegex(RuntimeError, r"r00\.json is missing or holds another request"):
                ex.check_kept_runs(plan, r"C:\b\logs\inv", r"C:\b\jobs\inv")
            # a row that kept nothing is not asked for
            for path in logs.glob("r00_run*.json"):
                path.unlink()
            del asked[:]
            ex.check_kept_runs(plan, r"C:\b\logs\inv", r"C:\b\jobs\inv")
            self.assertEqual(asked, [])

    def test_another_context_size(self):
        logs = self.logs_of(self.TEXT, "context")
        self.refused(self.plan(self.TEXT.replace("context-tokens=2048", "context-tokens=4096")), logs,
                     "r00_run1: the run's context size is 2048, the row's is 4096",
                     "r00_run2: the run's context size is 2048, the row's is 4096")

    def test_what_the_logs_do_not_name_is_said(self):
        logs = self.logs_of(SIX, "unread")
        (logs / "job.log").unlink()
        with contextlib.redirect_stderr(io.StringIO()) as warned:
            rwm.check_runs(self.plan(), logs, "litert-v0.21.0")
        self.assertIn("not compared with the rows", warned.getvalue())
        self.assertIn("r00_run1 engine folder", warned.getvalue())

    def test_paths_with_spaces(self):
        for command, want in ((r'llama-cli.exe -m "C:\Users\Jane Q\m x\a.gguf" -c 8 -f C:\j\p.txt', ("a.gguf", "p.txt")),
                              (r'"--model_path=C:\my models\b.litertlm" --input_prompt_file=C:\j\q.txt', ("b.litertlm", "q.txt"))):
            self.assertEqual((rwm.command_file(command, ("--model_path=", "-m")),
                              rwm.command_file(command, ("--input_prompt_file=", "-f"))), want)
        self.assertEqual(rwm.tool_folder(r"GGML_VK_VISIBLE_DEVICES=0 C:\my bench\engines\llama-gpu\llama-cli.exe -m x"),
                         "llama-gpu")
        self.assertEqual(rwm.tool_folder("GGML_VK_VISIBLE_DEVICES=0 llama-cli.exe -m x"), "")

    def resume(self, text: str, there: str = "True") -> tuple:
        """ex.run of a resumed job over kept logs of SIX -> (the job's command lines started, what it said)."""
        self.n = getattr(self, "n", 0) + 1
        started, logs = [], self.logs_of(SIX, f"kept-{self.n}")
        os.environ["BENCH_WINDOWS_INVOCATION"] = "inv"
        args = argparse.Namespace(dry_run=False, litert_label=LITERT_LABEL, extra_catalog=None, engines_dir=None)

        def bring(remote, local):
            shutil.copytree(logs, local / "inv")
        with (patch.object(ex, "ssh", return_value=argparse.Namespace(stdout=there + "\n")), patch.object(ex, "scp_up"),
              patch.object(ex, "check_litert_build"), patch.object(ex, "stage_llama"),
              patch.object(ex, "wait_job", return_value="OK"), patch.object(ex, "scp_down", side_effect=bring),
              patch.object(ex, "start_detached", side_effect=lambda command, clear="": started.append(command)),
              contextlib.redirect_stdout(io.StringIO()) as said, contextlib.redirect_stderr(said)):
            try:
                ex.run(self.plan(text), self.tmp / f"camp-{self.n}", args)
            except RuntimeError as exc:
                return started, f"{said.getvalue()}error: {exc}"
        return started, said.getvalue()

    def test_a_resumed_job_with_other_rows_does_not_start(self):
        started, said = self.resume(SIX)
        self.assertEqual(len(started), 1, said)
        self.assertIn("27 launch(es) kept from earlier starts are these rows'", said)
        rows = SIX.strip().splitlines()
        started, said = self.resume("\n".join(rows[:3] + rows[:2:-1]) + "\n")
        self.assertEqual(started, [])
        self.assertRegex(said, r"error: inv: runs of this invocation are not the runs of these rows")
        # rows whose names the kept runs do not bear use none of them, and that is said
        started, said = self.resume("\n".join(rows[3:] + rows[:3]) + "\n")
        self.assertEqual(len(started), 1, said)
        self.assertRegex(said, r"no row of this list asks for .*r00_run1")
        # nothing kept yet: the job starts, and the import still checks what it brings
        started, said = self.resume(SIX, there="False")
        self.assertEqual(len(started), 1, said)
        self.assertIn("nothing to keep", said)

    def test_the_import_uses_the_folder_of_this_start(self):
        with patch.object(rwm, "write_records", return_value=(18, 18)) as wrote:
            self.resume(SIX, there="False")
            self.assertEqual(wrote.call_args.kwargs["litert_dir"], "litert-v0.21.0")
            del os.environ["BENCH_WINDOWS_LITERT_DIR"]
            self.resume(SIX, there="False")
            self.assertEqual(wrote.call_args.kwargs["litert_dir"], "litert")


class AccountName(Case):
    """scripts/hide_windows_account.py: the profile folder's name in every spelling, and nothing else."""

    def test_every_spelling(self):
        data = (DATA / "profile-paths.console.txt").read_bytes()
        want = (DATA / "profile-paths.expected.txt").read_bytes()
        names = hide_windows_account.account_names(data)
        self.assertEqual(names, {b"jdoe"})
        new, n = hide_windows_account.hide(data, names)
        self.assertEqual(new.decode().splitlines(), want.decode().splitlines())
        self.assertEqual((new, n), (want, 16))
        self.assertEqual(hide_windows_account.account_names(new), set())  # a second pass finds nothing

    def test_other_names(self):
        for text, want in (
                (r"at C:\Users\Jane Q Doe\bench, in C:\Users\Jane Q Doe", r"at C:\Users\USER\bench, in C:\Users\USER"),
                (r"C:\Users\JANEQD~1\AppData C:\Users\a.b-c\x", r"C:\Users\USER\AppData C:\Users\USER\x"),
                (r"C:\Users\ann and /tmp/x, C:\Users\ann\y", r"C:\Users\USER and /tmp/x, C:\Users\USER\y"),
                ("C:\\Users\\\u5c71\u7530\\x \"C:\\\\Users\\\\\\u5c71\\u7530\\\\x\"", r'C:\Users\USER\x "C:\\Users\\USER\\x"'),
        ):
            data = text.encode()
            with self.subTest(text):
                self.assertEqual(hide_windows_account.hide(data, hide_windows_account.account_names(data))[0].decode(), want)

    def test_command_on_a_finished_folder(self):
        camp = self.tmp / "camp"
        logs = camp / "host-logs" / "inv"
        logs.mkdir(parents=True)
        record = {"conditions": {"engineCommand": r"C:\Users\jdoe\tool.exe -m C:\Users\jdoe\m"}, "metrics": {"x": 1.5}}
        (camp / "a.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
        (logs / "r00_run1.log").write_bytes(b"\x83\x47\x83\x89 C:\\Users\\jdoe\\m\r\n")  # not UTF-8, CRLF
        (logs / "job.done").write_text("OK", encoding="utf-8")
        before = {p: p.read_bytes() for p in camp.rglob("*") if p.is_file()}

        def command(*args) -> tuple:
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
                return hide_windows_account.main([*args, str(camp)]), out.getvalue()
        rc, said = command("--check")
        self.assertEqual((rc, {p: p.read_bytes() for p in camp.rglob("*") if p.is_file()}), (1, before))
        self.assertIn("3 path(s) in 2 file(s)", said)
        self.assertEqual(command()[0], 0)
        self.assertEqual(json.loads((camp / "a.jsonl").read_text()),
                         {"conditions": {"engineCommand": r"C:\Users\USER\tool.exe -m C:\Users\USER\m"}, "metrics": {"x": 1.5}})
        self.assertEqual((logs / "r00_run1.log").read_bytes(), b"\x83\x47\x83\x89 C:\\Users\\USER\\m\r\n")
        self.assertEqual(command("--check")[0], 0)
        self.assertEqual({p.name for p in camp.rglob("*") if p.is_file()}, {"a.jsonl", "r00_run1.log", "job.done"})
        (logs / "r00_run2.log").write_text("C:\\Users\\jdoe\\m, run by jdoe\n", encoding="utf-8")
        rc, said = command()
        self.assertEqual(rc, 1)
        self.assertIn("r00_run2.log: the name stands 1 time(s) outside a path", said)
        self.assertNotIn("jdoe", said)


class Records(Case):
    def test_windows_native_prefill(self):
        import session_check
        self.records(SIX.strip().splitlines()[1], name="current")
        items = session_check.measurement_rows(str(self.campaign), "results/raw/current", {})
        path, _ = build_summary.build_device([str(self.campaign)], str(self.tmp / "summary"))
        with open(path, newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual((len(items), len(rows)), (3, 15))
        when = session_check.parse_time(items[0][2]["timestamp"])
        for factor, changes, drops in ((2, {}, [50]), (1, {}, []), (2, {"engine_version": "v0.20.0"}, []),
                                       (2, {"counted_pass": "4"}, [])):
            check = session_check.Check(str(self.campaign), {
                "repos": {}, "prefill_seen": [], "hist_cache": {}, "history": None,
                "sitting_of": lambda raw, name: name, "admission": lambda raw: {}})
            check.repo._history = [dict(row, campaign="results/raw/last-dashboard-v1-pc-windows",
                                        timestamp=(when - datetime.timedelta(hours=1)).isoformat(),
                                        prefill_tps=str(float(row["prefill_tps"]) * factor), **changes) for row in rows]
            check.check_cell_prefill("gpu", items, when)
            self.assertEqual([f["drop"] for f in check.falls], drops)
            self.assertEqual(check.ctx["prefill_seen"][0]["previous"] is None, bool(changes))
            check.check_release_prefill()
            self.assertEqual([f["rule"] for f in check.findings], ["prefill-drop"] * len(drops))
        items[0][1]["conditions"]["launchPasses"][-1].pop("pass")
        check.check_cell_prefill("gpu", items, when)
        self.assertIsNone(check.ctx["prefill_seen"][-1]["previous"])

    def test_host_unit(self):
        for unit in (None, "0123456789"):
            with self.subTest(unit=unit):
                _, total, _, arms = self.records(name=str(unit), unit=unit)
                self.assertEqual(total, 18)
                self.assertEqual({("unit" in r, r.get("unit")) for records in arms.values() for r in records},
                                 {(unit is not None, unit)})

    def test_native_prompt_records(self):
        for text in (False, True):
            rows = SIX.replace("regime=warm", "regime=warm native-prompt=text") if text else SIX
            clean, total, planned, by_arm = self.records(rows, name=f"prompt-{text}")
            self.assertEqual((clean, total, planned), (18, 18, 18), self.said)
            self.check_numbers(by_arm)
            for arm, records in by_arm.items():
                reads = text and arm.startswith("litert-lm")
                for record in records:
                    self.assertEqual(record["conditions"].get("nativePrompt"), "text" if reads else None)
                    self.assertEqual("+text-prompt" in record["metrics"]["harnessStamp"], reads)

    def test_every_arm(self):
        clean, total, planned, by_arm = self.records()
        self.assertEqual((clean, total, planned), (18, 18, 18), self.said)
        self.check_numbers(by_arm)
        for arm, recs in by_arm.items():
            for run, rec in enumerate(recs, 1):
                c, m = rec["conditions"], rec["metrics"]
                # run 1 built the caches of its engine or driver; llama.cpp on the CPU builds none
                built = run == 1 and arm != "llama.cpp"
                self.assertEqual((m["coldRun"], m["firstEver"], c["launchFirstEver"]), (False, built, built), arm)
                self.assertNotIn("protocolFlags", c)
                self.assertEqual((c["exitCode"], rec["task"], rec["schemaVersion"]), (0, TASK, 1))
                self.assertEqual(rec["device"]["modelIdentifier"], "Test laptop")
                self.assertEqual(m["memoryPeakResidentMB"], 1000 + (run if arm.startswith("litert") else 1))
                self.assertTrue((self.campaign / rec["provenance"]["rawLog"]).is_file())
                self.assertEqual(rec["provenance"]["harness"], ex.HARNESS)
        self.assertEqual(len({r["id"] for recs in by_arm.values() for r in recs}), 18)

        for arm in WARMUP:
            for rec in by_arm[arm]:
                c = rec["conditions"]
                self.assertEqual((c["regime"], c["contextTokens"], c["elapsedSeconds"]), ("warm", 2048, 10.25))
                self.assertEqual((c["warmupIteration"]["promptTokensPerSecond"],
                                  c["warmupIteration"]["decodeTokensPerSecond"]), WARMUP[arm])
                self.assertEqual((c["nativeBenchmark"]["measuredIterations"], c["nativeBenchmark"]["countsMatch"]), ([2, 3, 4], True))
                self.assertEqual(rec["metrics"]["harnessStamp"], rwm.HARNESS_STAMP + "+passes-2-4")
                # every iteration is kept with what its own BenchmarkInfo says
                prompt, reply = MEASURED[arm]
                self.assertEqual([(p["pass"], p["promptTokensPerSecond"], p["decodeTokensPerSecond"]) for p in c["launchPasses"]],
                                 [(1, *WARMUP[arm])] + [(n, round(prompt * f, 2), round(reply * f, 2)) for n, f in enumerate(PASSES, 2)])
                self.assertEqual({(p["promptTokenCount"], p["generatedTokenCount"], p["endReason"], tuple(p["flags"])) for p in c["launchPasses"]},
                                 {(1024, 256, "token count", ())})
                self.assertEqual(rec["metrics"]["firstTokenLatencyMS"], c["launchPasses"][3]["firstTokenLatencyMS"])
                self.assertEqual(rec["model"]["onDiskSizeBytes"], 343490560)
                self.assertEqual(c["hostBefore"], {"quietGate": "quiet"})
        self.assertEqual(by_arm["litert-lm-cpu"][0]["conditions"]["threads"], 4)
        self.assertIn(NVIDIA, by_arm["litert-lm-gpu"][0]["conditions"]["gpuAdapter"])
        self.assertIn("Integrated GPU", by_arm["litert-lm-gpu-igpu"][0]["conditions"]["gpuAdapter"])
        self.assertEqual(by_arm["litert-lm-gpu-igpu"][0]["conditions"]["gpuPreference"], "GpuPreference=1;")

        for arm, device in (("llama.cpp", None), ("llama.cpp-cuda", "CUDA0"), ("llama.cpp-gpu", "Vulkan0")):
            for rec in by_arm[arm]:
                c = rec["conditions"]
                self.assertNotIn("regime", c)  # as the phones' llama.cpp records
                self.assertEqual((c["contextTokens"], c.get("ggmlDevice")), (1280, device))
                self.assertEqual(rec["metrics"]["harnessStamp"], rwm.HARNESS_STAMP + "+llama-bench-d1024+passes-2-4")
                # one untimed prompt pass before the prompt's repetitions, one untimed token before the reply's
                self.assertEqual([(p["pass"], p["promptTokensPerSecond"], p["decodeTokensPerSecond"], p["firstTokenLatencyMS"]) for p in c["launchPasses"]],
                                 [(2, 115.432, 11.9, None), (3, 128.334, 11.5, None), (4, 160.973, 11.7, None), (5, 154.491, 20.3, None)])
                self.assertEqual([t["samples_ts"] for x in c["launches"] for t in x["llamaBenchTests"]],
                                 [[115.432, 128.334, 160.973, 154.491, 160.855], [9.1, 11.9, 11.5, 11.7, 20.3]])
                self.assertTrue(rec["engineArtifact"].startswith("llama-bench.exe sha256:e6c2565b4a9e207f"))
                self.assertEqual([x["phase"] for x in c["launches"]], ["prefill", "decode"])
                self.assertEqual([[(t["n_prompt"], t["n_gen"], t["n_depth"]) for t in x["llamaBenchTests"]]
                                  for x in c["launches"]], [[(1024, 0, 0)], [(0, 256, 1024)]])
                # the launches start 30 s apart and take 10.25 s each
                self.assertEqual((c["elapsedSeconds"], c["launches"][1]["cooldownBeforeSeconds"]), (40.25, 19.8))
                joined = (self.campaign / rec["provenance"]["rawLog"]).read_text(encoding="utf-8")
                self.assertRegex(joined, r"(?s)^===LAUNCH 1/2 prefill===\n.*\n===LAUNCH 2/2 decode===\n")
        self.assertEqual(by_arm["llama.cpp"][0]["timestamp"], "2026-12-23T01:19:30Z")

    def test_summary_and_dashboard_read_the_records(self):
        def faster(launch, run, console, meta):  # different runs, so the page's number has to be the median of the launches' numbers
            if launch["id"] == "r00":
                console = console.replace("Decode Speed: 52.00", f"Decode Speed: {51 + run}.00")
            return console, meta

        self.records(change=faster)
        out, dash = self.tmp / "summary", self.tmp / "dash"
        with patch.object(build_summary, "ROOT", str(self.tmp)), contextlib.redirect_stdout(io.StringIO()):
            build_summary.main(["--raw-dir", str(self.tmp / "raw"), "--out-dir", str(out)])
            rc = render_dashboard.main([
                "--cells", str(self.cells(SIX)), "--summary-csv", str(out / "device-runs.csv"),
                "--raw-dir", str(self.tmp / "raw"), "--schedule", str(self.tmp / "none.json"),
                "--md", str(dash / "DASHBOARD.md"), "--out-dir", str(dash)])
        self.assertEqual(rc, 0)
        with open(out / "device-runs.csv", newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        # a row for each pass: five of LiteRT-LM's launches, passes 2 to 5 of llama-bench's, whose untimed first one has no number
        self.assertEqual(({r["platform"] for r in rows}, len(rows)), ({"windows"}, 9 * 5 + 9 * 4))
        self.assertEqual({(r["runtime"].split("-")[0], r["launch_pass"]) for r in rows if r["cold_run"] == "True"}, {("litert", "1")})
        self.assertEqual({r["counted_pass"] for r in rows}, {"5"})
        # no row repeats the repetitions that have rows; the one reply repetition without a row stands on the pass after it
        self.assertEqual({r["prefill_tps_counted"] + r["decode_tps_counted"] for r in rows}, {""})
        self.assertEqual({(r["runtime"].split("-")[0], r["launch_pass"]) for r in rows if r["decode_tps_before"]}, {("llama.cpp", "2")})
        cells = json.loads((dash / "dashboard-v1.json").read_text(encoding="utf-8"))["cells"]
        got = {c["arm"]: (c["status"], c["decode_tps"], c["n"]) for c in cells}
        # run 1 built the caches and counts in no number, so two of the three are left; the one of llama.cpp's CPU row builds none
        want = {arm: ("measured", round(tps[1], 1), 3 if arm == "llama.cpp" else 2) for arm, tps in MEASURED.items()}
        want["litert-lm-cpu"] = ("measured", 53.5, 2)
        self.assertEqual({arm: (s, round(t, 1), n) for arm, (s, t, n) in got.items()}, want)
        # the record alone says the same as its passes in the summary, and the fifth pass is seen
        cold = {c["arm"]: (c["cold_prefill_tps"], c["cold_tps"]) for c in cells}
        self.assertEqual(cold, {arm: WARMUP.get(arm, (None, None)) for arm in MEASURED})
        for c in cells:
            faster = ("prompt 20 %, reply 74 %" if c["arm"].startswith("llama") else
                      f"prompt 30 %, reply {26 if c['arm'] == 'litert-lm-cpu' else 30} %, first token ")
            self.assertTrue(c["still_rising"].startswith(f"still rising: pass 5 over the middle of passes 2 to 4, {faster}"), c["still_rising"])

    def test_cpu_threads(self):
        """cpu-threads=<N>: the flag on that row only, an arm of its own, and a run whose log states another count flagged."""
        default = SIX.strip().splitlines()[0]
        text = f"{default}\n{default} cpu-threads=8\n"
        launches = ex.job_for_host(self.plan(text), r"C:\b")["launches"]
        self.assertEqual([ex.dry_command(launch) for launch in launches],
                         [COMMANDS["litert-lm-cpu"][0][1], COMMANDS["litert-lm-cpu"][0][1] + " --num_cpu_threads=8"])

        def log_of(states):
            def change(launch, run, console, meta):
                asked = "--num_cpu_threads=8" in launch["args"]
                return (console.replace("number_of_threads: 4", f"number_of_threads: {states}") if asked else console), meta
            return change

        clean, total, _, by_arm = self.records(text, log_of(8), name="as-asked")
        self.assertEqual((clean, total), (6, 6), self.said)
        self.assertEqual({arm: [r["conditions"]["threads"] for r in recs] for arm, recs in by_arm.items()},
                         {"litert-lm-cpu": [4] * 3, "litert-lm-cpu-threads8": [8] * 3})
        labels = {r["model"]["quantization"] for recs in by_arm.values() for r in recs}
        self.assertEqual(len(labels), 1, labels)

        clean, total, _, by_arm = self.records(text, log_of(4), name="another-count")
        self.assertEqual((clean, total), (3, 6), self.said)
        self.assertEqual([r["conditions"]["protocolFlags"] for r in by_arm["litert-lm-cpu-threads8"]],
                         [["cpu-threads-mismatch"]] * 3)

        plat, rt, _, _, opts = validate_cells.parse_line(text.splitlines()[1])
        self.assertEqual(render_dashboard.arm_of(plat, rt, opts), "litert-lm-cpu-threads8")
        errors = [validate_cells.validate_file(str(self.cells(t)))
                  for t in (text, text.replace("cpu-threads=8", "cpu-threads=0"), text.replace(" cpu-threads=8", ""))]
        self.assertEqual([bool(e[0] if isinstance(e, tuple) else e) for e in errors], [False, True, True], errors)

    def test_threads_of_the_rows(self):
        """threads= and threads-prompt=: the flag of each launch, the same arm, both counts in the record, another count flagged."""
        litert, llama = (line for line in SIX.strip().splitlines() if "backend=cpu" in line or "backend" not in line)
        text = f"{litert} threads=8\n{llama} threads=8 threads-prompt=16\n"
        launches = {x["id"]: ex.dry_command(x) for x in ex.job_for_host(self.plan(text), r"C:\b")["launches"]}
        self.assertEqual(launches["r00"], COMMANDS["litert-lm-cpu"][0][1] + " --num_cpu_threads=8")
        self.assertEqual([launches[f"r01-1-{phase}"] for phase in ("prefill", "decode")],
                         [f"{line} -t {n}" for (_, line), n in zip(COMMANDS["llama.cpp"], (16, 8))])

        def log_of(wrong):
            def change(launch, run, console, meta):
                console = console.replace("number_of_threads: 4", "number_of_threads: 8")
                asked = launch["args"][launch["args"].index("-t") + 1] if "-t" in launch["args"] else ""
                if asked:
                    console = re.sub(r'"n_threads": \d+', f'"n_threads": {7 if wrong and asked == "16" else asked}', console)
                return console, meta
            return change

        clean, total, _, by_arm = self.records(text, log_of(False), name="as-asked")
        self.assertEqual((clean, total, set(by_arm)), (6, 6, {"litert-lm-cpu", "llama.cpp"}), self.said)
        for arm, want, stamp in (("litert-lm-cpu", (8, None, {"prompt": 8, "reply": 8}), "+threads-8"),
                                 ("llama.cpp", (8, 16, {"prompt": 16, "reply": 8}), "+threads-16-8")):
            for r in by_arm[arm]:
                c = r["conditions"]
                self.assertEqual((c["threads"], c.get("threadsPrompt"), c["threadsAsked"]), want)
                self.assertTrue(r["metrics"]["harnessStamp"].endswith(stamp), r["metrics"]["harnessStamp"])
        clean, total, _, by_arm = self.records(text, log_of(True), name="another-count")
        self.assertEqual((clean, total), (3, 6), self.said)
        self.assertEqual([r["conditions"]["protocolFlags"] for r in by_arm["llama.cpp"]], [["cpu-threads-mismatch"]] * 3)
        self.assertNotIn("promptTokensPerSecond", by_arm["llama.cpp"][0]["metrics"])

    def test_the_threads_file(self):
        import windows_week as ww
        path, head = self.tmp / "winpc-cpu-threads.json", '{"schema":"windows-cpu-threads.v1"'
        both = {"litert-lm": {"threads": 8}, "llama.cpp": {"threads": 8, "threads-prompt": 16}}
        # A list that opts into thread overrides. The weekly package rows use the defaults.
        rows = [line + (" threads=4" if "backend=cpu" in line else " threads=16 threads-prompt=16" if "backend=" not in line else "")
                for line in SIX.strip().splitlines()]
        original = rwm.load_rows([self.cells("\n".join(rows))])
        self.assertEqual(ww.cpu_threads(path), ({}, "CPU threads: the rows' own numbers (no winpc-cpu-threads.json)"))
        for text, want, words in (
                (head + ',"litert-lm":8,"llama.cpp":{"prompt":16,"reply":8}}', both,
                 "CPU threads: LiteRT-LM 8, llama.cpp 16 for the prompt and 8 for the reply, for this run (winpc-cpu-threads.json)"),
                (head + ',"litert-lm":8}', {"litert-lm": both["litert-lm"]}, "LiteRT-LM 8, llama.cpp as in its rows"),
                (head + ',"llama.cpp":{"prompt":16,"reply":8}}', {"llama.cpp": both["llama.cpp"]}, "LiteRT-LM as in its rows, llama.cpp 16"),
                (head + "}", {}, "names no engine"), ("", {}, "it is empty"), ("  \n", {}, "it is empty"), ("{", {}, "is not used"),
                ("[8, 16]", {}, "schema"), ('{"litert-lm":8}', {}, "schema"), (head + ',"litert-lm":0}', {}, "not a whole number from 1 to 16"),
                (head + ',"litert-lm":17}', {}, "not a whole number"), (head + ',"litert-lm":"8"}', {}, "not a whole number"),
                (head + ',"litert-lm":8.0}', {}, "not a whole number"), (head + ',"litert-lm":true}', {}, "not a whole number"),
                (head + ',"litert-lm":null}', {}, "not a whole number"), (head + ',"litert-lm":8,"llama.cpp":8}', {}, "needs prompt and reply"),
                (head + ',"litert-lm":8,"llama.cpp":{"prompt":16}}', {}, "needs prompt and reply"),
                (head + ',"litert-lm":8,"llama.cpp":{"prompt":16,"reply":32}}', {}, "llama.cpp's reply is 32"),
                (head + ',"litertlm":8}', {}, "it names litertlm")):
            path.write_text(text, encoding="utf-8")
            got, said = ww.cpu_threads(path)
            self.assertEqual(got, want, text)
            self.assertIn(words, said)
            sent = [ww.with_threads(row, got) for row in rows]
            for row, new in zip(original, rwm.load_rows([self.cells("\n".join(sent))])):
                own = {"litert-lm-cpu": ("litert-lm", (4, 4)), "llama.cpp": ("llama.cpp", (16, 16))}.get(row.arm, ("", (0, 0)))
                other = want.get(own[0])
                asked = (other.get("threads-prompt", other["threads"]), other["threads"]) if other else own[1]
                self.assertEqual((new.asked_threads("prefill"), new.asked_threads("decode")), asked)
                # nothing else of the row changes
                self.assertEqual(dataclasses.replace(new, threads=0, threads_prompt=0), dataclasses.replace(row, threads=0, threads_prompt=0))
            if not want:
                self.assertEqual(sent, rows)
        path.write_bytes(b"\xff\xfe\x00")
        self.assertEqual(ww.cpu_threads(path)[0], {})
        path.unlink()
        path.mkdir()
        self.assertEqual(ww.cpu_threads(path)[0], {})
        trial = rows[0].replace(" threads=4", " cpu-threads=8")
        self.assertEqual(ww.with_threads(trial, both), trial)  # an arm of its own keeps its count

    def flagged(self, change, arm: str, flags: list, clean: int, total: int = 18) -> list:
        self.n = getattr(self, "n", 0) + 1
        got_clean, got_total, _, by_arm = self.records(change=change, name=f"camp-{self.n}")
        self.assertEqual((got_clean, got_total), (clean, total), self.said)
        bad = [r for r in by_arm.get(arm, []) if r["conditions"].get("protocolFlags")]
        self.assertEqual([r["conditions"]["protocolFlags"] for r in bad], [flags] * len(bad))
        for other, recs in by_arm.items():
            if other != arm:
                self.assertFalse([r for r in recs if "protocolFlags" in r["conditions"]], other)
        return bad

    @staticmethod
    def on(launch_id: str, run: int, edit):
        """A change for host_run: edit(console, meta) on one launch."""
        return lambda launch, k, console, meta: (
            edit(console, meta) if (launch["id"], k) == (launch_id, run) else (console, meta))

    def test_missing_number(self):
        def one_iteration(console, meta):
            return console[:console.index("I0000 00:00:1798000009.000002")], meta
        rec, = self.flagged(self.on("r00", 2, one_iteration), "litert-lm-cpu",
                            ["benchmark-iteration-count-1-expected-5"], 17)
        self.assertNotIn("decodeTokensPerSecond", rec["metrics"])
        self.assertEqual(rec["conditions"]["warmupIteration"]["decodeTokensPerSecond"], 50.0)

        rec, = self.flagged(self.on("r03-2-decode", 1, lambda c, m: (c.replace('"n_gen": 256', '"n_gen": 128'), m)),
                            "llama.cpp", ["decode-token-count-mismatch"], 17)
        self.assertEqual((rec["metrics"].get("promptTokensPerSecond"), rec["metrics"].get("decodeTokensPerSecond")), (None, None))
        self.assertEqual(rec["conditions"]["launchPasses"][0]["promptTokensPerSecond"], 115.432)  # what ran is on record

        rec, = self.flagged(self.on("r03-2-decode", 1, lambda c, m: (c.replace('"n_depth": 1024', '"n_depth": 0'), m)),
                            "llama.cpp", ["decode-depth-mismatch"], 17)
        self.assertNotIn("decodeTokensPerSecond", rec["metrics"])

        rec, = self.flagged(self.on("r01", 1, lambda c, m: (c.replace("max_tokens: 2048", "max_tokens: 4096"), m)),
                            "litert-lm-gpu", ["allocation-witness-mismatch"], 17)

    def test_launches_of_another_number_of_passes(self):
        """Two or four iterations of LiteRT-LM, four repetitions of llama-bench: on record, flagged, and without a number."""
        def cut(n):
            def edit(console, meta):
                marks = [m.start() for m in parsers.RE_BENCHMARK_INFO.finditer(console)] + [parsers.RE_AGGREGATED_BENCHMARK_INFO.search(console).start()]
                return console[:marks[n]], meta
            return edit
        for n in (2, 4):
            rec, = self.flagged(self.on("r01", 2, cut(n)), "litert-lm-gpu", [f"benchmark-iteration-count-{n}-expected-5"], 17)
            self.assertEqual(([p["pass"] for p in rec["conditions"]["launchPasses"]], set(rec["metrics"]) & set(rwm.PASS_SPEEDS)),
                             (list(range(1, n + 1)), set()))
        rec, = self.flagged(self.on("r03-2-decode", 1, lambda c, m: (c.replace(", 20.3 ]", " ]"), m)), "llama.cpp",
                            ["benchmark-iteration-count-4-expected-5"], 17)
        self.assertEqual(([p["pass"] for p in rec["conditions"]["launchPasses"]], set(rec["metrics"]) & set(rwm.PASS_SPEEDS)), ([2, 3, 4], set()))
        # one iteration in the middle generated another number of tokens: only it says so, and the launch has no number
        def short(console, meta):
            at = [m.start() for m in parsers.RE_BENCHMARK_INFO.finditer(console)][2]
            return console[:at] + console[at:].replace("Decode Turn 1: Processed 256 tokens", "Decode Turn 1: Processed 200 tokens", 1), meta
        rec, = self.flagged(self.on("r00", 2, short), "litert-lm-cpu", ["decode-token-count-mismatch"], 17)
        self.assertEqual([(p["generatedTokenCount"], p["endReason"], p["flags"]) for p in rec["conditions"]["launchPasses"][1:4]],
                         [(256, "token count", []), (200, None, ["decode-token-count-mismatch"]), (256, "token count", [])])
        self.assertNotIn("promptTokensPerSecond", rec["metrics"])

    def test_the_fifth_pass_is_in_no_number(self):
        def last(console, meta):  # the fifth far slower, or far faster
            at = [m.start() for m in parsers.RE_BENCHMARK_INFO.finditer(console)][4]
            return console[:at] + re.sub(r"Speed: [\d.]+", "Speed: 1.00", console[at:]), meta
        by_arm = self.records(change=self.on("r00", 2, last))[3]
        self.check_numbers(by_arm)
        self.assertEqual(by_arm["litert-lm-cpu"][1]["conditions"]["launchPasses"][4]["decodeTokensPerSecond"], 1.0)

    def test_a_phone_keeps_its_two_iterations(self):
        cmd = run_cell.engine_command("litert-lm", "gpu", "m.litertlm", TASK, "p.txt", None, None, 2048, regime="warm")[0]
        self.assertIn("--num_iterations=2", cmd)
        self.assertEqual(run_cell.WARM_ITERATIONS, 2)

    def test_run_that_ended_in_an_error(self):
        def failed(console, meta):
            return "error: failed to load model\n", {**meta, "exitCode": 1}
        rec, = self.flagged(self.on("r04-1-prefill", 1, failed), "llama.cpp-cuda",
                            ["prompt-token-count-mismatch", "engine-exit-1"], 17)
        self.assertEqual(rec["conditions"]["exitCode"], 1)
        self.assertNotIn("promptTokensPerSecond", rec["metrics"])

        def crashed(console, meta):
            return console[:console.index("INFO: Created")] + "E0000 INTERNAL: no memory\n", {**meta, "exitCode": 13}
        rec, = self.flagged(self.on("r00", 3, crashed), "litert-lm-cpu",
                            ["benchmark-iteration-count-0-expected-5", "native-count-line-missing", "prefill-turns-not-one",
                             "prompt-token-count-mismatch", "decode-token-count-mismatch", "engine-exit-13"], 17)
        self.assertEqual(rec["conditions"]["exitCode"], 13)
        self.assertIsNone(rec["conditions"]["warmupIteration"])

        rec, = self.flagged(self.on("r01", 2, lambda c, m: (c, {**m, "timedOut": True, "exitCode": None})),
                            "litert-lm-gpu", ["engine-timeout"], 17)
        self.assertIsNone(rec["conditions"]["exitCode"])

    def test_launch_that_did_not_run(self):
        def stopped(launch, run, console, meta):
            return None if launch["id"] in ("r05-3-decode", "r05-2-prefill", "r05-2-decode") else (console, meta)
        clean, total, planned, by_arm = self.records(change=stopped)
        # the prompt launch of run 3 ran: it counts for the prompt, as run 2 of what there is
        self.assertEqual((clean, total, planned, len(by_arm["llama.cpp-gpu"])), (17, 17, 18, 2))
        self.assertIn("run 3: not run on the host (decode)", self.said)
        alone = by_arm["llama.cpp-gpu"][1]
        self.assertEqual([x["phase"] for x in alone["conditions"]["launches"]], ["prefill"])
        self.assertEqual({k for k in alone["metrics"] if k.endswith("PerSecond")}, {"promptTokensPerSecond"})
        self.assertNotIn("protocolFlags", alone["conditions"])

    def test_run_on_another_device(self):
        intel = "Intel(R) Graphics"
        gpu = self.on("r05-1-decode", 1, lambda c, m: (c.replace(NVIDIA, intel), m))
        self.flagged(gpu, "llama.cpp-gpu", ["backend-not-registered"], 17)
        other = self.on("r05-1-decode", 1, lambda c, m: (c.replace('"Vulkan0"', '"Vulkan1"'), m))
        self.flagged(other, "llama.cpp-gpu", ["backend-not-registered"], 17)
        self.flagged(self.on("r01", 1, lambda c, m: (c.replace(NVIDIA, intel), m)), "litert-lm-gpu",
                     ["backend-not-registered"], 17)
        self.flagged(self.on("r02", 1, lambda c, m: (c.replace("Integrated GPU", "Discrete GPU"), m)),
                     "litert-lm-gpu-igpu", ["backend-not-registered"], 17)
        self.flagged(self.on("r02", 1, lambda c, m: (c, {**m, "gpuPreference": None})), "litert-lm-gpu-igpu",
                     ["gpu-preference-not-applied", "backend-not-registered"], 17)

    def test_a_changed_number_or_pin_is_seen(self):
        """What this selftest is for: the check of test_every_arm fails when one digit of a log or of a pin moves."""
        edits = {
            "r00": lambda c, m: (c.replace("Decode Speed: 52.00", "Decode Speed: 53.00"), m),
            "r02": lambda c, m: (c.replace("Prefill Speed: 10000.00", "Prefill Speed: 10001.00"), m),
            "r03-1-decode": lambda c, m: (c.replace(str(MEASURED["llama.cpp"][1]), "1.5"), m),
            "r04-1-prefill": lambda c, m: (c.replace(str(MEASURED["llama.cpp"][0]), "1.5"), m),
        }
        for n, (launch_id, edit) in enumerate(edits.items()):
            by_arm = self.records(change=self.on(launch_id, 1, edit), name=f"log-{n}")[3]
            with self.subTest(launch_id), self.assertRaises(AssertionError):
                self.check_numbers(by_arm)
        n = 0
        for label in (VERSIONS["llama.cpp"], VERSIONS["llama.cpp-cuda"], VERSIONS["llama.cpp-gpu"]):
            for group in ("llama_bench_files", "dll_files"):
                for name, sha in self.pins[label][group].items():
                    moved = sha[:-1] + ("0" if sha[-1] != "0" else "1")
                    pins = {**self.pins, label: {**self.pins[label], group: {**self.pins[label][group], name: moved}}}
                    n += 1
                    by_arm = self.records(pins=pins, name=f"pin-{n}")[3]
                    with self.subTest(f"{label} {name}"), self.assertRaises(AssertionError):
                        self.check_numbers(by_arm)
        self.assertEqual(n, 26)


class Identity(Case):
    """What a record says about the run and the model file behind its numbers (record_conditions.missing)."""

    def refused(self, record: dict) -> tuple:
        """(the findings, the notes) of the record check on one record."""
        check = mock.Mock(spec=session_check.Check, found=[], said=[])
        check.add.side_effect = lambda *words: check.found.append(words)
        check.note.side_effect = check.said.append
        session_check.Check.check_cell_conditions(check, "cell", [("r.jsonl", record)])
        return check.found, check.said

    def test_every_record_names_its_file_and_its_run(self):
        *_, by_arm = self.records()
        for arm, recs in by_arm.items():
            for rec in recs:
                name = LITERT_FILE if arm.startswith("litert") else GGUF
                self.assertEqual((rec["model"]["sha256"], rec["provenance"]["modelShaSource"],
                                  rec["provenance"]["runnerForm"]), (sha_of(name), "host", 2), arm)
                # warm: the last of five iterations of one process; a llama-bench record is two processes, its tests say which
                self.assertEqual((rec["conditions"].get("run"), rec["conditions"].get("runs")),
                                 (5, 5) if arm.startswith("litert") else (None, None), arm)
                self.assertEqual(record_conditions.missing(rec), [], arm)
                self.assertEqual(self.refused(rec), ([], []), arm)

    def test_a_missing_file_is_noted_for_both_forms_of_the_job(self):
        def no_sha(launch, run, console, meta):
            return console, {**meta, "modelSha256": {}}                  # the job could not read the file

        def older(launch, run, console, meta):
            return console, {k: v for k, v in meta.items() if k not in ("runnerForm", "modelSha256")}

        for name, change, new in (("unread", no_sha, True), ("older", older, False)):
            *_, by_arm = self.records(change=change, name=name)
            for arm, recs in by_arm.items():
                rec = recs[0]
                self.assertEqual(("sha256" in rec["model"], "runnerForm" in rec["provenance"]), (False, new), (name, arm))
                found, said = self.refused(rec)
                self.assertEqual((len(found), len(said)), (0, 1), (name, arm))
                self.assertIn("model.sha256", said[0])
                self.assertNotIn("conditions.run)", said[0])
        self.assertNotIn("conditions-missing", session_check.FAIL_RULES)

    def test_the_record_check_reads_a_set_run_by_hand(self):
        def no_sha(launch, run, console, meta):
            return console, {**meta, "modelSha256": {}}

        for name, change in (("whole", None), ("unread", no_sha)):
            self.records(change=change, name=name)
            run = subprocess.run([sys.executable, str(rwm.REPO / "scripts" / "session_check.py"), str(self.campaign)],
                                 capture_output=True, text=True, timeout=200)
            self.assertIn("hand run", run.stdout, run.stderr)
            self.assertIn("HOLD 1", run.stdout)
            self.assertIn("FAIL 0", run.stdout)

    def test_the_job_writes_what_the_records_read(self):
        script = (rwm.REPO / "windows" / "run_job.ps1").read_text(encoding="utf-8")
        meta = script[script.index("$meta = [ordered]@{"):script.index("Write-Json $metaPath $meta")]
        self.assertRegex(meta, r"\brunnerForm\s*=\s*2\b")
        self.assertRegex(meta, r"\bmodelSha256\s*=\s*\$modelSha\b")
        self.assertIn("{ $modelSha = Get-ModelShas $Matches[1] }", script)
        first = script.index("foreach ($model in @($job.models)) { $null = Get-ModelShas $model.name }")
        self.assertLess(first, script.index("foreach ($step in (Get-RunOrder"))   # before the first run

    def test_a_resumed_pair_keeps_the_highest_form_but_needs_both_hashes(self):
        first = {"runnerForm": 2, "modelSha256": {GGUF: sha_of(GGUF)}}
        for other, form in (({}, 2), ({"runnerForm": None}, 2), ({"runnerForm": "3"}, 3)):
            for pair in ([first, other], [other, first]):
                self.assertEqual(rwm.model_identity(pair, GGUF), ({}, {"runnerForm": form}))

    def test_the_weekly_hash_does_not_cover_a_disagreement_between_launches(self):
        sha = sha_of(GGUF)
        first = {"runnerForm": 2, "modelSha256": {GGUF: sha}}
        self.assertEqual(rwm.model_identity([{}, {}], GGUF, sha), ({"sha256": sha}, {"modelShaSource": "device"}))
        self.assertEqual(rwm.model_identity([first, first], GGUF, sha),
                         ({"sha256": sha}, {"runnerForm": 2, "modelShaSource": "device"}))
        for other in ({}, {"modelSha256": {}}, {"modelSha256": {GGUF: sha_of("another")}}):
            self.assertEqual(rwm.model_identity([first, other], GGUF, sha), ({}, {"runnerForm": 2}))
        self.assertEqual(rwm.model_identity([first], GGUF, sha_of("another")), ({}, {"runnerForm": 2}))

    def test_two_launches_that_read_different_files_name_none(self):
        def swapped(launch, run, console, meta):
            decode = launch["id"].endswith("-decode")
            return console, {**meta, "modelSha256": {m: sha_of(m + "new") for m in model_of(launch)}} if decode else meta
        *_, by_arm = self.records(change=swapped)
        self.assertNotIn("sha256", by_arm["llama.cpp"][0]["model"])
        self.assertIn("sha256", by_arm["litert-lm-cpu"][0]["model"])

    def test_a_file_in_shards_is_one_hash_of_all(self):
        parts = {f"m-{i:05d}-of-00002.gguf": sha_of(str(i)) for i in (1, 2)}
        meta = {"runnerForm": 2, "modelSha256": parts}
        named, told = rwm.model_identity([meta], "m-00001-of-00002.gguf")
        self.assertEqual((named["sha256"], told), (model_bits.content_key(parts), {"runnerForm": 2, "modelShaSource": "host"}))
        one = {"runnerForm": 2, "modelSha256": dict(list(parts.items())[:1])}
        self.assertEqual(rwm.model_identity([one], "m-00001-of-00002.gguf"), ({}, {"runnerForm": 2}))


@unittest.skipUnless(shutil.which("pwsh"), "no PowerShell here (the PC runs the job under Windows PowerShell 5.1)")
class JobScriptHash(unittest.TestCase):
    """run_job.ps1's own functions, taken from the script and run in PowerShell."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="windows-job-")
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.script = (rwm.REPO / "windows" / "run_job.ps1").read_text(encoding="utf-8")

    def powershell(self, text: str) -> list:
        path = self.tmp / "t.ps1"
        path.write_text(text, encoding="utf-8")
        run = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-File", str(path)], capture_output=True, text=True,
                             timeout=200, env={**os.environ, "DOTNET_SYSTEM_GLOBALIZATION_INVARIANT": "1"})
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return run.stdout.splitlines()

    def test_which_pc(self):
        function = re.search(r"^function Get-BenchUnit\b.*?^}$", self.script, re.M | re.S)[0]
        guid = "0a1b2c3d-0000-4444-8888-0123456789ab"
        self.assertEqual(self.powershell(function + f"""
function Get-ItemProperty {{ param($Path, $ErrorAction) if ($value -eq 'none') {{ throw 'no such key' }}; return @{{ MachineGuid = $value }} }}
ConvertTo-Json -Compress @(foreach ($value in @('none', '', ' {guid} ')) {{ Get-BenchUnit }})
"""), [json.dumps([None, None, which_unit.of_id(guid)], separators=(",", ":"))])

    def test_the_script_parses_and_reads_a_file_once(self):
        job = rwm.REPO / "windows" / "run_job.ps1"
        self.assertEqual(self.powershell(f"$e = $null; $null = [System.Management.Automation.Language.Parser]::ParseFile("
                                         f"'{job}', [ref]$null, [ref]$e); $e.Count"), ["0"])
        functions = "\n".join(re.search(rf"^function {name}\b.*?^}}$", self.script, re.M | re.S)[0]
                              for name in ("Write-Utf8", "Write-Json", "Get-ModelSha", "Get-ModelShas"))
        models = self.tmp / "models"
        models.mkdir()
        for name, data in (("a.bin", b"one"), ("m-00001-of-00002.gguf", b"first"), ("m-00002-of-00002.gguf", b"second")):
            (models / name).write_bytes(data)
        head = (f"$ErrorActionPreference = 'Stop'; $ModelDir = '{models}'; $ModelShas = @{{}}\n"
                "function Say([string]$Text) { Write-Output \"SAID $Text\" | Out-Host }\n" + functions + "\n")
        ask = "(Get-ModelShas 'a.bin') | ConvertTo-Json -Compress\n"
        sha = lambda data: hashlib.sha256(data).hexdigest()

        (models / "@other").mkdir()
        (models / "@other" / "a.bin").write_bytes(b"one")
        linked = self.powershell(head + "(Get-ModelShas '@other/a.bin') | ConvertTo-Json -Compress\n")
        self.assertEqual(json.loads(linked[-1]), {"a.bin": sha(b"one")})
        said = self.powershell(head + ask + ask)
        self.assertEqual(said[-2:], [json.dumps({"a.bin": sha(b"one")}, separators=(",", ":"))] * 2)
        self.assertEqual(len([line for line in said if line.startswith("SAID read the sha256")]), 1, said)
        kept = json.loads((models / "a.bin.sha256.json").read_text(encoding="utf-8"))
        self.assertEqual((kept["bytes"], kept["sha256"]), (3, sha(b"one")))

        # a new job: the hash beside the file is taken while its size and time of writing are those it was read at
        written = os.stat(models / "a.bin").st_mtime_ns
        (models / "a.bin").write_bytes(b"two")
        os.utime(models / "a.bin", ns=(written, written))
        said = self.powershell(head + ask)
        self.assertEqual(said, [json.dumps({"a.bin": sha(b"one")}, separators=(",", ":"))])
        os.utime(models / "a.bin", ns=(written + 10**9, written + 10**9))
        said = self.powershell(head + ask)
        self.assertEqual(said[-1], json.dumps({"a.bin": sha(b"two")}, separators=(",", ":")), said)
        (models / "a.bin.sha256.json").write_text("not json", encoding="utf-8")
        self.assertEqual(self.powershell(head + ask)[-1], said[-1])

        said = self.powershell(head + "(Get-ModelShas 'm-00001-of-00002.gguf') | ConvertTo-Json -Compress\n"
                                      "(Get-ModelShas 'gone.bin') | ConvertTo-Json -Compress\n")
        self.assertIn(json.dumps({"m-00001-of-00002.gguf": sha(b"first"), "m-00002-of-00002.gguf": sha(b"second")},
                                 separators=(",", ":")), said)
        self.assertEqual(said[-1], "{}", said)
        self.assertTrue([line for line in said if line.startswith("SAID no sha256 of gone.bin")], said)


class MadeAgain(Case):
    """A launch that the job made again because of the work beside it counts like the one that followed (rwm.runs_of)."""
    WHY = "other programs at 1.2 of a core beside it"

    def before(self, logs: pathlib.Path, name: str, at: str, factor: float = 1.0, **more) -> None:
        """The job made the launch `name` once before, at `at` of the day of host_run, `factor` times as fast, and set it aside."""
        last = json.loads((logs / f"{name}.json").read_text(encoding="utf-8"))
        aside = f"disturbed/{name}-{len(last.get('repeated') or []) + 1}"
        def times(m):
            return m[1] + ", ".join(f"{float(v) * factor:.4f}" for v in m[2].split(",")) + (m[3] if m.lastindex > 2 else "")
        console = (logs / f"{name}.log").read_text(encoding="utf-8")
        console = re.sub(r'("samples_ts": \[)([^\]]*)(\])', times, re.sub(r"(Speed: )([\d.]+)", times, console))
        (logs / "disturbed").mkdir(exist_ok=True)
        start = f"2026-12-23T{at}.5000000+09:00"
        (logs / f"{aside}.log").write_text(console, encoding="utf-8")
        (logs / f"{aside}.json").write_text(json.dumps({**last, "start": start, "repeated": [], **more}), encoding="utf-8")
        last["repeated"] = [*(last.get("repeated") or []), {"why": self.WHY, "start": start, "exitCode": 0, "log": f"{aside}.log"}]
        (logs / f"{name}.json").write_text(json.dumps(last), encoding="utf-8")

    def written(self, *launches, text: str = SIX) -> dict:
        """{arm: its records} of the six rows after the job made `launches` before (arguments of before, a dict last)."""
        plan, campaign = self.plan(text), self.tmp / "raw" / f"again-{len(list((self.tmp / 'raw').glob('*'))) if (self.tmp / 'raw').exists() else 0}"
        logs = campaign / "host-logs" / "inv"
        self.host_run(plan, logs)
        for *where, more in launches:
            self.before(logs, *where, **more)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.count = rwm.write_records(plan, campaign, "inv", litert_label=LITERT_LABEL, pins=self.pins, litert_pins=LITERT_PINS)
        self.said, self.campaign = said.getvalue(), campaign
        self.assertEqual(rwm.not_run(plan, logs), [])
        return {f.name.split("_")[0]: [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] for f in campaign.glob("*.jsonl")}

    def test_both_launches_count_and_the_load_stands_beside_them(self):
        # r00 = LiteRT-LM on the CPU: its three launches begin at 10:15:00, 10:15:30 and 10:16:00
        recs = self.written(("r00_run3", "10:15:45", 0.5, {}))["litert-lm-cpu"]
        self.assertEqual(self.count, (19, 19), self.said)
        self.assertEqual([r["timestamp"][11:19] for r in recs], ["01:15:00", "01:15:30", "01:15:45", "01:16:00"])
        self.assertEqual([r["conditions"].get("madeAgainFor") for r in recs], [None, None, self.WHY, None])
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in recs], [True, False, False, False])
        again, last = recs[2:]
        self.assertAlmostEqual(again["metrics"]["decodeTokensPerSecond"], last["metrics"]["decodeTokensPerSecond"] / 2, delta=0.01)
        self.assertTrue(again["provenance"]["rawLog"].endswith("/disturbed/r00_run3-1.log"))
        self.assertEqual(len({r["id"] for r in recs}), 4)

    def test_the_clock_says_which_launch_built_the_caches(self):
        recs = self.written(("r00_run2", "10:14:00", 1.0, {}))["litert-lm-cpu"]
        self.assertEqual([(r["conditions"]["launchFirstEver"], r["metrics"]["firstEver"]) for r in recs], [(True, True)] + [(False, False)] * 3)
        self.assertEqual(recs[0]["conditions"]["madeAgainFor"], self.WHY)

    def test_one_with_a_login_counts_too(self):
        """A login is work beside the launch like any other: the launch counts, and the number says so."""
        recs = self.written(("r00_run3", "10:15:45", 0.5, {"sshConnections": {"accepted": 1, "atSeconds": [3.0]}}))["litert-lm-cpu"]
        self.assertEqual([(r["conditions"].get("sshConnections") or {}).get("accepted") or 0 for r in recs], [0, 0, 1, 0])
        self.assertEqual([r["conditions"].get("madeAgainFor") for r in recs], [None, None, self.WHY, None])
        a = render_leaderboard.cell_row(self.summary("litert-lm-cpu"))
        self.assertEqual((len(a["launches"]), a["login_launches"]), (3, (1, 3)))      # the first one built the caches
        self.assertEqual(render_leaderboard.login_note(a), "somebody logged into the PC during 1 of these 3 launches")

    def test_one_without_a_start_on_record_is_named(self):
        self.written(("r00_run2", "10:14:00", 1.0, {"start": ""}))
        self.assertIn("disturbed/r00_run2-1: when it began is not on record, so it is read as the first launch of its row", self.said)

    def test_one_that_ended_badly_stays_out(self):
        recs = self.written(("r00_run2", "10:14:00", 1.0, {"exitCode": 1}))["litert-lm-cpu"]
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in recs], [True, False, False])
        self.assertIn("disturbed/r00_run2-1: in no number, it ended badly", self.said)

    def test_half_a_run_of_llama_bench(self):
        arm, name = next((row.arm, row.run_logs(2)) for row in self.plan().rows if row.arm == "llama.cpp-cuda")
        prompt, reply = (n for _, n in name)
        at = {n: json.loads(x.read_text())["start"][11:19] for n in (prompt, reply) for x in [self.first_logs() / f"{n}.json"]}
        recs = self.written((reply, at[prompt], 0.5, {}))[arm]
        self.assertEqual(self.count, (19, 19), self.said)
        self.assertEqual([[x["phase"] for x in r["conditions"]["launches"]] for r in recs], [["prefill", "decode"]] * 3 + [["decode"]])
        speeds = [(r["metrics"].get("promptTokensPerSecond"), r["metrics"].get("decodeTokensPerSecond")) for r in recs]
        # the second reply launch by the clock is the slow one, and the last run has a reply alone
        self.assertEqual([p is None for p, _ in speeds], [False] * 3 + [True])
        self.assertAlmostEqual(speeds[1][1], speeds[0][1] / 2, delta=0.01)
        self.assertEqual((speeds[2][1], speeds[3][1]), (speeds[0][1], speeds[0][1]))
        self.assertEqual([x.get("madeAgainFor") for r in recs for x in r["conditions"]["launches"]], [None, None, None, self.WHY, None, None, None])
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in recs], [True, False, False, False])
        self.assertEqual({p["promptTokensPerSecond"] for p in recs[3]["conditions"]["launchPasses"]}, {None})
        self.assertFalse([r for r in recs if "protocolFlags" in r["conditions"]])
        return arm, speeds

    def first_logs(self) -> pathlib.Path:
        logs = self.tmp / "times"
        if not logs.exists():
            self.host_run(self.plan(), logs)
        return logs

    def summary(self, arm: str) -> list:
        """The summary's rows of an arm, made from the records written last."""
        with patch.object(build_summary, "ROOT", str(self.tmp)), contextlib.redirect_stdout(io.StringIO()):
            build_summary.main(["--raw-dir", str(self.tmp / "raw"), "--out-dir", str(self.tmp / "summary")])
        with open(self.tmp / "summary" / "device-runs.csv", newline="", encoding="utf-8") as fh:
            return [r for r in csv.DictReader(fh) if r["runtime"] == arm]

    def test_the_number_of_a_row_reads_them(self):
        arm, speeds = self.test_half_a_run_of_llama_bench()
        rows = self.summary(arm)
        a = render_leaderboard.arm_row(rows)
        launches = rwm.bench_common.launch_rows([r for r in rows if r["first_ever"] != "True"])
        for column, n in (("prefill_tps", 2), ("decode_tps", 3)):
            self.assertEqual(sum(bool(r[column]) for r in launches), n, column)
        self.assertAlmostEqual(a["prefill"], speeds[1][0], places=6)
        self.assertAlmostEqual(a["warm"], speeds[2][1], places=6)

    def test_the_log_set_aside_is_held_to_its_row_too(self):
        plan, logs = self.plan(), self.tmp / "raw" / "other" / "host-logs" / "inv"
        self.host_run(plan, logs)
        self.before(logs, "r00_run2", "10:14:00")
        aside = logs / "disturbed" / "r00_run2-1.json"
        meta = json.loads(aside.read_text(encoding="utf-8"))
        aside.write_text(json.dumps({**meta, "command": re.sub(r"--model_path=\S+", "--model_path=another.litertlm", meta["command"])}), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, r"disturbed/r00_run2-1: the run's model file is another\.litertlm"):
            rwm.check_runs(plan, logs)


class TextRows(Case):
    """A llama.cpp text row (2026-12-23): one llama-server answers the same request twice and the second pass counts."""
    CUDA_LOG = ("0.00.100.000 I llama_prepare_model_devices: using device CUDA0 (NVIDIA GeForce RTX 5080 Laptop GPU) (0000:01:00.0)\n"
                "0.00.200.000 I load_tensors:        CUDA0 model buffer size =   512.00 MiB\n"
                "0.00.200.000 I load_tensors: offloaded 29/29 layers to GPU\n"
                "0.00.300.000 I llama_context: n_threads = 8\n")

    def text_plan(self, backend="backend=cuda ", runs=2, model="unsloth/Qwen3-0.6B-GGUF", gguf=GGUF, **more):
        path = self.cells(f"windows llama.cpp {model} short-chat {backend}file={gguf} context-tokens=2048 runs={runs}\n")
        return rwm.plan_job([path], "c", self.pins, rwm.parse_model_specs([f"llama.cpp:{model}={gguf}:396705472"]),
                            llama_tag="b13368", **more)

    @staticmethod
    def answer(prompt, reply, cached=0, text="A phone can answer offline, and no word of the question leaves it."):
        last = {"choices": [{"delta": {}, "finish_reason": "length"}], "timings": {
            "cache_n": cached, "prompt_n": 19 - cached, "prompt_ms": 19000 / prompt, "prompt_per_second": prompt,
            "predicted_n": 128, "predicted_ms": 127000 / reply, "predicted_per_second": reply}}
        return "".join(f"data: {json.dumps(e)}\n\n" for e in ({"choices": [{"delta": {"content": text}}]}, last)) + "data: [DONE]\n"

    def console(self, answers, why="ok"):
        """What run_job.ps1 Write-ServerLog leaves."""
        out = "===TWO_PASS launch 100.000===\n===TWO_PASS ready 101.000===\n"
        for n in range(1, len(answers) + 1):
            out += f"===TWO_PASS pass {n} start {100 + n}.000 ceilings===\n===TWO_PASS pass {n} end {100 + n}.900===\n"
        for n, text in enumerate(answers, 1):
            out += f"===TWO_PASS answer {n}===\n{text}\n"
        return f"{out}===TWO_PASS server log===\n{self.CUDA_LOG}\n===TWO_PASS stopped 1 {why}===\n"

    def text_records(self, plan, consoles, name):
        logs = self.tmp / "raw" / name / "host-logs" / "inv"
        self.host_run(plan, logs, lambda launch, run, _, meta: (consoles[run - 1], {**meta, "exitCode": 1}))
        host = json.loads((logs / "host.json").read_text(encoding="utf-8"))
        pin = self.pins[plan.labels["llama-cuda"]]
        host["unit"] = "0123456789"
        host["binaries"].update({f"llama-cuda/{n}": sha for n, sha in rwm.llama_server_files(pin).items()})
        (logs / "host.json").write_text(json.dumps(host), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            clean, total = rwm.write_records(plan, self.tmp / "raw" / name, "inv", pins=self.pins, litert_pins=LITERT_PINS)
        path = self.tmp / "raw" / name / "llama.cpp-cuda_unsloth_Qwen3-0.6B-GGUF_short-chat.jsonl"
        return clean, total, [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def test_an_ordinary_row_says_nothing_of_a_helper(self):
        *_, records = self.text_records(self.text_plan(runs=1), [self.console([self.answer(400, 50)] * 2)], "baseline")
        self.assertEqual({(r["runtime"], r["conditions"]["speculativeDecoding"], "drafter" in r["conditions"]) for r in records}, {("llama.cpp-cuda", False, False)})

    def test_a_text_record_counts_its_passes_as_runs(self):
        answers = [self.answer(400.0, 50.0), self.answer(900.0, 60.0, cached=18)]
        *_, records = self.text_records(self.text_plan(runs=1), [self.console(answers)], "text")
        self.assertEqual({r.get("unit") for r in records}, {"0123456789"})
        self.assertEqual([(r["conditions"]["run"], r["conditions"]["runs"], r["model"]["sha256"]) for r in records],
                         [(1, 2, sha_of(GGUF)), (2, 2, sha_of(GGUF))])
        self.assertEqual([record_conditions.missing(r) for r in records], [[], []])

    def test_the_command_line_is_llama_clis_with_the_prompt_in_the_request(self):
        launch, = self.text_plan().job["launches"]
        self.assertEqual((launch["exe"], launch["passes"], launch["request"], launch["runs"]),
                         ("llama-server.exe", 2, "requests\\r00.json", 2))
        self.assertEqual(ex.dry_command(launch),
                         rf"C:\b\engines\llama-cuda\llama-server.exe -lv 4 -m C:\m\{GGUF} -c 2048 -n 128 --temp 0 --top-p 1 "
                         "-ngl 99 -fa on --spec-type none -np 1 --no-cache-prompt --cache-ram 0 --ctx-checkpoints 0 --no-context-shift "
                         "--host 127.0.0.1 --port 0")
        self.assertIn("--ctx-checkpoints 32 ", ex.dry_command(self.text_plan(ctx_checkpoints=32).job["launches"][0]))
        gemma = self.text_plan(backend="", model="unsloth/gemma-4-E2B-it-GGUF", gguf="gemma-4-E2B-it-Q4_K_M.gguf")
        self.assertNotIn("enable_thinking", ex.dry_command(gemma.job["launches"][0]))
        for plan, thinking in ((self.text_plan(), None), (gemma, {"enable_thinking": False})):
            ex.write_job(plan, self.tmp)
            body = json.loads((self.tmp / "requests" / "r00.json").read_text(encoding="utf-8"))
            self.assertEqual((body["cache_prompt"], body.get("chat_template_kwargs")), (False, thinking))
            self.assertEqual(body["messages"][0]["content"], rwm.prompt_file("short-chat").read_text(encoding="utf-8").rstrip("\n"))

    def test_a_label_without_llama_server_is_refused(self):
        self.pins = {k: {f: v for f, v in pin.items() if f != "llama_server_files"} for k, pin in self.pins.items()}
        with self.assertRaisesRegex(ValueError, "lists no llama_server_files"):
            self.text_plan()

    def test_two_releases_and_two_runtimes_do_not_both_take_turns(self):
        row = f"windows llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat file={GGUF} context-tokens=2048 runs=1\n"
        path = self.cells(row + row.replace("runs=1", "runs=1 beside=b11721"))
        with self.assertRaisesRegex(ValueError, "already take turns"):
            rwm.plan_job([path], "c", self.pins, rwm.parse_model_specs([f"llama.cpp:unsloth/Qwen3-0.6B-GGUF={GGUF}:396705472"]), take_turns=True)

    def test_the_way_of_measuring_stays_in_the_stamp(self):
        plan = self.text_plan(runs=1)
        with patch.object(rwm, "write_records", functools.partial(rwm.write_records, stamp=rwm.WEEK_STAMP)):
            _, _, recs = self.text_records(plan, [self.console([self.answer(3000, 200)] * 2)], "week")
        self.assertEqual({r["metrics"]["harnessStamp"] for r in recs}, {rwm.WEEK_STAMP + "+two-pass"})
        self.assertEqual(record_conditions.missing(recs[0]), [])
        incomplete = dict(recs[0], model=dict(recs[0]["model"], sha256=None))
        self.assertTrue(any("model.sha256" in note for note in record_conditions.missing(incomplete)))

    def test_with_two_passes_the_first_is_the_cells_number(self):
        plan = self.text_plan(runs=3)
        speeds = [((90.0, 100.0), (900.0, 470.0)), ((110.0, 440.0), (1000.0, 480.0)), ((120.0, 450.0), (1100.0, 490.0))]
        consoles = [self.console([self.answer(*one) for one in run]) for run in speeds]
        clean, total, recs = self.text_records(plan, consoles, "two")
        self.assertEqual((clean, total, len(recs)), (3, 3, 6))
        self.assertEqual({r["conditions"]["speculativeDecoding"] for r in recs}, {False})
        self.assertEqual([(r["metrics"]["coldRun"], r["metrics"].get("firstEver"), r["conditions"]["regime"],
                           r["conditions"]["iterationIndex"], r["metrics"]["promptTokensPerSecond"]) for r in recs[:4]],
                         [(True, True, "cold", 1, 90.0), (False, None, "warm", 2, 900.0),
                          (True, None, "cold", 1, 110.0), (False, None, "warm", 2, 1000.0)])
        first = recs[0]
        self.assertEqual((first["engineVersion"], first["conditions"]["exitCode"], first["conditions"]["serverEnd"],
                          first["conditions"]["protocolFlags"], first["conditions"]["ggmlDevice"], first["conditions"]["threads"]),
                         ("b13368-win-cuda-13.5-x64", None, "ok", [], "CUDA0", 8))
        self.assertTrue(first["engineArtifact"].startswith("llama-server.exe sha256:489ac235aecb3e37"))
        out, dash = self.tmp / "summary", self.tmp / "dash"
        with patch.object(build_summary, "ROOT", str(self.tmp)), contextlib.redirect_stdout(io.StringIO()):
            build_summary.main(["--raw-dir", str(self.tmp / "raw"), "--out-dir", str(out)])
            render_dashboard.main(["--cells", str(self.tmp / "rows.cells"), "--summary-csv", str(out / "device-runs.csv"),
                                   "--raw-dir", str(self.tmp / "raw"), "--schedule", str(self.tmp / "none.json"),
                                   "--md", str(dash / "DASHBOARD.md"), "--out-dir", str(dash)])
        cell, = json.loads((dash / "dashboard-v1.json").read_text(encoding="utf-8"))["cells"]
        # runs 2 and 3: run 1 built the driver's cache
        self.assertEqual((cell["regime"], cell["n"], cell["prefill_tps"], cell["decode_tps"], cell["cold_prefill_tps"], cell["cold_tps"]),
                         ("cold", 2, 115.0, 445.0, None, None))

    def read_cell(self):
        """The dashboard's cell of the one row of rows.cells, from the records under raw/."""
        out, dash = self.tmp / "summary", self.tmp / "dash"
        with patch.object(build_summary, "ROOT", str(self.tmp)), contextlib.redirect_stdout(io.StringIO()):
            build_summary.main(["--raw-dir", str(self.tmp / "raw"), "--out-dir", str(out)])
            render_dashboard.main(["--cells", str(self.tmp / "rows.cells"), "--summary-csv", str(out / "device-runs.csv"),
                                   "--raw-dir", str(self.tmp / "raw"), "--schedule", str(self.tmp / "none.json"),
                                   "--md", str(dash / "DASHBOARD.md"), "--out-dir", str(dash)])
        cell, = json.loads((dash / "dashboard-v1.json").read_text(encoding="utf-8"))["cells"]
        return cell

    def test_a_failed_chat_can_still_build_the_cache(self):
        plan = self.text_plan(runs=1)
        logs = self.tmp / "host-logs/inv"
        self.host_run(plan, logs)
        MadeAgain().before(logs, "r00_run1", "10:14:59", gpuCacheWrite=True, timedOut=True)
        built = set()
        self.assertEqual(len(list(rwm.runs_of(plan.rows[0], logs, (), built))), 1)
        self.assertIn((), built)

    def test_an_earlier_server_attempt_is_in_no_record(self):
        plan = self.text_plan(runs=3, passes=5)
        row, = plan.rows
        campaign = self.tmp / "raw" / "repeated"
        logs = campaign / "host-logs" / "inv"
        def chat(speed):
            return self.console([self.answer(speed * 10, speed)] * 5)
        self.host_run(plan, logs, lambda launch, k, _, meta: (chat(10 * k), dict(meta, exitCode=1)))
        earlier = MadeAgain()
        for k, at in enumerate(("10:14:59", "10:15:15", "10:15:45"), 1):
            earlier.before(logs, f"r00_run{k}", at)
            (logs / f"disturbed/r00_run{k}-1.log").write_text(chat(900))
        earlier.before(logs, "r00_run1", "10:14:58", exitCode=0)         # an exit of 0 makes it no run either
        self.assertEqual(len(list(rwm.runs_of(row, logs, (), set()))), 3)
        earlier.before(logs, "r00_run2", "10:15:16", exitCode=0, timedOut=True)
        earlier.before(logs, "r00_run2", "10:15:17", exitCode=0, server={"passes": 5, "why": "curl failed"})
        rwm.write_records(plan, campaign, "inv")
        records = [json.loads(line) for line in (campaign / f"{row.stem}.jsonl").read_text().splitlines()]
        self.assertEqual((len(records), [r for r in records if r["conditions"].get("madeAgainFor")]), (15, []))
        self.assertTrue((logs / "disturbed/r00_run1-1.log").is_file())
        cell = self.read_cell()
        self.assertEqual((cell["n"], cell["prefill_tps"], cell["decode_tps"]), (3, 200, 20))

    def test_with_three_passes_the_first_is_the_cells_number(self):
        plan = self.text_plan(runs=2, passes=3)
        self.assertEqual(plan.job["launches"][0]["passes"], 3)
        console = self.console([self.answer(*one) for one in ((90.0, 100.0), (700.0, 470.0), (990.0, 480.0))])
        clean, _, recs = self.text_records(plan, [console] * 2, "three")
        self.assertEqual([(r["conditions"]["iterationIndex"], r["conditions"]["countedPass"], r["metrics"]["promptTokensPerSecond"])
                          for r in recs[:3]], [(1, 3, 90.0), (2, 3, 700.0), (3, 3, 990.0)])
        self.assertEqual((clean, {tuple(r["conditions"]["protocolFlags"]) for r in recs}), (2, {()}))
        self.assertEqual({r["metrics"]["harnessStamp"] for r in recs}, {rwm.HARNESS_STAMP + "+three-pass"})
        # the first launch built the driver's cache, the second one read it
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in recs], [True] * 3 + [False] * 3)
        cell = self.read_cell()
        self.assertEqual((cell["regime"], cell["n"], cell["prefill_tps"], cell["decode_tps"], cell["cold_prefill_tps"], cell["cold_tps"]),
                         ("cold", 1, 90.0, 100.0, None, None))

    def test_with_five_passes_the_middle_of_two_to_four_is_the_cells_number(self):
        plan = self.text_plan(runs=2, passes=5)
        speeds = ((90.0, 100.0), (700.0, 470.0), (990.0, 460.0), (980.0, 480.0), (1200.0, 471.0))
        clean, _, recs = self.text_records(plan, [self.console([self.answer(*one) for one in speeds])] * 2, "five")
        self.assertEqual((clean, [(r["conditions"]["iterationIndex"], r["conditions"]["countedPass"]) for r in recs[5:]]),
                         (2, [(n, 5) for n in range(1, 6)]))
        cell = self.read_cell()
        self.assertEqual((cell["status"], cell["regime"], cell["n"], cell["prefill_tps"], cell["decode_tps"], cell["cold_prefill_tps"], cell["cold_tps"]),
                         ("measured", "warm", 1, 980.0, 470.0, 90.0, 100.0))
        # the fifth pass is in no number, and the cell says that its prompt was still getting faster
        self.assertIn("prompt 22 %", cell["still_rising"])
        self.assertNotIn("reply", cell["still_rising"])
        # its records have a fixed day: how long ago that was is no matter of this test
        self.assertEqual(render_dashboard.grid_text({**cell, "stale": False}), "470.0 (warm) (whether anybody can download this file is not known) ↗")

    def test_a_launch_that_lost_its_last_pass_gives_no_number(self):
        plan = self.text_plan(runs=2, passes=3)
        cut = self.console([self.answer(90.0, 100.0), self.answer(700.0, 470.0)], why="curl exit 52: Empty reply from server")
        clean, _, recs = self.text_records(plan, [cut] * 2, "cut")
        self.assertEqual((clean, len(recs)), (0, 6))
        self.assertIn("benchmark-iteration-count-2-expected-3", recs[3]["conditions"]["protocolFlags"])
        cell = self.read_cell()
        self.assertEqual((cell["status"], cell["decode_tps"], cell["prefill_tps"]), ("no-decode", None, None))
        # after a launch that built the cache the cell says what went wrong with the others
        shutil.rmtree(self.tmp / "raw")
        whole = self.console([self.answer(*one) for one in ((90.0, 100.0), (700.0, 470.0), (990.0, 480.0))])
        self.text_records(plan, [whole, cut], "cut")
        cell = self.read_cell()
        self.assertEqual((cell["status"], cell["decode_tps"], cell["prefill_tps"]), ("run-ended", None, None))
        self.assertIn("benchmark-iteration-count-2-expected-3", cell["reason"])
        self.assertIn("two-pass-launch-failed", cell["reason"])

    def test_both_runtimes_make_the_same_number_of_passes(self):
        path = self.cells("windows litert-lm org/model short-chat backend=gpu file=m.litertlm context-tokens=2048 runs=2\n"
                          "windows litert-lm org/model short-chat backend=npu file=n.litertlm runs=2\n"
                          f"windows litert-lm org/model {TASK} backend=gpu regime=warm file=m.litertlm context-tokens=2048 runs=2\n")
        specs = rwm.parse_model_specs(["litert-lm:org/model=m.litertlm:1", "litert-lm:org/model=n.litertlm:1"])
        for passes, stamp in ((2, ""), (3, "+three-pass")):
            plan = rwm.plan_job([path], "c", self.pins, specs, passes=passes)
            asked = [[a for a in launch["args"] if a.startswith("--num_iterations=")] for launch in plan.job["launches"]]
            # the engine's own benchmark entry keeps its five, whatever the text rows make
            self.assertEqual(asked, [[f"--num_iterations={passes}"], [f"--num_iterations={passes}"], ["--num_iterations=5"]])
            self.assertEqual([rwm.pass_stamp(row, passes) for row in plan.rows[:2]], [stamp, stamp])

    def test_the_records_name_the_counted_pass_and_what_is_set(self):
        consoles = [self.console([self.answer(90.0, 100.0), self.answer(900.0, 470.0)])] * 2
        plan = self.text_plan()
        _, _, recs = self.text_records(plan, consoles, "fields")
        # run 1 built the driver's cache: both of its passes say so, in the phones' field
        self.assertEqual([(r["conditions"]["countedPass"], r["conditions"]["launchFirstEver"], r["conditions"]["loadSeconds"]) for r in recs],
                         [(2, True, 1.0), (2, True, 1.0), (2, False, 1.0), (2, False, 1.0)])
        self.assertEqual({r["metrics"]["harnessStamp"] for r in recs}, {rwm.HARNESS_STAMP + "+two-pass"})
        # the row names the sampler, and the command line holds what it names
        self.assertEqual({r["conditions"]["sampler"] for r in recs}, {"temperature 0 (--temp 0 --top-p 1), the rest from the model file"})
        self.assertIn(" --temp 0 --top-p 1 ", " ".join(plan.job["launches"][0]["args"]))
        self.assertNotIn("--top-k", plan.job["launches"][0]["args"])

    def test_start_to_first_text_from_log(self):
        def event(at, **delta):
            timings = {"prompt_n": 19, "prompt_ms": 20.0, "prompt_per_second": 950.0, "predicted_n": 1, "predicted_per_second": 0.0,
                       "predicted_ms": at}
            return f"data: {json.dumps({'choices': [{'delta': delta}], 'timings': timings})}\n\n"
        # b13368 sends the role with the first token, then nothing for the two tokens of "<think>\n"
        answer = event(0.001, role="assistant", content=None) + event(5.001, reasoning_content="\n") + event(9.001, reasoning_content="Okay")
        answer += event(509.001, reasoning_content=" then")
        row = self.text_plan().rows[0]
        meta = {"start": "1970-01-01T09:01:39.5000000+09:00"}
        # pass 1 ended at 101.9 s, half a second after its first word; the program started at 99.5 s
        self.assertEqual(rwm.start_to_first_text_from_log(row, self.console([answer, answer]), meta),
                         {"startToFirstTextFromLogMS": 1900.0, "startToFirstTextFromLogBasis": "first visible text: the end of the answer at the "
                          "client less the engine's time from that text on"})
        cut = self.console([answer]).replace("===TWO_PASS pass 1 end 101.900===\n", "")
        for name, console in (("no text", self.console([event(0.001, role="assistant")])), ("cut", self.console([answer[:-40]])),
                              ("no end", cut)):
            with self.subTest(name):
                self.assertEqual(rwm.start_to_first_text_from_log(row, console, meta), {})
        path = self.cells("windows litert-lm org/model short-chat backend=gpu file=m.litertlm context-tokens=2048 runs=1\n")
        litert, = rwm.plan_job([path], "c", self.pins, rwm.parse_model_specs(["litert-lm:org/model=m.litertlm:1"])).rows
        log = "I0000 00:00:1797994564.155692   32600 litert_lm_lib.cc:1281] Creating engine\n  Init to first token: 2.47 s\n"
        meta = {"start": "2026-12-23T11:56:04.0643392+09:00"}
        self.assertEqual(rwm.start_to_first_text_from_log(litert, log, meta),
                         {"startToFirstTextFromLogMS": 2561.4, "startToFirstTextFromLogBasis": "the engine's first token"})
        self.assertEqual(rwm.start_to_first_text_from_log(litert, "  Time to first token: 1.18 s\n", meta), {})  # before v0.21.0

    def test_taking_turns_keeps_to_one_place_of_compute(self):
        lines = [f"windows litert-lm litert-community/Qwen3-0.6B short-chat {b} file=q.litertlm context-tokens=2048 runs=4\n"
                 for b in ("backend=cpu", "backend=gpu", "backend=gpu adapter=igpu")]
        lines += [f"windows llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat {b}file={GGUF} context-tokens=2048 runs={n}\n"
                  for b, n in (("", 3), ("backend=gpu ", 4), ("backend=cuda ", 4))]
        path = self.cells("".join(lines))
        specs = rwm.parse_model_specs([f"llama.cpp:unsloth/Qwen3-0.6B-GGUF={GGUF}:1", "litert-lm:litert-community/Qwen3-0.6B=q.litertlm:1"])
        plan = rwm.plan_job([path], "c", self.pins, specs, llama_tag="b13368", take_turns=True)
        # the Intel GPU has no turn: every change of the adapter removes the model's GPU caches
        self.assertEqual([(r.row_id, r.arm, launch.get("turn"), launch["id"]) for r, launch in zip(plan.rows, plan.job["launches"])], [
            ("r00", "litert-lm-cpu", "Qwen 3 0.6B cpu", "r00"), ("r01", "llama.cpp", "Qwen 3 0.6B cpu", "r01"),
            ("r02", "litert-lm-gpu", "Qwen 3 0.6B gpu", "r02"), ("r03", "llama.cpp-gpu", "Qwen 3 0.6B gpu", "r03"),
            ("r04", "llama.cpp-cuda", "Qwen 3 0.6B gpu", "r04"), ("r05", "litert-lm-gpu-igpu", None, "r05")])
        same = rwm.plan_job([path], "c", self.pins, specs, llama_tag="b13368")
        self.assertEqual([r.arm for r in same.rows][:3], ["litert-lm-cpu", "litert-lm-gpu", "litert-lm-gpu-igpu"])
        self.assertFalse(any("turn" in launch for launch in same.job["launches"]))

    def test_a_pass_that_is_missing_or_reused_a_prompt_is_flagged(self):
        good = self.answer(900.0, 470.0)
        for name, console, flag in (
                ("one", self.console([good]), "benchmark-iteration-count-1-expected-2"),
                ("reused", self.console([good, self.answer(900.0, 470.0, cached=18)]), "iteration-2-prompt-cache-used"),
                ("died", self.console([good, ""], why="curl exit 52: Empty reply from server"), "two-pass-launch-failed")):
            with self.subTest(name):
                clean, total, recs = self.text_records(self.text_plan(runs=1), [console], name)
                self.assertEqual((clean, total, len(recs)), (0, 1, 2))
                self.assertIn(flag, recs[1]["conditions"]["protocolFlags"])


# Google's package: the lines of its log in the form v0.21.0 prints them, with round numbers. Pass 2 is 10 % slower than the number
# that counts, pass 3 is 10 % faster, pass 4 is that number, and pass 5 is faster than all.
PACKAGE_PIN = rwm.windows_package.pinned()
PACKAGE_HEAD = {"wheel": [{"name": PACKAGE_PIN["artifact"], "sha256": PACKAGE_PIN["sha256"]}],
                "library": {"name": PACKAGE_PIN["library"], "sha256": PACKAGE_PIN["library_sha256"]},
                "threads": "default", "ynnpack": "auto", "context": 2048}
PACKAGE_NUMBERS = {"cpu": (200.0, 60.0), "gpu": (10000.0, 400.0)}


def package_console(launch: dict, head: dict | None = None, ynnpack: bool = True, adapter: str | None = None, runs=lambda lines: lines) -> str:
    """The log of a launch of Google's package. head: changes to its first line; runs: what becomes of its LITERTLM_RUN lines."""
    words = launch["args"]
    place, passes = "gpu" if "--backend=gpu" in words else "cpu", int(words[words.index("--passes") + 1])
    prompt, reply = PACKAGE_NUMBERS[place]
    counts = (19, 128) if "--chat" in words else (1024, 256)
    model = words[words.index("--model") + 1].removeprefix("{model:").removesuffix("}")
    out = ["LITERTLM_PACKAGE " + json.dumps({**PACKAGE_HEAD, "model": model, "backend": place, "threads": "default", "passes": passes, **(head or {})}),
           "INFO: [magic_number_utils.cc:124]   config[0]: magic_number=32771, target_number=2048, signature_prefix=null"]
    if place == "cpu":
        out += ["VERBOSE: Replacing 1921 out of 2091 node(s) with delegate (YNNPackDelegate) node, yielding 284 partitions for subgraph 2 (decode).",
                "VERBOSE: Replacing 113 out of 312 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 226 partitions for subgraph 2 (decode)."
                ] if ynnpack else [
                "VERBOSE: Replacing 2108 out of 2343 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 1 partitions for subgraph 2 (decode)."]
    elif adapter != "":
        card = adapter or (NVIDIA + ", backend=Direct3D 12, adapterType=Discrete GPU" if "pyreal" not in launch["tool"] else
                           "Intel(R) Graphics, backend=Direct3D 12, adapterType=Integrated GPU")
        out.append(f"INFO: [environment.cc:559] Selected adapter: {card}")
    lines = []
    for n, factor in enumerate((0.5, *PASSES)[:passes], 1):
        run = {"pass": n, "engineSettings": {"backend": place, "cache_dir": "directory" if place == "cpu" else ":nocache"},
               "init_time_in_second": 2.5, "time_to_first_token_in_second": counts[0] / (prompt * factor),
               "last_prefill_token_count": counts[0], "last_prefill_tokens_per_second": prompt * factor,
               "last_decode_token_count": counts[1], "last_decode_tokens_per_second": reply * factor}
        if "--chat" in words:
            run.update(first_text_in_second=0.5, max_output_tokens=128, reached_max_output=True,
                       answer=f"Answer {n}: a phone can answer offline, and no word of the question leaves it.")
        lines.append("LITERTLM_RUN " + json.dumps(run))
    return "\n".join(out + runs(lines)) + "\n"


def edited(at: int, **values):
    """For package_console: the LITERTLM_RUN line number `at` with other values."""
    def runs(lines):
        run = {**json.loads(lines[at][len("LITERTLM_RUN "):]), **values}
        return [*lines[:at], "LITERTLM_RUN " + json.dumps(run), *lines[at + 1:]]
    return runs


class Drafters(Case):
    lit = "litert-community/gemma-4-E2B-it-litert-lm"
    bundle = "gemma-4-E2B-it.litertlm"
    gg = "ggml-org/Qwen3.5-4B-GGUF/Qwen3.5-4B-Q4_0"
    helper = "mtp-Qwen3.5-4B-Q4_0.gguf"
    inside = "ornith-ai/Ornith-1.5-9B-GGUF/Ornith-1.5-9B-Q4_K_M"
    cli = f"windows litert-lm {lit} short-chat backend=gpu context-tokens=2048 runs=3 file={bundle}"
    server = f"windows llama.cpp {gg} short-chat backend=cuda context-tokens=2048 runs=3 drafter-file={helper}"
    specs = [f"{lit}={bundle}:1", f"{gg}=Qwen3.5-4B-Q4_0.gguf:2", f"{gg}={helper}:3",
             f"{inside}=Ornith-1.5-9B-Q4_K_M.gguf:4"]

    registered = drafters.load_table()["llama.cpp"]["ggml-org/Qwen3.5-4B-GGUF"][helper]["sha256"]

    def pair(self, line, mode="on", specs=None, before="", **options):
        cells = self.cells(f"{before}{line} drafter=off\n{line} drafter={mode}\n")
        self.assertEqual(validate_cells.validate_file(cells)[0], [])
        return rwm.plan_job([cells], "c", self.pins, rwm.parse_model_specs(specs or self.specs), **options)

    def test_bad_rows(self):
        real = "drafter= needs a real text: the forced token counts say nothing of a guess, and LiteRT-LM refuses them with it"
        old = "drafter=: engine-build=b11721 is older than the engine's words for it, or names no release"
        on = self.cli + " drafter=on"
        for line, why in (
                (on.replace("short-chat", TASK), real), (on.replace("short-chat", "endurance-chat-10m"), real),
                (on.replace("gpu", "npu"), "drafter= on windows litert-lm: no runner here passes it on"),
                (on.replace(self.bundle, "other.litertlm"), "drafter=: other.litertlm holds no helper model by models/drafters.json"),
                (on + " drafter-file=a.gguf", "drafter-file= is for llama.cpp: LiteRT-LM's helper model lies in the model's own file"),
                (self.server + " drafter=adaptive", "drafter=adaptive is for LiteRT-LM only; llama.cpp cannot switch the helper model on and off as it runs"),
                (self.server.split(" drafter-file")[0] + " drafter=on", "drafter=: Qwen3.5-4B-Q4_0.gguf holds no helper model by models/drafters.json"),
                (self.server.replace(self.helper, "bad.gguf") + " drafter=on", "drafter-file=bad.gguf: not a helper model in models/drafters.json"),
                (self.server + " drafter=on engine-build=b11721", old), (self.server + " drafter=on beside=b11721", old),
                (self.server, "drafter-file= goes with drafter=on|off"), (on, "drafter=on stands alone")):
            with self.subTest(line=line):
                path = self.cells(line)
                self.assertIn(why, "\n".join(validate_cells.validate_file(path)[0]))
                with self.assertRaises(ValueError) as error:
                    rwm.load_rows([path])
                self.assertIn(why, str(error.exception))
        with self.assertRaisesRegex(ValueError, "older than"):
            self.pair(self.server, llama_tag="b11721")
        with self.assertRaisesRegex(ValueError, self.helper):
            self.pair(self.server, specs=self.specs[:2])

    def test_local_files_and_old_builds(self):
        for line, label in ((self.cli, "litert_label"), (self.cli + " engine=package", "package_label")):
            with self.assertRaisesRegex(ValueError, "older than"):
                self.pair(line, **{label: "v0.18.0"})
        main = self.tmp / "Qwen3.5-4B-Q4_0.gguf"
        main.write_bytes(b"target")
        (main.parent / self.helper).write_bytes(b"draft")
        plan = self.pair(self.server, specs=[f"{self.gg}={main}"])
        self.assertEqual([x["bytes"] for x in plan.job["models"]], [6, 5])
        self.assertEqual({x["drafterFile"] for x in plan.job["launches"]}, {self.helper})

    def ordinary(self, line):
        cells = self.cells(line.split(" drafter-file=")[0] + "\n")
        return rwm.plan_job([cells], "c", self.pins, rwm.parse_model_specs(self.specs))

    def reject_half(self, line, half):
        pair = self.pair(line, "adaptive" if half == "adaptive" else "on")
        # A hand import put just this launch under the first row's name.
        launch = pair.job["launches"][0 if half == "off" else 1]
        pair.job["launches"] = [dict(launch, id="r00")]
        logs = self.tmp / half
        self.host_run(pair, logs)
        plan = self.ordinary(line)
        with self.assertRaises(RuntimeError) as stopped:
            rwm.check_runs(plan, logs)
        self.assertIn(f"r00_run1: the run's drafter settings differ from {plan.rows[0].stem}", str(stopped.exception))

    def test_ordinary_server_refuses_off(self):
        self.reject_half(self.server, "off")

    def test_ordinary_server_refuses_on(self):
        self.reject_half(self.server, "on")

    def test_ordinary_server_refuses_on_with_internal_helper(self):
        self.reject_half(self.server.split(" drafter-file=")[0].replace(self.gg, self.inside), "on")

    def test_server_helper_is_visible_even_without_the_sampler(self):
        plan = self.ordinary(self.server)
        logs = self.tmp / "helper"
        self.host_run(plan, logs)
        meta = logs / "r00_run1.json"
        plain = meta.read_text()
        for flag in ("--spec-type draft-mtp", f"-md {self.helper}"):
            with self.subTest(flag=flag), self.assertRaisesRegex(RuntimeError, "r00_run1: the run's drafter settings"):
                meta.write_text(plain.replace("--top-p 1", flag).replace(" --spec-type none", ""))
                rwm.check_runs(plan, logs)

    def test_ordinary_litert_refuses_both_halves(self):
        for half in ("off", "on", "adaptive"):
            with self.subTest(half=half):
                self.reject_half(self.cli, half)

    def test_ordinary_package_refuses_both_halves(self):
        for half in ("off", "on", "adaptive"):
            with self.subTest(half=half):
                self.reject_half(self.cli + " engine=package", half)

    def test_ordinary_server_with_and_without_spec_type_none(self):
        plan = self.ordinary(self.server)
        logs = self.tmp / "plain"
        self.host_run(plan, logs)
        meta = logs / "r00_run1.json"
        self.assertIn("--spec-type none", meta.read_text())
        meta.write_text(meta.read_text().replace(" --spec-type none", ""))
        with contextlib.redirect_stderr(io.StringIO()) as warned:
            self.assertEqual(rwm.check_runs(plan, logs), 3)
        self.assertEqual(warned.getvalue(), "")

    def test_server_without_sampler_or_command_warns_once(self):
        plan = self.ordinary(self.server)
        logs = self.tmp / "incomplete"
        self.host_run(plan, logs)
        meta = logs / "r00_run1.json"
        meta.write_text(meta.read_text().replace(" --top-p 1", ""))
        (logs / "r00_run2.json").write_text("{}")
        with contextlib.redirect_stderr(io.StringIO()) as warned:
            self.assertEqual(rwm.check_runs(plan, logs), 2)
        self.assertEqual(warned.getvalue().count("not compared with the rows"), 1)
        self.assertEqual(warned.getvalue().count("drafter settings"), 1)
        for name in ("r00_run1", "r00_run2"):
            self.assertIn(name, warned.getvalue())

    def test_server_start_line_can_identify_a_half(self):
        plan = self.ordinary(self.server)
        logs = self.tmp / "start"
        self.host_run(plan, logs)
        (logs / "r00_run1.json").write_text('{"server": {"passes": 2}}')
        launch = self.pair(self.server).job["launches"][0]
        (logs / "job.log").write_text(f"r00_run1 start: {ex.dry_command(launch)}\n")
        with self.assertRaisesRegex(RuntimeError, "r00_run1: the run's drafter settings"):
            rwm.check_runs(plan, logs)

    def test_resume_checks_mode_and_helper(self):
        plan = self.pair(self.server)
        logs = self.tmp / "logs"
        self.host_run(plan, logs)
        meta = logs / "r01_run1.json"
        old = meta.read_text()
        for before, after in (("draft-mtp", "none"), (self.helper, "wrong.gguf")):
            meta.write_text(old.replace(before, after))
            with self.assertRaisesRegex(RuntimeError, "drafter"):
                rwm.check_runs(plan, logs)
        plan, logs = self.pair(self.cli), self.tmp / "logs-cli"
        self.host_run(plan, logs)
        rwm.check_runs(plan, logs)
        meta = logs / "r00_run1.json"       # the launch of an ordinary row: no helper either, but the file's own sampler
        meta.write_text(meta.read_text().replace(" --sampler_top_k=1", ""))
        with self.assertRaisesRegex(RuntimeError, "drafter"):
            rwm.check_runs(plan, logs)

    def test_litert_commands(self):
        for mode in ("on", "adaptive"):
            for extra in ("", " engine=package"):
                plan = self.pair(self.cli + extra, mode)
                for launch, half in zip(plan.job["launches"], ("off", mode)):
                    expected = (rf'{LITERT_HEAD} --backend=gpu --model_path=C:\m\{self.bundle} '
                                r'"--input_prompt_file=<job dir>\prompts\short-chat.txt" --max_num_tokens=2048 --max_output_tokens=128 '
                                '--num_iterations=2 --async=false --benchmark --benchmark_prefill_tokens=0 --benchmark_decode_tokens=0 '
                                f'--use_session=false --sampler_top_k=1 --speculative_decoding={half} --preferred_device_substr=NVIDIA')
                    if extra:
                        folder = rf"C:\b\engines\{PACKAGE_PIN['folder']}\py"
                        expected = (rf'{folder}\python.exe {folder}\..\litertlm_package_windows.py --model C:\m\{self.bundle} '
                                    rf'--backend=gpu --context 2048 --passes 2 --chat "<job dir>\prompts\short-chat.txt" --max-output 128 --drafter={half}')
                    self.assertEqual(ex.dry_command(launch), expected)
                self.assertEqual([x["firstRun"] for x in plan.job["launches"]], [1, 1, 2, 2, 3, 3])
        plan = self.pair(self.cli.replace("gpu", "cpu"))
        for launch, half in zip(plan.job["launches"], ("off", "on")):
            self.assertIn(f" --backend=cpu --model_path=C:\\m\\{self.bundle} ", ex.dry_command(launch))
            self.assertTrue(ex.dry_command(launch).endswith(f" --use_session=false --sampler_top_k=1 --speculative_decoding={half}"), ex.dry_command(launch))
        self.pair(self.cli.replace("gpu", "cpu") + " engine=package")
        with mock.patch.dict(os.environ, BENCH_WINDOWS_ENGINE_QOS="alt"), self.assertRaisesRegex(RuntimeError, "one half of a drafter= pair"):
            ex.run(plan, self.tmp, None)

    def test_server_commands_and_turns(self):
        plan = self.pair(self.server)
        launches = plan.job["launches"]
        self.assertEqual([x["id"] for x in launches], ["r00", "r01", "r01", "r00", "r00", "r01"])
        self.assertEqual([(x["name"], x["bytes"]) for x in plan.job["models"]], [("Qwen3.5-4B-Q4_0.gguf", 2), (self.helper, 3)])
        for row, launch, spec in zip(plan.rows, launches, ("none", rf"draft-mtp -md C:\m\{self.helper} -ngld 99")):
            self.assertEqual(ex.dry_command(launch),
                             r"C:\b\engines\llama-cuda\llama-server.exe -lv 4 -m C:\m\Qwen3.5-4B-Q4_0.gguf -c 2048 -n 128 "
                             f"--temp 0 --top-k 1 --repeat-penalty 1.0 -ngl 99 -fa on --spec-type {spec} -np 1 --no-cache-prompt "
                             "--cache-ram 0 --ctx-checkpoints 0 --no-context-shift --host 127.0.0.1 --port 0")
            body = json.loads(ex.request_file(row, plan))
            self.assertEqual(body, parsers.llama_server_request(rwm.prompt_file("short-chat").read_text(), False, top_1=True, budget=128))
        for backend in ("cpu", "gpu"):
            line = self.server.split(" drafter-file")[0].replace(self.gg, self.inside).replace("cuda", backend)
            plan = self.pair(line)
            self.assertEqual(plan.rows[1].arm, ("llama.cpp" if backend == "cpu" else "llama.cpp-gpu") + "-drafter-on")
            words = plan.job["launches"][1]["args"]
            self.assertNotIn("-md", words)
            self.assertIn("draft-mtp", words)
            self.assertIn("-lv", words)
            self.assertFalse(plan.choices[1].options["chat_template_kwargs"]["enable_thinking"])
        name = "LiquidAI/LFM2.5-2.6B-GGUF/LFM2.5-2.6B-Q4_K_M"
        helper = "LFM2.5-2.6B-DSpark-Q4_K_M.gguf"
        line = self.server.replace(self.gg, name).replace(self.helper, "LiquidAI/LFM2.5-2.6B-DSpark-GGUF/" + helper)
        for target in (line, line.replace("LiquidAI/LFM2.5-2.6B-DSpark-GGUF/", "")):
            plan = self.pair(target, specs=[f"{name}=LFM2.5-2.6B-Q4_K_M.gguf:1", f"{name}={helper}:2"])
            self.assertIn(rf"--spec-type draft-dspark -md C:\m\{helper} -ngld 99 --spec-draft-n-max 10 ", ex.dry_command(plan.job["launches"][1]))
        registered = drafters.load_table()["llama.cpp"]["LiquidAI/LFM2.5-2.6B-GGUF"]["LiquidAI/LFM2.5-2.6B-DSpark-GGUF/" + helper]["sha256"]
        for _, rec in self.logs(plan, "dspark", digest=registered):
            self.assertEqual({k: rec["conditions"]["drafter"][k] for k in ("repo", "file", "sha256")},
                             dict(repo="LiquidAI/LFM2.5-2.6B-DSpark-GGUF", file=helper, sha256=registered))
        both = f"{self.server} drafter=off\n{self.server} drafter=on\n"       # pairs run one after the other, each half in turn
        plan = self.pair(line, specs=[*self.specs, f"{name}=LFM2.5-2.6B-Q4_K_M.gguf:1", f"{name}={helper}:2"], before=both)
        self.assertEqual([x["id"] for x in plan.job["launches"]], [f"r0{n}" for n in (0, 1, 1, 0, 0, 1, 2, 3, 3, 2, 2, 3)])
        plan = self.pair(self.server, before=self.server.split(" drafter-file")[0] + "\n")       # an ordinary row beside the pair finds its own file
        self.assertEqual(plan.models[rwm.model_key(plan.rows[0])][0].name, "Qwen3.5-4B-Q4_0.gguf")

    def logs(self, plan, name, reverse=False, evidence="both", digest=registered, said=""):
        campaign = self.tmp / "raw" / name
        logs = campaign / "host-logs" / "inv"
        starts = []

        def output(launch, run, text, meta):
            starts.append(f"{launch['id']}_run{run} start: {ex.dry_command(launch)}")
            active = (launch["id"] == "r01") != reverse
            if launch.get("passes"):
                meta["modelSha256"].pop(plan.rows[0].drafter_file, None)
                meta["modelSha256"].update({plan.rows[0].drafter_file: digest} if digest else {})
                answer = TextRows.answer(400, 50)
                if active and evidence != "log":
                    answer = answer.replace('"cache_n"', '"draft_n": 55, "draft_n_accepted": 44, "cache_n"')
                text = TextRows.console(TextRows(), [answer] * 2)
                if active and evidence != "answer":
                    timing = "".join(f"slot print_timing: id  0 | task {n} | draft acceptance = 0.80000 (   44 accepted /    55 generated), mean len =  {3.32+n}\n"
                                     for n in range(2))
                    text = text.replace("===TWO_PASS stopped", timing + "===TWO_PASS stopped")
            elif "--chat" in launch["args"]:
                text = text.replace('"answer": "', '"answer": "' + said)
                if active:
                    text = text.replace('"pass":', '"mtp_num_draft_tokens":72,"mtp_num_accepted_tokens":40,"mtp_rounds":24,"mtp_emitted_tokens":64,"pass":')
            else:
                mtp = ("  Speculative Decoding (MTP):\n    Acceptance rate:   55.6% (40 of 72 drafted tokens)\n"
                       "    Tokens per round:  2.67 (64 emitted)\n") if active else ""
                text = ("max_tokens: 2048\nINFO: [environment.cc:559] Selected adapter: " + NVIDIA + "\n" +
                        ("I0000 00:00:1.000000 1 litert_lm_lib.cc:1612] Running single-turn conversation\n"
                         "A phone can answer offline, and no word of the question leaves it.\n"
                         f"BenchmarkInfo:\n{mtp}Prefill Turn 1: Processed 21 tokens in 100.00ms duration.\n"
                         "Decode Turn 1: Processed 128 tokens\nTime to first token: 0.42 s\n"
                         "Prefill Speed: 210.0 tokens/sec\nDecode Speed: 50.0 tokens/sec\n") * 2)
            return text, meta

        self.host_run(plan, logs, output)
        (logs / "job.log").write_text("\n".join(starts))
        with contextlib.redirect_stdout(io.StringIO()):
            rwm.write_records(plan, campaign, "inv", litert_label=LITERT_LABEL, litert_pins=LITERT_PINS)
        return [(str(p), json.loads(line)) for p in campaign.glob("*.jsonl") for line in p.read_text().splitlines()]

    def test_records(self):
        for n, line in enumerate((self.server, self.cli, self.cli + " engine=package")):
            mode = "adaptive" if n == 2 else "on"
            plan = self.pair(line, mode)
            records = self.logs(plan, str(n))
            for half in ("off", mode):
                found = session_check.Check.row_records(f"{line.split()[1]} {line.split()[2]} short-chat drafter={half}", records)
                self.assertEqual(len(found), 6)
                for path, rec in found:
                    cond = rec["conditions"]
                    self.assertEqual(build_summary.device_row(path, rec, {})["runtime"], ("litert-lm-gpu" if n else "llama.cpp-cuda") + "-drafter-" + half)
                    self.assertEqual(record_conditions.missing(rec), [])
                    self.assertEqual(cond["protocolFlags"], [])
                    self.assertIs(cond["speculativeDecoding"], half != "off")
                    self.assertEqual((cond["sampler"], cond["thinking"]), ("greedy", False))
                    expected = {"where": "inside"} if n else dict(where="beside", repo="ggml-org/Qwen3.5-4B-GGUF", file=self.helper, sha256=self.registered)
                    if half != "off":
                        expected.update(dict(guessedTokens=72, acceptedTokens=40, acceptedPct=55.6, tokensPerRound=2.67) if n else
                                        dict(guessedTokens=55, acceptedTokens=44, acceptedPct=80.0, tokensPerRound=3.32 if cond["run"] == 1 else 4.32))
                    self.assertEqual(cond["drafter"], expected)
                    self.assertEqual(rec["model"]["sha256"], sha_of(rec["model"]["file"]))

    def test_a_helper_file_of_another_content(self):
        """It has no repository, and a launch whose digest is missing stops no other row."""
        plan = self.pair(self.server)
        for n, (digest, said) in enumerate((("0" * 64, {"sha256": "0" * 64}), (None, {}))):
            records = self.logs(plan, f"other{n}", digest=digest)
            self.assertEqual(len(records), 12)
            for _, rec in records:
                helper = rec["conditions"]["drafter"]
                self.assertEqual({k: helper[k] for k in helper if k in ("where", "repo", "file", "sha256")}, dict(where="beside", file=self.helper, **said))
                self.assertEqual(rec["model"]["sha256"], sha_of(rec["model"]["file"]))

    def test_a_reply_of_the_package_counts_nothing(self):
        line = "slot print_timing: id  0 | task 1 | draft acceptance = 0.80000 (    4 accepted /     5 generated), mean len =  2.00 "
        plan = self.pair(self.cli + " engine=package")
        for _, rec in self.logs(plan, "said", said=line):
            on = rec["runtime"].endswith("-on")
            self.assertEqual(rec["conditions"]["drafter"].get("guessedTokens"), 72 if on else None)

    def test_server_counts_from_either_source(self):
        for evidence in ("answer", "log"):
            records = self.logs(self.pair(self.server), evidence, evidence=evidence)
            for _, rec in records:
                if rec["runtime"].endswith("-on"):
                    cond = rec["conditions"]
                    self.assertEqual(cond["protocolFlags"], [])
                    self.assertEqual(cond["drafter"]["acceptedTokens"], 44)
                    if evidence == "answer":
                        self.assertIsNone(cond["drafter"]["tokensPerRound"])

    def test_idle_and_unasked(self):
        for n, line in enumerate((self.server, self.cli, self.cli + " engine=package")):
            for _, rec in self.logs(self.pair(line), str(n), reverse=True):
                expected = "drafter-did-not-run" if rec["runtime"].endswith("-on") else "drafter-ran-unasked"
                self.assertIn(expected, rec["conditions"]["protocolFlags"])

class PackageRows(Case):
    """engine=package: LiteRT-LM from Google's own wheel."""

    CPU = f"windows litert-lm litert-community/Qwen3-0.6B {TASK} backend=cpu regime=warm runs=3 file={LITERT_FILE} context-tokens=2048"
    CHAT = f"windows litert-lm litert-community/Qwen3-0.6B short-chat backend=cpu runs=3 file={LITERT_FILE} context-tokens=2048 engine=package"
    GPU = CPU.replace("backend=cpu", "backend=gpu") + " engine=package"
    INTEL = CPU.replace("backend=cpu", "backend=gpu adapter=igpu") + " engine=package"

    def package_plan(self, *lines, specs=SPECS, native_passes: int = 4, passes: int = 4):
        return rwm.plan_job([self.cells("\n".join(lines) + "\n")], "c", self.pins, rwm.parse_model_specs(specs), llama_tag="b13368",
                            passes=passes, native_passes=native_passes)

    def package_records(self, plan, name: str, older: str | None = None, states=(), stamp=rwm.HARNESS_STAMP, **console) -> tuple:
        """The logs of a plan as the host leaves them, and their records. older: the folder the package ran from, when it was another."""
        campaign, starts = self.tmp / "raw" / name, []

        def on_host(launch, run, text, meta):
            said = ex.dry_command(launch)
            starts.append(f"{launch['id']}_run{run} start: {said}" if older is None else f"{launch['id']}_run{run} start: {said}".replace(PACKAGE_PIN["folder"], older))
            # run_job.ps1 writes the program without its folder there, and the whole path into job.log
            meta["command"] = "python.exe " + said.split("python.exe ", 1)[1] if "python.exe " in said else said
            if launch["tool"].startswith("google-"):
                settings = dict(console)
                if launch["tool"] != PACKAGE_PIN["folder"] and not launch.get("gpuPreference"):
                    pin = next(p for p in plan.packages.values() if p["folder"] == launch["tool"])
                    settings.setdefault("head", dict(wheel=[dict(name=pin["artifact"], sha256=pin["sha256"])],
                                                     library=dict(name=pin["library"], sha256=pin["library_sha256"])))
                text = package_console(launch, **settings)
                if "--cache-dir" in launch["args"]:
                    path = r"C:\job\weights\file_1_2.xnnpack_cache"
                    state = states[run - 1] if states else "loaded"
                    before = {path: [10, 1, 2, 3]}
                    meta["weightsBefore"] = json.dumps({} if state == "built" else before)
                    meta["weightsAfter"] = json.dumps({} if state == "missing" else {path: [10, 2, 2, 3]} if state == "rewrite" else before)
                    if state != "unread":
                        text = f"XNNPack weight cache loaded from '{path}'.\n" + text
                    if state == "message":
                        text += "XNNPack weight cache: written to disk\n"
            return text, meta
        self.host_run(plan, campaign / "host-logs" / "inv", on_host)
        (campaign / "host-logs" / "inv" / "job.log").write_text("\n".join(starts) + "\n", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()) as said:
            clean, total = rwm.write_records(plan, campaign, "inv", litert_label=LITERT_LABEL, pins=self.pins, litert_pins=LITERT_PINS, stamp=stamp)
        self.said, self.campaign = said.getvalue(), campaign
        return clean, total, {path.stem: [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] for path in campaign.glob("*.jsonl")}

    def test_windows_package_times_a_message_from_the_call(self):
        import runpy
        engine, turn, package = mock.MagicMock(), mock.Mock(options={}), mock.Mock()
        talk = engine.create_conversation.return_value.__enter__.return_value
        talk.send_message_stream.return_value = [mock.Mock(channels={})]
        package._ffi.get_checked.return_value = 1
        info = dataclasses.make_dataclass("Info", ["init_time_in_second", "init_to_first_token_time_in_second",
                                                  "last_decode_token_count"])(2, 3.125, 10)
        talk.get_benchmark_info.return_value = info
        with patch.object(sys, "path", list(sys.path)), patch.object(sys, "dont_write_bytecode", True):
            worker = runpy.run_path(str(rwm.windows_package.WORKER_FILES[0]))
        with patch.dict(sys.modules, litert_lm=package), patch("time.perf_counter", side_effect=[11, 11.25]):
            run = worker["one_message"](engine, 10, "Hello", 128, turn)
        self.assertEqual((run["first_token_in_second"], run["first_text_in_second"], run["prefill_turns"]), (0.125, 0.25, 1))

    def test_package_clocks_from_windows_logs(self):
        # The package lines of two launches of litert-lm-api 0.21.0 on Windows, one benchmark and one chat.
        for kind, line in (("bench", self.CPU + " engine=package"), ("chat", self.CHAT)):
            log = (DATA / f"package-{kind}.txt").read_text(encoding="utf-8")
            _, runs = rwm.windows_package.lines_of(log)
            with self.subTest(kind=kind):
                _, _, found = self.package_records(self.package_plan(line), kind, runs=lambda _: log.splitlines()[1:])
                records, = found.values()
                if kind == "bench":
                    passes = records[0]["conditions"]["launchPasses"]
                    self.assertEqual([round(p["firstStepAtMostMS"], 4) for p in passes], [22.1489, 17.8822, 18.7747, 21.711])
                    self.assertEqual(passes[0]["firstTokenLatencyMS"], 4663.40209875)
                    rows = build_summary.launch_pass_rows({}, "", records[0])
                    self.assertEqual([r["first_step_max_ms"] for r in rows], [p["firstStepAtMostMS"] for p in passes])
                else:
                    for rec, run in zip(records, runs):
                        m = rec["metrics"]
                        self.assertEqual(rec["conditions"]["firstTokenClock"], "call to first text")
                        self.assertEqual(m["firstTokenLatencyMS"], run["first_text_in_second"] * 1000)
                        self.assertAlmostEqual(m["firstStepAtMostMS"], m["firstTokenLatencyMS"] - 19000 / m["promptTokensPerSecond"])
                        self.assertNotIn("firstTextLatencyMS", m)
                    self.assertAlmostEqual(records[0]["metrics"]["firstStepAtMostMS"], 44.9684, places=5)

    def test_package_clocks_do_not_fill_in_a_missing_time(self):
        def changed(lines):
            runs = [json.loads(line.split(" ", 1)[1]) for line in lines]
            runs[0].update(first_token_in_second=0.25, prefill_turns=1)
            runs[1].update(first_token_in_second=0.01)
            del runs[2]["first_text_in_second"]
            return ["LITERTLM_RUN " + json.dumps(r) for r in runs]

        _, _, found = self.package_records(self.package_plan(self.CHAT), "times", runs=changed)
        records, = found.values()
        a, b, c, d = [rec["metrics"] for rec in records[:4]]
        self.assertEqual((a["firstTokenLatencyMS"], a["firstTextLatencyMS"], a["prefillTurns"]), (250, 500, 1))
        self.assertAlmostEqual(a["firstStepAtMostMS"], 250 - 19000 / a["promptTokensPerSecond"])
        for rec in records[:3]:
            self.assertNotIn("firstTokenClock", rec["conditions"])
        self.assertNotIn("firstStepAtMostMS", b)
        self.assertNotIn("firstStepAtMostMS", c)
        self.assertEqual(c["firstTokenLatencyMS"], 19 / c["promptTokensPerSecond"] * 1000)
        self.assertEqual(d["firstTokenLatencyMS"], 500)

        _, runs = rwm.windows_package.lines_of((DATA / "package-bench.txt").read_text())
        runs[0]["init_to_first_token_time_in_second"] = 3
        del runs[1]["init_to_first_token_time_in_second"]
        runs[2]["last_decode_tokens_per_second"] = None
        row = self.package_plan(self.CPU + " engine=package").rows[0]
        log = "\n".join("LITERTLM_RUN " + json.dumps(r) for r in runs)
        samples = rwm.windows_package.read(row, log, LITERT_FILE, 4, PACKAGE_PIN, "", {})["samples"]
        self.assertEqual(len(samples), 4)
        self.assertFalse(any("firstStepAtMostMS" in m for m in samples))

    def test_command_lines(self):
        plan = self.package_plan(self.CPU + " engine=package", self.CHAT, self.GPU, self.INTEL)
        script, model = r"C:\b\engines\google-0.21.0\{}\..\litertlm_package_windows.py", rf"C:\m\{LITERT_FILE}"
        long, chat = "--context 2048 --passes 4 --prefill 1024 --decode 256", r"--context 2048 --passes 4 --chat"
        said = [ex.dry_command(launch) for launch in plan.job["launches"]]
        weights, = plan.job["cpuWeights"]
        self.assertEqual(weights["bytes"], plan.models[rwm.model_key(plan.rows[0])][1])
        arg = rf'--cache-dir "<job dir>\{weights["folder"]}"'
        self.assertIn(rf"C:\b\engines\google-0.21.0\py\python.exe {script.format('py')} --model {model} --backend=cpu --threads=default {arg} {long}", said[0])
        self.assertIn(rf"--backend=cpu --threads=default {arg} {chat} ", said[1])
        self.assertTrue(said[1].endswith('\\prompts\\short-chat.txt" --max-output 128'), said[1])
        self.assertIn(rf"C:\b\engines\google-0.21.0\py\python.exe {script.format('py')} --model {model} --backend=gpu {long}", said[2])
        self.assertIn(rf"C:\b\engines\google-0.21.0\pyreal\python.exe {script.format('pyreal')} --model {model} --backend=gpu {long}", said[3])
        self.assertEqual([launch.get("gpuPreference") for launch in plan.job["launches"]], [None, None, None, "GpuPreference=1;"])
        self.assertIn("PYTHONHOME", plan.job["launches"][3]["env"])
        self.assertEqual(plan.job["engines"], {})  # no zip of llama.cpp to unpack

    PWSH = os.environ.get("BENCH_PWSH") or shutil.which("pwsh")

    @unittest.skipUnless(PWSH, "needs PowerShell 7")
    def test_interrupted_job_removes_only_its_cpu_weights(self):
        plan = self.package_plan(self.CPU + " engine=package", self.CHAT, self.GPU, specs=[f"litert-lm:litert-community/Qwen3-0.6B={LITERT_FILE}:5"])
        ex.write_job(plan, self.tmp)
        entry, = plan.job["cpuWeights"]
        cache = self.tmp / entry["folder"]
        name = f"{entry['model']}_123_456.xnnpack_cache"
        cache.mkdir()
        (cache / ".bench-weights").write_text(entry["model"])
        (cache / name).write_bytes(b"old")
        (self.tmp / name).write_bytes(b"beside the model")
        model = self.tmp / entry["model"]
        model.write_bytes(b"model")
        # Keep the actual job's disk check, purge and finally block.
        job = (rwm.REPO / "windows/run_job.ps1").read_text()
        start = job.index("New-Item -ItemType Directory -Force $LogDir")
        script = self.tmp / "test.ps1"
        script.write_text(job[:start] + r"""
function Get-StopTime {}
function Wait-Busy {}
function Clear-Busy {}
function Say {}
function Get-HostFacts {}
function Initialize-EngineQos {}
function Read-CpuCounters {}
function Get-GpuPreference {}
function Get-StopReason {}
function Get-ModelShas {}
function Get-RunOrder { @{row=0;run=1} }
function Invoke-Run($Launch) {
    if ($Launch.args -contains '--backend=gpu') {
        Write-Utf8 (Join-Path $LogDir 'gpu.log') 'started'
        return
    }
    $entry = $job.cpuWeights[0]
    $path = Get-WeightPath $JobDir $entry
    $file = Join-Path $path ($entry.model + '_123_456.xnnpack_cache')
    if (Test-Path -LiteralPath $file) { throw 'old cache still there' }
    [IO.File]::WriteAllText($file, 'new')
    if ($BetweenRunsSeconds) {
        [IO.File]::WriteAllText((Join-Path $path 'other.xnnpack_cache'), 'other')
        throw 'stopped during run'
    }
}
""" + job[start:])
        args = [self.PWSH, "-NoProfile", "-File", str(script), "-JobDir", str(self.tmp),
                "-LogDir", str(self.tmp), "-EngineDir", str(self.tmp), "-ModelDir", str(self.tmp), "-PurgeEngineCaches"]
        def run(*options):
            subprocess.run([*args, *options], check=True, capture_output=True)
            return (self.tmp / "job.done").read_text().strip()
        fake_disk(self.tmp / "package_cache.ps1")
        with patch.dict(os.environ, TEST_FREE_BYTES="0"):
            self.assertEqual(run("-MinFreeDiskGiB", "0", "-BetweenRunsSeconds", "0"), "OK")
        self.assertEqual((self.tmp / "gpu.log").read_text(), "started")
        self.assertEqual(len(rwm.read_json(self.tmp / "left-out.json")["runs"]), 6)
        os.environ["TEST_FREE_BYTES"] = "5"
        self.assertFalse(cache.exists())
        self.assertEqual(run("-MinFreeDiskGiB", "0", "-BetweenRunsSeconds", "0"), "OK")
        self.assertFalse(cache.exists())
        self.assertEqual(run("-MinFreeDiskGiB", "0", "-BetweenRunsSeconds", "1"), "FAILED stopped during run")
        self.assertFalse((cache / name).exists())
        self.assertEqual((cache / "other.xnnpack_cache").read_text(), "other")
        self.assertEqual((self.tmp / name).read_bytes(), b"beside the model")
        # A forced stop bypasses finally. Run the weekly guard with only the process and host queries replaced.
        (cache / name).write_bytes(b"interrupted")
        week = (rwm.REPO / "windows/run_week.ps1").read_text()
        guard = self.tmp / "guard.ps1"
        guard.write_text(week[week.index("function Stop-Lists"):week.index("function Quote-Word")] + r"""
function Get-CimInstance {}
function Get-OtherMarks { 'busy' }
function Say { throw $args[0] }
$WeekDir = $PSScriptRoot
$week = @{parts = @(@{weightBytes = 5; invocation = 'list'})}
Stop-Lists
""")
        jobs = self.tmp / "jobs/list"
        jobs.mkdir(parents=True)
        ex.write_job(plan, jobs)
        cache.rename(jobs / cache.name)
        subprocess.run([*args[:3], str(guard)], check=True, capture_output=True)
        (jobs / cache.name).rename(cache)
        self.assertFalse((cache / name).exists())
        self.assertEqual((cache / "other.xnnpack_cache").read_text(), "other")
        if os.name != "nt":
            cache.rename(self.tmp / "elsewhere")
            cache.symlink_to(self.tmp / "elsewhere", target_is_directory=True)
            (cache / name).write_bytes(b"outside")
            self.assertIn("Refusing a link", run())
            self.assertEqual((cache / name).read_bytes(), b"outside")

    def test_release_wheels_keep_separate_weights_and_records(self):
        tag = "v9.0.0"
        other = dict(PACKAGE_PIN, label=tag, tag=tag, engine_version=tag, folder="google-9.0.0",
                     artifact="other.whl", sha256="d" * 64, library_sha256="e" * 64)
        pins = self.tmp / "pins.json"
        doc = json.loads(rwm.PINS_PATH.read_text())
        doc["litert-lm-package"][tag] = other
        pins.write_text(json.dumps(doc))
        for i, line in enumerate((self.CPU + " engine=package", self.CHAT)):
            row = line.replace("runs=3", "runs=4") + " passes=4"
            with patch.object(rwm, "PINS_PATH", pins):
                plan = self.package_plan(row, f"{row} beside={tag}", passes=5, native_passes=5)
            self.assertEqual(len({w["folder"] for w in plan.job["cpuWeights"]}), 2)
            self.assertEqual([x["tool"] for x in plan.job["launches"]], [PACKAGE_PIN["folder"], other["folder"],
                                                                        other["folder"], PACKAGE_PIN["folder"]] * 2)
            self.assertEqual(len(plan.job["models"]), 1)
            with patch.object(ex, "host_mismatch", return_value=[]) as check, patch.object(ex, "scp_up"):
                ex.check_package(plan)
                self.assertEqual(check.call_count, 2)
            complete = set()
            with patch.object(rwm, "write_records", functools.partial(rwm.write_records, complete=complete)):
                clean, total, found = self.package_records(plan, f"pair{i}", states=("built", "loaded", "loaded", "loaded"), stamp=rwm.WEEK_STAMP)
            self.assertEqual(complete, {name for row in plan.rows for k in range(1, 5) for _, name in row.run_logs(k)})
            self.assertEqual((clean, total), (6, 6), self.said)
            for side in plan.rows:
                records = found[side.stem]
                self.assertEqual(len(records), 3 if side.native else 12)
                self.assertEqual({r["engineVersion"] for r in records}, {side.beside or PACKAGE_PIN["label"]})
                self.assertEqual({r["conditions"]["engineCache"]["xnnpackWeightCache"] for r in records}, {"loaded"})
        with self.assertRaisesRegex(ValueError, "no litert-lm-package"):
            self.package_plan(self.CHAT + " beside=v9.9.9")

    def test_week_checks_the_wheel_and_reserves_each_tasks_weights(self):
        import windows_week as ww
        cells = self.cells(self.CPU + " engine=package\n" + self.CHAT)
        with patch.object(ww.dj, "LOG_DIR", self.tmp), patch.object(ww.dj, "log"):
            week = ww.Week({}, "fixture", {"identifier": "PC"}, None)
            now = datetime.datetime.now(datetime.timezone.utc)
            state = dict(id="one", litert_label=LITERT_LABEL, llama_tag="b13368",
                         runs=[dict(cells=str(cells), invocation="list", tag="cpu")])
            folder = week.compose(state, dict(root="bench", models="models", label="test"), now, now)
        doc = json.loads((folder / "week.json").read_text())
        engine, = doc["engines"]
        self.assertEqual(engine["files"], rwm.windows_package.files(PACKAGE_PIN))
        self.assertEqual(engine["scripts"], [rwm.windows_package.SCRIPT, "engine_settings.py", "litertlm_timing.py"])
        for script in engine["scripts"]:
            self.assertTrue((folder / script).is_file())
        self.assertEqual(engine["wheel"], dict(name=PACKAGE_PIN["artifact"], url=PACKAGE_PIN["url"],
                                               bytes=PACKAGE_PIN["size"], sha256=PACKAGE_PIN["sha256"]))
        self.assertEqual(doc["parts"][0]["weightBytes"], 2 * doc["models"][0]["bytes"])
        job = json.loads((folder / "jobs/list/job.json").read_text())
        self.assertEqual(len({w["folder"] for w in job["cpuWeights"]}), 2)
        self.assertIn("-MinFreeDiskGiB", doc["parts"][0]["options"])
        for name in ("cpu_weights.py", "package_cache.ps1"):
            self.assertTrue((folder / "jobs/list" / name).is_file())

    def test_only_final_chat_attempts_count(self):
        plan = self.package_plan(self.CHAT)
        self.package_records(plan, "chat", states=("built", "loaded", "loaded"), stamp=rwm.WEEK_STAMP)
        logs = self.campaign / "host-logs/inv"
        path = self.campaign / (plan.rows[0].stem + ".jsonl")
        path.unlink()
        MadeAgain().before(logs, "r00_run2", "10:15:15")
        earlier = logs / "disturbed/r00_run2-1.log"
        for log, speed in ((earlier, 160), (logs / "r00_run2.log", 60), (logs / "r00_run3.log", 80)):
            log.write_text(re.sub(r'("last_decode_tokens_per_second": )[\d.]+', rf'\g<1>{speed}', log.read_text()))
        rwm.write_records(plan, self.campaign, "inv", stamp=rwm.WEEK_STAMP)
        cell = TextRows.read_cell(self)
        self.assertEqual((cell["n"], cell["decode_tps"]), (2, 70))
        self.assertEqual(len(path.read_text().splitlines()), 8)
        self.assertTrue(earlier.is_file())

    def test_a_mark_does_not_hide_a_cache_build(self):
        for i, line in enumerate((self.CPU + " engine=package", self.CHAT)):
            plan = self.package_plan(line)
            complete = set()
            with patch.object(rwm, "write_records", functools.partial(rwm.write_records, complete=complete)):
                clean, total, found = self.package_records(plan, f"marked{i}", states=("built", "loaded", "loaded"),
                                                           stamp=rwm.WEEK_STAMP, head={"threads": 6})
            self.assertEqual((clean, total), (0, 2))
            self.assertEqual(complete, {"r00_run1", "r00_run2", "r00_run3"})
            self.assertTrue(all("threads-not-the-default" in r["conditions"]["protocolFlags"] for r in found[plan.rows[0].stem]))

    def test_cache_writes_and_missing_loads_in_either_task(self):
        for row, passes in ((self.CPU + " engine=package", 1), (self.CHAT, 4)):
            plan = self.package_plan(row)
            for n, states in enumerate((("built", "rewrite", "loaded"), ("loaded", "message", "unread"),
                                        ("missing", "unread", "loaded"))):
                clean, total, found = self.package_records(plan, f"cache-{passes}-{n}", states=states)
                self.assertEqual((clean, total), (3 - n, 3), self.said)
                records, = found.values()
                self.assertEqual(len(records), 3 * passes)
                for i, record in enumerate(records):
                    state = states[i // passes]
                    want = "absent" if state in ("missing", "unread") else "loaded" if state == "loaded" else "built"
                    c, m = record["conditions"], record["metrics"]
                    self.assertEqual(c["engineSettings"]["cache_dir"], "directory")
                    self.assertEqual(c["engineCache"], dict(xnnpackWeightCache=want, gpuCache="absent"))
                    self.assertFalse({"weightCache", "weightCacheBuilt"} & c.keys())
                    self.assertNotIn("weight-cache-kept", m["harnessStamp"])
                    self.assertEqual((c["launchFirstEver"], m["firstEver"]), (want == "built",) * 2)
                    self.assertEqual("cpu-weight-cache-not-loaded" in c.get("protocolFlags", []), want == "absent")
                with patch.object(build_summary, "ROOT", str(self.tmp)):
                    path, _ = build_summary.build_device([str(self.campaign)], str(self.tmp / "summary"))
                with open(path, newline="", encoding="utf-8") as fh:
                    rows = list(csv.DictReader(fh))
                self.assertEqual(render_leaderboard.cell_row(rows)["warm_n"], 1)

    def test_only_a_load_of_the_same_nonempty_file_before_the_first_pass_counts(self):
        path = r"C:\weights\model.xnnpack_cache"
        said = f"XNNPack weight cache loaded from '{path}'"
        state = rwm.windows_package.cache_state
        for files in ({}, {path: [0, 1, 2, 3]}, {path: [1]}, {"other": [1, 2, 3, 4]}):
            self.assertEqual(state(dict(weightsBefore=json.dumps(files), weightsAfter=json.dumps(files)), said), "absent")
        files = json.dumps({path: [1, 2, 3, 4]})
        meta = dict(weightsBefore=files, weightsAfter=files)
        for log in ("", "LITERTLM_RUN {}\n" + said, said.replace("model.", "other.")):
            self.assertEqual(state(meta, log), "absent")
        self.assertEqual(state(dict(weightsBefore=files), said), "absent")
        self.assertEqual(state(meta, said.lower()), "loaded")

    def test_complete_rows_keep_the_adapter_preference(self):
        plan = self.package_plan(self.GPU, self.INTEL)
        row = plan.rows[1]
        _, _, before = self.package_records(plan, "all")
        _, _, after = self.package_records(dataclasses.replace(plan, rows=[row]), "complete")
        settings = before[row.stem][0]["conditions"]["engineSettings"]
        self.assertEqual(settings["GpuPreference"], "GpuPreference=1;")
        self.assertEqual(after[row.stem][0]["conditions"]["engineSettings"], settings)

    def test_the_package_beside_our_own_build(self):
        clean, total, found = self.package_records(self.package_plan(self.CPU, self.CPU + " engine=package"), "both")
        self.assertEqual((clean, total), (3, 6), self.said)  # the saved log of our build has five iterations, the plan asks for four
        clean, total, found = self.package_records(self.package_plan(self.CPU, self.CPU + " engine=package", native_passes=5), "both-5")
        self.assertEqual((clean, total), (6, 6), self.said)
        ours, theirs = found[f"litert-lm-cpu_litert-community_Qwen3-0.6B_{TASK}__warm"], found[f"litert-lm-cpu_litert-community_Qwen3-0.6B_{TASK}__warm__package"]
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in ours], [True, False, False])
        self.assertEqual([r["conditions"]["launchFirstEver"] for r in theirs], [False] * 3)  # all three loaded the file
        for rec in theirs:
            m, c = rec["metrics"], rec["conditions"]
            self.assertEqual((m["promptTokensPerSecond"], m["decodeTokensPerSecond"], m["firstTokenLatencyMS"]), (200.0, 60.0, 5120.0))
            self.assertEqual((m["promptTokenCount"], m["generatedTokenCount"], m["harnessStamp"]), (1024, 256, rwm.HARNESS_STAMP + "+package+passes-2-4"))
            self.assertEqual((rec["runtime"], rec["engineVersion"]), ("litert-lm-cpu", "v0.21.0"))
            self.assertEqual(rec["engineArtifact"], f"{PACKAGE_PIN['artifact']} sha256:{PACKAGE_PIN['sha256']} / litert-lm.dll sha256:{PACKAGE_PIN['library_sha256']}")
            self.assertEqual((c["threads"], c["cpuLibrary"], c["contextTokens"], c["contextRead"], c["engineCache"]["xnnpackWeightCache"]),
                             (4, "both 1921/2091 113/312", 2048, True, "loaded"))
            self.assertEqual([p["decodeTokensPerSecond"] for p in c["launchPasses"]], [30.0, 54.0, 66.0, 60.0, 78.0])
            self.assertEqual((c["regime"], c["nativeBenchmark"]["countsMatch"]), ("warm", True))
            self.assertNotIn("protocolFlags", c)
            self.assertEqual(rec["provenance"]["instrument"], "windows/litertlm_package_windows.py")
        self.assertNotEqual(ours[0]["engineArtifact"], theirs[0]["engineArtifact"])
        # the summary keeps the two programs apart by the same words
        shutil.rmtree(self.tmp / "raw" / "both")
        out = self.tmp / "summary"
        with patch.object(build_summary, "ROOT", str(self.tmp)), contextlib.redirect_stdout(io.StringIO()):
            build_summary.main(["--raw-dir", str(self.tmp / "raw"), "--out-dir", str(out)])
        with open(out / "device-runs.csv", newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        package = [r for r in rows if "litert_lm_api" in r["engine_artifact"]]
        self.assertEqual((len(rows), len(package)), (30, 15))
        self.assertEqual({(r["runtime"], r["engine_version"], r["engine_artifact"], r["cpu_library"], r["counted_pass"]) for r in package},
                         {("litert-lm-cpu", "v0.21.0", theirs[0]["engineArtifact"], "both 1921/2091 113/312", "5")})
        ours = [r for r in rows if r not in package]
        self.assertEqual({r["engine_artifact"].split(" ")[0] for r in ours}, {rwm.LITERT_EXE})
        # and so do the tables: the row shows the package, also when our build ran after it, and our build where the package has two launches
        later = [{**r, "campaign": "later", "timestamp": r["timestamp"].replace("2026-12-23", "2026-12-24")} for r in ours]
        two = [r for r in package if r["timestamp"] != max(p["timestamp"] for p in package)]
        for shown, want in ((rows, package), (package + later, package), (two + later, later), (ours, ours)):
            self.assertEqual({(r["timestamp"], r["engine_artifact"]) for r in render_leaderboard.latest_session(shown)[0]},
                             {(r["timestamp"], r["engine_artifact"]) for r in want})

    def test_four_passes_are_enough(self):
        clean, total, found = self.package_records(self.package_plan(self.CPU + " engine=package", self.CHAT, self.GPU, self.INTEL), "four")
        self.assertEqual((clean, total), (12, 12), self.said)
        for stem, (prompt, reply) in ((f"litert-lm-cpu_litert-community_Qwen3-0.6B_{TASK}__warm__package", PACKAGE_NUMBERS["cpu"]),
                                      (f"litert-lm-gpu_litert-community_Qwen3-0.6B_{TASK}__warm__package", PACKAGE_NUMBERS["gpu"]),
                                      (f"litert-lm-gpu-igpu_litert-community_Qwen3-0.6B_{TASK}__warm__package", PACKAGE_NUMBERS["gpu"])):
            for rec in found[stem]:
                self.assertEqual((rec["metrics"]["promptTokensPerSecond"], rec["metrics"]["decodeTokensPerSecond"]), (prompt, reply), stem)
                self.assertEqual(len(rec["conditions"]["launchPasses"]), 4)
                if "gpu" in stem:
                    self.assertEqual(rec["conditions"]["engineSettings"]["cache_dir"], ":nocache")
                    self.assertNotIn("engineCache", rec["conditions"])
        self.assertIn(NVIDIA, found[f"litert-lm-gpu_litert-community_Qwen3-0.6B_{TASK}__warm__package"][0]["conditions"]["gpuAdapter"])
        chat = found["litert-lm-cpu_litert-community_Qwen3-0.6B_short-chat__package"]
        self.assertEqual([(r["conditions"]["iterationIndex"], r["metrics"]["coldRun"], r["conditions"]["countedPass"]) for r in chat[:4]],
                         [(1, True, 4), (2, False, 4), (3, False, 4), (4, False, 4)])
        self.assertEqual({r["conditions"]["launchFirstEver"] for r in chat}, {False})
        self.assertEqual(chat[3]["metrics"]["decodeTokensPerSecond"], 60.0)
        self.assertTrue(chat[2]["outputSample"].startswith("Answer 3: "))
        self.assertTrue((self.campaign / chat[2]["provenance"]["decodedText"]).read_text(encoding="utf-8").startswith("Answer 3: "))
        self.assertEqual(chat[0]["metrics"]["harnessStamp"], rwm.HARNESS_STAMP + "+package+four-pass")
        four = rwm.plan_job([self.cells(SIX)], "c", self.pins, rwm.parse_model_specs(SPECS), llama_tag="b13368", native_passes=4)
        self.assertIn("--num_iterations=4", four.job["launches"][0]["args"])
        self.assertEqual({x["args"][x["args"].index("-r") + 1] for x in four.job["launches"] if "-r" in x["args"]}, {"4"})
        with self.assertRaisesRegex(ValueError, "4 passes or 5"):
            self.package_plan(self.CPU, native_passes=3)

    def test_what_does_not_count(self):
        other = {"name": PACKAGE_PIN["library"], "sha256": "0" * 64}
        for name, line, flag, console in (
                ("another CPU library than the file showed", self.CPU, "cpu-library-not-the-expected-one", {"ynnpack": False}),
                ("a thread count was passed", self.CPU, "threads-not-the-default", {"head": {"threads": 6}}),
                ("another library file", self.CPU, "engine-not-the-pinned-one", {"head": {"library": other}}),
                ("another context", self.CPU, "allocation-witness-mismatch", {"head": {"context": 4096}}),
                ("a pass is missing", self.CPU, "benchmark-iteration-count-3-expected-4", {"runs": lambda lines: lines[:3]}),
                ("the last line was cut", self.CPU, "benchmark-iteration-count-3-expected-4", {"runs": lambda lines: [*lines[:3], lines[3][:60]]}),
                ("another number of tokens", self.CPU, "decode-token-count-mismatch", {"runs": edited(2, last_decode_token_count=255)}),
                ("a speed that is no number", self.CPU, "iteration-3-incomplete-metrics", {"runs": edited(2, last_decode_tokens_per_second=float("nan"))}),
                ("no speed", self.CPU, "iteration-3-incomplete-metrics", {"runs": edited(2, last_decode_tokens_per_second=None)}),
                ("a pass stands twice", self.CPU, "passes-not-in-order", {"runs": edited(3, **{"pass": 2})}),
                ("the log of another model", self.CPU, "package-line-names-another-model", {"head": {"model": "another.litertlm"}}),
                ("the log of another place", self.CPU, "package-line-names-another-backend", {"head": {"backend": "gpu"}}),
                ("another GPU", self.GPU, "backend-not-registered", {"adapter": "Intel(R) Graphics, backend=Direct3D 12, adapterType=Integrated GPU"}),
                ("no word on the GPU", self.GPU, "backend-not-registered", {"adapter": ""})):
            with self.subTest(name):
                row = line if "engine=" in line else line + " engine=package"
                clean, total, found = self.package_records(self.package_plan(row), name.replace(" ", "-"), **console)
                recs, = found.values()
                self.assertEqual((clean, total, len(recs)), (0, 3, 3))
                for rec in recs:
                    if flag == "engine-not-the-pinned-one":
                        self.assertRegex(rec["engineVersion"], r"^unknown \([^\d]*\)$")  # no release number that a reader could take for one
                    else:
                        self.assertEqual(rec["engineVersion"], "v0.21.0")
                    self.assertIn(flag, rec["conditions"]["protocolFlags"])
                    self.assertNotIn("decodeTokensPerSecond", rec["metrics"])
        unknown = self.CPU.replace(LITERT_FILE, "another.litertlm") + " engine=package"
        clean, total, found = self.package_records(self.package_plan(unknown, specs=["litert-lm:litert-community/Qwen3-0.6B=another.litertlm:10"]), "unknown")
        self.assertEqual((clean, next(iter(found.values()))[0]["conditions"]["protocolFlags"]), (0, ["cpu-library-not-known-for-file"]))

    def test_a_short_chat_without_a_speed_still_becomes_records(self):
        for value in (None, float("nan")):
            clean, total, found = self.package_records(self.package_plan(self.CHAT), f"chat-{value}", runs=edited(2, last_decode_tokens_per_second=value))
            recs, = found.values()
            self.assertEqual((clean, total, len(recs)), (0, 3, 12))
            self.assertNotIn("decodeTokensPerSecond", recs[2]["metrics"])
            for rec in recs:
                self.assertIn("iteration-3-incomplete-metrics", rec["conditions"]["protocolFlags"])

    def test_another_release_of_the_package_is_not_this_row(self):
        with self.assertRaisesRegex(RuntimeError, "engine folder is google-0.20.2, the row's is google-0.21.0"):
            self.package_records(self.package_plan(self.CPU + " engine=package"), "older", older="google-0.20.2")

    def test_rows_refused(self):
        llama = f"windows llama.cpp unsloth/Qwen3-0.6B-GGUF {TASK} runs=3 file={GGUF} engine=package"
        for line, words in ((llama, "engine=package is a"), (self.CPU.replace(" regime=warm", "") + " engine=package", "needs regime=warm"),
                            (self.CPU + " ynnpack=1 engine=package", "no ynnpack=")):
            with self.subTest(line), self.assertRaisesRegex(ValueError, words):
                rwm.load_rows([self.cells(line + "\n")])
        with self.assertRaisesRegex(ValueError, "want package"):
            validate_cells.parse_line(self.CPU + " engine=ours")
        ours, theirs = (validate_cells.cell_key(*validate_cells.parse_line(self.CPU + more)) for more in ("", " engine=package"))
        self.assertNotEqual(ours, theirs)


def fake_disk(path):
    """Only the script in the test folder reads the test's byte count."""
    code, n = re.subn(r"\(New-Object IO\.DriveInfo\(.*?\)\)\.AvailableFreeSpace", "[long]$env:TEST_FREE_BYTES", path.read_text())
    assert n
    path.write_text(code)


@unittest.skipUnless(PackageRows.PWSH, "needs PowerShell 7")
class WeightRoom(Case):
    def setUp(self):
        super().setUp()
        self.weights = [dict(folder=f"weights-{i:020x}", model=model, bytes=size)
                        for i, (model, size) in enumerate(zip("abc", (7, 11, 3)))]
        self.paths = [self.tmp / w["folder"] for w in self.weights]
        def launch(name, model=None):
            args = [] if model is None else ["--cache-dir", "{job}\\" + self.weights[model]["folder"]]
            return dict(id=name, args=args, tool="package" if model is not None else name, turn="pair", runs=2)
        self.job = dict(models=[], cpuWeights=self.weights[::-1], launches=[
            launch("a", 0), launch("gpu"), launch("b", 1), launch("other"), launch("c", 2), launch("more", 1)])
        cache = self.tmp / "package_cache.ps1"
        shutil.copy2(rwm.REPO / "windows/package_cache.ps1", cache)
        fake_disk(cache)
        source = (rwm.REPO / "windows/run_job.ps1").read_text()
        start = source.index("New-Item -ItemType Directory -Force $LogDir")
        script = self.tmp / "test.ps1"
        script.write_text(source[:start] + r"""
function Get-HostFacts {}
function Initialize-EngineQos {}
function Read-CpuCounters {}
function Get-GpuPreference {}
function Start-Sleep { Say "pause" }
function Invoke-Run($Launch, $Row, $Run) {
    if ($Launch.args -contains '--cache-dir' -and !(Test-Path (Join-Path $JobDir ($Launch.args[1].Split('\')[-1] + '/.bench-weights')))) {
        throw 'missing marker'
    }
    Say "ran $($Launch.id) $Run"
    Write-Json (Join-Path $LogDir "$($Launch.id)_run$Run.json") @{exitCode=0}
}
""" + source[start:])
        self.args = [PackageRows.PWSH, "-NoProfile", "-File", str(script), "-JobDir", str(self.tmp),
                     "-LogDir", str(self.tmp), "-EngineDir", str(self.tmp), "-ModelDir", str(self.tmp), "-MinFreeDiskGiB", "1"]

    def fire(self, room, resume=False):
        (self.tmp / "job.json").write_text(json.dumps(self.job))
        (self.tmp / "job.log").unlink(missing_ok=True)
        subprocess.run(self.args + ([] if resume else ["-PurgeEngineCaches"]), check=True,
                       env={**os.environ, "TEST_FREE_BYTES": str(2**30 + room)})
        self.log = (self.tmp / "job.log").read_text()
        self.left = {x["name"]: x["why"] for x in rwm.read_json(self.tmp / "left-out.json").get("runs", [])}
        return (self.tmp / "job.done").read_text().strip()

    def check_room(self, room, expected, resume=False):
        self.assertEqual(self.fire(room, resume), "OK", self.log)
        self.assertIn("runs", rwm.read_json(self.tmp / "left-out.json"))
        want = [(name, str(k)) for k in (1, 2) for name in expected.split()]
        self.assertEqual(re.findall(r"ran (\w+) (\d)", self.log), want)
        self.assertEqual(self.log.count("pause"), len(want))
        missing = {x["id"] for x in self.job["launches"]} - set(expected.split())
        self.assertEqual(set(self.left), {f"{name}_run{k}" for name in missing for k in (1, 2)})
        self.assertFalse(any(path.exists() for path in self.paths))

    def test_room(self):
        for room, expected in [(40, "a gpu b other c more"), (21, "a gpu b other c more"),
                               (20, "a gpu b other more"), (10, "a gpu other c"), (0, "gpu other")]:
            with self.subTest(room=room):
                self.check_room(room, expected)
                if room == 10:
                    why = self.left["more_run2"]
                    self.assertEqual(self.log.count(why), 1)
                    self.assertEqual(set(self.left.values()), {why})
                    for word in ("b", "11 bytes", "1073741834 bytes free", "1073741824 stay"):
                        self.assertIn(word, why)

    def test_caches_of_another_model_stay_in_place(self):
        self.job["launches"][1].update(tool="litert", args=["{model:m.litertlm}"])
        other = self.tmp / "m.litertlm_backup.litertlm_1_2.xnnpack_cache"
        other.write_bytes(b"other model")
        self.assertEqual(self.fire(21), "OK")
        self.assertEqual(other.read_bytes(), b"other model")

    def test_caches_of_earlier_jobs_make_room_first(self):
        # The disk reads fuller by what lies beside the models, so the room depends on who is first.
        cache = self.tmp / "package_cache.ps1"
        beside = "(Get-ChildItem -LiteralPath $ModelDir -Filter 'm.litertlm*' -File | Measure-Object -Property Length -Sum).Sum"
        code = cache.read_text()
        self.assertEqual(code.count("[long]$env:TEST_FREE_BYTES"), 1)
        cache.write_text(code.replace("[long]$env:TEST_FREE_BYTES", f"([long]$env:TEST_FREE_BYTES - {beside})"))
        self.job["launches"][1].update(tool="litert", args=["{model:m.litertlm}"])
        old = [self.tmp / f"m.litertlm_1_2{end}" for end in (".xnnpack_cache", "_mldrift_weight_cache.bin")]
        for resume in (True, False):
            with self.subTest(resume=resume):
                for path in old:
                    path.write_bytes(b"x" * 10)
                self.assertEqual(self.fire(41 if resume else 21, resume), "OK", self.log)
                self.assertEqual(self.left, {})
                self.assertEqual([path.exists() for path in old], [resume] * 2)

    def test_resume(self):
        self.assertEqual(self.fire(0), "OK")
        self.check_room(21, "a gpu b other c more", resume=True)

    def test_resume_after_one_shared_row_ran(self):
        (self.tmp / "more_run2.json").write_text("{}")
        self.check_room(21, "a gpu other c", resume=True)
        self.assertIn("earlier run", self.left["b_run1"])

    def test_stop_between_the_folder_and_its_marker(self):
        cache = self.tmp / "package_cache.ps1"
        source = cache.read_text()
        mkdir = "$null = [IO.Directory]::CreateDirectory($path)"
        self.assertIn(mkdir, source)
        cache.write_text(source.replace(mkdir, mkdir + "\n        exit 0"))
        (self.tmp / "job.json").write_text(json.dumps(self.job))
        probe = self.tmp / "stop.ps1"
        probe.write_text(r"""
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'package_cache.ps1')
$job = Get-Content (Join-Path $PSScriptRoot 'job.json') -Raw | ConvertFrom-Json
Initialize-PackageWeights $PSScriptRoot $job 0 -Free 21
""")
        subprocess.run([PackageRows.PWSH, "-NoProfile", "-File", str(probe)], check=True)
        self.assertTrue(self.paths[0].is_dir())
        cache.write_text(source)
        self.check_room(21, "a gpu b other c more", resume=True)
        self.assertFalse(list(self.tmp.glob("weights-*")))

    def test_resume_keeps_existing_folder(self):
        self.paths[1].mkdir()
        (self.paths[1] / ".bench-weights").write_text("b")
        self.check_room(3, "gpu b other c more", resume=True)

    def test_alternating_qos_keeps_the_rows_of_the_list(self):
        script = self.tmp / "test.ps1"
        script.write_text(script.read_text().replace('Say "ran', 'Say "row $Row"\n    Say "ran'))
        self.args.extend(["-EngineQos", "alt"])
        self.assertEqual(self.fire(0), "OK")
        self.assertEqual(re.findall(r"row (\d+)", self.log), ["1", "3"] * 2)

    def test_only_cpu(self):
        self.job["launches"] = [x for x in self.job["launches"] if x["args"]]
        self.assertTrue(self.fire(0).startswith("FAILED"))
        self.assertEqual(len(self.left), 8)
        self.assertIn("11 bytes", self.left["b_run2"])

    def test_unsafe_folder(self):
        folder = self.paths[1]
        folder.mkdir()
        (folder / "other").touch()
        mark = folder / ".bench-weights"
        for marker, reason in [(None, "Unmarked"), ("a", "Wrong"), ("b", "already in use")]:
            with self.subTest(marker=marker):
                if marker:
                    mark.write_text(marker)
                self.assertIn(reason, self.fire(0, resume=marker != "b"))
                self.assertNotIn("ran ", self.log)
        if os.name != "nt":
            target = folder.rename(self.tmp / "target")
            folder.symlink_to(target, target_is_directory=True)
            self.assertIn("Refusing a link", self.fire(0, resume=True))
            self.assertNotIn("ran ", self.log)


if __name__ == "__main__":
    unittest.main()

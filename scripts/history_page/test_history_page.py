#!/usr/bin/env python3
"""./bench page and ./bench digest on made-up results folders. No device, no network, no browser.

    python3 scripts/history_page/test_history_page.py [-v]
"""
import contextlib
import csv
import datetime
import glob
import hashlib
import html
import importlib.machinery
import importlib.util
import io
import itertools
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
import unittest.mock
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
import asked  # noqa: E402
import digest  # noqa: E402
import first_screen  # noqa: E402
import front_files  # noqa: E402
import history  # noqa: E402
import names  # noqa: E402
import news  # noqa: E402
import page as page_module  # noqa: E402
import public_files  # noqa: E402
import records  # noqa: E402
import regression_watch  # noqa: E402
import render_leaderboard as judge  # noqa: E402
import same_way  # noqa: E402
import school_maths  # noqa: E402
import standings  # noqa: E402
from reasons import reason_text  # noqa: E402
import build_summary  # noqa: E402
from build_summary import DEVICE_FIELDS  # noqa: E402
from gsm8k_answer import extract  # noqa: E402
from test_widths import chat_widths  # noqa: E402

SET_LINE, judge.set_line = judge.set_line, lambda plat, where, metric, task="", device="": judge.APART
judge.fastest_forms.TABLE = "none"      # the records here are made up, and the repository's own table says nothing of them
IPHONE = {"modelIdentifier": "iPhone17,1", "systemName": "iOS", "systemVersion": "26.2", "ddp": {"deviceId": "iphone16pro"}}
HEAD, LONG = "native-benchmark-1024x256", "long-context-1024-gen256"
PHONE = {"modelIdentifier": "SM-S942U1", "systemName": "Android", "systemVersion": "16", "securityPatch": "2026-08-05", "ddp": {"deviceId": "m1q-36"}}
OWN = {"modelIdentifier": "SM-S942Q", "systemName": "Android", "systemVersion": "16", "securityPatch": "2026-08-05", "ddp": None}      # a phone of the bench: of no lab, its processor not slowed down
# two files whose bits models/file-bits.json knows, 4 in every group, and one whose bits neither it nor its name tells
FILES = {"litert-lm": ("litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "int4"),
         "llama.cpp": ("ggml-org/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_0.gguf", "Q4_0"),
         "mlx-swift": ("mlx-community/Qwen3-0.6B-4bit", "", "4bit"),
         "executorch": ("fixture/Qwen3-0.6B-ExecuTorch", "Qwen3-0.6B.pte", "int4"),
         "onnxruntime": ("onnx-community/Qwen3-0.6B-ONNX", "cpu-int4-kld-block-128", "int4 + int8 mixed")}


class Results:
    """A results folder under construction."""

    def __init__(self, base):
        self.path, self.count = os.path.join(base, "results"), 0
        os.makedirs(os.path.join(self.path, "raw"))

    def session(self, day, rows, run=None, runs=3, tag="week", at="09:00", phone=PHONE, job=False, rounds=False, again=(), **extra):
        """One sitting: rows = [(arm, version, decode, prompt speed, options)], measured in turns, `runs` times each, every second
        round backwards. The option each = the (decode, prompt speed) of every single run instead, and the clocks at its start. job: the
        records of a device-lab job, whose first launch of each row builds the file cache. rounds: those of the bench's own phones; again:
        the rounds in which the last row's launch builds the cache, at half the speed, and the row is started once more."""
        name = f"{day}-cloud-{tag}-" + ("this-mac-r2-mac" if extra.get("device") == "this-mac" else "m1q-36-android")
        folder = os.path.join(self.path, "raw", name, "app-path-android")
        os.makedirs(folder)
        start = datetime.datetime.fromisoformat(f"{day}T{at}:00")
        minute = 0
        for turn in range(runs):
            for arm, version, decode, prompt, *more in rows[::-1] if turn % 2 else rows:
                options, minute = more[0] if more else {}, minute + 2
                when = (start + datetime.timedelta(minutes=minute)).isoformat() + "Z"
                near = 1 + (turn - (runs - 1) / 2) * options.get("spread", 0.01)
                speeds, clocks = (decode * near, prompt * near), {}
                if "each" in options:
                    speeds, clocks = options["each"][turn][:2], {"cpuMaxFreqMHz": c for c in options["each"][turn][2:]}
                record = self.record(arm, version, *speeds, when, **clocks, **{k: v for k, v in options.items() if k not in ("spread", "each")})
                record["device"].update(phone)
                if phone.get("ddp"):      # one session is one job of the lab here, on one phone
                    record["conditions"].setdefault("ddp", {"jobId": f"job of {name}"})
                if job:
                    record["conditions"]["ddp"] = {"sessionId": name, "jobId": "job-1", "runIndex": turn + 1}
                    record["metrics"]["firstEver"] = turn == 0
                if rounds:
                    record["conditions"].update(roundPlace={"round": turn + 1, "place": 1, "of": len(rows)}, launchID=f"launch-{minute}")
                if turn + 1 in again and (arm, version) == rows[-1][:2]:
                    first = json.loads(json.dumps(record))
                    first["conditions"]["launchID"] += "-first"
                    first.update(id=record["id"] + "-first", timestamp=(start + datetime.timedelta(minutes=minute - 1)).isoformat() + "Z")
                    first["metrics"].update(firstEver=True, decodeTokensPerSecond=speeds[0] / 2, promptTokensPerSecond=speeds[1] / 2)
                    with open(os.path.join(folder, f"r{minute:03d}_{arm}_run{turn + 1}_first.json"), "w") as fh:
                        json.dump(first, fh)
                with open(os.path.join(folder, f"r{minute:03d}_{arm}_run{turn + 1}.json"), "w") as fh:
                    json.dump(record, fh)
        if run is not None:
            with open(os.path.join(self.path, "raw", name, "SESSION.json"), "w") as fh:
                json.dump({"schema": "cloud-week-session.v1", "run": run, "device": "m1q-36", "device_name": "Galaxy S26", "platform": "android",
                           "device_identifier": "SM-S942U1 (DDP m1q-36)", "started": f"{day}T{at}:00Z", "state": "complete",
                           "rows_without_number": [], **extra}, fh)
        return name

    def summary(self):
        """results/summary/device-runs.csv of these records, as a checkout holds it."""
        folder = os.path.join(self.path, "summary")
        os.makedirs(folder)
        build_summary.build_device(raw_dirs=[os.path.join(self.path, "raw")], out_dir=folder)
        with open(os.path.join(folder, "device-runs.csv"), newline="") as fh:
            rows = list(csv.DictReader(fh))
        with open(os.path.join(folder, "device-runs.csv"), "w", newline="") as fh:
            table = csv.DictWriter(fh, list(rows[0]))
            table.writeheader()
            for row in rows:
                table.writerow(dict(row, source="results/raw/" + row["source"].split("results/raw/")[-1]))

    def record(self, arm, version, decode, prompt, at, task=HEAD, memory=900.0, sha=None, start_mhz=3600.0, model="", bits="", build="", source=None, gpu=None,
               first_step=None, way="", stamp="fixture+llama-bench-d", **conditions):
        self.count += 1
        cold = conditions.pop("cold", False)
        repo, name, label = FILES[next(k for k in FILES if arm.startswith(k))]
        if model:   # a made-up one, its bits in the file's name
            repo, name = (f"litert-community/{model}", f"{model}_{bits or 'int4'}.litertlm") if arm.startswith("litert") else \
                (f"ggml-org/{model}-GGUF", f"{model}-{bits or 'Q4_0'}.gguf")
        repo, name = source or (repo, name)
        if bits:
            label = bits
        forced = re.fullmatch(r"native-benchmark-(\d+)x(\d+)", task)
        asked, given = map(int, forced.groups()) if forced else (19, 100) if task == "short-chat" else (7000 if "-8192-" in task else 1010, 256)
        counter, *parts = gpu or ("",)      # (counter, MB the GPU held at its peak, MB outside the resident memory or None, MB it held most of the time)
        held = {k: v for k, v in zip(("memoryPeakGpuMB", "memoryGpuNotInResidentMB"), parts) if v is not None}
        conditions = {**conditions, **({"gpuMemory": {"counter": counter, "steadyMB": parts[2]}} if gpu else {})}
        if arm.startswith("litert-lm-gpu"):       # what the engine's log says of the phone's GPU, as every record of today holds it
            conditions = {"gpuAccelerator": "prebuilt-dynamic", "gpuPrograms": {"state": "cache"}, **conditions}
        clock = {"policy0": {"start": start_mhz, "min": start_mhz, "hw": 3600.0, "cpus": "0-5"}}
        named = {"modelRevision": "0" * 40} if sha is None else {}      # a record names its file, by the sha256 or by a commit; "" = by nothing
        return {"schemaVersion": 1, "id": f"r{self.count}", **named, "runtime": arm, "engineVersion": version, "engineArtifact": f"sha-{version}{build}",
                "model": {"id": repo, "quantization": label, "file": name, **({"sha256": sha} if sha else {})},
                "task": task, "timestamp": at, "device": {**PHONE, "serialSha256": "0" * 64},
                "conditions": {"contextTokens": 2048, "cpuMaxFreqMHz": clock, "engineCommand": f"./{arm} --fixture" + " -t 4" * arm.startswith(("llama.cpp", "executorch")), "protocolFlags": [], **conditions},
                "metrics": {"decodeTokensPerSecond": decode, "promptTokensPerSecond": prompt, "firstTokenLatencyMS": asked / prompt * 1000,
                            "promptTokenCount": asked, "generatedTokenCount": given, "coldRun": cold, "harnessStamp": stamp + way,
                            "memoryMedianResidentMB": memory, "memoryPeakResidentMB": memory, **held,
                            **({"firstStepMS": first_step} if first_step else {})}}

    def weeks(self, versions, **changes):
        """One sitting a week, the same rows each time: versions = LiteRT-LM's version of every week."""
        first = datetime.date(2026, 10, 1)
        for n, version in enumerate(versions):
            wobble = 1 + 0.01 * ((n % 3) - 1)          # one version alone moves by up to 2 %
            decode, prompt = (v * wobble for v in changes.get(version, (100.0, 1000.0)))
            self.session(str(first + datetime.timedelta(days=7 * n)), [("litert-lm-gpu", version, decode, prompt)], run=f"{n + 1:04d}")


# The two lists change as more model cards are read.
CARD_LANGUAGES = {"minicpm5-2b": "no", "k2-horizon-7b": "no", "gemma-4-e2b-it": "no list", "lfm3-1.7b": "yes", "gemma-4-12b-it": "no list"}
HELPER_WORDS = {("gemma-4-e2b-it", "litert-lm"): ("published", "2026-12-28"),
                ("gemma-4-e2b-it", "mlx-swift"): ("other tool only", "2026-12-28"),
                ("gemma-4-e2b-it", "mlx-vlm"): ("published", "2026-12-28"),
                ("qwen3-0.6b", "litert-lm"): ("none found", "2026-12-28")}


def helper_example(base, *, mode="on", report=None, missing=False, task="short-chat-code-gen256", pair=True):
    """A Mac pair, plus the same model in a main table and another program on the same question. pair=False leaves the half with the helper out."""
    results = Results(base)
    gemma = ("litert-community/gemma-4-E2B-it-litert-lm", "gemma-4-E2B-it.litertlm")
    mlx = ("mlx-community/gemma-4-e2b-it-4bit", "")
    mac = {"modelIdentifier": "FixtureMac1,1", "systemName": "macOS", "systemVersion": "27.0", "ddp": None}
    if report is None:
        report = {"guessedTokens": 8, "acceptedTokens": 4, "tokensPerRound": 2.5}
    common = {"firstTokenClock": "call to first text", "spread": 0}
    results.session("2026-12-29", [
        ("litert-lm", "v0.21.0", 51.0, 1000.0, {"source": gemma, "task": "short-chat", **common}),
        ("mlx-swift", "3.33.0", 60.0, 1000.0, {"source": mlx, "task": "short-chat", **common}),
        ("litert-lm-drafter-off", "v0.21.0", 51.0, 1000.0, {"source": gemma, "task": task, "speculativeDecoding": False, **common}),
        *([(f"litert-lm-drafter-{mode}", "v0.21.0", 80.0, 1000.0,
            {"source": gemma, "task": task, "speculativeDecoding": True, "drafter": report, **common})] if pair else []),
        ("mlx-swift", "3.33.0", 60.0, 1000.0, {"source": mlx, "task": task, **common}),
        ("litert-lm", "v0.21.0", 45.0, 1000.0, {"task": task, **common}),
    ], runs=1, phone=mac, device="this-mac")
    for path in Path(results.path, "raw").glob("*/*/*.json"):
        record = json.loads(path.read_text())
        with_helper = f"-drafter-{mode}" in record["runtime"]
        m = record["metrics"]
        m.update(firstTokenLatencyMS=205 if with_helper else 160, memoryMedianMB=975,
                 memoryPeakDuringDecodeMB=1480 if with_helper else 1240, memoryPeakResidentMB=1100)
        if with_helper and missing:
            del m["firstTokenLatencyMS"], m["memoryPeakDuringDecodeMB"], m["memoryPeakResidentMB"]
        path.write_text(json.dumps(record))
    return records.read(results.path)


class HelperTableTest(unittest.TestCase):
    def setUp(self):
        words = unittest.mock.patch.object(judge.drafters, "load_words", lambda: HELPER_WORDS)
        words.start()
        self.addCleanup(words.stop)

    def data(self, **options):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return news.compute(helper_example(tmp.name, **options))

    def page(self, data):
        raw = judge._raw_file.__wrapped__
        with unittest.mock.patch.object(judge, "_raw_file", raw):
            return page_module.render(data)

    def test_device_and_question_stand_above_each_helper_table(self):
        data = self.data()
        shown = self.page(data)
        heading = "FixtureMac1,1, GPU: a Python module for lending books (up to 256 tokens)"
        self.assertIn(f"<summary>{heading} (2 models)</summary><p><b>With and without a helper model.", shown)
        data["tables"].clear()   # the helper table is now the first one, without a main table to name the test
        shown = self.page(data)
        self.assertIn('<h3 id="fixturemac1-1-gpu-short-chat-code-gen256">FixtureMac1,1, GPU '
                      '<small>a Python module for lending books (up to 256 tokens)</small></h3><p><b>With and without a helper model.', shown)

    def test_helper_columns_and_count(self):
        table = self.page(self.data()).split(page_module.HELPER, 1)[1].split("</table>", 1)[0]
        self.assertEqual(re.findall(r'<th(?: class="left")?>(.*?)</th>', table),
                         ["model", "program", "without tok/s", "with tok/s", "with ÷ without", "guesses accepted", "tokens a round",
                          "tokens written (without / with)", "same text", "first token (ms) (without / with)",
                          "peak memory (MiB) (without / with)", "day"])
        self.assertEqual([row.count("<td") for row in table.split("<tbody>")[1].split("<tr>")[1:]], [11, 11, 11])
        self.assertIn('<th class="left">program</th>', table)
        self.assertEqual(table.count('<td class="left">'), 3)

    @unittest.mock.patch.object(judge.drafters, "load_languages", lambda: CARD_LANGUAGES)
    def test_only_the_japanese_table_names_the_cards(self):
        note = "<p>The model card for Gemma 4 E2B does not name the languages it writes.</p>"
        self.assertNotIn(note, self.page(self.data()))
        shown = self.page(self.data(task=judge.JAPANESE_TASK))
        self.assertEqual(shown.count("<p>The model card"), 1)
        self.assertIn(note, shown.split(page_module.HELPER, 1)[1].split("</table>", 1)[1])

    def test_litert_mode_stands_beside_the_speed(self):
        for mode, words in (("on", "with a helper model, set to on"), ("adaptive", judge.ADAPTIVE_WORDS)):
            shown = self.page(self.data(mode=mode))
            self.assertEqual(shown.count(f"<td>80.0 <small>{words}</small></td>"), 1)

    def test_a_helper_inside_the_model_file_is_named(self):
        shown = self.page(self.data())
        self.assertIn('<td class="left">litert-lm<small>gemma-4-E2B-it.litertlm, helper inside</small></td>', shown)
        self.assertEqual(shown.count("helper inside"), 1)       # not beside the row whose file has none

    def test_helper_model_and_day_stay_whole(self):
        table = self.page(self.data()).split(page_module.HELPER, 1)[1].split("</table>", 1)[0]
        self.assertEqual(table.count('<th class="nb"><a href="#'), 3)
        self.assertEqual(table.count('<td class="nb">2026-12-29</td>'), 3)

    def test_empty_helper_speed_keeps_the_file_and_helper_under_the_program(self):
        shown = self.page(self.data(report={"guessedTokens": 0, "repo": "example/a&b"}))
        self.assertIn('<td class="left">litert-lm<small>gemma-4-E2B-it.litertlm + example/a&amp;b</small></td>', shown)

    def test_empty_helper_speed_has_the_reason_below_the_table(self):
        shown = self.page(self.data(report={"guessedTokens": 0}))
        self.assertIn("<td>51.0</td><td>—<sup>1</sup> <small>with a helper model, set to on</small></td>", shown)
        self.assertIn('</table></div><div class="notes"><ul><li><sup>1</sup> No helper model was at work (1 of 1\u00a0runs).</li>', shown)
        self.assertNotIn("helper inside", shown)

    def test_the_words_of_a_helper_that_ran_unasked(self):
        point = {"rows": [{"model_file": ""}], "status": "run-ended:drafter-ran-unasked (1 of 1 runs)", "decode_tps": None,
                 "a": {"run_ended_n": 1, "run_ended_flags": "drafter-ran-unasked"}}
        with unittest.mock.patch.object(standings.run_flags, "lost_question", return_value=False):
            self.assertEqual(standings.why_empty(point, "decode_tps"), "a helper model was at work (1 of 1 runs)")
            point["a"]["run_ended_flags"], point["status"] = "drafter-ran-unasked, timeout", "run-ended:drafter-ran-unasked, timeout (2 of 2 runs)"
            self.assertEqual(standings.why_empty(point, "decode_tps"), "the runs ended early (drafter-ran-unasked, timeout (2 of 2 runs))")

    def test_helper_columns_show_the_main_tables_clock_and_peak(self):
        shown = self.page(self.data())
        self.assertIn("<th>first token (ms) (without / with)</th><th>peak memory (MiB) (without / with)</th>", shown)
        main = shown.split("<b>With and without a helper model.</b>", 1)[0]
        self.assertIn(">160</a>", main)
        self.assertIn(">1,240</a>", main)
        self.assertIn("<td>160 / 205</td><td>1,240 / 1,480</td>", shown)

    def test_helper_columns_show_missing_readings(self):
        shown = self.page(self.data(missing=True))
        self.assertIn("<td>160 / — (first token not timed)</td><td>1,240 / —</td>", shown)

    def test_helper_that_never_guessed_says_none_used(self):
        for mode, report in (("adaptive", {"guessedTokens": 0, "acceptedTokens": 0}),
                             ("adaptive", {"passthroughReason": "no-draft"}),
                             ("on", {"guessedTokens": 0, "acceptedTokens": 0})):
            with self.subTest(mode=mode, report=report):
                self.assertIn("<td>none used</td>", self.page(self.data(mode=mode, report=report)))

    def test_a_page_without_a_pair_has_no_list_of_helpers(self):
        shown = self.page(self.data(pair=False))
        self.assertIn("Gemma 4 E2B", shown)
        self.assertNotIn("Which models have a helper model", shown)

    def test_helper_words_show_the_date_and_unchecked_program(self):
        shown = self.page(self.data())
        notes = shown.index("The words of the four questions were fixed on 2026-12-28")
        heading = shown.index("<details><summary>Which models have a helper model</summary>")
        self.assertLess(notes, heading)
        self.assertIn("<td>59.8</td><td>other tool only (2026-12-28)</td>", shown)
        self.assertIn("<td>45.0</td><td>none found (2026-12-28)</td>", shown)
        table = shown[heading:].split("</details>", 1)[0]
        self.assertIn('<th scope="row">Gemma 4 E2B</th><td>published (2026-12-28)</td>'
                      '<td>other tool only (2026-12-28)</td><td>published (2026-12-28)</td><td>not looked at yet</td>', table)
        self.assertEqual(table.count('<th scope="row">'), 1)


class NoticeTest(unittest.TestCase):
    """scripts/regression_watch.py finds the drops and has them measured again; what it says of them is what ./bench digest says."""
    PHONE = {"modelIdentifier": "SM-S942Q", "systemName": "Android", "systemVersion": "16"}

    def setUp(self):
        base = tempfile.TemporaryDirectory()
        self.addCleanup(base.cleanup)
        self.root, self.results = base.name, Results(base.name)
        repo, name, _ = FILES["litert-lm"]
        self.write("matrices/some.cells", "".join(f"android litert-lm {repo} {task} backend=gpu file={name}{size}\n"
                                                  for task, size in ((HEAD, " context-tokens=2048"), ("short-chat", ""))))
        self.write("ops/dashboard-v1/schedule.json", json.dumps({"devices": {"s26": {"platform": "android", "identifier": "SM-S942Q"}}}))
        with open(regression_watch.DEFINITIONS) as fh:
            named = dict(json.load(fh), devices=[["SM-S942Q", "android"]], cell_files=[["some.cells", HEAD, None], ["some.cells", "short-chat", None]], optional_cell_files=[])
        self.write("definitions.json", json.dumps(named))

    def write(self, name, text):
        os.makedirs(os.path.dirname(os.path.join(self.root, name)), exist_ok=True)
        with open(os.path.join(self.root, name), "w") as fh:
            fh.write(text)

    def night(self, day, version, decode=100.0, prompt=1000.0, **options):
        rows = [(version, decode, prompt), *options.pop("beside", ())]
        name = self.results.session(day, [("litert-lm-gpu", *row, options) for row in rows], tag="dashboard-v1-s26", phone=self.PHONE)
        folder = os.path.join(self.results.path, "raw", name, "app-path-android")
        for record in os.listdir(folder):       # a phone on the cable, not one of a device lab
            with open(os.path.join(folder, record)) as fh:
                held = json.load(fh)
            del held["device"]["ddp"]
            self.write(f"results/raw/{name}/app-path-android/{record}", json.dumps(held))
        self.write(f"results/raw/{name}/SESSION.json", json.dumps({"device_key": "s26", "cells": "matrices/some.cells", "started": f"{day}T09:00:00Z"}))
        return name

    def pair_night(self, day, retake, *rows, **options):
        """A session of a retake that ran the last of these versions beside the first one: its files carry the mark of a beside= row."""
        name = self.night(day, *rows[0], beside=rows[1:], **options)
        folder = os.path.join(self.results.path, "raw", name, "app-path-android")
        for record in os.listdir(folder):
            with open(os.path.join(folder, record)) as fh:
                held = json.load(fh)
            if held["engineVersion"] != rows[0][0]:
                stem = f"{held['runtime']}_{held['model']['id'].replace('/', '_')}_{held['task']}"
                os.rename(os.path.join(folder, record), os.path.join(folder, f"{stem}__beside{held['engineVersion']}_{record}"))
        self.write(f"results/raw/{name}/SESSION.json", json.dumps({"device_key": "s26", "phase": "payload", "started": f"{day}T09:00:00Z", "retake": {"ids": [retake]}}))
        return name

    def notice(self, name, *more):
        """What the watch prints for the runs in `name`: (its lines about their drops, its notes), and what it wrote in its JSON."""
        rows = records.read(self.results.path).rows
        with io.StringIO(newline="") as fh:
            table = csv.DictWriter(fh, fieldnames=DEVICE_FIELDS, extrasaction="ignore")
            table.writeheader()
            table.writerows(dict(r, source=os.path.relpath(r["source"], self.root)) for r in rows)
            self.write("results/summary/device-runs.csv", fh.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = regression_watch.main(["--root", self.root, "--definitions", os.path.join(self.root, "definitions.json"), "--respond", name, "--state-dir",
                                          os.path.join(self.root, "state"), "--json", os.path.join(self.root, "out.json"), *more])
        self.assertEqual(code, 0)
        lines = [line.strip() for line in out.getvalue().splitlines()]
        with open(os.path.join(self.root, "out.json")) as fh:
            return [line for line in lines if f"| {name} |" in line], [line for line in lines if line.startswith("respond: ")], json.load(fh)

    def digest_of(self, name):
        """[(metric, direction)] of the changes that ./bench digest names for the runs in `name`, and the metrics that it leaves open."""
        with contextlib.redirect_stdout(io.StringIO()):
            history.main(["digest", "--results", self.results.path, "--subject", "LiteRT-LM", "--run", name])
        with open(os.path.join(self.results.path, "page", "changes.json")) as fh:
            found = json.load(fh)
        return [(c["metric"], c["direction"]) for c in found["cells"]], [c["metric"] for c in found["open"]]

    def before(self, **options):
        for day in range(1, 8):
            self.night(f"2026-10-{day:02d}", "v1.4.0", 100.0 + day % 2, 1000.0 + 10 * (day % 2), **options)

    def test_the_notice_says_what_the_digest_says(self):
        wide = {"each": [(85, 1000), (90, 1000), (102, 1000)]}
        once = "not decided yet: changed between two measurements, not confirmed: 2026-10-07 and 2026-10-08"
        for name, options, words, said in (
            ("a fall", {"decode": 80.0}, once, ([], ["decode_tps"])),
            ("more memory", {"memory": 1200.0}, once, ([], ["mem_peak_mb"])),
            ("runs that overlap", wide, "not decided yet: the runs of the two versions overlap", ([], ["decode_tps"])),
            ("a short question", {"task": "short-chat", "cold": True, "prompt": 600.0}, "not compared: too few prompt tokens for a speed", ([], [])),
            ("the same version built again", {"version": "v1.4.0", "build": "b", "decode": 80.0}, "no verdict: ./bench digest does not compare these two", ([], [])),
            ("memory of the same version built again", {"version": "v1.4.0", "build": "b", "memory": 1200.0}, "no verdict: ./bench digest does not compare these two", ([], [])),
        ):
            with self.subTest(name):
                self.setUp()
                self.before(**{k: v for k, v in options.items() if k in ("task", "cold")})
                last = self.night("2026-10-08", options.pop("version", "v1.5.0"), **options)
                lines, notes, out = self.notice(last)
                self.assertEqual([line.split("  ")[0] for line in lines], [re.split(": | than ", words)[0]], lines)
                self.assertTrue(lines[0].endswith(f"| {words}"), lines)
                self.assertEqual(out["meta"]["red"], 0)
                # A short prompt or another build of one version cannot decide a change of the runtime.
                if name == "a short question" or "built again" in name:
                    self.assertEqual((len(notes), out["respond"]["queued"]), (1, []))
                    self.assertIn("too few prompt tokens for a speed" if name == "a short question" else "another build or file of v1.4.0", notes[0])
                    self.assertIn("no retake", notes[0])
                else:
                    self.assertEqual((len(notes), len(out["respond"]["queued"])), (1, 1))
                    self.assertRegex(notes[0], re.escape(f" ({words}): measured again in the device's next session (retake "))
                self.assertNotIn(";", notes[0])
                self.assertNotRegex("".join(lines + notes), "regression|within-spread|unjudged|same-build")
                self.assertEqual(self.digest_of(last), said)
                self.assertEqual([word for _, word in said[0]], [lines[0].split("  ")[0]] * out["meta"]["worse"])

    def test_a_second_session_confirms_the_drop_in_the_notice_and_the_digest(self):
        self.before()
        self.night("2026-10-08", "v1.5.0", decode=80.0)
        self.night("2026-10-09", "v1.4.0")
        last = self.night("2026-10-10", "v1.5.0", decode=80.0)
        lines, notes, out = self.notice(last)
        self.assertEqual([line.split("  ")[0] for line in lines], ["lower"], lines)
        self.assertTrue(lines[0].endswith("| lower than with v1.4.0 | red on the page"), lines)
        self.assertEqual((len(notes), len(out["respond"]["queued"]), out["meta"]["worse"]), (1, 1, 1))
        self.assertIn(" (lower than with v1.4.0): measured again in the device's next session (retake ", notes[0])
        self.assertEqual(self.digest_of(last), ([("decode_tps", "lower")], []))

    def test_two_versions_with_two_model_files_are_measured_side_by_side(self):
        """The drop says nothing of the version, so both run on the new file in one session, and the digest's verdict on that is the answer."""
        self.write("android/engine-pins.json", json.dumps({"litert-lm": {"v1.4.0": {}, "v1.5.0": {}}}))
        for decode, words in ((78.0, "slower than with v1.4.0"), (99.5, "no change")):
            with self.subTest(words), unittest.mock.patch.object(news.changed, "place_limit", lambda *where: 5.0), unittest.mock.patch.object(news.changed, "known", lambda *where: True):
                if decode > 90:
                    self.setUp()
                    self.write("android/engine-pins.json", json.dumps({"litert-lm": {"v1.4.0": {}, "v1.5.0": {}}}))
                self.before(sha="a" * 64)
                last = self.night("2026-10-08", "v1.5.0", decode - 5, sha="b" * 64)
                lines, notes, out = self.notice(last)
                self.assertTrue(all(line.startswith("file  ") for line in lines))
                [queued] = out["respond"]["queued"]
                self.assertIn("(the model file is another one: aaaaaaaaaaaa -> bbbbbbbbbbbb): v1.4.0 runs beside v1.5.0 on this file in the device's next session", notes[0])
                self.assertTrue(queued["pair"]["row"].endswith(" engine-build=v1.4.0 beside=v1.4.0"))
                name = self.pair_night("2026-10-09", queued["id"], ("v1.5.0", decode, 1000.0), ("v1.4.0", 100.0, 1000.0), sha="b" * 64)
                lines, notes, out = self.notice(name)
                self.assertEqual((lines, out["respond"]["requests"], len(notes)), ([], [], 1))
                self.assertIn(f"v1.5.0 beside v1.4.0 on one file: decode {words} (./bench digest, measured side by side)", notes[0])
                self.assertEqual("--good v1.4.0 --bad v1.5.0 --metric decode --route adb:s26" in notes[0], decode < 90)
                self.assertEqual(self.digest_of(name), ([("decode_tps", "slower")] if decode < 90 else [], []))

    def test_an_older_version_that_cannot_open_the_new_file(self):
        """Its launches end with an error and leave records without a number: the session is whole, and the note says that no pair came of it."""
        self.write("android/engine-pins.json", json.dumps({"litert-lm": {"v1.4.0": {}, "v1.5.0": {}}}))
        self.before(sha="a" * 64)
        [queued] = self.notice(self.night("2026-10-08", "v1.5.0", 75.0, sha="b" * 64))[2]["respond"]["queued"]
        name = self.pair_night("2026-10-09", queued["id"], ("v1.5.0", 78.0, 1000.0), ("v1.4.0", 100.0, 1000.0), sha="b" * 64)
        folder = os.path.join(self.results.path, "raw", name, "app-path-android")
        for record in (r for r in os.listdir(folder) if "__beside" in r):
            with open(os.path.join(folder, record)) as fh:
                held = json.load(fh)
            held["conditions"] = dict(held.get("conditions") or {}, exitCode=1, protocolFlags=["engine-exit-1"])
            held["metrics"] = {}
            self.write(f"results/raw/{name}/app-path-android/{record}", json.dumps(held))
        lines, notes, out = self.notice(name)
        self.assertEqual((lines, out["respond"]["queued"], len(notes)), ([], [], 1))
        self.assertIn("no pair of v1.4.0 and v1.5.0 on one file came of it: v1.4.0 left no number in its session, started by hand: ./bench bisect", notes[0])

    def test_the_text_of_this_checkout_names_the_pair_and_the_command(self):
        """The line comes from the weekly job's own list, so it stands under the text of this checkout's results only, and not under that of one run."""
        self.before()
        name = self.night("2026-10-08", "v1.5.0")
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        row = "android litert-lm litert-community/Qwen3-0.6B short-chat backend=gpu file=a.litertlm"
        entry = {"id": "x", "device": "s26", "display": "Galaxy S26", "platform": "android", "model": "Qwen 3 0.6B", "backend": "GPU", "task": "short-chat", "engine": "v1.5.0",
                 "cells_file": "matrices/some.cells", "line": 1, "row": row, "pair": {"older": "v1.4.0", "row": f"{row} engine-build=v1.4.0 beside=v1.4.0"}, "status": "pending",
                 "created": now, "metrics": [{"metric": "decode_tps", "value": 75.0, "prev_value": 100.0}]}

        def last(*more, results=(), **now_so):
            self.write("logs/dashboard-job/retakes.json", json.dumps({"retakes": [dict(entry, **now_so), {"id": "y"}]}))
            with unittest.mock.patch("records.ROOT", self.root), unittest.mock.patch.dict(os.environ), contextlib.redirect_stdout(io.StringIO()):
                os.environ.pop("BENCH_ANDROID_BIN_DIR", None)
                history.main(["digest", *results, *more])
            with open(os.path.join(self.root, ".dashboard", "history", "digest.txt")) as fh:
                return fh.read().splitlines()[-1]
        os.makedirs(os.path.join(self.root, "android", "bin", "v1.4.0"))
        self.assertEqual(last(), "Qwen 3 0.6B on the Galaxy S26, GPU (short chat 20/128): LiteRT-LM v1.4.0 and v1.5.0 run side by side on one model file in its next "
                                 "session; reply speed fell by 25 % between them, and the model file was another one.")
        slower = {"status": "done", "judged_at": now, "judged": [{"metric": "decode_tps", "said": {"word": "slower", "words": "slower than with v1.4.0", "worse": True, "beside": True}}]}
        self.assertIn("LiteRT-LM v1.5.0 beside v1.4.0 on one model file: reply speed slower than with v1.4.0. Next: ./bench bisect matrices/some.cells:1 --good v1.4.0 "
                      "--bad v1.5.0 --metric decode --route adb:s26 (it looks for the change behind it: first it says its plan and the minutes", last(**slower))
        same = dict(slower, judged=[{"metric": "decode_tps", "said": {"word": "no change", "words": "no change", "worse": False, "beside": True}}])
        self.assertTrue(last(**same).endswith("LiteRT-LM v1.5.0 beside v1.4.0 on one model file: reply speed no change; the 25 % fall in reply speed between the "
                                              "two model files does not come from the version."), last(**same))
        self.assertNotIn("side by side on one model file", last("--run", name))
        self.write("logs/dashboard-job/retakes.json", "{")
        with unittest.mock.patch("records.ROOT", self.root):
            self.assertIn("is not known", history.side_by_side(self.root))

    def test_no_pair_for_a_number_that_nobody_judges(self):
        self.write("android/engine-pins.json", json.dumps({"litert-lm": {"v1.4.0": {}, "v1.5.0": {}}}))
        self.before(task="short-chat", cold=True, sha="a" * 64)
        _, notes, out = self.notice(self.night("2026-10-08", "v1.5.0", 100.0, 600.0, task="short-chat", cold=True, sha="b" * 64))
        self.assertEqual((out["respond"]["queued"], len(notes)), ([], 1))
        self.assertIn("(the model file is another one: aaaaaaaaaaaa -> bbbbbbbbbbbb): no retake (not compared: too few prompt tokens for a speed)", notes[0])

    def test_what_fell_is_measured_again_where_the_digest_cannot_be_asked(self):
        self.before()
        last = self.night("2026-10-08", "v1.5.0", 80.0)
        with unittest.mock.patch.object(news, "judged_lines", side_effect=KeyError("a field")):
            lines, notes, out = self.notice(last)
        self.assertEqual(([line.split("  ")[0] for line in lines], len(out["respond"]["queued"]), out["meta"]["digest_error"]), (["no verdict"], 1, "KeyError: 'a field'"))


def setUpModule():
    unittest.addModuleCleanup(unittest.mock.patch.stopall)
    unittest.mock.patch.object(judge.public_files, "not_public", return_value="").start()       # the made-up records name files that no table has


class HistoryPage(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.results = Results(scratch.name)
        self.place(5.0, True)
        # the made-up runs are judged by themselves, not by the first steps that the repository's own summary holds
        steps = unittest.mock.patch.object(judge, "_first_steps",
                                           lambda: judge.prompt_clock.FirstSteps([], judge.pass_state, judge.logical_model))
        steps.start()
        self.addCleanup(steps.stop)

    def place(self, limit, known):
        """What changed.py knows of the place, given here: its counts grow with every week."""
        for name, value in (("place_limit", limit), ("known", known)):
            patch = unittest.mock.patch.object(news.changed, name, lambda *where, value=value: value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_phone_that_takes_fewer_models_has_a_reason_for_each_one(self):
        """The lists of the day say which models these are. One with no reason of its own gets the number of models that the phone takes."""
        import track
        from cloud_week import settings

        models = track.model_list.load()
        phones = json.loads((track.ROOT / "android/ddp/devices.json").read_text())
        guide = (track.ROOT / "docs/cloud-week.md").read_text()
        reasons, weeks = dict(settings.NOT_MEASURED), {}
        for device in settings.DEFAULTS["devices"]:
            iphone = settings.kind_of(device) == "iphone"
            weeks["iPhone 16 Pro" if iphone else phones[device]["display"]] = device, iphone, track.jobs_of(models, "ios" if iphone else "android")
        takes = {phone: {job["label"] for job in jobs[:settings.models_of(settings.DEFAULTS, device)]} for phone, (device, _, jobs) in weeks.items()}
        labels = {name: label for (_, label), (name, _) in settings.NOT_MEASURED.items()}
        said = {(phone, name) for name, where in re.findall(r"leaves out ([^,]+?) on the ([^,.]+?) because", guide) for phone in where.split(" and ")}
        self.assertEqual(said, {(phone, name) for (phone, _), (name, _) in settings.NOT_MEASURED.items()}, "the guide and settings.py name the same reasons")
        for phone, (device, iphone, jobs) in weeks.items():
            count = settings.models_of(settings.DEFAULTS, device)
            for job in jobs[count:5 if iphone else settings.DEFAULTS["models"]["android"]]:
                model = next(m for m in models["models"] if m["id"] == job["model"])
                words = (phone, *settings.NOT_MEASURED[phone, job["label"]]) if (phone, job["label"]) in settings.NOT_MEASURED else (
                    "cloud iPhones" if iphone else phone, f"measures the first {count}")
                self.assertTrue(any(all(x in line for x in words) for line in track.standing(models, model, False)[0]), (words, job["label"]))
            for label in [label for named, label in settings.NOT_MEASURED if named == phone]:
                name, why = reasons.pop((phone, label))
                self.assertTrue(why.strip(), (phone, label))
                old = f"no longer true (cloud_week/settings.py, docs/cloud-week.md): {name}, {phone}: {why}"
                self.assertIn(label, {job["label"] for job in jobs} - takes[phone], old)
                if "on the Galaxy S26" in why:      # the page and the guide say which model this phone measures, and whether it is the only one
                    about = labels.get(why.partition("keeps room for ")[2].partition(" on the Galaxy S26")[0]) if "keeps room for" in why else label
                    there = [where for where, taken in takes.items() if about in taken]
                    self.assertEqual(there if "only" in why else there[:1], ["Galaxy S26"], old)
                self.assertTrue(any(all(x in line for x in (name, phone, why)) for line in guide.splitlines()))
                self.fresh()
                self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 40, 400)], run="0001",
                                     phone={**PHONE, "modelIdentifier": phone, "ddp": {"deviceId": device}},
                                     device=device, device_name=phone, device_identifier=f"{phone} (DDP {device})", list={"later": [label], "omitted": "Raise dollars_per_week."})
                page = self.page()
                self.assertIn(f"{name} was not measured this week because {why}.", page)
                self.assertEqual(page.count("Raise dollars_per_week."), 1)
        self.assertEqual(reasons, {}, "a reason for a phone that the default week does not have")

    def test_a_row_that_is_not_measured_again_keeps_its_numbers(self):
        """The reason stands under the table. The numbers, order and counts stay the same."""
        self.results.weeks(["v0.20.0", "v0.21.0"])
        plain, told, words = self.page(), self.digest()[0], "not measured on this phone since 7 October 2026"
        with unittest.mock.patch.object(judge, "not_again", return_value=words):
            page = self.page()
            self.assertIn(f"※ {words}: Qwen3-0.6B", page)
            def numbers(text):
                return re.findall(r'(<td[^>]*>)(?:<a [^>]+>)?([0-9.,]+|—)', text)
            self.assertTrue(numbers(plain))
            self.assertEqual((numbers(page), self.digest()[0]), (numbers(plain), told))

    def test_what_the_text_check_looks_for(self):
        for task in ("short-chat", LONG):
            self.assertIn("The text check looks for empty or broken replies, repetition and missing topic words.",
                          page_module.task_words(task)[1])

    def test_a_replacement_is_a_mark_with_words_only_below_the_table(self):
        self.results.weeks(["v0.20.0"] * 3 + ["v0.21.0"])
        words = judge.public_files.REPLACED
        with unittest.mock.patch.object(judge.public_files, "replaced", return_value=""):
            plain, told = self.page(), self.digest()[0]
        self.assertNotIn(words, plain)
        with unittest.mock.patch.object(judge.public_files, "replaced", return_value=words):
            page = self.page()
            self.assertIn("<li>※ an older file: ", page)
            self.assertIn(words[0].upper() + words[1:], page)       # the whole reason, at the end of the page
            self.assertNotIn(words, "".join(re.findall(r"<table.*?</table>", page, re.S)))
            self.assertEqual((self.ranked(page), self.digest()[0]), (self.ranked(plain), told))

    def test_a_row_of_one_day_waits_for_its_chart(self):
        self.results.weeks(["v0.21.0"])
        self.assertIn("A model without a chart has fewer than two comparable days of reply speeds.", self.page().replace("\xa0", " "))

    subject = ("--subject", "litert-lm")

    def test_weekly_edits_leave_old_sessions_alone(self):
        old = "mac mlx-swift fixture/old short-chat"
        new = "mac mlx-swift fixture/new short-chat"
        own = "mac mlx-swift fixture/own short-chat"
        folder = records.Folder(self.results.path)
        path = Path(folder.results, "week.cells")
        path.write_text(new)
        for name in ("before", "after"):
            folder.sessions[name] = dict(cells=str(path), platform="mac", cells_expected=1)
        previous = dict(sessions={"before": str(path)}, lists={str(path): ["", old]})
        with unittest.mock.patch.object(records, "_weekly_lists", return_value=previous):
            records._read_notes(folder, "before")
            records._read_notes(folder, "after")
            self.assertEqual(folder.planned["before"][0]["line"], old)
            self.assertEqual(folder.planned["before"][0]["number"], 2)
            self.assertEqual(folder.planned["after"][0]["line"], new)
            self.assertFalse(folder.copied)
            place = Path(folder.raw, "before")
            place.mkdir(parents=True)
            (place / "list.cells").write_text(own)
            records._read_notes(folder, "before")
            self.assertEqual(folder.planned["before"][0]["line"], own)
            self.assertEqual(folder.copied, {"before"})

    def fresh(self):
        """A new, empty results folder."""
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.results = Results(scratch.name)

    def same_bits(self, *files):
        """These files, (repository, name), have the bits of the LiteRT-LM file here."""
        by_sha, by_name = judge._known_bits()
        ours = by_name["litert-community/qwen3-0.6b", "qwen3-0.6b_dynamic_wi4b32_afp32.litertlm"]
        made = {**by_name, **{(repo.lower(), name.lower()): ours for repo, name in files}}
        patch = unittest.mock.patch.object(judge, "_known_bits", lambda: (by_sha, made))
        patch.start()
        self.addCleanup(patch.stop)

    def test_fixed_prompt_in_run_details(self):
        for text, words in ((False, "one token, repeated"), (True, "a text")):
            self.fresh()
            self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000, {"way": "+text-prompt" if text else ""}),
                                                ("llama.cpp-gpu", "b13368", 80, 900)], run="0001")
            front, details = self.page().split('<details class="runs"', 1)
            for prompt in (words, "random tokens"):
                sentence = f"The program read {prompt}."
                self.assertIn(sentence, details)
                self.assertNotIn(sentence, front)

    def test_two_prompts_of_one_set_of_runs_share_no_point(self):
        def runs(version, fill, text):
            return [("litert-lm-gpu", version, fill, 10 * fill, {}), ("litert-lm-gpu", version, text, 8 * text, {"way": "+text-prompt"})]
        rival = ("llama.cpp-gpu", "b13368", 80, 900)
        self.results.session("2026-12-02", [*runs("v0.21.0", 100, 60), rival], run="0000")
        line, = [x for x in standings.build_lines(records.read(self.results.path)) if x["arm"].startswith("litert")]
        self.assertEqual((line["current"]["decode_tps"], len(line["current"]["run_values"]["decode_tps"])), (60, 3))
        self.assertIn("The program read a text.", self.page().split('<details class="runs"', 1)[1])
        # Both prompts fall by a quarter. The gap between them hides nothing.
        self.results.session("2026-12-16", [*runs("v0.21.0", 100, 60), *runs("v0.22.0", 75, 45), rival], run="0001")
        self.assertIn(("decode_tps", "slower"), {(c["metric"], c["direction"]) for c in self.digest()[1]["cells"]})

    def test_the_file_sampler_takes_the_rank_and_leaves_the_colours(self):
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000, {"sampler": "model file: temperature 0.6"}),
                                           ("llama.cpp-gpu", "b13500", 108, 1000)], run="0001")
        page = self.page()
        # Both numbers are green within the GPU's width. The allowance for drawing takes away the order.
        self.assertEqual(self.ranked(page), (["100", "108"], []))
        self.assertIn(judge.SAMPLER_COST, self.digest()[0])
        first = page.split('<table class="lead">', 1)[1].split("</table>", 1)[0]
        self.assertEqual(first.count('<span class="sr"> green</span>'), first.count('class="sr"'))     # the colour, no order
        self.assertNotIn(judge.DRAW_NOTE, first)

    def test_file_sampler_under_the_table_and_in_the_run_details(self):
        how = "top-k 20, top-p 0.95, temperature 0.6"
        self.results.session("2026-10-08", [("litert-lm-cpu", "v0.21.0", 40.0, 400.0, {"sampler": "model file: " + how}),
                                           ("llama.cpp", "b9000", 30.0, 300.0)])
        page = self.page()
        self.assertIn('</table><ul class="under"><li>' + judge.DRAW_NOTE + '</li>', page)
        self.assertIn("<small>tokens drawn as the model file asks: " + how + "</small>", page)
        self.assertNotIn("※ tokens drawn", page)

    def test_only_tables_showing_the_build_and_draw_have_their_notes(self):
        how = {"sampler": "model file: temperature 0.6", "gpu": ("dumpsys-gpu-gpumem", 1900.0, 300.0, 1500.0)}
        self.results.session("2026-12-23", [("litert-lm-gpu", "main-1234", 100, 1000, how), self.theirs], run="0001")
        page = self.page()
        self.assertIn('best">100*', page)
        self.assertIn("GPU 1,900*", page)
        self.assertIn("<td>1,900*</td>", page)
        self.assertFalse(digest.painted([self.marks()[2]], "LiteRT-LM"))
        tables = re.findall(r'(<table.*?</table>)(<ul class="under">.*?</ul>)?', page, re.S)
        for table, notes in tables:
            marked = "*" in table
            for text in (judge.BUILD_NOTE, judge.DRAW_NOTE):
                self.assertNotIn(text, table)
                self.assertEqual(notes.count(text), int(marked), table)
            if marked:
                self.assertNotIn("among the", table)     # a hidden word gives the colour, no order
        self.assertNotIn("※ " + judge.NO_RELEASE, page)

    def test_the_digest_counts_only_pairs_of_numbered_releases(self):
        rows = [self.ours, self.theirs]
        for model in ("Tiny-1B", "Other-2B"):
            rows.extend([(self.ours[0], "main-1234", 100, 1000, {"model": model}), (*self.theirs, {"model": model})])
        self.results.session("2026-12-23", rows, run="0001")
        text = self.digest()[0]
        self.assertIn("in 1 case (model and processor): decode faster in 1", text)
        self.assertNotIn("not ranked in 2", text)

    def test_a_file_made_for_the_gpu_on_a_cpu(self):
        """The short note and the full reason name the affected CPU run until the other file is measured."""
        wrong, right = (("litert-community/LFM3-1.7B-LiteRT", f"LFM3-1.7B_mixed_int4_{x}ekv2048.litertlm") for x in ("gpu_", ""))
        for day, file in (("2026-10-08", wrong), ("2026-10-15", right)):
            self.results.session(day, [("litert-lm-cpu", "v0.21.0", 40.0, 400.0, {"source": file}), ("litert-lm-gpu", "v0.21.0", 60.0, 900.0, {"source": wrong}),
                                       ("llama.cpp", "b9000", 30.0, 300.0, {"source": ("LiquidAI/LFM3-1.7B-GGUF", "LFM3-1.7B-Q4_K_M.gguf")})])
            page = self.page()
            self.assertEqual(page.count("※ ran with the file made for the GPU: LFM3-1.7B"), int(file == wrong), day)
            reasons = re.findall(r"Ran with the file made for the GPU. <small>(.*?)</small>", page)
            self.assertEqual(reasons, ["LiteRT-LM, LFM3-1.7B, Galaxy S26 CPU"] if file == wrong else [], day)

    def test_a_version_against_itself_keeps_the_number_of_its_own_row(self):
        """A list may run the pinned version a second time from another folder (beside= names it): that is no run of the pinned row."""
        def rows(version, side):
            return [("litert-lm-cpu", version, 100.0, 1000.0, {}), ("litert-lm-cpu", side, 88.0, 880.0, {"engineBuild": side})]
        for side, want in (("v0.21.0", [("v0.21.0", 100.0, 3)]), ("v0.22.0", [("v0.21.0", 100.0, 3), ("v0.22.0", 88.0, 3)])):
            self.fresh()
            name = self.results.session("2026-12-26", rows("v0.21.0", side), run="0001")
            for path in glob.glob(os.path.join(self.results.path, "raw", name, "app-path-android", "*.json")):
                with open(path) as fh:
                    build = json.load(fh)["conditions"].get("engineBuild")
                if build:
                    os.rename(path, path.replace("_run", f"__beside{build}_run"))
            points = [p for line in standings.build_lines(records.read(self.results.path)) for p in line["every"]]
            self.assertEqual(sorted((p["engine"], round(p["decode_tps"], 1), p["n"]) for p in points), want)

    def test_a_launch_with_its_passes_inside_it_has_a_row_for_each(self):
        """A record of the 1,024 / 256 task on Windows is a whole launch, and its log has the first step of every pass. So LiteRT-LM's time to
        the first token was measured there, as the summary says, and is no estimate. The launches are counted as before."""
        night = "2026-12-24-windows-nvidia-1024-e2b"
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp, "results", "raw")
            shutil.copytree(Path(records.ROOT, "results", "raw", night), raw / night)
            folder = records.read(str(raw.parent))
        rows = [r for r in folder.rows if r["runtime"] == "litert-lm-gpu"]
        self.assertEqual(sorted(r["launch_pass"] for r in rows), sorted("12345" * 5))
        self.assertEqual({r["ttft_how"] for r in rows}, {"timed"})
        point, = (p for line in standings.build_lines(folder) for p in line["every"] if line["arm"] == "litert-lm-gpu")
        self.assertEqual((point["n"], round(point["ttft_ms"], 1), round(point["decode_tps"], 1)), (4, 85.9, 148.4))

    def test_a_faster_file_measured_on_this_phone(self):
        def file_row(kind):
            source = ("litert-community/LFM3-1.7B-LiteRT", f"LFM3-1.7B_{kind}_ekv2048.litertlm")
            return (*self.ours, {"source": source})

        # The words of the file's maker, whatever the repository's own table says of the gain today.
        lines = [dict(x, proof=judge.fastest_forms.MAKERS) if x["id"] == "android-gpu-litert-lm-lfm3" else x
                 for x in judge.fastest_forms.table(os.path.join(records.ROOT, "methodology", "fastest-forms.tsv"))]
        with unittest.mock.patch.object(judge.fastest_forms, "table", return_value=lines):
            self.results.session("2026-12-23", [file_row("mixed_int4_gpu"), file_row("int8")], run="0001")
            self.results.session("2026-12-23", [file_row("int4_gpu")], run="0001", **self.pixel)
            self.assertIn("it has not been measured here yet", self.page())
            self.results.session("2026-12-24", [file_row("mixed_int4_gpu"), file_row("int4_gpu")], run="0002")
            page = self.page()
            self.assertNotIn("it has not been measured here yet", page)
            self.assertIn("See LiteRT-LM in the LFM3-1.7B row on the Galaxy S26 (cloud), GPU, 1,024 tokens in, 256 tokens out.", page)


    def test_an_unreadable_first_attempt_is_listed_if_the_runner_made_it_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = Results(tmp)
            folder = Path(results.path, "raw", "night", "app-path-android")
            folder.mkdir(parents=True)
            stem = "llama.cpp_org_model_short-chat_2026-12-23T00-0"
            (folder / "session_provenance.txt").write_text("gate retry llama.cpp org/model short-chat verdict=SPREAD 12\n")
            first = folder / f"{stem}1-00_run1.json.attempt1"
            first.write_text("cut off")
            (folder / f"{stem}2-00_run1.json").write_text("{}")
            (folder / "set-aside-by-hand.json.attempt1").write_text("cut off")
            self.assertEqual([Path(path).name for path, _ in records.read(results.path).broken], [first.name])

    def test_a_damaged_mac_first_attempt_is_unreadable_even_without_gate_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = Results(tmp)
            folder = Path(results.path, "raw", "night-mac")
            folder.mkdir(parents=True)
            (folder / "cell.jsonl").write_text('{"id":"retry"}')
            first = folder / "cell.jsonl.attempt1"
            for damaged in ('{"id":"broken"', "", '{"id":"earlier"}\n{'):
                first.write_text(damaged)
                found = records.read(results.path)
                self.assertEqual([(Path(path).name, why.split(" (")[0]) for path, why in found.broken],
                                 [(first.name, "unreadable first attempt")])
                self.assertFalse(found.rows)
                self.assertEqual([r["id"] for _, r in records.build_summary.iter_device_records([found.raw])], ["retry"])

    def test_the_first_attempt_of_a_repeated_iphone_row_is_not_reported_as_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = records.Folder(tmp)
            path = Path(folder.raw, "night", "device-jsonl-flagged")
            path.mkdir(parents=True)
            quarantine = path.parent / "quarantine"
            quarantine.mkdir()
            (quarantine / "other.json").write_text(json.dumps({"runtime": "llama.cpp", "model": {"id": "other"}}))
            for model in ("repeated", "set-aside"):
                (path / f"{model}.json").write_text(json.dumps({"runtime": "llama.cpp", "model": {"id": model}}))
            with unittest.mock.patch.object(news, "made_again", lambda p: str(p).endswith("/repeated.json"), create=True):
                self.assertEqual([r[1] for r in news._set_aside(folder, "night")], ["set-aside"])

    def test_a_number_says_what_is_known_to_hold_it_down(self):
        """Each speed of the release that is known for it, in the first tables and in those of the device, and no other number."""
        for day, phone, ort in (("2026-10-08", "SM-S942Q", "1.30.0"), ("2026-10-15", "Pixel 8a", "1.30.0"), ("2026-10-16", "Pixel 9", "1.31.0")):
            self.results.session(day, [("litert-lm-cpu", "v0.20.0", 50.0, 500.0),
                                       ("onnxruntime-genai-cpu", f"onnxruntime-genai 0.17.0 (release aar) + onnxruntime-android {ort} (Maven)", 40.0, 41.0)],
                                 tag=phone.replace(" ", ""), phone={"modelIdentifier": phone, "ddp": None})
        self.assertEqual(self.run_command("page")[0], 0)
        with open(os.path.join(self.results.path, "page", "index.html")) as fh:
            text = fh.read()
        sections = [("front", text.split('<section id="changed">')[0]), *re.findall(r'<section id="([^"]+)">(.*?)</section>', text, re.S)]
        words, whole = "slow release for long prompts", "a release that reads a long prompt too slowly on this phone"
        at = {name: [note for notes in re.findall(r'<ul class="under">(.*?)</ul>', found, re.S) for note in re.findall(r"<li>(.*?)</li>", notes) if words in note] for name, found in sections}
        self.assertEqual({name for name, notes in at.items() if notes}, {"front", "pixel-8a", "sm-s942q"})
        self.assertEqual({note for notes in at.values() for note in notes}, {f"※ {words}: Qwen3-0.6B (ONNX Runtime)"})
        places = re.search(rf"<li>{whole.capitalize()}[^<]*<small>(.*?)</small></li>", html.unescape(text))[1]
        self.assertEqual(sorted(places.split("; ")), ["ONNX Runtime, Qwen3-0.6B, Galaxy S26 CPU"])     # ONNX Runtime's numbers only

    def run_command(self, *args):
        """-> (exit code, what the command printed)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = history.main([*args, "--results", self.results.path])
        self.assertNotIn("Traceback", out.getvalue())
        return code, out.getvalue()

    def digest(self, *args):
        code, printed = self.run_command("digest", *self.subject, *args)
        with open(os.path.join(self.results.path, "page", "digest.txt")) as fh:
            text = fh.read()
        with open(os.path.join(self.results.path, "page", "changes.json")) as fh:
            changes = json.load(fh)
        self.assertLessEqual(len(text.splitlines()), 5, text)
        self.assertEqual(code, 10 if changes["changed"] else 0)
        self.assertEqual(changes["changed"], bool(changes["cells"]))
        self.assertIsNone(re.search(r"\d+(\.\d+)? (tok|tokens per second|%)", printed), printed)   # the log may be public
        return text, changes

    def page(self, *subject):
        code, _ = self.run_command("page", *(subject or self.subject))
        self.assertEqual(code, 0)
        with open(os.path.join(self.results.path, "page", "index.html")) as fh:
            text = fh.read()
        for outside in re.findall(r'(?:src|href)="(https?:[^"]*)"|url\(|@import|<link', text):
            if outside in {page_module.trial_cell(x[k]).split('"')[1] for x in judge.fastest_forms.table() for k, _ in page_module.TRIALS
                           if re.match(r"\d{4}-", x[k])}:
                continue
            self.assertIn(outside, ("https://github.com/john-rocky/edge-llm-bench",
                                    "https://github.com/john-rocky/edge-llm-bench/blob/main/methodology/memory.md#peak-memory",
                                    "https://github.com/john-rocky/edge-llm-bench/blob/main/docs/what-the-numbers-mean.md",
                                    page_module.BUILD_PAGE, page_module.WIDTHS_PAGE))
        self.assertTrue(text.startswith("<!DOCTYPE html>") and text.endswith("</html>\n"))
        return text

    def ranked(self, page):
        """The green and ordinary reply speeds in the first tables."""
        out = {"best": [], "plain": []}
        for table in re.findall(r'<table class="lead">.*?</table>', page, re.S):
            if 'class="metric">Decode' not in table:
                continue
            many = table.count('class="rt"') // table.count('class="metric"')
            for row in re.findall(r"<tr>.*?</tr>", table.split("<tbody>")[1], re.S):
                for cell in re.findall(r"<td.*?</td>", row, re.S)[:many]:
                    if found := re.match(r'<td(?: class="([^"]*)")?>([\d,.]+)', cell):
                        classes = (found[1] or "").split()
                        self.assertNotIn("worst", classes)
                        if "grey" not in classes:
                            out["best" if "best" in classes else "plain"].append(found[2])
        return out["best"], out["plain"]

    # ---------------------------------------------------------------- a version against another

    LIST_ROW = "android litert-lm litert-community/Qwen3-0.6B native-benchmark-1024x256 backend=gpu regime=warm file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm context-tokens=2048"

    def look_into(self, **new):
        """The commands of the page and of the terminal, for a fall between two versions."""
        self.results.weeks(["v0.20.0"] * 6 + ["v0.21.0"], **{"v0.21.0": new.pop("speeds", (92.0, 1000.0))})
        last = max(os.listdir(os.path.join(self.results.path, "raw")))
        with open(os.path.join(self.results.path, "raw", last, "list.cells"), "w") as fh:
            fh.write(f"# a list\n{self.LIST_ROW}\n")
        with open(os.path.join(self.results.path, "raw", last, "SESSION.json"), "r+") as fh:
            session = json.load(fh)
            fh.seek(0)
            json.dump({**session, "cells": "matrices/not-in-this-checkout.cells"}, fh)
        page = self.page()
        shown = [html.unescape(c) for block in re.findall(r'<tr class="steps">.*?</tr>', page, re.S) for c in re.findall("<pre>(.*?)</pre>", block)]
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("CI", None)
            printed = self.run_command("digest", *self.subject, "--print")[1]
        said = "Put the results folder of this page in place of <results>"
        self.assertEqual((said in html.unescape(page), said in printed), (bool(shown), bool(shown)))
        with open(os.path.join(self.results.path, "page", "digest.txt")) as fh:
            self.assertNotIn("./bench", fh.read())     # the text for a chat stays as short as it is
        return shown, re.findall(r"^  (\./bench .*|sed .*)$", printed, re.M), last

    def test_a_fall_comes_with_the_commands_that_look_into_it(self):
        shown, printed, last = self.look_into()
        self.assertEqual(shown, printed)
        versions, bisect, profile = shown
        self.assertEqual(versions, "./bench versions v0.20.0 v0.21.0 --model litert-community/Qwen3-0.6B/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm --backend gpu")
        self.assertEqual(bisect, f"./bench bisect '<results>/raw/{last}/list.cells':2 --good v0.20.0 --bad v0.21.0 --metric decode --route ddp:m1q-36 --dry-run")
        record = re.fullmatch(rf"\./bench profile '<results>/(raw/{last}/app-path-android/\S+\.json)' --beside v0\.20\.0 --controls 3", profile)
        self.assertTrue(os.path.isfile(os.path.join(self.results.path, record[1])), profile)
        self.assertNotIn(self.results.path, " ".join(shown))       # the page may lie where others read it

    def test_a_rise_has_no_commands(self):
        self.assertEqual(self.look_into(speeds=(130.0, 1000.0))[:2], ([], []))

    def test_the_terminal_of_a_public_log_shows_no_commands(self):
        self.results.weeks(["v0.20.0"] * 6 + ["v0.21.0"], **{"v0.21.0": (92.0, 1000.0)})
        with unittest.mock.patch.dict(os.environ, CI="true"):
            self.assertNotIn("./bench profile", self.run_command("digest", *self.subject, "--print")[1])

    def test_the_line_of_a_list_is_the_one_that_holds_the_row_today(self):
        """The list has grown since the run: the number the run knew is another row now."""
        import steps
        folder = types.SimpleNamespace(copied=set(), results=self.results.path)
        change = {"line": {}, "point": {"sitting": "s"}}
        with tempfile.TemporaryDirectory(dir=records.ROOT) as here:
            path = os.path.relpath(os.path.join(here, "a.cells"), records.ROOT)
            with open(os.path.join(records.ROOT, path), "w") as fh:
                fh.write(f"# new\nandroid litert-lm a/b short-chat\n{self.LIST_ROW}   # why\n")
            with unittest.mock.patch.object(news, "list_row", lambda *_: {"list": path, "line": 2, "row": self.LIST_ROW}):
                self.assertEqual(steps.place({"folder": folder}, change), f"{path}:3")
            with unittest.mock.patch.object(news, "list_row", lambda *_: {"list": path, "line": 2, "row": self.LIST_ROW + " ynnpack=0"}):
                self.assertIsNone(steps.place({"folder": folder}, change))      # no such row any more, and no copy: no command
                folder.copied.add("s")
                self.assertEqual(steps.place({"folder": folder}, change), "'<results>/raw/s/list.cells':2")

    def test_the_line_for_two_versions_names_the_file_of_the_row(self):
        import steps
        change = lambda arm, file="m.gguf", repo="a/b": {"point": {"arm": arm, "file": file}, "line": {"repo": repo}}  # noqa: E731
        for arm, versions, processor, said in (
                ("litert-lm-cpu", ("v0.19.0", "v0.21.0"), "CPU", "./bench versions v0.19.0 v0.21.0 --model a/b/m.gguf --backend cpu"),
                ("litert-lm-gpu", ("v0.19.0-pregpu", "v0.21.0-pregpu"), "GPU", "./bench versions v0.19.0 v0.21.0 --model a/b/m.gguf --backend gpu"),
                ("llama.cpp-gpu", ("b9", "b13368-snapdragon"), "GPU", "./bench versions b9 b13368 --model a/b/m.gguf --backend gpu"),
                ("llama.cpp", ("b13368", "b9"), "CPU", None),        # the older version comes first there
                ("litert-lm-cpu-xnnpack", ("v0.19.0", "v0.21.0"), "CPU", None),
                ("executorch", ("v1.5.1", "v1.6.0"), "CPU", None)):
            with self.subTest(arm):
                self.assertEqual(steps.again(change(arm), versions, processor), said)
        self.assertIsNone(steps.again(change("litert-lm-cpu", repo="litert-local/b"), ("v0.19.0", "v0.21.0"), "CPU"))     # on nobody else's computer

    def test_the_phone_of_a_command(self):
        import steps
        self.assertEqual([steps.route(d) for d in ("SM-S942Q", "SM-S942U1 (DDP m1q-36)", "Pixel 9 Pro (DDP caiman-35)", "SM-A000")],
                         ["adb:s26", "ddp:m1q-36", "ddp:caiman-35", None])

    def test_what_a_reason_says_of_another_build_links_to_its_runs(self):
        with open(os.path.join(records.ROOT, "methodology", "fastest-forms.tsv"), encoding="utf-8") as fh:
            trial = next(line.split("\t")[0] for line in fh if line.startswith("android-s26-cpu-llama.cpp\t"))
        said = f"measured in turns; {trial} in methodology/fastest-forms.tsv"
        self.assertEqual(said.count(page_module.BUILD_WORDS), 1, said)
        self.assertEqual(page_module.linked(said + " <b>"), said.replace(page_module.BUILD_WORDS, f'<a href="{page_module.BUILD_PAGE}">{page_module.BUILD_WORDS}</a>') + " &lt;b&gt;")
        self.assertEqual(page_module.linked("not timed in the same state"), "not timed in the same state")

    def test_a_slowdown_of_8_percent_is_reported(self):
        week = {"v0.21.0": (92.0, 1000.0)}
        self.results.weeks(["v0.20.0"] * 6 + ["v0.21.0"], **week)
        text, changes = self.digest()       # one session of the new version can read low by itself
        self.assertEqual((changes["cells"], changes["tell"], [(c["metric"], c["why_open"]) for c in changes["open"]]),
                         ([], False, [("decode_tps", ["changed between two measurements, not confirmed: 2026-11-05 and 2026-11-12"])]))
        self.assertNotRegex(text, "slower|Lower:")
        self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
        self.results.weeks(["v0.20.0"] * 6 + ["v0.21.0"] * 2, **week)
        text, changes = self.digest("--link", "https://example.org/p")
        (cell,) = changes["cells"]
        self.assertEqual((cell["metric"], cell["direction"], cell["worse"], cell["measured"]), ("decode_tps", "lower", True, "on different days"))
        self.assertEqual((cell["before"]["version"], cell["now"]["version"], cell["runtime"]), ("v0.20.0", "v0.21.0", "LiteRT-LM"))
        self.assertIn("Lower: LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: ", text)
        self.assertIn("9 % lower, not confirmed side by side yet.", text)   # 8 % and the week's 1
        self.assertNotIn("slower", text)
        self.assertTrue(text.endswith("https://example.org/p\n"))
        page = self.page()
        self.assertIn("Lower than on an earlier day, or more memory: 1", page)
        self.assertNotIn("Slower, or more memory", page)
        self.assertNotIn("or less memory", page)

    def answer(self, code_and_print):
        """(exit code, what is certain, what is open and why) of a digest that was just written, without the names of the folders."""
        with open(os.path.join(self.results.path, "page", "changes.json")) as fh:
            found = json.load(fh)
        return code_and_print[0], *([(c["runtime"], c["metric"], c["direction"], c["change_pct"], c["before"]["version"], c["now"]["version"], c["why_open"])
                                     for c in found[key]] for key in ("cells", "open")), len(found["not_comparable"])

    def test_the_text_about_one_run_says_what_the_text_about_the_week_says(self):
        """--run and --baseline choose what the text is about. They change no verdict on the same records."""
        slow = {"v1.5.0": (92.0, 1000.0)}
        self.results.weeks(["v1.3.0"] * 4 + ["v1.4.0"] * 5 + ["v1.5.0"] * 2, **slow)
        older, _, newest = sorted(os.listdir(os.path.join(self.results.path, "raw")))[-3:]
        week = self.answer(self.run_command("digest", *self.subject))
        self.assertEqual((week[0], [c[4:6] for c in week[1]]), (10, [("v1.4.0", "v1.5.0")]))
        about = ("digest", *self.subject, "--run", newest)
        for chosen in ((), ("--baseline", "engine:v1.4.0"), ("--baseline", "engine:v1.4"), ("--baseline", "campaign:2026-11-26")):
            self.assertEqual(self.answer(self.run_command(*about, *chosen)), week, chosen)
        # an older one: what lies between the two is left out, and the text names the version it was held against
        self.assertEqual({c[4:6] for part in self.answer(self.run_command(*about, "--baseline", "engine:v1.3.0"))[1:3] for c in part}, {("v1.3.0", "v1.5.0")})
        # each device has its own newest version: here the other phone still runs v1.4.0
        pixel = self.results.session("2026-12-11", [("litert-lm-gpu", "v1.4.0", 50, 500)], tag="pixel", phone={**PHONE, "modelIdentifier": "Pixel 8a", "ddp": {"deviceId": "akita-35"}})
        both = self.answer(self.run_command(*about, "--run", pixel, "--baseline", "engine:v1.3.0"))
        self.assertEqual({c[4:6] for part in both[1:3] for c in part}, {("v1.3.0", "v1.5.0")})
        # another folder of the same week is none of its business
        self.results.session("2026-12-11", [("litert-lm-gpu", "v1.4.0", 50, 500, {"model": "Other-1B"})], run=None, tag="other")
        self.assertEqual(self.answer(self.run_command(*about)), week)
        for wrong, why in ((("--run", "nowhere"), "has no folder of that name"), (("--run", newest, "--baseline", "engine:v9"), "no stored run of LiteRT-LM fits"),
                           (("--run", older, "--baseline", "engine:v1.5.0"), "is v1.5.0, and this run measured v1.4.0"),
                           (("--baseline", "engine:v1.4.0"), "needs --run and --subject")):
            code, printed = self.run_command("digest", *self.subject, *wrong)
            self.assertEqual((code, why in printed), (2, True), printed)

    def said(self, *args):
        """(exit code, the short text, the changes) of ./bench digest with these options."""
        code, _ = self.run_command("digest", *args)
        with open(os.path.join(self.results.path, "page", "digest.txt")) as text, open(os.path.join(self.results.path, "page", "changes.json")) as found:
            return code, text.read(), json.load(found)

    def test_a_run_says_what_it_said_when_it_was_made(self):
        """However many came after it: a night tells of its own numbers against those before it, and never of a later one."""
        lost = {"row": "android litert-lm-gpu a/b native-benchmark-1024x256", "reason": "the job ended at its limit"}
        said, codes = {}, []
        self.results.weeks(["v1.4.0"] * 6)
        for n, (version, decode) in enumerate((("v1.5.0", 92.0), ("v1.5.0", 92.0), (None, None), ("v1.5.0", 92.5), ("v1.6.0", 110.0), ("v1.6.0", 70.0))):
            day = datetime.date(2026, 11, 12) + datetime.timedelta(days=7 * n)
            rows = [("litert-lm-gpu", version, decode, 1000.0)] if version else []
            name = self.results.session(str(day), rows, run=f"{n + 7:04d}", rows_without_number=[] if version else [lost])
            for side in ((), self.subject):
                said[name, side] = self.said("--run", name, *side)
            codes.append(said[name, side][0])
        self.assertEqual(codes, [0, 10, 0, 0, 0, 0])
        empty = said["2026-11-26-cloud-week-m1q-36-android", ()][1]
        self.assertIn("No number, 26 November 2026", empty)        # not the day on which somebody asks
        self.assertIn("the job ended at its limit", empty)
        for (name, side), was in said.items():
            self.assertEqual(self.said("--run", name, *side), was, (name, side))

    def test_the_words_that_a_run_left_in_its_folder_are_what_it_said(self):
        self.results.weeks(["v1.4.0"] * 3)
        raw = os.path.join(self.results.path, "raw")
        first, second, third = sorted(os.listdir(raw))
        found = {"schema": "bench-changes.v1", "run": "0002", "subject": "LiteRT-LM", "last_day": "2026-10-08", "sittings": [first, second],
                 "changed": True, "cells": [{"made": "up"}]}

        def leave(folder, text="As it was.\n", **more):
            for name, content in (("digest.txt", text), ("changes.json", json.dumps({**found, **more}))):
                with open(os.path.join(raw, folder, name), "w") as fh:
                    fh.write(content)
        leave(second)
        for side in ((), self.subject):
            self.assertEqual(self.said("--run", second, *side), (10, "As it was.\n", found))
        code, printed = self.run_command("digest", "--run", second)
        self.assertIn("1 changed cell; wrote ", printed)
        self.assertIn("; in the words that this run left)", printed)
        # something else was asked for, or the words are not those of all these folders: made from the records
        for more in (("--subject", "llama.cpp"), ("--link", "https://example.org/p"), ("--next", "2026-12-30"), ("--run", third), ("--run", first)):
            self.assertNotIn("As it was.", self.said("--run", second, *more)[1], more)
        leave(first)
        self.assertEqual(self.said("--run", first, "--run", second)[1], "As it was.\n")       # two folders of one run
        leave(first, "Another run.\n", run="0001")
        self.assertNotIn("run.", self.said("--run", first, "--run", second)[1])
        for torn in ({"schema": "bench-changes.v2"}, {"sittings": [first]}, {"sittings": None}, {"text": "As it w"}, {"text": ""}):
            leave(second, **torn)
            self.assertNotIn("As it was.", self.said("--run", second)[1], torn)
        self.assertNotIn("As it was.", self.said()[1])      # the newest week is never told in old words

    def test_the_search_for_a_fall_in_the_words_that_a_run_left(self):
        """They keep the command they had, with its path. The screen has one search for one fall, also under words from before the text had it."""
        self.pair_of_a_list("2026-12-23", "0001")
        (name,) = os.listdir(os.path.join(self.results.path, "raw"))
        text, found = self.digest("--changes", "page/0001.json")
        line = text.splitlines()[1]
        self.assertIn(": ./bench bisect page/0001.json:1 --route ", line)
        for words, plain, shown in ((text, [line], "./bench bisect page/0001.json:1 "), (text.replace(line + "\n", ""), [], f"/raw/{name}/list.cells")):
            for file, content in (("digest.txt", words), ("changes.json", json.dumps(found))):
                with open(os.path.join(self.results.path, "raw", name, file), "w") as fh:
                    fh.write(content)
            self.assertEqual(self.said("--run", name), (10, words, found))
            with unittest.mock.patch.dict("os.environ", CI=""):
                screen, whole = (self.run_command("digest", "--run", name, *more)[1] for more in ((), ("--print",)))
            self.assertEqual([one for one in screen.splitlines() if "bench bisect" in one], plain)
            (search,) = [one for one in whole.splitlines() if "bench bisect" in one]
            self.assertIn(shown, search)

    def test_every_runtime_of_a_case_has_its_word(self):
        """A, which the row is read from, has no order; B is ahead of C, and D has none for a reason of its own. A reason that several share stands once."""
        repeats, busy, first = ("the reply repeats itself", "", ""), ("other programs ran beside a launch", "", ""), ("not timed in the same state", "first pass", "after a full pass")
        points = {rt: {"decode_tps": speed} for rt, speed in zip("ABCD", (90, 80, 60, 70))}

        def said(mine, **theirs):
            """mine: A against each of the others; theirs: B against C and D."""
            by_speed = {60: theirs.get("C", (None, [busy])), 70: theirs.get("D", (None, [busy]))}
            with unittest.mock.patch.multiple(standings, settled=lambda row: points, stands=lambda row, rt, metric: mine[rt],
                                              order=lambda one, other, metric: by_speed[other["decode_tps"]]):
                return digest._judged({"against": "A"}, "decode_tps", list("BCD"))
        none = dict.fromkeys("BCD", (None, [repeats]))
        self.assertEqual(said(none, C=("ahead", [])), "A not ranked: the reply repeats itself; B is ahead of C; D not ranked: other programs were busy beside a run")
        self.assertEqual(said(none, C=("ahead", []), D=("level", [])), "A not ranked: the reply repeats itself; B is ahead of C; no clear difference to D")
        self.assertEqual(said(none), "not ranked: the reply repeats itself")
        self.assertEqual(said({"B": ("ahead", []), **dict.fromkeys("CD", (None, [first]))}), "A is ahead of B; C and D not ranked: A timed on its first run, C and D on a later run")
        self.assertEqual(said(dict.fromkeys("BCD", ("level", []))), "no clear difference")

    def regress(self, rows, *more, rc=0, runs=3, day="2026-12-10", notes=(), cells=()):
        """./bench regress with a stand-in for the measuring -> (exit code, printed text). The folder is as ./bench matrix leaves it."""
        loader = importlib.machinery.SourceFileLoader("bench_command", os.path.join(records.ROOT, "bench"))
        bench = importlib.util.module_from_spec(importlib.util.spec_from_loader("bench_command", loader))
        with unittest.mock.patch.object(sys, "path", list(sys.path)), unittest.mock.patch.dict(os.environ, {"BENCH_RAW_ROOT": os.path.join(self.results.path, "raw")}):
            loader.exec_module(bench)
            ran, out = [], io.StringIO()

            def measure(args):
                ran.append(args.campaign)
                args.nothing = not rows
                if rows:
                    raw = os.path.join(self.results.path, "raw")
                    os.rename(os.path.join(raw, self.results.session(day, rows, runs=runs, tag="new")), os.path.join(raw, f"{args.campaign}-android"))
                    for name, *lines in notes:
                        self.note(f"{args.campaign}-android", name, *lines)
                return rc

            def command(words, env=None):
                self.assertEqual(words[1:3], [os.path.join(records.ROOT, "scripts", "history_page", "history.py"), "digest"])
                self.assertTrue(words[words.index("--out") + 1].endswith(os.path.join("regression-reports" if "--report" in more else ".dashboard/regress", ran[0])))
                if "--report" in more:
                    return history.main(words[2:])
                return history.main([os.path.join(self.results.path, "page") if words[n - 1] == "--out" else word for n, word in enumerate(words) if n > 1])
            with open(os.path.join(os.path.dirname(self.results.path), "any.cells"), "w") as fh:
                fh.write("".join(line + "\n" for line in cells))
            if rows is not None:
                bench.do_matrix = measure
            bench.run = command if rows is not None else lambda words, env=None: 0       # None = the real do_matrix, whose programs do nothing
            with unittest.mock.patch.object(sys, "argv", ["bench", "regress", os.path.join(os.path.dirname(self.results.path), "any.cells"), *more]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = bench.main()
        return code, out.getvalue(), ran

    def test_regress_answers_by_the_rule_of_the_digest(self):
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("CI", None)
            old, new = ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 40, 1000)
            self.place(120.0, True)     # one session decides nothing here, and each of two has to show more than the 54.5 % of this place
            self.results.session("2026-12-02", [old, self.theirs])
            chosen = ("--engine", "litert-lm", "--baseline", "engine:v1.4.0")
            code, text, ran = self.regress([old, new, self.theirs], *chosen, "--version", "v1.5.0", "--campaign", "first")
            self.assertEqual((code, ran), (0, ["first"]))
            self.assertIn("Not decided yet: 60 % lower in one session", text)
            self.assertNotIn("REGRESSION", text)
            said = self.answer((code,))
            self.assertEqual(said, self.answer(self.run_command("digest", *self.subject)), "the same records, the same answer")
            code, text, _ = self.regress([old, new, self.theirs], *chosen, "--campaign", "second", rc=1, day="2026-12-11")
            self.assertEqual(code, 10)
            self.assertIn("Slower: LiteRT-LM ", text)
            self.assertIn("the measuring ended with exit code 1", text)

    def test_two_verdicts_that_the_rule_of_the_digest_turned(self):
        """A rule that puts the medians of two selections side by side, 5 % apart, calls the first case a regression, one session of each version on
        one day: here it is lower, and not confirmed. It gives the second no verdict, for the spread, two versions in turns in two sessions, every
        run of the new one below every run of the old one: here the version is slower."""
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("CI", None)
            old, new = ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 90, 1000)
            chosen = ("--engine", "litert-lm", "--baseline", "engine:v1.4.0", "--campaign")
            self.results.session("2026-12-10", [old, self.theirs], at="07:00")
            code, text, _ = self.regress([new, self.theirs], *chosen, "apart")
            self.assertEqual((code, "Slower" in text), (0, False), text)
            self.assertIn("Not decided", text)
        self.results = Results(os.path.join(self.results.path, "other"))
        self.results.session("2026-12-02", [old, self.theirs])
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("CI", None)
            self.regress([old, new, self.theirs], *chosen, "first")
            code, text, _ = self.regress([old, new, self.theirs], *chosen, "second", day="2026-12-11")
            self.assertEqual((code, "LiteRT-LM v1.5.0 is 10 % slower in decode than v1.4.0" in text), (10, True), text)     # told before, and still so

    def test_regress_ends_with_1_where_the_new_version_failed(self):
        old, new, head = ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 100, 1000), f"litert-lm-gpu {self.head}"
        row = "LiteRT-LM v1.5.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU"
        base, loop, other = os.path.dirname(self.results.path), {"protocolFlags": ["text-repetition-loop"]}, {"model": "Other-1B"}
        line = f"android litert-lm {self.head} backend=gpu"
        for name, rows, notes, more, code, said, *cells in (
                ("fine", [new], (), (), 0, ()),
                ("crashed", [self.theirs, (*new, other)], (("FAILURES.txt", f"FAIL {head} rc=139"),), (), 1, ("  LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: the runtime stopped",)),
                ("crashed-once", [new], (("FAILURES.txt", f"FAIL {head} rc=139"),), (), 1, (f"{row}: 1 of 4 runs (exit code 139) ended with an error",)),
                ("loops", [(*new, loop)], (), (), 1, (f"{row}: the reply repeats itself",)),
                ("both-loop", [(*new, loop), (*old, loop)], (), (), 0, ()),
                ("not-there", [new], (("SKIPPED.txt", f"SKIP {head.replace('Qwen3-0.6B', 'Qwen3-4B')} model-file-not-staged"),), (), 0, ()),
                ("only-skipped", [self.theirs], (("SKIPPED.txt", f"SKIP {head} model-file-not-staged"),), (), 1, ("LiteRT-LM: no number of it in this run",)),
                ("the-old-one-crashed", [new], (("FAILURES.txt", f"FAIL {head} beside=v1.4.0 rc=139"),), (), 0, ()),
                # the list says which of the two versions is the pinned one, and which rows were asked for
                ("the-new-one-never-ran", [old], (("FAILURES.txt", f"FAIL {head} rc=1"),), (), 1,
                 ("  LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: a run of it ended with an error",), line, line + " beside=v1.4.0"),
                ("the-new-one-crashed-each-time", [old], (("FAILURES.txt", f"FAIL {head} rc=139"),), (), 1,
                 ("  LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: the runtime stopped",), line, line + " beside=v1.4.0"),
                ("the-pinned-old-one-crashed", [new], (("FAILURES.txt", f"FAIL {head} rc=139"),), (), 0, (), line, line + " beside=v1.5.0"),
                ("no-trace-of-a-row", [(*new, other)], (), (), 1, ("no record of it was found, although it was in the list",), line),
                ("a-model-without-an-older-version", [new, (*new, {**other, **loop})], (), (), 1,
                 ("with Other-1B on the Galaxy S26 (cloud), GPU: the reply repeats itself", "No number of v1.4.0 to compare with in 1 row: LiteRT-LM v1.5.0 with Other-1B")),
                ("asked", [new], (), ("--version", "v1.5.0"), 0, ()),
                ("asked-for-the-current-one", [new], (), ("--version", "current"), 1, ("LiteRT-LM current: no run of it is here, the versions are v1.5.0",)),
                # a list for two devices, and one of them left nothing: no folder at all, or only the lines about its rows
                ("the-mac-left-nothing", [new], (), (), 1,
                 (f"  LiteRT-LM with Qwen 3 0.6B on the Mac, GPU: no record of it was found, although it was in the list",), line, f"mac litert-lm {self.head}"),
                ("the-mac-has-another-runtime-only", [new], (), (), 0, (), line, f"mac mlx-lm {self.head}"),
                ("the-mac-was-not-asked", [new], (), ("--platform", "android"), 0, (), line, f"mac litert-lm {self.head}"),
                ("the-mac-has-manual-rows-only", [new], (), (), 0, (), line, f"mac litert-lm {self.head} manual=1"),
                ("another-version", [new], (), ("--version", "v1.6.0"), 1, ("LiteRT-LM v1.6.0: no run of it is here, the versions are v1.5.0",))):
            with self.subTest(name), unittest.mock.patch.dict(os.environ):
                os.environ.pop("CI", None)
                self.results = Results(os.path.join(base, name))
                self.results.session("2026-12-02", [(*old, loop) if name == "both-loop" else old, self.theirs])
                got, text, _ = self.regress([*rows, self.theirs] if self.theirs not in rows else rows, "--engine", "litert-lm", "--baseline", "engine:v1.4.0",
                                            "--campaign", name, *more, notes=notes, cells=cells)
                self.assertEqual((got, "(exit code 1):" in text), (code, bool(code)), text)
                for words in said:
                    self.assertIn(words, text)

    def test_regress_shows_the_first_token_without_a_verdict_and_keeps_a_report_when_asked(self):
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("CI", None)
            self.results.session("2026-12-02", [("litert-lm-gpu", "v1.4.0", 100, 1000), self.theirs])
            code, text, _ = self.regress([("litert-lm-gpu", "v1.5.0", 100, 1024), self.theirs], "--engine", "litert-lm", "--baseline", "engine:v1.4.0",
                                         "--campaign", "kept", "--report")
        self.assertEqual(code, 0, text)
        line = "  LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 1,024 ms with v1.4.0, 1,000 ms with v1.5.0 (both as LiteRT-LM reports it)"
        self.assertIn("Time to the first token, no verdict:\n" + line + "\n", text)
        kept = os.path.join(self.results.path, "regression-reports", "kept")
        self.assertEqual(sorted(os.listdir(kept)), ["changes.json", "digest.txt", "invocation.txt"])
        with open(os.path.join(kept, "digest.txt")) as fh:
            self.assertIn(line, fh.read())
        with open(os.path.join(kept, "changes.json")) as fh:
            found = json.load(fh)
        self.assertEqual(([(t["before"], t["now"]) for t in found["first_token_ms"]], found["failed"]), ([(1024.0, 1000.0)], []))
        with open(os.path.join(kept, "invocation.txt")) as fh:
            self.assertEqual(fh.read(), f"./bench regress {os.path.dirname(self.results.path)}/any.cells --engine litert-lm --baseline engine:v1.4.0 --campaign kept --report\n")

    def test_the_first_tokens_of_two_versions_are_read_by_one_clock(self):
        """Only the newer release has its first step on record: its measured 1,200 ms beside the older one's reported 1,024 would show a change that nobody measured."""
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("CI", None)
            for before, said, numbers in (({}, "1,024 ms with v1.4.0, 1,000 ms with v1.5.0 (both as LiteRT-LM reports it)", (1024.0, 1000.0, True)),
                                          ({"first_step": 100}, "1,124 ms with v1.4.0, 1,200 ms with v1.5.0", (1124.0, 1200.0, False))):
                self.fresh()
                self.results.session("2026-12-02", [("litert-lm-gpu", "v1.4.0", 100, 1000, before), self.theirs])
                code, text, _ = self.regress([("litert-lm-gpu", "v1.5.0", 100, 1024, {"first_step": 200}), self.theirs], "--engine", "litert-lm", "--baseline", "engine:v1.4.0",
                                             "--campaign", "clocks", "--report")
                self.assertEqual(code, 0, text)
                self.assertIn(f"Time to the first token, no verdict:\n  LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: {said}\n", text)
                with open(os.path.join(self.results.path, "regression-reports", "clocks", "changes.json")) as fh:
                    self.assertEqual([(t["before"], t["now"], t["as_reported"]) for t in json.load(fh)["first_token_ms"]], [numbers])

    def test_two_estimates_made_in_two_ways_are_two_clocks(self):
        """The older release's estimate is LiteRT-LM's own sum. The newer one's adds the first step of other runs, and two that do so can take it from two kinds of runs."""
        def point(shown, reported):
            row = {"ttft_ms": shown, "ttft_how": "estimate", "ttft_engine_ms": reported, "ttft_clock": "", "timestamp": "2026-12-23T01:00:00+00:00"}
            return {"sitting": "s", "engine": "v1", "ttft_ms": float(shown), "rows": [row]}
        by_the_record = lambda sitting, engine, rows, later: {"ttft_ms": float(rows[0]["ttft_ms"])}      # noqa: E731
        with unittest.mock.patch.object(digest.S, "make_point", by_the_record):
            self.assertEqual(digest.by_one_clock(point("110", "110"), point("328", "85")), ((110, 85), True))
            self.assertEqual(digest.by_one_clock(point("110", "110"), point("85", "85")), ((110, 85), False))
            self.assertEqual(digest.by_one_clock(point("350", "110"), point("328", "85")), ((110, 85), True))

    def test_the_words_name_the_runtime_only_where_it_reports_the_number(self):
        """On Android the clock of ONNX Runtime belongs to a program of ours."""
        row = {"before": 90.0, "version_before": "0.17.0", "now": 95.0, "version": "0.17.1", "as_reported": True}
        for subject, said in (("LiteRT-LM", "as LiteRT-LM reports it"), ("ONNX Runtime", "by a clock that starts after the question was handed over")):
            with unittest.mock.patch.object(digest, "broken", lambda *a: []), unittest.mock.patch.object(digest, "without_older", lambda *a: []), \
                    unittest.mock.patch.object(digest, "first_tokens", lambda data: [("a row", row)]):
                text, _ = digest.against({"subject": subject, "changes": {"new": [], "still": []}}, "0.17.0")
            self.assertIn(f"  a row: 90 ms with 0.17.0, 95 ms with 0.17.1 (both {said})\n", text)

    def test_first_tokens_of_two_clocks_are_not_set_side_by_side(self):
        """MLX's Python package was timed up to its prompt's end by an older script, and up to the first text by a newer one."""
        def point(clock, ms):
            return {"ttft_ms": ms, "rows": [{"ttft_ms": str(ms), "ttft_how": "timed", "ttft_engine_ms": "", "ttft_clock": clock, "timestamp": "2026-12-23T01:00:00+00:00"}]}
        clocks = judge.prompt_clock.PACKAGE_PROMPT, judge.prompt_clock.FIRST_TEXT
        self.assertIsNone(digest.by_one_clock(point(clocks[0], 90), point(clocks[1], 120)))
        self.assertEqual(digest.by_one_clock(point(clocks[1], 90), point(clocks[1], 120)), ((90, 120), False))

    def test_a_text_about_a_run_stays_as_it_was_after_a_later_one(self):
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("CI", None)
            old, new = ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 60, 1000)
            self.results.session("2026-12-02", [old, self.theirs])
            code, _, _ = self.regress([old, new, self.theirs], "--engine", "litert-lm", "--baseline", "engine:v1.4.0", "--campaign", "first")
            first = self.answer((code,))
            self.results.session("2026-12-17", [new, self.theirs])
            again = self.run_command("digest", *self.subject, "--run", "first-android", "--baseline", "engine:v1.4.0")
            self.assertEqual((first[0], self.answer(again)), (10, first))

    def test_a_version_older_than_the_newest_on_record(self):
        """v1.6.0 was measured before, and this run is about v1.5.0: the answer is about v1.5.0, and not that the run has no number."""
        old, new = ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 60, 1000)
        for number, (rows, code, said) in enumerate((
            ([old, new], 10, "Slower: LiteRT-LM v1.5.0"),
            ([old, (*new[:2], 100, 1000)], 0, "ms with v1.4.0, 1,024 ms with v1.5.0"),
            ([old, (*new, {"protocolFlags": ["text-repetition-loop"]})], 1, "LiteRT-LM v1.5.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: the reply repeats itself"),
        )):
            with self.subTest(said), unittest.mock.patch.dict(os.environ):
                os.environ.pop("CI", None)
                self.setUp()
                self.results.session("2026-12-02", [old, self.theirs])
                self.results.session("2026-12-03", [("litert-lm-gpu", "v1.6.0", 100, 1000), self.theirs], tag="newest")
                got, text, _ = self.regress([*rows, self.theirs], "--engine", "litert-lm", "--baseline", "engine:v1.4.0", "--campaign", f"older{number}", "--version", "v1.5.0")
                self.assertEqual((got, said in text, "no number of it in this run" in text), (code, True, False), text)

    def test_a_device_that_left_no_record(self):
        """The words about its rows come from its own notes: a crash is a failure of the new version, a file that is not there is none."""
        old, new = ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 100, 1000)
        self.results.session("2026-12-02", [old, self.theirs])
        cells = [f"android litert-lm {self.head} backend=gpu", f"mac litert-lm {self.head}"]
        for number, (name, note, code, said) in enumerate((
            ("FAILURES.txt", "FAIL litert-lm {} rc=139", 1, "on the Mac, GPU: the runtime stopped with an error (exit code 139)"),
            ("SKIPPED.txt", "SKIPPED litert-lm {} reason=model-file-not-staged", 0, "on the Mac, GPU"),
        )):
            with self.subTest(name), unittest.mock.patch.dict(os.environ):
                os.environ.pop("CI", None)
                os.makedirs(os.path.join(self.results.path, "raw", f"r{number}-mac"))
                self.note(f"r{number}-mac", name, note.format(self.head))
                got, text, _ = self.regress([new, self.theirs], "--engine", "litert-lm", "--baseline", "engine:v1.4.0", "--campaign", f"r{number}", cells=cells, day=f"2026-12-1{number}")
                self.assertEqual((got, said in text, "LiteRT-LM failed in 1 place" in text), (code, True, code == 1), text)

    def test_a_comparison_that_breaks_blames_no_version(self):
        self.results.session("2026-12-02", [("litert-lm-gpu", "v1.4.0", 100, 1000)])
        with unittest.mock.patch.object(news, "compute", side_effect=KeyError("a field")):
            code, text, _ = self.regress([("litert-lm-gpu", "v1.5.0", 100, 1000)], "--engine", "litert-lm", "--baseline", "engine:v1.4.0", "--campaign", "broken")
        self.assertEqual((code, "the comparison itself broke, and says nothing about the new version" in text), (2, True), text)

    def test_a_list_that_measures_nothing_tells_nothing_of_an_older_folder(self):
        self.results.session("2026-12-02", [("litert-lm-gpu", "v1.4.0", 100, 1000)])
        words = ("--engine", "litert-lm", "--baseline", "engine:v1.4.0", "--campaign", "twice")
        self.regress([("litert-lm-gpu", "v1.5.0", 100, 1000)], *words)
        code, text, _ = self.regress(None, *words, "--platform", "android", cells=[f"mac litert-lm {self.head}"])
        self.assertEqual((code, "nothing was measured" in text, "v1.5.0" in text), (2, True, False), text)

    def test_regress_asks_before_it_measures(self):
        self.results.session("2026-12-02", [self.ours])
        for words, why in ((("--engine", "litert", "--baseline", "engine:v0.21.0"), "want one of litert-lm, llama.cpp"),
                           (("--engine", "litert-lm", "--baseline", "v0.21.0"), "want campaign:"),
                           (("--engine", "litert-lm", "--baseline", "campaign:nowhere"), "no directory under")):
            code, text, ran = self.regress([self.ours], *words)
            self.assertEqual((code, why in text, "nothing was run" in text, ran), (2, True, True, []), text)
        code, text, _ = self.regress([], "--engine", "litert-lm-gpu", "--baseline", "engine:v0.21.0")
        self.assertEqual((code, "nothing was measured" in text), (2, True))

    def test_a_model_that_is_asked_text_only_says_so(self):
        """In the short text and on the page. changes.json keeps the name that other tools find the model by."""
        import names
        self.results.weeks(["v0.20.0"] * 6 + ["v0.21.0"] * 2, **{"v0.21.0": (92.0, 1000.0)})
        with unittest.mock.patch.dict(names.SHOWN, {"Qwen 3 0.6B": "Qwen 3 0.6B (text only)"}):
            text, changes = self.digest()
            page = self.page()
        self.assertIn("decode with Qwen 3 0.6B (text only) on the Galaxy S26", text)
        self.assertIn(">Qwen3-0.6B (text only)</a>", page)
        self.assertNotRegex(html.unescape(re.sub(r"<[^>]*>", " ", page)), r"Qwen 3 0\.6B(?! \(text only\))")
        self.assertEqual([c["model"] for c in changes["cells"]], ["Qwen 3 0.6B"])

    def test_the_same_version_measured_again_reports_nothing(self):
        self.results.weeks(["v0.20.0"] * 6 + ["v0.21.0"] * 2)
        # one more week of the version that is known already, 4 % lower
        self.results.session("2026-12-03", [("litert-lm-gpu", "v0.21.0", 96.0, 960.0)], run="0009")
        text, changes = self.digest()
        self.assertEqual((changes["cells"], changes["tell"], len(text.splitlines())), ([], False, 1))
        self.assertIn("nothing changed", text)
        self.assertIn("Nothing changed.", self.page())

    def again(self, *weeks, subject=True, at="09:00", **options):
        """LiteRT-LM v0.21.0 week after week with these prompt speeds -> (text, changes) of the last one."""
        for prompt in weeks:
            self.week = getattr(self, "week", 0) + 1
            day = datetime.date(2026, 10, 1) + datetime.timedelta(days=7 * self.week)
            self.results.session(str(day), [("litert-lm-cpu", "v0.21.0", 20, prompt, options), ("llama.cpp", "b13500", 15, 120)], run=f"{self.week:04d}",
                                 at=at, **({"runs": options.pop("times")} if "times" in options else {}))
        return self.digest("--next", str(day + datetime.timedelta(days=7)))

    def test_a_fall_of_one_version_is_told_in_its_first_run_and_called_in_the_second(self):
        """Nothing is new but the speed: half the prompt speed with the version of the week before."""
        text, changes = self.again(400)
        self.assertEqual((changes["cells"], changes["open"]), ([], []))
        text, changes = self.again(200)
        self.assertEqual(text, "LiteRT-LM v0.21.0 on Galaxy S26 (cloud), 15 October 2026. Not decided yet: 50 % lower in one session; the next session is "
                               "22 October 2026. LiteRT-LM v0.21.0 prompt speed with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU read 200 tokens per second, "
                               "the run before (8 Oct) 400.\n")
        (fall,) = changes["open"]
        self.assertEqual((changes["changed"], changes["tell"], fall["tell"], fall["direction"], fall["measured"], fall["before"]["version"], fall["now"]["version"]),
                         (False, True, True, "lower", "one version, run after run", "v0.21.0", "v0.21.0"))
        self.assertIn("<h3>Not decided yet, a second session is missing: 1</h3>", self.page())
        text, changes = self.again(201)
        self.assertTrue(text.startswith("Lower: LiteRT-LM v0.21.0 prompt speed with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU: 400 on 8 Oct, 201 tokens per second now, "
                                        "50 % lower with the same version in 2 runs in a row.\nLiteRT-LM v0.21.0 on "), text)
        self.assertEqual([(c["direction"], c["times"], c["before"]["value"], c["now"]["value"]) for c in changes["cells"]], [("lower", 2, 400, 201)])
        self.assertEqual((changes["tell"], changes["open"]), (False, []))
        page = self.page()
        self.assertIn("<h3>Slower than before with the same version: 1</h3>", page)
        self.assertRegex(page, "50.% vs 8 Oct, same version</small>")
        self.assertIn("by this much. Same version: its own number of that day.", page)
        text, changes = self.again(200)
        self.assertEqual((changes["cells"], changes["open"], changes["tell"], len(text.splitlines())), ([], [], False, 1), "an alarm once")
        self.assertIn(" 29 October 2026: nothing new (2 comparisons with earlier runs of the same version). Still lower: LiteRT-LM v0.21.0 prompt "
                      "speed with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU: 400 on 8 Oct, 200 tokens per second now, 50 % lower with the same version in 3 runs in a row.", text)

    def test_a_week_beside_other_programs_is_not_called_slower_than_a_quiet_one(self):
        """Nor the other way round: of the two weeks only one had the load."""
        for before, now, side in ((0, 3.0, "newer"), (3.0, 0, "older")):
            with self.subTest(before=before, now=now):
                self.setUp()
                self.week = 0
                for prompt, cores in ((400, before), (400, before), (200, now), (200, now)):
                    text, changes = self.again(prompt, busyCoresBeforeLaunch=cores)
                self.assertEqual((changes["cells"], changes["tell"]), ([], False), text)
                self.assertNotRegex(text, "Slower:|Faster:|better|worse")
                (one,) = [c for c in changes["open"] if c["runtime"] == "LiteRT-LM"]
                self.assertIn(f"other programs kept 3.0 processor cores busy beside the {side} number", self.page())
                self.assertEqual("Other programs kept up to 3.0 processor cores busy beside 1 of 2 rows of this run." in text, bool(now), text)

    def test_a_load_that_always_runs_keeps_no_change_back(self):
        """Both weeks had it, so it moves neither against the other: the fall is called, and the load is named with it."""
        for prompt, cores in ((400, 3.0), (400, 2.6), (200, 2.8), (200, 2.7)):
            text, changes = self.again(prompt, busyCoresBeforeLaunch=cores)
        self.assertEqual([c["direction"] for c in changes["cells"]], ["lower"], text)
        self.assertRegex(text, r"50 % lower with the same version in 2 runs in a row \(other programs kept up to [23]\.\d processor cores busy meanwhile\)\.")
        page = self.page()
        self.assertEqual(page.count("<li>※ other programs ran beside it: Qwen3-0.6B (LiteRT-LM)</li>"), 2)     # under the table and in the entry
        self.assertEqual(page.count("<li>Other programs kept up to 2.7 processor cores busy beside this number."), 1)      # the whole reason, at the end
        self.assertIn("Other programs kept up to 2.7 processor cores busy beside these runs.", page)
        self.week = 10
        self.again(200)
        self.assertNotIn("ran beside it", self.page())       # a load that is not on record is none

    def test_a_night_that_measured_nothing_is_a_night_of_the_same_device(self):
        """A Mac's session names its device only in the records. Two starts that wrote none, then one that measured a row of three."""
        rows = [f"mac litert-lm litert-community/{model} {HEAD}" for model in ("Qwen3-0.6B", "Qwen3-1.7B", "Qwen3-4B")]
        def night(day, measured, left, mac="Mac16,9"):
            name = self.results.session(day, measured, run="0001", phone={"modelIdentifier": mac, "systemName": "macOS", "systemVersion": "27.0"},
                                        device="this-mac", device_name="this Mac", platform="mac", device_identifier=None,
                                        rows_without_number=[{"row": row, "reason": "the hours of the settings are over"} for row in left])
            os.rename(os.path.join(self.results.path, "raw", name), os.path.join(self.results.path, "raw", f"{day}-cloud-week-this-mac-mac"))
        night("2026-12-21", [], rows)
        night("2026-12-22", [], rows)
        night("2026-12-23", [("litert-lm", "v0.21.0", 100, 1000)], rows[1:])
        text, changes = self.digest()
        self.assertEqual([row["model"] for row in changes["without_number"]], ["Qwen 3 1.7B", "Qwen 3 4B"], text)
        self.assertIn("2 sent rows gave no number. ", text)
        # with a second Mac in the same folder nobody knows whose the two empty nights were
        night("2026-12-24", [("litert-lm", "v0.21.0", 50, 500)], [], mac="Mac17,1")
        self.assertIn("this-mac", {row["device"] for row in self.digest()[1]["without_number"]})

    def test_a_speed_that_comes_back_is_no_fall_of_the_version(self):
        """Whoever heard of the fall hears that it is over, once."""
        self.again(400, 200)
        text, changes = self.again(400)
        self.assertEqual((changes["cells"], changes["open"], changes["tell"], changes["changed"]), ([], [], True, False))
        self.assertEqual([(c["metric"], c["was"], c["said"]) for c in changes["back"]],
                         [("prefill_tps", {"day": "2026-10-15", "value": 200, "prev_value": 400, "called": False, "times": 1, "answer": None}, "the 50 % fall of 15 Oct did not come back")])
        self.assertIn(" nothing new (2 comparisons with earlier runs of the same version). Not confirmed: the 50 % fall of 15 Oct did not come back. LiteRT-LM v0.21.0 "
                      "prompt speed with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU read 400 tokens per second.", text)
        text, changes = self.again(400)
        self.assertEqual((changes["back"], changes["tell"]), ([], False))
        self.assertIn(": nothing changed (2 comparisons with earlier runs of the same version).", text)
        # one high day before it is no level either: the number lies below that day alone
        self.assertEqual([self.again(prompt)[1]["tell"] for prompt in (800, 400)], [False, False])

    def test_too_few_runs_say_nothing_and_not_that_nothing_changed(self):
        row = "with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU"
        self.place(5.0, True)
        for runs, speeds, words, counts in (
                (2, ((100, 1000), (100, 1000)), f"No change is certain.\nCannot tell for 3 numbers of LiteRT-LM v1.5.0 {row}: 2 runs a side, 3 are needed.", (0, 3)),
                (1, ((100, 1000), (100, 1000)), f"Cannot tell for 3 numbers of LiteRT-LM v1.5.0 {row}: 1 run a side, 3 are needed.", (0, 3)),
                (2, ((100, 1000), (70, 1000)), f"Not decided: LiteRT-LM decode {row}: 100 with v1.4.0, 70.0 tokens per second with v1.5.0, 30 % lower; cannot tell: 2 runs a side, 3 are "
                                               f"needed. Cannot tell for 2 numbers of LiteRT-LM v1.5.0 {row}: 2 runs a side, 3 are needed.", (1, 2)),
                (3, ((100, 1000), (100, 1000)), "Nothing changed (3 comparisons with an older version).", (0, 0))):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            self.pair(*speeds, runs=runs)
            (text, changes), page = self.digest(), self.page()
            self.assertIn(words, text)
            self.assertEqual((len(changes["open"]), len(changes["cannot_tell"]), changes["changed"], changes["tell"]), (*counts, False, False))
            self.assertEqual("othing changed" in text + page, runs == 3)
            self.assertEqual((" about the same<small>Decode, " in page, "</b> no change<small>" in page), (runs < 3 and speeds[0] == speeds[1], False))
            self.assertEqual(f"<summary>Cannot tell: {counts[1]}. Too few runs to say that a number changed, or that it did not</summary>" in page, runs < 3)

    def test_too_few_runs_beside_a_change_that_is_called(self):
        self.place(5.0, True)
        self.results.session("2026-12-23", [("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 60, 1000)], run="0001")
        self.results.session("2026-12-23", [("litert-lm-cpu", version, 20, 200) for version in ("v1.4.0", "v1.5.0")], run="0001", runs=2, tag="second", at="11:00")
        text, changes = self.digest()
        self.assertTrue(text.startswith("Slower: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 "), text)
        self.assertIn("\nCannot tell for 3 numbers of LiteRT-LM v1.5.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU: 2 runs a side, 3 are needed.", text)
        self.assertEqual((changes["changed"], len(changes["cannot_tell"])), (True, 3))
        # a text that is full only counts them
        line, count = {}, lambda *metrics: digest.few_line({"changes": {"few": [{"line": line, "metric": m, "runtime": "LiteRT-LM"} for m in metrics]}}, short=True)
        self.assertEqual((count("decode_tps", "prefill_tps", "prefill_tps"), count()), ("Cannot tell for 2 numbers: too few runs.", ""))

    def test_too_few_runs_of_a_build_of_ones_own(self):
        self.pair((100, 1000), (100, 1000), names=("v1.4.0", "own-head-12345678"), runs=2)
        text, changes = self.digest()
        self.assertIn("Cannot tell for 3 numbers of LiteRT-LM (own build head) with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU: 2 runs a side, 3 are needed.", text)
        self.assertEqual({c["own_build"] for c in changes["cannot_tell"]}, {"head"})

    def test_too_few_runs_beside_enough_of_them(self):
        """One row could be told and the other one not: the first is no word about the second. Then a run that lost one launch, after one that had enough."""
        self.place(5.0, True)
        rows = [("litert-lm-gpu", version, 100, 1000) for version in ("v1.4.0", "v1.5.0")]
        self.results.session("2026-12-23", rows, run="0001")
        self.results.session("2026-12-23", [("litert-lm-cpu", version, 20, 200) for version in ("v1.4.0", "v1.5.0")], run="0001", runs=2, tag="second", at="11:00")
        text, changes = self.digest()
        self.assertIn("No change is certain (3 comparisons with an older version).", text)
        self.assertIn("Cannot tell for 3 numbers of LiteRT-LM v1.5.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU: 2 runs a side, 3 are needed.", text)
        self.assertEqual({(c["processor"], c["why_open"][0], c["runs_needed"], c["before"]["runs"], c["now"]["runs"]) for c in changes["cannot_tell"]},
                         {("CPU", "cannot tell: 2 runs a side, 3 are needed", 3, 2, 2)})
        self.crash(self.results.session("2026-12-30", rows, run="0002"), "v1.4.0", 1)
        self.assertIn("no change is certain (2 comparisons with earlier runs of the same version). Cannot tell for 3 numbers of LiteRT-LM v1.5.0 with Qwen 3 0.6B on the "
                      "Galaxy S26 (cloud), GPU: 2 and 3 runs, 3 a side are needed.", self.digest()[0])
        # an earlier run found them level: what lies more than 5 % apart now is named all the same
        self.crash(self.results.session("2027-01-06", [rows[0], ("litert-lm-gpu", "v1.5.0", 70, 1000)], run="0003"), "v1.4.0", 1)
        found = [c for c in self.digest()[1]["open"] if c["measured"] == "side by side"]
        self.assertEqual([(c["metric"], round(c["change_pct"]), c["in_this_run"], c["why_open"]) for c in found],
                         [("decode_tps", -30, True, ["cannot tell: 2 and 3 runs, 3 a side are needed"])])

    def test_a_new_version_that_runs_alone_after_too_few_runs_beside_the_old_one(self):
        self.place(5.0, True)
        old, new = ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 85, 1000)       # two runs a side call no more than a much larger fall
        for n, rows in enumerate(([old, new], [old, new], [new]), 1):
            self.results.session(f"2026-12-{7 * n:02d}", [*rows, self.theirs], run=f"{n:04d}", runs=2)
        text, changes = self.digest()
        self.assertEqual([(c["change_pct"], c["why_open"], c["in_this_run"]) for c in changes["open"]], [(-15.0, ["cannot tell: 2 runs a side, 3 are needed"], False)])
        self.assertIn(": no change is certain (2 comparisons with earlier runs of the same version). Not decided: LiteRT-LM decode with ", text)

    def test_a_run_too_short_to_replace_the_one_before_it(self):
        """The row keeps the number of the full run, and the text said that nothing changed."""
        self.place(5.0, True)
        gpu, cpu = ([(f"litert-lm-{processor}", version, speed, 10 * speed) for version in ("v1.4.0", "v1.5.0")] for processor, speed in (("gpu", 100), ("cpu", 20)))
        self.results.session("2026-12-02", [*gpu, *cpu], run="0001")
        self.results.session("2026-12-09", gpu, run="0002")
        self.results.session("2026-12-09", [cpu[0], ("litert-lm-cpu", "v1.5.0", 12, 200)], run="0002", runs=1, tag="second", at="11:00")
        text, changes = self.digest()
        self.assertIn(": no change is certain (3 comparisons with an older version, 4 with earlier runs of the same version). Cannot tell for 3 numbers of LiteRT-LM v1.5.0 with "
                      "Qwen 3 0.6B on the Galaxy S26 (cloud), CPU: 3 and 1 run, 3 a side are needed.", text)
        self.assertEqual({(c["processor"], c["metric"], c["change_pct"], c["before"]["runs"], c["now"]["runs"]) for c in changes["cannot_tell"]},
                         {("CPU", "decode_tps", -40.0, 3, 1), ("CPU", "prefill_tps", 0.0, 3, 1), ("CPU", "mem_peak_mb", 0.0, 3, 1)})
        self.results.session("2026-12-16", gpu, run="0003", runs=2)      # every row of the run is that short
        self.assertIn("No change is certain. Cannot tell for 3 numbers of LiteRT-LM v1.5.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 3 and 2 runs, 3 a side are needed.",
                      self.digest()[0])

    def test_two_model_files_with_too_few_runs(self):
        text, changes = self.files({"a": 100}, {"a": 100, "b": 100}, runs=2)
        self.assertIn("100 with file aaaaaaaa, 100 tokens per second with file bbbbbbbb, about the same; cannot tell: 2 runs a side, 3 are needed.", text)
        self.assertEqual((len(changes["other_files"]), changes["cannot_tell"]), (3, []), "said once")
        text, changes = self.files({"a": 100}, {"a": 100, "b": 100}, {"a": 100, "b": 100}, runs=2)     # said in the first run of the two; it is as open in the next one
        self.assertIn(": no change is certain (", text)
        self.assertIn("Cannot tell for 3 numbers of LiteRT-LM with file bbbbbbbb for Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 2 runs a side, 3 are needed.", text)
        self.assertEqual({(c["before"]["sha256"][0], c["now"]["sha256"][0], "worse" in c) for c in changes["cannot_tell"]}, {("a", "b", False)})
        text = self.files({"a": 100}, {"b": 100}, runs=1)[0]
        self.assertIn("about the same; cannot tell: 1 run a side, 2 are needed; the two files were not measured side by side.", text)
        self.assertIn(", no change; the two files were not measured side by side.", self.files({"a": 100}, {"b": 100}, runs=2)[0])

    def test_nothing_changed_is_not_said_beside_a_row_that_cannot_be_compared(self):
        self.results.session("2026-12-02", [("litert-lm-cpu", "v1.4.0", 20, 200, {"sha": "a" * 64})], run="0001")
        self.results.session("2026-12-09", [("litert-lm-gpu", version, 100, 1000) for version in ("v1.4.0", "v1.5.0")] + [("litert-lm-cpu", "v1.5.0", 20, 200, {"sha": "b" * 64})], run="0002")
        self.assertIn("No change is certain (3 comparisons with an older version).\nNot comparable with v1.4.0: LiteRT-LM v1.5.0 on the Galaxy S26 (cloud), CPU, 3 numbers: "
                      "the model file is another one; what differs is not known.", self.digest()[0])

    def test_one_version_with_one_launch_says_nothing(self):
        self.place(5.0, True)
        self.again(400, times=1)
        text, changes = self.again(280, times=1)
        self.assertIn("No change is certain. Cannot tell for 2 numbers of LiteRT-LM v0.21.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU: 1 run a side, 2 are needed.", text)
        self.assertEqual({(c["why_open"][0], c["measured"]) for c in changes["cannot_tell"]}, {("cannot tell: 1 run a side, 2 are needed", "one version, run after run")})

    def test_what_is_no_fall_of_one_version(self):
        for what, limit, weeks, options in (("this place moves by more than that by itself", 30, (400, 320), {}), ("the runs overlap", 5, (400, 300), {"spread": 0.5}),
                                            ("a rise", 5, (400, 800), {})):
            with self.subTest(what), tempfile.TemporaryDirectory() as scratch:
                self.results, self.week = Results(scratch), 0
                self.place(limit, True)
                found = self.again(*weeks, **options)[1]
                self.assertEqual((found["cells"], found["tell"]), ([], False))

    def test_a_loss_of_a_third_is_told_where_one_version_alone_has_moved_more(self):
        self.place(150.0, True)
        self.assertEqual([self.again(prompt)[1]["tell"] for prompt in (400, 410, 275, 250)], [False, False, False, True])

    def test_runs_that_cannot_call_a_fall_of_one_version(self):
        """Two launches a session: told once, never called. One launch, or first answers: neither."""
        for times, told in ((2, [(False, 0, 0), (True, 0, 1), (False, 0, 1)]), (1, [(False, 0, 0)] * 3)):
            self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
            self.assertEqual([(found["tell"], len(found["cells"]), len(found["open"])) for found in (self.again(prompt, times=times)[1] for prompt in (400, 200, 200))], told)
        self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
        found = [self.again(prompt, task=LONG, cold=True)[1] for prompt in (400, 200, 200)]
        self.assertEqual([(one["tell"], one["cells"], [c["why_open"][-1] for c in one["open"]]) for one in found],
                         [(False, [], []), (False, [], [news.FIRST_ANSWERS]), (False, [], [news.FIRST_ANSWERS])])

    def test_a_change_within_what_repeats_differ_reports_nothing(self):
        for n, decode in enumerate((100, 110, 99, 111, 100, 109)):     # one version alone moves by 11 %
            self.results.session(f"2026-10-{n + 1:02d}", [("litert-lm-gpu", "v0.20.0", decode, 1000)], run=f"{n + 1:04d}")
        self.results.session("2026-10-20", [("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0007")
        self.assertEqual(self.digest()[1]["cells"], [])

    def test_three_versions_side_by_side(self):
        rows = [("litert-lm-gpu", "v1.3.0", 20.0, 100.0), ("litert-lm-gpu", "v1.4.2", 20.2, 50.0), ("litert-lm-gpu", "v1.5.0", 19.6, 60.0)]
        self.results.session("2026-12-23", rows, run="0001", runs=4)
        text, changes = self.digest()
        self.assertEqual([(c["metric"], c["direction"], c["before"]["version"], c["measured"], c["times"]) for c in changes["cells"]],
                         [("prefill_tps", "slower", "v1.3.0", "side by side", 1), ("prefill_tps", "faster", "v1.4.2", "side by side", 1)])
        self.assertIn("40 % slower in prompt speed than v1.3.0", text)
        self.assertIn("20 % faster in prompt speed than v1.4.2", text)
        self.assertIn("measured side by side, one session so far", text)
        page = self.page()
        self.assertIn("Slower, or more memory: 1", page)
        self.assertIn("40\u00a0% vs v1.3.0", page)

    def test_a_number_below_several_older_versions_is_one_number(self):
        versions = [("litert-lm-gpu", f"v1.{n}.0", 100, 1000) for n in (1, 2, 3, 4)]
        self.results.session("2026-12-23", [*versions, ("litert-lm-gpu", "v1.5.0", 70, 1200)], run="0001")
        text, changes = self.digest()
        self.assertEqual([c["metric"] for c in changes["cells"]], ["decode_tps"] * 4 + ["prefill_tps"] * 4)      # one entry for each version
        self.assertIn("30 % slower in decode than v1.4.0", text)
        self.assertNotIn("more number", text)
        page = self.page()
        for heading in ("Slower, or more memory: 1", "Faster, or less memory: 1"):
            self.assertIn(f"<h3>{heading}</h3>", page)
        # with a second model, and the lines so full that the good news is only counted
        other = {"model": "Other-1B"}
        name = self.results.session("2026-12-30", [*versions, ("litert-lm-gpu", "v1.6.0", 70, 1200), *((*v, other) for v in versions),
                                                   ("litert-lm-gpu", "v1.6.0", 60, 1200, other), self.theirs, (*self.theirs[:1], "b13700", 80, 800)], run="0002")
        self.assertIn("1 more number got worse (LiteRT-LM 1).", self.digest()[0])
        self.note(name, "FAILURES.txt", "FAIL litert-lm-gpu org/X-1B native-benchmark-1024x256 rc=139")
        self.assertIn("2 numbers got better (LiteRT-LM 2).", self.digest("--link", "https://example.org/p")[0])

    def test_an_undecided_number_with_several_older_versions_is_one_number(self):
        self.lab_phone()
        older = [("litert-lm-cpu", f"v1.{n}.0", 40, 800) for n in (2, 3, 4)]
        self.results.session("2026-12-23", [*older, ("litert-lm-cpu", "v1.5.0", 42.4, 560)], run="0001", runs=4)
        text, changes = self.digest()
        self.assertEqual(sorted((c["metric"], c["tell"]) for c in changes["open"]), [("decode_tps", False)] * 3 + [("prefill_tps", True)] * 3)
        self.assertNotIn("like this", text)
        self.assertIn("1 more number is not decided; the page says why.", text)
        page = self.page()
        self.assertEqual(page.count("<h3>Not decided yet, a second session is missing: 1</h3>"), 1)
        self.assertIn("<h3>Not decided yet, a second session is missing: 1</h3>", page)
        self.assertIn("allow a verdict; 0 for the worse, 1 for the better</summary>", page)
        # the same fall a second night is certain, and said once
        self.results.session("2026-12-30", [*older, ("litert-lm-cpu", "v1.5.0", 40, 560)], run="0002", runs=4)
        self.results.session("2027-01-06", [*older, ("litert-lm-cpu", "v1.5.0", 40, 560)], run="0003", runs=4)
        self.assertIn("Still worse, as an earlier run said, with no newer version measured: 1</summary>", self.page())

    def test_one_session_on_a_lab_phones_processor_calls_nothing_and_is_told(self):
        """Past the limit of the place, down and up, for the subject and for another runtime; the second night calls it, as news."""
        for arm, old, new, prompt, said, called in (("litert-lm-cpu", "v1.4.0", "v1.5.0", 550.0, "45 % lower", "slower"), ("litert-lm-cpu", "v1.4.0", "v1.5.0", 1700.0, "70 % higher", "faster"),
                                                    ("llama.cpp", "b13000", "b13500", 550.0, "45 % lower", "slower"), ("llama.cpp", "b13000", "b13500", 1700.0, "70 % higher", "faster")):
            with self.subTest(arm=arm, said=said), tempfile.TemporaryDirectory() as folder:
                self.results = Results(folder)
                self.place(50.0, False)
                rows = [(arm, old, 100.0, 1000.0), (arm, new, 100.0, prompt)]
                self.results.session("2026-12-23", rows, run="0001")
                text, changes = self.digest("--subject", "litert-lm")
                self.assertEqual((changes["cells"], changes["tell"]), ([], True))
                self.assertEqual([(c["metric"], c["tell"], c["limit_pct"], c["why_open"]) for c in changes["open"]], [("prefill_tps", True, None, ["one session so far"])])
                self.assertIn(f"Not decided yet: {said} in one session; no session is planned.", text)
                self.assertNotRegex(text, "[Ss]lower|[Ff]aster")
                self.results.session("2026-12-24", rows, run="0002")
                self.assertEqual([(c["metric"], c["direction"], c["times"]) for c in self.digest("--subject", "litert-lm")[1]["cells"]], [("prefill_tps", called, 2)])

    def test_who_heard_of_one_session_on_a_lab_phone_hears_that_it_did_not_hold(self):
        for arm, old, new, prompt, head in (("litert-lm-cpu", "v1.4.0", "v1.5.0", 550.0, "45 % fall"), ("llama.cpp", "b13000", "b13500", 1700.0, "70 % rise")):
            with self.subTest(arm=arm), tempfile.TemporaryDirectory() as folder:
                self.results = Results(folder)
                self.place(50.0, False)
                for day, run, speed in (("2026-12-23", "0001", prompt), ("2026-12-24", "0002", 1000.0)):
                    self.results.session(day, [(arm, old, 100.0, 1000.0), (arm, new, 100.0, speed)], run=run)
                text, changes = self.digest("--subject", "litert-lm")
                self.assertEqual((changes["cells"], changes["open"], [(c["metric"], c["tell"]) for c in changes["back"]], changes["tell"]), ([], [], [("prefill_tps", True)], True))
                self.assertFalse(changes["back"][0]["was"]["called"])
                self.assertIn(f"Not confirmed: the {head} of 23 Dec did not come back. ", text)

    def test_of_two_sessions_that_disagree_the_newer_one_waits(self):
        """A fall of 8 % of another runtime is told to nobody, a rise of 70 % is."""
        self.place(50.0, False)
        for day, run, now, tell in (("2026-12-23", "0001", 92.0, False), ("2026-12-24", "0002", 170.0, True)):
            self.results.session(day, [("llama.cpp", "b13000", 100.0, 1000.0), ("llama.cpp", "b13500", now, 1000.0)], run=run)
            text, changes = self.digest("--subject", "litert-lm")
            self.assertEqual((changes["tell"], changes["back"]), (tell, []))
        self.assertEqual([c["why_open"] for c in changes["open"]], [["one session so far", "an earlier session showed the opposite"]])
        self.assertIn("Not decided yet: 70 % higher in one session", text)

    def test_a_fall_is_named_before_a_larger_rise_of_the_same_session(self):
        self.place(50.0, False)
        for day, run, now in (("2026-12-23", "0001", (300.0, 550.0)), ("2026-12-24", "0002", (100.0, 1000.0))):
            self.results.session(day, [("litert-lm-cpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-cpu", "v1.5.0", *now)], run=run)
            text = self.digest("--subject", "litert-lm")[0]
            if run == "0001":
                self.assertIn("Not decided yet: 45 % lower in one session; no session is planned. LiteRT-LM prompt speed ", text)
                self.assertIn(" 1 number moved the other way (LiteRT-LM 1).", text)
        self.assertIn("Not confirmed: the 45 % fall of 23 Dec did not come back. LiteRT-LM prompt speed ", text)
        self.assertIn(" The same goes for 1 number that had moved the other way (LiteRT-LM 1).", text)
        self.assertNotIn("like this", text)

    def test_one_session_elsewhere_still_calls_a_change_past_the_limit_of_the_place(self):
        self.place(50.0, False)
        self.results.session("2026-12-23", [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-gpu", "v1.5.0", 100.0, 550.0)], run="0001")
        self.assertEqual([(c["metric"], c["direction"], c["times"]) for c in self.digest()[1]["cells"]], [("prefill_tps", "slower", 1)])

    def test_a_phone_without_history_needs_a_second_night(self):
        """One night does not call what one version alone may do on that kind of place; two do, also within one UTC day."""
        self.place(50.0, False)
        rows = [("litert-lm-cpu", "v1.4.0", 20.0, 100.0), ("litert-lm-cpu", "v1.5.0", 20.0, 75.0)]
        self.results.session("2026-12-23", rows, run="0001", at="05:10")
        text, changes = self.digest()
        self.assertEqual(changes["cells"], [])
        self.assertEqual([(c["metric"], c["change_pct"]) for c in changes["open"]], [("prefill_tps", -25.0)])
        self.assertIn("Not decided yet: 25 % lower in one session; no session is planned. LiteRT-LM prompt speed with ", text)
        # a loss is held against the loss of that swing: from 150 down to 100
        self.assertEqual([c["limit_pct"] for c in changes["open"]], [33.3])
        self.assertIn("so a change counts only above 33 %, what the most restless", changes["open"][0]["why_open"][0])
        self.results.session("2026-12-23", rows, run="0002", at="16:10", tag="again")       # 11 hours later: the same night
        self.assertEqual(self.digest()[1]["cells"], [])
        self.results.session("2026-12-23", rows, run="0003", at="23:10", tag="late")        # 18 hours after the first
        text, changes = self.digest()
        self.assertEqual([(c["metric"], c["direction"], c["times"], c["limit_pct"]) for c in changes["cells"]], [("prefill_tps", "slower", 2, 3.0)])
        self.assertIn("25 % slower in prompt speed than v1.4.0", text)
        self.assertIn("measured side by side, in 2 sessions at least 12 hours apart.", text)

    def test_a_newer_session_that_shows_the_same_speed_takes_a_fall_back(self):
        rows = lambda new: [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-gpu", "v1.5.0", new, 1000.0)]
        said = []
        for day, new in (("20", 90.0), ("21", 90.0), ("22", 99.5), ("23", 90.0), ("24", 90.0)):
            self.results.session(f"2026-12-{day}", rows(new), run=f"00{day}")
            step, = (s for t in news.compute(records.read(self.results.path), "litert-lm")["tables"].values() for row in t
                     for line in row["cells"].values() for s in line["steps"]["decode_tps"])
            said.append((step["verdict"], step["times"], step["limit"]))
        self.assertEqual(said, [("slower", 1, 5.0), ("slower", 2, 3.0), ("small", 3, 5.0), ("slower", 1, 5.0), ("slower", 2, 3.0)])

    def test_two_nights_at_a_restless_place_have_to_pass_its_limit(self):
        """One version alone moves by a swing of 24 % there: 15 % lower on each of two nights is no change of the version, 30 % is one."""
        far = ["too small to tell: one version alone moves as far here"]
        for limit, speed, want in ((5.0, 85.0, ("slower", 3.0, [], 0)), (24.0, 85.0, ("open", 19.4, far, 0)), (24.0, 70.0, ("slower", 19.4, [], 0))):
            with self.subTest(limit=limit, speed=speed), tempfile.TemporaryDirectory() as folder:
                self.results = Results(folder)
                self.place(limit, True)
                for day in ("20", "22"):
                    self.results.session(f"2026-12-{day}", [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-gpu", "v1.5.0", speed, 1000.0)], run=f"00{day}")
                step, = (s for t in news.compute(records.read(self.results.path), "litert-lm")["tables"].values() for row in t
                         for line in row["cells"].values() for s in line["steps"]["decode_tps"])
                self.assertEqual((step["verdict"], round(step["limit"], 1), step["why"], step.get("waits", 0)), want)

    def test_what_a_restless_place_does_by_itself_is_told_as_that_and_not_as_no_change(self):
        """20 % lower after a session that showed the same speed, where one version alone moves by a swing of 50 %."""
        self.place(50.0, True)
        for day, run, new in (("2026-12-22", "0001", 100.0), ("2026-12-23", "0002", 80.0)):
            self.results.session(day, [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-gpu", "v1.5.0", new, 1000.0)], run=run)
        text, changes = self.digest()
        self.assertEqual((changes["cells"], changes["tell"], [c["why_open"] for c in changes["open"]]), ([], False, [[news.changed.RESTLESS_WORDS]]))
        self.assertIn("20 % lower; too small to tell: one version alone moves as far here.", text)

    def test_every_reader_calls_the_same_changes(self):
        """One made-up pair of versions through every program that says a word about two of them: the page and its text, ./bench versions, the numbers of a
        release on trial and the count of false alarms. None of them is handed a limit, so none can lack one."""
        import count_moves
        import release_road
        import versions
        # (the limit of the place, the newer version's speed against 100, runs a side, sessions, what each of them has to say)
        for limit, speed, runs, sessions, want in ((5.0, 70.0, 3, 1, "slower"), (5.0, 130.0, 3, 1, "faster"), (5.0, 96.0, 3, 1, ""), (5.0, 96.0, 3, 2, "slower"),
                                                   (24.0, 85.0, 3, 1, ""), (24.0, 85.0, 3, 2, ""), (24.0, 70.0, 3, 2, "slower"), (5.0, 100.0, 3, 2, ""),
                                                   (5.0, 92.0, 2, 1, ""), (5.0, 40.0, 2, 1, "slower")):
            with self.subTest(limit=limit, speed=speed, runs=runs, sessions=sessions), tempfile.TemporaryDirectory() as folder:
                self.results = Results(folder)
                self.place(limit, True)
                for n in range(sessions):
                    self.results.session(f"2026-12-{20 + 2 * n}", [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-gpu", "v1.5.0", speed, 1000.0)], run=f"{n:04d}", runs=runs)
                data = news.compute(records.read(self.results.path), "litert-lm")
                line, found = versions.verdicts(data["lines"], "v1.4.0", "v1.5.0")
                step = next(step for metric, _, step in found if metric == "decode_tps")
                said = {"page": step["verdict"] if step["verdict"] in news.CALLED else "", "versions": versions.in_words(line, "decode_tps", step),
                        "text": self.digest()[0].splitlines()[0], "road": self.on_the_road(release_road, line, folder)}
                self.assertEqual({who: next((w for w in news.CALLED if re.search(rf"\b{w}\b", words, re.I)), "") for who, words in said.items()}, dict.fromkeys(said, want), said)
                if sessions == 1 and runs >= news.changed.MIN_RUNS:
                    self.assertEqual(count_moves.changed.judged([(count_moves.MOMENT, *(news._side(p, "decode_tps") for p in (step["prev"], step["point"])))], limit)["sign"], {"slower": -1, "faster": 1, "": 0}[want])

    def on_the_road(self, release_road, line, folder):
        """The word about the reply speed in the sheet of a release on trial, from the sessions of a line that measured both versions."""
        road = release_road.Road.__new__(release_road.Road)
        road.show = lambda tip, path: json.dumps({"devices": {"s26": {"platform": "android", "display": "Galaxy S26"}}})
        both = news.measured_beside(line["every"], "v1.4.0", "v1.5.0", "decode_tps")
        runs = [(min(p["began"] for p in two), *({"prefill": None, "decode": news._side(p, "decode_tps")} for p in two)) for two in both]
        road.runs_beside = lambda rel, tip, platform: []
        road.pairs = lambda rel, tip, platform: {("s26", line["device"], line["arm"], line["repo"], line["file"], line["task"], "2048"): runs}
        road.first_and_last = lambda rel, tip, found: None
        road.show = lambda tip, path: None      # no schedule: no computer and no iPhone measures the release here
        rel = types.SimpleNamespace(request={"beside": {"phones": {"s26": {"lines": 1, "display": "Galaxy S26"}}}, "platforms": {}, "pinned": "v1.4.0"},
                                    request_dir=folder, runtime="LiteRT-LM", version="v1.5.0", save=lambda **_: None)
        road.numbers(rel, "")
        with open(os.path.join(folder, "NUMBERS.md"), encoding="utf-8") as fh:
            return re.search(r"\| decode \|.*\| ([^|]*) \|$", fh.read(), re.M)[1]

    def test_two_runs_of_a_new_version_call_only_a_large_fall(self):
        """And a large one after two nights, as every change between two days: one night can be the night's own, however far it lies."""
        few, once = "cannot tell: 3 and 2 runs, 3 a side are needed", "changed between two measurements, not confirmed"
        for decode, nights, called, why in ((85.0, 1, [], few), (85.0, 2, [], few), (40.0, 1, [], once), (40.0, 2, ["decode_tps"], "")):
            with self.subTest(decode=decode, nights=nights), tempfile.TemporaryDirectory() as folder:
                self.results = Results(folder)
                self.results.weeks(["v1.4.0"] * 6)
                for n in range(nights):
                    self.results.session(f"2026-11-{12 + n}", [("litert-lm-gpu", "v1.5.0", decode, 1000.0)], run=f"{7 + n:04d}", runs=2)
                text, changes = self.digest()
                self.assertEqual([[c["metric"] for c in changes[k]] for k in ("cells", "open")], [called, ["decode_tps"] if why else []], text)
                self.assertEqual([w.split(": 2026-")[0] for c in changes["open"] for w in c["why_open"]], [why] if why else [], text)

    def test_few_runs_are_held_against_the_limit_of_their_own_kind_of_machine(self):
        """40 % lower, a swing of 67 %, with two runs on a phone: only the phone's own limit says whether that is a change."""
        for phone, computer, called in ((20, 90, 1), (90, 20, 0)):
            with self.subTest(phone=phone), tempfile.TemporaryDirectory() as folder, unittest.mock.patch.object(
                    news.changed, "thin_limit", lambda platform, *_: phone if platform == "android" else computer):
                self.results = Results(folder)
                self.results.weeks(["v1.4.0"] * 6)
                for n in range(2):      # nights: one calls nothing between two days
                    self.results.session(f"2026-11-{12 + n}", [("litert-lm-gpu", "v1.5.0", 60.0, 1000.0)], run=f"{7 + n:04d}", runs=2)
                self.assertEqual(len(self.digest()[1]["cells"]), called)

    def test_one_night_over_midnight_is_one_night(self):
        self.place(50.0, True)
        rows = [("litert-lm-cpu", "v1.4.0", 20.0, 100.0), ("litert-lm-cpu", "v1.5.0", 20.0, 75.0)]
        self.results.session("2026-12-23", rows, run="0001", at="21:10")
        self.results.session("2026-12-24", rows, run="0002", at="03:10")
        text, changes = self.digest()
        self.assertEqual((changes["cells"], [c["times"] for c in changes["open"]]), ([], [1]))
        self.assertIn("Not decided yet: 25 % lower in 2 sessions less than 12 hours apart; no session is planned.", text)
        self.assertEqual(changes["open"][0]["why_open"], ["one session so far, too small to tell"])

    def test_one_night_decides_nothing_where_one_version_alone_has_doubled(self):
        self.place(120.0, True)
        rows = [("litert-lm-cpu", "v1.4.0", 20.0, 100.0), ("litert-lm-cpu", "v1.5.0", 20.0, 30.0)]
        self.results.session("2026-12-23", rows, run="0001")
        text, changes = self.digest()
        self.assertEqual((changes["cells"], [c["limit_pct"] for c in changes["open"]]), ([], [None]))
        self.assertIn("Not decided yet: 70 % lower in one session; no session is planned.", text)
        self.assertEqual(changes["open"][0]["why_open"], ["one session cannot judge this: one version alone has doubled or halved here"])
        self.results.session("2026-12-24", rows, run="0002")
        self.assertIn("70 % slower in prompt speed than v1.4.0", self.digest()[0])

    # made up: five runs of each version in turns, (decode, prompt speed), the first ones build the file cache. The prompt speed
    # falls by 30 %, decode rises by 6 %
    FELL = {"v1.4.0": [(30.0, 900.0), (40.4, 780.0), (40.6, 798.0), (39.6, 802.0), (39.0, 808.0)],
            "v1.5.0": [(44.0, 300.0), (42.8, 548.0), (42.7, 558.0), (42.3, 562.0), (41.4, 562.0)]}

    def test_another_library_on_the_cpu_is_told_beside_the_two_versions(self):
        """LiteRT-LM v0.21.0 chooses XNNPACK or YNNPACK by the model: a fall or a rise can come from that, and the page says the fact."""
        took = ["enable_ynnpack: auto", "Replacing 1921 out of 2091 node(s) with delegate (YNNPackDelegate) node, yielding 284 partitions for subgraph 2 (decode).",
                "Replacing 113 out of 312 node(s) with delegate (TfLiteXNNPackDelegate) node, yielding 226 partitions for subgraph 2 (decode)."]
        said = "The library that does the arithmetic on the CPU changed too: XNNPACK before, both (1,921 of 2,091 operations on YNNPACK) now."
        rows = [("litert-lm-cpu", "v0.19.0", 20.0, 100.0), ("litert-lm-cpu", "v0.21.0", 10.0, 50.0, {"backendRegistered": took}), ("llama.cpp", "b13500", 15.0, 120.0)]
        self.results.session("2026-12-23", rows, run="0001")
        text, page = self.digest()[0], self.page()
        self.assertIn(said, text)
        self.assertIn(f"<small>{said}</small>", page)
        self.assertIn("v0.19.0 → v0.21.0, another library on the CPU", page)
        self.assertIn("The library that does the arithmetic on the CPU: both (1,921 of 2,091 operations on YNNPACK).", page)
        self.assertRegex(page, r'<td class="left">v0\.19\.0<small>XNNPACK</small></td>')
        self.assertEqual(page.count("Each entry names which library did the arithmetic on the CPU: XNNPACK or its successor YNNPACK; LiteRT-LM chooses by model since v0.21.0."), 1)

    def test_another_library_is_told_before_a_verdict_too(self):
        said = "The library that does the arithmetic on the CPU changed too: XNNPACK before, YNNPACK now."
        took = {"backendRegistered": ["Replacing 2034 out of 2091 node(s) with delegate (YNNPackDelegate) node, yielding 59 partitions for subgraph 2 (decode)."]}
        self.results.session("2026-12-16", [("litert-lm-cpu", "v0.19.0", 20.0, 100.0)], run="0001")
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 10.0, 100.0, took)], run="0002")
        self.assertIn(f"50 % lower; too few repeats of one version to know how much this row varies. {said}", self.digest()[0])

    def test_another_library_is_told_while_a_second_night_is_missing(self):
        self.place(50.0, False)
        took = {"backendRegistered": ["Replacing 2034 out of 2091 node(s) with delegate (YNNPackDelegate) node, yielding 59 partitions for subgraph 2 (decode)."]}
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.19.0", 20.0, 100.0), ("litert-lm-cpu", "v0.21.0", 20.0, 75.0, took)], run="0001")
        self.assertRegex(self.digest()[0], r"Not decided yet: 25 % lower in one session; .* with v0\.21\.0\. The library that does the arithmetic on the CPU changed too: XNNPACK before, YNNPACK now\.")

    def test_another_library_is_told_beside_a_called_change_and_a_fall_of_the_first_answer(self):
        old, new = ({"backendRegistered": [f"Replacing 2034 out of 2091 node(s) with delegate ({name}) node, yielding 59 partitions for subgraph 2 (decode)."]}
                    for name in ("TfLiteXNNPackDelegate", "YNNPackDelegate"))
        said = r"\. The library that does the arithmetic on the CPU changed too: XNNPACK before, YNNPACK now\."
        self.place(20.0, True)
        self.assertRegex(self.beside((300, 200), (300, 200), old=old, new=new)[0], r"LiteRT-LM v1\.4\.0 is 33 % slower in prompt speed .*: 300 to 200 tokens per second, [^.]*" + said)
        self.results, self.night = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
        self.place(20.0, True)
        text = self.beside((300, 210), (300, 210), old={"later": 240, **old}, new={"later": 241, **new})[0]
        self.assertRegex(text, r"The first answer after the start is 30 % slower than before, .*: 300 with v1\.3\.0, 210 tokens per second with v1\.4\.0" + said)

    def test_the_library_is_told_after_what_else_is_said_of_the_number(self):
        """The other sentences say "it" of the speed. Behind the library's sentence they would say it of the library."""
        library = " The library that does the arithmetic on the CPU changed too: XNNPACK before, YNNPACK now."
        with unittest.mock.patch.object(digest, "_library", lambda c: library):
            for beside in (2, 3):       # not decided yet, then called slower
                self.course((60.0, 100.0, 60.0), beside=beside)
                self.assertIn(f". It had recovered on 8 Oct.{library}\n", self.text)
            self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
            self.assertIn(f"in 2 sessions at least 12 hours apart. On 9 Dec it was 40 %.{library}\n", self.weeks_of_two((60.0,), (94.0,))[0])
            self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
            self.weeks_of_two((60.0,), (60.0,))
            self.results.session("2026-12-23", [("litert-lm-gpu", "v1.5.0", 101.0, 1000)], run="0003")
            self.assertIn(f"and no session with both versions has decided it since.{library}\n", self.digest()[0])

    def test_a_library_that_stayed_or_is_not_known_is_no_change(self):
        rows = [("litert-lm-cpu", "v0.18.0", 20.0, 100.0), ("litert-lm-cpu", "v0.19.0", 10.0, 50.0)]
        self.results.session("2026-12-23", rows, run="0001", tag="known")
        self.assertNotIn("changed too", self.digest()[0] + self.page())
        self.results.session("2026-12-30", [("litert-lm-cpu", "v0.19.0", 20.0, 100.0), ("litert-lm-cpu", "v0.21.0", 10.0, 50.0)], run="0002")
        self.assertNotIn("changed too", self.digest()[0] + self.page())
        self.assertIn("The library that does the arithmetic on the CPU: not recorded.", self.page())
        # a later run of the same version and file kept its log: the engine chooses by the file, so the earlier run had YNNPACK on too
        took = {"backendRegistered": ["Replacing 2034 out of 2091 node(s) with delegate (YNNPackDelegate) node, yielding 59 partitions for subgraph 2 (decode)."]}
        self.results.session("2027-01-06", [("litert-lm-cpu", "v0.21.0", 10.0, 50.0, took)], run="0003")
        page = self.page()
        self.assertNotIn("The library that does the arithmetic on the CPU: not recorded.", page)
        self.assertIn("YNNPACK on, share not recorded", page)

    def test_the_gpu_has_no_word_about_the_library(self):
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 90, 900)], run="0001")
        self.assertNotRegex(self.page(), "XNNPACK|YNNPACK|library")

    def test_a_column_named_after_its_library_does_not_repeat_it(self):
        self.results.session("2026-12-23", [("litert-lm-cpu-xnnpack", "v0.21.0", 20, 100, {"backendRegistered": ["enable_ynnpack: 0"]}), ("llama.cpp", "b13500", 15, 120)],
                             run="0001")
        self.assertNotIn("<small>XNNPACK</small>", self.page().split("commands, runs and earlier numbers")[0])

    def pair(self, old=(100.0, 1000.0), new=(100.0, 750.0), arm="litert-lm-cpu", names=("v1.4.0", "v1.5.0"), more=({}, {}), day="2026-12-23", run="0001", **rest):
        self.results.session(day, [(arm, name, *speeds, options) for name, speeds, options in zip(names, (old, new), more)], run=run, **rest)

    def pair_that_fell(self, day="2026-12-23", run="0001", job=True, **more):
        first = 0 if job else 1
        self.pair(more=[{"each": each[first:]} for each in self.FELL.values()], day=day, run=run, runs=5 - first, job=job, **more)

    def lab_phone(self):
        """A phone's CPU at 1,024 tokens without a history of its own: the largest limits of other devices count."""
        for name, found in (("place_limit", lambda *where: 50.0 if where[-1] == "prefill" else 500.0), ("known", lambda *where: False)):
            patch = unittest.mock.patch.object(news.changed, name, found)
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_fall_that_only_a_second_night_can_decide_is_told_at_once(self):
        self.lab_phone()
        self.pair_that_fell()
        for given, planned in (((), "no session is planned"), (("--next", "2026-12-30"), "the next session is 30 December 2026"),
                               (("--next", "2026-12-24T09:05+09:00"), "the next session is 24 December 2026, 00:05 UTC")):
            text, changes = self.digest(*given)
            said = f"ot decided yet: 30 % lower in one session (4 of 4 pairs the same way); {planned}"
            self.assertTrue(text.startswith(f"N{said}. LiteRT-LM prompt speed with Qwen 3 0.6B"), text)
            self.assertIn("CPU: 800 with v1.4.0, 560 tokens per second with v1.5.0. 1 more number is not decided; the page says why.", text)
            self.assertEqual((changes["changed"], changes["cells"], changes["tell"], changes["next_session"]), (False, [], True, given[1] if given else None))
            fall, gain = changes["open"]
            self.assertEqual((fall["metric"], fall["change_pct"], fall["direction"], fall["worse"], fall["tell"], fall["said"]),
                             ("prefill_tps", -30.0, "lower", True, True, f"n{said}"))
            self.assertEqual((gain["metric"], gain["change_pct"], gain["direction"], gain["tell"], "said" in gain), ("decode_tps", 6.0, "higher", False, False))
            self.assertEqual((fall["pairs"], fall["why_open"]), ({"counted": 4, "formed": 5, "left_out": {"1": "a launch built the file cache"}},
                                                                ["4 of 4 pairs the same way, one session so far"]))
            page = self.page(*self.subject, *given)
            self.assertIn("<h3>Not decided yet, a second session is missing: 1</h3>", page)
            self.assertIn(f"n{said}</small>".replace(" %", "\u00a0%"), page)
            self.assertIn("Not decided: 1. More than 5 % apart", page)
            self.assertNotIn("Nothing changed", page)
            for shown in (text, page[page.index("Not decided yet"):page.index("Not decided: 1.")]):
                self.assertNotRegex(shown, "slower|Nothing changed|nothing changed|sitting")
        self.pair_that_fell("2026-12-24", "0002")
        text, changes = self.digest("--next", "2026-12-30")
        self.assertEqual((changes["changed"], changes["tell"], [c["direction"] for c in changes["cells"] if c["metric"] == "prefill_tps"]), (True, False, ["slower"]))
        self.assertNotIn("ot decided yet", text)
        self.assertNotIn("Not decided yet", self.page())

    def test_a_fall_after_a_session_with_too_few_runs(self):
        """The version is not new any more, and the first session decided nothing: the fall is told, and was seen in one session."""
        self.lab_phone()
        self.pair((50.0, 500.0), (53.0, 400.0), day="2026-12-16", runs=2)
        self.pair_that_fell(run="0002")
        text, changes = self.digest()
        self.assertEqual((changes["tell"], changes["new_versions"]), (True, []))
        self.assertIn("ot decided yet: 30 % lower in one session", text)
        self.assertNotIn("nothing changed", text)

    def test_on_a_lab_phone_two_nights_call_a_version_and_one_never_does(self):
        """Whatever the limit of the place: it is how far separate sessions lie apart, and the pairs of one job share that."""
        self.place(5.0, True)
        self.pair_that_fell(at="05:00")
        self.assertEqual(self.digest()[1]["cells"], [])
        self.pair_that_fell(run="0002", at="12:00", tag="again")            # seven hours later: the same night
        text, changes = self.digest()
        self.assertEqual((changes["cells"], changes["tell"]), ([], True))
        self.assertIn("Not decided yet: 30 % lower in 2 sessions less than 12 hours apart (4 of 4 pairs the same way)", text)
        self.pair_that_fell("2026-12-24", "0003", at="05:00")
        text, changes = self.digest()
        self.assertEqual([(c["metric"], c["direction"], c["change_pct"], c["times"], c["limit_pct"]) for c in changes["cells"]],
                         [("prefill_tps", "slower", -30.0, 2, 5.0), ("decode_tps", "faster", 6.0, 2, 5.0)])
        self.assertIn("30 % slower in prompt speed than v1.4.0", text)
        self.pair_that_fell("2026-12-25", "0004", at="05:00")
        self.assertEqual(self.digest()[1]["cells"], [])                    # seen before, so no news

    def test_on_a_phone_of_the_bench_pairs_decide_where_the_counts_say_so(self):
        """20 % lower in every pair, where two sessions of one version lie 60 % apart: told after one session, called after two. Without a
        limit for pairs, without the round in the records, or from a clock that is not free, nothing is called, and the page says why."""
        self.place(60.0, True)
        asked, limit, why = [], [15.0], []
        patch = unittest.mock.patch.object(news.changed, "turns_limit",
                                           lambda where, way, before: asked.append(where) or (limit[0] if where[-1] == "prefill" else None))
        patch.start()
        self.addCleanup(patch.stop)

        def cells(rounds=True, mhz=3600.0, again=(), arm="litert-lm-cpu"):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            out = []
            for day, run in (("2026-12-23", "0001"), ("2026-12-24", "0002")):
                self.pair((100.0, 1000.0), (100.0, 800.0), more=2 * (dict(start_mhz=mhz),), phone=OWN, day=day, run=run, rounds=rounds, again=again, arm=arm)
                changes = self.digest()[1]
                out.append((changes["tell"], [(c["metric"], c["direction"], c["change_pct"], c["limit_pct"]) for c in changes["cells"]]))
                why.append([c["why_open"][-1] for c in changes["open"]])
            return out
        self.assertEqual(cells(), [(True, []), (False, [("prefill_tps", "slower", -20.0, 13.0)])])
        self.assertIn(("SM-S942Q", "CPU", "LiteRT-LM", HEAD, "prefill"), asked)
        self.assertEqual(cells(arm="litert-lm-gpu"), [(True, []), (False, [("prefill_tps", "slower", -20.0, 13.0)])])
        del why[-2:]
        for again in ((1,), (2,), (1, 2, 3)):             # a launch that built the cache was started once more: the new one counts
            self.assertEqual(cells(again=again), [(True, []), (False, [("prefill_tps", "slower", -20.0, 13.0)])])
            self.assertEqual(self.digest()[1]["cells"][0]["pairs"].get("cache_built_between"), [n for n in again if n % 2] or None)
            del why[-2:]
        self.assertEqual([c for _, c in cells(rounds=False)], [[], []])
        self.assertEqual([c for _, c in cells(mhz=3400.0)], [[], []])
        limit[0] = None
        self.assertEqual([c for _, c in cells()], [[], []])
        self.assertEqual(why[0], ["Not decided yet: slower in 3 of 3 pairs, by 20.0 % in the middle one. One session so far; it takes two"])
        self.assertEqual(why[4], ["Not decided: no pair counts, and it takes 3"])
        self.assertEqual(why[-1], ["too small to tell: one version alone moves as far here. Compared session with session. Pairs of launches inside one "
                                   "session decide only after 5 sessions and 30 pairs of one version measured this way; so far 0 and 0"])

    def test_the_limit_for_pairs_is_counted_from_the_stored_records(self):
        """Five nights with eight launches of one version, then two that show a loss of 20 % in every pair. Without the nights nothing is called."""
        self.place(60.0, True)
        for history, want in ((5, [("prefill_tps", "slower")]), (4, [])):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            for night in range(history):
                self.results.session(f"2026-11-{10 + night}", [("litert-lm-cpu", "v1.4.0", 100.0, 1000.0)], run=f"h{night}", runs=9, tag="dashboard", phone=OWN, rounds=True)
            for day in ("2026-12-23", "2026-12-24"):
                self.pair((100.0, 1000.0), (100.0, 800.0), phone=OWN, day=day, run=day[-2:], tag="dashboard", rounds=True)
            self.results.summary()
            self.assertEqual([(c["metric"], c["direction"]) for c in self.digest()[1]["cells"]], want)

    def turns_on_the_bench(self, *nights, place=60.0, limit=None, lean=0, folders=None, shown=(1, 2), subject=()):
        """[(text, changes) of each night] with b2 beside b1 on a phone of the bench. nights: (day, how many percent b2 is off in each pair, options of a
        row, and of b2's alone). The level drifts from round to round, so the runs of the two overlap and only pairs can say anything. lean: how many
        pairs of launches of one version point one way besides those that do not; shown: the evenings on which one version has shown that they do not;
        folders: count_moves.folders' for this place. limit: the one for pairs of this place, or what gives it for the launches of a session."""
        at = lambda day, minute: news.changed.moment(f"2026-12-{day:02}T20:{minute:02}:00Z")      # noqa: E731
        pairs = [(at(day, i), way) for day in shown for i, way in enumerate((1, 1, -1, -1) * 3)] + [(at(2, 20 + i), (-1) ** i) for i in range(lean)]
        known = {("SM-S942Q", "reply 1"): dict(prefill=pairs, decode=pairs)}
        both = {("SM-S942Q", "CPU", "llama.cpp", "reply 1"): {speed: [(at(day, i), 1 + p / 100) for day, some in (folders or {}).items() for i, p in enumerate(some)]
                                                             for speed in ("prefill", "decode")}}
        self.place(place, True)
        self.subject = subject
        self.results, out, learn = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), [], news.changed.learn
        with unittest.mock.patch.object(news.changed, "pairs_limit", lambda launches, *where: limit(launches) if callable(limit) else limit), \
                unittest.mock.patch.object(news.changed, "learn", lambda *found: learn({}, known, both if folders else {})):
            for day, percents, *more in nights:
                old = [1000.0 * (1 + 0.25 * (i % 2)) for i in range(len(percents))]
                each = old, [v * (1 + p / 100) for v, p in zip(old, percents)]
                options = [dict(*more[:1], each=[(100.0, v) for v in some], **(more[1] if side and more[1:] else {})) for side, some in enumerate(each)]
                self.pair(arm="llama.cpp", names=("b1", "b2"), more=options, phone=OWN, day=f"2026-12-{day}", run=f"{day:04}", rounds=True, runs=len(percents))
                out.append(self.digest())
            self.steps = [step for line in news.compute(records.read(self.results.path))["lines"] for step in line["steps"]["prefill_tps"]]
        learn({})
        return out

    WORSE = [-10] * 4
    CALLED = "llama.cpp b2 is 10 % slower in prompt speed than b1 with Qwen 3 0.6B on the Galaxy S26, CPU: 1,125 to 1,012 tokens per second, measured side by side, in 2 sessions at least 12 hours apart, 10 % in the middle one of 8 pairs of launches."

    def test_on_a_phone_of_the_bench_the_directions_of_all_pairs_decide(self):
        """10 % slower in 4 of 4 pairs on two days, where the whole runs overlap: called on the second day, and said once. 4 % too, 3 % not."""
        nights = self.turns_on_the_bench((20, self.WORSE), (21, self.WORSE), (22, self.WORSE))
        self.assertEqual([[(c["metric"], c["direction"], c["change_pct"], c["limit_pct"], c["pairs"]["one_way"]) for c in changes["cells"]] for _, changes in nights],
                         [[], [("prefill_tps", "slower", -10.0, 3.0, 8)], []])
        self.assertIn("Slower: " + self.CALLED, nights[1][0])
        self.assertIn("so far 4 of 4 from one session", nights[0][1]["open"][0]["why_open"][0])
        self.assertIn("Still slower: " + self.CALLED.replace("in 2", "in 3").replace("of 8", "of 12"), nights[2][0])
        for percent, want in ((-4, ["slower"]), (4, ["faster"]), (-3, [])):
            self.assertEqual([c["direction"] for c in self.turns_on_the_bench(*((day, [percent] * 4) for day in (20, 21)))[1][1]["cells"]], want, percent)
            if want:
                self.assertIn("is also called where enough pairs of launches from two sessions point one way, the middle one by more than 3\u00a0%.", self.page())
                self.assertIn("own phones, launch beside launch: a change is also what 8 pairs of launches from two sessions at least 12 hours apart show", self.page())
        leans = self.turns_on_the_bench((20, self.WORSE), (21, self.WORSE), lean=30)[1][1]
        (why,), = [c["why_open"] for c in leans["open"]]        # the launches of one version lean: the directions say nothing, and are not promised either
        self.assertTrue(why.startswith("the runs of the two versions overlap in 2 of 2 sessions"))
        self.assertEqual((leans["cells"], "Pairs of launches decide once" in why), ([], False))

    def test_a_change_that_the_directions_called_is_not_taken_back_in_silence(self):
        better, own = [30] * 4, {"engineCommand": "/data/engines/b2/bin/llama.cpp -t 4"}
        fine, unlike = [-2, 2] * 2, [-5] * 8
        for nights, options, end in (
                ([(20, self.WORSE), (21, self.WORSE), (22, self.WORSE), (23, better), (24, better)], {},
                 "1,125 with b1, 1,462 tokens per second with b2; slower in 12 of 12 pairs of launches up to 22 December, but in none of the 8 since then; on 22 Dec it was 10 % slower"),
                ([(20, self.WORSE), (21, self.WORSE), (22, [-10, -10, 4]), (23, [4, 4])], {},
                 "no order: 10 of 13 pairs of launches point one way in four sessions, and it takes 12; on 21 Dec it was 10 % slower"),
                ([(20, self.WORSE, {}, own), (21, self.WORSE, {}, own), (23, self.WORSE, {}, own)], dict(folders={3: fine, 4: fine, 22: unlike, 23: unlike}),
                 "one version alone is not as fast from the folder that the newer one starts from; on 21 Dec it was 10 % slower"),
                ([(20, [-4] * 4, {}, own), (21, [-4] * 4, {}, own), (23, [-4] * 4, {}, own)], dict(folders={3: fine, 4: fine, 22: unlike, 23: unlike}),
                 "one version alone is not as fast from the folder that the newer one starts from; on 21 Dec it was 4 % slower")):
            with self.subTest(end):
                found = self.turns_on_the_bench(*nights, (nights[-1][0] + 1, *nights[-1][1:]), **options)
                self.assertEqual([len(changes["cells"]) for _, changes in found], [0, 1] + [0] * (len(nights) - 1))
                for text, changes in found[2:-2]:
                    self.assertEqual((len(changes["still"]), "Still slower: " in text), (1, True), text)
                text, changes = found[-2]
                self.assertEqual((len(changes["still"]), len(changes["back"])), (0, 1), text)
                self.assertRegex(text, "No longer (clearly )?slower: llama.cpp prompt speed with Qwen 3 0.6B on the Galaxy S26, CPU")
                self.assertIn(end, text)
                self.assertEqual(found[-1][1]["back"], [])          # said once

    def test_what_the_directions_took_back_does_not_return_by_another_reading(self):
        """The place gets a limit for pairs in between, so the older sessions are read run by run and the newer ones pair by pair. The newest one alone
        points the way of the old change, which its pairs together with those of the day before have just taken back."""
        nights = self.turns_on_the_bench((20, self.WORSE), (21, self.WORSE), (22, self.WORSE), (23, [10] * 4), (24, self.WORSE),
                                         limit=lambda launches: 8.0 if launches[0]["at"] > "2026-12-23" else None)
        self.assertEqual([[len(changes[k]) for k in ("cells", "still", "back")] for _, changes in nights], [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 1, 0], [0, 0, 1]])
        self.assertIn("slower in 12 of 12 pairs of launches up to 22 December, but in 4 of the 8 since then", nights[-1][0])

    def test_the_directions_hold_a_first_answer_only_against_a_first_one(self):
        """Two sessions of first answers after the start show a change like any other two; what was not timed on the same answer shows none."""
        first = [(day, self.WORSE, {"task": LONG, "cold": True}) for day in (20, 21)]
        self.assertIn("10 % slower in prompt speed of the first answer after the start than b1", self.turns_on_the_bench(*first)[1][0])
        with unittest.mock.patch.object(news, "_other_answer", lambda old, new, metric: True):
            changes = self.turns_on_the_bench(*first)[1][1]
        self.assertEqual((changes["cells"], [step["why"] for step in self.steps]), ([], [[news.OTHER_ANSWER]]))

    def test_the_percent_and_the_speeds_beside_it_say_the_same(self):
        """A session counts for less than all pairs together. A change that is called says what its percent is, and what is not called has the
        percent of the session whose speeds are shown."""
        text, changes = self.turns_on_the_bench((20, self.WORSE), (21, self.WORSE), (22, [-30] * 4))[-1]
        self.assertIn("b2 is 10 % slower in prompt speed than b1 with Qwen 3 0.6B on the Galaxy S26, CPU: 1,125 to 788 tokens per second, measured side by side, in 3 sessions "
                      "at least 12 hours apart, 10 % in the middle one of 12 pairs of launches.", text)
        text, changes = self.turns_on_the_bench((20, self.WORSE), (21, self.WORSE), (22, [8] * 4))[-1]
        self.assertEqual([(c["metric"], c["change_pct"], round(100 * (c["now"]["value"] / c["before"]["value"] - 1), 1)) for c in changes["back"]], [("prefill_tps", 8.0, 8.0)])
        self.assertIn("no order: 8 of 12 pairs of launches point one way in three sessions", text)

    def test_a_proof_after_the_second_session_makes_the_change_news_of_the_third(self):
        """The sessions begin at nine, and one version shows in the evening of the second day that its launches do not lean."""
        nights = self.turns_on_the_bench((20, self.WORSE), (21, self.WORSE), (22, self.WORSE), (23, self.WORSE), shown=(1, 21))
        self.assertEqual([(len(c["cells"]), len(c["still"])) for _, c in nights], [(0, 0), (0, 0), (1, 0), (0, 1)])
        self.assertIn("first this phone has to show that its launches do not point one way by themselves", nights[1][0].lower())
        self.assertIn("Slower: llama.cpp b2 is 10 % slower", nights[2][0])

    def test_pairs_that_wait_for_a_proof_are_not_nothing_changed(self):
        """Every pair is slower, and the phone has not shown yet that it can be trusted: by 4 %, and by 7 % in the middle one of all with 2 % in the last session."""
        for first, second, listed in ((-4, -4, []), (-12, -2, [("prefill_tps", -2.0)])):
            nights = self.turns_on_the_bench((20, [first] * 4), (21, [second] * 4), shown=(1,), subject=("--subject", "llama.cpp"))
            text, changes = nights[1]
            self.assertIn("no change is certain (", text)
            self.assertNotIn("nothing changed", text)
            self.assertEqual([(c["metric"], c["change_pct"]) for c in changes["open"]], listed)
            self.assertEqual([(step["verdict"], step["why"][0].split(", by")[0]) for step in self.steps], [("open", "not decided yet: slower in 8 of 8 pairs")])

    def test_a_session_with_unlike_options_takes_no_call_back(self):
        other = {"engineCommand": "./llama.cpp --fixture -t 6"}
        nights = self.turns_on_the_bench((20, self.WORSE), (21, self.WORSE), (22, self.WORSE, {}, other), (23, self.WORSE))
        self.assertEqual([(len(c["cells"]), len(c["still"]), len(c["back"])) for _, c in nights], [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 1, 0)])

    def test_a_call_by_a_limit_ends_where_the_directions_still_wait(self):
        """The two start from unlike folders, and nobody has checked them. The limit of the place calls 30 %, and the third session shows the same speed."""
        own = {"engineCommand": "/data/engines/b2/bin/llama.cpp --fixture -t 4"}
        nights = self.turns_on_the_bench((20, [-30] * 4, {}, own), (21, [-30] * 4, {}, own), (22, [-2] * 4, {}, own), (23, [-2] * 4, {}, own), limit=12.0)
        self.assertEqual([(len(c["cells"]), len(c["back"])) for _, c in nights], [(0, 0), (1, 0), (0, 1), (0, 0)])
        self.assertRegex(nights[2][0], "No longer (clearly )?slower: llama.cpp prompt speed with Qwen 3 0.6B on the Galaxy S26, CPU: 1,125 with b1, 1,102 tokens per second with b2")
        self.assertIn("on 21 Dec it was 30 % slower", nights[2][0])

    def test_the_directions_of_pairs_beside_what_the_sessions_say_one_by_one(self):
        """What either of them calls is called. After the last look at the directions a limit for pairs still can."""
        said = lambda nights: [([(c["direction"], c["change_pct"], c["times"], c["limit_pct"]) for c in changes["cells"]], len(changes["still"])) for _, changes in nights]      # noqa: E731
        worse, better = [-30] * 3, [30] * 3
        nights = self.turns_on_the_bench((20, better), (21, better[:2] + [-30]), (22, worse), (23, worse), (24, worse), limit=12.0)
        self.assertEqual(said(nights), [([], 0)] * 3 + [([("slower", -30.0, 2, 10.7)], 0), ([], 1)])
        self.assertEqual(said(self.turns_on_the_bench(*((day, [-30] * 4) for day in (20, 21, 22)), limit=12.0)), [([], 0), ([("slower", -30.0, 2, 3.0)], 0), ([], 1)])
        nights = self.turns_on_the_bench(*((day, self.WORSE) for day in (20, 21, 22)), (23, [30] * 3), (24, [30] * 3), limit=12.0)       # six later pairs take nothing back,
        self.assertEqual(said(nights)[3:], [([], 1), ([("faster", 30.0, 2, 12.0)], 0)])                                               # and two sessions call the opposite
        nights = self.turns_on_the_bench((20, self.WORSE), (21, [10] * 4), (22, self.WORSE), (23, [-30] * 4), limit=12.0)             # no order, and then a fall
        self.assertEqual([[(c["metric"], c["change_pct"]) for c in changes["open"]] for _, changes in nights[2:]], [[("prefill_tps", -10.0)], [("prefill_tps", -30.0)]])
        self.assertIn("Not decided yet: 30 % lower in one session (4 of 4 pairs the same way)", nights[3][0])
        new = {"engineCommand": "./llama.cpp -t 4 -ub 60"}              # another way of measuring counts its own pairs: until then what was called stands,
        nights = self.turns_on_the_bench((20, self.WORSE), (21, self.WORSE), (22, [-10, 4], new), (23, [0, 0, 0], new), limit=12.0)
        self.assertEqual([(len(c["cells"]), len(c["still"]), len(c["back"])) for _, c in nights], [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)])      # or until a session shows another word
        text, changes = self.turns_on_the_bench((20, self.WORSE), (21, self.WORSE), (22, [-30] * 4, new), limit=12.0)[-1]             # one that shows the same word
        self.assertEqual((len(changes["still"]), len(changes["open"]), len(changes["back"])), (1, 0, 0), text)

    def test_a_call_by_pairs_stands_without_a_limit_until_a_session_shows_the_same_speed(self):
        """The place has a limit for pairs until 25 December. The session after it still lies 20 % lower, the next one shows no change."""
        self.place(60.0, True)
        patch = unittest.mock.patch.object(news.changed, "turns_limit", lambda where, way, before: 15.0 if where[-1] == "prefill" and before.day < 25 else None)
        patch.start()
        self.addCleanup(patch.stop)
        seen = []
        for day, prompt in ((23, 800.0), (24, 800.0), (25, 800.0), (26, 1000.0), (27, 1000.0)):
            self.pair((100.0, 1000.0), (100.0, prompt), phone=OWN, day=f"2026-12-{day}", run=f"{day:04}", rounds=True)
            text, changes = self.digest()
            seen.append((changes["tell"], [c["metric"] for c in changes["cells"]], [(c["metric"], c["pairs"]) for c in changes["back"]], "in 2 sessions" in text or "Still slower" in text))
        self.assertEqual(seen, [(True, [], [], False), (False, ["prefill_tps"], [], True), (False, [], [], True), (True, [], [("prefill_tps", None)], False), (False, [], [], False)])

    def told(self, limits, ratios, place=20.0):
        """What is said after each session of a phone of the bench: the called changes, those taken back, whether somebody is told, and the
        calls that stand on the page, where a gain is only shown on its day. limits: L = the place has one for pairs at that session; ratios:
        the new version's speed, None = its pairs do not all point the same way."""
        self.place(place, True)
        self.results, out = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), []
        known = {f"2026-12-{1 + 2 * n:02}": limit for n, limit in enumerate(limits)}
        with unittest.mock.patch.object(news.changed, "turns_limit", lambda where, way, before: 10.0 if known.get(str(before.date())) == "L" else None):
            for n, (day, ratio) in enumerate(zip(known, ratios), 1):
                mixed = {} if ratio else {"each": [(100.0, 1300.0), (100.0, 800.0), (100.0, 1100.0)]}
                self.pair((100.0, 1000.0), (100.0, 1000.0 * (ratio or 1)), more=({}, mixed), phone=OWN, day=day, run=f"{n:04}", rounds=True)
                changes = self.digest()[1]
                stands = sorted(set(re.findall(r"(\d+)\u00a0% (slower|faster)", self.page())))
                out.append(([(c["direction"], abs(round(c["change_pct"]))) for c in changes["cells"]], len(changes["back"]), changes["tell"], stands))
        return out

    def test_a_place_that_loses_its_limit_for_pairs(self):
        """Two sessions 40 % slower, called by pairs; then three that are 40 % faster, read by their runs, by which one session is enough here.
        Whoever was told of the fall hears that it is over, beside what is told in its place."""
        slower, faster = ("40", "slower"), ("40", "faster")
        self.assertEqual(self.told("LL---", (0.6, 0.6, 1.4, 1.4, 1.4)), [
            ([], 0, True, []), ([("slower", 40)], 0, False, [slower]), ([("faster", 40)], 1, True, [faster, slower]), ([], 0, False, []), ([], 0, False, [])])

    def test_a_place_that_gets_a_limit_for_pairs(self):
        slower = [("40", "slower")]
        first = ([("slower", 40)], 0, False, slower)              # 40 % is more than this place needs for one session read by its runs
        self.assertEqual(self.told("-LL", (0.6, 0.6, 0.6)), [first, ([], 0, False, slower), ([], 0, True, slower)])      # by pairs, too, it takes two
        self.assertEqual(self.told("-LL", (0.6, 1.0, 1.0)), [first, ([], 1, True, []), ([], 0, False, [])])              # taken back, once
        self.assertEqual(self.told("-LL", (0.6, None, None)), [first] + 2 * [([], 0, False, slower)])                 # it stands while a session says nothing

    def test_a_newer_session_that_shows_the_same_speed_takes_a_lab_phones_fall_back(self):
        self.lab_phone()
        self.pair_that_fell()
        self.assertEqual(self.digest()[1]["back"], [])
        alike = [{"each": [(speed, prompt + turn % 2) for turn, (speed, prompt) in enumerate(self.FELL["v1.4.0"])]} for _ in range(2)]
        alike[1]["each"][3] = (39.5, 799.0)
        self.pair(more=alike, day="2026-12-24", run="0002", runs=5, job=True)
        text, changes = self.digest()
        # nobody was told of the 6 % in decode, so nobody has to hear that they are gone
        self.assertEqual((changes["changed"], changes["tell"], changes["open"], [c["metric"] for c in changes["back"]]), (False, True, [], ["prefill_tps"]))
        self.assertIn("Not confirmed: the 30 % fall of 23 Dec did not come back. LiteRT-LM prompt speed with Qwen 3 0.6B on the ", text)
        self.assertIn("An earlier run said it, and the last one does not show it any more: 1<", self.page())
        self.pair(more=alike, day="2026-12-25", run="0003", runs=5, job=True)
        text, changes = self.digest()
        self.assertEqual(changes["back"], [])                              # said once
        self.assertNotIn("Not confirmed", text)
        self.pair_that_fell("2026-12-26", "0004")
        text, changes = self.digest()
        self.assertEqual((changes["changed"], changes["tell"]), (False, True))       # the fall of the first night does not count again

    def test_a_first_session_calls_somebody_from_another_size_on_for_what_is_no_fall_of_the_subject(self):
        """A fall of the subject from 5 %, everything else from 20 %, up or down; the verdict is open for all of them alike."""
        for arm, names, moved, told, said in (("litert-lm-cpu", ("v1.4.0", "v1.5.0"), 0.88, True, "12 % lower"), ("litert-lm-cpu", ("v1.4.0", "v1.5.0"), 1.12, False, ""),
                                              ("litert-lm-cpu", ("v1.4.0", "v1.5.0"), 1.3, True, "30 % higher"), ("llama.cpp", ("b13000", "b13500"), 1.12, False, ""),
                                              ("llama.cpp", ("b13000", "b13500"), 1.3, True, "30 % higher"), ("llama.cpp", ("b13000", "b13500"), 0.88, False, ""),
                                              ("llama.cpp", ("b13000", "b13500"), 0.7, True, "30 % lower")):
            for job in (True, False):       # pair by pair on a lab phone's CPU, and by the runs elsewhere
                with self.subTest(arm=arm, moved=moved, job=job), tempfile.TemporaryDirectory() as scratch:
                    self.results = Results(scratch)
                    self.lab_phone()
                    old = [(50.0, 500.0 + n) for n in range(5)]
                    self.pair(arm=arm, names=names, more=[{"each": each} for each in (old, [(d, p * moved) for d, p in old])], runs=5, job=job)
                    text, changes = self.digest("--subject", "litert-lm")
                    self.assertEqual((changes["cells"], changes["tell"]), ([], told))
                    self.assertEqual([(c["metric"], c["tell"]) for c in changes["open"]], [("prefill_tps", told)])
                    pairs = " (4 of 4 pairs the same way)" if job else ""
                    self.assertEqual(f"Not decided yet: {said} in one session{pairs}; no session is planned." in text, told, text)
                    self.assertNotRegex(text, "[Ff]aster:|[Ss]lower:")

    def test_a_large_move_that_the_place_does_by_itself_calls_nobody(self):
        """30 % in one session, where one version alone moves by a swing of 50 %: only a fall of the subject is told."""
        self.place(50.0, True)
        for run, (arm, old, new, speed, told) in enumerate((("litert-lm-gpu", "v1.4.0", "v1.5.0", 130.0, False), ("llama.cpp-gpu", "b13000", "b13500", 130.0, False),
                                                            ("litert-lm-gpu", "v1.4.0", "v1.5.0", 70.0, True)), 1):
            with self.subTest(arm=arm, speed=speed), tempfile.TemporaryDirectory() as folder:
                self.results = Results(folder)
                self.results.session("2026-12-23", [(arm, old, 100.0, 1000.0), (arm, new, speed, 1000.0)], run=f"{run:04d}")
                changes = self.digest("--subject", "litert-lm")[1]
                self.assertEqual((changes["cells"], changes["tell"], [c["tell"] for c in changes["open"]]), ([], told, [told]))

    def test_what_got_worse_is_the_one_that_is_told_in_words(self):
        """Two numbers wait for a second night: a rise by 60 % and a fall by 30 %."""
        self.lab_phone()
        self.pair(more=[{"each": [(50.0 + n / 10, 500.0 + n) for n in range(5)]}, {"each": [(80.0 + n / 10, 350.0 + n) for n in range(5)]}], runs=5, job=True)
        text, changes = self.digest("--subject", "litert-lm")
        self.assertEqual([(c["metric"], c["tell"]) for c in changes["open"]], [("prefill_tps", True), ("decode_tps", True)])
        self.assertIn("Not decided yet: 30 % lower in one session (4 of 4 pairs the same way)", text)
        self.assertIn("1 number moved the other way (LiteRT-LM 1).", text)

    def test_on_a_lab_phone_first_answers_are_compared_pair_by_pair(self):
        self.lab_phone()
        for day, run, called in (("2026-12-23", "0001", []), ("2026-12-24", "0002", [("prefill_tps", "slower", "first"), ("decode_tps", "faster", "first")])):
            self.pair(more=[{"each": each, "cold": True, "task": LONG} for each in self.FELL.values()], day=day, run=run, runs=5, job=True)
            text, changes = self.digest()
            self.assertEqual([(c["metric"], c["direction"], c["answer"]) for c in changes["cells"]], called)
            self.assertEqual((changes["tell"], {c["why_open"][-1] for c in changes["open"]}), (not called, set() if called else {"4 of 4 pairs the same way, one session so far"}))
            self.assertEqual(bool(re.search("slower|faster than", text)), bool(called))

    def test_a_session_that_shows_the_opposite_is_not_decided_and_says_so(self):
        self.lab_phone()
        for day, run in (("2026-12-22", "0001"), ("2026-12-23", "0002")):
            self.pair_that_fell(day, run)
        self.assertEqual([c["direction"] for c in self.digest()[1]["cells"]], ["slower", "faster"])
        turned = [{"each": self.FELL[name]} for name in ("v1.5.0", "v1.4.0")]
        self.pair(more=turned, day="2026-12-24", run="0003", runs=5, job=True)
        changes = self.digest()[1]
        self.assertEqual((changes["cells"], [(c["metric"], c["tell"]) for c in changes["back"]]), ([], [("prefill_tps", True)]))      # the end of a rise is none to tell
        self.assertEqual([(c["metric"], c["direction"], c["why_open"][1]) for c in changes["open"]],
                         [("decode_tps", "lower", "an earlier session showed the opposite"), ("prefill_tps", "higher", "an earlier session showed the opposite")])

    def test_a_noisy_session_is_passed_over_and_its_numbers_are_not_shown(self):
        """Two sessions show a fall of 10 %, the third one's runs lie far apart in both directions around +6 %."""
        def session(day, run, new, spread=0.01):
            self.results.session(day, [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-gpu", "v1.5.0", new, 1000.0, {"spread": spread})], run=run)
        for day, run, new, spread in (("2026-12-21", "0001", 90.0, 0.01), ("2026-12-22", "0002", 90.0, 0.01), ("2026-12-23", "0003", 106.0, 0.3)):
            session(day, run, new, spread)
        text, changes = self.digest()
        self.assertEqual(changes["cells"], [])
        page = self.page()
        self.assertIn("Still worse, as an earlier run said, with no newer version measured: 1", page)
        self.assertRegex(page, "LiteRT-LM</b> 10.% slower")
        self.assertNotRegex(page + text, "6.% (faster|higher)")

    def test_a_fall_after_a_session_that_showed_the_same_is_seen_in_one_session(self):
        self.place(50.0, False)
        for day, run, new in (("2026-12-22", "0001", 100.0), ("2026-12-23", "0002", 80.0)):
            self.results.session(day, [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-gpu", "v1.5.0", new, 1000.0)], run=run)
        self.assertIn("Not decided yet: 20 % lower in one session;", self.digest()[0])
        self.results.session("2026-12-24", [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-gpu", "v1.5.0", 100.0, 1000.0)], run="0003")
        text, changes = self.digest()
        self.assertEqual((changes["tell"], [c["metric"] for c in changes["back"]]), (True, ["decode_tps"]))
        self.assertIn("Not confirmed: the 20 % fall of 23 Dec did not come back.", text)

    def two(self, day, new, runs=3, arm="litert-lm-gpu", **options):
        """One session of v1.4.0, which reads 100, and of v1.5.0 beside it."""
        self.results.session(f"2026-12-{day}", [(arm, "v1.4.0", 100.0, 1000.0, options.pop("old", {})), (arm, "v1.5.0", new, 1000.0, options)], run=f"00{day}", runs=runs)
        text, changes = self.digest()
        return text, {k: [(c["metric"], c["change_pct"], c["tell"]) for c in changes[k]] for k in ("open", "back")}, changes

    def test_a_fall_told_at_a_restless_place_is_answered(self):
        """20 % where one version alone moves by a swing of 50 %: no session has a word for it, and somebody was told of the first one."""
        self.place(50.0, True)
        self.assertEqual(self.two("09", 80.0)[1], {"open": [("decode_tps", -20.0, True)], "back": []})
        text, found, _ = self.two("16", 100.0)
        self.assertEqual(found, {"open": [], "back": [("decode_tps", 0.0, True)]})
        self.assertIn("Not confirmed: the 20 % fall of 9 Dec did not come back.", text)

    def test_a_fall_and_then_a_rise(self):
        """Whoever was told of the fall hears that it is over, and then of the rise, if that is large enough to tell anybody of."""
        for new, tell, back in ((130.0, True, [("decode_tps", 30.0, True)]), (110.0, False, [("decode_tps", 10.0, True)])):
            with self.subTest(new), tempfile.TemporaryDirectory() as folder:
                self.results = Results(folder)
                self.place(50.0, False)
                self.assertEqual(self.two("09", 70.0)[1], {"open": [("decode_tps", -30.0, True)], "back": []})
                text, found, changes = self.two("16", new)
                self.assertEqual((found["open"], found["back"]), ([("decode_tps", 30.0, True)] if tell else [], back))
                self.assertEqual({item["why_open"][-1] for item in changes["open"] + changes["back"]}, {"an earlier session showed the opposite"})
                self.assertRegex(text, r"Not confirmed: the 30 % fall of 9 Dec did not come back\. .*" + r"ot decided yet: 30 % higher in one session" * tell)
                self.assertEqual("ot decided yet: " in text, tell)
                self.page()

    def test_a_fall_that_waits_is_told_once(self):
        """The session after it says nothing, because its runs overlap: the fall is still open, and nobody is called a second time."""
        self.place(50.0, False)
        for day, new, options, tell in (("09", 70.0, {}, True), ("16", 88.0, {"old": {"each": [(70.0, 1000.0), (100.0, 1000.0), (102.0, 1000.0)]}}, False)):
            self.assertEqual(self.two(day, new, **options)[1], {"open": [("decode_tps", -30.0, tell)], "back": []})

    def test_nobody_reads_the_end_of_what_nobody_was_told(self):
        """Another runtime 8 % lower and then 10 % higher: both wait for a second session, and both are too small to call anybody."""
        self.place(50.0, False)
        for day, new in (("09", 92.0), ("16", 110.0)):
            self.results.session(f"2026-12-{day}", [("llama.cpp-gpu", "b13000", 100.0, 1000.0), ("llama.cpp-gpu", "b13500", new, 1000.0)], run=f"00{day}")
        changes = self.digest("--subject", "litert-lm")[1]
        self.assertEqual(([(c["change_pct"], c["tell"]) for c in changes["open"]], changes["back"]), ([(10.0, False)], []))
        self.assertNotIn("did not come back", self.page("--subject", "litert-lm"))

    def iphone(self, day, new, first="old", memory=900.0):
        rows = [("litert-lm", "v1.4.0", 100.0, 1000.0), ("litert-lm", "v1.5.0", 100.0, new, {"memory": memory})]
        self.results.session(f"2026-12-{day}", rows if first == "old" else rows[::-1], run=f"00{day}", phone=IPHONE)
        return self.digest("--next", "2026-12-30")

    def test_on_an_iphone_each_version_runs_first_before_a_speed_is_called(self):
        """It can be slower in the second of two starts."""
        why = ["v1.4.0 ran first; the other order is not measured yet"]
        for day, said in (("09", "one session"), ("16", "2 sessions")):
            text, changes = self.iphone(day, 700.0)
            self.assertEqual((changes["cells"], [(c["metric"], c["tell"], c["why_open"]) for c in changes["open"]]), ([], [("prefill_tps", True, why)]))
            self.assertIn(f"Not decided yet: 30 % lower in {said}; the next session is 30 December 2026.", text)
        text, changes = self.iphone("23", 700.0, first="new")
        self.assertEqual([(c["metric"], c["direction"], c["change_pct"]) for c in changes["cells"]], [("prefill_tps", "slower", -30.0)])

    def test_on_an_iphone_only_a_session_that_shows_the_change_brings_an_order(self):
        """Slower as the second one and equal as the first one: that is the start, not the version."""
        self.iphone("09", 700.0)
        self.iphone("16", 1000.0, first="new")
        changes = self.iphone("23", 700.0)[1]
        self.assertEqual((changes["cells"], {c["metric"] for c in changes["open"]}, changes["tell"]), ([], {"prefill_tps"}, True))

    def test_a_new_engine_for_every_pass_gives_no_memory_order_on_an_iphone(self):
        text, changes = self.iphone("09", 1000.0, memory=1200.0)
        self.assertEqual(changes["cells"], [])
        self.assertIn("with both versions a new engine was opened for each run", text)

    def test_the_order_does_not_matter_for_the_memory_of_an_iphone(self):
        # Both versions reuse one engine for the later passes. Either can run first.
        rows = [("litert-lm", version, 100.0, 1000.0, {"memory": memory, "way": judge.prompt_clock.ONE_ENGINE})
                for version, memory in (("v1.4.0", 900.0), ("v1.5.0", 1200.0))]
        self.results.session("2026-12-09", rows, run="0009", phone=IPHONE)
        changes = self.digest("--next", "2026-12-30")[1]
        self.assertEqual([(c["metric"], c["direction"]) for c in changes["cells"]], [("mem_peak_mb", "more memory")])

    def test_on_a_lab_phone_a_first_answer_is_not_held_against_a_later_one(self):
        self.lab_phone()
        real = judge.pass_state
        with unittest.mock.patch.object(judge, "pass_state", lambda r: judge.FULL_PASS if r["engine_version"] == "v1.4.0" else real(r)):
            for day, run in (("2026-12-23", "0001"), ("2026-12-24", "0002")):
                self.pair(more=[{"each": each, "cold": True, "task": LONG} for each in self.FELL.values()], day=day, run=run, runs=5, job=True)
                changes = self.digest()[1]
                self.assertEqual((changes["cells"], changes["tell"], {tuple(c["why_open"]) for c in changes["open"]}), ([], False, {(news.OTHER_ANSWER,)}))

    def test_a_session_with_too_few_pairs_does_not_count(self):
        """Four launches a side, the first builds the cache, and in one more pair the clocks differ: two pairs are left."""
        self.lab_phone()
        low = {"each": [(speed, prompt, self.clock(3000 if turn == 2 else 2800)) for turn, (speed, prompt) in enumerate(self.FELL["v1.5.0"])]}
        high = {"each": [(speed, prompt, self.clock(2800)) for speed, prompt in self.FELL["v1.4.0"]]}
        for day, run in (("2026-12-23", "0001"), ("2026-12-24", "0002")):
            self.pair(more=(high, low), day=day, run=run, runs=4, job=True)
            text, changes = self.digest()
            self.assertEqual((changes["changed"], changes["tell"]), (False, False))
            self.assertIn("lower; too few pairs: 2 of 4 pairs of launches count, 2 were taken out, and it takes 3.", text)
            self.assertEqual(changes["open"][0]["pairs"]["left_out"], {"1": "a launch built the file cache", "3": "the clocks at the start were 5.0 points apart"})

    def nights(self, *falls):
        """One session a day on a lab phone's processor. falls: (percent, True = the launches ran in turns, the noise of the new version:
        "" none, "wild" every other run far above the older one; runs that count one by one lie close together) -> what the text of each day says of the prompt speed."""
        self.lab_phone()
        said = []
        for i, (fall, job, noise) in enumerate(falls):
            old = [(40.0, p) for p in ((900.0, 1000.0, 800.0, 1010.0, 900.0) if job else (900.0, 910.0, 905.0, 915.0, 900.0))]
            new = [(d, round(p * (1.6 if noise and n % 2 else 1 - fall / 100) + 1, 1)) for n, (d, p) in enumerate(old)]
            self.pair(more=[{"each": old}, {"each": new}], day=f"2026-12-{10 + i}", run=f"000{i + 1}", runs=5, job=job)
            changes = self.digest()[1]
            said.append({k: [(round(c["change_pct"]), c.get("tell")) for c in changes[k] if c["metric"] == "prefill_tps"] for k in ("cells", "still", "back", "open")})
        return [{k: v for k, v in one.items() if v} for one in said]

    def test_what_was_told_is_answered_by_a_session_measured_in_another_way(self):
        """A fall of 30 % that somebody heard of ends in words, whichever way each of the two sessions was measured."""
        for turns in (True, False):
            with self.subTest(turns_first=turns):
                self.setUp()
                self.assertEqual(self.nights((30, turns, ""), (0, not turns, ""), (0, not turns, "")), [{"open": [(-30, True)]}, {"back": [(0, True)]}, {}])

    def test_a_called_fall_stands_when_the_way_of_measuring_changes(self):
        """It is told once, not again by the first or the second session of the new way; and the new way can take it back."""
        for turns in (True, False):
            with self.subTest(turns_first=turns):
                self.setUp()
                told = self.nights((30, turns, ""), (30, turns, ""), (30, not turns, ""), (30, not turns, ""), (0, not turns, ""))
                self.assertEqual([sorted(one) for one in told], [["open"], ["cells"], ["still"], ["still"], ["back"]])

    def test_whoever_was_told_of_a_fall_hears_that_it_is_over_on_every_machine(self):
        """The next session shows a rise in its place. On a rented phone's processor both wait for a second session; on its GPU and on a Mac one session calls them."""
        mac = dict(phone={"modelIdentifier": "Mac16,9", "systemName": "macOS", "systemVersion": "27.0 (26A1)", "ddp": None}, platform="mac", device="m4max", device_name="Mac Studio",
                   device_identifier="Mac16,9")
        for arm, job, machine, rise in (("litert-lm-cpu", True, {}, "ot decided yet: 30 % higher in one session"), ("litert-lm-gpu", False, {}, "Faster: LiteRT-LM v1.5.0 is 30 % faster"),
                                        ("litert-lm", False, mac, "Faster: LiteRT-LM v1.5.0 is 30 % faster")):
            with self.subTest(arm):
                self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
                for day, speed in (("2026-12-16", 70.0), ("2026-12-23", 130.0), ("2026-12-30", 100.0)):
                    self.results.session(day, [(arm, "v1.4.0", 100.0, 1000.0), (arm, "v1.5.0", speed, 1000.0)], run=day[5:].replace("-", ""), runs=5 if job else 3, job=job, **machine)
                    text, changes = self.digest()
                    self.assertTrue(changes["tell"] or changes["changed"], text)
                    if speed == 130.0:
                        self.assertRegex(text.replace("\n", " "), r"Not confirmed: the 30 % fall of 16 Dec did not come back\. LiteRT-LM decode with .*" + rise)
                        self.assertEqual([c["metric"] for c in changes["back"] if c["tell"]], ["decode_tps"])
                    self.assertEqual("fall of 16 Dec did not come back" in text, speed == 130.0, "said once: " + text)

    def test_a_fall_that_is_over_stands_before_one_that_waits(self):
        """One session takes the fall of the reply speed back and shows a new one of the prompt speed. Whoever was told of the first hears first that it is over."""
        for day, reply, prompt in (("2026-12-16", 70.0, 1000.0), ("2026-12-23", 100.0, 700.0)):
            self.results.session(day, [("litert-lm-cpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-cpu", "v1.5.0", reply, prompt)], run=day[5:].replace("-", ""), runs=5, job=True)
            text, _ = self.digest()
        over, waits = text.find("Not confirmed: the 30 % fall of 16 Dec did not come back."), text.find("ot decided yet: 30 % lower")
        self.assertTrue(-1 < over < waits, text)

    def test_the_words_at_a_point_are_those_of_its_pairs(self):
        """Launches in turns are read pair by pair: the middle pair says how much, and not the middle values of the two sides."""
        mark = {"verdict": "slower", "prev_value": 100.0, "value": 95.0, "beside": True, "prev_engine": "v1.4.0"}
        self.assertEqual(page_module.change_lines(mark), ["5 % slower than v1.4.0"])
        self.assertEqual(page_module.change_lines({**mark, "ratio": 0.9}), ["10 % slower than v1.4.0"])

    def test_the_exact_rule_has_the_numbers_of_both_kinds_of_comparison(self):
        """Two versions in one session and on different days: the page names each limit as scripts/changed.py has it."""
        changed, rule = standings.changed, " ".join(page_module.rule_sentences())
        for said in (f"{changed.MORE_NIGHTS:g} % on each of them", f"over {changed.RESTLESS:g} %", f"from {changed.JUMP:g} % on", f"at least {changed.NEW_NIGHT} hours apart",
                     f"the newest {changed.COUNTED[changed.NIGHTS_READ]} nights of the one", f"{changed.COUNTED[changed.NIGHTS_EACH]} nights or more on each side",
                     "such pairs, all the same way", f"With fewer runs than {changed.MIN_RUNS} a side", "A session with both versions side by side decides it, too."):
            self.assertIn(said, rule)

    def test_a_rise_after_a_called_fall_is_told_in_the_new_way(self):
        told = self.nights((30, True, ""), (30, True, ""), (-40, False, ""), (-40, False, ""))
        self.assertEqual([sorted(one) for one in told], [["open"], ["cells"], ["back", "open"], ["cells"]])
        self.assertEqual((told[2]["open"], told[3]["cells"][0][0]), ([(40, True)], 40))

    def test_a_session_of_another_way_that_says_nothing_is_passed_over(self):
        """Every other run far above the older version: the session says nothing, and the fall stays called."""
        for turns in (True, False):
            with self.subTest(turns_first=turns):
                self.setUp()
                self.assertEqual([sorted(one) for one in self.nights((30, turns, ""), (30, turns, ""), (30, not turns, "wild"))], [["open"], ["cells"], ["still"]])

    def test_a_session_that_says_nothing_does_not_hide_what_was_told(self):
        """Its pairs of launches point both ways. The session after it, which shows the same speed, answers the first one."""
        for turns in (True, False):
            with self.subTest(turns_last=turns):
                self.setUp()
                self.assertEqual([sorted(one) for one in self.nights((30, True, ""), (30, True, "wild"), (0, turns, ""))], [["open"], ["open"], ["back"]])

    def test_the_newest_session_that_says_anything_has_the_word_and_not_the_newest_way(self):
        """A third session that says nothing leaves the word to the second one, which showed the same speed. And the way that began first
        can have the newest word."""
        for falls, told in ((((30, True, ""), (0, False, ""), (30, True, "wild")), [["open"], ["back"], []]),
                            (((30, False, ""), (0, True, ""), (30, False, "wild")), [["open"], ["back"], []]),
                            (((30, True, ""), (30, False, ""), (0, True, "")), [["open"], ["open"], ["back"]])):
            with self.subTest(told=told):
                self.setUp()
                self.assertEqual([sorted(one) for one in self.nights(*falls)], told)

    def test_what_is_taken_back_is_named_by_the_middle_pair(self):
        """Four pairs that count, three of them 30 % lower and one 50 %: the middle values of the two sides lie 41 % apart."""
        self.lab_phone()
        old, new = [(40.0, p) for p in (900.0, 1000.0, 800.0, 600.0, 900.0)], [(40.0, p) for p in (300.0, 700.0, 560.0, 420.0, 450.0)]
        self.pair(more=[{"each": old}, {"each": new}], runs=5, job=True)
        self.assertIn("Not decided yet: 30 % lower in one session (4 of 4 pairs the same way)", self.digest()[0])
        self.pair(more=[{"each": old}, {"each": [(d, p + 1) for d, p in old]}], day="2026-12-24", run="0002", runs=5, job=True)
        self.assertIn("Not confirmed: the 30 % fall of 23 Dec did not come back.", self.digest()[0])

    @staticmethod
    def clock(mhz):
        return {"policy6": {"start": mhz, "min": 1700, "hw": 4000, "cpus": "6-7"}}

    # made up: two versions in turns while the clock limit of the phone's CPU sinks for both. At the start it is the same in turns
    # 1, 2 and 4, and 5 points apart in turn 3. (decode, prompt speed, limit in MHz of 4000)
    SANK = {"v1.4.0": [(25.0, 250.0, 2800), (25.1, 251.0, 2800), (25.2, 252.0, 2000), (24.9, 250.5, 1800)],
            "v1.5.0": [(27.5, 300.0, 2800), (27.0, 303.0, 2800), (27.6, 301.0, 2200), (27.7, 300.5, 1800)]}

    def test_the_clock_sank_for_both_versions(self):
        """In a device-lab job the clocks are compared pair by pair, so the second night decides. Without the job's records they are
        compared over all runs, and no number of nights does; the sentence must not say that the clock was lower for one of them."""
        self.lab_phone()
        sides = [{"each": [(1.0, 1.0, self.clock(2800)), *((decode, prompt, self.clock(mhz)) for decode, prompt, mhz in runs)]} for runs in self.SANK.values()]
        not_alike = "20 % higher; the CPU clock at the start was not the same in all runs"
        for job, wanted in ((True, [([], "20 % higher; 3 of 3 pairs the same way, one session so far"), (["faster"], "faster in prompt speed than v1.4.0")]),
                            (False, [([], not_alike)] * 2)):
            with self.subTest(job=job), tempfile.TemporaryDirectory() as scratch:
                self.results = Results(scratch)
                rows = sides if job else [{"each": side["each"][1:]} for side in sides]
                for night, (day, (called, words)) in enumerate(zip(("2026-12-23", "2026-12-24"), wanted), 1):
                    self.pair(names=tuple(self.SANK), more=rows, day=day, run=f"{night:04d}", runs=5 if job else 4, job=job)
                    text, changes = self.digest()
                    self.assertEqual(([c["direction"] for c in changes["cells"] if c["metric"] == "prefill_tps"], changes["tell"]), (called, False))
                    self.assertIn(words, text)

    def test_a_large_fall_of_another_runtime_waits_for_a_second_session(self):
        self.lab_phone()
        self.pair(arm="llama.cpp", names=("b13000", "b13500"))
        text, changes = self.digest("--next", "2026-12-30")
        self.assertTrue(changes["tell"])
        self.assertEqual([(c["tell"], c["said"]) for c in changes["open"]],
                         [(True, "not decided yet: 25 % lower in one session; the next session is 30 December 2026")])
        self.assertIn("Not decided yet: 25 % lower in one session; the next session is 30 December 2026.", text)
        self.assertIn("a second session is missing", self.page())
        self.assertNotRegex(text, "slower")

    def test_what_is_open_for_another_reason_keeps_its_sentence(self):
        two = {"spread": 0.002}, {"spread": 0.002}
        for what, build, sentence in (
                ("the runs overlap", lambda: self.pair(more=({"spread": 0.4}, {"spread": 0.4})), "25 % lower; the runs of the two versions overlap."),
                ("under 5 %", lambda: self.pair(new=(100, 951), more=two), ""),
                ("the good direction", lambda: self.pair((25, 250), (25, 300), more=two), "20 % higher; one session so far; not enough history on this device yet"),
                ("two runs a side", lambda: self.pair(runs=2), "25 % lower; cannot tell: 2 runs a side, 3 are needed"),
                ("the clock stood lower", lambda: self.pair(more=({}, {"start_mhz": 2900.0})), "25 % lower; the CPU clock at the start was not the same in all runs"),
                ("another runtime fell a little", lambda: self.pair(new=(100, 850), arm="llama.cpp", names=("b13000", "b13500")), "15 % lower; one session so far; not enough history on this device yet"),
                ("two sessions", lambda: (self.results.session("2026-12-16", [("litert-lm-cpu", "v1.4.0", 100, 1000)], run="0001"),
                                          self.results.session("2026-12-23", [("litert-lm-cpu", "v1.5.0", 100, 750)], run="0002")), None)):
            with self.subTest(what), tempfile.TemporaryDirectory() as scratch:
                self.results = Results(scratch)
                self.lab_phone()
                build()
                text, changes = self.digest("--next", "2026-12-30")
                self.assertEqual((changes["tell"], [c for c in changes["open"] if c["tell"] or "said" in c]), (False, []))
                self.assertNotIn("ot decided yet:", text)
                self.assertNotIn("a second session is missing", self.page())
                if sentence is not None:
                    self.assertEqual("Not decided: " in text, bool(sentence), text)
                    self.assertIn(sentence, text)
                self.assertNotRegex(text, "slower")

    def test_a_fall_that_waits_is_among_the_five_lines(self):
        """However much else there is to say: a change for the worse and one for the better, what cannot be compared, versions, gaps, a link."""
        import digest
        self.lab_phone()
        self.pair_that_fell()
        lines = {"change_line": lambda data, items, word: f"[{word}]", "unlike_line": lambda data, same=False: "" if same else "[unlike]", "versions": lambda data: "[versions]",
                 "not_run": lambda data: "[missing]", "by_runtime": lambda data, items: "[names]"}
        with unittest.mock.patch.multiple(digest, **lines):
            text = self.digest("--link", "[link]")[0]
        for part in ("[worse]", "[better]" if "[better]" in text else "got better", "Not decided yet: 30 % lower", "[unlike]", "[versions]", "[missing]", "[link]"):
            self.assertIn(part, text)

    def test_when_the_next_session_is_must_be_a_day_or_a_time_with_its_zone(self):
        self.pair_that_fell()
        for wrong in ("tomorrow", "2026-13-01", "2026-12-30T09:05"):
            with self.assertRaises(SystemExit) as end, contextlib.redirect_stderr(io.StringIO()):
                history.main(["digest", "--results", self.results.path, "--next", wrong])
            self.assertEqual(end.exception.code, 2)

    def test_the_next_session_of_one_sitting(self):
        """Phones may be measured on days of their own: a number names the next session of the sitting it comes from."""
        self.pair_that_fell()
        sitting = "2026-12-23-cloud-week-m1q-36-android"
        for given, planned in ((f"{sitting}=2026-12-28", "the next session is 28 December 2026"), (f"{sitting}=", "no session is planned"),
                               ("another=2026-12-28", "the next session is 30 December 2026")):
            text, changes = self.digest("--next", "2026-12-30", "--next-of", given)
            self.assertEqual((changes["open"][0]["now"]["sitting"], changes["next_session"]), (sitting, "2026-12-30"))
            for where in (text, changes["open"][0]["said"], self.page("--next", "2026-12-30", "--next-of", given)):
                self.assertIn(planned, where)
        for wrong in (sitting, "=2026-12-28", f"{sitting}=tomorrow"):
            with self.assertRaises(SystemExit) as end, contextlib.redirect_stderr(io.StringIO()):
                history.main(["digest", "--results", self.results.path, "--next-of", wrong])
            self.assertEqual(end.exception.code, 2)

    def test_a_pair_stays_one_when_the_new_version_runs_again_that_night(self):
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.20.0", 100, 1000), ("litert-lm-gpu", "v0.21.0", 80, 1000)], run="0001")
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 81, 1000)], run="0001", at="14:00", tag="alone")
        cells = self.digest()[1]["cells"]
        self.assertEqual([(c["direction"], c["measured"], c["now"]["value"]) for c in cells], [("slower", "side by side", 80)])
        self.assertIn("20\u00a0% vs v0.20.0", self.page())

    def test_a_lab_phones_cpu_is_compared_across_sittings_only_under_one_ceiling(self):
        def week(day, version, decode, mhz, run):
            self.results.session(day, [("litert-lm-cpu", version, decode, 100, {"start_mhz": mhz})], run=run)
        for n in range(6):
            week(f"2026-11-{n * 4 + 1:02d}", "v0.20.0", 100, 2600.0, f"{n + 1:04d}")
        week("2026-11-26", "v0.21.0", 60, 1500.0, "0007")            # another ceiling: nothing to compare with
        changes = self.digest()[1]
        self.assertEqual((changes["cells"], changes["open"]), ([], []))
        week("2026-11-30", "v0.21.0", 80, 2600.0, "0008")
        self.assertEqual((self.digest()[1]["cells"], len(self.digest()[1]["open"])), ([], 1))
        week("2026-12-04", "v0.21.0", 80, 2600.0, "0009")
        self.assertEqual([(c["direction"], c["change_pct"]) for c in self.digest()[1]["cells"] if c["metric"] == "decode_tps"], [("lower", -20.0)])

    def test_a_fall_of_the_clock_is_not_told_as_the_versions_doing(self):
        """The new version ran under a lower ceiling than the one before it. That is said, and no older version that happened to
        run under the same ceiling takes its place."""
        def week(n, version, decode, mhz):
            self.results.session(f"2026-{10 + n // 4}-{1 + 7 * (n % 4):02d}", [("litert-lm-cpu", version, decode, 10 * decode, {"start_mhz": mhz})],
                                 run=f"{n + 1:04d}")
        for n in range(5):
            week(n, "v0.19.0", 70, 2600.0)
        for n in range(5, 10):
            week(n, "v0.20.0", 100, 3600.0)
        week(10, "v0.21.0", 92, 2600.0)
        text, changes = self.digest()
        self.assertEqual((changes["cells"], changes["open"]), ([], []))
        self.assertEqual({(c["before"]["version"], c["now"]["version"], *c["why_open"]) for c in changes["not_comparable"]},
                         {("v0.20.0", "v0.21.0", "the phone's CPU clock stood lower")})
        self.assertIn("Not comparable with v0.20.0: LiteRT-LM v0.21.0 on the Galaxy S26 (cloud), CPU, 3 numbers: the phone's CPU clock stood lower.", text)
        page = self.page()
        self.assertIn("Not comparable with v0.20.0: LiteRT-LM v0.21.0 on the Galaxy S26 (cloud), CPU: the phone&#x27;s CPU clock stood lower. "
                                    "3 numbers: Qwen3-0.6B.", page)
        self.assertIn("<h3>Not comparable with the version before: 3</h3>", page)
        for words in ("v0.19.0", "igher", "nothing changed"):
            self.assertNotIn(words, text)
        self.assertNotIn("othing changed", page)
        # an older version is measured there too, with another file: the newest version still comes first
        self.results.session("2026-12-15", [("litert-lm-gpu", "v0.18.0", 90, 900, {"sha": "a" * 64})], run="0010b", tag="gpu")
        self.results.session("2026-12-16", [("litert-lm-gpu", "v0.19.0", 90, 900, {"sha": "b" * 64}), ("litert-lm-cpu", "v0.21.0", 92, 920, {"start_mhz": 2600.0})],
                             run="0011b", tag="both")
        self.assertIn("Not comparable with v0.20.0: LiteRT-LM v0.21.0 on the Galaxy S26 (cloud), CPU, 3 numbers: the phone's CPU clock stood lower. "
                      "The same goes for 3 more numbers; the page says why.", self.digest()[0])
        week(11, "v0.21.0", 100, 3600.0)      # under the old ceiling again: now the two can be compared
        text, changes = self.digest()
        self.assertEqual((changes["cells"], changes["not_comparable"]), ([], []))
        self.assertIn("nothing changed (3 comparisons with an older version).", text)

    def test_a_new_version_with_another_model_file_is_not_called_unchanged(self):
        self.results.session("2026-12-16", [("litert-lm-gpu", "v0.20.0", 100, 1000, {"sha": "a" * 64})], run="0001")
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 80, 1000, {"sha": "b" * 64})], run="0002")
        text = self.digest()[0]
        self.assertIn("Not comparable with v0.20.0: LiteRT-LM v0.21.0 on the Galaxy S26 (cloud), GPU, 3 numbers: the model file is another one; "
                      "what differs is not known.", text)
        self.assertNotIn("nothing changed", text)
        self.assertEqual(re.findall(r'<path d="M[^z"]*" fill="none"', self.page()), [])      # and no line joins the two in the chart
        self.results.session("2026-12-30", [("litert-lm-gpu", "v0.21.0", 80, 1000, {"sha": "b" * 64})], run="0003")
        self.assertNotIn("Not comparable", self.digest()[0])       # it stays another file: said once in the text
        self.assertIn("Not comparable with v0.20.0", self.page())

    def test_what_was_not_compared_is_one_line_with_a_table(self):
        """The tables stand first; each comparison that was not made, comes after them."""
        self.results.session("2026-12-02", [("litert-lm-cpu", "v1.4.0", 20, 200, {"sha": "a" * 64})], run="0001")
        self.results.session("2026-12-09", [("litert-lm-gpu", version, 100, 1000) for version in ("v1.4.0", "v1.5.0")] + [("litert-lm-cpu", "v1.5.0", 20, 200, {"sha": "b" * 64})], run="0002")
        section = self.page().split('<section id="changed">')[1].split("</section>")[0]
        self.assertIn("<h3>Not comparable: 3 numbers with the version before</h3>", section)
        self.assertIn("<td><b>3</b></td><td>the version before</td><td>the model file is another one</td><td>LiteRT-LM 3</td>", section)
        places = [section.index(words) for words in ("No change is certain", "<h3>Not comparable", "Each of them", "Not comparable with v1.4.0")]
        self.assertEqual(places, sorted(places))

    def test_two_files_are_compared_where_they_differ_in_nothing_that_the_task_reads(self):
        """A fixed count of made-up tokens reads no chat template, a real prompt does."""
        marks = dict.fromkeys((*page_module.measured_files.PARTS, "large weights"), "0")
        known = {"a" * 64: marks, "b" * 64: {**marks, "chat template": "1"}, "c" * 64: {**marks, "weights and graph": "1", "chat template": "1"},
                 "d" * 64: {**marks, "weights and graph": "1", "large weights": "1"}}
        note = "The model file is another one; only the chat template differs; both runs read 1,024 tokens and wrote 256."
        graph = "graph (the same weights)"
        for task, new, why in ((HEAD, "b", ""), (LONG, "b", "chat template"), (HEAD, "c", graph), (LONG, "c", graph + ", chat template"),
                               (HEAD, "d", "weights and graph")):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            for n, (version, sha, speed) in enumerate((*[("v1.4.0", "a", 100 + n % 2) for n in range(6)], *[("v1.5.0", new, 80)] * (1 if why else 2))):
                self.results.session(str(datetime.date(2026, 10, 7) + datetime.timedelta(days=7 * n)), [("litert-lm-gpu", version, speed, 1000, {"sha": sha * 64, "task": task, "cold": task == LONG})], run=f"{n:04d}")
            with self.subTest(task=task, new=new), unittest.mock.patch.object(page_module.measured_files, "file_parts", lambda: known):
                text, changes = self.digest()
                page = self.page()
                self.assertEqual([len(changes[k]) for k in ("cells", "not_comparable")], [0, 3] if why else [1, 0], text)
                self.assertEqual((note in text, "another model file</span>" in page), (not why, not why), text)
                if why:
                    self.assertIn(f"the model file is another one; what differs: {why}.", text)
                else:
                    self.assertIn(" % lower, not confirmed side by side yet. " + note, text)
                    self.assertEqual(len(re.findall(r'<path d="M[^z"]*L[^z"]*" fill="none"', page)) > 0, True, "one line joins them in the chart")

    def test_an_older_record_is_asked_for_its_file(self):
        """What names its file stands at a number that is called; two files of two commits are compared with nothing."""
        of_record = records.measured_files.of_record
        for sha, why, commit, found, words in (
                ("", "", ("", ""), (1, 0), "yet. The file of v1.4.0 is known by its name, not by a hash.\n"), ("a", "the commit the record names", ("", ""), (0, 3), "what differs is not known."),
                ("b", "NOTES.md", ("", ""), (1, 0), "not confirmed side by side yet.\n"), ("b", "the commit the record names", ("", ""), (1, 0), "yet. The file of v1.4.0 is known by its commit, not by a hash.\n"),
                ("b", "the only content of its name with this size", ("", ""), (1, 0), "yet. The file of v1.4.0 is known by its size, not by a hash.\n"),
                ("", "", ("o/f@1", "o/f@1"), (1, 0), "not confirmed side by side yet.\n"), ("", "", ("o/f@1", "o/f@2"), (0, 3), "the identity of one side's file is not known.")):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            for n, (version, speed, more) in enumerate((*[("v1.4.0", 100 + n % 2, {"sha": ""}) for n in range(6)], *[("v1.5.0", 80, {"sha": "b" * 64})] * (1 + found[0]))):
                self.results.session(str(datetime.date(2026, 10, 7) + datetime.timedelta(days=7 * n)), [("litert-lm-gpu", version, speed, 1000, more)], run=f"{n:04d}")

            def ask(record, path):
                return of_record(record, path) if record["model"].get("sha256") else (sha * 64, why)

            def names(record):
                return commit[record["engineVersion"] == "v1.5.0"]

            with self.subTest(sha=sha, why=why, commit=commit), unittest.mock.patch.multiple(records.measured_files, of_record=ask, commit_of=names):
                if any(commit):       # neither side has more than its commit
                    ask = unittest.mock.patch.object(records.measured_files, "of_record", lambda record, path: ("", ""))
                    ask.start()
                    self.addCleanup(ask.stop)
                text, changes = self.digest()
                page = self.page()
                if any(commit):
                    ask.stop()
                self.assertEqual(tuple(len(changes[k]) for k in ("cells", "not_comparable")), found, text)
                self.assertIn(words, text + "\n")
                lost = "the identity" in words
                self.assertEqual(changes["unknown_files"], {"files": int(lost and not any(commit)), "not_compared": 3 * lost})
                self.assertEqual("Not comparable with v1.4.0" in page, found == (0, 3))
                self.assertEqual("; the file of v1.4.0 is known by its" in page, "known by" in words)

    def app_week(self, number, prompt, *stamp, day="", runs=3):
        """A week of an iPhone, with two files on LiteRT-LM and two on llama.cpp. stamp: what the test app adds to the stamp of LiteRT-LM's rows."""
        phone, app = {"modelIdentifier": "iPhone17,1", "systemName": "iOS", "systemVersion": "18.3 (Build 22D63)", "ddp": {"deviceId": "iphone16pro"}}, "2026-07-30-protocol-r4"
        rows = [(arm, version, decode, speed, {"model": model, "stamp": app + "".join(said)}) for model in ("Qwen3-0.6B", "Qwen3-1.7B")
                for arm, version, decode, speed, said in (("litert-lm", "v0.21.0", 40, prompt, stamp), ("llama.cpp", "b13368", 30, 900, ()))]
        day = day or str(datetime.date(2026, 12, 16) + datetime.timedelta(days=7 * number))
        name = self.results.session(day, rows, run=f"{number:04d}", runs=runs, phone=phone, device="iphone16pro", device_name="iPhone 16 Pro", platform="ios",
                                    device_identifier="iPhone17,1")
        os.rename(*(os.path.join(self.results.path, "raw", one) for one in (name, f"{day}-cloud-week-iphone16pro-ios")))
        return self.digest()

    def test_the_app_names_the_pass_when_the_stamp_says_which_one_counts(self):
        self.subject = ()
        self.app_week(1, 1300)
        text, changes = self.app_week(2, 910, judge.prompt_clock.ONE_ENGINE)
        said = "What counts is a pass after a full one in the same program"
        for shown in (text, self.changed_part(self.page())):
            self.assertEqual(shown.count(said), 1, shown)
            self.assertIn("othing changed among the numbers that could be compared", shown)
            self.assertNotIn("Not comparable with earlier runs", shown)
        self.assertEqual([len(changes[key]) for key in ("new_way", "not_comparable", "cells", "open")], [6, 0, 0, 0])

    def test_numbers_of_a_new_test_app_are_not_called_unchanged(self):
        """The first week with an app that measures LiteRT-LM in another way: its prompt speed is 30 % lower, and no earlier run can say whether that is
        a fall. Only the other runtime's numbers were compared, and only of those "nothing changed" is said."""
        one, row, self.subject = "+new-app", "LiteRT-LM v0.21.0 on the iPhone 16 Pro (cloud), GPU", ()
        why = "the test app was changed, and it measures in another way now"
        self.app_week(1, 1300)
        text, changes = self.app_week(2, 910, one)
        self.assertEqual((changes["cells"], changes["open"], changes["tell"], changes["changed"]), ([], [], False, False), text)
        self.assertIn(": nothing changed among the numbers that could be compared (4 comparisons with earlier runs of the same version). "
                      f"Not comparable with earlier runs: {row}, 4 numbers: {why}.", text)
        self.assertEqual({(c["runtime"], c["metric"], c["before"]["value"], c["now"]["value"], c["measured"], *c["why_open"]) for c in changes["not_comparable"]},
                         {("LiteRT-LM", metric, before, now, "one version, run after run", why) for metric, before, now in (("decode_tps", 40, 40), ("prefill_tps", 1300, 910))})
        page = self.page()
        self.assertIn("<b>Nothing changed among the numbers that could be compared.</b> (4 comparisons with earlier runs of the same version)", page)
        self.assertIn("Not comparable with earlier runs of the same version: 4</h3>", page)
        self.assertIn(f"<h3>Not comparable with earlier runs of the same version: 4</h3><ul><li>Not comparable with earlier runs: {row}: {why}. "
                      "4 numbers: Qwen3-0.6B and Qwen3-1.7B.</li></ul>", page)
        self.assertNotIn("the version before", page.split('<section id="changed">')[1].split("Not comparable")[1])
        # told from one runtime's side: nothing of it was compared, or nothing is to be said of the other one's
        self.assertIn(f"No number of LiteRT-LM could be compared with an earlier one. Not comparable with earlier runs: {row}, 4 numbers: {why}.",
                      self.digest("--subject", "litert-lm")[0])
        self.assertIn("othing changed (4 comparisons with earlier runs of the same version).", self.digest("--subject", "llama.cpp")[0])
        # the next week is compared with this one
        text, changes = self.app_week(3, 910, one)
        self.assertIn(": nothing changed (8 comparisons with earlier runs of the same version).", text)
        self.assertEqual(changes["not_comparable"], [])
        text = self.app_week(4, 637, one)[0]       # and a fall is seen again
        self.assertIn("Not decided yet: 30 % lower in one session", text)

    def test_two_sessions_of_a_new_test_app_in_one_run(self):
        """They agree with each other, and that says nothing about the runs before them. Where they do not, that is told, and once. Nor does one of
        them that is too short to tell hide the change."""
        self.subject = ()
        first, both = self.results, {"decode_tps", "prefill_tps"}
        for prompt, runs, says, metrics in (
                (910, 3, "nothing changed among the numbers that could be compared (4 comparisons with earlier runs of the same version). ", both),
                (637, 3, "Not decided yet: 30 % lower in one session", {"decode_tps"}), (910, 1, "Cannot tell for 2 numbers of LiteRT-LM", both)):
            for stamp in ("+new-app", judge.prompt_clock.ONE_ENGINE):
                with self.subTest(prompt=prompt, runs=runs, stamp=stamp):
                    self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(first.path)))
                    self.app_week(1, 1300)
                    self.app_week(2, 910, stamp, day="2026-12-28", runs=runs)
                    text, changes = self.app_week(2, prompt, stamp)
                    self.assertIn(says, text)
                    if stamp == "+new-app":
                        self.assertIn(f"Not comparable with earlier runs: LiteRT-LM v0.21.0 on the iPhone 16 Pro (cloud), GPU, {2 * len(metrics)} numbers: the test app", text)
                        self.assertEqual({c["metric"] for c in changes["not_comparable"]}, metrics, text)
                        self.assertEqual(changes["new_way"], [])
                    else:
                        self.assertEqual(text.count("Measured in a new way since 28 December 2026"), 1, text)
                        self.assertEqual({c["metric"] for c in changes["new_way"]}, metrics | {"mem_peak_mb"}, text)
                        self.assertEqual(changes["not_comparable"], [])

    def test_only_the_first_runs_after_a_start_gave_a_number(self):
        """Older records can tell which runs counted without naming the pass of a launch."""
        warm = {"engine": "v1.4.0", "sha256": "a" * 64, "regime": "warm"}
        cold = {**warm, "regime": "cold"}
        self.assertEqual(news.why_unlike({}, warm, cold), "this time only first runs after a start gave a number")
        self.assertEqual(news.why_unlike({}, cold, warm), "earlier only first runs after a start gave a number")

    def test_what_changed_between_two_runs_of_one_version(self):
        """Why no earlier run can say whether a number moved, and when that is not said."""
        gpu, other, self.subject = ("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800), ()
        older = ("litert-lm-gpu", "v0.20.0", 100, 1000, {"stamp": "fixture-2"})
        for options, reason, *more in (({"stamp": "fixture-2"}, "No longer: the reply is timed after the prompt."),
                                       ({"stamp": "fixture-2"}, "No longer: the reply is timed after the prompt.", older),
                                       ({"task": "native-benchmark-3072x256"}, None),
                                       ({"promptVersion": "2"}, "The text of the task is another one."),
                                       ({"cold": True}, "What counts is the first pass of a new program"),
                                       ({"protocolFlags": ["text-repetition-loop"]}, "in the last run, the reply repeats itself")):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            self.results.session("2026-12-16", [gpu, other], run="0001")
            self.results.session("2026-12-23", [(*gpu, options), *more, other], run="0002")
            text, changes = self.digest()
            self.assertEqual(bool(changes["not_comparable"]), "protocolFlags" in options, text)
            self.assertEqual(bool(changes["new_way"]), bool(reason) and "protocolFlags" not in options, text)
            if reason:
                for shown in (text, self.changed_part(self.page())):
                    self.assertIn("othing changed among the numbers that could be compared", shown)
                    self.assertEqual(shown.split("<details>")[-1].count(reason), 1, shown)
                if changes["not_comparable"]:
                    self.assertIn(f"Not comparable with earlier runs: LiteRT-LM v0.21.0 on the Galaxy S26 (cloud), GPU, 2 numbers: {reason}.", text)

    def files(self, *weeks, limit=5.0, names=(), runs=3):
        """One runtime version with a model file that changes: weeks = ({the first letter of a file: decode}). Of two in one week the older one has
        its commit in its name. names: {letter: a name of its own}."""
        self.results, (repo, name) = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), FILES["litert-lm"][:2]
        self.place(limit, True)
        for n, found in enumerate(weeks, 1):
            rows = [("litert-lm-gpu", "v0.21.0", speed, 1000, {"sha": sha * 64, "source": (repo, dict(names).get(sha) or (
                name if sha == max(found) else name.replace(".litertlm", "_at-1234567.litertlm")))}) for sha, speed in found.items()]
            rows.append(("litert-lm-cpu", "v0.21.0", 50, 500))       # its file stays what it is
            self.results.session(str(datetime.date(2026, 12, 2) + datetime.timedelta(days=7 * n)), rows, run=f"{n:04d}", runs=runs)
        return self.digest()

    def test_another_model_file_on_another_day(self):
        """It takes the older one's place, and no run has both. Said once with both numbers, told where it fell."""
        text, changes = self.files({"a": 100}, {"b": 60})
        self.assertTrue(text.startswith("The model file changed: LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with file aaaaaaaa (9 Dec), 60.0 tokens per "
                                        "second with file bbbbbbbb (16 Dec), 40 % lower; the two files were not measured side by side. 1 more number with another file than before.\nLiteRT-LM v0.21.0 on "), text)
        self.assertNotRegex(text, "othing changed|lower than|slower")
        self.assertEqual((changes["changed"], changes["tell"], changes["open"], changes["cells"]), (False, True, [], []))
        fall = changes["other_files"][0]
        self.assertEqual((fall["metric"], fall["before"]["version"], fall["before"]["sha256"], fall["now"]["sha256"], fall["now"]["file"], fall["tell"]),
                         ("decode_tps", "v0.21.0", "a" * 64, "b" * 64, FILES["litert-lm"][1], True))
        page = self.page()
        self.assertRegex(page, r"(?s)<h3>The model file is another one than before: 2</h3>.*40.% lower.*no change.*<b>Nothing else changed\.</b>")
        self.assertNotIn("not decided yet:", page)
        # said and not told: small, inside what this place moves by itself, higher
        for now, limit, words in ((99, 5.0, "99.0 tokens per second with file bbbbbbbb (16 Dec), 1 % lower; the two"), (85, 40.0, "(16 Dec), 15 % lower; "), (140, 5.0, "(16 Dec), 40 % higher; ")):
            text, changes = self.files({"a": 100}, {"b": now}, limit=limit)
            self.assertRegex(text, r"^LiteRT-LM v0\.21\.0 on .*: nothing changed except model files \(2 comparisons .*\)\. The model file changed: LiteRT-LM decode with .*" + re.escape(words))
            self.assertEqual((changes["tell"], changes["changed"], len(changes["other_files"])), (False, False, 2))
        # said once; a file that takes the place of a newer one is another file, too
        text, changes = self.files({"a": 100}, {"b": 60}, {"b": 60})
        self.assertEqual((changes["tell"], changes["other_files"]), (False, []))
        self.assertIn("nothing changed (", text)
        text, changes = self.files({"a": 60}, {"b": 100}, {"a": 60})
        self.assertTrue(text.startswith("The model file changed: LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with file bbbbbbbb (16 Dec), 60.0 tokens "), text)
        self.assertTrue(changes["tell"])

    def test_a_model_file_of_another_name_in_the_place_of_the_one_before(self):
        other = {"b": "Qwen3-0.6B_new.litertlm"}
        text, changes = self.files({"a": 100}, {"b": 60}, names=other)
        self.assertTrue(text.startswith("The model file changed: LiteRT-LM decode with Qwen 3 0.6B 4-bit on the Galaxy S26 (cloud), GPU: 100 with file Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm "
                                        "(9 Dec), 60.0 tokens per second with file Qwen3-0.6B_new.litertlm (16 Dec), 40 % lower; the two files were not measured side by side. "), text)
        self.assertEqual((changes["changed"], changes["tell"], changes["other_files"][0]["now"]["file"]), (False, True, other["b"]))
        # a second file beside the first takes nobody's place, neither does the one of two that is left, nor one of other bits
        for name, *weeks in ((other["b"], {"a": 100}, {"a": 100, "b": 60}), (other["b"], {"a": 100, "b": 60}, {"b": 60}), ("Qwen3-0.6B.litertlm", {"a": 100}, {"b": 60})):
            changes = self.files(*weeks, names={"a": FILES["litert-lm"][1], "b": name})[1]
            self.assertEqual((changes["tell"], changes["changed"], changes["other_files"]), (False, False, []))

    def test_a_new_model_file_that_comes_with_a_new_release(self):
        """The new release has met the new file only. The one beside it has met both, and its number fell."""
        self.place(5.0, True)
        self.results.session("2026-12-09", [("litert-lm-gpu", "v0.21.0", 100, 1000, {"sha": "a" * 64})], run="0001")
        self.results.session("2026-12-16", [("litert-lm-gpu", version, 60, 1000, {"sha": "b" * 64}) for version in ("v0.21.0", "v0.22.0")], run="0002")
        text, changes = self.digest()
        self.assertTrue(text.startswith("The model file changed: LiteRT-LM v0.21.0 decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with file aaaaaaaa (9 Dec), 60.0 tokens "
                                        "per second with file bbbbbbbb (16 Dec), 40 % lower; the two files were not measured side by side."), text)
        self.assertNotIn("othing changed", text)
        self.assertEqual((changes["tell"], changes["changed"], {c["now"]["version"] for c in changes["other_files"]}), (True, False, {"v0.21.0"}))
        self.assertRegex(self.page(), "<b>LiteRT-LM v0.21.0</b> 40.% lower")

    def test_a_model_file_with_another_name_and_the_same_bytes_is_no_other_file(self):
        for day, name in (("2026-12-09", FILES["litert-lm"][1]), ("2026-12-16", "Qwen3-0.6B_renamed.litertlm")):
            self.results.session(day, [("litert-lm-gpu", "v0.21.0", 100, 1000, {"sha": "a" * 64, "source": (FILES["litert-lm"][0], name)})], run=day)
        self.assertEqual(self.digest()[1]["other_files"], [])

    def test_a_newer_model_file_beside_the_older_one(self):
        """In turns in one run they are judged as two versions are."""
        text, changes = self.files({"a": 100}, {"a": 100, "b": 60})
        self.assertTrue(text.startswith("Slower: LiteRT-LM with file bbbbbbbb is 40 % slower in decode than with file aaaaaaaa for Qwen 3 0.6B 4-bit on the Galaxy S26 (cloud), GPU: 100 to 60.0 "
                                        "tokens per second, measured side by side, one session so far.\n"), text)
        (cell,) = changes["cells"]
        self.assertEqual((cell["before"]["sha256"][0], cell["now"]["sha256"][0], cell["now"]["version"], changes["new_versions"]), ("a", "b", "v0.21.0", []))
        page = self.page()
        self.assertIn("40\u00a0% vs file aaaaaaaa", page)
        self.assertIn("<h3>Slower, or more memory: 1</h3>", page)
        self.assertNotIn("The model file changed", text)     # its other numbers stand in changes.json
        self.assertEqual({c["metric"] for c in changes["other_files"]}, {"prefill_tps", "mem_peak_mb"})
        text = self.files({"a": 100}, {"a": 100, "b": 60}, {"a": 100, "b": 60})[0]
        self.assertTrue(text.startswith("Confirmed by a second session: LiteRT-LM with file bbbbbbbb is 40 % slower in decode than with file aaaaaaaa for "), text)
        text, changes = self.files({"a": 100}, {"a": 100, "b": 101})
        self.assertIn("nothing changed except model files (", text)
        self.assertIn("101 tokens per second with file bbbbbbbb, 1 % higher, no clear difference.", text)
        self.assertFalse(changes["tell"] or changes["changed"])
        self.assertEqual(self.files({"a": 100}, {"a": 100, "b": 101}, {"a": 100, "b": 101})[1]["other_files"], [])     # said in the first run of the two

    def test_a_faster_model_file_is_not_a_version_return(self):
        text, _ = self.files({"a": 65}, {"a": 65, "b": 100})
        self.assertIn("Faster: LiteRT-LM with file bbbbbbbb", text)
        self.assertNotIn("back at the speed of", text)

    def test_two_runs_on_one_day_are_not_two_days(self):
        point = dict(captured="2026-12-19T10:00", decode_tps=10, mark={}, sha256="")
        self.assertEqual(page_module.joined([point, dict(point, captured="2026-12-19T18:00")]), 1)

    def test_a_chart_takes_the_line_with_two_days_of_one_kind_of_reply(self):
        """Qwen 3.5 0.8B on a phone's CPU: two days with the first reply after the start, one with the second, and two faster lines of a single day."""
        phone, short = {"modelIdentifier": "SM-S942Q"}, "A model without a chart has fewer than two comparable days of reply speeds."
        ours = {"source": ("litert-community/Qwen3.5-0.8B", "Qwen3.5-0.8B_dynamic_wi4b32_afp32.litertlm")}
        theirs = {"source": ("bartowski/Qwen_Qwen3.5-0.8B-GGUF", "Qwen_Qwen3.5-0.8B-Q4_K_M.gguf")}
        days = {"2026-12-19": [("litert-lm-cpu", "v0.21.0", 46.98, 500, {**ours, "cold": True})],
                "2026-12-20": [(arm, "v0.21.0", speed, 500, {**ours, "cold": True}) for arm, speed in (("litert-lm-cpu", 43.83), ("litert-lm-cpu-xnnpack", 68.41), ("litert-lm-cpu-ynnpack", 45.61))],
                "2026-12-22": [("litert-lm-cpu", "v0.21.0", 36.72, 500, ours), ("llama.cpp-cpu", "b13368", 48.46, 500, theirs)]}
        for subject in ((), ("--subject", "litert-lm")):
            for left_out in ((), ("2026-12-19",)):          # without the first day no kind of reply has two
                with self.subTest(subject=subject, left_out=left_out):
                    self.subject = subject
                    self.fresh()
                    for day, rows in days.items():
                        if day not in left_out:
                            self.results.session(day, rows, phone=phone, tag="own")
                    page = self.page()
                    figures = re.findall(r'<figure class="chart">.*?</figure>', page, re.S)
                    self.assertEqual([[path.count("L") for path in re.findall(r'<path d="(M[^z"]*)" fill="none"', figure)] for figure in figures], [] if left_out else [[1]])
                    self.assertEqual(short in page, bool(left_out))
                    self.assertNotIn("lower than the version before", page)

    def test_a_line_in_the_chart_joins_only_what_may_be_compared(self):
        for n, sha in enumerate("aaabb"):
            self.results.session(f"2026-12-{n + 1:02d}", [("litert-lm-gpu", "v0.21.0", 100, 1000, {"sha": sha * 64})], run=f"{n + 1:04d}")
        self.assertEqual([path.count("L") for path in re.findall(r'<path d="(M[^z"]*)" fill="none"', self.page())], [2, 1])

    def test_the_last_run_is_the_one_that_began_last(self):
        """A first look at a new release is named f and six digits: its name says nothing about its time."""
        for day, run in (("2026-12-22", "f261222"), ("2026-12-23", "0007"), ("2026-12-26", "f261226"), ("2026-12-30", "0008")):
            self.results.session(day, [("litert-lm-gpu", "v0.21.0", 100, 1000)], run=run)
            changes = self.digest()[1]
            self.assertEqual((changes["run"], changes["first_day"], len(changes["sittings"])), (run, day, 1))

    def test_a_line_stands_with_its_newest_version_whichever_run_measured_it(self):
        """The leaderboard and the dashboard show the newest runs of the newest version, so the page does, too: its number beside another
        runtime's is theirs. The first line says which version the last run measured."""
        def stands():
            folder = records.read(self.results.path)
            rows = [r for r in folder.rows if r["runtime"] == "litert-lm-gpu"]
            data, board = news.compute(folder, "LiteRT-LM"), judge.cell_row(rows)       # as render_leaderboard and render_dashboard read a cell
            (line,) = [line for line in data["lines"] if line["family"] == "LiteRT-LM"]
            self.assertEqual((line["current"]["engine"], line["current"]["decode_tps"]), (board["engine"], judge._headline(rows[0], board)))
            return line["current"]["engine"], line["current"]["decode_tps"]
        old, new = (("litert-lm-gpu", version, speed, 1000) for version, speed in (("v1.4.0", 100), ("v1.5.0", 120)))
        self.results.session("2026-12-09", [("litert-lm-gpu", "v1.3.0", 100, 1000), old, self.theirs], run="0001")
        self.results.session("2026-12-16", [old, new, self.theirs], run="0002")
        self.assertEqual(stands(), ("v1.5.0", 120.0))
        self.results.session("2026-12-23", [(*old[:2], 90, 1000), self.theirs], run="0003")
        self.assertEqual(stands(), ("v1.5.0", 120.0))
        text, changes = self.digest()
        self.assertTrue(text.startswith("LiteRT-LM v1.4.0 on Galaxy S26 (cloud), 23 December 2026"), text)
        self.assertIn("LiteRT-LM v1.4.0 decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU read 90.0 tokens per second, the run before (16 Dec) 100.", text)
        self.assertEqual((changes["cells"], changes["new_versions"]), ([], []))
        page = self.page()
        self.assertIn("the last run has no number of LiteRT-LM in its newest version that stands beside another runtime's.", html.unescape(page))
        front = page.split('<section id="changed">')[0]
        self.assertEqual((self.ranked(front), '<span class="note">※</span>' in front), ((["120"], ["80.0"]), True))        # of two runs, and not of one phone of the lab
        self.assertIn("v1.4.0", page)       # among the earlier numbers
        self.assertIn("Last measured: <b>23 December 2026</b>, on ", page)
        self.assertIn("LiteRT-LM and llama.cpp are programs that run a language model on the device itself.", page)
        # the newest version is measured again, and none of its runs counts: no older version takes its place
        self.results.session("2026-12-30", [old, (*new, {"protocolFlags": ["engine-timeout"]}), self.theirs], run="0004")
        self.assertEqual(stands(), ("v1.5.0", None))
        # a short check run of it does not replace a full one
        self.results.session("2026-12-31", [new, self.theirs], run="0005")
        self.results.session("2027-01-06", [(*new[:2], 70, 1000)], run="0006", runs=2)
        self.assertEqual(stands(), ("v1.5.0", 120.0))

    def test_a_fall_of_an_older_version_is_told_though_a_newer_one_stands(self):
        """The last runs measured the pinned version only, and a newer one that was tried once stands for the line."""
        def ours(version, speed):
            return ("litert-lm-gpu", version, speed, 1000)
        for n, (day, side) in enumerate((("2026-12-09", ours("v1.4.0", 100)), ("2026-12-10", ours("v1.4.0", 101)), ("2026-12-16", ours("v1.5.0", 120)),
                                         ("2026-12-23", ours("v1.4.0", 65)), ("2026-12-24", ours("v1.4.0", 66)))):
            self.results.session(day, [side, self.theirs], run=f"000{n}")
        text, changes = self.digest()
        self.assertTrue(text.startswith("Lower: LiteRT-LM v1.4.0 decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 101 on 10 Dec, 66.0 tokens per second now"), text)
        self.assertNotIn("could be compared", text)
        self.assertEqual(len(changes["cells"]), 1)
        self.assertIn("35\xa0% slower", self.page().split('<section id="changed">')[1])
        # the newest version ran, too, and none of its runs counts: the older one is still held against its past
        self.results.session("2026-12-25", [ours("v1.4.0", 66), (*ours("v1.5.0", 120), {"protocolFlags": ["engine-timeout"]}), self.theirs], run="0005")
        self.assertNotRegex(self.digest()[0], "could be compared|nothing changed")

    def test_a_fall_of_a_version_against_its_own_past_is_told_on_a_night_with_a_newer_one(self):
        """Both versions read a third lower than the older one did before: side by side they are level, and that is no answer to the fall."""
        def ours(version, speed):
            return ("litert-lm-gpu", version, speed, 1000)
        for n, (day, *sides) in enumerate((("2026-12-07", ours("v1.4.0", 100)), ("2026-12-09", ours("v1.4.0", 101)), ("2026-12-11", ours("v1.4.0", 100)),
                                           ("2026-12-14", ours("v1.4.0", 65), ours("v1.5.0", 65)), ("2026-12-16", ours("v1.4.0", 66), ours("v1.5.0", 66)),
                                           ("2026-12-18", ours("v1.4.0", 100), ours("v1.5.0", 100)))):
            self.results.session(day, [*sides, self.theirs], run=f"000{n}")
            text, changes = self.digest()
            told = [(c["metric"], c["direction"]) for c in changes["cells"]]
            with self.subTest(day=day):
                if day == "2026-12-14":     # one night: named, and somebody hears of it
                    self.assertEqual((told, changes["tell"], [c["tell"] for c in changes["open"]]), ([], True, [True]), text)
                    self.assertIn("LiteRT-LM v1.4.0 decode", text)
                elif day == "2026-12-16":
                    self.assertEqual(told, [("decode_tps", "lower")], text)
                    self.assertRegex(text, r"^Lower: LiteRT-LM v1\.4\.0 decode with Qwen 3 0\.6B on the Galaxy S26 \(cloud\), GPU: 10[01] on 1?[0-9] Dec, 66\.0 tokens per second now")
                elif day == "2026-12-18":
                    self.assertEqual((told, [c["metric"] for c in changes["back"]]), ([], ["decode_tps"]), text)
                else:
                    self.assertEqual((told, changes["tell"]), ([], False), text)

    pixel = {"device": "p10-36", "device_name": "Pixel 10", "device_identifier": "GLBW0 (DDP p10-36)", "tag": "pixel", "at": "12:00",
             "phone": {"modelIdentifier": "GLBW0", "ddp": {"deviceId": "p10-36"}}}

    def test_the_first_line_gives_each_device_its_own_version(self):
        ours, theirs = self.ours, self.theirs
        self.results.session("2026-12-16", [("litert-lm-gpu", "v0.20.0", 100, 1000)], run="0001")
        self.results.session("2026-12-23", [ours, theirs], run="0002")
        self.results.session("2026-12-23", [ours, theirs], run="0002", **self.pixel)
        before = "LiteRT-LM v0.21.0 (before: v0.20.0) on "
        self.assertTrue(self.digest()[0].startswith(before + "Galaxy S26 (cloud) and Pixel 10 (cloud), 23 December 2026. "), self.digest()[0])
        # an older version on the Pixel than the run before had there
        self.results.session("2026-12-16", [("litert-lm-gpu", "v0.18.0", 30, 300)], run="0001", **self.pixel)
        self.results.session("2026-12-30", [ours, theirs], run="0003")
        self.results.session("2026-12-30", [("litert-lm-gpu", "v0.19.0", 30, 300), theirs], run="0003", **self.pixel)
        self.results.session("2026-12-30", [("litert-lm-npu", "0.21.0", 30, 300)], run="0003", tag="npu", at="15:00")    # the same version
        self.assertTrue(self.digest()[0].startswith("LiteRT-LM v0.21.0 on Galaxy S26 (cloud) and v0.19.0 on Pixel 10 (cloud), 30 December 2026"), self.digest()[0])

    def test_the_first_line_names_only_devices_with_a_number(self):
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        self.results.session("2026-12-23", [self.theirs, (*self.ours, {"protocolFlags": ["engine-timeout"]})], run="0001", **self.pixel)
        self.assertTrue(self.digest()[0].startswith("LiteRT-LM v0.21.0 on Galaxy S26 (cloud), 23 December 2026. "), self.digest()[0])
        self.results.session("2026-12-30", [self.theirs], run="0002")
        self.assertTrue(self.digest()[0].startswith("LiteRT-LM (no new number), 30 December 2026"), self.digest()[0])
        # with no side taken: every runtime and every device that has one
        self.subject = ()
        self.results.session("2026-12-31", [self.ours], run="0003")
        self.results.session("2026-12-31", [self.theirs, (*self.ours, {"protocolFlags": ["engine-timeout"]})], run="0003", **self.pixel)
        self.assertTrue(self.digest()[0].startswith("LiteRT-LM and llama.cpp on Pixel 10 (cloud) and Galaxy S26 (cloud), 31 December 2026"), self.digest()[0])

    def test_a_version_is_new_once_on_a_device(self):
        """A model that comes back after months makes no new version of one that the device has had for weeks."""
        back = {"model": "Other-1B"}
        self.results.session("2026-08-05", [("litert-lm-gpu", "v0.16.0", 100, 1000, back), ("llama.cpp-gpu", "b9000", 80, 800, back)], run="0001")
        self.results.session("2026-12-09", [("litert-lm-gpu", "v0.20.0", 100, 1000), ("llama.cpp-gpu", "b13400", 80, 800)], run="0002")
        self.results.session("2026-12-16", [self.ours, self.theirs, (*self.ours, back)], run="0003")
        text, changes = self.digest()
        self.assertEqual([(v["runtime"], v["version"], v["before"]) for v in changes["new_versions"]],
                         [("LiteRT-LM", "v0.21.0", ["v0.20.0"]), ("llama.cpp", "b13500", ["b13400"])])
        self.assertTrue(text.startswith("LiteRT-LM v0.21.0 (before: v0.20.0) on "), text)
        self.results.session("2026-12-23", [self.ours, self.theirs, (*self.theirs, back)], run="0004")
        text, changes = self.digest()
        self.assertEqual(changes["new_versions"], [])
        self.assertNotIn("before", text)
        self.assertNotIn("New versions", text + self.page())

    def test_the_name_of_onnx_runtime_holds_both_of_its_versions(self):
        from names import version_name
        text = "onnxruntime-genai 0.17.0 (release aar) + onnxruntime-android {} (Maven)".format
        for engine, name in ((text("1.30.0"), "1.30.0 with GenAI 0.17.0"), (text("1.32.0"), "1.32.0 with GenAI 0.17.0"),
                             ("onnxruntime-genai 0.17.1 + onnxruntime 1.30.0 + onnxruntime-ep-webgpu 0.4.0", "1.30.0 with GenAI 0.17.1"),
                             ("onnxruntime-genai 0.17.0 (release ios xcframework)", "GenAI 0.17.0")):
            self.assertEqual(version_name(engine), name)

    def test_one_version_in_two_spellings_is_one_and_a_development_build_is_no_version_before(self):
        head, npu = {"model": "Other-1B"}, "litert-lm-npu"
        self.results.session("2026-12-16", [("litert-lm-gpu", "v1.4.0", 100, 1000), (npu, "1.4.0", 200, 3000), ("llama.cpp-gpu", "main-abc", 80, 800, head)], run="0001")
        self.results.session("2026-12-23", [(npu, "1.5.0", 200, 3000), ("litert-lm-gpu", "v1.5.0", 100, 1000), self.theirs], run="0002")
        text, changes = self.digest()
        (new,) = changes["new_versions"]
        self.assertEqual((new["runtime"], new["version"].lstrip("v"), [old.lstrip("v") for old in new["before"]]), ("LiteRT-LM", "1.5.0", ["1.4.0"]))
        self.assertRegex(text, r"^LiteRT-LM v1\.5\.0 \(before: v?1\.4\.0\) on Galaxy S26 \(cloud\), 23 December 2026")
        self.assertRegex(self.page(), r"New versions: LiteRT-LM v?1\.5\.0 \(before: v?1\.4\.0\)\.")

    def test_a_sitting_whose_check_failed_is_not_counted(self):
        self.results.session("2026-12-22", [("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0001")
        runs = re.search(r"\d+ runs since", self.page())[0]
        other = ("litert-lm-gpu", "v0.22.0", 50, 1000, {"task": "image-caption"})
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.22.0", 50, 1000), other], run="0002", admitted=False, reason="the phone was warm")
        self.assertEqual(self.digest()[1]["cells"], [])
        page = self.page()
        self.assertIn("1 session left out: the check before it failed", page)
        self.assertNotIn("v0.22.0", page)
        self.assertNotIn("of other tasks", page)
        self.assertIn(f">{runs}", page)
        self.assertIn("Last measured: 22 December 2026", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", page).replace("\u00a0", " ")))

    def test_a_withdrawn_sitting_gives_way_to_an_older_number_or_says_why(self):
        words = "withdrawn: the phone lay on a &lt;hot&gt; heater all night (2026-12-24)"
        gone = {"admitted": False, "withdrawn": {"day": "2026-12-24", "why": "the phone lay on a <hot> heater all night", "before": {"admitted": True}}}
        self.results.session("2026-12-16", [("litert-lm-gpu", "v0.21.0", 100, 1000), self.theirs], run="0001")
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.22.0", 50, 500), self.theirs, ("litert-lm-gpu", "v0.22.0", 70, 700, {"model": "Other-1B"})],
                             run="0002", **gone)
        text, changes = self.digest()
        page = self.page()
        self.assertEqual(self.ranked(page), (["100"], ["80.0"]), "the older numbers stand again")
        self.assertIn("Last measured: 16 December 2026", re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", page).replace("\u00a0", " ")))
        self.assertEqual((changes["cells"], changes["new_versions"]), ([], []), text)
        self.assertIn(f"No number: {words}.", re.sub(r"<[^>]+>", "", page), "where no other sitting has the number")
        self.assertIn("1 session withdrawn after it was published", page)
        self.assertNotIn("<hot>", page)
        self.assertNotIn("the check before it failed", page)

    def own_build(self, decode, prompt=1000.0, day="2026-12-23", run="0001", label="own-main-0a1b2c3-1234abcd", **more):
        """The release and a build of one's own in turns; without a speed the own build leaves no record."""
        rows = [("litert-lm-gpu", "v0.21.0", 100.0, 1000.0), ("llama.cpp-gpu", "b13500", 80, 800)]
        self.results.session(day, rows + ([("litert-lm-gpu", label, decode, prompt)] if decode else []), run=run, **more)
        return self.digest()

    def test_a_build_of_ones_own_stays_in_the_entry_and_the_changes(self):
        text, changes = self.own_build(120.0)
        (cell,) = changes["cells"]
        self.assertEqual((cell["metric"], cell["direction"], cell["measured"], cell["own_build"], cell["now"]["engine"], changes["new_versions"], changes["open"]),
                         ("decode_tps", "faster", "side by side", "main-0a1b2c3", "own-main-0a1b2c3-1234abcd", [], []))
        self.assertTrue(text.startswith("Faster: LiteRT-LM (own build main-0a1b2c3) is 20 % faster in decode than v0.21.0 with Qwen 3 0.6B on the Galaxy S26 "
                                        "(cloud), GPU: 100 to 120 tokens per second, measured side by side, one session so far.\nLiteRT-LM v0.21.0 on "), text)
        self.assertEqual(self.own_build(120.0, day="2026-12-30", run="0002")[1]["cells"], [], "the next run says it again")
        page = self.page()
        for table in re.findall(r'<table class="lead(?: wide)?">.*?</table>', page, re.S):
            self.assertNotIn("own build", table)
        self.assertIn("<h4>LiteRT-LM (own build main-0a1b2c3) 1234abcd</h4>", page)
        self.assertIn('<td class="left">1234abcd</td><td>120*</td>', page)
        self.assertEqual(self.ranked(page), (["100"], ["80.0"]))

    def test_a_build_of_ones_own_that_got_slower_is_told(self):
        text, changes = self.own_build(10.0, 100.0)
        self.assertEqual([(c["metric"], c["direction"], c["change_pct"], c["own_build"]) for c in changes["cells"]],
                         [("decode_tps", "slower", -90.0, "main-0a1b2c3"), ("prefill_tps", "slower", -90.0, "main-0a1b2c3")])
        self.assertEqual(len(text.splitlines()), 2)
        self.assertRegex(text, r"^Slower: LiteRT-LM \(own build main-0a1b2c3\) is 90 % slower in \w+( speed)? than v0\.21\.0 .* 1 more number got worse")
        self.assertIn("<h3>Slower, or more memory: 2</h3>", self.page())
        self.assertRegex(self.fallen()[0], r"^2 numbers got slower, the largest fall: LiteRT-LM \(own build main-0a1b2c3\), Qwen3-0.6B, .* 0.10 times the speed with v0.21.0. All of them.$")

    def test_a_gain_beside_a_fall_names_the_build_too(self):
        text, _ = self.own_build(10.0, 1300.0)
        self.assertIn("1 number got better (LiteRT-LM (own build main-0a1b2c3) 1).", text)

    def test_a_build_of_ones_own_without_a_number_is_told(self):
        row = f"android litert-lm {self.head} backend=gpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm beside=own-main-0a1b2c3-1234abcd"
        text, changes = self.own_build(None, rows_without_number=[{"row": row, "reason": "the runtime stopped with an error"}])
        self.assertEqual([(m["runtime"], m["own_build"], m["never"]) for m in changes["without_number"]], [("LiteRT-LM", "main-0a1b2c3", False)])
        self.assertRegex(text, r"^1 sent row gave no number. LiteRT-LM .*main-0a1b2c3.* with Qwen 3 0\.6B on the Galaxy S26 \(cloud\), GPU: the runtime stopped with an error\.")
        # nor does it vanish where the release has no number either
        self.results.session("2026-12-30", [("llama.cpp-gpu", "b13500", 80, 800)], run="0002", rows_without_number=[
            {"row": one, "reason": "the phone was lost"} for one in (row.split(" beside=")[0], row)])
        self.assertEqual(sorted(str(m["own_build"]) for m in self.digest()[1]["without_number"]), ["None", "main-0a1b2c3"])

    def nightly(self, *weeks, limit=5.0):
        """A label with one archive a week beside the release: weeks = (decode of the own build, of the release or {release: decode}, the build).
        -> (text, changes)"""
        self.results, day = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), datetime.date(2026, 12, 2)
        self.place(limit, True)
        for n, (own, release, build, *more) in enumerate(weeks, 1):
            beside = release if isinstance(release, dict) else {"v0.21.0": release} if release else {}
            rows = [("litert-lm-gpu", f"own-nightly-{build}", own, 1000, *more)] + [("litert-lm-gpu", version, speed, 1000) for version, speed in beside.items()]
            self.results.session(str(day + datetime.timedelta(days=7 * n)), rows, run=f"{n:04d}")
        return self.digest()

    def test_a_build_of_ones_own_that_loses_what_it_had_won(self):
        """It is no slower than the release, so beside it nothing has changed; and somebody has to hear of it."""
        text, changes = self.nightly((130, 100, "aaaa1111"), (102, 100, "bbbb2222"))
        self.assertTrue(text.startswith("Lower than in the run before: LiteRT-LM (own build nightly) decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 130 with aaaa1111 "
                                        "(9 Dec), 102 tokens per second with bbbb2222 (16 Dec), 22 % lower; the release beside it, v0.21.0, read 100 both times. The own build nightly is "
                                        "another archive than on 9 December 2026 (bbbb2222, before aaaa1111).\nLiteRT-LM v0.21.0 on Galaxy S26 (cloud), 16 December 2026"), text)
        self.assertIn("othing else changed (", text)
        self.assertEqual((changes["changed"], changes["tell"], changes["open"], [(c["metric"], c["own_build"], c["before"]["value"], c["now"]["value"], c["tell"]) for c in changes["moved"]]),
                         (False, True, [], [("decode_tps", "nightly", 130, 102, True)]))
        self.assertEqual(changes["other_archives"], [{"own_build": "nightly", "build": "bbbb2222", "before": "aaaa1111", "seen_on": "2026-12-09"}])
        page = self.page()
        self.assertIn("<h3>Your own build against the one of the run before: 1</h3>", page)
        self.assertIn("The own build nightly is another archive than on 9 December 2026 (bbbb2222, before aaaa1111).</p>", page)

    def test_when_a_build_of_ones_own_has_not_moved(self):
        a, b, c = "aaaa1111", "bbbb2222", "cccc3333"
        for what, weeks, limit, moved, tell in (
                ("told once", ((130, 100, a), (102, 100, b), (102, 100, c)), 5.0, [], False),
                ("the release fell with it", ((130, 100, a), (104, 80, b)), 5.0, [], False),
                ("the release rose, and it did not", ((130, 100, a), (130, 125, b)), 5.0, [], False),
                ("a rise is said and not told", ((80, 100, a), (102, 100, b)), 5.0, [27.5], False),
                ("no further than one version moves there", ((130, 100, a), (104, 100, b)), 30.0, [-20.0], True),
                ("a fall below the release is said beside it", ((100, 100, a), (60, 100, b)), 5.0, [], False),
                ("the same archive", ((130, 100, a), (102, 100, a)), 5.0, [-21.5], True),
                ("its runs overlap", ((130, 100, a, {"spread": 0.4}), (102, 100, b)), 5.0, [], False),
                ("the second week of a new release", ((130, {"v0.21.0": 100, "v0.22.0": 80}, a), (102, {"v0.22.0": 80}, b)), 5.0, [-21.5], True),
                ("the first week of a new release", ((130, 100, a), (102, {"v0.22.0": 80, "v0.21.0": 100}, b)), 5.0, [-21.5], True),
                ("two releases beside both, and the newer one fell with it", ((130, {"v0.21.0": 100, "v0.22.0": 80}, a), (102, {"v0.21.0": 100, "v0.22.0": 64}, b)), 5.0, [], False),
                ("without the release beside both", ((130, 100, a), (102, {"v0.22.0": 80}, b)), 5.0, [-21.5], True),
                ("without the release", ((130, None, a), (102, None, b)), 5.0, [-21.5], True),
                ("without the release, no further than one version moves there", ((130, None, a), (102, None, b)), 30.0, [], False)):
            with self.subTest(what):
                text, changes = self.nightly(*weeks, limit=limit)
                self.assertEqual(([c["change_pct"] for c in changes["moved"]], any(c["tell"] for c in changes["moved"])), (moved, tell), text)
                self.assertEqual("another archive than on" in text, weeks[-1][2] != weeks[-2][2])
                self.assertEqual(bool(moved), "than in the run before: " in text)
                self.assertEqual("without" in what and bool(moved), "; no release was measured beside both." in text)
                self.assertEqual("no further" in what and bool(moved), "; one version can move as far there from one night to the next." in text)
        # a run of two sessions is held against the run before it, not against itself
        self.nightly((130, 100, a))
        for day, decode in (("2026-12-16", 102), ("2026-12-17", 101)):
            self.results.session(day, [("litert-lm-gpu", "v0.21.0", 100, 1000), ("litert-lm-gpu", f"own-nightly-{b}", decode, 1000)], run="0002")
        self.assertEqual([(c["before"]["value"], c["tell"]) for c in self.digest()[1]["moved"]], [(130, True)])

    def test_a_quiet_week_with_a_build_of_ones_own_tells_nobody(self):
        text, changes = self.own_build(102.0)
        self.assertEqual((changes["changed"], changes["tell"], changes["open"], len(text.splitlines())), (False, False, [], 1))

    def test_a_phone_that_changes_the_build_of_llama_cpp_starts_a_new_line(self):
        """The general build for Android in one week, the one for Snapdragon of the same release in the next: two programs, so nothing changed."""
        for day, build, decode, prompt in (("2026-12-16", "b13368", 30, 200), ("2026-12-23", "b13368-snapdragon", 45, 900)):
            self.results.session(day, [("litert-lm-cpu", "v0.21.0", 35, 800), ("llama.cpp", build, decode, prompt)], run=day[-2:])
        text, changes = self.digest()
        self.assertEqual((changes["cells"], changes["open"], changes["still"], changes["tell"]), ([], [], [], False), text)
        self.assertNotIn("%", text)
        page = self.page()
        self.assertIn("llama.cpp (general build)", re.sub(r"<[^>]+>", "", page).replace("\u00a0", " "))
        self.assertIn("b13368-snapdragon", page)
        self.subject = ["--subject", "llama.cpp"]       # the number of the newest run stands for it, beside the other runtime's
        self.assertIn("llama.cpp is ahead of LiteRT-LM in decode (45.0 to 35.0 tokens per second)", re.sub(r"\s+", " ", self.digest()[0].replace("\u00a0", " ")))

    def test_one_row_of_the_snapdragon_file_does_not_empty_a_page_about_llama_cpp(self):
        """As soon as one row of a phone's CPU ran the release's file for Snapdragon, the others are named "llama.cpp (general build)". They are llama.cpp still."""
        self.subject = ["--subject", "llama.cpp"]
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 35, 800), ("llama.cpp", "b13368", 30, 200),
                                            ("llama.cpp", "b13368-snapdragon", 45, 900, {"task": "short-chat"})], run="0001")
        text, _ = self.digest()
        self.assertIn("llama.cpp (general build) is behind LiteRT-LM in decode (30.0 to 35.0 tokens per second)", re.sub(r"\s+", " ", text.replace("\u00a0", " ")))
        page = self.page().replace("\u00a0", " ")
        self.assertNotIn("There is no measurement of llama.cpp with", page)
        self.assertIn("llama.cpp (general build)", re.sub(r"<[^>]+>", "", page))

    def test_a_newer_llama_cpp_beside_the_pinned_one_on_the_same_kind_of_file(self):
        """On a phone whose rows run llama.cpp's file for Snapdragon the pinned row is stamped b13368-snapdragon, and a newer release beside it
        with the release alone; the record's engineBuild says that it ran that file, too. They are one line, also after the move of the pin."""
        old, release, new = "b13368-snapdragon", "b13642", "b13642-snapdragon"
        for arm in ("llama.cpp", "llama.cpp-gpu"):
            with self.subTest(arm):
                self.setUp()
                self.subject = ["--subject", "llama.cpp"]
                for day, *rows in (("2026-12-09", (old, old, 30), (release, new, 20)), ("2026-12-16", (old, old, 30), (release, new, 20)), ("2026-12-23", (new, new, 20))):
                    self.results.session(day, [(arm, stamp, decode, 200, {"engineBuild": build}) for stamp, build, decode in rows], run=day[-2:])
                    text, changes = self.digest()
                    if len(rows) == 1:      # the pin has moved: the same file under its other stamp is no newer version
                        self.assertEqual((changes["cells"], changes["open"]), ([], []), text)
                    elif day == "2026-12-16":
                        self.assertIn(f"{new} is 33 % slower in decode than {old}", re.sub(r"\s+", " ", text.replace("\u00a0", " ")))
                lines = standings.build_lines(records.read(self.results.path))
                self.assertEqual([sorted({p["engine"] for p in line["every"]}) for line in lines], [[old, new]])
                self.assertNotIn("general build", self.page().replace("\u00a0", " "))

    def test_a_failed_row_of_the_newer_llama_cpp_is_one_row_under_both_of_its_names(self):
        """The list names the release that stands beside the pinned one, b13642, the records' build says b13642-snapdragon: one row without a number."""
        old, new = "b13368-snapdragon", "b13642-snapdragon"
        for arm, backend in (("llama.cpp", ""), ("llama.cpp-gpu", " backend=gpu")):
            with self.subTest(arm):
                self.setUp()
                self.subject = ["--subject", "llama.cpp"]
                row = f"android llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 file=Qwen3-0.6B-Q4_0.gguf{backend} engine-build={new} beside=b13642"
                self.results.session("2026-12-23", [(arm, old, 30, 200, {"engineBuild": old}), (arm, "b13642", 30, 200, {"engineBuild": new, "protocolFlags": ["engine-timeout"]})],
                                     run="23", rows_without_number=[{"row": row, "reason": "the engine did not end in time"}])
                missing = news.compute(records.read(self.results.path), "llama.cpp")["missing"]
                self.assertEqual([m["version"] for m in missing], ["b13642"])

    def test_a_snapdragon_row_whose_runs_ended_early_is_one_row(self):
        row = "android llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 file=Qwen3-0.6B-Q4_0.gguf engine-build=b13368-snapdragon"
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 35, 800), ("llama.cpp", "b13368-snapdragon", 45, 900, {"protocolFlags": ["engine-timeout"]})],
                             run="0001", rows_without_number=[{"row": row, "reason": "the engine did not end in time"}])
        self.assertIn("1 sent row gave no number.", self.digest()[0])

    def test_falls_between_two_days_are_counted(self):
        """Six numbers of the new version lie lower than the old one's of another day, too few repeats to say more: the text has the
        largest fall and how many more there are; where there is much else to say, it has their number."""
        import digest
        for day, version, decode in (("2026-12-09", "v0.20.0", 100), ("2026-12-16", "v0.21.0", 70)):
            self.results.session(day, [("litert-lm-gpu", version, decode, 1000, {"model": f"M{n}-1B"}) for n in range(6)], run=day[-2:])
        text, changes = self.digest()
        self.assertEqual((changes["changed"], changes["tell"], len(changes["open"])), (False, False, 6))
        self.assertRegex(text, r"\nNot decided: LiteRT-LM decode with M\d-1B on the Galaxy S26 \(cloud\), GPU: 100 with v0\.20\.0 \(9 Dec\), 70\.0 tokens per second with "
                               r"v0\.21\.0 \(16 Dec\), 30 % lower; too few repeats of one version to know how much this row varies\. "
                               r"5 more numbers fell on another day, not decided yet \(LiteRT-LM 5\)\.\n$")
        said = "6 numbers fell on another day, not decided yet (LiteRT-LM 6)."
        self.assertNotRegex(text, "slower|nothing changed")
        page = self.page()
        self.assertIn("Not decided: 6. More than 5 % apart, but the runs do not allow a verdict; 6 for the worse, 0 for the better", page)
        lines = {"change_line": lambda data, items, word: f"[{word}]", "own_lines": lambda data: ["[one]", "[other]"], "unlike_line": lambda data, same=False: "" if same else "[unlike]",
                 "versions": lambda data: "[versions]", "not_run": lambda data: "[missing]"}
        with unittest.mock.patch.multiple(digest, **lines):
            text = self.digest("--link", "[link]")[0]
        for part in ("[worse]", "got better", said, "[one] [other]", "[unlike]", "[versions]", "[missing]", "[link]"):
            self.assertIn(part, text)

    def test_a_change_names_the_row_of_its_list(self):
        row = f"android litert-lm {self.head} backend=gpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm context-tokens=2048"
        rows = ["# the pinned version", row, "", f"{row} engine-build=v0.21.0-pregpu beside=v0.21.0"]
        name = self.results.session("2026-12-23", [("litert-lm-gpu", "v0.20.0", 100, 1000), ("litert-lm-gpu", "v0.21.0", 70, 1000)], run="0001", list={"file": "week.cells"})
        for lines, found in ((rows, {"list": "week.cells", "line": 4, "row": rows[3]}), ([*rows, rows[3]], None), (rows[:1], None)):
            self.note(name, "list.cells", *lines)
            records._CELLS.clear()
            (cell,) = self.digest()[1]["cells"]
            self.assertEqual((cell["cell"], cell["before"]["engine"], cell["now"]["engine"]), (found, "v0.20.0", "v0.21.0"), len(lines))

    def pair_of_a_list(self, day, run, new=70, old=100, arm="litert-lm-gpu", listed=True, **more):
        """Two versions side by side, and the list that they were measured from."""
        backend = arm.rpartition("-")[2]
        row = f"android litert-lm {self.head} backend={backend} file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm context-tokens=2048 cooldown=30"
        name = self.results.session(day, [(arm, "v0.20.0", old, 1000), (arm, "v0.21.0", new, 1000)], run=run, list={"file": "week.cells"}, **more)
        self.note(name, "list.cells", *([row, f"{row} beside=v0.21.0"] if listed else ["# no row"]))
        records._CELLS.clear()

    NEXT = ("Which change in v0.21.0 made it slower? This prints the plan of a search and its price, and bills nothing; without --dry-run the search "
            "starts, first with about 15 billed phone minutes: ./bench bisect {} --route ddp:m1q-36 --dry-run")

    def test_slower_names_the_command_that_finds_the_change(self):
        """What to type next stands on a line of its own under "Slower", with the file, the number of that fall in it, and the phone."""
        import engine_bisect
        from engine_bisect_lib import digest_falls
        self.pair_of_a_list("2026-12-23", "0001")
        text = self.digest("--changes", "gs://a-bucket/page/0001.json")[0]
        first, second, *_ = text.splitlines()
        self.assertTrue(first.startswith("Slower: LiteRT-LM v0.21.0 is 30 % slower in decode than v0.20.0 with Qwen 3 0.6B"), first)
        self.assertEqual(second, self.NEXT.format("gs://a-bucket/page/0001.json:1"))
        file = os.path.join(self.results.path, "page", "changes.json")
        with unittest.mock.patch.dict("os.environ", CI=""):
            code, printed = self.run_command("digest", *self.subject)       # the file as it was written, where nothing else is said
        self.assertEqual((code, printed.splitlines()[-1]), (10, self.NEXT.format(f"{digest_falls.typed(file)}:1")), "the last line of the command")
        row, _, alert = engine_bisect.listed_fall(file, 1)
        self.assertEqual((alert["good"], alert["bad"], alert["metric"], alert["decided"], "beside=v0.21.0" in row), ("v0.20.0", "v0.21.0", "decode_tps", True, True))
        with unittest.mock.patch.dict("os.environ", CI=""):
            printed = self.run_command("digest", *self.subject, "--print")[1]
        self.assertEqual(printed.count("./bench bisect"), 1, "said once on one screen")
        with unittest.mock.patch.dict("os.environ", CI="true"):     # a log that may be public names no version, no phone and no bucket
            for show in ((), ("--print",)):
                self.assertNotRegex(self.run_command("digest", *self.subject, "--changes", "gs://a-bucket/page/0001.json", *show)[1], r"bisect|v0\.21|bucket|m1q")

    def test_one_fall_has_one_search(self):
        """The text, the terminal and the page can each name ./bench bisect for a fall: once on a screen, and everywhere the same row, versions,
        speed and phone."""
        import engine_bisect
        self.pair_of_a_list("2026-12-23", "0001")
        with unittest.mock.patch.dict("os.environ", CI=""):
            screen = self.run_command("digest", *self.subject, "--print")[1]
        self.assertIn("To look into one of them (", screen, "the other commands stay")
        (of_text,) = re.findall(r"\./bench bisect .*", screen)
        of_page = [c for c in map(html.unescape, re.findall("<pre>(.*?)</pre>", self.page())) if c.startswith("./bench bisect ")]

        def search(command):
            args = engine_bisect.parse_args(shlex.split(command.replace("<results>", self.results.path))[2:])
            row, _, alert = engine_bisect.alert_of(args)
            good, bad, metric = (alert["good"], alert["bad"], engine_bisect.METRICS[alert["metric"]]) if alert else (args.good, args.bad, args.metric)
            return re.sub(r" (beside|engine-build)=\S+", "", row), good, bad, metric, args.route, args.dry_run
        self.assertEqual([search(c) for c in of_page], [search(of_text)])

    def test_the_command_counts_the_falls_as_the_tool_does(self):
        """The largest fall is the third of the file; the ones of other runtimes and the rises have no number."""
        import engine_bisect
        row = f"android litert-lm {self.head} backend=gpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm context-tokens=2048"
        both = [("llama.cpp", "b1", 100, 1000), ("llama.cpp", "b2", 40, 2000)]
        name = self.results.session("2026-12-23", [*both, *(("litert-lm-gpu", v, d, p, {"task": t}) for t, now in ((HEAD, (80, 700)), ("short-chat", (50, 1000)))
                                                            for v, d, p in (("v0.20.0", 100, 1000), ("v0.21.0", *now)))], run="0001", list={"file": "week.cells"})
        self.note(name, "list.cells", *(line for task in (HEAD, "short-chat") for line in (row.replace(HEAD, task), f"{row.replace(HEAD, task)} beside=v0.21.0")))
        records._CELLS.clear()
        text = self.digest()[0]
        file, number, _ = re.search(r"\./bench bisect (\S+):(\d+) (--route)", text).groups()
        said = re.match(r"Slower: LiteRT-LM v0\.21\.0 is (\d+) % slower in (decode|prompt speed)", text)
        _, _, alert = engine_bisect.listed_fall(file, int(number))
        self.assertEqual((int(said[1]), {"decode": "decode_tps", "prompt speed": "prefill_tps"}[said[2]]), (round(-alert["pct"]), alert["metric"]), text)

    def test_no_command_where_the_tool_cannot_search(self):
        """It is not offered for what is not called slower, a row that no list names, or a phone that the tool does not know."""
        for n, (more, says) in enumerate((({"listed": False}, "Slower: "), ({"new": 96}, ""), ({"phone": {**PHONE, "ddp": {"deviceId": "nobody-1"}},
                                                                                              "device_identifier": "X (DDP nobody-1)"}, "Slower: "))):
            with self.subTest(more):
                self.setUp()
                self.pair_of_a_list("2026-12-23", "0001", **more)
                text = self.digest()[0]
                self.assertTrue(text.startswith(says), text)
                self.assertNotIn("bench bisect", text + self.run_command("digest", *self.subject)[1])
        self.setUp()
        self.lab_phone()
        self.pair(more=[{"each": each} for each in ([(49.0, 480.0), (49.5, 490.0), (50.5, 510.0), (51.0, 520.0)],
                                                    [(52.0, 380.0), (52.8, 390.0), (53.2, 410.0), (54.0, 420.0)])], runs=4)
        text = self.digest("--next", "2026-12-30")[0]
        self.assertIn("ot decided yet: 20 % lower in one session; the next session is 30 December 2026.", text)
        self.assertNotIn("bench bisect", text)
        self.fresh()
        self.pair_that_fell()
        text = self.digest("--next", "2026-12-30")[0]
        self.assertIn("ot decided yet: 30 % lower in one session (4 of 4 pairs the same way); the next session is 30 December 2026.", text)
        self.assertNotIn("bench bisect", text)

    def test_the_next_step_after_a_second_night(self):
        """Whoever was told of the first night gets the command with the confirmation; later runs name it on the screen, and the text stays one line."""
        self.lab_phone()
        for day, run in (("2026-12-23", "0001"), ("2026-12-24", "0002"), ("2026-12-25", "0003")):
            self.pair_of_a_list(day, run, new=60, arm="litert-lm-cpu")
            text, changes = self.digest()
            with unittest.mock.patch.dict("os.environ", CI=""):
                printed = self.run_command("digest", *self.subject)[1]
            with self.subTest(run):
                if "ot decided yet" in text:
                    self.assertNotIn("bench bisect", text + printed)
                elif changes["cells"] or changes["tell"]:
                    self.assertRegex(text, r"(?m)^(Slower|Confirmed by a second session): .*\nWhich change in v0\.21\.0 made it slower\? .* \./bench bisect ")
                else:
                    self.assertEqual(len(text.splitlines()), 1, text)
                    self.assertIn("Still slower: ", text)
                    self.assertIn("./bench bisect ", printed.splitlines()[-1])
        self.assertIn("Still slower: ", text)

    def test_the_command_keeps_its_line_in_a_full_text(self):
        import digest
        self.pair_of_a_list("2026-12-23", "0001")
        lines = {"change_line": lambda data, items, word: f"[{word}]", "confirmed_line": lambda data: "[confirmed]", "failed_line": lambda data, tell: "[failed]",
                 "own_lines": lambda data: ["[one]", "[other]"], "unlike_line": lambda data, same=False: "" if same else "[unlike]", "back_line": lambda data: "[back]",
                 "versions": lambda data: "[versions]", "not_run": lambda data: "[missing]", "first_line": lambda data, short=False: "[first]"}
        for change in (lines["change_line"], lambda data, items, word: "[worse]" if word == "worse" else ""):
            with unittest.mock.patch.multiple(digest, **{**lines, "change_line": change}):
                text = self.digest("--link", "[link]")[0].splitlines()
            self.assertEqual((text[0].startswith("[worse]"), text[1].startswith("Which change in v0.21.0 "), text[1].endswith(" --dry-run"), text[-1], len(text)),
                             (True, True, True, "[link]", 5), text)
            for part in ("[confirmed]", "[failed]", "[one] [other]", "[back]", "[unlike]", "[versions]", "[missing]", "[first]"):
                self.assertIn(part, "\n".join(text))

    def test_the_command_keeps_its_line_beside_numbers_that_nobody_can_tell(self):
        """However much else there is to say or not, on the night of a fall and on the one that confirms it: at most five lines, the command on
        the second, the link at the end, and no part is lost."""
        import digest
        parts = {"back_line": "[back]", "unlike_line": "[unlike]", "not_run": "[missing]", "failed_line": "[failed]", "own_lines": "[own]", "still_line": "[still]"}
        released = {"versions": "[versions]", "better": "[better]"}     # said only where something was released
        for night, says, more in (("a new fall", "[worse]", {**released, "confirmed_line": "[confirmed]"}), ("a fall confirmed", "Confirmed by a second session: ", {}),
                                  ("a fall confirmed, and a release", "Confirmed by a second session: ", released)):
            self.setUp()
            for n, day in enumerate(("2026-12-23",) if night == "a new fall" else ("2026-12-16", "2026-12-23"), 1):
                self.pair_of_a_list(day, f"{n:04d}", new=60)
                self.results.session(day, [("litert-lm-cpu", version, 20, 200) for version in ("v0.20.0", "v0.21.0")], run=f"{n:04d}", runs=2, tag="few", at="11:00")
                if "release" in night:
                    self.results.session(day, [("llama.cpp", f"b{n}", 100, 1000)], run=f"{n:04d}", tag="other", at="12:00")
            seen, text_of = [], digest.text
            with unittest.mock.patch.object(digest, "text", lambda *a, **k: seen.append(a[0]) or text_of(*a, **k)):
                self.digest()
            data, all_ = seen[0], {**parts, **more}
            self.assertEqual((bool(data["changes"]["few"]), bool(data["changes"]["new"]), bool(digest.confirmed(data)), bool(data["changes"]["versions"])),
                             (True, night == "a new fall", night != "a new fall", night != "a fall confirmed"), night)
            for some in itertools.product((False, True), repeat=len(all_)):
                on = {name for name, there in zip(all_, some) if there}
                say = {name: (lambda data, *a, words=words * (name in on), **k: words) for name, words in all_.items() if name not in ("better", "own_lines")}
                say["own_lines"] = lambda data: ["[own]"] * ("own_lines" in on)
                say["change_line"] = lambda data, items, word: {"worse": "[worse]" * (night == "a new fall"), "better": "[better]" * ("better" in on)}[word]
                say["by_runtime"] = lambda data, items: "[better]"
                with unittest.mock.patch.multiple(digest, **say):
                    text = text_of(data, "[link]", "changes.json")
                lines = text.splitlines()
                with self.subTest(night, on=sorted(on)):
                    self.assertLessEqual(len(lines), 5, text)
                    self.assertEqual((lines[0].startswith(says), lines[1].startswith("Which change in v0.21.0 "), lines[1].endswith(" --dry-run"), lines[-1]),
                                     (True, True, True, "[link]"), text)
                    for part in ["Cannot tell for ", *(all_[name] for name in on)]:
                        self.assertIn(part, text)

    def test_a_pair_that_says_nothing_about_a_change(self):
        """Two versions side by side: with an unlike clock at the start, or with two runs. The last run alone is told, with the row of its list."""
        row = f"android litert-lm {self.head} backend=cpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm context-tokens=2048"
        rows = [row, f"{row} engine-build=v0.21.0 beside=v0.21.0"]
        for n, (new, runs, why) in enumerate((({}, 3, ""), ({"start_mhz": 2900.0}, 3, "clock"), ({}, 2, "fewer than 3 counted runs"), ({}, 3, ""))):
            name = self.results.session(f"2026-12-{7 * n + 1:02d}", [("litert-lm-cpu", "v0.20.0", 20, 100), ("litert-lm-cpu", "v0.21.0", 20, 82, new)],
                                        run=f"{n + 1:04d}", runs=runs, list={"file": "week.cells"})
            self.note(name, "list.cells", *rows)
            records._CELLS.clear()
            found = self.digest()[1]["not_counted"]
            self.assertEqual({(c["metric"], c["sitting"], c["cell"]["row"]) for c in found}, {(m, name, rows[1]) for m in ("decode_tps", "prefill_tps") if why})
            self.assertTrue(all(why in c["why"] for c in found), found)

    def test_a_row_that_a_device_can_never_run_is_on_the_page_only(self):
        """The words are the ones that the runner writes: with others, the text would repeat the row every week."""
        source = "".join(open(os.path.join(records.ROOT, *path), encoding="utf-8").read() for path in (
            ("scripts", "cloud_week", "android.py"), ("android", "ddp", "run_ddp.py"), ("scripts", "cloud_week", "session.py")))
        for words in news.NEVER:
            self.assertTrue(words in source or words.replace(" ", "-") in source, words)
            self.results.session(f"2026-12-{len(words) % 20 + 1:02d}", [self.ours], run=f"{len(words) % 20 + 1:04d}", rows_without_number=[
                {"row": f"android llama.cpp ggml-org/{model}-GGUF native-benchmark-1024x256 backend=gpu", "reason": why} for model, why in (("A-1B", words), ("B-1B", "the phone was lost"))])
            text, changes = self.digest()
            self.assertEqual([m["never"] for m in changes["without_number"]], [True, False])
            self.assertIn("1 sent row gave no number. llama.cpp with B-1B on the Galaxy S26 (cloud), GPU: the phone was lost.", text)
            self.assertNotIn(words, text)
            self.assertIn(words[1:], self.page().replace("&#x27;", "'"))

    def test_two_versions_of_one_row_are_two_rows(self):
        """A sitting whose list nobody has measured one row with both versions, as many rows as it expected: what the run before had
        more is no loss."""
        old, new = (("litert-lm-gpu", version, 100, 1000) for version in ("v0.21.0", "v0.22.0"))
        self.results.session("2026-12-16", [old, self.theirs], run="0001", cells="matrices/nowhere.cells")
        self.results.session("2026-12-23", [old, new], run="0002", cells="matrices/nowhere.cells", cells_expected=2)
        self.assertEqual(self.missing(), [])

    def weeks_of_two(self, *weeks):
        """v1.4.0 and v1.5.0 side by side in one session a week, on the GPU: weeks = (the decode speed of v1.5.0, its options, those of
        v1.4.0, which reads 100). -> (text, changes) of the last one."""
        for speed, *options in weeks:
            self.week = getattr(self, "week", 0) + 1
            new, old = [*options, {}, {}][:2]
            self.pair((100.0, 1000.0), (speed, 1000.0), "litert-lm-gpu", more=(old, new), day=str(datetime.date(2026, 12, 2) + datetime.timedelta(days=7 * self.week)),
                      run=f"{self.week:04d}")
        return self.digest()

    def test_an_alarm_that_does_not_hold_is_taken_back(self):
        text, changes = self.weeks_of_two((80.0,))
        self.assertEqual((len(changes["cells"]), changes["back"]), (1, []))
        text, changes = self.weeks_of_two((100.0,))
        self.assertEqual((changes["changed"], changes["cells"], changes["open"], changes["still"], changes["tell"]), (False, [], [], [], True))
        (back,) = changes["back"]
        self.assertEqual((back["metric"], back["before"]["value"], back["now"]["value"], back["was"], back["tell"]),
                         ("decode_tps", 100, 100, {"day": "2026-12-09", "value": 80, "prev_value": 100, "called": True, "times": 1, "answer": None}, True))
        self.assertIn("16 December 2026: nothing new (3 comparisons with an older version, 4 with earlier runs of the same version). Not confirmed: the 20 % fall of 9 Dec "
                      "did not come back. LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with v1.4.0, 100 tokens per second with v1.5.0.", text)
        page = self.page()
        self.assertIn("An earlier run said it, and the last one does not show it any more: 1</h3>", page)
        self.assertIn("the 20\u00a0% fall of 9 Dec did not come back</small>", page)
        self.assertEqual((self.weeks_of_two((100.0,))[1]["back"], self.digest()[1]["tell"]), ([], False), "said once")

    def test_the_next_session_answers_whatever_it_shows(self):
        """The same speed takes the fall back, and so does the other direction, which is told behind it: each is one message, and the week after there is
        none. A session with runs that overlap says nothing, so the fall stands as it was."""
        lapped = {"each": [(70.0, 1000.0), (100.0, 1000.0), (102.0, 1000.0)]}
        where = "decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with v1.4.0, "
        for second, said, found in (((88.0, {}, lapped), "Still slower: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 ", (False, False, 0)),
                                    ((98.0,), f"Not confirmed: of the 40 % fall of 9 Dec 2 % is left. LiteRT-LM {where}98.0 tokens per second with v1.5.0.", (False, True, 1)),
                                    ((120.0,), f"Not confirmed: the 40 % fall of 9 Dec did not come back. LiteRT-LM {where}120 tokens per second with v1.5.0.\n"
                                               "Faster: LiteRT-LM v1.5.0 is 20 % faster in decode than v1.4.0 ", (True, True, 1))):
            self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
            self.weeks_of_two((60.0,))
            text, changes = self.weeks_of_two(second)
            self.assertIn(said, text)
            self.assertEqual((changes["changed"], changes["tell"], len(changes["back"]), changes["open"]), (*found, []))
            changes = self.weeks_of_two(second)[1]
            self.assertEqual((changes["changed"], changes["tell"], changes["back"]), (False, False, []))

    def test_a_faster_version_names_the_speed_it_returned_to(self):
        for before, speed, options, want in ((65.0, 100.0, {}, True), (65.0, 95.0, {}, True), (65.0, 90.0, {}, False), (65.0, 125.0, {}, False),
                                             (112.0, 100.0, {}, False), (65.0, 100.0, {"way": "+three-pass"}, False)):
            with self.subTest(before=before, speed=speed, options=options):
                self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
                self.pair((100.0, 1000.0), (before, 1000.0), "litert-lm-gpu", names=("v0.19.0", "v0.20.0"), day="2026-10-07", run="0001")
                self.pair((65.0, 1000.0), (speed, 1000.0), "litert-lm-gpu", names=("v0.20.0", "v0.21.0"), more=(options, options), day="2026-10-14", run="0002")
                text, _ = self.digest()
                faster = next(line for line in text.splitlines() if line.startswith("Faster:"))
                self.assertIn("v0.21.0", faster)
                self.assertIn("v0.20.0", faster)
                self.assertEqual("back at the speed of v0.19.0" in faster, want, text)

    def test_a_slower_version_is_not_a_return_from_a_fall(self):
        self.pair((100.0, 1000.0), (60.0, 1000.0), "litert-lm-gpu", names=("v0.19.0", "v0.20.0"), day="2026-10-07", run="0001")
        self.pair((150.0, 1000.0), (100.0, 1000.0), "litert-lm-gpu", names=("v0.20.0", "v0.21.0"), day="2026-10-14", run="0002")
        text, _ = self.digest()
        self.assertIn("Slower: LiteRT-LM v0.21.0", text)
        self.assertNotIn("back at the speed of", text)

    def test_a_fall_that_was_taken_back_and_comes_again_is_told_again(self):
        """As a new one: told, and confirmed by the session after it."""
        for speeds, want in (((60.0, 100.0, 60.0, 60.0, 60.0, 100.0, 100.0), ["Slower (told)", "Not confirmed (told)", "Slower (told)", "Confirmed (told)", "Still slower", "No longer slower (told)", ""]),
                             # with a level week between, the version fell below its own earlier runs
                             ((60.0, 100.0, 100.0, 60.0, 60.0), ["Slower (told)", "Not confirmed (told)", "", "Not decided yet (told)", "Confirmed (told)"])):
            self.results, self.week, got = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0, []
            for speed in speeds:
                text, changes = self.weeks_of_two((speed,))
                got.append(next((words for words in ("Not confirmed", "No longer slower", "Confirmed", "Not decided yet", "Slower", "Lower", "Still slower") if words in text), "")
                           + (" (told)" if changes["changed"] or changes["tell"] else ""))
            self.assertEqual(got, want)

    def course(self, speeds, beside=0, before=()):
        """One session a week with v1.5.0 at these decode speeds, v1.4.0 (100) beside it in the first `beside` weeks; before: the weeks
        that one version measured alone, (version, speed). -> what each week of `speeds` says, * = somebody is told, + = with the day of
        a recovery."""
        self.results, got = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), []
        for week, (version, speed) in enumerate((*before, *(("v1.5.0", speed) for speed in speeds))):
            rows = [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0)] if len(before) <= week < len(before) + beside else []
            self.results.session(str(datetime.date(2026, 10, 1) + datetime.timedelta(days=7 * week)), [*rows, ("litert-lm-gpu", version, speed, 1000.0)],
                                 run=f"{week + 1:04d}")
            if week < len(before):
                continue
            self.text, self.changes = self.digest()
            found = [c for key in ("cells", "open") for c in self.changes[key] if c["metric"] == "decode_tps" and "recovered" in c]
            self.assertEqual("It had recovered on " in self.text, bool(found), self.text)
            self.assertLessEqual(sum(self.text.count(words) for words in ("Slower: ", "Lower: ", "Not decided yet: ", "Still ", "When last measured")), 1, self.text)
            got.append(next((words for words in ("Not confirmed", "No longer", "Confirmed", "Not decided yet", "Slower", "Lower", "alone it is back", "Still", "When last measured")
                             if words in self.text), "") + "*" * (self.changes["changed"] or self.changes["tell"]) + "+" * bool(found))
        return got

    def test_a_fall_that_comes_again_after_a_recovery_is_told_again(self):
        """However the older version was measured, and with one level week between the two falls. A speed that only stays low, or comes
        half way back, is told and confirmed once. On days of its own a new version is called lower after its second night, so one low week
        tells nobody anything ("")."""
        level = [("v1.4.0", 100.0 + n % 3) for n in range(6)]
        first, told, sure = "Slower*", "Not decided yet*+", "Lower*+"
        for name, how, again, stays, half in (
                ("beside it every week", {"beside": 9}, [first, "Not confirmed*", "Slower*+", "Confirmed*", "No longer*"], [first, "Confirmed*", "Still"], None),
                ("beside it in two weeks", {"beside": 2}, [first, "Not confirmed*", told, sure, "No longer*"], [first, "Confirmed*", "When last measured"], None),
                ("on days before it", {"before": level}, ["", "", told, sure, "No longer*"], ["", "Lower*", "Still"], None),
                ("never, two weeks of its own before", {"before": [("v1.5.0", 100.0), ("v1.5.0", 101.0)]},
                 ["Not decided yet*", "Not confirmed*", told, sure, "No longer*"], ["Not decided yet*", "Lower*", "Still"], None)):
            with self.subTest(name):
                self.assertEqual(self.course((60.0, 100.0, 60.0, 60.5, 100.0), **how), again)
                self.assertEqual(self.course((60.0, 60.5, 60.0), **how), stays)
                self.assertEqual(self.course((60.0, 80.0, 60.0), **how), half or stays)
        # two and three low weeks before the recovery, and again and again
        self.assertEqual(self.course((60.0, 60.5, 100.0, 60.0), beside=3)[2:], ["No longer*", told])
        self.assertEqual(self.course((60.0, 60.5, 100.0, 101.0, 60.0), beside=9)[2:], ["No longer*", "", "Slower*+"])
        self.assertEqual(self.course((60.0, 60.5, 60.0, 100.0, 60.0), before=[("v1.5.0", 100.0)] * 2)[3:], ["No longer*", told])
        self.assertEqual(self.course((60.0, 100.0, 60.0, 100.0, 60.0), beside=2)[2:], [told, "Not confirmed*", told])

    def test_a_build_of_ones_own_that_falls_again_is_told_in_one_line(self):
        """Beside the release: two low weeks, two level ones, and low again. The run before was higher, and that is the same fall."""
        for week, speed in enumerate((60.0, 60.5, 100.0, 100.5, 60.0)):
            self.results.session(str(datetime.date(2026, 10, 1) + datetime.timedelta(days=7 * week)),
                                 [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-gpu", "own-main-0a1b2c3-1234abcd", speed, 1000.0)], run=f"{week + 1:04d}")
            text, changes = self.digest()
        self.assertEqual((text.count("60.0"), changes["changed"]), (1, True), text)
        self.assertIn(", measured side by side, one session so far. ", text)
        self.assertIn(" It had recovered on 15 Oct.", text)

    def test_a_fall_that_comes_again_on_a_lab_phone_that_runs_in_turns(self):
        """Its processor is read pair by pair. The older version is beside it in the first two weeks only."""
        for n, (new, said, tell) in enumerate(((300.0, "Not decided yet: 70 % lower in one session (4 of 4 pairs the same way); ", True), (1000.0, "Not confirmed: the 70 % fall of 9 Dec ", True),
                                               (300.0, "Not decided yet: 70 % lower in one session; ", True)), 1):
            rows = [("litert-lm-cpu", "v1.4.0", 40.0, 1000.0)] if n < 3 else []
            self.results.session(f"2026-12-{2 + 7 * n:02d}", [*rows, ("litert-lm-cpu", "v1.5.0", 40.0, new)], run=f"{n:04d}", runs=5, job=True)
            text, changes = self.digest()
            self.assertIn(said, text)
            self.assertEqual(changes["tell"], tell, text)
        self.assertIn(" It had recovered on 16 Dec.", text)
        self.assertEqual([c["recovered"] for c in changes["open"] if c["tell"]], ["2026-12-16"])

    def test_a_session_with_one_launch_a_side_does_not_make_a_loss_the_past(self):
        for n, runs in enumerate((4, 4, 1), 1):
            self.results.session(f"2026-12-{19 + n}", [("litert-lm-gpu", "v1.4.0", 100.0, 1000), ("litert-lm-gpu", "v1.5.0", 70.0, 1000)], run=f"{n:04d}", runs=runs)
        page = self.page()
        self.assertRegex(page, r"30.% vs v1\.4\.0</small>")
        self.assertNotRegex(page, r"21 Dec: 30.% slower")

    def test_the_words_of_a_fall_that_comes_again(self):
        self.course((60.0, 100.0, 60.0), beside=2)
        self.assertEqual(self.text, "LiteRT-LM v1.5.0 on Galaxy S26 (cloud), 15 October 2026. Not decided yet: 40 % lower in one session; no session is planned. "
                                    "LiteRT-LM v1.5.0 decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU read 60.0 tokens per second, the run before (8 Oct) 100. "
                                    "It had recovered on 8 Oct.\n")
        (fall,) = self.changes["open"]
        self.assertEqual((fall["tell"], fall["recovered"], fall["before"]["day"], fall["now"]["day"]), (True, "2026-10-08", "2026-10-08", "2026-10-15"))
        self.assertIn("; it had recovered on 8 Oct</small>", self.page())
        self.course((60.0, 100.0, 60.0), beside=3)
        self.assertTrue(self.text.startswith("Slower: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 to "
                                             "60.0 tokens per second, measured side by side, one session so far. It had recovered on 8 Oct.\n"), self.text)
        self.assertEqual([c["recovered"] for c in self.changes["cells"]], ["2026-10-08"])
        # runs that overlap, with 12 % of the loss left, say nothing: they are passed over, and the next low session confirms
        self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
        text, changes = self.weeks_of_two((60.0,), (88.0, {}, {"each": [(70.0, 1000.0), (100.0, 1000.0), (102.0, 1000.0)]}), (60.0,))
        self.assertTrue(text.startswith("Confirmed by a second session: "), text)
        self.assertNotIn("recovered", text + json.dumps(changes) + self.page())

    def test_a_fall_that_was_not_decided_and_is_gone_is_taken_back(self):
        """Nobody called it slower, so the words are "no longer lower". Another runtime's fall was not told and is not taken back."""
        self.lab_phone()
        for arm, names, told in (("llama.cpp", ("b13000", "b13500"), False), ("litert-lm-cpu", ("v1.4.0", "v1.5.0"), True)):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            self.pair((50.0, 500.0), (50.0, 400.0), arm, names, day="2026-12-16")
            self.assertEqual(self.digest()[1]["tell"], told)
            self.pair((50.0, 500.0), (50.0, 500.0), arm, names, run="0002")
            text, changes = self.digest()
            self.assertEqual((changes["tell"], changes["open"], [(c["metric"], c["said"]) for c in changes["back"]]),
                             (told, [], [("prefill_tps", "the 20 % fall of 16 Dec did not come back")] if told else []))
        self.assertIn("Not confirmed: the 20 % fall of 16 Dec did not come back. LiteRT-LM prompt speed with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU: 500 with v1.4.0, "
                      "500 tokens per second with v1.5.0.", text)

    def test_a_release_that_runs_alone_is_told_as_it_was_beside_the_older_version(self):
        """The older version ran beside it for two weeks. Without it no run can say that the release is still slower, nor that it is not."""
        self.weeks_of_two((60.0,), (60.0,))
        for speed in (60.0, 80.0):
            self.week += 1
            day = datetime.date(2026, 12, 2) + datetime.timedelta(days=7 * self.week)
            self.results.session(str(day), [("litert-lm-gpu", "v1.5.0", speed, 1000)], run=f"{self.week:04d}")
            text, changes = self.digest()
            self.assertIn(": nothing new (2 comparisons with earlier runs of the same version). When last measured side by side, on 16 December 2026: LiteRT-LM v1.5.0 "
                          "was 40 % slower in decode than v1.4.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 to 60.0 tokens per second, in 2 sessions at least 12 hours apart. "
                          f"Alone it read {speed:.1f} on {day.day} Dec.\n", text)
            self.assertNotRegex(text, "[Ss]till|[Nn]o longer|confirmed")
            self.assertEqual((changes["changed"], changes["tell"], changes["back"], [(c["metric"], c["now"]["day"], c["in_this_run"]) for c in changes["still"]]),
                             (False, False, [], [("decode_tps", "2026-12-16", False)]))
            page = self.page()
            self.assertIn("Worse when both versions last ran side by side, which this run did not measure: 1</summary>", page)
            self.assertRegex(page, rf">{speed:.3g}\.?0?</a>[^\n]*?<small>16 Dec: 40.% slower than v1\.4\.0</small>")
            self.assertIn("both ran side by side on that day, and this number is newer", page)
            self.assertNotRegex(page, "vs v1.4.0|[Ss]till worse")
            self.assertEqual(self.board(), ([], [], ""))
        text, changes = self.weeks_of_two((60.0,))      # a later run has both again
        self.assertIn("Still slower: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 ", text)
        self.assertEqual([c["in_this_run"] for c in changes["still"]], [True])

    def alone(self, *speeds, **options):
        """More weeks of v1.5.0 with nothing beside it -> (text, changes) of the last one."""
        for speed in speeds:
            self.week += 1
            self.results.session(str(datetime.date(2026, 12, 2) + datetime.timedelta(days=7 * self.week)), [("litert-lm-gpu", "v1.5.0", speed, 1000)],
                                 run=f"{self.week:04d}", **options)
        return self.digest()

    def test_a_release_that_is_back_at_the_old_speed_alone_is_told_once(self):
        """Whoever heard "slower" hears it. It settles nothing: the loss stays open until both versions run in one session."""
        self.weeks_of_two((60.0,), (60.0,))
        words = ("alone it is back at the old speed since 30 Dec; on 16 Dec it read 60.0 beside v1.4.0 with 100, and no session with both versions has decided it since")
        text, changes = self.alone(80.0, 101.0)
        self.assertTrue(text.startswith(f"LiteRT-LM v1.5.0 reads 101 tokens per second in decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: {words}.\n"
                                        "LiteRT-LM v1.5.0 on Galaxy S26 (cloud), 30 December 2026: nothing else is new ("), text)
        self.assertNotRegex(text, "[Ss]lower|When last measured")
        (told,) = changes["back_alone"]
        self.assertEqual((changes["changed"], changes["tell"], changes["back"], len(changes["still"]), told["tell"], told["said"], told["since"]),
                         (False, True, [], 1, True, words, "2026-12-30"))
        self.assertIsNone(told["row"], "this folder does not hold the list")
        self.assertEqual((told["before"]["value"], told["before"]["version"], told["now"]["value"], told["now"]["sitting"], told["was"]["value"], told["worse"]),
                         (100.0, "v1.4.0", 101.0, "2026-12-30-cloud-week-m1q-36-android", 60.0, False))
        page = self.page()
        self.assertIn('<a href="#changed">1 number is back at the old speed, measured without the older version</a>', page)
        self.assertIn("<h3>Back at the old speed, measured without the older version: 1</h3>", page)
        self.assertIn(words, page)
        self.assertNotRegex(page, "Worse when both versions last ran side by side|was worse than v1.4.0 when last measured")
        # the weeks after it: no message, and the number stands with what is missing. Nor when it swings: once a loss
        for speeds, said in (((99.0,), "Alone it read 99.0 on 6 Jan: back at the old speed since 30 Dec, and no session with both versions has decided it since."),
                             ((85.0,), "Alone it read 85.0 on 13 Jan."), ((100.0,), "Alone it read 100 on 20 Jan: back at the old speed since 20 Jan, and no session ")):
            text, changes = self.alone(*speeds)
            self.assertIn("When last measured side by side, on 16 December 2026: LiteRT-LM v1.5.0 was 40 % slower in decode than v1.4.0 ", text)
            self.assertIn(said, text)
            self.assertEqual((changes["tell"], [c["tell"] for c in changes["back_alone"]]), (False, [] if speeds == (85.0,) else [False]), text)
        for speed, back, said in ((100.0, 1, "No longer slower: LiteRT-LM decode with "), (60.0, 0, "Still slower: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 ")):
            with self.subTest(both=speed), self.other_course():
                text, changes = self.weeks_of_two((speed,))         # a run with both again
                self.assertEqual((len(changes["back"]), changes["back_alone"], len(changes["slower_again"]), changes["tell"]), (back, [], 1 - back, True), text)
                self.assertIn(said, text)

    @contextlib.contextmanager
    def other_course(self):
        """The weeks go on in a copy of the folder, and after it in the folder itself."""
        kept, week = self.results.path, self.week
        self.results.path = shutil.copytree(kept, os.path.join(tempfile.mkdtemp(dir=os.path.dirname(kept)), "results"))
        yield
        self.results.path, self.week = kept, week

    def test_a_release_that_is_slower_again_after_it_was_back_alone(self):
        """Whoever heard "back at the old speed" hears that it is not, in the run that shows it, and once. A session that decides nothing says nothing."""
        both, alone = self.weeks_of_two, self.alone
        lapped = 60.0, {"spread": 0.3}, {"spread": 0.3}
        both((60.0,), (60.0,))
        text, changes = alone(101.0)
        self.assertEqual(([c["tell"] for c in changes["back_alone"]], changes["slower_again"]), ([True], []))
        where = "is 40 % slower in decode than v1.4.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 to 60.0 tokens per second, "
        for name, before, week, said in (
                ("beside the older one", (), lambda: both((60.0,)), "Still slower: LiteRT-LM v1.5.0 " + where + "measured side by side, in 3 sessions at least 12 hours apart. Alone it had read 101 on 23 Dec."),
                ("beside it, after a session that decided nothing", (lapped,), lambda: both((60.0,)), "Still slower: LiteRT-LM v1.5.0 " + where),
                ("alone", (), lambda: alone(62.0), "When last measured side by side, on 16 December 2026: LiteRT-LM v1.5.0 " + where.replace("is", "was", 1))):
            with self.subTest(name), self.other_course():
                for options in before:
                    text, changes = both(options)
                    self.assertEqual((changes["tell"], changes["slower_again"]), (False, []), text)
                text, changes = week()
                self.assertTrue(text.startswith(said), text)
                (again,) = changes["slower_again"]
                now, day = (62.0, "30 Dec") if name == "alone" else (60.0, "")
                self.assertIn(f". Alone it read 62.0 on {day}, after 101 on 23 Dec.\n" if day else ". Alone it had read 101 on 23 Dec.\n", text)
                self.assertEqual((changes["tell"], changes["changed"], changes["back_alone"], again["tell"], again["worse"], again["now"]["value"], again["now"]["sitting"], again["had_read"]),
                                 (True, False, [], True, True, now, changes["sittings"][0], {"day": "2026-12-23", "value": 101.0}))
                self.assertIn("nothing else is new (", text)
                self.assertEqual(text.count("40 % slower in decode"), 1, text)
                page = self.page()
                self.assertIn('<a href="#changed">1 number is slower again, after the newer version alone had read the old speed</a>', page)
                self.assertIn("<h3>Slower again, after the newer version alone had read the old speed: 1</h3>", page)
                self.assertIn(again["said"], page)
                self.assertNotRegex(page, "Still worse, as an earlier run said|Worse when both versions last ran side by side|is still worse|was worse than v1.4.0 when")
                self.assertEqual("<span class=state>slower again</span>" in page, name != "alone", "the picture has what both versions did")
                # once, and whoever heard it hears the next turn too
                text, changes = week()
                self.assertEqual((changes["tell"], changes["slower_again"]), (False, []), text)
                text, changes = alone(100.0)
                self.assertEqual((changes["tell"], [c["tell"] for c in changes["back_alone"]]), (True, [True]), text)
        # nearer to the old speed than to the loss is neither of the two, and so is a number of two runs
        for speed, more in ((85.0, {}), (60.0, {"runs": 2})):
            with self.subTest(speed=speed), self.other_course():
                for each, options in ((speed, more), (100.0, {})):
                    text, changes = alone(each, **options)
                    self.assertEqual((changes["tell"], changes["slower_again"]), (False, []), text)
        # a run with both had ended the loss: the fall after it is a new one, with the day of that run
        with self.other_course():
            both((100.0,))
            alone(100.0)
            text, changes = both((60.0,))
            self.assertEqual((changes["changed"], changes["slower_again"]), (True, []), text)
            self.assertIn(". It had recovered on 30 Dec.\n", text)
        # another runtime's loss calls nobody
        both((60.0,))
        for subject, called, first in (("LiteRT-LM", 1, "Still slower: "), ("llama.cpp", 0, "llama.cpp (no new number)")):
            self.run_command("digest", "--subject", subject)
            with open(os.path.join(self.results.path, "page", "changes.json")) as fh, open(os.path.join(self.results.path, "page", "digest.txt")) as words:
                found, text = json.load(fh), words.read()
            self.assertEqual((len(found["slower_again"]), found["tell"]), (called, bool(called)), subject)
            self.assertTrue(text.startswith(first), text)

    def test_a_session_with_both_that_decides_nothing_is_not_denied(self):
        """And a number far above the old speed is not called the old speed alone."""
        lapped = 60.0, {"spread": 0.3}, {"spread": 0.3}
        for weeks, speed, said in ((((60.0,), lapped), 101.0, "back at the old speed since 23 Dec; on 9 Dec it read 60.0 beside v1.4.0 with 100, and no session with both versions has decided it since."),
                                   (((60.0,), (60.0,)), 135.0, "back at the old speed or above it since 23 Dec; on 16 Dec it read 60.0 beside v1.4.0 with 100, and no session ")):
            self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
            self.weeks_of_two(*weeks)
            self.assertIn(f"alone it is {said}", self.alone(speed)[0])
            self.assertIn(f"Alone it read {speed - 1:.0f} on 30 Dec: {said.split(';')[0]}, and no session ", self.alone(speed - 1)[0])

    def test_when_a_release_alone_is_not_called_back(self):
        self.weeks_of_two((60.0,))
        text, changes = self.alone(94.0)
        self.assertEqual((changes["tell"], changes["back_alone"]), (False, []), "6 % are left of the loss")
        text, changes = self.alone(100.0, runs=2)
        self.assertEqual((changes["tell"], changes["back_alone"]), (False, []), "two runs are too few to say so")
        text, changes = self.alone(100.0)
        self.assertEqual((changes["tell"], [c["since"] for c in changes["back_alone"]]), (True, ["2026-12-30"]), text)
        # another runtime than the one the text is about, and a number of another way of measuring
        for subject, way, told in (("llama.cpp", {}, []), ("litert-lm", {"way": "+three-pass"}, [])):
            self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
            self.weeks_of_two((60.0,), (60.0,))
            self.results.session("2026-12-23", [("litert-lm-gpu", "v1.5.0", 100.0, 1000, way)], run="0003")
            self.run_command("digest", "--subject", subject)
            with open(os.path.join(self.results.path, "page", "changes.json")) as fh:
                self.assertEqual([c["said"] for c in json.load(fh)["back_alone"]], told, (subject, way))
        # a session that has the older version too, measured in another way, is none without it
        self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
        text, changes = self.weeks_of_two((60.0,), (60.0,), (100.0, {}, {"way": "+three-pass"}))
        self.assertEqual((changes["tell"], changes["back_alone"], len(changes["still"])), (False, [], 1), text)
        # and when the way changes after the sentence, the numbers of before it are not told as those of today
        self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
        self.weeks_of_two((60.0,), (60.0,))
        self.assertEqual(len(self.alone(100.0)[1]["back_alone"]), 1)
        self.results.session("2026-12-30", [("litert-lm-gpu", "v1.5.0", 100.0, 1000, {"way": "+three-pass"})], run="0004")
        text, changes = self.digest()
        self.assertEqual((changes["tell"], changes["back_alone"], len(changes["still"])), (False, [], 1), text)

    def test_a_release_that_is_back_alone_beside_a_loss_of_the_same_run(self):
        self.weeks_of_two((60.0,), (60.0,))
        self.results.session("2026-12-23", [("litert-lm-gpu", "v1.5.0", 100.0, 1000), ("llama.cpp-gpu", "b13000", 90.0, 1000), ("llama.cpp-gpu", "b13100", 45.0, 1000)],
                             run="0003")
        text, changes = self.digest()
        self.assertTrue(text.startswith("Slower: llama.cpp b13100 is 50 % slower in decode than b13000 "), text)
        self.assertEqual((changes["changed"], len(changes["back_alone"])), (True, 1))
        self.assertEqual(text.count("alone it is back at the old speed since 23 Dec; on 16 Dec it read 60.0 beside v1.4.0 with 100, "), 1, text)
        self.assertNotIn("When last measured side by side", text)

    def test_what_the_release_reads_alone_comes_from_the_same_answer(self):
        self.beside((300, 300), (300, 300), old={"later": 400}, new={"later": 280})
        for day, later, said in (("2026-12-09", 281, True), ("2026-12-16", None, False)):
            self.results.session(day, [("litert-lm-cpu", "v1.4.0", 20, speed, {"task": LONG, "cold": speed == 300}) for speed in (300, later) if speed], run=f"12{day[8:]}")
            text = self.digest()[0]
            self.assertIn("LiteRT-LM v1.4.0 was 30 % slower in prompt speed of the later answers than v1.3.0 with ", text)
            self.assertEqual("in 2 sessions at least 12 hours apart. Alone it read 281 on 9 Dec." in text, said, text)
            self.assertEqual("Alone" in text, said, "the first answer is another number")
        self.assertEqual(self.digest()[1]["back_alone"], [], "the first answer reads 300 as ever, and says nothing of the later ones")
        self.results.session("2026-12-23", [("litert-lm-cpu", "v1.4.0", 20, speed, {"task": LONG, "cold": speed == 300}) for speed in (300, 398)], run="1223")
        self.assertIn("LiteRT-LM v1.4.0 reads 398 tokens per second in prompt speed of the later answers with ", self.digest()[0])

    def test_what_a_pair_that_has_left_the_run_leaves_behind(self):
        """A gain and a fall that one session showed: no run will decide them, so nothing is awaited."""
        lapped = {"each": [(70.0, 1000.0), (100.0, 1000.0), (102.0, 1000.0)]}
        for weeks, mark, said in ((((150.0,), (150.0,)), "16 Dec: 50 % faster than v1.4.0</small>", ""),
                                  (((88.0, {}, lapped),), "", "Not decided: LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with v1.4.0 (9 Dec), 88.0 tokens "
                                                              "per second with v1.5.0 (9 Dec), 12 % lower; the runs of the two versions overlap.")):
            self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
            self.weeks_of_two(*weeks)
            self.results.session("2026-12-30", [("litert-lm-gpu", "v1.5.0", weeks[0][0], 1000)], run="0009")
            text, changes = self.digest()
            self.assertEqual((changes["changed"], changes["tell"], changes["still"], changes["back"]), (False, False, [], []))
            self.assertIn(said, text)
            self.assertNotIn(" yet", text)
            page = self.page()
            self.assertIn(mark, page)
            self.assertEqual(self.board(), ([], [], ""))
        self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
        self.beside((300, 210))
        self.results.session("2026-12-09", [("litert-lm-cpu", "v1.4.0", 20, 300, {"cold": True, "task": LONG})], run="0009")
        text, changes = self.digest("--next", "2026-12-16")
        self.assertIn("alone it is back at the old speed since 9 Dec; on 1 Dec it read 210 beside v1.3.0 with 300, and no session with both ", text)
        self.assertNotIn("30 % lower", text)        # not as undecided too
        self.results.session("2026-12-16", [("litert-lm-cpu", "v1.4.0", 20, 300, {"cold": True, "task": LONG})], run="0010")
        text, changes = self.digest("--next", "2026-12-23")
        self.assertIn("o change is certain (", text)
        self.assertIn("300 with v1.3.0 (1 Dec), 210 tokens per second with v1.4.0 (1 Dec), 30 % lower; one session so far, ", text)
        self.assertEqual((changes["tell"], [(c["metric"], c["in_this_run"]) for c in changes["open"]]), (False, [("prefill_tps", False)]))

    def test_a_row_that_the_last_run_left_out_keeps_its_mark(self):
        """Its number and the pair are of one run, and the number has that run's day."""
        self.weeks_of_two((60.0,), (60.0,))
        self.results.session("2026-12-30", [("litert-lm-cpu", "v1.5.0", 30, 300)], run="0009")
        self.assertRegex(self.page(), r">60\.0</a>[^\n]*?40.% vs v1\.4\.0</small>")

    def test_down_again_when_the_release_runs_alone(self):
        """Two weeks with the older version beside it: 40 % slower, then level. Alone, the new one is down for good."""
        self.weeks_of_two((60.0,))
        self.assertIn("Not confirmed: the 40 % fall of 9 Dec did not come back.", self.weeks_of_two((100.0,))[0])
        for day, said in (("2026-12-23", "Not decided yet: 40 % lower in one session; no session is planned. LiteRT-LM v1.5.0 decode with Qwen 3 0.6B on the Galaxy "
                                         "S26 (cloud), GPU read 60.0 tokens per second, the run before (16 Dec) 100. It had recovered on 16 Dec."),
                          ("2026-12-30", "Lower: LiteRT-LM v1.5.0 decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 on 16 Dec, 60.0 tokens "
                                         "per second now, 40 % lower with the same version in 2 runs in a row. It had recovered on 16 Dec."),
                          ("2027-01-06", "Still lower: ")):
            self.results.session(day, [("litert-lm-gpu", "v1.5.0", 60, 1000)], run=f"{day[5:7]}{day[8:]}".replace("0106", "1306"))
            text, changes = self.digest()
            self.assertEqual((changes["changed"], changes["tell"]), (said.startswith("Lower"), said.startswith("Not decided yet")), text)
            self.assertIn(said, text)

    def test_down_again_alone_after_the_two_were_level_or_the_newer_one_ahead(self):
        """It was slower, and the last session with both ended that, by a rise above the older version too. What it reads alone after that is held
        against this session and not against the slow ones: the first run says it, the second ends the job red, the third has nothing new."""
        for slow, high in (((60.0,), 100.0), ((60.0,), 107.0), ((60.0, 60.0), 107.0), ((60.0, 60.0), 130.0)):
            self.results, self.week, got = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0, []
            self.weeks_of_two(*((speed,) for speed in (*slow, high)))
            for n, day in enumerate(("2027-02-03", "2027-02-10", "2027-02-17")):
                self.results.session(day, [("litert-lm-gpu", "v1.5.0", 60, 1000)], run=f"{n + 10:04d}")
                text, changes = self.digest()
                got.append((changes["tell"], changes["changed"]))
                self.assertIn(("Not decided yet: ", "Lower: LiteRT-LM v1.5.0 decode ", "Still lower: ")[n], text)
                self.assertEqual("It had recovered on " in text, n < 2, text)
            self.assertEqual(got, [(True, False), (False, True), (False, False)], (slow, high))

    def test_one_high_session_at_the_start_is_no_fall_of_the_later_ones(self):
        """The sessions after it read alike, and the one right before the last two is no higher than they are."""
        self.again(400)
        self.again(300, spread=0.4)         # its runs overlap those of the first session
        for prompt in (300, 299, 301):
            text, changes = self.again(prompt)
            self.assertEqual((changes["changed"], changes["tell"], changes["open"]), (False, False, []), text)

    def test_only_a_session_with_both_versions_ends_what_one_showed(self):
        """The release alone at the former speed takes nothing back, however often; both in one session and equally fast do."""
        for called, weeks in ((60.0, (60.0, 80.0, 101.0, 100.0)), (94.0, (94.0, 98.0))):
            self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
            self.weeks_of_two((called,), (called,))
            for speed in weeks:
                self.week += 1
                self.results.session(str(datetime.date(2026, 12, 2) + datetime.timedelta(days=7 * self.week)), [("litert-lm-gpu", "v1.5.0", speed, 1000)], run=f"{self.week:04d}")
                text, changes = self.digest()
                # the first of them at the former speed is told, and ends nothing
                self.assertEqual((changes["changed"], changes["tell"], len(changes["back"]), len(changes["still"])), (False, speed in (101.0, 98.0), 0, 1), text)
            self.week += 1
            text, changes = self.weeks_of_two((100.0,))
            self.assertEqual((len(changes["back"]), changes["still"]), (1, []), text)

    def falls(self, *subject):
        """What news.open_falls says: (metric, older, newer, told, pairs, alone, the day of point)."""
        data = news.compute(records.read(self.results.path), (*subject, "LiteRT-LM")[0])
        return [(f["metric"], f["older"], f["newer"], f["told"], f["pairs"], f["alone"], f["point"]["captured"]) for f in news.open_falls(data)]

    def lower(self, new, *after, nights=2, arm="litert-lm-gpu", **options):
        """Six weeks of v1.4.0, which reads 100 and needs 900 MB, then v1.5.0 on `nights` nights one after the other (two of them call a change
        between days), and more sessions of it: (decode, its options). -> (text, changes) of the last one."""
        self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
        old = {"sha": "a" * 64}
        for n in range(6):
            self.results.session(str(datetime.date(2026, 10, 1) + datetime.timedelta(days=7 * n)), [(arm, "v1.4.0", 100 + n % 2, 1000, old)], run=f"{n + 1:04d}")
        days = [*range(nights), *(7 * (n + 1) for n in range(len(after)))]
        for n, (day, (speed, own)) in enumerate(zip(days, (*((new, options),) * nights, *after))):
            own = dict(own)
            phone = own.pop("phone", PHONE)
            self.results.session(str(datetime.date(2026, 11, 12) + datetime.timedelta(days=day)), [(arm, "v1.5.0", speed, 1000, {**old, **own})],
                                 run=f"{n + 7:04d}", phone=phone)
        return self.digest()

    def test_a_speed_that_fell_from_one_day_to_another_is_open_until_both_versions_run_together(self):
        """The newer version alone at the former speed proves as little as its one low session. Down again after that is told again."""
        for alone, back in (((), None), ((100.0,), True), ((100.0, 101.0), True), ((100.0, 80.0), None), ((90.0,), None)):
            with self.subTest(alone=alone):
                text, changes = self.lower(80.0, *((speed, {}) for speed in alone))
                self.assertEqual((len(changes["cells"]), len(changes["back"]), [(c["metric"], c["direction"]) for c in changes["still"]]),
                                 (1, 0, []) if not alone else (0, 0, [] if alone == (100.0, 80.0) else [("decode_tps", "lower")]), text)
                self.assertEqual(changes["changed"] or changes["tell"], not alone or alone in ((100.0,), (100.0, 80.0)), text)
                day = str(datetime.date(2026, 11, 12) + datetime.timedelta(days=7 * len(alone)))
                self.assertEqual(self.falls(), [("decode_tps", "v1.4.0", "v1.5.0", "2026-11-12", 0, {"value": alone[-1], "day": day, "back": "2026-11-19" if back else None} if alone and alone[-1] > 90 or alone[1:] else None, day if alone else "2026-11-13")])
                self.assertNotRegex(text, "slower|did not come back")       # no two versions ran together, so none is called slower
                if back:
                    self.assertIn("alone it is back at the old speed since 19 Nov; on 13 Nov it read 80.0, and v1.4.0 101 on 5 Nov, "
                                  "and no session with both versions has decided it since." if len(alone) == 1 else
                                  "Alone it read 101 on 26 Nov: back at the old speed since 19 Nov, and no session with both versions has decided it since.", text)
                    page = self.page()
                    self.assertIn("<h3>Back at the old speed, measured without the older version: 1</h3>", page)
                    self.assertNotIn("Worse when both versions last ran side by side", page)
        self.weeks_of_two()
        self.results.session("2026-12-30", [("litert-lm-gpu", "v1.4.0", 100.0, 1000), ("litert-lm-gpu", "v1.5.0", 100.0, 1000)], run="0099")
        self.assertEqual((self.digest()[1]["still"], self.falls()), ([], []))

    def test_a_loss_stays_open_when_the_way_of_measuring_changes(self):
        """The numbers of the new way cannot be held against it. Both versions in the new way answer it, side by side or on their own days."""
        old = ("litert-lm-gpu", "v1.4.0")
        for paired in (False, True):
            with self.subTest(paired=paired):
                new = {"way": "+three-pass"}
                if paired:
                    self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
                    self.weeks_of_two((60.0,), (60.0,))
                else:
                    self.lower(60.0)
                    new = {**new, "sha": "a" * 64}
                fell = "2026-12-16" if paired else "2026-11-13"
                for n, day in enumerate(("2026-12-23", "2026-12-24"), 20):
                    self.results.session(day, [("litert-lm-gpu", "v1.5.0", 130.0, 1000, new)], run=f"{n:04d}")
                    text, changes = self.digest()
                    (fall,) = changes["still"]
                    self.assertEqual((fall["metric"], fall["before"]["value"], fall["now"]["value"], fall["now"]["day"], fall["in_this_run"], fall["measured_in_another_way_since"]),
                                     ("decode_tps", 100.0 + (not paired), 60.0, fell, False, "2026-12-23"))
                    self.assertIn("Worse until the way of measuring changed on 23 Dec, and the new numbers cannot show yet whether it still is: LiteRT-LM ", text)
                    self.assertNotRegex(text, "othing changed|130|Alone it read|faster|did not come back")
                    self.assertIn("Worse before the way of measuring changed; numbers of the new way alone cannot answer it: 1</summary>", self.page())
                    if not paired:
                        self.assertEqual(self.falls(), [("decode_tps", "v1.4.0", "v1.5.0", "2026-11-12", 0, None, day)])
                        self.assertEqual([f["cut"] for f in news.open_falls(news.compute(records.read(self.results.path), "LiteRT-LM"))], ["2026-12-23"])
                kept = self.results.path
                for name, rows in (("side by side", [[(*old, 130.0, 1000, new), ("litert-lm-gpu", "v1.5.0", 130.0, 1000, new)]]),
                                   ("on its own days", [[(*old, 130.0, 1000, new)], [("litert-lm-gpu", "v1.5.0", 130.0, 1000, new)]])):
                    if paired and name != "side by side":
                        continue        # a pair is answered by a pair only
                    with self.subTest(name):
                        self.results.path = shutil.copytree(kept, os.path.join(tempfile.mkdtemp(dir=os.path.dirname(kept)), "results"))
                        for n, some in enumerate(rows):
                            self.results.session(f"2026-12-{27 + n}", some, run=f"{30 + n:04d}")
                        text, changes = self.digest()
                        self.assertEqual((changes["still"], self.falls()), ([], []), text)
                        self.assertNotIn("another way", text)

    def test_a_session_of_another_way_is_no_loss(self):
        """The newer version read 60 in the old way; in the new one both read 130 on their own days."""
        self.lower(60.0)
        for n, version in enumerate(("v1.4.0", "v1.5.0", "v1.5.0")):
            self.results.session(f"2026-12-{23 + n}", [("litert-lm-gpu", version, 130.0, 1000, {"way": "+three-pass"})], run=f"{20 + n:04d}")
        text, changes = self.digest()
        self.assertEqual((changes["cells"], changes["still"], self.falls()), ([], [], []), text)

    def test_a_version_that_fell_by_itself_before_the_way_changed_stays_named(self):
        """No later number can answer it: its own level is in the old way. A newer version in that row ends it."""
        for n, speed in enumerate((100.0, 100.5, 60.0, 60.5)):
            self.results.session(str(datetime.date(2026, 10, 1) + datetime.timedelta(days=7 * n)), [("litert-lm-gpu", "v1.5.0", speed, 1000)], run=f"{n + 1:04d}")
        for n in range(2):
            self.results.session(f"2026-11-{10 + n}", [("litert-lm-gpu", "v1.5.0", 130.0, 1000, {"way": "+own-folder"})], run=f"{n + 10:04d}")
            text, changes = self.digest()
            self.assertEqual([(c["metric"], c["measured_in_another_way_since"]) for c in changes["still"]], [("decode_tps", "2026-11-10")], text)
            self.assertIn("Worse until the way of measuring changed on 10 Nov, and the new numbers cannot show yet whether it still is: LiteRT-LM v1.5.0 decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 on 8 Oct, 60.5 tokens "
                          "per second on 22 Oct, 40 % lower with the same version in 2 runs in a row.", text)
        self.assertEqual(self.falls(), [], "no second version could run beside it")
        self.results.session("2026-11-20", [("litert-lm-gpu", "v1.6.0", 130.0, 1000, {"way": "+own-folder"})], run="0020")
        self.assertEqual(self.digest()[1]["still"], [])

    def spread(self, percent):
        """How far one version's memory moves here by itself: given, because the made-up rows have three sessions of their own that do not move."""
        patch = unittest.mock.patch.object(news, "MEMORY_SESSIONS", 99 if percent is None or percent <= 5 else 3)
        patch.start()
        self.addCleanup(patch.stop)
        patch = unittest.mock.patch.dict(news.MEMORY_SPREAD, {("SM-S942U1 (DDP m1q-36)", processor): percent for processor in ("CPU", "GPU")})
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_higher_memory_ends_without_the_older_version(self):
        """Within half of the line that calls it (5 %), with the same content of the file, on the same phone with the same system. On the CPU: the memory
        of a phone's GPU is not compared between two days where nobody recorded which programs its driver compiled."""
        self.spread(3.0)
        other_phone, other_system = ({**PHONE, **{k: v}} for k, v in (("serialSha256", "1" * 64), ("systemVersion", "17")))
        for memory, own, ends in ((900.0, {}, True), (922.0, {}, True), (923.0, {}, False), (944.0, {}, False), (900.0, {"sha": ""}, False),
                                  (900.0, {"phone": other_phone}, False), (900.0, {"phone": other_system}, False)):
            with self.subTest(memory=memory, own=own):
                text, changes = self.lower(100.0, (100.0, {"memory": memory, **own}), arm="litert-lm-cpu", memory=1100.0)
                self.assertEqual((len(changes["back"]), [c["direction"] for c in changes["still"]]), (1, []) if ends else (0, ["more memory"]), text)
                self.assertEqual([f[0] for f in self.falls()], [] if ends else ["mem_peak_mb"])
                self.assertEqual(f"Alone it read {memory:.0f} on 19 Nov." in text, not ends, text)
                self.assertEqual("Higher since 12 Nov, until a session with both versions decides: LiteRT-LM peak memory with " in text, not ends, text)
        text, changes = self.lower(100.0, (100.0, {"memory": 900.0}), (100.0, {"memory": 900.0}), arm="litert-lm-cpu", memory=1100.0)
        self.assertEqual((changes["back"], changes["still"], self.falls()), ([], [], []), text)      # said once
        self.lower(100.0, (100.0, {"memory": 900.0, "sha": "b" * 64}), arm="litert-lm-cpu", memory=1100.0)
        self.assertEqual([f[0] for f in self.falls()], ["mem_peak_mb"], "another content of the file ends nothing")
        self.lower(100.0, arm="litert-lm-cpu", memory=1100.0, sha="")
        self.assertEqual((len(self.digest()[1]["cells"]), self.falls()), (1, []), "without the content of the file the two days are not compared strictly")
        self.lower(100.0, (100.0, {"memory": 900.0, "sha": ""}), arm="litert-lm-cpu", memory=1100.0, sha="")
        self.assertEqual(len(self.digest()[1]["back"]), 1)

    def test_a_newest_session_as_high_as_before_ends_no_memory_loss(self):
        """Three sessions of the newer version alone read 935, 935 and 1,100 MB: their middle value is back at the older version's, the last day is not."""
        self.spread(8.0)
        for last, ends in ((935.0, True), (1100.0, False)):
            with self.subTest(last=last):
                self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
                nights = [{"v1.4.0": 900.0}] * 3 + [{"v1.4.0": 900.0, "v1.5.0": 1100.0}] + [{"v1.5.0": memory} for memory in (935.0, 935.0, last)]
                for n, night in enumerate(nights):
                    self.results.session(str(datetime.date(2026, 10, 23) + datetime.timedelta(days=7 * n)),
                                         [("litert-lm-cpu", version, 100, 1000, {"memory": memory, "sha": "a" * 64}) for version, memory in night.items()], run=f"{n + 1:04d}")
                    text, changes = self.digest()
                self.assertEqual((len(changes["back"]), [c["direction"] for c in changes["still"]]), (1, []) if ends else (0, ["more memory"]), text)

    def test_where_nobody_knows_how_far_the_memory_moves_one_session_ends_nothing(self):
        self.spread(None)
        text, changes = self.lower(100.0, (100.0, {"memory": 900.0}), arm="litert-lm-cpu", memory=1100.0)
        self.assertEqual((changes["back"], [c["direction"] for c in changes["still"]], [f[0] for f in self.falls()]), ([], ["more memory"], ["mem_peak_mb"]), text)

    def test_where_the_memory_moves_much_the_middle_of_three_sessions_is_compared(self):
        """17 % by itself: one session of 1,100 MB after 900 opens nothing, the middle of three does, and one of 900 then ends nothing."""
        self.spread(17.0)
        why = "the memory of one version has moved by 17 % by itself here, so it takes 3 sessions of each"
        with unittest.mock.patch.object(news, "_own_spread", lambda line: None):
            for more, opened in (((1100.0,), False), ((1100.0, 1100.0), False), ((1100.0,) * 3, True), ((1100.0,) * 3 + (900.0,), True), ((1100.0,) * 3 + (900.0,) * 4, False),
                                 ((1040.0,) * 3, False)):
                with self.subTest(more=more):
                    text, changes = self.lower(100.0, *((100.0, {"memory": m}) for m in more[1:]), memory=more[0], nights=1, arm="litert-lm-cpu")
                    self.assertEqual([f[0] for f in self.falls()], ["mem_peak_mb"] if opened else [], text)
                    if len(more) < 3:
                        self.assertEqual([c["why_open"] for c in changes["open"]], [[why]])

    def test_a_row_with_three_sessions_uses_its_own_spread(self):
        line = {"device": "nowhere", "processor": "GPU", "points": [
            {"engine": engine, "mem_peak_mb": memory, "sha256": "a", "rows": [{"_unit": unit, "os_version": "16"}]}
            for engine, unit, memory in (("v1", "x", 100.0), ("v1", "x", 104.0), ("v1", "x", 101.0), ("v1", "y", 200.0), ("v2", "x", 300.0), ("v2", "x", 100.0))]}
        self.assertAlmostEqual(news._own_spread(line), 4.0)
        self.assertIsNone(news._own_spread(dict(line, points=line["points"][1:])))

    def test_a_higher_memory_of_two_versions_side_by_side_ends_without_the_older_one_too(self):
        self.spread(2.0)
        for memory, ends in ((905.0, True), (940.0, False)):
            with self.subTest(memory=memory):
                self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
                same = {"sha": "a" * 64}
                self.weeks_of_two((100.0, {"memory": 1100.0, **same}, same))
                self.assertEqual([f[0] for f in self.falls()], ["mem_peak_mb"])
                self.results.session("2026-12-16", [("litert-lm-gpu", "v1.5.0", 100.0, 1000, {"memory": memory, **same})], run="0002")
                text, changes = self.digest()
                self.assertEqual((len(changes["back"]), len(changes["still"]), len(self.falls())), (1, 0, 0) if ends else (0, 1, 1), text)

    def test_what_is_open_after_sessions_with_both_versions(self):
        """The first one tells the fall, and the next one that says anything settles it, whatever it says."""
        noisy = {"spread": 0.6}
        for weeks, pairs in ((((80.0,),), 1), (((80.0,), (80.0,)), 0), (((80.0,), (100.0,)), 0), (((80.0,), (80.0, noisy)), 2), (((100.0,),), 0), (((130.0,),), 0),
                             (((100.0,), (80.0,)), 2)):
            with self.subTest(weeks=weeks):
                self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
                self.weeks_of_two(*weeks)
                self.assertEqual([f[:2] + f[4:5] for f in self.falls()], [("decode_tps", "v1.4.0", pairs)] if pairs else [])

    def test_a_fall_that_waits_for_a_second_session_is_open(self):
        self.lab_phone()
        self.pair_that_fell()
        self.assertEqual(self.falls(), [("prefill_tps", "v1.4.0", "v1.5.0", "2026-12-23", 1, None, "2026-12-23")])
        self.pair_that_fell(day="2026-12-24", run="0002")
        self.assertEqual(self.falls(), [])

    def test_a_fall_stays_open_when_a_third_version_comes_out(self):
        """The newest version then has to run beside the last one before the fall. Rows that did not run last are in the list, too."""
        def add(day, *rows):
            self.results.session(day, [("litert-lm-gpu", version, speed, 1000, {"sha": "a" * 64}) for version, speed in rows], run=day[5:].replace("-", ""))
        self.lower(80.0)
        add("2026-11-19", ("v1.6.0", 100.0))
        self.assertEqual(self.falls(), [("decode_tps", "v1.4.0", "v1.6.0", "2026-11-12", 0, {"value": 100.0, "day": "2026-11-19", "back": "2026-11-19"}, "2026-11-19")])
        self.results.session("2026-11-26", [("llama.cpp-gpu", "b13000", 100.0, 1000)], run="1126")
        self.assertEqual([f[1:3] for f in self.falls()], [("v1.4.0", "v1.6.0")])
        self.assertEqual(self.falls("llama.cpp"), [])
        add("2026-12-03", ("v1.4.0", 100.0), ("v1.6.0", 100.0))
        self.assertEqual(self.falls(), [])

    def test_a_same_version_that_was_called_slower_and_is_back(self):
        self.again(400, 200, 200)
        self.assertIn("No longer lower: LiteRT-LM v0.21.0 prompt speed with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU read 401 tokens per second; on 22 Oct it was "
                      "50 % lower.", self.again(401)[0])

    def test_a_higher_number_that_does_not_hold_is_taken_back(self):
        """Two versions of different days: what an earlier run called higher reads as before in this one."""
        self.results.weeks(["v1.4.0"] * 6 + ["v1.5.0"] * 2, **{"v1.5.0": (120.0, 1000.0)})
        self.assertEqual([c["direction"] for c in self.digest()[1]["cells"]], ["higher"])
        self.results.session("2026-11-26", [("litert-lm-gpu", "v1.5.0", 101.0, 1000)], run="0009")
        text, changes = self.digest()
        self.assertEqual((changes["cells"], [c["tell"] for c in changes["back"]]), ([], [False]), "a gain that is gone is no alarm")
        self.assertRegex(text, r"Not confirmed: the \d+ % rise of 19 Nov did not come back\. LiteRT-LM decode with .*: \d+\.?\d* with v1\.4\.0 \(5 Nov\), 101 tokens per second with v1\.5\.0 \(26 Nov\)\.")

    def test_a_number_on_the_same_side_as_before_is_no_longer_clearly_so(self):
        def weeks(*held):       # on the processor: memory on a phone's GPU is not called yet
            for n, memory in enumerate(held):
                self.pair((100.0, 1000.0), (100.0, 1000.0), "litert-lm-cpu", more=({}, {"memory": memory}), day=str(datetime.date(2026, 12, 9) + datetime.timedelta(days=7 * n)), run=f"{n + 1:04d}")
            return self.digest()
        text, changes = weeks(800.0, 800.0, 880.0)
        self.assertEqual(([c["metric"] for c in changes["back"]], changes["tell"]), (["mem_peak_mb"], False))
        self.assertIn("No longer clearly less memory: LiteRT-LM peak memory with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU: 900 with v1.4.0, 880 MB with v1.5.0; "
                      "on 16 Dec it needed 11 % less peak memory.", text)
        self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
        self.assertIn("No longer clearly slower: LiteRT-LM decode with ", self.weeks_of_two((80.0,), (80.0,), (97.0,))[0])

    def test_another_runtime_that_got_faster_is_not_still_worse(self):
        """It is news once, as worse for the subject. The week after it is none, and the number itself never got worse."""
        ours = [("litert-lm-gpu", "v1.4.0", 100, 1000)]
        for week, (speed, listed) in enumerate(((120.0, 0), (120.0, 0), (80.0, 0), (80.0, 1))):
            if week == 2:
                self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            self.results.session(str(datetime.date(2026, 12, 2) + datetime.timedelta(days=7 * week)),
                                 [*ours, ("llama.cpp-gpu", "b13000", 100, 1000), ("llama.cpp-gpu", "b13500", speed, 1000)], run=f"{week + 1:04d}")
            text, changes = self.digest()
            self.assertEqual(([c["direction"] for c in changes["still"]], changes["tell"]), (["slower"] * listed, False), week)
            self.assertEqual("Still" in text, bool(listed), text)
            self.assertEqual("Still worse, as an earlier run said" in self.page(), bool(listed))

    def test_the_second_night_answers_whoever_was_told_after_the_first(self):
        """Three weeks with the same slower release: told, confirmed, then named without a message."""
        text, changes = self.weeks_of_two((60.0,))
        self.assertTrue(text.startswith("Slower: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 "), text)
        self.assertIn("measured side by side, one session so far.\n", text)
        self.assertEqual((changes["changed"], changes["tell"], changes["still"]), (True, False, []))
        text, changes = self.weeks_of_two((60.0,))
        self.assertEqual(text, "Confirmed by a second session: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: "
                               "100 to 60.0 tokens per second, measured side by side, in 2 sessions at least 12 hours apart.\nLiteRT-LM v1.5.0 on Galaxy S26 (cloud), 16 December 2026: nothing "
                               "else is new (3 comparisons with an older version, 4 with earlier runs of the same version).\n")
        self.assertEqual((changes["changed"], changes["tell"], [(c["tell"], c["said"], c["times"]) for c in changes["still"]]),
                         (False, True, [(True, "40 % slower, confirmed by a second session", 2)]))
        page = self.page()
        self.assertEqual(page.count("<h3>Confirmed by a second session: 1</h3>"), 1)
        self.assertLess(page.index("<h3>Confirmed by a second session: 1</h3>"), page.index("<b>Nothing else is new.</b>"))
        self.assertIn("measured side by side, in 2 sessions at least 12 hours apart; a change counts from 3\u00a0%</small>", page)
        self.assertNotRegex(text + page, "[Nn]othing changed|Still worse, as|not decided yet:|one session so far</small>")
        text, changes = self.weeks_of_two((60.0,))
        self.assertEqual((changes["changed"], changes["tell"], [(c["tell"], "said" in c) for c in changes["still"]]), (False, False, [(False, False)]))
        self.assertIn(": nothing new (3 comparisons with an older version, 4 with earlier runs of the same version). Still slower: ", text)

    def test_what_a_second_night_does_not_confirm_aloud(self):
        """A second session of the same night is none, a rise and another runtime's change need no message, and good weeks have nothing to say."""
        def twice(*speeds, arm="litert-lm-gpu", days=("2026-12-16", "2026-12-23"), hours=("09:00", "09:00")):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            for n, (speed, day, at) in enumerate(zip(speeds, days, hours)):
                self.pair((100.0, 1000.0), (speed, 1000.0), arm, ("b13000", "b13500") if arm.startswith("llama") else ("v1.4.0", "v1.5.0"), day=day, at=at,
                          run=f"{n + 1:04d}", tag=f"n{n}")
            text, changes = self.digest()
            return changes["tell"], "Confirmed" in text, ": nothing changed (" in text
        self.assertEqual(twice(60, 60), (True, True, False))
        self.assertEqual(twice(60, 60, days=("2026-12-16", "2026-12-16"), hours=("09:00", "19:00")), (False, False, False))
        self.assertEqual(twice(140, 140), (False, False, True))
        self.assertEqual(twice(140, 140, arm="llama.cpp-gpu"), (False, False, False))
        self.assertEqual(twice(100, 100), (False, False, True))

    def test_a_confirmed_fall_beside_other_news(self):
        """It shares the first line, and nothing of it is counted as old."""
        self.weeks_of_two((60.0,))
        self.results.session("2026-12-16", [("llama.cpp-gpu", "b13700", 90, 800), ("llama.cpp-gpu", "b13500", 60, 800), ("litert-lm-gpu", "v1.4.0", 100, 1000),
                                            ("litert-lm-gpu", "v1.5.0", 60, 1000)], run="0009")
        text, changes = self.digest()
        self.assertEqual((changes["changed"], changes["tell"]), (True, True))
        first = text.splitlines()[0]
        self.assertTrue(first.startswith("Confirmed by a second session: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 "), text)
        self.assertNotIn("Still", text)
        self.assertIn("<h3>Confirmed by a second session: 1</h3>", self.page())
        self.assertEqual(len(self.fallen(above=True)), 1)

    def fallen(self, above=False):
        """The line that says what got slower, where it stands and where it leads."""
        page = self.page()
        found = re.findall(r'<p class="fell">(.*?)</p>', page)
        for text in found:
            if above:
                self.assertLess(page.index("</h1>"), page.index('<p class="fell">'))
                self.assertLess(page.index('<p class="fell">'), page.index('<section id="changed">'))
                self.assertLess(page.index('<p class="fell">'), page.index("<table"))
            else:
                self.assertIn('<h2>Against older versions</h2>\n<p class="fell">', page)
            self.assertIn('id="' + re.search(r'href="#([^"]+)"', text)[1] + '"', page)
        return [" ".join(re.sub("<[^>]+>", "", text).split()) for text in found]

    def test_only_the_newest_version_of_the_subject_can_head_the_page(self):
        rows = [("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 60, 1000),
                ("litert-lm-gpu", "v1.3.0", 100, 1000, {"model": "Mid-1B"}),
                ("litert-lm-gpu", "v1.4.0", 20, 1000, {"model": "Mid-1B"}), self.theirs]
        self.results.session("2026-12-23", rows, run="0001")
        (line,) = self.fallen(above=True)
        self.assertIn("GPU, decode, 0.60 times", line)
        self.subject = ()
        (line,) = self.fallen()
        self.assertIn("GPU, decode, 0.20 times", line)
        self.fresh()
        self.subject = ("--subject", "litert-lm")
        self.results.session("2026-12-23", [rows[0], (*rows[1][:2], 100, 1000), *rows[2:]], run="0001")
        (line,) = self.fallen()
        self.assertIn("GPU, decode, 0.20 times", line)

    def test_a_number_that_got_slower_heads_the_changes(self):
        self.subject = ()
        """One line, against the older version beside it; nothing in a week in which no number fell."""
        self.weeks_of_two((60.0,))
        self.assertEqual(self.fallen(), ["1 number got slower: LiteRT-LM, Qwen3-0.6B, Galaxy S26 (cloud) GPU, decode, 0.60 times the speed with v1.4.0."])

    def test_that_line_says_whether_a_second_night_decides(self):
        """First that a second night decides, then that it did."""
        self.lab_phone()
        self.weeks_of_two((100.0,))
        self.assertEqual(self.fallen(), [])
        self.weeks_of_two((60.0,))
        end = "slower; a second session decides: LiteRT-LM, Qwen3-0.6B, Galaxy S26 (cloud) GPU, decode, 0.60 times the speed with v1.4.0."
        self.assertEqual(self.fallen(), ["1 number may have got " + end])
        self.weeks_of_two((60.0,))
        self.assertEqual(self.fallen(above=True), ["1 number got " + end.replace("; a second session decides", "")])      # the certain one

    def test_a_version_that_is_still_slower_is_still_named(self):
        for speed in (60.0, 60.0, 60.0):
            text, changes = self.weeks_of_two((speed,))
        self.assertEqual((changes["changed"], changes["cells"], changes["tell"], [(c["metric"], c["direction"], c["times"]) for c in changes["still"]]),
                         (False, [], False, [("decode_tps", "slower", 3)]))
        self.assertIn(": nothing new (3 comparisons with an older version, 4 with earlier runs of the same version). Still slower: LiteRT-LM v1.5.0 is 40 % slower in decode than "
                      "v1.4.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 to 60.0 tokens per second, measured side by side, in 3 sessions at least 12 hours apart.", text)
        page = self.page()
        self.assertIn("Still worse, as an earlier run said, with no newer version measured: 1</summary>", page)
        self.assertNotRegex(text + page, "[Nn]othing changed")
        # beside other news it is counted
        self.results.session("2026-12-30", [self.theirs, ("llama.cpp-gpu", "b13700", 90, 800), ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 60, 1000)], run="0009")
        self.assertIn("Still worse, as an earlier run said: 1 number (LiteRT-LM 1).", self.digest()[0])

    def test_runs_that_overlap_decide_nothing(self):
        """The middle values lie 40 % apart, and one low run of the old version lies among the new ones."""
        lapped = {"each": [(59.0, 1000.0), (100.0, 1000.0), (102.0, 1000.0)]}
        for week, words in ((1, "the runs of the two versions overlap."), (2, "the runs of the two versions overlap in 2 of 2 sessions.")):
            text, changes = self.weeks_of_two((60.0, {}, lapped))
            self.assertEqual((changes["cells"], changes["tell"], [(c["metric"], c["change_pct"]) for c in changes["open"]]), ([], False, [("decode_tps", -40.0)]))
            self.assertIn(f"Not decided: LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with v1.4.0, 60.0 tokens per second with v1.5.0, 40 % lower; {words}", text)
            self.assertIn("o change is certain (3 comparisons with an older version", text)
            page = self.page()
            self.assertIn("<b>No change is certain.</b>", page)
            self.assertNotRegex(text + page, "[Nn]othing changed")
        # sessions that say nothing do not stand against one that does
        self.assertEqual([(c["direction"], c["times"]) for c in self.weeks_of_two((60.0,))[1]["cells"]], [("slower", 1)])

    def test_where_two_sessions_do_not_agree_the_newer_one_has_the_word(self):
        self.assertEqual([c["direction"] for c in self.weeks_of_two((80.0,))[1]["cells"]], ["slower"])
        text, changes = self.weeks_of_two((120.0,))
        self.assertEqual(([c["direction"] for c in changes["cells"]], changes["open"], [c["said"] for c in changes["back"]]),
                         (["faster"], [], ["the 20 % fall of 9 Dec did not come back"]))
        self.assertIn("100 to 120 tokens per second, measured side by side, one session so far.", text)
        self.assertEqual(self.weeks_of_two((120.0,))[1]["cells"], [])      # the third one shows it again, which is no news

    def test_a_second_night_of_another_size(self):
        """Two nights of more than 5 % are a change, and the size of the first one stands beside it."""
        self.assertIn("is 6 % slower in decode than v1.4.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 to 94.0 tokens per second, measured side by side, "
                      "in 2 sessions at least 12 hours apart. On 9 Dec it was 40 %.\n", self.weeks_of_two((60.0,), (94.0,))[0])

    def test_a_fall_between_two_days_is_named_until_it_is_decided(self):
        """Half the speed of the version before, measured on another day, with too few repeats to know how much the row varies."""
        self.results.session("2026-12-09", [("litert-lm-gpu", "v1.4.0", 100, 1000)], run="0001")
        for day, short, run in (("2026-12-16", "16 Dec", "0002"), ("2026-12-23", "23 Dec", "0003")):
            self.results.session(day, [("litert-lm-gpu", "v1.5.0", 50, 1000)], run=run)
            text, changes = self.digest()
            self.assertEqual((changes["cells"], changes["tell"], [(c["metric"], c["change_pct"]) for c in changes["open"]]), ([], False, [("decode_tps", -50.0)]))
            self.assertIn("Not decided: LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with v1.4.0 (9 Dec), 50.0 tokens per second with v1.5.0 "
                          f"({short}), 50 % lower; too few repeats of one version to know how much this row varies.", text)
            self.assertNotRegex(text + self.page(), "[Nn]othing changed")

    def test_nothing_changed_takes_a_comparison(self):
        """Only numbers that were compared and came out equal give these words, and with a subject only its own."""
        none = "o number of LiteRT-LM could be compared with an earlier one"
        self.results.session("2026-12-02", [("litert-lm-gpu", "v1.4.0", 100, 1000), self.theirs], run="0001")
        text, page = self.digest()[0], self.page()
        self.assertIn("There is no older version to compare with yet.", text)
        self.assertIn("<h3>Against older versions</h3><ul><li>There is no older version to compare with yet.", page)
        self.assertNotIn('<section id="changed">', page)
        # a new version that reads the same: a release week says so too
        self.results.session("2026-12-09", [("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 100, 1000), self.theirs], run="0002")
        self.assertIn("). Nothing changed (3 comparisons with an older version, 2 with earlier runs of the same version).", self.digest()[0])
        # its file has a new name: nothing it could stand beside, whatever the other runtime has
        self.results.session("2026-12-16", [("litert-lm-gpu", "v1.5.0", 50, 500, {"source": ("org/Qwen3-0.6B", "another_int4.litertlm")}), self.theirs], run="0003")
        self.assertIn(f"N{none}.", self.digest()[0])
        self.assertIn(f"N{none}.", self.page())
        # nothing ran
        name = "2026-12-23-cloud-week-m1q-36-android"
        os.makedirs(os.path.join(self.results.path, "raw", name, "app-path-android"))
        with open(os.path.join(self.results.path, "raw", name, "SESSION.json"), "w") as fh:
            json.dump({"schema": "cloud-week-session.v1", "run": "0004", "device": "m1q-36", "device_name": "Galaxy S26", "platform": "android",
                       "device_identifier": "SM-S942U1 (DDP m1q-36)", "started": "2026-12-23T09:00:00Z", "state": "failed", "rows_without_number": [
                           {"row": f"android litert-lm {self.head} backend=gpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "reason": "the phone was lost"}]}, fh)
        text = self.digest()[0]
        self.assertTrue(text.startswith(f"LiteRT-LM (no new number), 23 December 2026: n{none}. 1 sent row gave no number. "), text)

    def test_an_own_build_that_got_slower_beside_a_release_that_did_not(self):
        self.own_build(None)
        text, changes = self.own_build(50.0, 1000.0, day="2026-12-30", run="0002")
        self.assertTrue(text.startswith("Slower: LiteRT-LM (own build main-0a1b2c3) is 50 % slower in decode than v0.21.0 "), text)
        self.assertIn("\nLiteRT-LM v0.21.0 on Galaxy S26 (cloud), 30 December 2026: nothing else changed (2 comparisons with earlier runs of the same version).", text)

    def test_side_by_side_again_is_no_second_alert(self):
        """It is confirmed once, and the week after there is nothing to tell."""
        rows = [("litert-lm-gpu", "v0.20.0", 100.0, 1000.0), ("litert-lm-gpu", "v0.21.0", 80.0, 1000.0)]
        for day, run, called, told in (("2026-12-16", "0001", 1, False), ("2026-12-23", "0002", 0, True), ("2026-12-30", "0003", 0, False)):
            self.results.session(day, rows, run=run)
            changes = self.digest()[1]
            self.assertEqual((len(changes["cells"]), changes["tell"]), (called, told), day)
        self.assertIn("Still worse, as an earlier run said, with no newer version measured: 1", self.page())

    def test_one_run_lower_than_the_rest_is_no_change(self):
        """The runs of the two versions overlap."""
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.20.0", 100.0, 1000.0, {"spread": 0.2}),
                                            ("litert-lm-gpu", "v0.21.0", 90.0, 1000.0, {"spread": 0.2})], run="0001")
        self.assertEqual(self.digest()[1]["cells"], [])

    def test_a_clock_that_stood_lower_at_the_start_gives_no_verdict(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.20.0", 20.0, 100.0), ("litert-lm-cpu", "v0.21.0", 15.0, 70.0, {"start_mhz": 2900.0})], run="0001")
        changes = self.digest()[1]
        self.assertEqual(changes["cells"], [])
        self.assertTrue(changes["open"] and all("clock" in c["why_open"][0] for c in changes["open"]), changes["open"])

    # ---------------------------------------------------------------- the picture at the top

    def board(self, *subject):
        """(the board's headings, the class of its rows, its HTML), all empty without one; each of its links leads to a part
        of the page."""
        page = self.page(*subject)
        found = re.search(r'<div class="board">.*?</a>\.</p></div>', page, re.S)
        if not found:
            return [], [], ""
        board = found.group(0)
        self.assertLess(page.index('<h2>Against older versions</h2>'), page.index('<div class="board">'))
        for target in re.findall(r'href="#([^"]+)"', board):
            self.assertIn(f' id="{target}"', page)
        heads = [html.unescape(re.sub(r"<[^>]+>", "", head)).strip() for head in re.findall(r"<h2>(.*?)</h2>", board)]
        return heads, re.findall(r'<li class="(\w+)">', board), html.unescape(board).replace("\u00a0", " ")

    def test_a_change_from_an_earlier_day_is_not_drawn_like_one_seen_side_by_side(self):
        self.results.weeks(["v0.20.0"] * 6 + ["v0.21.0"] * 2, **{"v0.21.0": (92.0, 1400.0)})
        heads, rows, board = self.board()
        self.assertEqual(heads, ["▼ LiteRT-LM speed down: 1", "▲ LiteRT-LM speed up: 1"])
        self.assertEqual(rows, ["between", "between"])
        for text in ("Galaxy S26 (cloud), GPU", "LiteRT-LM v0.20.0 → v0.21.0", "5 Nov", "19 Nov", "on another day", "width:91.1%"):
            self.assertIn(text, board)
        self.assertNotIn("swatch called", board)

    def test_one_number_below_several_older_versions_is_one_row(self):
        rows = [("litert-lm-gpu", f"v1.{n}.0", 100, 1000) for n in (1, 2, 3, 4)] + [("litert-lm-gpu", "v1.5.0", 70, 1000)]
        self.results.session("2026-12-23", rows, run="0001")
        heads, rows, board = self.board()
        self.assertEqual((heads[0], rows), ("▼ LiteRT-LM speed down: 1", ["called"]))
        self.assertIn("v1.4.0 → v1.5.0", board)

    def new_way_nights(self, *nights, subject=()):
        """[(text, changes, page) of each night]. nights: (day, tag of the list, rows as Results.session takes them; the option `way` is the ending of the stamp).
        A row with the option `own` ran on our own Galaxy S26, the others on the rented one of every session: a night that has both is one run with two
        sessions."""
        self.results, self.subject, out = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), subject, []
        ours = dict(phone={"modelIdentifier": "SM-S942Q", "ddp": None}, device="s26", device_identifier="SM-S942Q")
        for n, (day, tag, *rows) in enumerate(nights):
            for own, machine in ((True, ours), (False, {})):
                some = [(*row[:4], {k: v for k, v in row[4].items() if k != "own"}) for row in rows if bool(row[4].get("own")) == own]
                if some:
                    self.results.session(f"2026-12-{day}", some, run=f"{n:04}", runs=4, tag=f"{tag}-own" if own else tag, **machine)
            text, changes = self.digest()
            out.append((text, changes, self.page()))
        return out

    NEW = {"way": "+three-pass"}

    def anew(self, day, places="", what="Each launch does the task three times."):
        """The sentence about a new way of measuring that began on that day of December; without places as the page has it."""
        return (f"Measured in a new way since {day} December 2026: {what} The numbers before and after this day are not compared."
                + (f" This holds for {places}." if places else ""))

    def test_the_first_run_of_a_new_way_of_measuring_is_named_and_calls_nothing(self):
        """Another answer counts from the 23rd on, and it reads 7 % less: not slower with the same version. The stamp of the records says it, and the text of
        that run and the page's list of changes, once."""
        said, shown = self.anew(23, "llama.cpp on the CPU of the Galaxy S26 with 1,024 tokens in, 256 tokens out (Qwen 3 0.6B)"), self.anew(23)

        def seen(way, *days):
            nights = self.new_way_nights(*((day, "week", ("llama.cpp", "b13368", *((18.6, 93.0) if day > 22 else (20.0, 100.0)), {"own": True, "way": way if day > 22 else ""})) for day in days))
            return [(text.count(said), text.count("in a new way"), self.changed_part(page).count(shown), len(changes["cells"]), len(changes["open"])) for text, changes, page in nights]
        self.assertEqual(seen("+three-pass", 20, 21, 22, 23, 24), [(0, 0, 0, 0, 0)] * 3 + [(1, 1, 1, 0, 0), (0, 0, 0, 0, 0)])
        self.assertEqual(seen("+three-pass", 23, 24), [(0, 0, 0, 0, 0)] * 2)                  # nothing before it: no new way
        self.assertEqual(seen("", 20, 21, 22, 23, 24)[3:], [(0, 0, 0, 0, 2), (0, 0, 0, 2, 0)])     # without the ending it reads as a slower version
        self.assertEqual(seen("+another", 20, 21, 22, 23)[3:], [(0, 1, 0, 0, 0)])           # an ending without plain words is named as another way
        release = [(day, "week", ("llama.cpp", version, 20.0, 100.0, {"own": True, "way": way})) for day, version, way in ((21, "b13368", ""), (22, "b13368", ""), (23, "b13642", "+three-pass"))]
        text = self.new_way_nights(*release, subject=("--subject", "llama.cpp"))[-1][0]       # a new version in the same night
        self.assertRegex(text, r"b13642 \(before: b13368\)")
        self.assertEqual((text.count(said), text.count("Not comparable with b13368"), text.count("measured in a new way: each launch does the task three times")), (0, 1, 1), text)

    def changed_part(self, page):
        """The page's list of changes. The day on which a row came to a new way of measuring stands beside its numbers further down, too."""
        return page.partition('<section id="changed">')[2].split("</section>")[0]

    def test_that_nothing_is_compared_is_said_once(self):
        """Two runtimes come to the new way in one night: one sentence for both among the changes. Each row has it beside its own number, too."""
        rows = lambda **more: [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0, dict(own=True, **more)), ("llama.cpp", "b13368", 20.0, 100.0, dict(own=True, **more))]      # noqa: E731
        text, _, page = self.new_way_nights((20, "week", *rows()), (22, "week", *rows(**self.NEW)))[-1]
        for shown in (text, self.changed_part(page)):
            self.assertEqual((shown.count("Measured in a new way since "), shown.count(self.anew(22))), (1, 1))
        where = "of the Galaxy S26 with 1,024 tokens in, 256 tokens out (Qwen 3 0.6B)"
        self.assertIn(self.anew(22, f"LiteRT-LM on the GPU {where} and llama.cpp on the CPU {where}"), text)

    def test_a_new_way_names_its_task_since_the_others_are_compared(self):
        """The short question gets two answers from the 22nd on; the speed test of the same runtime and phone does not, and falls 20 % that night."""
        chat = lambda **more: ("litert-lm-gpu", "v1.4.0", 100.0, 1000.0, {"task": "short-chat", "cold": True, **more})      # noqa: E731
        nights = self.new_way_nights(*((day, "week", ("litert-lm-gpu", "v1.4.0", 100.0, 1000.0, {}), chat()) for day in (19, 20, 21)),
                                     (22, "week", ("litert-lm-gpu", "v1.4.0", 80.0, 1000.0, {}), chat(**self.NEW)), subject=("--subject", "litert-lm"))
        text, changes, page = nights[-1]
        self.assertIn("20 % lower in one session", text)
        self.assertEqual([(c["metric"], c["task"]) for c in changes["open"]], [("decode_tps", HEAD)])
        self.assertIn(self.anew(22, "LiteRT-LM on the GPU of the Galaxy S26 (cloud) with a short question (Qwen 3 0.6B)"), text)
        self.assertIn(self.anew(22), page)
        self.assertNotIn("in a new way", nights[-2][0])

    def test_a_fall_stays_named_on_the_night_of_a_new_way_and_after_it(self):
        """20 % lower with a new release, seen on one night (not confirmed) or on two before the way changes: the next night says both, and no later
        one says that nothing changed. Also where the ending of the new way has no plain words."""
        run = lambda version, decode, **more: ("litert-lm-gpu", version, decode, 1000.0, more)      # noqa: E731
        before = [(day, "week", run("v1.4.0", 100.0 + day % 3 / 2)) for day in range(10, 16)]
        for way in ("+three-pass", "+another"):
            for old, head, lists in (((16,), "Not decided when the way of measuring changed on {} Dec", (0, 1)),
                                     ((16, 17), "Worse until the way of measuring changed on {} Dec, and the new numbers cannot show yet whether it still is", (1, 0))):
                new = old[-1] + 1, old[-1] + 2
                nights = self.new_way_nights(*before, *((day, "week", run("v1.5.0", 80.0)) for day in old), *((day, "week", run("v1.5.0", 80.4, way=way)) for day in new),
                                             subject=("--subject", "litert-lm"))[-2:]
                for (text, changes, _), named in zip(nights, (1, 0)):
                    self.assertIn(f"{head.format(new[0])}: LiteRT-LM decode with Qwen 3 0.6B on the "
                                  "Galaxy S26 (cloud), GPU: 100 with v1.4.0 (15 Dec), 80.0 tokens per second with v1.5.0", text)
                    self.assertEqual((text.count("in a new way"), "nothing changed" in text, (len(changes["still"]), len(changes["open"]))), (named, False, lists), text)

    def test_a_fall_that_was_not_decided_stays_in_sight_when_the_way_of_measuring_changes(self):
        """Too few runs to call it, and the new way adds none to them. Both versions in the new way end it, and where they are undecided as well, their
        numbers are the ones shown."""
        run = lambda version, decode, **more: ("litert-lm-gpu", version, decode, 1000.0, more)      # noqa: E731
        first = [(19, "week", run("v1.4.0", 100.0)), (20, "week", run("v1.4.0", 100.0)), (21, "week", run("v1.5.0", 80.0))]
        said = "Not decided when the way of measuring changed on 22 Dec: LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with v1.4.0 (20 Dec), 80.0 tokens per second with v1.5.0"
        for way in ("+three-pass", "+another"):
            nights = self.new_way_nights(*first, (22, "week", run("v1.5.0", 80.0, way=way)), (23, "week", run("v1.5.0", 80.0, way=way)), subject=("--subject", "litert-lm"))
            for text, changes, page in nights[-2:]:
                self.assertIn(said, text)
                self.assertEqual(("nothing changed" in text, [(c["metric"], c["measured_in_another_way_since"]) for c in changes["open"]]), (False, [("decode_tps", "2026-12-22")]), text)
                self.assertIn("<summary>Not decided: 1.", page)
            self.assertNotIn("when the way of measuring changed", nights[2][0])
        for old, new, left in ((100.0, 99.0, []), (100.0, 85.0, [85.0])):
            text, changes, _ = self.new_way_nights(*first, (22, "week", run("v1.4.0", old, **self.NEW)), (23, "week", run("v1.5.0", new, **self.NEW)), subject=("--subject", "litert-lm"))[-1]
            self.assertEqual([c["now"]["value"] for c in changes["open"] if c["metric"] == "decode_tps"], left, text)
            self.assertNotIn("when the way of measuring changed", text)

    def test_a_new_way_names_each_phone_as_its_own_rows_do(self):
        """Our own Galaxy S26 and a rented one are two machines with one model name: only the rented one says so, and what began on the one has not begun on
        the other."""
        ours, rented = {"own": True}, {}
        run = lambda phone, **more: ("llama.cpp", "b13368", 20.0, 100.0, dict(phone, **more))      # noqa: E731
        said = lambda day, phones: self.anew(day, f"llama.cpp on the CPU of the {phones} with 1,024 tokens in, 256 tokens out (Qwen 3 0.6B)")      # noqa: E731
        for name, first, second, other in (("Galaxy S26", ours, "Galaxy S26 (cloud)", rented), ("Galaxy S26 (cloud)", rented, "Galaxy S26", ours)):
            _, one, two = self.new_way_nights((20, "week", run(ours), run(rented)), (22, "week", run(first, **self.NEW), run(other)),
                                              (23, "week", run(first, **self.NEW), run(other, **self.NEW)))
            self.assertEqual((one[0].count(said(22, name)), one[0].count("in a new way"), self.changed_part(one[2]).count(self.anew(22))), (1, 1, 1), one[0])
            self.assertEqual((two[0].count(said(23, second)), two[0].count("in a new way")), (1, 1), two[0])
        both = self.new_way_nights((20, "week", run(ours), run(rented)), (22, "week", run(ours, **self.NEW), run(rented, **self.NEW)))[-1][0]
        self.assertIn(said(22, "Galaxy S26 and Galaxy S26 (cloud)"), both)

    def test_a_second_list_comes_to_a_new_way_a_night_later(self):
        """Its first night is named with its own day, and with the model."""
        one = lambda **more: ("llama.cpp", "b13368", 20.0, 100.0, dict(own=True, **more))      # noqa: E731
        two = lambda **more: ("llama.cpp", "b13368", 9.0, 50.0, dict(own=True, model="Qwen3-1.7B", **more))      # noqa: E731
        texts = [text for text, _, _ in self.new_way_nights((19, "a", one()), (20, "b", two()), (22, "a", one(**self.NEW)), (23, "b", two(**self.NEW)),
                                                            (24, "a", one(**self.NEW)), (25, "b", two(**self.NEW)))]
        where = "llama.cpp on the CPU of the Galaxy S26 with 1,024 tokens in, 256 tokens out"
        self.assertIn(self.anew(22, f"{where} (Qwen 3 0.6B)"), texts[2])
        self.assertIn(self.anew(23, f"{where} (Qwen 3 1.7B)"), texts[3])
        for text in (*texts[:2], *texts[4:]):
            self.assertNotIn("new way", text)

    def test_what_a_reply_was_like_is_no_way_of_measuring(self):
        """A reply that repeats itself stands in brackets behind the ending: the night that began is named, and not the next one. Two changes of one night are
        one sentence."""
        run = lambda **more: ("llama.cpp", "b13368", 20.0, 100.0, dict(own=True, **more))      # noqa: E731
        nights = self.new_way_nights((20, "week", run()), (21, "week", run()), (22, "week", run(protocolFlags=["reply-repeats-itself"], **self.NEW)), (23, "week", run(**self.NEW)))
        self.assertEqual([text.count("in a new way") for text, _, _ in nights], [0, 0, 1, 0])
        both = self.new_way_nights((20, "week", run()), (22, "week", run(way="+three-pass+five-pass")))[-1][0]
        self.assertIn(self.anew(22, what="Each launch does the task five times. Each launch does the task three times."), both)
        self.assertEqual(both.count("in a new way"), 1)

    def test_every_ending_of_the_method_has_plain_words(self):
        with open(os.path.join(HERE, "..", "..", "methodology", "fairness-rules.md"), encoding="utf-8") as fh:
            table = [line.split("|")[-2] for line in fh if line.startswith("| ") and "`+" in line.split("|")[-2]]
        endings = {ending for cell in table for ending in re.findall(r"`\+([\w-]+)`", cell) if "on request" not in cell}
        self.assertGreater(len(endings), 3)
        self.assertEqual([e for e in sorted(endings - same_way.SILENT_STAMPS)
                          if same_way.stamp_words("cli-v3", f"cli-v3+{e}") in ([], same_way.stamp_words("cli-v3", "cli-v3+no-such-ending"))], [])

    def test_first_answers_are_counted_and_not_drawn(self):
        text = {"task": "long-context-1024-gen256", "cold": True}
        for week in range(5):
            self.results.session(f"2026-11-{week * 7 + 1:02d}", [("litert-lm-gpu", "v1.4.0", 100, 1000, text)], run=f"{week + 1:04d}")
        self.results.session("2026-12-23", [("litert-lm-gpu", "v1.5.0", 60, 600, text)], run="0006")
        heads, rows, board = self.board()
        self.assertEqual((heads[0], rows), ("▼ LiteRT-LM speed down: none certain, 2 not decided", []))
        self.assertIn("Not drawn: 2 numbers of first answers after the start, which decide nothing between two days", board)
        # side by side a second night decides it
        self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
        self.beside((300, 210))
        heads, rows, board = self.board()
        self.assertEqual((heads[0], rows), ("▼ LiteRT-LM speed down: none certain, 1 not decided", ["open"]))
        self.assertIn("Galaxy S26 (cloud), CPU, a long text, the first answer after the start</small>", board)

    def test_the_board_of_a_subject_holds_its_own_changes_and_an_own_build_has_no_version(self):
        for week in range(5):
            self.results.session(f"2026-11-{week * 7 + 1:02d}", [("litert-lm-gpu", "v1.4.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)],
                                 run=f"{week + 1:04d}")
        self.results.session("2026-12-23", [("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "own-main-0a1b2c3-1234abcd", 60, 1000),
                                            ("llama.cpp-gpu", "b13500", 80, 800), ("llama.cpp-gpu", "b13900", 40, 800)], run="0006")
        _, _, board = self.board()
        self.assertIn("→ the own build", board)
        self.assertNotIn("1234abcd</small>", board)
        self.assertNotIn("llama.cpp", board)
        _, _, board = self.board("--results", self.results.path)     # no subject: every runtime
        self.assertIn("llama.cpp b13500 → b13900", board)

    def test_the_board_says_confirmed_on_the_second_night(self):
        for _ in range(2):
            self.weeks_of_two((60.0,))
        heads, rows, board = self.board()
        self.assertEqual((heads[0], rows), ("▼ LiteRT-LM speed down: 1, said before", ["called"]))
        self.assertIn('<span class=state>confirmed</span>', board)

    def test_a_fall_that_an_earlier_run_said_stays_in_the_picture(self):
        for _ in range(3):
            self.weeks_of_two((60.0,))
        heads, rows, board = self.board()
        self.assertEqual((heads[0], rows), ("▼ LiteRT-LM speed down: 1, said before", ["called"]))
        self.assertIn('<span class=state>said before</span>', board)
        self.assertIn("v1.4.0 → v1.5.0", board)
        # a second older version beside it: the number is one number, taken once
        self.results.session("2026-12-30", [("litert-lm-gpu", f"v1.{n}.0", 100 if n < 5 else 60, 1000) for n in (3, 4, 5)], run="0009")
        heads, rows, _ = self.board()
        self.assertEqual((heads[0].split(":")[1].strip()[0], len(rows)), ("1", 1))
        self.assertNotIn(", and 1 said before", heads[0])

    def test_the_sentence_says_when_what_got_worse_is_memory(self):
        for week, (version, held) in enumerate([("v0.20.0", 900.0)] * 6 + [("v0.21.0", 1400.0)] * 2):
            self.results.session(str(datetime.date(2026, 10, 1) + datetime.timedelta(days=7 * week)), [("litert-lm-cpu", version, 100, 1000, {"memory": held})], run=f"{week + 1:04d}")
        page = self.page()
        self.assertIn("<h3>Lower than on an earlier day, or more memory: 1</h3>", page)
        self.assertEqual(self.fallen(), [])      # more memory is not slower

    def test_without_a_change_of_speed_there_is_no_picture(self):
        self.results.weeks(["v0.20.0"] * 3)
        self.assertEqual(self.board(), ([], [], ""))

    def test_a_chart_draws_the_rival_with_the_history_and_dates_an_old_end(self):
        """llama.cpp has five days and ends before the last run does; ONNX Runtime has one faster point in the last run."""
        for week in range(5):
            rows = [("litert-lm-gpu", "v0.20.0", 100, 1000)] + ([("llama.cpp-gpu", "b13500", 80, 800)] if week < 4 else [])
            self.results.session(f"2026-11-{week * 7 + 1:02d}", rows, run=f"{week + 1:04d}")
        page = self.page()
        (figure,) = re.findall(r'<figure class="chart">.*?</figure>', page, re.S)
        ends = re.findall(r'<text class="value end (s\d)"[^>]*>([^<]+)</text>', figure)
        self.assertEqual([css for css, _ in ends], ["s1", "s2"])
        self.assertNotIn(",", ends[0][1])             # measured in the last run: the number alone
        self.assertTrue(ends[1][1].endswith(", 22 Nov"), ends[1][1])
        self.assertIn("A number stands at the newest point of its line", page)
        self.assertNotIn("lower than the version before", page)     # no chart has the mark

    def test_a_table_below_repeats_no_speed_of_a_first_table(self):
        """The first tables have the two speeds and the right answers; the ones below what is new: the first token and the memory."""
        def heads(page, css):
            return [[re.sub("<[^>]+>", "", head) for head in re.findall(r'class="metric">(.*?) <small>', table)] for table in re.findall(rf'<table class="{css}">.*?</table>', page, re.S)]
        rows = [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)]
        self.results.session("2026-12-23", rows, run="0001")
        page = self.page()
        self.assertEqual(heads(page, "lead")[0][:2], ["Decode", "Prompt speed"])
        self.assertEqual(heads(page, "lead wide"), [["First token", "Peak memory"]])
        # a short question has no first table: all four stand below, with three runtimes in two tables
        self.results.session("2026-12-24", [(*row, {"task": "native-benchmark-20x128"}) for row in rows + [("executorch-vulkan", "v1.6.0", 60, 600)]], run="0002", tag="chat")
        page = self.page()
        self.assertIn("thead a { overflow-wrap: normal; }", page)       # the head that is a link: "Mem / ory" on a phone's width
        self.assertEqual(heads(page, "lead wide"), [["First token", "Peak memory"], ["Decode", "Prompt speed"], ["First token", "Peak memory"]])

    def test_a_runtime_that_ran_without_a_speed_has_its_reason(self):
        """The table below leaves the speeds out, so the reason has to stand at the empty place in the first one."""
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800),
                                            ("executorch-vulkan", "v1.6.0", 60, 600, {"protocolFlags": ["engine-timeout"]})], run="0001")
        page = html.unescape(self.page())
        first = re.search(r'<table class="lead">.*?</table>', page, re.S)[0]
        for number in set(re.findall(r"—<sup>(\d+)</sup>", first)):
            self.assertRegex(page, rf"<li><sup>{number}</sup> \w")
        self.assertEqual((first.count(">—<sup>"), first.count(">—<")), (2, 2))      # its two speeds: no dash without a note

    def test_the_file_stays_after_the_figures_wide_and_narrow(self):
        cells = {rt: {"file": "second.litertlm", "current": {"bits": {"text": f"{bits}-bit"}}} for rt, bits in (("A", 4), ("B", 8))}
        row = {"id": "x", "folded": True, "model": "Gemma 4 E2B", "label": "4-bit, second.litertlm", "cells": cells}
        for columns in (["A", "B"], ["A", "B", "C"]):
            self.assertIn("bits, second.litertlm</small>", page_module.row_name(row, columns))

    def test_the_bits_stand_in_the_order_of_the_columns(self):
        cells = {rt: {"file": rt, "current": {"bits": {"text": f"{bits} bits on average"}}} for rt, bits in (("llama.cpp", "4.6"), ("LiteRT-LM", "5.2"))}
        row = {"id": "x", "folded": True, "model": "Qwen 3 0.6B", "label": "", "cells": cells}
        for columns, words in ((["LiteRT-LM", "llama.cpp"], "5.2 / 4.6 bits"), (["LiteRT-LM", "MLX", "llama.cpp"], "5.2 / — / 4.6 bits"),
                               (["llama.cpp", "LiteRT-LM", "MLX"], "4.6 / 5.2 / — bits")):
            self.assertIn(f"<small>{words}, ", page_module.row_name(row, columns))
        self.assertIn("<small>4.6 / 5.2 bits</small>", page_module.row_name(row, ["MLX"]))      # a part without its runtimes: all it has
        # one figure a file, whatever words the entry has for its parts
        parts = {"LiteRT-LM": {"width": "mixed", "bpw": 5.17}, "llama.cpp": {"width": "4", "bpw": 4.5}}
        for rt, line in cells.items():
            line["current"] = {"a": rt, "bits": {"text": "body mixed, output 4, embedding 4 bits", "class": "mixed"}}
        with unittest.mock.patch.object(judge, "_bits", lambda rt: {"groups": {"body": parts[rt]}}):
            self.assertIn("<small>5.2 / 4 bits, LiteRT-LM, llama.cpp</small>", page_module.row_name(row, ["LiteRT-LM", "llama.cpp"]))
        with unittest.mock.patch.object(judge, "_bits", return_value=None):
            self.assertIn("<small>bits not known, LiteRT-LM, llama.cpp</small>", page_module.row_name(row, ["LiteRT-LM", "llama.cpp"]))

    def test_a_file_mostly_in_2_bits_is_not_called_4_bit(self):
        row = {"id": "x", "folded": True, "model": "Gemma 4 E2B", "label": "4-bit, a.gguf", "cells": {"llama.cpp": {"file": "a.gguf", "current": {"a": "a", "bits": {"text": "4-bit"}}}}}
        for width, bpw, words in (("mixed", 3.17, "3.2 bits"), ("mixed", 4.64, "4-bit"), ("4", 4.5, "4-bit")):
            with unittest.mock.patch.object(judge, "_bits", return_value={"groups": {"body": {"width": width, "bpw": bpw}}}):
                self.assertIn(f"<small>{words}, a.gguf</small>", page_module.row_name(row, ["LiteRT-LM", "llama.cpp"]))
        with unittest.mock.patch.object(judge, "_bits", return_value={"groups": {"body": {"width": "2", "bpw": 2.13}}}):
            self.assertIn("<small>2-bit, a.gguf</small>", page_module.row_name(dict(row, label="2-bit, a.gguf"), ["llama.cpp"]))

    def test_a_row_can_have_none_of_the_runtimes_of_a_part(self):
        """With more runtimes than fit beside each other a device has several tables, and a model stands in all of them."""
        rows = [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800), ("executorch-vulkan", "v1.6.0", 60, 600)]
        self.results.session("2026-12-23", [*rows, ("executorch-vulkan", "v1.6.0", 50, 500, {"model": "Mid-1B"})], run="0001")
        with unittest.mock.patch.object(page_module, "RIVALS_PER_TABLE", 1):
            self.assertIn("Mid-1B", self.page())

    def test_a_reason_stands_once_with_every_place_it_belongs_to(self):
        end = page_module.End()
        for text, where in (("measured on two days", "one"), ("Measured on two days.", "two"), ("another reason", "one")):
            end.reason(text, where)
        self.assertEqual({text: list(places) for text, places in end.reasons.items()}, {"Measured on two days.": ["one", "two"], "Another reason.": ["one"]})

    def trials_page(self, *extra, litert=None, llama=None):
        """One CPU row on the lab phone. The GPU and the other phone have no numbers."""
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100), ("llama.cpp", "b13500", 25, 50), *extra], run="0001")
        base = dict(platform="android", processor="CPU", status="fastest", devices=None, since="always", release="1", shows=[], times=[],
                    proof="not measured", tried_release="not tried", tried_threads="not tried", tried_flags="open", tried_file="not tried")
        date = "2026-12-23 " + page_module.BUILD_PAGE.split("/main/")[1]
        forms = [dict(base, id="a", name="v1 & v2", runtime="litert-lm", tried_file=date),
                 dict(base, id="b", name="b13500", runtime="llama.cpp", devices=["Galaxy S26"], tried_threads=date),
                 dict(base, id="c", name="b13600", runtime="llama.cpp", devices=["Pixel 8a"]),
                 dict(base, id="d", name="gpu", runtime="litert-lm", processor="GPU", tried_threads="-"),
                 dict(base, id="e", name="v1", runtime="executorch", tried_threads=date)]
        forms[0].update(litert or {})
        forms[1].update(llama or {})
        with unittest.mock.patch.object(judge.fastest_forms, "table", return_value=forms):
            return self.page()

    def test_older_release_and_different_settings_mark_both_speeds(self):
        page = self.trials_page(litert=dict(release="v0.22.0"), llama=dict(release="b13500", shows=[[("engine_command", True, "-t 8")]]))
        first = page.split('<ul class="under">', 1)
        self.assertIn("※ older version v0.21.0: Qwen3-0.6B (LiteRT-LM)", first[1].split("</ul>")[0])
        self.assertIn("※ not in its fastest known form: Qwen3-0.6B (llama.cpp)", first[1].split("</ul>")[0])
        speeds = re.findall(r"<td[^>]*>(.*?)</td>", first[0])
        self.assertEqual([cell.count("※") for cell in speeds], [1] * 8)   # wide table and cards

    def test_matching_form_and_newer_release_need_no_note(self):
        page = self.trials_page(litert=dict(release="0.21.0", shows=[[("model_file", True, "wi4b32")]]),
                                llama=dict(release="b13400", shows=[[("engine_version", True, "snapdragon")]]))
        self.assertNotIn("not in its fastest known form", page)
        self.assertNotIn("older version b13500", page)

    def test_a_measured_gain_covers_only_its_own_speed(self):
        for metrics, proof, words in ((standings.SPEEDS, "measured in turns", "another form measured faster"),
                                      (["prefill_tps"], "measured in turns", "another form measured faster"),
                                      (standings.SPEEDS, judge.fastest_forms.MAKERS, "a faster form not measured here")):
            self.fresh()
            form = types.SimpleNamespace(gains=dict.fromkeys(metrics, 1.5), kept=None,
                                         line={"name": "other build", "proof": proof, "form": "other build", "id": "test"})
            with unittest.mock.patch.object(standings, "faster_form", side_effect=lambda p: form if p["arm"] == "llama.cpp" else None):
                page = self.trials_page(llama=dict(release="b13500", shows=[[("engine_version", True, "snapdragon")]]))
            notes = page.split('<ul class="under">')[1].split("</ul>")[0]
            self.assertEqual(notes.count(words), 1)
            self.assertEqual(notes.count("not in its fastest known form"), int("decode_tps" not in metrics))

    def test_a_release_named_by_its_commit_can_have_different_flags(self):
        commit = "abc12345" * 5
        form = dict(release="3.33.0=" + commit[:12], shows=[[("harness_stamp", True, "fast")]])
        for version, stamp, expected in ((commit, "default", "not in its fastest known form"), (commit, "fast", ""),
                                         ("main-abc1234", "default", ""), ("0.2.0+patch", "default", ""),
                                         ("library:0.17.0", "default", ""), ("litertlm-android:0.17.0", "default", "older version litertlm-android:0.17.0")):
            record = dict(engine_version=version, harness_stamp=stamp)
            point = dict(engine=version, platform="mac", task=HEAD, arm="mlx-swift", a={})
            with unittest.mock.patch.object(judge, "form_row", return_value=(record, [])):
                self.assertEqual(page_module.form_note(point, form), expected, version)

    def test_the_form_note_names_each_model_once_or_sums_up_the_table(self):
        other = [(arm, version, 22, 105, {"model": model}) for model in ("Two-2B", "Three-3B")
                 for arm, version in (("litert-lm-cpu", "v0.21.0"), ("llama.cpp", "b13500"))]
        for count in (1, 2):
            self.fresh()
            forms = dict(shows=[[("model_id", False, "qwen")]], release="v0.21.0")
            if count == 2:
                forms["shows"] = [[("model_id", True, "three")]]
            page = self.trials_page(*other, litert=forms, llama=dict(release="b13500", shows=[[("model_file", False, "qwen")]]))
            notes = page.split('<ul class="under">')[1].split("</ul>")[0]
            self.assertEqual(notes.count("not in its fastest known form"), 1)
            if count == 1:
                self.assertIn("※ not in its fastest known form: Qwen3-0.6B (LiteRT-LM, llama.cpp)", notes)
            else:
                self.assertIn("In every row except Three-3B, at least one runtime is not in its fastest known form.", notes)

    def test_trials_table_only_has_forms_with_numbers(self):
        page = self.trials_page()
        self.assertIn("<summary>What was tried to find each runtime's fastest form</summary>", page)
        table = page.split('<details id="tried">')[1].split('</details>')[0]
        self.assertIn("the fastest public form we know for each runtime on each kind of device", table)
        self.assertIn("what we tried to find it", table)
        self.assertIn("Every speed measured with an older release or a different file, thread count or setting carries ※", table)
        self.assertNotIn("A missing ※", table)
        self.assertIn("<th>fastest known form</th>", table)
        self.assertNotIn("Every runtime runs", page)
        self.assertEqual(re.findall(r'<tr id="tried-(.*?)">', table), ["a", "b"])
        self.assertIn("v1 &amp; v2", table)
        self.assertIn("Galaxy S26", table)
        self.assertEqual(table.count('href="' + page_module.BUILD_PAGE + '">23 Dec</a>'), 2)
        self.assertEqual(table.count("being checked"), 2)
        self.assertNotIn("results/", re.sub("<[^>]+>", "", table))
        self.assertEqual(page_module.trial_cell("-"), "—")

    def test_trials_links_name_the_side_in_the_reason(self):
        for reason, target in [("another public form of llama.cpp was measured here, up to 2 times as fast", "b"),
                               ("another public form of LiteRT-LM may be faster (v2); not measured here yet", "a")]:
            self.fresh()
            with unittest.mock.patch.object(standings, "no_order", return_value=[(reason, "", "")]):
                page = self.trials_page()
            link = '">what was tried for each runtime</a>'
            self.assertEqual(page.count('href="#tried' + link), 1)
            intro = page.split("<table")[0]
            self.assertIn('href="#tried' + link, intro)
            self.assertNotIn("older release", intro)        # the long sentence stands with the table
            self.assertEqual(re.findall(r'href="#tried-([^"]+)" title="[^"]+' + link, page), [target])

    def test_trials_for_one_side_are_said_once_even_with_three_runtimes(self):
        page = self.trials_page(("executorch", "v1", 15, 80))
        self.assertNotIn("Tried for one side only", page.split('<details class="runs"')[0])
        self.assertEqual(page.count("Tried for one side only"), 1)
        self.assertIn("threads (ExecuTorch: 23 Dec, LiteRT-LM: not tried, llama.cpp: 23 Dec)", page)
        self.assertIn("model file (ExecuTorch: not tried, LiteRT-LM: 23 Dec, llama.cpp: not tried)", page)
        self.assertNotIn("settings (", page)

    def test_trials_rule_points_to_the_page(self):
        rules = " ".join((pathlib.Path(records.ROOT) / "methodology/fairness-rules.md").read_text(encoding="utf-8").split())
        self.assertNotIn("Not yet: no pair says it.", rules)
        self.assertIn("every runtime is compared at its fastest public form", rules)
        self.assertIn("Not yet: some rows run an older or a slower form", rules)
        for text in (rules, " ".join((pathlib.Path(records.ROOT) / "docs/what-the-numbers-mean.md").read_text().split())):
            self.assertIn("speed measured with an older release or a different file, thread count or setting", text)
            self.assertNotIn("A missing ※", text)
        self.assertIn("What was tried to find each runtime's fastest form", rules)

    def test_trials_have_labelled_cards_at_phone_width(self):
        page = self.trials_page()
        mobile = page.split("@media (max-width: 999px)")[1].split("@media")[0]
        self.assertIn(".trials thead { display: none;", mobile)
        self.assertIn(".trials tr { display: block;", mobile)
        self.assertIn("content: attr(data-label)", mobile)
        self.assertIn("overflow-wrap: anywhere", mobile.split(".trials td {")[1].split("}")[0])
        table = page.split('<table class="trials">')[1].split("</table>")[0]
        self.assertEqual(re.findall('data-label="(.*?)"', table), re.findall("<th>(.*?)</th>", table) * 2)

    def test_each_number_with_a_fall_names_its_runtime_once(self):
        def fall(mhz):
            return {"cpuMaxFreqMHz": {"policy0": {"start": 3240, "min": mhz, "hw": 3600, "cpus": "0-5"}},
                    "protocolFlags": ["cpu-capped"], "cpusAllowedList": "0-5"}
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100, fall(1800)), ("llama.cpp", "b13500", 25, 50, fall(2520)),
                                           ("litert-lm-cpu", "v0.21.0", 22, 105, {"model": "Mid-1B", **fall(2700)}),
                                           ("llama.cpp", "b13500", 23, 55, {"model": "Mid-1B"})], run="0001")
        page = self.page().replace("\xa0", " ")
        self.assertNotIn("◇", page)
        note = "※ the phone lowered its CPU clock limit during the runs: Qwen3-0.6B (LiteRT-LM by up to 40 %, llama.cpp by up to 20 %)"
        self.assertEqual(page.count(f"<li>{note}</li>"), 2)
        first = page.split('<ul class="under">')[0]
        for value in ("20.0", "25.0"):
            self.assertEqual(first.count(">" + value + page_module.MARK), 2)
        self.assertNotIn(page_module.MARK * 2, page)

    def test_clock_sentence_names_the_rows_without_a_fall(self):
        held = {"cpuMaxFreqMHz": {"policy0": {"start": 3600, "min": 1800, "hw": 3600, "cpus": "0-5"}},
                "protocolFlags": ["cpu-capped"], "cpusAllowedList": "0-5"}
        rows = []
        for model in ("One-1B", "Two-2B", "Three-3B"):
            rows.extend([("litert-lm-cpu", "v0.21.0", 20, 100, {"model": model}),
                         ("llama.cpp", "b13500", 25, 50, dict(held if model != "Three-3B" else {}, model=model))])
        self.results.session("2026-12-23", rows, run="0001")
        page = self.page().replace("\xa0", " ")
        self.assertIn("Except for Three-3B, every row has a number measured while the phone lowered its CPU clock limit by more than 15 %.", page)
        self.assertNotIn("※ the phone lowered its CPU clock limit during the runs:", page)

    def test_short_notes_leave_out_what_the_table_already_says(self):
        rows = [dict(id=name, device="Phone", processor="CPU", task=HEAD, model=name, cells={}) for name in "ABC"]
        for words in (judge.note_words("another form of MLX (its Python package)"), "measured on different days", "other number of threads"):
            def marks(row, metric, runtimes):
                return judge.RowMarks({}, {}, {}, (words, words) if row["id"] != "C" else None, {}, None)
            with unittest.mock.patch.object(standings, "marks", marks):
                colours = page_module.Colours({"folder": types.SimpleNamespace(named=list)}, rows, [], standings.SPEEDS)
            colours.words[words] = {("A", ""): None, ("B", ""): None}
            self.assertEqual(colours.html().count(words), 1)
            colours.words[words]["C", ""] = None
            self.assertIn(f"※ {words}: C</li>", colours.html())

    def test_a_note_names_a_model_once_with_all_its_runtimes(self):
        colours = page_module.Colours({}, [], [], ())
        colours.name = {"a": "A", "b": "B", "c": "C"}
        colours.words = {"replies cut": {("a", " (LiteRT-LM)"): None, ("b", ""): None, ("a", " (LiteRT-LM (XNNPACK))"): None, ("c", " (llama.cpp)"): None}}
        self.assertIn("<li>※ replies cut: A (LiteRT-LM, LiteRT-LM (XNNPACK)), B, C (llama.cpp)</li>", colours.html())
        colours.words = {"replies cut": {("a", " (LiteRT-LM)"): None, ("a", ""): None}}      # the whole row says more than one runtime of it
        self.assertIn("<li>※ replies cut: A</li>", colours.html())

    def test_a_combined_note_keeps_only_the_unsaid_reason(self):
        colours = page_module.Colours({}, [], [], ())
        colours.name = {"a": "A", "b": "B"}
        colours.covered["measured on different days"].add("a")
        colours.at_row["a"] = {"other bits; measured on different days": None, "other bits; too few runs": None}
        self.assertEqual(colours.row({"id": "a"}), page_module.MARK)
        self.assertNotIn("measured on different days", colours.html())
        self.assertEqual(colours.html().count("other bits"), 1)
        self.assertIn("too few runs", colours.html())

    def test_clock_fall_counts_only_the_launches_of_the_number(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        point = self.marks(where="CPU")[2]["cells"]["LiteRT-LM"]["current"]
        first, second, third = point["rows"]
        for run, drop in zip(point["rows"], ("25", "65", "90")):
            run.update(cpu_capped="true", cpu_cap_drop_pct=drop, cpu_cap_start_drop_pct="10")
        third["source"] = "another launch"
        second["runtime"] = "litert-lm-gpu"
        self.assertFalse(page_module.clock_fall(point))
        first["cpu_cap_drop_pct"] = "25.1"
        self.assertTrue(page_module.clock_fall(point))
        second["runtime"] = first["runtime"]
        self.assertEqual(page_module.clock_fall(point), "by up to 55 %")

    def test_the_same_legend_is_shown_with_a_tie_and_with_one_number(self):
        """Two numbers that are about the same are both green; a number alone has no colour."""
        for rows, tied in (([("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 100, 1000)], True), ([("litert-lm-gpu", "v0.21.0", 100, 1000)], False)):
            self.fresh()
            self.results.session("2026-12-23", rows, run="0001")
            page = self.page()
            self.assertEqual('<table class="lead">' in page, tied)
            self.assertEqual(self.ranked(page), (["100", "100"] if tied else [], []))
            self.assertEqual(page.count(page_module.GREEN_LEGEND), 1)
            self.assertIn(f'<a href="{page_module.WIDTHS_PAGE}">table of widths</a>', page)

    def test_every_head_names_its_runtimes_and_stays_in_sight(self):
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        page = self.page()
        for table in re.findall(r'<table class="lead[^"]*">.*?</table>', page, re.S):
            metrics = table.count('class="metric"')
            self.assertEqual([table.count(f'<span class="rt">{rt}</span>') for rt in ("LiteRT-LM", "llama.cpp")], [metrics, metrics])
        self.assertRegex(page, r"\.lead thead \{[^}]*position: sticky; top: var\(--top, 0\)")
        for card in re.findall(r'<table class="by-model">.*?</table>', page, re.S):     # on a phone the name stands beside its numbers
            self.assertEqual([re.sub("<[^>]+>", "", x) for x in re.findall(r'<th scope="row"[^>]*>(.*?)</th>', card)], ["LiteRT-LM", "llama.cpp"])

    def test_above_the_first_table_stand_the_title_and_one_line(self):
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        page = self.page()
        above = page[page.index("<h1>"):page.index('<table class="lead">')]
        above = re.sub(r"</?a\b[^>]*>", "", above)
        above = html.unescape(re.sub("<[^>]+>", " ", above)).replace("\u00a0", " ")
        self.assertEqual(" ".join(above.split()), "LiteRT-LM beside other runtimes: speed on real devices Tokens per second, higher is faster. "
                         "Green and bold: the fastest number of the row, and every number too close to it to call. "
                         "How close depends on the machine and the task. See the table of widths.")
        self.assertIn(f'<a href="{page_module.WIDTHS_PAGE}">table of widths</a>', page)

    def test_runs_two_fold_apart_stand_beside_their_number(self):
        stalled = {"each": [(0.5, 100.0), (0.9, 101.0), (0.4, 99.0)]}
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 1, 100, stalled), ("llama.cpp-gpu", "b13500", 13, 800)], run="0001")
        page = self.page()
        self.assertEqual(page.count("The runs of this number lie far apart: runs 0.4 to 0.9."), 1)
        self.assertIn("<li>※ its runs lie far apart: Qwen3-0.6B (LiteRT-LM)</li>", page)
        self.assertNotIn("runs 99", page)
        self.assertNotIn("±", page)

    def test_runs_beyond_the_width_have_their_ends_in_the_entry_alone(self):
        wide = {"each": [(50.0, 1000.0), (66.0, 1001.0), (52.0, 999.0)]}
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 1, 100, wide), ("llama.cpp-gpu", "b13500", 13, 800)], run="0001")
        page = self.page()
        self.assertEqual(page.count("runs 50.0 to 66.0"), 1)        # in the entry alone
        self.assertIn("Runs that lie far apart include decode, runs 50.0 to 66.0.", page)

    @chat_widths()
    def test_the_run_range_and_colours_are_the_same_with_both_tables(self):
        task = {"task": "native-benchmark-20x128"}
        stalled = dict(task, each=[(0.5, 100.0), (0.9, 101.0), (0.4, 99.0)])
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 1, 100, stalled),
                                            ("llama.cpp-gpu", "b13500", 13, 800, task)], run="0001", phone=OWN)
        local = os.path.join(self.results.path, "widths-local.tsv")
        with unittest.mock.patch.object(judge.widths, "LOCAL_TSV", local), unittest.mock.patch.object(judge, "set_line", SET_LINE):
            first = self.page()
            self.assertIn("runs 0.4 to 0.9", first)
            self.assertIn("more than 15 % for replies and 15 % for the first token", first)
            with open(local, "w", encoding="utf-8", newline="") as fh:
                judge.widths.write(fh, [dict(judge.widths.line("android", "GPU", "decode_tps", "short-chat"), width_percent="125")])
            self.assertEqual(self.page(), first)

    def test_a_local_phone_uses_its_own_width_for_the_colour_and_the_legend(self):
        chat = {"task": "native-benchmark-20x128"}
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 125, 100, chat),
                                            ("llama.cpp-gpu", "b13500", 100, 800, chat)], run="0001",
                             phone=dict(OWN, modelIdentifier="Pixel 8a"))
        local = os.path.join(self.results.path, "widths-local.tsv")
        with unittest.mock.patch.object(judge.widths, "LOCAL_TSV", local):
            self.assertIn("more than 20 % for replies and 30 % for the first token", self.page())
            self.assertEqual(self.marks()[0], {"LiteRT-LM": "g", "llama.cpp": "-"})
            with open(local, "w", encoding="utf-8", newline="") as fh:
                judge.widths.write(fh, [dict(judge.widths.line("android", "GPU", "decode_tps", "short-chat"), width_percent="35")])
            self.assertIn("more than 35 % for replies and 30 % for the first token", self.page())
            self.assertEqual(self.marks()[0], {"LiteRT-LM": "g", "llama.cpp": "g"})

    def test_a_width_over_100_leaves_the_reply_uncoloured_and_explains_it_once(self):
        chat = {"task": "native-benchmark-20x128"}
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 300, 100, chat),
                                            ("llama.cpp-gpu", "b13500", 100, 800, chat)], run="0001",
                             phone=dict(OWN, modelIdentifier="Pixel 8a"))
        local = os.path.join(self.results.path, "widths-local.tsv")
        with open(local, "w", encoding="utf-8", newline="") as fh:
            judge.widths.write(fh, [dict(judge.widths.line("android", "GPU", "decode_tps", "short-chat"), width_percent="125")])
        with unittest.mock.patch.object(judge.widths, "LOCAL_TSV", local):
            self.assertEqual(self.marks()[1].marks, {})
            self.assertEqual(self.page().count("The reply speeds on the GPU are not compared"), 1)

    def test_a_console_log_under_a_record_name_is_not_a_lost_record(self):
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0001")
        (folder,) = os.listdir(os.path.join(self.results.path, "raw"))
        for name, text in (("engine.jsonl", "YARDSTICK_NATIVE_OK prefill_tokens=1024\n"), ("cut.jsonl", '{"runtime": "litert-lm-gpu", \n')):
            with open(os.path.join(self.results.path, "raw", folder, name), "w") as fh:
                fh.write(text)
        page = self.page()
        self.assertIn("1 record file left out: not readable", page)
        self.assertIn("cut.jsonl", page)
        self.assertNotIn("engine.jsonl", page)

    # ---------------------------------------------------------------- against the other runtimes

    def test_another_runtime_that_got_faster_is_news(self):
        for n in range(6):
            self.results.session(f"2026-11-{n * 4 + 1:02d}", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13000", 80, 800)], run=f"{n + 1:04d}")
        self.results.session("2026-11-28", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 120, 800)], run="0007")
        text, changes = self.digest()
        self.assertIn("New versions: llama.cpp b13500 (before: b13000).", text)
        self.assertEqual((changes["cells"], changes["gaps"], len(changes["open"])), ([], [], 1))
        self.results.session("2026-12-02", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 120, 800)], run="0008")
        text, changes = self.digest()
        (cell,) = changes["cells"]
        self.assertEqual((cell["runtime"], cell["direction"], cell["worse"]), ("llama.cpp", "higher", True))
        self.assertIn("Higher: llama.cpp decode with ", text)
        self.assertIn("50 % higher", text)
        self.assertEqual([(g["rival"], g["metric"], g["was"], g["is"], g["grew"]) for g in changes["gaps"]],
                         [("llama.cpp", "decode_tps", "ahead", "behind", True)])
        self.assertIn("llama.cpp has a higher number: LiteRT-LM is now behind llama.cpp<small>", self.page())

    def test_a_distance_names_the_runtime_that_moved(self):
        """LiteRT-LM and llama.cpp side by side, each with its older version: (LiteRT-LM's two speeds, llama.cpp's) -> the sentence."""
        for n, (ours, theirs, said, moved) in enumerate((
                ((100, 100), (80, 120), "llama.cpp became faster: LiteRT-LM is now behind llama.cpp", ["llama.cpp"]),
                ((100, 100), (120, 150), "llama.cpp became faster: LiteRT-LM is further behind llama.cpp", ["llama.cpp"]),
                ((100, 100), (80, 60), "llama.cpp became slower: LiteRT-LM is further ahead of llama.cpp", ["llama.cpp"]),
                ((100, 80), (90, 90), "LiteRT-LM became slower: LiteRT-LM is now behind llama.cpp", ["LiteRT-LM"]),
                ((100, 80), (90, 120), "LiteRT-LM became slower and llama.cpp became faster: LiteRT-LM is now behind llama.cpp", ["LiteRT-LM", "llama.cpp"]))):
            with self.subTest(said), tempfile.TemporaryDirectory() as folder:
                self.results = Results(folder)
                self.results.session("2026-12-23", [("litert-lm-gpu", "v0.20.0", ours[0], 1000), ("litert-lm-gpu", "v0.21.0", ours[1], 1000),
                                                    ("llama.cpp-gpu", "b13000", theirs[0], 800), ("llama.cpp-gpu", "b13500", theirs[1], 800)], run=f"{n + 1:04d}")
                (gap,) = self.digest()[1]["gaps"]
                self.assertEqual((gap["said"], gap["moved"]), (said, moved))
                self.assertIn(said, self.page())

    def asked(self):
        """The file that says which falls a session with both versions has to settle."""
        path = os.path.join(self.results.path, "falls.json")
        self.assertNotRegex(self.run_command("digest", *self.subject, "--falls", path)[1], "Traceback|lower|higher")
        with open(path) as fh:
            return json.load(fh)["falls"]

    def test_the_file_of_open_falls(self):
        """One night of the newer version is not told to anybody. The next session has to measure both all the same, so the fall is in the file, with what
        that session needs to know."""
        text, changes = self.lower(80.0, nights=1)
        self.assertEqual((changes["cells"], changes["tell"]), ([], False), text)
        (fall,) = self.asked()
        self.assertEqual({k: fall[k] for k in ("device", "arm", "model_id", "file", "task", "context", "metric")},
                         {"device": "SM-S942U1 (DDP m1q-36)", "arm": "litert-lm-gpu", "model_id": FILES["litert-lm"][0], "file": FILES["litert-lm"][1], "task": HEAD,
                          "context": fall["context"], "metric": "decode_tps"})
        self.assertEqual([(fall[k]["engine"], fall[k]["value"], fall[k]["day"]) for k in ("older", "newer", "fell")],
                         [("v1.4.0", 101.0, "2026-11-05"), ("v1.5.0", 80.0, "2026-11-12"), ("v1.5.0", 80.0, "2026-11-12")])
        self.assertEqual((fall["nights"], fall["sessions_with_both"], fall["alone"], fall["told"], fall["sha256"]),
                         ({"older": 6, "newer": 1}, 0, None, "2026-11-12", {"older": "a" * 64, "newer": "a" * 64}))
        self.assertIn("21 % lower", fall["said"])
        first = fall["id"]
        self.lower(80.0, (100.0, {}), nights=1)
        (fall,) = self.asked()
        self.assertEqual((fall["id"], fall["alone"], fall["newer"]["value"], fall["fell"]["value"]), (first, {"value": 100.0, "day": "2026-11-19", "back": "2026-11-19"}, 100.0, 80.0))
        self.lower(80.0, (100.0, {}), (101.0, {}), nights=1)
        self.assertEqual(self.asked(), [], "two nights that are not lower settle what one low night left open")
        self.lower(80.0, (100.0, {}), (101.0, {}))
        self.assertEqual([f["id"] for f in self.asked()], [first], "what two low nights called takes a session with both versions")

    def test_what_the_file_of_open_falls_leaves_out(self):
        """A gain asks for nothing, and neither does a fall within 5 %, nor one that came with another model file. A new way of measuring does not close one."""
        for speed, options, there in ((130.0, {}, False), (97.0, {}, False), (80.0, {"sha": "b" * 64}, False), (80.0, {"way": "+another"}, True), (120.0, {"way": "+another"}, False)):
            with self.subTest(speed=speed, options=options):
                self.lower(speed, nights=1, **options)
                self.assertEqual(len(self.asked()), int(there))

    def test_a_version_that_ran_beside_the_older_one_in_another_task_only(self):
        """The older one has numbers of the speed test beside another runtime's: the text does not say that nobody has one."""
        chat = {"task": "short-chat", "cold": True}
        self.results.session("2026-12-16", [("litert-lm-cpu", "v1.4.0", 30.0, 300.0), ("llama.cpp", "b13368", 20.0, 100.0), ("llama.cpp", "b13368", 21.0, 110.0, chat),
                                            ("llama.cpp", "b13642", 21.0, 110.0, chat)], run="0001")
        self.assertNotRegex(self.digest()[0], "no number of LiteRT-LM that stands beside|no two runtimes side by side\\.")

    def test_every_number_stands_under_the_version_that_measured_it(self):
        """A new release came for the GPU only. The text names the phone without a version, and each number with its own."""
        rows = lambda gpu: [("litert-lm-cpu", "v1.4.0", 30.0, 300.0), ("litert-lm-gpu", gpu, 100.0, 1000.0), ("llama.cpp", "b13368", 20.0, 100.0)]      # noqa: E731
        self.results.session("2026-12-16", rows("v1.4.0"), run="0001")
        self.results.session("2026-12-23", rows("v1.5.0"), run="0002")
        text = self.digest()[0]
        self.assertIn("LiteRT-LM on Galaxy S26 (cloud) in more than one version, 23 December 2026", text)
        self.assertNotRegex(text, r"LiteRT-LM v1\.5\.0[^.]* on Galaxy S26 \(cloud\)")
        self.assertIn("CPU: LiteRT-LM v1.4.0 is ahead of llama.cpp in decode (30.0 to 20.0 tokens per second)", text)
        self.assertIn("New versions: LiteRT-LM v1.5.0 (before: v1.4.0).", text)
        self.results.session("2026-12-30", [("litert-lm-cpu", "v1.5.0", 30.0, 300.0), *rows("v1.5.0")[1:]], run="0003")
        self.assertIn("LiteRT-LM v1.5.0 on Galaxy S26 (cloud), 30 December 2026", self.digest()[0])       # the phone has run it before

    def test_the_version_before_is_the_one_of_the_same_processor(self):
        """The GPU runs another file of the runtime than the processor does, and has its own version before."""
        for day, version in ((16, "b11469"), (23, "b13642")):
            self.results.session(f"2026-12-{day}", [("llama.cpp-gpu", version, 80, 800), *([("llama.cpp", "b13368", 20.0, 100.0)] if day == 16 else [])], run=f"{day:04d}")
        text = self.digest("--subject", "llama.cpp")[0]
        self.assertIn("b13642 (before: b11469)", text)
        self.assertNotIn("before: b13368", text)

    def weeks_with_an_update(self, *after, patch="2026-12-05"):
        """Six weekly sessions of v1.4.0 at 100 tokens per second, then one a week at these speeds with this security patch -> the text."""
        self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
        for n, speed in enumerate([100.0] * 6 + list(after)):
            day = str(datetime.date(2026, 11, 12) + datetime.timedelta(days=7 * n))
            self.results.session(day, [("litert-lm-gpu", "v1.4.0", speed, 1000)], run=day.replace("-", ""), phone={**OWN, "securityPatch": "2026-09-01" if n < 6 else patch})
        return self.digest()

    def test_a_version_that_moved_with_an_update_of_the_phone_shows_both_numbers(self):
        """Nobody can say whether the version did it, so nothing is called. How far the number moved is said all the same."""
        text, changes = self.weeks_with_an_update(70.0)
        self.assertRegex(text, r"v1\.4\.0\b.*\b100 tokens per second \(17 Dec\), 70(\.0)? \(24 Dec\), 30 % lower; the phone's system was updated in between"
                               r"( \([^)]*\))?, so whether the runtime itself changed cannot be said\.")
        self.assertEqual((changes["tell"], changes["changed"], changes["cells"]), (False, False, []), text)

    def test_nothing_changed_after_an_update_names_the_number_of_before_it(self):
        for after in ((70.0, 70.5), (70.0, 70.5, 70.2)):
            with self.subTest(after=after):
                text, _ = self.weeks_with_an_update(*after)
                self.assertRegex(text, r"[Nn]othing changed since the system update of 24 Dec(ember 2026)? \(\d+ comparisons[^)]*\); before it: 100 tokens per second")
        text, _ = self.weeks_with_an_update(100.2, 100.5, patch="2026-09-01")       # no update: as before
        self.assertRegex(text, r"nothing changed \(")
        self.assertNotIn("system update", text)

    def test_mac_week_ranks_each_runtime_with_its_own_file(self):
        self.mac_pair(0, 1, 2)
        self.assertIn("LiteRT-LM is ahead of llama.cpp and behind MLX (Swift package)", self.digest()[0])
        self.assertEqual(self.ranked(self.page()), (["299"], ["100", "50.0"]))

    def mac_pair(self, *indices, day="23", run=None):
        rows = [("litert-lm", "v0.21.0", 100, 1000, {"way": judge.prompt_clock.ONE_ENGINE}),
                ("mlx-swift", "v1.0.0", 300, 3000), ("llama.cpp", "b13500", 50, 500)]
        with unittest.mock.patch.dict(FILES, {"mlx-swift": ("Qwen/Qwen3-0.6B-MLX-8bit", "", "int8")}):
            self.results.session(f"2026-12-{day}", [rows[i] for i in indices], run=run or day,
                                 phone={"modelIdentifier": "Mac16,9", "systemName": "macOS", "ddp": None},
                                 device="this-mac", platform="mac")

    def test_mac_week_ranks_two_files_of_different_bits(self):
        self.mac_pair(0, 1)
        self.assertIn("LiteRT-LM is behind MLX (Swift package) in decode", self.digest()[0])
        self.assertEqual(self.ranked(self.page()), (["299"], ["100"]))
        self.results.summary()
        folder = records.Folder(self.results.path)
        self.assertTrue(records.add_from_summary(folder, None))
        with unittest.mock.patch.object(records, "read", return_value=folder):
            self.assertIn("LiteRT-LM is behind MLX (Swift package) in decode", self.digest()[0])
            self.assertEqual(self.ranked(self.page()), (["299"], ["100"]))

    MINE, OTHER = "Qwen3.5-0.8B_dynamic_wi8_afp32.litertlm", "Qwen3.5-0.8B_mixed48_h1024.litertlm"       # both listed, their answers passed

    def of_mac(self, day, week, *rows, task=HEAD, engine="v0.21.0"):
        """One set of runs on a Mac, a week's or not: rows = (LiteRT-LM's file or a runtime, how much shorter than 100 and 1,000 tokens per second)."""
        source = {"mlx-swift": ("mlx-community/Qwen3.5-0.8B-8bit", ""), "llama.cpp": ("ggml-org/Qwen3.5-0.8B-GGUF", "Qwen3.5-0.8B-Q8_0.gguf")}
        shas = {f["file"]: f["sha256"] for f in asked.model_list.find(asked.model_list.load(), "qwen3.5-0.8b")["files"] if f["runtime"] == "litert-lm"}
        done = []
        for name, percent in rows:
            arm, shorter = name if name in source else "litert-lm", 1 - percent / 100
            done.append((arm, {"litert-lm": engine, "mlx-swift": "v1.0.0"}.get(arm, "b13500"), 100 / shorter, 1000 / shorter,
                         {"way": judge.prompt_clock.ONE_ENGINE, "task": task, "sha": shas.get(name) or hashlib.sha256(name.encode()).hexdigest(), "spread": 0.001,
                          "source": source.get(arm) or ("litert-community/Qwen3.5-0.8B", name)}))
        with unittest.mock.patch.dict(FILES, {"mlx-swift": ("", "", "int8")}):
            self.results.session(f"2026-12-{day}", done, run=day, tag=f"week{len(task)}" if not week else "week", platform="mac",
                                 phone={"modelIdentifier": "Mac16,9", "systemName": "macOS", "ddp": None}, device="this-mac" if week else "m4max")

    def front(self, task=HEAD):
        self.data = news.compute(records.read(self.results.path))
        row, = next(rows for key, rows in self.data["tables"].items() if key[3] == task)
        return row, row["cells"]["LiteRT-LM"]["file"]

    def test_the_file_of_the_week_stays_in_front_up_to_five_percent(self):
        for percent, want in ((1.2, self.MINE), (6, self.OTHER)):
            with self.subTest(percent=percent):
                self.fresh()
                self.of_mac("20", False, (self.OTHER, percent))
                self.of_mac("23", True, (self.MINE, 0), ("mlx-swift", -20), ("llama.cpp", -30))
                row, file = self.front()
                self.assertEqual(file, want)
                line = row["cells"]["LiteRT-LM"]
                self.assertEqual(line["current"]["a"].get("other_file"), standings.NO_WEEK_YET if want == self.OTHER else None)
                self.assertEqual(bool(standings.no_order(dict(row, against="LiteRT-LM"), "MLX (Swift package)", "decode_tps")), want == self.OTHER)
                self.assertEqual({x["file"] for x in row["older"]}, {self.MINE, self.OTHER} - {want})      # in the fold, with its number
                self.assertEqual(front_files.beside_the_week(self.data["tables"]), (3, [
                    (f"Qwen 3.5 0.8B, LiteRT-LM, {HEAD}, Mac16,9", want, True)] if want == self.OTHER else []))
                self.assertIn("the front row shows the file that the newest week ran", page_module.render(self.data))

    def test_of_two_files_of_one_week_the_listed_one_stays_up_to_five_percent(self):
        third = "Qwen3.5-0.8B_int8.litertlm"
        for files, want in ((((self.MINE, 0), (self.OTHER, 2)), self.MINE), (((self.MINE, 0), (self.OTHER, 6)), self.OTHER),
                            (((third, 0), (self.OTHER, 2)), self.OTHER), (((third, 2), (self.OTHER, 0)), third)):       # without the listed one: the shorter
            self.fresh()
            self.of_mac("23", True, *files, ("llama.cpp", -30))
            row, file = self.front()
            self.assertEqual(file, want)
            self.assertFalse(row["cells"]["LiteRT-LM"]["current"]["a"].get("other_file"))       # the week ran both

    def test_the_newest_week_and_its_first_common_task_decide(self):
        self.of_mac("15", True, (self.OTHER, 1.2))              # the file of an older week
        self.of_mac("16", True, (self.OTHER, 2), task=LONG)
        self.of_mac("22", True, (self.MINE, 0))
        self.of_mac("23", True, (self.MINE, 0), task=LONG)
        self.assertEqual((self.front()[1], self.front(LONG)[1]), (self.MINE, self.MINE))
        self.of_mac("24", False, (self.OTHER, 6))               # the week reads the text first, and there it is not 5 % shorter
        self.assertEqual((self.front()[1], self.front(LONG)[1]), (self.MINE, self.MINE))
        self.of_mac("25", False, (self.OTHER, 6), task=LONG)
        self.assertEqual((self.front()[1], self.front(LONG)[1]), (self.OTHER, self.OTHER))
        self.of_mac("26", True, (self.MINE, 0), task=LONG)
        self.of_mac("27", False, (self.MINE, 0), (self.OTHER, 1), task="long-context-2048-gen256")      # a task that no week runs
        self.assertEqual(self.front("long-context-2048-gen256")[1], self.OTHER)
        self.assertFalse(self.front("long-context-2048-gen256")[0]["week"])

    def test_a_phone_and_a_mac_without_a_week_show_the_shortest_file(self):
        self.of_mac("20", False, (self.OTHER, 1.2))
        self.of_mac("23", False, (self.MINE, 0), ("llama.cpp", -30))
        self.assertEqual(self.front()[1], self.OTHER)
        self.assertNotIn("the newest week ran", page_module.render(self.data))
        self.fresh()
        files = [("litert-lm-gpu", "v0.21.0", speed, 1000, {"source": ("litert-community/Qwen3.5-0.8B", name), "sha": letter * 64})
                 for name, letter, speed in ((self.MINE, "a", 100), (self.OTHER, "b", 102))]
        self.results.session("2026-12-20", [files[1]], run="0001")
        self.results.session("2026-12-23", [files[0]], run="0002")
        self.assertEqual(self.front()[1], self.OTHER)

    def test_the_leaderboard_ranks_the_unlike_files_of_a_mac_week(self):
        self.mac_pair(0, 1)
        found = standings.build_lines(records.read(self.results.path))
        line = {x["arm"]: (x["arm"], x["current"]["a"]) for x in found}
        self.assertFalse(judge.same_bits(*(a for _, a in line.values())))
        task = found[0]["task"]
        self.assertEqual(judge.ranks("mac", task, line), {"mlx-swift": "best"})
        apart = {arm: (arm, dict(a, campaign=f"{arm} of another day")) for arm, (_, a) in line.items()}
        self.assertEqual(judge.ranks("mac", task, apart), {})

    def test_mac_week_follows_a_single_runtime(self):
        self.mac_pair(0)
        self.assertNotRegex(self.digest()[0], "is (ahead of|behind)")
        self.assertEqual(self.ranked(self.page()), ([], []))

    def test_two_mac_weeks_do_not_rank_unlike_files(self):
        self.mac_pair(0, day="16")
        self.mac_pair(1)
        self.assertNotRegex(self.digest()[0], "is (ahead of|behind)")
        self.mac_pair(2, day="24")
        lines = standings.build_lines(records.read(self.results.path))
        a, b, c = [next(x["current"]["a"] for x in lines if x["arm"] == r) for r in ("litert-lm", "mlx-swift", "llama.cpp")]
        self.assertFalse(judge.rankable_files(a, b))
        self.assertTrue(judge.rankable_files(a, c))

    def test_a_card_looks_for_an_older_set_at_every_context_length(self):
        """The list of orders hands the judge the older sets of a row whatever length they asked for. The card of the row does the same, or it denies an order of the list."""
        def at(size):
            return {"task": "long-context-1024-gen256", "contextTokens": size}
        both = [("litert-lm-gpu", "v0.21.0", 100, 1000, at(2048)), ("llama.cpp-gpu", "b13500", 80, 800, at(1280))]
        self.results.session("2026-12-20", both, run="0001")
        self.results.session("2026-12-23", [(*one[:4], at(4096)) for one in both], run="0002")
        lines = {(x["arm"], x["context"]): x for x in standings.build_lines(records.read(self.results.path))}
        for arm, older in (("llama.cpp-gpu", ["2026-12-20"]), ("litert-lm-gpu", [])):       # llama.cpp is as fast at every length, LiteRT-LM is not
            line = lines[arm, "4096"]
            with unittest.mock.patch.object(judge, "is_full_and_counted", return_value=True):       # what is asked here is the length alone
                found = standings._with_other_sets(line, line["current"])[1]["other_sets"]
            self.assertEqual([os.path.basename(c)[:10] for c in found], older, arm)

    def test_an_order_needs_files_of_equal_bits(self):
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800),
                                            ("executorch-vulkan", "v1.5.1", 200, 400)], run="0001")
        page = self.page()
        self.assertEqual(self.ranked(page), (["200"], ["100", "80.0"]))    # green is the highest number that is shown; the 200 of a file with a label only has its ※
        self.assertIn('<span class="note">※</span>', page)
        self.assertRegex(page, "LiteRT-LM and ExecuTorch have no certain order for decode( and prompt speed)?: [^<]*the files are not known to have the same bits[.;]")
        self.assertRegex(self.digest()[0], r"decode LiteRT-LM 100, ExecuTorch 200 and llama\.cpp 80\.0.*ExecuTorch not ranked: the files are not known to have the same bits")
        self.assertNotIn("higher number", self.digest()[0])     # the five lines say how runtimes stand: an order of own files says nothing there

    def test_explicit_setting_stays_on_its_trial_page(self):
        trial = {"settings": "onchip:1", "sha": "b" * 64}
        row = ("llama.cpp-gpu", "b13642", 20, 200, {"sha": "a" * 64})
        faster = ("llama.cpp-gpu", "b13642", 39, 390, trial)
        line = f"android llama.cpp {FILES['llama.cpp'][0]} {HEAD} backend=gpu"
        for case in ("comparison", "releases", "files", "commands", "failure"):
            with self.subTest(case=case):
                self.fresh()
                self.results.session("2026-12-24", [row], run="0001", phone=OWN)
                rows = [faster] if case in ("comparison", "failure") else [row, faster]
                if case == "releases":
                    rows.append(("llama.cpp-gpu", "b13683", 42, 400, trial))
                name = self.results.session("2026-12-28", rows, run="0002", phone=OWN, cells="list.cells" if case == "commands" else None)
                path = Path(self.results.path, "raw", name)
                if case == "comparison":
                    before = page_module.render(news.compute(records.read(self.results.path)))
                    (path / "compare.json").write_text("{}")
                if case == "commands":
                    (path / "list.cells").write_text(f"{line}\n{line} set=onchip:1\n")
                if case == "failure":
                    (path / "FAILURES.txt").write_text(f"FAIL llama.cpp-gpu {FILES['llama.cpp'][0]} {HEAD} rc=139\n")
                folder = records.read(self.results.path)
                if case == "failure":
                    self.assertIn(name, folder.sessions)
                page = page_module.render(news.compute(folder))
                if case == "comparison":
                    self.assertEqual("with onchip:1" in before, "with onchip:1" in page)
                if case == "commands":
                    self.assertEqual(len(folder.commands[name]), 2)
                    self.assertNotIn("a trial of a setting)", page)
                self.assertNotIn("49 % shorter", page)
                self.assertNotIn("with onchip:1", page)

    def test_an_onchip_trial_cannot_change_the_shown_rows_or_the_front_file(self):
        import front_files

        def shown():
            folder = records.read(self.results.path)
            data = news.compute(folder)
            front = [front_files.file_title(row["cells"]["llama.cpp"])
                     for rows in data["tables"].values() for row in rows if "llama.cpp" in row["cells"]]
            return front, list(front_files.waiting(data)), folder.rows

        public_file = FILES["llama.cpp"][1]
        self.results.session("2026-12-24", [("llama.cpp-gpu", "b13642", 80, 800),
                                            ("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0001", phone=OWN)
        front, waiting, rows = shown()
        self.assertEqual(front, [public_file])
        self.assertEqual(len(rows), 6)

        trial = {"settings": "onchip:1", "openclFaGmem": ["kernel_flash_attn_gmem"],
                 "source": (FILES["llama.cpp"][0], "Qwen3-0.6B-trial-Q4_0.gguf")}
        self.results.session("2026-12-25", [("llama.cpp-gpu", "b13642", 800, 8000, trial)], phone=OWN)
        self.assertEqual(shown(), (front, waiting, rows))

        raw = Path(self.results.path) / "raw"
        for every in (False, True):
            path, count = build_summary.build_device(raw_dirs=[raw], out_dir=Path(self.results.path) / "summary", every=every)
            self.assertEqual(count, len(rows))
            self.assertNotIn("Qwen3-0.6B-trial-Q4_0.gguf", Path(path).read_text())

    def test_two_attention_programs_in_one_folder(self):
        self.results.session("2026-12-23", [("llama.cpp-gpu", "b13642", 20, 200),
                                            ("llama.cpp-gpu", "b13642", 40, 400, {"openclFaGmem": ["kernel_flash_attn_gmem"]})],
                             phone=OWN, runs=4)
        line, = standings.build_lines(records.read(self.results.path))
        self.assertEqual(sorted(len(p["rows"]) for p in line["every"]), [4, 4])
        self.assertEqual({p["decode_tps"] for p in line["every"]}, {20, 40})

    def test_only_the_same_attention_program_can_stand_in(self):
        chip = {"openclFaGmem": ["kernel_flash_attn_gmem"]}
        self.results.session("2026-12-23", [("llama.cpp-gpu", "b13642", 20, 200),
                                            ("llama.cpp-gpu", "b13642", 40, 400, chip)], phone=OWN, runs=4)
        self.results.session("2026-12-28", [("llama.cpp-gpu", "b13642", 50, 500, chip)], phone=OWN, runs=4)
        line, = standings.build_lines(records.read(self.results.path))
        plain, old, front = sorted(line["every"], key=lambda p: p["decode_tps"])
        sets, _ = judge._stand_ins(front, [plain, old, front], "")
        self.assertEqual(sets[old["sitting"]]["decode_tps"], 40)
        _, out = judge._stand_ins(front, [plain, front], "")
        self.assertIn("another program", out[plain["sitting"]])

    def test_a_record_with_bad_conditions_does_not_stop_history(self):
        day = "2026-12-24"
        name = self.results.session(day, [("llama.cpp-gpu", "b13642", 80, 800)], runs=1, phone=OWN)
        path = Path(self.results.path, "raw", name, "app-path-android", "bad.json")
        bad = self.results.record("llama.cpp-gpu", "b13642", 80, 800, day + "T10:00:00Z")
        bad["conditions"] = "broken"
        path.write_text(json.dumps(bad))
        folder = records.read(self.results.path)
        self.assertEqual(len(folder.rows), 1)
        (unusable,) = folder.unusable
        self.assertEqual(Path(unusable[0]).name, path.name)
        self.assertIn("fields do not have the expected form", unusable[1])

    def test_a_short_check_run_does_not_replace_a_full_sitting(self):
        """The sitting behind a number is the bench's choice (render_leaderboard.latest_session): of the newest version the newest full
        one, on the same night and on a later one."""
        def side(engine, decode, **how):
            self.results.session(how.pop("day"), [("llama.cpp-gpu", engine, decode, 800)], run="0001", **how)
        self.results.session("2026-12-20", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)], run="0001")
        side("b13500", 150, day="2026-12-20", runs=2, tag="check", at="12:00")
        side("b13500", 160, day="2026-12-22", runs=2, tag="check")
        import records

        def now():
            (rows,) = news.compute(records.read(self.results.path), "LiteRT-LM")["tables"].values()
            line = rows[0]["cells"]["llama.cpp"]
            return line["current"]["engine"], round(line["current"]["decode_tps"]), [round(p["decode_tps"]) for p in line["points"]]
        self.assertEqual(now(), ("b13500", 80, [80, 160]))
        self.assertEqual(self.ranked(self.page().split('<section id="changed">')[0]), (["100"], ["80.0"]))
        side("b13600", 170, day="2026-12-22", runs=2, tag="new", at="15:00")     # a newer version comes first, whatever it has
        self.assertEqual(now(), ("b13600", 170, [80, 160, 170]))
        side("b13500", 90, day="2026-12-23", tag="again")     # and an older one measured again after it does not come back
        self.assertEqual(now()[:2], ("b13600", 170))

    def test_two_jobs_of_a_lab_have_no_order_on_the_cpu(self):
        """Each job may run on another phone of that model, and those differ. The job stands in the raw record alone, and the results
        folder lies outside this checkout: two jobs have no order, one has."""
        rows = [("litert-lm-cpu", "v0.21.0", 20, 100), ("llama.cpp", "b13500", 40, 400)]
        self.results.session("2026-12-23", [(*row, {"ddp": {"jobId": job}}) for row, job in zip(rows, ("one", "two"))], run="0001")
        page = self.page()
        self.assertEqual(self.ranked(page.split('<section id="changed">')[0]), (["40.0"], ["20.0"]))
        self.assertIn("ot known to have run on the same phone of the lab", page)
        self.assertIn("not ranked: not known to have run on the same phone of the lab", self.digest()[0])
        self.results.session("2026-12-24", [(*row, {"ddp": {"jobId": job}}) for row, job in zip(rows, ("one", "one"))], run="0002")
        self.assertEqual(self.ranked(self.page().split('<section id="changed">')[0]), (["40.0"], ["20.0"]))

    def test_the_makers_package_and_our_build_of_one_release_are_two_points(self):
        """2026-12-24: one list on the laptop runs both in turns. No point holds runs of both, and the line stands with the package, though our build ran last and is
        the faster one here."""
        import records
        self.results.session("2026-12-21", [("litert-lm-gpu", "v0.21.0", 50, 500, {"build": "-package"}), ("litert-lm-gpu", "v0.21.0", 100, 1000, {"build": "-ours"})], run="0001")
        folder = records.read(self.results.path)
        for r in folder.rows:
            r["platform"] = "windows"
            if r["engine_artifact"].endswith("-package"):
                r["harness_stamp"] += "+package"
        line, = news.compute(folder, "LiteRT-LM")["lines"]
        self.assertEqual(sorted((p["decode_tps"], p["n"], p["engine_artifact"]) for p in line["every"]),
                         [(50, 3, ["sha-v0.21.0-package"]), (100, 3, ["sha-v0.21.0-ours"])])
        self.assertEqual((line["current"]["decode_tps"], [run["decode_tps"] for run in line["current"]["runs"]]), (50, [49.5, 50.0, 50.5]))

    def test_windows_package_cache_modes_make_two_points(self):
        import records
        self.windows("2026-12-24", {"v0.21.0": [50] * 4})
        folder = records.read(self.results.path)
        for r in folder.rows:
            r.update(runtime="litert-lm-cpu", harness_stamp="cli+package")
        folder.rows += [dict(r, run_settings="CPU weight cache=loaded", timestamp=r["timestamp"].replace("T09:", "T10:"), decode_tps="100")
                        for r in folder.rows]
        line, = news.compute(folder, "LiteRT-LM")["lines"]
        self.assertEqual([(p["decode_tps"], p["n"]) for p in line["every"]], [(51, 3), (100, 3)])
        self.assertEqual([r["decode_tps"] for r in line["current"]["runs"]], [100.0] * 3)

    def test_one_windows_point_when_the_cache_was_kept_first(self):
        self.windows("2026-12-24", {"v0.21.0": [50] * 4})
        folder = records.read(self.results.path)
        for r in folder.rows:
            r.update(runtime="litert-lm-cpu", harness_stamp="cli+package+weight-cache-kept")
        kept = list(folder.rows)
        for suffix in ("", "-off"):
            off = [dict(r, campaign=r["campaign"] + suffix, harness_stamp="cli+package",
                        timestamp=r["timestamp"].replace("T09:", "T10:"), decode_tps="100") for r in kept]
            own = [dict(r, harness_stamp="cli", engine_artifact="local", timestamp=r["timestamp"].replace("T09:", "T11:"),
                        decode_tps="75") for r in kept]
            folder.rows[:] = kept + off + own
            line, = news.compute(folder, "LiteRT-LM")["lines"]
            self.assertEqual(len(line["every"]), 3)
            point, = line["points"]
            self.assertIs(point, line["current"])
            self.assertEqual((point["decode_tps"], point["n"], point["rows"]), (51, 3, kept))
            self.assertIn("weight cache", point["reply_note"])

    def test_two_builds_under_one_version_are_one_number(self):
        """The judge has to see both: with another set of runs on the other side they have no order."""
        self.results.session("2026-12-20", [("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0001")
        self.results.session("2026-12-21", [("llama.cpp-gpu", "b13500", 50, 500, {"build": build}) for build in "yz"], run="0001")
        self.assertIn("not ranked: the runs of one side are not all of one build", self.digest()[0])
        page = self.page()
        self.assertEqual((self.ranked(page), '<span class="note">※</span>' in page), ((["100"], ["50.0"]), True))

    def windows(self, day, versions):
        """One sitting of the short chat on a PC, three launches a version: versions = {version: the speeds of a launch's passes}. A
        launch of several passes names them, as run_windows_matrix.py does; its passes share the time of its start."""
        folder = os.path.join(self.results.path, "raw", f"{day}-windows-fixture")
        os.makedirs(folder)
        for v, (version, passes) in enumerate(versions.items()):
            with open(os.path.join(folder, f"litert-lm-gpu_{version}_short-chat.jsonl"), "w") as fh:
                for launch in range(3):
                    for n, speed in enumerate(passes, 1):
                        named = {"iterationIndex": n, "countedPass": len(passes)} if len(passes) > 1 else {}
                        record = self.results.record("litert-lm-gpu", version, speed + launch, 1000, f"{day}T09:{10 * launch + v:02d}:00Z", cold=n == 1, **named)
                        fh.write(json.dumps(dict(record, task="short-chat", device={"systemName": "Windows", "modelIdentifier": "Fixture PC"})) + "\n")

    def points(self):
        import records
        return {p["engine"]: p for line in news.compute(records.read(self.results.path), "LiteRT-LM")["lines"] for p in line["every"]}

    def test_a_launch_of_five_passes_is_one_run(self):
        """Its number is the middle of passes 2 to 4 (bench_common.launch_rows), and so is the run's: a pass alone has none."""
        self.windows("2026-12-23", {"v0.20.2": [40], "v0.21.0": [30, 50, 52, 54, 55]})
        old, new = (self.points()[v] for v in ("v0.20.2", "v0.21.0"))
        self.assertEqual([run["decode_tps"] for run in old["runs"]], [40, 41, 42])
        self.assertEqual((new["decode_tps"], [run["decode_tps"] for run in new["runs"]]), (53, [52, 53, 54]))
        self.assertEqual(news._side(new, "decode_tps"), {"median": 53, "low": 52, "high": 54, "n": 3})
        self.assertRegex(self.page(), r"3\s+runs counted of 15")
        self.digest()

    def test_a_number_without_its_single_runs_stops_nothing(self):
        import standings
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.20.0", 100, 1000), ("litert-lm-gpu", "v0.21.0", 150, 1500)], run="0001")
        self.assertEqual(self.digest()[1]["changed"], True)
        real = standings._runs
        with unittest.mock.patch.object(standings, "_runs", lambda rows, *more: [] if rows[0]["engine_version"] == "v0.21.0" else real(rows, *more)):
            self.assertEqual(news._side(self.points()["v0.21.0"], "decode_tps"), {"median": 150, "low": 150, "high": 150, "n": 0})
            self.assertNotIn("0 runs", self.page())
            self.assertEqual(self.digest()[1]["changed"], False)       # nothing is called on runs nobody knows

    phones = [{}, pixel, {**pixel, "device": "p9-35", "device_name": "Pixel 9", "device_identifier": "PIX9 (DDP p9-35)", "tag": "p9", "at": "15:00",
                          "phone": {"modelIdentifier": "PIX9", "ddp": {"deviceId": "p9-35"}}}]

    def test_cases_without_a_clear_difference_give_that_as_the_reason(self):
        """The numbers lie close together: that is what keeps them from an order, not the number of runs."""
        for phone in self.phones:
            self.results.session("2026-12-23", [self.ours, (*self.theirs[:2], 101, 1000)], run="0001", **phone)
        self.subject = ()
        self.assertIn("cannot be ranked in any of 3 cases (model and processor), most often for this reason: their numbers show no clear difference.",
                      self.digest()[0])

    def test_the_headline_counts_only_cases_with_matching_files(self):
        other = [(*self.ours, {"source": ("litert-community/gemma-4-E2B-it-litert-lm", "gemma-4-E2B-it.litertlm")}),
                 (*self.theirs, {"source": ("ggml-org/gemma-4-E2B-it-GGUF", "gemma-4-E2B-it-Q4_0.gguf")})]
        self.results.session("2026-12-23", [self.ours, self.theirs, *other], run="0001")
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001", **self.pixel)
        words = ("with a file of the same bits in 2 cases (model and processor): decode faster in 2; prompt speed not ranked in 2. "
                 "In 1 more case, only files with different bits ran.")
        self.assertIn(words, self.digest()[0])
        self.assertIn(words, self.page())

    def test_a_faster_runtime_that_is_not_ranked_is_named(self):
        """Counted cases stand for the files of the same bits only; a higher number of another file is told beside the count."""
        faster = ("executorch-vulkan", "v1.5.1", 200, 400)
        for phone in self.phones:
            self.results.session("2026-12-23", [self.ours, self.theirs, faster], run="0001", **phone)
        count = "in 3 cases (model and processor): decode faster in 3; prompt speed not ranked in 3."
        beside = " ExecuTorch's decode number is higher in 3 of them, but it is not ranked: the files are not known to have the same bits."
        self.assertIn(f"LiteRT-LM against the fastest other runtime with a file of the same bits {count}{beside}", self.digest()[0])
        self.subject = ()
        self.assertIn(f"the fastest runtime among files of the same bits in 3 cases (model and processor): decode LiteRT-LM 3; prompt speed not ranked in 3.{beside}",
                      self.digest()[0])
        # behind the one it is held against, and a lower number that is not ranked: nothing more to tell
        self.subject = ("--subject", "litert-lm")
        for phone in self.phones:
            self.results.session("2026-12-30", [("litert-lm-gpu", "v0.22.0", 100, 1000), (*self.theirs[:2], 150, 800), (*faster[:2], 90, 400)], run="0002", **phone)
        text = self.digest()[0]
        self.assertIn("decode slower in 3", text)
        self.assertNotIn("ExecuTorch", text)



    def test_the_mac_week_has_a_count_of_its_own_beside_the_phones(self):
        faster = ("executorch-vulkan", "v1.5.1", 200, 400)
        for phone in self.phones:
            self.results.session("2026-12-23", [self.ours, self.theirs, faster], run="0001", **phone)
        alone = {}
        for self.subject in ((), ("--subject", "litert-lm")):
            alone[self.subject], = re.findall(r"With [^:]*? in 3 cases .*?known to have the same bits\.", self.digest()[0])
        self.mac_pair(0, 1, 2, run="0001")
        for self.subject, who in (((), "the fastest runtime"), (("--subject", "litert-lm"), "LiteRT-LM against the fastest other runtime")):
            text = self.digest()[0]
            self.assertIn(alone[self.subject], text)
            self.assertIn(f" in the Mac's week (each runtime with its own file), {who} in 1 case (model and processor): decode ", text)

    third = ("onnxruntime-genai-gpu", "0.9.0", 50, 400)

    def test_nobody_is_called_the_fastest_beside_a_higher_number_in_no_order(self):
        """LiteRT-LM's prompt speed is in no order without the time of its first output token. llama.cpp is ahead of the third one then,
        and not the fastest: the count names nobody, and the text says why."""
        self.same_bits(FILES["onnxruntime"][:2])
        self.subject = ()
        timed, loop = (*self.ours, {"first_step": 1}), (*self.ours, {"first_step": 1, "protocolFlags": ["text-repetition-loop"]})
        case, lower = "Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: ", (*self.ours[:3], 700)
        for ours, words in (
                ([self.ours] * 3, "decode LiteRT-LM 3; prompt speed not ranked in 3. LiteRT-LM has the highest prompt speed number in 3 of them, "
                                  "but it is not ranked: its first output token was not timed."),
                ([self.ours, timed, timed], "decode LiteRT-LM 3; prompt speed LiteRT-LM 2, not ranked in 1. " + case + "prompt speed LiteRT-LM about 987 and llama.cpp "
                                            "800 tokens per second, LiteRT-LM not ranked: its first output token was not timed."),
                ([loop, timed, timed], "decode LiteRT-LM 2, not ranked in 1; prompt speed LiteRT-LM 2, not ranked in 1. " + case + "decode LiteRT-LM 100 and "
                                       "llama.cpp 80.0 tokens per second, LiteRT-LM not ranked: the reply repeats itself. " + case + "prompt speed LiteRT-LM "
                                       "999 and llama.cpp 800 tokens per second, LiteRT-LM not ranked: the reply repeats itself."),
                ([lower] * 3, "decode LiteRT-LM 3; prompt speed llama.cpp 3. ")):       # a lower one is in nobody's way
            self.fresh()
            for mine, phone in zip(ours, self.phones):
                self.results.session("2026-12-23", [mine, self.theirs, self.third], run="0001", **phone)
            text = self.digest()[0]
            self.assertIn(f"the fastest runtime among files of the same bits in 3 cases (model and processor): {words}", text)
            self.assertEqual(text.count("not ranked: "), words.count("not ranked: "))
            self.assertIn(words.strip(), html.unescape(self.page()))

    def test_a_number_that_may_be_as_high_as_the_best_one(self):
        """LiteRT-LM's own clock says 1,000, and nobody timed its first output token: it may be ahead of 995, and the tables print about 987. With 300 ms on
        record for that token it is 773 and in nobody's way."""
        self.same_bits(FILES["onnxruntime"][:2])
        self.subject = ()
        near, late, untimed = (*self.theirs[:2], 80, 995), (*self.ours, {"first_step": 300}), "LiteRT-LM not ranked: its first output token was not timed."
        loop = (*self.ours, {"first_step": 300, "protocolFlags": ["text-repetition-loop"]})
        for ours, theirs, said, never in (
                ([self.ours, late, late], near, "prompt speed llama.cpp 995 and LiteRT-LM about 987 tokens per second, " + untimed, "the highest prompt speed"),
                ([self.ours] * 3, near, "LiteRT-LM may have the highest prompt speed number in 3 of them, but it is not ranked: ", "LiteRT-LM has the highest prompt"),
                ([loop] * 3, self.theirs, "prompt speed llama.cpp 3.", "the highest prompt speed|prompt speed LiteRT-LM")):
            self.fresh()
            for mine, phone in zip(ours, self.phones):
                self.results.session("2026-12-23", [mine, theirs, self.third], run="0001", **phone)
            text = self.digest()[0]
            self.assertIn(said, text)
            self.assertNotRegex(text, never)

    def test_the_legend_of_the_charts_calls_nobody_the_fastest(self):
        rows = []
        own = unittest.mock.patch.object(judge, "own_length", lambda *_: 0)      # the made-up files take the context length that is asked
        own.start()
        self.addCleanup(own.stop)
        for model in ("One-1B", "Two-2B"):
            self.same_bits((f"litert-community/{model}", f"{model}_int4.litertlm"), (f"ggml-org/{model}-GGUF", f"{model}-Q4_0.gguf"))
            rows += [(*row, {"model": model}) for row in (self.ours, self.theirs, self.third)]
        for run, day in enumerate(("2026-12-16", "2026-12-23")):
            self.results.session(day, rows, run=f"000{run}")
        self.subject = ()
        page = self.page()
        # they show the highest number, which need not be of the fastest runtime
        self.assertIn("Each chart shows the runtime with the highest decode number among those with two days that can be compared and one other runtime: ", page)

    def test_an_order_without_a_fastest_one_is_not_denied(self):
        """Two are as fast as each other and the third is behind both: "the runtimes cannot be ranked" would be wrong."""
        self.same_bits(FILES["onnxruntime"][:2])
        for phone in self.phones:
            self.results.session("2026-12-23", [self.ours, (*self.theirs[:2], 101, 1000), self.third], run="0001", **phone)
        why = "in any of 3 cases (model and processor), most often for this reason: "
        self.subject = ()
        text = self.digest()[0]
        self.assertIn(f"With 1,024 tokens in, 256 tokens out, no runtime can be called the fastest {why}", text)
        self.assertIn(" LiteRT-LM may have the highest prompt speed number in 3 of them, but it is not ranked: its first output token was not timed.", text)
        self.fresh()
        for phone in self.phones:       # LiteRT-LM is in no order, the two others are
            self.results.session("2026-12-23", [(*self.ours, {"protocolFlags": ["text-repetition-loop"]}), self.theirs, self.third], run="0001", **phone)
        self.subject = ("--subject", "litert-lm")
        self.assertIn(f"With 1,024 tokens in, 256 tokens out, LiteRT-LM cannot be ranked against the fastest other runtime {why}", self.digest()[0])

    def test_a_first_run_says_who_is_ahead(self):
        """Two numbers without a word leave it to the reader who is ahead, and the judge has said it."""
        step, case = {"first_step": 1}, "Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: "
        # without a subject the one that is ahead comes first
        from_no_side = {(60, 600): "llama.cpp is ahead of LiteRT-LM in decode (80.0 to 60.0 tokens per second) and prompt speed (800 to 600)",
                        (78, 1000): "LiteRT-LM is ahead of llama.cpp in prompt speed (999 to 800 tokens per second); decode llama.cpp 80.0 and LiteRT-LM 78.0 (no clear difference)",
                        (78, 600): "llama.cpp is ahead of LiteRT-LM in prompt speed (800 to 600 tokens per second); decode llama.cpp 80.0 and LiteRT-LM 78.0 (no clear difference)"}
        for ours, words in (
                ((100, 1000, step), "LiteRT-LM is ahead of llama.cpp in decode (100 to 80.0 tokens per second) and prompt speed (999 to 800)"),
                ((60, 600, step), "LiteRT-LM is behind llama.cpp in decode (60.0 to 80.0 tokens per second) and prompt speed (600 to 800)"),
                ((100, 600, step), "LiteRT-LM is ahead of llama.cpp in decode (100 to 80.0 tokens per second) and behind in prompt speed (600 to 800)"),
                ((78, 1000, step), "LiteRT-LM is ahead of llama.cpp in prompt speed (999 to 800 tokens per second); "
                                   "decode LiteRT-LM 78.0 and llama.cpp 80.0 (no clear difference)"),
                ((78, 600, step), "LiteRT-LM is behind llama.cpp in prompt speed (600 to 800 tokens per second); "
                                  "decode LiteRT-LM 78.0 and llama.cpp 80.0 (no clear difference)"),
                ((100, 1000, {}), "LiteRT-LM is ahead of llama.cpp in decode (100 to 80.0 tokens per second); "
                                  "prompt speed LiteRT-LM about 987 and llama.cpp 800 (not ranked: LiteRT-LM's first output token was not timed)"),
                # LiteRT-LM's own clock says 840, and it stops before the first output token
                ((100, 840, {"first_step": 300}), "LiteRT-LM is ahead of llama.cpp in decode (100 to 80.0 tokens per second) and behind in prompt speed (674 to 800)")):
            for self.subject in ((), ("--subject", "litert-lm")):
                self.fresh()
                self.results.session("2026-12-23", [(*self.ours[:2], *ours), self.theirs], run="0001")
                said = words if self.subject else from_no_side.get(ours[:2], words)
                self.assertIn(f"With 1,024 tokens in, 256 tokens out: {case}{said}. There is no older version", self.digest()[0])
                self.assertIn(f"<li>With 1,024 tokens in, 256 tokens out: {case}{said}.</li>", html.unescape(self.page()))
        # two cases: a list on the page, with the same words
        self.fresh()
        self.results.session("2026-12-23", [(*self.ours, step), self.theirs, ("litert-lm-cpu", "v0.21.0", 20, 100), ("llama.cpp", "b13500", 40, 400)], run="0001")
        text, page = self.digest()[0], html.unescape(self.page())
        said = f"{case}LiteRT-LM is ahead of llama.cpp in decode (100 to 80.0 tokens per second) and prompt speed (999 to 800)."
        self.assertIn(said, text)
        self.assertIn(f"<li>{said}</li>", page)

    def marks(self, metric="decode_tps", runtimes=None, where="GPU"):
        """({runtime: g(reen), r(ed), x for grey, - for no colour}, the judge's answer, the row) of the only row on one processor."""
        tables = news.compute(records.read(self.results.path), "LiteRT-LM")["tables"]
        ((row,),) = [rows for (_, _, processor, _), rows in tables.items() if processor == where]
        found = standings.marks(row, metric, runtimes)
        return {rt: {"best": "g", "worst": "r", "grey": "x", None: "-"}[found.marks.get(rt)] for rt in row["cells"]}, found, row

    def tried(self, *trials, base="litert-lm-cpu", other=("llama.cpp", "b13500", 88.2, 900), front=(), flag="--num_cpu_threads="):
        """A set of runs with a program at 4 threads, another program, and trials of the first one = (threads, reply speed, prompt speed)."""
        self.fresh()
        self.subject = ()
        ran = lambda n: {"engineCommand": f"./{base} {flag}{n}"}  # noqa: E731
        self.results.session("2026-12-23", [(base, "v0.21.0" if base.startswith("litert") else "b13500", 29.4, 175.4, ran(4)), other, *(
            (f"{base}-threads{n}", "v0.21.0" if base.startswith("litert") else "b13500", decode, prompt, ran(n)) for n, decode, prompt in trials)], run="0001")
        if front:
            self.results.session("2026-12-24", list(front), run="0002")
        return news.compute(records.read(self.results.path))

    def test_a_trial_of_a_setting_is_no_column(self):
        """The reply of a trial leaves the green in the main row. Its fold has both speeds, the time of the whole task and its day."""
        for base, other, name, flag in (("litert-lm-cpu", ("llama.cpp", "b13500", 88.2, 900), "LiteRT-LM", "--num_cpu_threads="), ("llama.cpp", ("litert-lm-cpu", "v0.21.0", 88.2, 900), "llama.cpp", "-t "),
                                        ("litert-lm-gpu", ("llama.cpp-gpu", "b13500", 88.2, 900), "LiteRT-LM", "--num_cpu_threads=")):
            with self.subTest(base):
                data = self.tried((16, 22.3, 332.3), (8, 30.2, 257.9), base=base, other=other, flag=flag)
                (row,), = data["tables"].values()
                self.assertEqual(set(row["cells"]), {"LiteRT-LM", "llama.cpp"})
                self.assertEqual(standings.marks(row, "decode_tps").marks, {({"LiteRT-LM", "llama.cpp"} - {name}).pop(): "best"})
                self.assertFalse(row["fold"])
                page = page_module.render(data)
                self.assertNotIn("-threads8)", page)
                self.assertIn("LiteRT-LM and llama.cpp are programs that run a language model on the device itself.", page)
                self.assertFalse([x for x in re.findall(r"<table.*?</table>", page, re.S) if 'class="log"' not in x and re.search(r">(22\.3|30\.2|332|258)\b", x)])
                line, = {x for x in re.findall(r"<li>.*?</li>", page) if "with 8 threads" in x}
                self.assertRegex(re.sub("<[^>]*>", "", line), rf"{re.escape(name)} \S+ with 8 threads, prompt speed 258 tok/s, decode 30\.2 tok/s, the whole task 12\.45 s, 23 Dec.*\. "
                                                              r"14 % shorter than the same program with 4 threads\.$")
                self.assertIn("a trial of a setting", page)

    def test_a_trial_says_from_five_percent_on_that_it_took_less_time(self):
        import front_files
        for prompt, said in ((194.8, False), (200.9, True)):      # 4.0 % and 5.1 % less than 1,024 / 175.4 + 256 / 29.4 seconds
            data = self.tried((8, 29.4, prompt))
            page = page_module.render(data)
            self.assertEqual("5 % shorter than the same program with 4 threads." in page, said)
            self.assertEqual("shorter than the same program" in page, said)
            self.assertEqual(front_files.trials(data), f"Trials of a setting in folds: 1, of them at least 5 % shorter than the same program with its present setting: {int(said)}.")
        # Another build in the front row is no measure for the trial. Only the same program is.
        data = self.tried((8, 30.2, 257.9), front=[("litert-lm-cpu", "v0.21.0", 63.2, 223, {"build": "of the package"})])
        trial, = next(iter(data["tables"].values()))[0]["trials"]
        self.assertAlmostEqual(trial["shorter"], 0.144, 3)

    def test_a_trial_alone_leaves_an_empty_cell_that_names_the_fold(self):
        self.results.session("2026-12-23", [("litert-lm-cpu-threads8", "v0.21.0", 30, 250), ("llama.cpp", "b13500", 88.2, 900)], run="0001")
        self.subject = ()
        data = news.compute(records.read(self.results.path))
        (row,), = data["tables"].values()
        self.assertIsNone(row["cells"]["LiteRT-LM"]["current"]["decode_tps"])
        self.assertIsNone(row["trials"][0]["shorter"])
        page = page_module.render(data)
        self.assertIn("See Trials of a setting.", page)
        self.assertIn("Trials of a setting (1)", page)
        self.assertNotIn("shorter than", page)

    def test_every_word_of_an_arm_is_a_column_or_a_setting(self):
        """A new word gets its place in names.py before it can make a column by itself. The settings go by their names in the table of settings."""
        with open(os.path.join(names.ROOT, "methodology", "engine-settings.tsv"), encoding="utf-8") as fh:
            known = {r["setting"] for r in csv.DictReader(fh, delimiter="\t")}
        self.assertLessEqual(set(names.SETTING_WORDS.values()), known)
        with open(os.path.join(names.ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            arms = {standings.plain_arm(r["runtime"]) for r in csv.DictReader(fh)}
        for arm in arms:
            base = next((b for b, _ in names.RUNTIMES if names.setting_of(arm)[1].startswith(b)), "")
            words = names.setting_of(arm)[1][len(base) + 1:].split("-")
            self.assertTrue(base or arm == "litert-cpu", arm)
            self.assertFalse(base and set(words) - {""} - names.PROCESSORS.keys() - names.EXTRA_WORDS.keys(), arm)

    def test_the_default_cpu_library_is_shown_once_even_if_a_colour_changes(self):
        for library in ("xnnpack", "ynnpack"):
            self.fresh()
            self.results.session("2026-12-23", [
                ("litert-lm-cpu", "v0.21.0", 40, 400, {"cpuLibrary": library + " 13/15"}),
                ("litert-lm-cpu-" + library, "v0.21.0", 50, 500),
                ("llama.cpp", "b13500", 60, 600)], run="0001")
            row = self.marks(where="CPU")[2]
            rt = f"LiteRT-LM ({library.upper()})"
            self.subject = ()
            first = self.page().split('<table class="lead">', 1)[1].split('</table>', 1)[0]
            self.assertNotIn(">50.0<", first)
            self.assertIn(">40.0<", first)
            def shown():
                return page_module.without_repeat(row, list(row["cells"]))["cells"]
            self.assertNotIn(rt, shown())
            self.assertIn(rt, row["cells"])  # the entry keeps every form
            point = row["cells"]["LiteRT-LM"]["current"]
            point["cpu_library"] = "not recorded"
            self.assertIn(rt, shown())
            point["cpu_library"] = library
            point["decode_tps"] = None
            self.assertIn(rt, shown())
            point["decode_tps"] = 40
            del row["cells"]["llama.cpp"]
            self.assertNotIn(rt, shown())
            self.assertFalse(standings.marks(dict(row, cells=shown()), "decode_tps").marks)
            point["a"] = dict(point["a"], model_file="another-file.litertlm")
            self.assertIn(rt, shown())      # the default library with another file: both numbers stay visible
            found = standings.marks(dict(row, cells=shown()), "decode_tps")
            self.assertEqual(found.marks, {})
            self.assertIn(f"the colours read {rt}", str(found.notes["LiteRT-LM"]))

    def test_folded_cpu_library_keeps_its_number_and_mark(self):
        self.subject = ()
        self.results.session("2026-12-23", [
            ("litert-lm-cpu", "v0.21.0", 40, 400, {"cpuLibrary": "xnnpack"}),
            ("litert-lm-cpu-xnnpack", "v0.21.0", 80, 800, {"protocolFlags": ["text-repetition-loop"]})], run="0001")
        page = self.page()
        opened, _, folded = page.partition('<details class="other-forms">')
        self.assertTrue(folded)
        self.assertNotIn(">80.0<", opened)
        self.assertNotIn("another form measured faster", opened)
        self.assertNotIn("worst", opened.split("<main>")[1])
        self.assertRegex(folded.split("</details>")[0], r'<td><a [^>]+>80.0</a><span class="note">※</span>')
        self.assertIn("the colours read LiteRT-LM (XNNPACK)", folded)
        data = news.compute(records.read(self.results.path), None)
        rows = next(iter(data["tables"].values()))
        rows[0]["id"] = "one"
        with unittest.mock.patch.object(page_module, "END", page_module.End()):
            dated = page_module.number_tables(data, rows, dated=True, unfolded=True)
        self.assertIn(">80.0<", dated)
        self.assertNotIn("other-forms", dated)


    def test_cpu_library_in_the_heading_or_one_note(self):
        self.subject = ()
        def pair(model, library):
            return [("litert-lm-cpu", "v0.21.0", 40, 400, {"model": model, "cpuLibrary": library}),
                    ("llama.cpp", "b13500", 60, 600, {"model": model})]
        self.results.session("2026-12-23", pair("One-1B", "ynnpack 12/14"), run="0001")
        self.assertIn("<small>v0.21.0, default: YNNPACK</small>", self.page())
        self.results.session("2026-12-23", pair("Two-2B", "xnnpack") + pair("Three-3B", "not recorded")
                             + pair("Four-4B", "both 12/14 2/2"), run="0001", tag="more")
        first = self.page().split('<div class="wide-only">', 2)[1]
        self.assertNotIn("default:", first.split("</thead>")[0])
        self.assertIn("LiteRT-LM</span><small>v0.21.0</small>", first)
        self.assertRegex(html.unescape(first), r"CPU library of LiteRT-LM's default: YNNPACK for One.1B; XNNPACK for Two.2B; both for Four.4B; not recorded for Three.3B\.")

    def test_first_and_later_passes_name_the_smaller_group(self):
        self.results.session("2026-12-23", [self.ours, self.theirs, self.third], run="0001")
        row = self.marks()[2]
        row["id"] = "one"
        names = list(row["cells"])
        for states, want, words in (((1, 0), [0], "timed in the first pass"), ((1, 1, 0), [2], "timed after a full pass"),
                                    ((0, 0, 0), [], ""), ((1, 1, 1), [], "")):
            for rt, first in zip(names, states):
                state = judge.FIRST_PASS if first else judge.FULL_PASS
                row["cells"][rt]["current"]["a"].update(warm_state=state, cold_state=state)
            shown = names[:len(states)]
            data = {"folder": records.read(self.results.path)}
            with unittest.mock.patch.object(page_module, "END", page_module.End()):
                colours = page_module.Colours(data, [row], shown, standings.SPEEDS)
                for i, rt in enumerate(shown):
                    mark = colours.number(row, rt, "decode_tps")[1]
                    if i in want:
                        self.assertEqual(mark, page_module.MARK)
                if want:
                    self.assertIn(f"※ {words}: Qwen3-0.6B ({names[want[0]]})", colours.html())
                else:
                    self.assertNotRegex(colours.html(), "timed in the first pass|timed after a full pass")
                self.assertEqual(page_module.pass_notes(row, shown, "decode_tps"), {names[i]: words for i in want})

    def test_the_mlx_setting_stays_in_the_long_reason_only(self):
        setting = "MLX_SDPA_D512_MIN_KL=1000000"
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        with unittest.mock.patch.object(page_module, "low_words", return_value=setting):
            page = self.page()
        note = page.split('<ul class="under">', 1)[1].split("</ul>")[0]
        self.assertIn("※ MLX with one non-default setting", note)
        self.assertNotIn(setting, note)
        self.assertIn(setting, page[page.rindex('<ul class="under">'):].split("</ul>", 1)[1])

    def test_unnumbered_build_needs_a_numbered_peer(self):
        self.results.session("2026-12-23", [self.ours, self.theirs, self.third], run="0001")
        row = self.marks()[2]
        cells = row["cells"]
        rt = "llama.cpp (test)"
        cells[rt] = dict(cells["llama.cpp"], current=dict(cells["llama.cpp"]["current"], engine="main-5dcf06020"))
        def visible(*rows):
            return page_module.displayed(rows, list(cells))
        self.assertNotIn(rt, visible(row)[1])
        alone = dict(row, cells={rt: cells[rt]})
        shown, columns = visible(row, alone)
        self.assertIn(rt, columns)
        self.assertNotIn(rt, shown[0]["cells"])
        self.assertIn(rt, shown[1]["cells"])
        tie = dict(row, cells={k: cells[k] for k in (rt, "llama.cpp")})
        short = visible(tie)[0][0]
        self.assertNotIn(rt, short["cells"])
        self.assertFalse(standings.marks(short, "decode_tps").marks)
        self.assertIn(rt, row["cells"])

    def test_a_folded_unnumbered_build_gives_no_order(self):
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        row = self.marks()[2]
        row["id"] = "one"
        rt = "llama.cpp (test)"
        other = row["cells"]["llama.cpp"]
        point = dict(other["current"], engine="main-5dcf06020")
        point["a"] = dict(point["a"], engine=point["engine"], warm=160, cold=160)
        point["decode_tps"] = 160
        row["cells"][rt] = dict(other, current=point)
        rows, names = page_module.displayed([row], list(row["cells"]))
        self.assertNotIn(rt, names)
        self.assertIn(rt, row["cells"])
        with unittest.mock.patch.object(page_module, "END", page_module.End()):
            colours = page_module.Colours({"folder": records.read(self.results.path)}, rows, names, standings.SPEEDS)
            self.assertEqual(colours.number(rows[0], "llama.cpp", "decode_tps")[1], "")
            self.assertNotIn("another form measured faster", colours.html())

    def test_one_row_names_the_side_with_the_missing_clock(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 40, 400, {"cpuMaxFreqMHz": {}}),
                                           ("llama.cpp", "b13500", 60, 600)], run="0001")
        note = self.page().split('<ul class="under">', 1)[1].split("</ul>")[0]
        self.assertNotIn("this table", note)
        self.assertIn("※ CPU clock at the start not recorded: Qwen3-0.6B (LiteRT-LM)</li>", note)

    def test_a_row_has_the_colours_of_the_one_painting_function(self):
        """Numbers within the width of the fastest one are green, up to 20 % in decode on this phone's GPU."""
        three = "LiteRT-LM", "llama.cpp", "ONNX Runtime"
        for speeds, letters, counted in (((100, 99, 98), "ggg", "level with the fastest in 1 row"), ((100, 70, 50), "g--", "the fastest in 1 row"),
                                         ((100, 95, 50), "gg-", "level with the fastest in 1 row"), ((50, 100, 99), "-gg", "behind in 1 row"), ((100,), "-", None)):
            self.fresh()
            self.results.session("2026-12-23", [(*one[:2], speed, 1000) for one, speed in zip((self.ours, self.theirs, self.third), speeds)], run="0001")
            said, found, row = self.marks()
            self.assertEqual("".join(said[rt] for rt in three[:len(speeds)]), letters, speeds)
            # what the page counts is what it paints
            text = digest.painted([row], "LiteRT-LM")
            self.assertEqual(re.findall(r"In decode, LiteRT-LM is (.*?)(?:; it carries ※)?\.", text), [counted] if counted else [], text)
            self.assertEqual("; it carries ※" in text.split(". In ")[0], bool(found.note or found.wide or found.notes))
            self.assertEqual(standings.marks(row, "mem_peak_mb")[:3], ({}, {}, {}))
        # a table of two columns has the colours of two
        self.fresh()
        self.results.session("2026-12-23", [self.ours, (*self.theirs[:2], 70, 1000), self.third], run="0001")
        self.assertEqual([self.marks(runtimes=some)[0] for some in (None, three[:2], three[1:])],
                         [dict(zip(three, letters)) for letters in ("g--", "g--", "-g-")])

    def test_the_count_of_the_colours_of_several_rows(self):
        rows = []
        for model, (mine, its) in {"One-1B": (100, 50), "Two-2B": (100, 99), "Three-3B": (50, 100), "Four-4B": (40, 80)}.items():
            rows += [(*self.ours[:2], mine, 1000, {"model": model}), (*self.theirs[:2], its, 1000, {"model": model})]
        self.results.session("2026-12-23", rows, run="0001")
        (rows,) = news.compute(records.read(self.results.path), "LiteRT-LM")["tables"].values()
        noted = r"(; (all|\d) of (them|these 4 rows) carr(y|ies) ※)?\. "
        self.assertRegex(digest.painted(rows, "LiteRT-LM"), r"^In decode, LiteRT-LM is the fastest in 1 row, level with the fastest in 1 and behind in 2" + noted + "In prompt speed, "
                         "LiteRT-LM is behind in 4 rows")
        self.assertRegex(digest.painted(rows, None), "^In decode, the fastest is llama.cpp in 2 rows and LiteRT-LM in 1; several are level in 1" + noted
                         + "In prompt speed, the fastest is llama.cpp in 4 rows")
        self.assertEqual(digest.painted([], "LiteRT-LM"), "")
        # a row counts as marked for each of the three kinds of marks
        one = standings.marks(rows[0], "decode_tps")._replace(note=None, wide=None, notes={})
        for more, said in (({}, ""), ({"note": ("a", "b")}, "; it carries ※"), ({"wide": ("a", "b")}, "; it carries ※"), ({"notes": {"llama.cpp": [("a", "b")]}}, "; it carries ※")):
            with unittest.mock.patch.object(standings, "marks", lambda *_: one._replace(**more)):
                self.assertRegex(digest.painted(rows[:1], None), f"^In decode, the fastest is [^;]* in 1 row{said}\\. In prompt")

    def test_an_older_version_and_a_build_between_two_versions_keep_their_colour(self):
        """With a note. Older: the phone has a number of a newer version, here on its CPU. An own build keeps its colour too."""
        self.results.session("2026-12-16", [self.ours, self.theirs], run="0001")
        self.results.session("2026-12-23", [self.ours, ("llama.cpp", "b13600", 40, 400), ("litert-lm-gpu", "own-head-12345678", 300, 3000),
                                            ("executorch-vulkan", "1.5.1-10-gbd3c539", 200, 2000)], run="0002")
        said, found, row = self.marks()
        self.assertEqual(said, {"LiteRT-LM": "-", "llama.cpp": "-", "LiteRT-LM (own build head)": "g", "ExecuTorch": "-"})
        self.assertEqual([found.notes[rt][0] for rt in ("llama.cpp", "ExecuTorch")], [("older version b13500",) * 2, (judge.NO_RELEASE,) * 2])
        self.assertEqual((found.why, "LiteRT-LM" in found.notes), ({}, False))
        self.assertEqual(found.pairs["LiteRT-LM", "ExecuTorch"], "numbers")
        self.assertNotIn("ExecuTorch", digest.painted([row], None))
        self.assertNotIn("own build", digest.painted([row], None))
        page = self.page()
        self.assertIn("200*", page)
        self.assertIn(judge.BUILD_NOTE, page)
        self.assertNotIn('200*<span class="sr"> among the fastest', page)
        for engine, fetched in (("v0.21.0", True), ("ca661dc6885f8603e911746838b60d312439a368", True), ("b11469-snapdragon", True), ("0.22.0.dev20261222", False), ("onnxruntime-genai 0.17.1 + onnxruntime 1.30.0", True), ("", False),
                                ("1.0.0-10-gbd3c539", False), ("main-5dcf06020", False), ("main@1dadd00c (LiteRT-LM main 2026-09-17)", False), ("f" * 40, False),
                                ("0.2.0+static-inputs-patch", False), ("own-head-12345678", False)):
            self.assertEqual(judge.by_number(engine), fetched, engine)

    def test_runs_in_two_folders_keep_their_paths(self):
        runs = [{"record": f"raw/day/{folder}/run.json", "gpu": None, **dict.fromkeys(page_module.S.METRICS, 1)}
                for folder in ("device-jsonl-flagged", "device-jsonl")]
        shown = page_module.runs_table({"runs": runs, "gpu_mem": None, "ttft_ms": 1, "a": {"engine": "v0.21.0"}})
        self.assertIn("Record in <code>raw/day</code>", shown)
        for run in runs:
            self.assertIn(run["record"].removeprefix("raw/day/"), shown)

    def test_a_table_prints_the_number_that_its_colour_goes_by(self):
        """LiteRT-LM's own clock stops one step before the first output token. With that step on record the number is lower than the engine's own. Else it is an
        estimate, with the usual first step of such a pass or the longest that this one can have been, and the engine's own number is the most that it may be."""
        rounded = lambda ends: ends and tuple(end and round(end) for end in ends)  # noqa: E731
        for step, longest, value, span, time in ((300, None, 773, None, None), (None, None, 987, (None, 1000), (1024, None)), (None, 100, 911, (911, 1000), (1024, 1124))):
            self.fresh()
            self.results.session("2026-12-23", [(*self.ours, {"first_step": step}), (*self.theirs[:2], 80, 1295)], run="0001")
            with unittest.mock.patch.object(judge.prompt_clock, "own_bound", lambda r: longest if r["runtime"].startswith("litert") else None):
                said, found, row = self.marks("prefill_tps")
                (got, ends), (_, times) = (standings.printed(row["cells"]["LiteRT-LM"]["current"], metric) for metric in ("prefill_tps", "ttft_ms"))
                text = self.digest()[0]
            self.assertEqual((round(got), rounded(ends), rounded(times)), (value, span, time))
            # 1,295 is within 30 % of the engine's own 1,000, and not of the number up to the first output token
            self.assertEqual(said, {"LiteRT-LM": "-", "llama.cpp": "g"})
            words = [few for few, _ in found.notes.get("LiteRT-LM", [])]
            if span:
                self.assertIn(judge.OTHER_RUNS if span[0] is None else judge.UNTIMED, words)
                self.assertFalse(any(page_module.S.GREEN_NOTE.search(note) for note in words), words)
            else:
                self.assertFalse(words)
            self.assertRegex(text, rf"prompt speed (\(|LiteRT-LM ){'about ' * bool(span)}{value} (to|and llama.cpp) 1,295")
            page = html.unescape(self.page())
            tables = [t for t in page.split('<table class="log">')[1:] if t.startswith("<thead><tr><th>Run</th>")]
            told = ["The prompt speeds here are the engine's own." in t.split("</table>")[1][:400] for t in tables]
            self.assertEqual(sorted(told), [False, True])      # the runs stand there with the engine's own 1,000, and the page says so

    def test_a_first_token_is_the_one_of_the_summary(self):
        """LiteRT-LM's own time to the first token is the prompt and an average step. Where a clock read the first step, the page prints the prompt and that step, and a reply speed
        without it: every such column of a run is the one that results/summary/device-runs.csv has."""
        import csv
        import records
        raw, prompt = os.path.join(self.results.path, "raw"), 1024        # ms: 1,024 tokens at 1,000 a second
        self.results.session("2026-12-23", [(*self.ours, {"first_step": 300}), self.theirs], run="0001")
        said, found, row = self.marks("ttft_ms")
        self.assertEqual(standings.printed(row["cells"]["LiteRT-LM"]["current"], "ttft_ms"), (prompt + 300, None))
        with tempfile.TemporaryDirectory() as out:
            with open(records.build_summary.build_device(raw_dirs=[raw], out_dir=out)[0], encoding="utf-8", newline="") as fh:
                summary = {r["source"].split("/")[-1]: r for r in csv.DictReader(fh)}
        rows, columns = records.read(self.results.path).rows, [k for k in records.build_summary.DEVICE_FIELDS if k.startswith(("ttft_", "reply_"))]
        self.assertEqual((len(rows), len(columns) > 5), (len(summary), True))
        for r in rows:
            there = summary[r["source"].split("/")[-1]]
            self.assertEqual({k: r[k] for k in columns}, {k: there[k] for k in columns}, r["runtime"])

    def test_a_table_says_where_its_prompt_speeds_end(self):
        """In the text tasks on the Mac and the iPhones the first text of every runtime was timed the same way: those speeds have no range, and one sentence says it."""
        import page
        one, usual = judge.prompt_clock.ONE_CLOCK, judge.prompt_clock.USUAL
        def row(**how):  # noqa: E301
            return {"cells": {rt.replace("_", " "): {"current": {"a": {"prefill": 1000, "prefill_printed": 800, "first_step": x}}} for rt, x in how.items()}}
        self.assertEqual(standings.printed({"platform": "mac", "task": "short-chat", "status": "measured", "prefill_tps": 1000, "a": row(MLX=one)["cells"]["MLX"]["current"]["a"]}, "prefill_tps"), (800, None))
        every = "Prompt speed: up to the first text, timed the same way for every runtime."
        for rows, said in (([row(MLX=one, Core_AI=one)], every), ([row(MLX=""), row(MLX="")], ""), ([row(MLX=one, LiteRT_LM=one), row(MLX=one, LiteRT_LM=usual)], every), ([row(MLX=one, Core_AI="")] * 2, "Prompt speed: up to the first text, timed the same way for MLX; "
                            "for Core AI up to the first token, by its own clock."), ([row(MLX=one), row(MLX="")], "")):
            self.assertEqual(page.one_clock_words(rows), said)

    def test_a_memory_that_is_known_to_be_wrong_is_grey(self):
        """Only on a Mac's GPU was it measured what building the weight cache adds. Any other memory of that kind has a note."""
        for word in (judge.CACHE_BUILT, judge.NEW_ENGINE_MEMORY, ""):
            with unittest.mock.patch.object(judge, "memory_apart", lambda r: word if r["runtime"].startswith("litert") else ""):
                self.fresh()
                self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
                _, phone, row = self.marks("mem_peak_mb")
                mac = standings.marks({**row, "platform": "mac"}, "mem_peak_mb")
            few = {judge.CACHE_BUILT: "built its weight cache too", judge.NEW_ENGINE_MEMORY: "a new engine for each run"}.get(word)
            noted = {"LiteRT-LM": [(few, judge.MEM_APART[word])]} if word else {}
            self.assertEqual((phone.marks, phone.notes), ({}, noted))
            grey = {"LiteRT-LM": "too high, the launch built its weight cache"} if word == judge.CACHE_BUILT else {}
            self.assertEqual((mac.marks, mac.why, mac.notes), (dict.fromkeys(grey, "grey"), grey, {} if grey else noted))

    def test_three_runtimes_and_who_is_ahead_of_whom(self):
        self.same_bits(FILES["onnxruntime"][:2])
        step, unknown = {"first_step": 1}, ("executorch-vulkan", "v1.5.1", 200, 400)
        for rows, words in (
                ([(*self.ours, step), self.theirs, self.third], "LiteRT-LM is ahead of llama.cpp and ONNX Runtime in decode (100 to 80.0 and 50.0 tokens per second) "
                                                                "and prompt speed (999 to 800 and 400)."),
                ([(*self.ours[:2], 60, 600, step), self.theirs, self.third], "decode LiteRT-LM 60.0, llama.cpp 80.0 and ONNX Runtime 50.0 tokens per second, prompt speed 600, "
                                                                             "800 and 400; LiteRT-LM is ahead of ONNX Runtime and behind llama.cpp."),
                ([(*self.ours, step), self.theirs, unknown], "decode LiteRT-LM 100, ExecuTorch 200 and llama.cpp 80.0 tokens per second, prompt speed 999, 400 and 800; "
                                                             "LiteRT-LM is ahead of llama.cpp; ExecuTorch not ranked: the files are not known to have the same bits."),
                # the one it is about is in no order, the two others are
                ([(*self.ours, {"first_step": 1, "protocolFlags": ["text-repetition-loop"]}), self.theirs, self.third],
                 "decode LiteRT-LM 100, llama.cpp 80.0 and ONNX Runtime 50.0 tokens per second, prompt speed 999, 800 and 400; LiteRT-LM not ranked: "
                 "a reply repeats itself or does not address the question; llama.cpp is ahead of ONNX Runtime.")):
            self.fresh()
            self.results.session("2026-12-23", rows, run="0001")
            self.assertIn(f"GPU: {words}", self.digest()[0])
        # told from no side, and behind both: it stays the one they are held against
        self.fresh()
        self.results.session("2026-12-23", [(*self.ours[:2], 51, 300, step), (*self.theirs[:2], 50.5, 800), self.third], run="0001")
        self.subject = ()
        self.assertIn("GPU: LiteRT-LM is behind llama.cpp and ONNX Runtime in prompt speed (300 to 800 and 400 tokens per second); decode LiteRT-LM 51.0, "
                      "llama.cpp 50.5 and ONNX Runtime 50.0 (no clear difference).", self.digest()[0])

    def test_every_runtime_of_a_case_has_its_own_reason(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100), ("executorch-xnnpack", "v1.5.1", 30, 200)], run="0001")
        self.results.session("2026-12-23", [("llama.cpp", "b13500", 40, 400)], run="0001", tag="later", at="12:00")
        text = self.digest()[0]
        self.assertIn("llama.cpp not ranked: measured in different sessions", text)
        self.assertIn("ExecuTorch not ranked: the files are not known to have the same bits", text)

    def test_numbers_without_a_clear_difference_are_said_to_have_none(self):
        """100 beside 88 reads as faster. Where the runs overlap the sentence says that it is not."""
        wide = {"spread": 0.4}
        self.results.session("2026-12-23", [(*self.ours, wide), (*self.theirs[:2], 88, 880, wide)], run="0001")
        self.assertIn("decode LiteRT-LM 100 and llama.cpp 88.0 tokens per second, prompt speed about 987 and 880; no clear difference.", self.digest()[0])
        self.results.session("2026-12-30", [(*self.ours, wide), ("llama.cpp-gpu", "b13600", 88, 880, wide), ("executorch-vulkan", "v1.5.1", 50, 500)], run="0002")
        self.assertIn("no clear difference to llama.cpp; ExecuTorch not ranked: the files are not known to have the same bits", self.digest()[0])

    def test_the_card_names_an_order_that_needs_words(self):
        """The colours have no place for the words of such an order. The card of the row has, and does not say "no certain order" there."""
        self.results.session("2026-12-23", [self.ours, (*self.theirs[:2], 50, 500)], run="0001")
        state = "taken in unlike states (LiteRT-LM in one, llama.cpp in another); the lead is more than 1.5 times the largest effect of that difference"
        with unittest.mock.patch.object(judge, "unlike_states", lambda *x: ("one", "another")), \
                unittest.mock.patch.object(judge, "not_ranked", lambda *x, plain=False: ["not timed in the same state (one / another)"] if plain else []):
            for kind, notes, own in ((judge.SAME_BITS, [state], ""), (judge.AS_PUBLISHED, ["the two model files are not alike", state], ", each with its own file")):
                with unittest.mock.patch.object(judge, "order", lambda *x: (0, kind)), unittest.mock.patch.object(judge, "order_notes", lambda *x: notes):
                    row = self.marks()[2]
                    row["forms"] = {}
                    self.assertEqual(page_module.reasons_block(row), f"<p>LiteRT-LM is ahead of llama.cpp in {page_module.listing(['decode', 'prompt speed'])}{own}: {'; '.join(notes)}.</p>")
                    self.assertEqual(standings.stands(row, "llama.cpp", "decode_tps")[0], None)      # what colours and counts ask
            with unittest.mock.patch.object(judge, "order", lambda *x: None):
                self.assertRegex(page_module.reasons_block(row), "^<p>LiteRT-LM and llama.cpp have no certain order for decode and prompt speed: ")

    def test_the_second_context_size_is_folded(self):
        """The last context measured supplies both numbers. The faster, earlier context stays in the fold."""
        self.results.session("2026-12-23", [(arm, version, speed + (30 if size > 2048 else 0), 1000, {"contextTokens": size}) for size in (8192, 2048)
                                            for arm, version, speed in (("litert-lm-gpu", "v0.21.0", 100), ("llama.cpp-gpu", "b13368", 50))], run="0001")
        import records
        (rows,) = news.compute(records.read(self.results.path), "LiteRT-LM")["tables"].values()
        front, = rows
        other, = front["fold"]
        self.assertEqual([(row["label"], {rt: round(line["current"]["decode_tps"]) for rt, line in row["cells"].items()}) for row in (front, other)],
                         [("", {"LiteRT-LM": 100, "llama.cpp": 50}),
                          ("4-bit, context of 8,192 tokens", {"LiteRT-LM": 130, "llama.cpp": 80})])
        self.assertIn("context of 8,192 tokens", self.page())

    def test_a_cache_that_grows_has_no_context_length_on_the_card(self):
        """MLX is not told a length, and its cache grows with the text. The number that was asked for would read as its own."""
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        row = self.marks()[2]
        row.update(id="one", forms={}, older=[], eligible=list(row["cells"]), fold=[{"id": "two", "cells": {"LiteRT-LM": {"context": "8192"}}}])
        for arm, context, said in (("mlx-swift", "2048", "a cache that grows with the text"), ("mlx-lm", "", "a cache that grows with the text"), ("core-ai (pipelined)", "2048", "a cache that grows with the text"),
                                   ("llama.cpp-gpu", "2048", "context of 2,048 tokens"), ("llama.cpp-gpu", "", "context not recorded")):
            row["cells"]["llama.cpp"].update(arm=arm, context=context)
            with unittest.mock.patch.multiple(page_module, run_block=lambda *x, **k: "", reasons_block=lambda row: "", row_label=lambda row: "a row"):
                front, = re.findall(r"<p>Front file for llama\.cpp is [^\n]*?</p>", page_module.run_details({"subject": None}, row))
            self.assertTrue(front.endswith(f", {said}.</p>"), (arm, front))

    def test_an_order_on_a_phone_cpu_when_the_runs_took_turns(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100), ("llama.cpp", "b13500", 40, 50)], run="0001")
        stand = self.page().split('<section id="changed">')[0]
        self.assertEqual(self.ranked(stand), (["40.0"], ["20.0"]))

    def test_runs_on_a_phone_cpu_that_began_at_unlike_clocks(self):
        """The model's entry says at which clocks the two began, and what kept a run from the usual one."""
        self.results.session("2026-12-23", [
            ("litert-lm-cpu", "v0.21.0", 20, 100, {"start_mhz": 2592.0}),
            ("llama.cpp", "b13500", 40, 50, {"start_mhz": 1692.0, "protocolFlags": ["clock-not-back-at-start", "second-program-clock-34-percent-lower"]})], run="0001")
        page = self.page().replace("\u00a0", " ")
        self.assertIn("LiteRT-LM and llama.cpp have no certain order for decode: the CPU clock at the start was not the same in all runs "
                      "(LiteRT-LM began at 72 % of the maximum, llama.cpp at 47 %); for prompt speed: ", page)
        self.assertEqual(page.count("Before 3 of 3 counted runs the phone was still too warm for its usual CPU clock when the wait of up to two minutes ended. One program times the prompt, "
                                    "and a second one right after it the reply: in 3 of 3 counted runs the second began with the CPU clock up to 34 % lower."), 1)
        self.assertRegex(self.digest()[0], r"not ranked: the CPU clock at the start was not the same in all runs[;.]")

    def test_no_order_on_a_phone_cpu_between_two_sittings(self):
        self.results.session("2026-12-24", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        self.results.session("2026-12-24", [("llama.cpp", "b13500", 40, 50)], run="0001", tag="later")
        self.assertIn("not ranked: measured in different sessions", self.digest()[0])
        self.assertRegex(self.page(), "LiteRT-LM and llama.cpp have no certain order for decode( and prompt speed)?: measured in different sessions")

    def test_a_pair_has_the_answer_of_the_judge(self):
        """Every pair of the first tables has the colours of standings.marks on the same records; the number of a runtime that render_leaderboard.order
        calls the faster one is green, and where it may name none a ※ stands in the row or a sentence below the table."""
        def pair(model, processor, ours, theirs, **theirs_too):
            arms = ("litert-lm-cpu", "llama.cpp") if processor == "cpu" else ("litert-lm-gpu", "llama.cpp-gpu")
            return [(arms[0], "v0.21.0", *ours, {"model": model}), (arms[1], "b13500", *theirs, {"model": model, **theirs_too})]
        # the made-up models have the bits of real files that models/file-bits.json knows
        by_sha, by_name = judge._known_bits()
        made = dict(by_name)
        for name in ("Ahead-1B", "Near-2B", "Overlap-3B", "Bits-4B", "Turns-5B", "Few-6B", "Apart-7B"):
            low = name.lower()
            made[f"litert-community/{low}", f"{low}_int4.litertlm"] = by_name["litert-community/qwen3-0.6b", "qwen3-0.6b_dynamic_wi4b32_afp32.litertlm"]
            made[f"ggml-org/{low}-gguf", f"{low}-q4_0.gguf"] = by_name["ggml-org/qwen3-0.6b-gguf", "qwen3-0.6b-q4_0.gguf"]
            made[f"ggml-org/{low}-gguf", f"{low}-q8_0.gguf"] = by_name["unsloth/qwen3-1.7b-gguf", "qwen3-1.7b-q8_0.gguf"]
        patch = unittest.mock.patch.object(judge, "_known_bits", lambda: (by_sha, made))
        patch.start()
        self.addCleanup(patch.stop)
        day = "2026-12-23"
        self.results.session(day, [
            *pair("Ahead-1B", "gpu", (100, 1000), (80, 1200)), *pair("Near-2B", "gpu", (100, 1000), (104, 960)),
            *pair("Overlap-3B", "gpu", (100, 1000), (90, 900), spread=0.4), *pair("Bits-4B", "gpu", (100, 1000), (50, 500), bits="Q8_0"),
            *pair("Turns-5B", "cpu", (20, 400), (40, 100))], run="0001")
        self.results.session(day, pair("Few-6B", "gpu", (100, 1000), (50, 500)), run="0001", runs=2, tag="few")
        self.results.session(day, pair("Apart-7B", "cpu", (20, 100), (40, 400))[:1], run="0001", tag="one")
        self.results.session(day, pair("Apart-7B", "cpu", (20, 100), (40, 400))[1:], run="0001", tag="two")
        page = self.page().split('<section id="changed">')[0]
        import records
        folder, seen = records.read(self.results.path), 0
        rows, tables = folder.rows, news.compute(folder, "LiteRT-LM")["tables"]
        for processor, block in zip(("cpu", "gpu"), re.findall(r'<div class="wide-only"><table class="lead">.*?(?=<div class="wide-only"><table class="lead">|$)', page, re.S)):
            table, under = block.split("</table>")[0], (re.findall(r'<ul class="under">(.*?)</ul>', block) or [""])[0]
            for name, *cells in re.findall(r'<tr><th scope="row">(.*?)</th>' + "<td(.*?)</td>" * 4 + "</tr>", table, re.S):
                model = re.sub("<small>.*|<[^>]+>|[※◇]", "", name)
                (row,) = [r for (_, _, where, _), found in tables.items() if where == processor.upper() for r in found if r["model"].replace(" ", "-") == model.replace(" ", "-")]
                for metric, ours, theirs in (("decode_tps", *cells[:2]), ("prefill_tps", *cells[2:])):
                    arms = ("litert-lm-cpu", "llama.cpp") if processor == "cpu" else ("litert-lm-gpu", "llama.cpp-gpu")
                    sides = [(arm, judge.arm_row([r for r in rows if r["runtime"] == arm and model in r["model_id"]])) for arm in arms]
                    got, marks = judge.order("android", HEAD, *sides, metric, 1), standings.marks(row, metric)
                    shown = tuple((re.match(r' class="(?:first ?)?(\w*)"', cell) or [None, ""])[1] for cell in (ours, theirs))
                    self.assertEqual(shown, tuple(marks.marks.get(rt, "") for rt in ("LiteRT-LM", "llama.cpp")), (model, metric))
                    if got and got[1] == judge.SAME_BITS:
                        self.assertEqual(shown[got[0]], "best", (model, metric))
                    elif judge.not_ranked("android", HEAD, *sides, metric, 1):
                        self.assertTrue("※" in name + ours + theirs or under, (model, metric))
                    seen += 1
        self.assertEqual(seen, 14)
        self.assertGreaterEqual(len(re.findall(r'<td class="(?:first )?best">', page)), 14)

    def test_every_reason_of_the_judge_is_told_in_plain_words(self):
        """What the judge says to those who know the bench: a sitting, a launch, a pass."""
        import inspect
        import words
        source = "".join(inspect.getsource(f) for f in (judge.unlike, judge._phone_cpu_unlike, judge._cores_and_threads, judge._blocked, judge.held_back, judge._own_files, judge._heat_words, judge.not_ranked, judge._asked, judge.slowed_words, judge._out_of_reach))
        bench_words = r"sitting|launch|\bpass(es)?\b|direction|heat state|kind of number"
        phrases = {re.sub(r"\{[^}]*\}", "3", p) for p in re.findall(r'"([a-z][^"]{14,})"', source)}
        # without the words of one side, which the page does not show, and a part of the two notes below
        phrases = {p for p in phrases if re.search(bench_words, p)} - {"one counted pass", "the launches of one side"}
        phrases |= {note.replace("these launches", "the launches of one side") for note in (judge.CEILING_NOTE, judge.CACHE_NOTE)}
        self.assertGreater(len(phrases), 10)
        for phrase in sorted(phrases):
            self.assertNotRegex(words.shorter(phrase), bench_words)
        self.assertEqual(words.shorter("one side has fewer than 2 counted passes"), "fewer than 2 runs on one side")
        self.assertEqual(words.shorter("one side has fewer than 3 launches"), "fewer than 3 runs on one side")
        self.assertEqual(words.shorter("one side slowed down during its runs: the counted pass is 21 % slower than the pass before it"), "one side slowed down during its runs, by 21 % from one run to the next")
        self.assertEqual(words.shorter("one side slowed down during its runs: a counted pass is 17 % slower than an earlier pass"),
                         "on one side, a run that counted was 17 % slower than an earlier run")
        self.assertEqual(words.shorter("one side did not hold its speed during its runs: a counted pass is 12 % slower than the pass before it"), "one side did not hold its speed during its runs, by 12 % from one run to the next")
        self.assertEqual(words.shorter("LiteRT-LM's reply is that of the second pass alone: the middle one of passes 2 to 4 was up to 1.044 times as fast"),
                         "LiteRT-LM's reply was timed on its second run alone, and the middle one of its later runs was up to 1.044 times as fast")
        for cores in ("1.2 cores", "1.2 cores, seen just before it", "2.6 cores, 0.1 beside the other side"):
            why = f"other programs ran beside a launch ({cores})"
            self.assertEqual(words.shorter(why), "other programs were busy beside a run")
            self.assertEqual(words.shorter(why + ", and a lead of 10 % or less proves nothing then"),
                             "other programs were busy beside a run, and a lead of 10 % or less proves nothing then")
        # without the words of each side it is true of every pair of states, not of a first run and a later one only
        self.assertEqual(words.shorter("not timed in the same state"), "timed at different points after the start of the program")

    def standing(self, page):
        """The first table of a page with one device, as text, and what is folded under it."""
        stand = html.unescape(re.sub(r"<[^>]+>", " ", page.split("<section>")[1].split("</section>")[0]))
        first, _, folded = re.sub(r"\s+", " ", stand).partition(" without two numbers of the last 8 weeks")
        return first, folded

    @staticmethod
    def pinned(*newer):
        """These versions are newer than the pinned ones; every other one is pinned or older."""
        return unittest.mock.patch.object(judge, "newer_than_pin", lambda r: r["engine_version"] in newer)

    def test_a_newer_release_beside_the_pinned_one_takes_no_place_in_the_first_table(self):
        """Two rows, and the newer release runs one of them only: the pinned one keeps its numbers in both, with its version in the title."""
        mid, ours = {"model": "Mid-1B"}, [("litert-lm-gpu", "v0.21.0", 60, 900), ("litert-lm-gpu", "v0.21.0", 40, 600, {"model": "Mid-1B"})]
        self.results.session("2026-12-22", [*ours, ("llama.cpp-gpu", "b13368", 50, 700), ("llama.cpp-gpu", "b13368", 30, 500, mid)], run="0001")
        self.results.session("2026-12-24", [*ours, ("llama.cpp-gpu", "b13368", 51, 710), ("llama.cpp-gpu", "b13642", 70, 990), ("llama.cpp-gpu", "b13368", 31, 510, mid)], run="0002")
        with self.pinned("b13642"):
            page, (text, changes) = self.page(), self.digest()
        first, folded = self.standing(page)
        self.assertRegex(first, r"llama\.cpp b13368 .*Qwen3-0\.6B .*51\.0.*Mid-1B .*31\.0")
        self.assertNotIn("b13642", first + folded)
        self.assertNotIn("70.0", first + folded)
        self.assertIn("LiteRT-LM is ahead of llama.cpp b13368 in decode (60.0 to 51.0 tokens per second)", text)     # the text has numbers of two versions: each has its own
        self.assertIn("decode LiteRT-LM 40.0 and llama.cpp b13368 31.0 tokens per second", text)
        self.assertIn("New versions: llama.cpp b13642 (before: b13368).", text)
        self.assertRegex(html.unescape(page.split('<h4 class="more-versions">Other versions</h4>', 1)[1]), r"70\.0(?:(?!Mid-1B).)*b13642")      # the newer one stands below, with its version
        # the pin moves: the new one stands where it has a number, the older one where it is the only one, and no title names one version for both
        with self.pinned():
            page, (text, changes) = self.page(), self.digest()
        first, folded = self.standing(page)
        self.assertRegex(first, r"Qwen3-0\.6B .*70\.0 [^0-9]*b13642.*Mid-1B .*31\.0 [^0-9]*b13368")
        self.assertNotRegex(first, r"Model LiteRT-LM v0\.21\.0 llama\.cpp b13")
        self.assertEqual(folded, "")
        self.assertIn("llama.cpp b13642", text)
        self.assertIn("llama.cpp b13368", text)

    def test_a_newer_mlx_swift_beside_the_pinned_mlx_swift_lm(self):
        """The records name the pinned program after its revision of mlx-swift-lm (3.33.0, built on mlx-swift 0.33.0), and a newer one beside it after
        mlx-swift (0.33.1): the newer one takes no place in the first table, and what changed is told from the pinned one to it."""
        names = ["3.31.4", "0.33.0", "3.33.0", "0.33.1", "3.34.0", "0.34.1"]
        self.assertEqual(sorted(reversed(names), key=judge.version_key), names)
        self.assertEqual([judge.newer_release(b, a) for a, b in zip(names, names[1:])], [True] * 5)
        pin = "5f33" * 10
        mac = dict(phone={"modelIdentifier": "Mac16,9", "systemName": "macOS", "systemVersion": "27.0 (26A1)", "ddp": None}, platform="mac", device="m4max", device_name="Mac Studio",
                   device_identifier="Mac16,9")
        for day in ("2026-12-16", "2026-12-23"):
            self.results.session(day, [("litert-lm-gpu", "v0.21.0", 60, 900), ("mlx-swift", pin, 30, 200), ("mlx-swift", "0.33.1", 20, 200)], run=day[-2:], runs=4, **mac)
        with unittest.mock.patch.dict(judge.RELEASE_TAGS, {pin: "3.33.0"}), unittest.mock.patch.object(judge, "_pin", lambda platform, runtime: pin):
            first, folded = self.standing(self.page())
            text = re.sub(r"\s+", " ", self.digest("--subject", "mlx-swift")[0].replace("\u00a0", " "))
        self.assertRegex(first, r"MLX Swift package 3\.33\.0 .* 29\.7 ")       # the newer one has 19.8
        self.assertNotRegex(first + folded, r"0\.33\.1| 19\.8 ")
        self.assertIn("0.33.1 is 33 % slower in decode than 3.33.0", text)
        self.assertIn("MLX (Swift package) 3.33.0 on Mac Studio, 23 December 2026", text)

    def test_a_newer_release_stands_alone_where_the_pinned_one_has_no_number(self):
        ours = ("litert-lm-gpu", "v0.21.0", 60, 900)
        self.results.session("2026-12-24", [ours, ("llama.cpp-gpu", "b13368", 50, 700, {"protocolFlags": ["engine-timeout"]}), ("llama.cpp-gpu", "b13642", 70, 990)], run="0001")
        with self.pinned("b13642"):
            first, _ = self.standing(self.page())
            text = self.digest()[0]
        self.assertRegex(first, r"llama\.cpp b13642 .*70\.0")
        self.assertIn("70.0", text)

    def test_the_first_line_names_the_version_in_use_and_the_newer_one_among_the_new(self):
        """A newer release of the runtime that the text is about ran beside the pinned one."""
        theirs = ("llama.cpp-gpu", "b13368", 50, 700)
        self.results.session("2026-12-22", [("litert-lm-gpu", "v0.21.0", 60, 900), theirs], run="0001")
        self.results.session("2026-12-24", [("litert-lm-gpu", "v0.21.0", 61, 910), ("litert-lm-gpu", "v0.22.0", 80, 990), theirs], run="0002")
        with self.pinned("v0.22.0"):
            text = self.digest()[0]
            first, _ = self.standing(self.page())
        self.assertRegex(text, r"(?m)^LiteRT-LM v0\.21\.0 on Galaxy S26 \(cloud\), 24 December 2026\.")
        self.assertIn("LiteRT-LM v0.21.0 is ahead of llama.cpp in decode (61.0 to 50.0 tokens per second)", text)
        self.assertRegex(text, r"New versions: LiteRT-LM v0\.22\.0 \(before: v0\.21\.0\)")
        self.assertRegex(first, r"LiteRT-LM v0\.21\.0 .*61\.0")
        self.assertNotIn("80.0", first)

    def test_a_newer_release_that_runs_alone_has_the_place(self):
        """A folder of one's own has no pin that moves: from the night on which only the new version ran, its numbers stand."""
        ours, old, new = ("litert-lm-gpu", "v0.21.0", 60, 900), ("llama.cpp-gpu", "b13368", 50, 700), ("llama.cpp-gpu", "b13642", 70, 990)
        with self.pinned("b13642"):
            self.results.session("2026-12-10", [ours, old, new], run="0001")
            self.assertRegex(self.standing(self.page())[0], r"llama\.cpp b13368 .*50\.0")
            self.results.session("2026-12-17", [ours, new], run="0002")
            self.assertRegex(self.standing(self.page())[0], r"llama\.cpp b13642 .*70\.0")
            self.results.session("2026-12-24", [ours, old], run="0003")      # and gives it back when the other one runs again
            self.assertRegex(self.standing(self.page())[0], r"llama\.cpp b13368 .*50\.0")

    def test_a_later_helper_pair_does_not_choose_the_plain_release(self):
        ours = ("litert-lm-gpu", "v0.21.0", 60, 900)
        self.results.session("2026-12-10", [ours, ("llama.cpp-gpu", "b13368", 10, 500)], run="0001")
        self.results.session("2026-12-17", [ours, ("llama.cpp-gpu", "b14000", 20, 500)], run="0002")
        self.results.session("2026-12-24", [(f"llama.cpp-gpu-drafter-{half}", "b13368", 30, 500)
                                            for half in ("off", "on")], run="0003")
        with self.pinned("b14000"):
            self.assertRegex(self.standing(self.page())[0], r"llama\.cpp b14000 .*20\.0")

    def test_a_newer_release_beside_another_build_of_the_pinned_one_takes_no_place(self):
        """The newer one ran as the general build, on a night with the pinned one's build for Snapdragon alone, and on one with the pinned one on the GPU alone."""
        ours, chip = ("litert-lm-cpu", "v0.21.0", 60, 900), ("llama.cpp", "b13368-snapdragon", 45, 800)
        old, new = ("llama.cpp", "b13368", 30, 500), ("llama.cpp", "b13642", 40, 700)

        def general():
            """The version and the speed of the general build in the table of the CPU."""
            tables = news.compute(records.read(self.results.path))["tables"]
            (row,), = (rows for (_, _, processor, _), rows in tables.items() if processor == "CPU")
            line = row["cells"]["llama.cpp (general build)"]
            now = (line["stands"] or line)["current"]
            return now["engine"], round(now["decode_tps"])
        with self.pinned("b13642"):
            self.results.session("2026-12-09", [ours, old, chip], run="0001")
            for day, run, beside in (("2026-12-12", "0002", chip), ("2026-12-15", "0003", ("llama.cpp-gpu", "b13368-snapdragon", 20, 400))):
                self.results.session(day, [ours, new, beside], run=run)
                self.assertEqual(general(), ("b13368", 30), beside)
            self.results.session("2026-12-18", [ours, new, ("llama.cpp-gpu", "b13642-snapdragon", 25, 400)], run="0004")       # nothing older ran
            self.assertEqual(general(), ("b13642", 40))

    def test_a_version_without_a_number_takes_no_place(self):
        """A new version that gave no number leaves the older one in the table, with its version and day; what it gave stands below."""
        ours, failed = ("litert-lm-gpu", "v0.21.0", 60, 900), ("llama.cpp-gpu", "b13642", 70, 990, {"protocolFlags": ["engine-timeout"]})
        mid = {"model": "Mid-1B"}
        self.results.session("2026-12-22", [ours, ("llama.cpp-gpu", "b13368", 50, 700)], run="0001")
        self.results.session("2026-12-24", [ours, failed, ("litert-lm-gpu", "v0.21.0", 40, 600, mid), ("llama.cpp-gpu", "b13642", 45, 650, mid)], run="0002")
        with self.pinned():
            page = self.page()
        first, folded = self.standing(page)
        self.assertRegex(first, r"Qwen3-0\.6B .*50\.0 [^0-9]*b13368, 22 Dec.*Mid-1B")
        self.assertRegex(first, r"Mid-1B .*45\.0 [^0-9]*b13642")
        self.assertIn("one that gave no number", page.split('<h4 class="more-versions">Other versions</h4>', 1)[1])

    def test_an_older_number_fills_only_the_missing_metric(self):
        self.results.session("2026-12-15", [("llama.cpp-gpu", "b13368", 21, 440, {"memory": 765})], run="0001")
        self.results.session("2026-12-22", [("llama.cpp-gpu", "b13642", 54, 770, {"memory": None}),
                                            ("litert-lm-gpu", "v0.21.0", 60, 300)], run="0002")
        with self.pinned():
            page = self.page()
        table = page.split('<table class="lead wide">', 1)[1].split("</table>")[0]
        self.assertRegex(table, r">765(?:</a>)?[^<]*<small>b13368, 15 Dec</small>")
        self.assertIn(">54.0", table)
        self.assertNotIn(">21.0", table)

    def test_a_long_list_of_notes_is_folded(self):
        self.assertEqual(page_module.under_table([]), "")
        self.assertNotIn("<details", page_module.under_table(["one", "two", "three"]))
        self.assertIn('<summary>What the marks say: 4 notes</summary><ul class="under"><li>one</li>', page_module.under_table(["one", "two", "three", "four"]))

    def test_the_range_of_an_estimate_stands_in_the_table_of_its_test_alone(self):
        first_answer = {"cold": True, "task": LONG}
        self.results.session("2026-12-01", [("litert-lm-cpu", "v1.3.0", 20, 300, first_answer), ("llama.cpp", "b13000", 18, 250, first_answer)], run="0001")
        page = self.page()
        first = page.split("<section>")[1].split("</section>")[0]
        self.assertIn(">20.0", first)
        self.assertNotIn("<small>estimate", first)
        self.assertRegex(page.split("</section>", 1)[1], r"<small>estimate, [\d.,]+ or more</small>")

    def test_an_estimate_whose_ends_print_alike_shows_no_range(self):
        import page
        with unittest.mock.patch.object(page, "table_number", lambda point, metric, value: "112"):
            for span, words in (((111.7, 112.4), "estimate"), ((111.7, 113.4), "estimate, 112 to 113"), ((None, 112.4), "estimate, at most 112"), ((112.4, None), "estimate, 112 or more")):
                self.assertEqual(page.speed({}, "ttft_ms", 112, span), f"112<small>{words}</small>", span)
            self.assertEqual(page.speed({}, "ttft_ms", 112, None), "112")

    def test_older_number_names_its_day_and_cannot_win(self):
        import news
        import records
        import standings as S
        self.results.session("2026-12-15", [("llama.cpp-gpu", "b13368", 200, 900)], run="0001")
        self.results.session("2026-12-22", [("litert-lm-gpu", "v0.21.0", 60, 300),
                                            ("llama.cpp-gpu", "b13642", 80, 700, {"protocolFlags": ["engine-timeout"]})], run="0002")
        with self.pinned():
            page = self.page()
            data = news.compute(records.read(self.results.path), None, "")
        row = S.now(next(iter(data["tables"].values()))[0])
        first = page.split("<section>")[1].split("</section>")[0]
        self.assertIn("<small>b13368</small></th>", first)       # the head names the version, the number its day
        self.assertIn("<small>15 Dec</small>", first)
        self.assertNotIn("b13368, 15 Dec", first)
        self.assertEqual(row["against"], "LiteRT-LM")
        for metric in S.SPEEDS:
            self.assertEqual(S.ranking(row, metric), {})
            self.assertIsNone(S.against_fastest(row, metric))
            self.assertIsNone(S.stands(row, "llama.cpp", metric)[0])

    def test_a_row_has_the_newest_version_that_ran_it(self):
        """The first table must not open with a pair of October under a title with the versions of December: a pair with a number that is more
        than eight weeks older than the last run is folded. A younger one stands there, and a title names a version only where all numbers
        below it have that one."""
        big, mid, small = {"model": "Big-2B"}, {"model": "Mid-1B"}, {"model": "Small-1B"}
        self.results.session("2026-11-30", [("llama.cpp", "b13368", 28, 55, small)], run="0003")
        self.results.session("2026-10-05", [("litert-lm-cpu", "v0.16.0", 31, 72, big), ("llama.cpp", "b11000", 25, 50, big), ("llama.cpp", "b11000", 26, 52, mid)], run="0001")
        self.results.session("2026-12-22", [("litert-lm-cpu", "v0.21.0", 60, 360), ("llama.cpp", "b13500", 36, 100), ("litert-lm-cpu", "v0.21.0", 44, 340, mid), ("litert-lm-cpu", "v0.21.0", 41, 330, small)], run="0002")
        page = self.page()
        stand = page.split("<section>")[1].split("</section>")[0]
        first, older = stand.split("<summary>2 more models without two numbers of the last 8 weeks</summary>")
        for words, new in (("v0.21.0", True), ("b13500", True), ("Qwen3-0.6B", True), ("Small-1B", True), ("b13368, 30 Nov", True),
                           ("v0.16.0", False), ("b11000", False), ("Big-2B", False), ("Mid-1B", False)):
            self.assertEqual(words in first, new, words)
        self.assertIn("<small>v0.21.0</small></th>", first)
        self.assertNotRegex(first, r"<small>b1\d+</small></th>")      # two versions of llama.cpp: each number has its own
        for words in ("Big-2B", "v0.16.0, 5 Oct", "b11000, 5 Oct", "Mid-1B", "v0.21.0, 22 Dec"):
            self.assertIn(words, older)
        # the same below, where the old pair has a table of its own, with its versions in the title
        self.assertNotIn('<h4 class="more-versions">Other versions</h4>', page)
        self.assertRegex(page, r"(?s)1 model last measured more than 8 weeks before the last run.*LiteRT-LM</span><small>v0\.16\.0.*llama\.cpp</span><small>b11000.*31\.0")
        text = self.digest()[0]
        self.assertIn("LiteRT-LM is ahead of llama.cpp b13500 in decode (60.0 to 36.0 tokens per second)", text)
        self.assertIn("decode LiteRT-LM 41.0 and llama.cpp b13368 (30 Nov) 28.0 tokens per second", text)
        self.assertNotIn("Mid-1B", text)
        # an old number of the newest version stays: nothing newer has taken its place
        self.results.session("2027-03-02", [("litert-lm-cpu", "v0.21.0", 61, 361)], run="0004")
        self.assertRegex(self.standing(self.page())[0], r"Qwen3-0\.6B .*61\.0 .*36\.0 .*measured on different days")

    def test_a_note_about_the_folder_stands_at_the_head_of_the_page(self):
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        self.assertNotIn("made by hand", self.page())
        with open(os.path.join(self.results.path, "page-note.txt"), "w") as fh:
            fh.write("Not here: runs <of> 15 December,\nmade by hand.\n")
        page = self.page()
        self.assertIn("<p>Not here: runs &lt;of&gt; 15 December, made by hand.</p>", page)
        self.assertLess(page.index("made by hand"), page.index("<h2>"))

    def test_the_page_says_above_the_changes_when_one_is_confirmed(self):
        """Without it, a page on which nothing is called faster or slower reads as if nobody had looked."""
        self.pair((100.0, 1000.0), (101.0, 1010.0), "litert-lm-cpu", day="2026-12-09", run="0001")
        page = self.page()
        top = page[page.index("<h3>Against older versions</h3>"):]
        for words in ("on two nights of each version, 12 hours or more apart", "with both versions run in turn in one session", "stands here with both numbers and the reason"):
            self.assertIn(words, top[:top.index("<details>")])

    def test_the_memory_column_and_the_foot_say_where_the_words_are_explained(self):
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        page = self.page()
        memory = '<a href="https://github.com/john-rocky/edge-llm-bench/blob/main/methodology/memory.md#peak-memory">Peak memory</a>'
        heads = re.findall(r"<th[^>]*>(?:(?!</th>).)*Peak memory(?:(?!</th>).)*<small>(?:(?!</th>).)*</th>", page)
        self.assertTrue(heads and all(memory in head for head in heads), heads[:3])
        self.assertIn("do not compare two programs by it", page)
        self.assertIn('/blob/main/docs/what-the-numbers-mean.md">What the numbers mean</a>', page[page.index("<footer>"):])
        self.assertIn("Is your file missing? <code>./bench track ORG/REPOSITORY --dry-run</code> says ", page[page.index("<footer>"):])
        for name in ("methodology/memory.md", "docs/what-the-numbers-mean.md"):   # the two pages linked to are in the repository
            self.assertTrue(os.path.isfile(os.path.join(records.ROOT, *name.split("/"))), name)
        with open(os.path.join(records.ROOT, "methodology", "memory.md"), encoding="utf-8") as fh:
            self.assertIn("\n## Peak memory\n", fh.read())

    def test_a_page_without_a_subject_takes_no_side(self):
        rows = [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 1200)]
        self.results.session("2026-12-16", rows, run="0001")
        self.subject = ()
        self.assertEqual(self.run_command("page")[0], 0)
        with open(os.path.join(self.results.path, "page", "index.html")) as fh:
            page = fh.read()
        self.assertNotIn('class="ours"', page)
        self.assertNotIn("Where LiteRT-LM stands", page)
        stand = page.split('<section id="changed">')[0]
        self.assertEqual(self.ranked(stand), (["100"], ["80.0"]))
        self.assertIn("LiteRT-LM and llama.cpp on Galaxy S26 (cloud)", self.digest()[0])
        # the other one is ahead after its new version: both changes are told, each for the runtime itself
        self.results.session("2026-12-23", [*rows, ("llama.cpp-gpu", "b13700", 130, 1200)], run="0002")
        text, changes = self.digest()
        self.assertEqual([(c["runtime"], c["direction"], c["worse"]) for c in changes["cells"]], [("llama.cpp", "faster", False)])
        self.assertEqual([(g["runtime"], g["rival"], g["was"], g["is"]) for g in changes["gaps"]], [("llama.cpp", "LiteRT-LM", "behind", "ahead")])
        self.assertIsNone(changes["subject"])
        self.assertIn("New versions: llama.cpp b13700 (before: b13500).", text)

    def test_without_a_subject_the_faster_cpu_library_supplies_the_colour(self):
        """Both libraries are named. The faster whole task supplies the colours for their runtime."""
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 400), ("litert-lm-cpu-xnnpack", "v0.21.0", 120, 400),
                                            ("llama.cpp", "b13500", 40, 400)], run="0001")
        self.subject = ()
        self.assertIn("decode llama.cpp 40.0, LiteRT-LM (XNNPACK) 120 and LiteRT-LM 20.0", self.digest()[0])
        self.run_command("page")
        with open(os.path.join(self.results.path, "page", "index.html")) as fh:
            page = fh.read()
        self.assertEqual(self.ranked(page), (["120"], ["20.0", "40.0"]))
        self.assertIn("the colours read LiteRT-LM (XNNPACK)", page)
        # told from one side, its second setting is not another runtime
        self.subject = ("--subject", "litert-lm")
        self.assertIn("LiteRT-LM is behind llama.cpp in decode (20.0 to 40.0 tokens per second)", self.digest()[0])

    def test_a_change_between_single_runs_says_so(self):
        for n in range(6):
            self.results.session(f"2026-11-{n * 4 + 1:02d}", [("litert-lm-gpu", "v0.20.0", 100, 1000)], run=f"{n + 1:04d}", runs=1)
        self.results.session("2026-11-28", [("litert-lm-gpu", "v0.21.0", 50, 1000)], run="0007", runs=1)
        changes = self.digest()[1]
        self.assertEqual((changes["cells"], [(c["before"]["runs"], c["now"]["runs"], c["why_open"]) for c in changes["open"]]),
                         ([], [(1, 1, ["cannot tell: 1 run a side, 3 are needed"])]))
        self.assertIn("v0.20.0, 21 Nov, 1\u00a0run → v0.21.0, 28 Nov, 1\u00a0run", self.page())

    def beside(self, *nights, arm="litert-lm-cpu", old={}, new={}, **options):
        """v1.3.0 and v1.4.0 side by side on a phone, night after night, each timed on the first answer after the start: nights = the
        two prompt speeds. old, new: options of one version; later = (its later prompt speed) of the same launches -> (text, changes)."""
        session = {k: options.pop(k) for k in ("phone", "runs") if k in options}
        for speeds in nights:
            self.night = getattr(self, "night", 0) + 1
            day, rows = datetime.date(2026, 12, self.night), []
            for version, speed, own in (("v1.3.0", speeds[0], dict(old)), ("v1.4.0", speeds[1], dict(new))):
                later = own.pop("later", None)
                rows.append((arm, version, 20, speed, {"cold": True, "task": LONG, **options, **own}))
                rows += [(arm, version, 20, later, {"task": LONG, **options, **own})] if later else []
            self.results.session(str(day), rows, run=f"{self.night:04d}", **session)
        return self.digest("--next", str(day + datetime.timedelta(days=1)))

    def called(self, changes):
        return [(c["metric"], c["direction"], c["change_pct"], c["answer"]) for c in changes["cells"]]

    def waiting(self, changes):
        return [(c["metric"], c["change_pct"], c["tell"], *c["why_open"]) for c in changes["open"]]

    def test_a_fall_of_the_first_answer_is_told_after_one_night_and_called_after_two(self):
        """A phone often has no later answer on record. Two versions side by side, each on its first one, are alike."""
        text, changes = self.beside((300, 210))
        self.assertIn("Not decided yet: 30 % lower in one session; the next session is 2 December 2026. LiteRT-LM prompt speed of the first answer after "
                      "the start with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU (a long text): 300 with v1.3.0, 210 tokens per second with v1.4.0.", text)
        self.assertEqual((changes["changed"], changes["tell"], self.waiting(changes)),
                         (False, True, [("prefill_tps", -30.0, True, news.changed.FIRST_WORDS)]))
        self.assertIn("<h3>Not decided yet, a second session is missing: 1</h3>", self.page())
        text, changes = self.beside((300, 210))
        self.assertTrue(text.startswith("Slower: LiteRT-LM v1.4.0 is 30 % slower in prompt speed of the first answer after the start than v1.3.0 with Qwen 3 0.6B "
                                        "on the Galaxy S26 (cloud), CPU (a long text): 300 to 210 tokens per second, measured side by side, in 2 sessions at least 12 hours apart.\n"), text)
        self.assertEqual((self.called(changes), changes["tell"], changes["open"]), ([("prefill_tps", "slower", -30.0, "first")], False, []))
        page = self.page()
        self.assertIn("<small>Prompt speed of the first answer after the start, measured side by side, in 2 sessions at least 12 hours apart; a change counts from 3\u00a0%</small>", page)
        self.assertRegex(page, "30.% vs v1.3.0, the first answer after the start</small>")

    def test_what_is_no_fall_of_the_first_answer(self):
        for _ in range(2):
            text, changes = self.beside((300, 300))
            self.assertEqual((changes["cells"], changes["open"], changes["back"], changes["tell"]), ([], [], [], False))
        self.assertIn(": nothing changed (", text)
        # the third night alone shows it, against the older version and against the two nights before
        changes = self.beside((300, 210))[1]
        self.assertEqual((changes["cells"], self.waiting(changes)), ([], [("prefill_tps", -30.0, True, news.changed.FIRST_WORDS),
                                                                          ("prefill_tps", -30.0, False, "1 session so far", news.FIRST_ANSWERS)]))

    def test_a_night_of_later_answers_and_one_of_first_answers_are_not_two(self):
        changes = self.beside((300, 210), old={"later": 400}, new={"later": 280})[1]
        self.assertEqual(self.waiting(changes), [("prefill_tps", -30.0, True, news.changed.ONE_NIGHT_WORDS)])
        changes = self.beside((300, 210))[1]
        self.assertEqual((changes["cells"], self.waiting(changes)), ([], [("prefill_tps", -30.0, True, news.changed.FIRST_WORDS)]))

    def test_a_first_answer_is_not_held_against_a_later_one(self):
        """Not even where the table has both as the first pass of a launch: a run before it can have done the work of the start."""
        real = judge.pass_state
        with unittest.mock.patch.object(judge, "pass_state", lambda r: judge.FULL_PASS if r["engine_version"] == "v1.4.0" else real(r)):
            for _ in range(2):
                changes = self.beside((300, 210))[1]
                self.assertEqual((changes["cells"], changes["tell"], self.waiting(changes)), ([], False, [("prefill_tps", -30.0, False, news.OTHER_ANSWER)]))

    def test_a_first_answer_that_comes_back(self):
        self.beside((300, 210))
        text, changes = self.beside((300, 301))
        self.assertEqual((changes["cells"], changes["open"], changes["tell"], changes["back"][0]["said"]), ([], [], True, "the 30 % fall of 1 Dec did not come back"))
        self.assertIn("Not confirmed: the 30 % fall of 1 Dec did not come back. LiteRT-LM prompt speed of the first answer after the start with ", text)

    def test_a_rise_of_the_first_answer(self):
        changes = self.beside((300, 390))[1]
        self.assertEqual((changes["cells"], changes["tell"], self.waiting(changes)), ([], True, [("prefill_tps", 30.0, True, news.changed.FIRST_WORDS)]))
        self.assertEqual(self.called(self.beside((300, 390))[1]), [("prefill_tps", "faster", 30.0, "first")])

    def test_a_fall_of_the_first_answer_alone_is_named_and_calls_nothing(self):
        """The table shows it, so "nothing changed" is not enough. The later answers speak: no change, no message."""
        self.place(20.0, True)
        level = {"old": {"later": 240}, "new": {"later": 241}}
        text, changes = self.beside((300, 210), **level)
        self.assertEqual((changes["first_answer_only"], changes["tell"]), ([], False))
        self.assertIn("othing changed (", text)
        text, changes = self.beside((300, 216), **level)
        self.assertRegex(text, r"2 December 2026: nothing changed except first answers \(\d comparisons? with .*\)\. The first answer after the start is 28 to 30 % slower than "
                               r"before, in both sessions; the later ones are not\. LiteRT-LM prompt speed with Qwen 3 0\.6B on the Galaxy S26 \(cloud\), CPU \(a long text\): "
                               r"300 with v1\.3\.0, 216 tokens per second with v1\.4\.0\.\n$")
        self.assertEqual([(changes[k]) for k in ("changed", "tell", "open", "back", "still")], [False, False, [], [], []])
        self.assertEqual([(c["metric"], c["direction"], c["change_pct"], c["answer"]) for c in changes["first_answer_only"]],
                         [("prefill_tps", "lower", -28.0, "first")])
        page = self.page()
        self.assertIn("<h3>Slower in the first answer after the start only: 1</h3>", page)
        self.assertIn("<b>Nothing changed except first answers.</b>", page)
        text, changes = self.beside((300, 216), **level)
        self.assertIn("The first answer after the start is 28 to 30 % slower than before, in all 3 sessions; the later ones are not. ", text)
        self.assertFalse(changes["tell"])
        # beside a change that counts it is said too, and counted where the text has no room
        rows = [("litert-lm-cpu", version, 20, speed, {"task": LONG, "cold": cold}) for version, speeds in (("v1.3.0", (300, 240)), ("v1.4.0", (216, 240)))
                for speed, cold in zip(speeds, (True, False))]
        self.results.session("2026-12-04", rows + [("litert-lm-gpu", "v1.3.0", 100, 1000), ("litert-lm-gpu", "v1.4.0", 130, 1000)], run="0004")
        text = self.digest()[0]
        self.assertTrue(text.startswith("Faster: LiteRT-LM v1.4.0 is 30 % faster in decode than v1.3.0 "), text)
        self.assertIn("The first answer after the start is 28 to 30 % slower than before, in all 4 sessions; the later ones are not. ", text)
        one = {"line": {}, "metric": "prefill_tps", "runtime": "LiteRT-LM"}
        self.assertEqual(digest.first_line({"subject": "LiteRT-LM", "changes": {"first_only": [one]}}, short=True),
                         "Slower in the first answer after the start only: 1 number (LiteRT-LM 1).")

    def test_when_a_fall_of_the_first_answer_alone_is_not_named(self):
        for what, limit, first, second, later in (
                ("one of two sessions", 20.0, 210, 300, 240), ("not past what one night needs in the second", 40.0, 210, 216, 240), ("a rise", 20.0, 390, 390, 240),
                ("the later answers fell too", 20.0, 210, 210, 180), ("the later answers fell by little", 5.0, 210, 210, 230),
                ("the later answers fell, and their runs overlap", 20.0, 210, 210, 225)):
            with self.subTest(what):
                self.results, self.night = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
                self.place(limit, True)
                for now in (first, second):
                    text, changes = self.beside((300, now), old={"later": 240}, new={"later": later, "spread": 0.1 if later == 225 else 0.01})
                self.assertEqual(changes["first_answer_only"], [])
                self.assertNotIn("The first answer after the start", text)

        # in the last session the first answers cannot be compared: the new version started with a lower clock
        self.results, self.night = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
        self.place(20.0, True)
        for _ in range(2):
            self.beside((300, 210), old={"later": 240}, new={"later": 240})
        self.assertEqual(len(self.digest()[1]["first_answer_only"]), 1)
        self.results.session("2026-12-03", [("litert-lm-cpu", version, 20, speed, {"task": LONG, "cold": cold, **more}) for version, speed, cold, more in (
            ("v1.3.0", 300, True, {}), ("v1.4.0", 210, True, {"start_mhz": 2400.0}), ("v1.3.0", 240, False, {}), ("v1.4.0", 240, False, {}))], run="0003")
        self.assertEqual(self.digest()[1]["first_answer_only"], [])

    def test_a_told_fall_that_only_the_first_answers_show_again(self):
        """The first session had no later answers, and somebody was told. "It did not come back" would be wrong, and silence no answer."""
        self.place(20.0, True)
        later = {"old": {"later": 240}, "new": {"later": 241}}
        self.assertTrue(self.beside((300, 210))[1]["tell"])
        text, changes = self.beside((300, 210), **later)
        self.assertIn(" The 30 % fall of 1 Dec is confirmed for the first answer after the start only. LiteRT-LM prompt speed of the later answers with ", text)
        self.assertIn(" The first answer after the start is 30 % slower than before, in both sessions; the later ones are not. ", text)
        self.assertEqual((changes["tell"], changes["changed"], len(changes["first_answer_only"])), (True, False, 1))
        text, changes = self.beside((300, 210), **later)
        self.assertEqual((changes["tell"], changes["back"], len(changes["first_answer_only"])), (False, [], 1), "said once")
        # called slower on two nights, and then there are later answers
        self.results, self.night = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
        self.beside((300, 210), (300, 210))
        text = self.beside((300, 210), **later)[0]
        self.assertRegex(text, "No longer slower: LiteRT-LM prompt speed of the later answers with .*; on 2 Dec it was 30 % slower in the first answer after the start\\. "
                               "The first answer after the start is 30 % slower than before, in all 3 sessions; the later ones are not\\. ")
        # what was told of the later answers did not come back
        self.results, self.night = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
        self.beside((300, 210), old={"later": 240}, new={"later": 168})
        self.assertIn("Not confirmed: the 30 % fall of 1 Dec did not come back. LiteRT-LM prompt speed of the later answers with ", self.beside((300, 210), **later)[0])

    def test_the_later_answers_speak_where_both_versions_have_them(self):
        """With the new version the first answer reads the prompt slower, the second one faster."""
        text, changes = self.beside((300, 210), old={"later": 240}, new={"later": 336})
        self.assertEqual((self.called(changes), self.waiting(changes)), ([], [("prefill_tps", 40.0, True, news.changed.ONE_NIGHT_WORDS)]))
        self.assertNotRegex(text, "slower|lower")       # one night of the first answers says nothing beside them
        text, changes = self.beside((300, 210), old={"later": 240}, new={"later": 336})
        self.assertEqual((self.called(changes), changes["tell"]), ([("prefill_tps", "faster", 40.0, "later")], False))
        self.assertIn("LiteRT-LM v1.4.0 is 40 % faster in prompt speed of the later answers than v1.3.0 with ", text)
        self.assertIn("The first answer after the start is 30 % slower than before, in both sessions; the later ones are not. ", text)
        page = self.page()
        self.assertRegex(page, r">\d+</a>.{0,200}<small>estimate, at most 210</small>")      # the table keeps the first answer
        self.assertRegex(page, "40.% vs v1.3.0, the later answers</small>")
        # the night after, one version has none: the first answers are compared, and only with nights that compared them too
        for tell in (True, False):
            changes = self.beside((300, 210), new={"later": 336})[1]
            self.assertEqual((changes["tell"], self.waiting(changes)), (tell, [("prefill_tps", -30.0, True, news.changed.FIRST_WORDS)] if tell else []))
        self.assertEqual(self.called(changes), [("prefill_tps", "slower", -30.0, "first")])

    def test_the_start_of_a_phones_cpu(self):
        """There one version alone moves by 1.3 times from one hour to the next when the phone is warm."""
        own, lowered = {"ddp": None}, {"start_mhz": 2400.0}
        for what, options, why in (
                ("lowered", {"phone": own, **lowered}, "the phone had lowered its CPU clock before the start"),
                ("lowered for one version", {"phone": own, "new": lowered}, "the phone had lowered its CPU clock before the start"),
                ("not recorded", {"phone": own, "cpuMaxFreqMHz": {}}, "the CPU clock at the start was not recorded"),
                ("a lab phone held at two clocks", {"new": lowered}, "the CPU clock at the start was not the same in all runs"),
                ("two jobs of the lab", {who: {"ddp": {"jobId": who}} for who in ("old", "new")}, "not known to have run on the same phone of the lab"),
                ("free", {"phone": own}, None), ("a lab phone held at one clock", lowered, None),
                ("not on the CPU", {"phone": own, "arm": "litert-lm-gpu", **lowered}, None)):
            with self.subTest(what), tempfile.TemporaryDirectory() as scratch:
                self.results, self.night = Results(scratch), 0
                text, changes = self.beside((300, 210), (300, 210), **options)
                self.assertEqual((self.called(changes), self.waiting(changes)),
                                 ([], [("prefill_tps", -30.0, False, why)]) if why else ([("prefill_tps", "slower", -30.0, "first")], []))
                self.assertEqual(changes["changed"] or changes["tell"], not why)
                if why:     # its memory alone was compared
                    self.assertRegex(text, r"[Nn]o change is certain \(1 comparison with an older version[,)]")

    def test_a_start_that_is_not_known_decides_nothing_between_days_either(self):
        """Two versions of different days, then one version after itself: each is called where the clock is on record and free."""
        def weeks(*runs, **options):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            for n, (version, prompt) in enumerate(runs):
                self.results.session(str(datetime.date(2026, 10, 1) + datetime.timedelta(days=7 * n)), [("litert-lm-cpu", version, 20, prompt, options)],
                                     run=f"{n + 1:04d}", phone={"ddp": None})
            changes = self.digest()[1]
            return [(c["measured"], c["direction"]) for c in changes["cells"]], changes["tell"], [c["why_open"][-1] for c in changes["open"]]
        unknown, words = {"cpuMaxFreqMHz": {}}, "the CPU clock at the start was not recorded"
        days = [("v1.3.0", 300 + n % 3) for n in range(6)] + [("v1.4.0", 200)] * 2
        self.assertEqual(weeks(*days), ([("on different days", "lower")], False, []))
        self.assertEqual(weeks(*days, **unknown), ([], False, [words]))
        after = [("v1.4.0", 300), ("v1.4.0", 200)]
        self.assertEqual((weeks(*after)[:2], weeks(*after, after[-1])[:2]), (([], True), ([("one version, run after run", "lower")], False)))
        self.assertEqual((weeks(*after, **unknown), weeks(*after, after[-1], **unknown)), (([], False, [words]), ([], False, [words])))

    def test_between_two_days_a_first_answer_decides_nothing(self):
        """The table has the first one, and no sentence may call the version slower."""
        def week(n, version, first, second, runs=3):
            self.results.session(f"2026-11-{4 * n + 1:02d}", [("litert-lm-cpu", version, 20, prompt, {"cold": cold, "task": LONG})
                                                              for prompt, cold in ((first, True), (second, False))], run=f"{n + 1:04d}", runs=runs)
        for n in range(6):
            week(n, "v1.4.0", 300 + n % 3, 240)
        week(6, "v1.5.0", 230, 350)
        text, changes = self.digest()
        self.assertEqual((changes["cells"], [(c["metric"], c["change_pct"], c["direction"], c["why_open"]) for c in changes["open"]]),
                         ([], [("prefill_tps", -23.8, "lower", [news.FIRST_ANSWERS])]))
        self.assertNotRegex(text, "slower|Lower|got worse")
        page = self.page()
        self.assertNotRegex(page, "▼</span> *<span[^>]*>worse: </span>2")
        self.assertIn("230", page)      # the number itself stays

    def between_days(self, days, now, **changes):
        """The decode of v0.20.0 on six or more days, then of v0.21.0 -> (called, open with its reasons). changes: options of the last."""
        for n, decode in enumerate(days):
            self.results.session(f"2026-11-{3 * n + 1:02d}", [("litert-lm-gpu", "v0.20.0", decode, 1000)], run=f"{n + 1:04d}")
        self.results.session("2026-11-29", [("litert-lm-gpu", "v0.21.0", now, 1000, changes)], run="0099")
        found = self.digest()[1]
        return [(c["direction"], c["change_pct"]) for c in found["cells"]], [c["why_open"][0] for c in found["open"]]

    def test_a_change_seen_once_with_each_version_says_so(self):
        """The spread comes from another model on the same device; this one was measured on one day with each version."""
        other = {"model": "Qwen3-1.7B", "bits": "int4"}
        for n, decode in enumerate([100, 101, 100, 99, 100, 101, 100]):
            here = [("litert-lm-gpu", "v0.20.0", 100, 1000)] if n == 6 else []
            self.results.session(f"2026-11-{3 * n + 1:02d}", [("litert-lm-gpu", "v0.20.0", decode, 1000, other), *here], run=f"{n + 1:04d}")
        self.results.session("2026-11-29", [("litert-lm-gpu", "v0.21.0", 80, 1000)], run="0099")
        self.assertEqual([c["why_open"] for c in self.digest()[1]["open"]], [["seen once with each version, not confirmed: 2026-11-19 and 2026-11-29"]])
        self.assertIn("Seen once with each version, not confirmed (2026-11-19 and 2026-11-29).", self.page())

    def test_a_number_between_those_of_the_older_versions_days_is_no_change(self):
        """One bad day of the older version, or a number where it had been before."""
        self.assertEqual(self.between_days([100, 101, 100, 99, 100, 101, 100, 14], 104), ([], []))

    def test_a_number_that_the_older_version_had_on_half_of_its_days_is_no_change(self):
        self.assertEqual(self.between_days([90, 91, 90, 91, 120, 121, 120, 120], 90), ([], []))

    def test_one_day_of_the_older_version_leaves_it_open(self):
        self.assertEqual(self.between_days([80, 100, 101, 99, 100, 101, 100], 80), ([], ["the older version alone gave 80.0 to 101 on its 7 days"]))

    def test_between_days_the_runs_lie_apart(self):
        self.assertEqual(self.between_days([100, 101, 100, 99, 100, 101, 100], 80, spread=0.3), ([], ["the runs of the two versions overlap"]))
        self.assertNotIn('fill="var(--bad)"', self.page(), "the chart marks what the table does not call")

    def test_between_days_a_fall_that_holds_against_every_day_is_called(self):
        self.assertEqual(self.between_days([100, 101, 100, 99, 100, 101, 100], 80), ([], ["changed between two measurements, not confirmed: 2026-11-19 and 2026-11-29"]))
        self.assertNotIn('fill="var(--bad)"', self.page())
        self.results.session("2026-12-06", [("litert-lm-gpu", "v0.21.0", 80, 1000)], run="0100")        # and a second day of the new version says the same
        self.assertEqual([(c["direction"], c["change_pct"]) for c in self.digest()[1]["cells"]], [("lower", -20.0)])
        self.assertIn('fill="var(--bad)"', self.page())
        style = pathlib.Path(__file__).with_name("style.css").read_text(encoding="utf-8")
        for red, green, blue in (re.findall("..", c) for c in re.findall(r"--(?:bad|bad-tint|solid): #([0-9a-f]{6})", style) if c != "067a19"):
            self.assertTrue(red == green == blue, "a number that got worse is marked by its triangle, not by red")

    def test_an_undecided_number_that_a_later_run_decides_is_news(self):
        for n in range(6):
            self.results.session(f"2026-11-{3 * n + 1:02d}", [("litert-lm-gpu", "v0.20.0", 100, 1000)], run=f"{n + 1:04d}")
        for day, run, runs, called, undecided in (("2026-11-25", "0007", 1, 0, 1), ("2026-11-28", "0008", 3, 1, 0), ("2026-12-02", "0009", 3, 0, 0)):
            self.results.session(day, [("litert-lm-gpu", "v0.21.0", 70, 1000)], run=run, runs=runs)
            changes = self.digest()[1]
            self.assertEqual((len(changes["cells"]), len(changes["open"])), (called, undecided), day)

    def test_a_run_whose_question_did_not_reach_the_model_has_no_number(self):
        def lose_the_question(name, runs=3):
            folder = os.path.join(self.results.path, "raw", name, "app-path-android")
            for file in sorted(os.listdir(folder))[:runs]:
                with open(os.path.join(folder, file)) as fh:
                    record = json.load(fh)
                record["metrics"]["promptTokenCount"] = 9
                with open(os.path.join(folder, file), "w") as fh:
                    json.dump(record, fh)

        def line():
            found, = news.compute(records.read(self.results.path), "litert-lm")["lines"]
            return found
        chat = {"task": "short-chat", "cold": True}
        self.results.session("2026-10-01", [("litert-lm-gpu", "v0.16.0", 50.0, 150.0, chat)])
        name = self.results.session("2026-10-08", [("litert-lm-gpu", "v0.18.0", 75.0, 69.0, chat)])
        self.assertEqual([p["decode_tps"] for p in line()["points"]], [50.0, 75.0])
        lose_the_question(name, runs=2)     # one run got the question: its number stands
        self.assertEqual((line()["current"]["n"], line()["current"]["decode_tps"]), (1, 75.75))
        lose_the_question(name)
        self.assertIsNone(line()["current"]["decode_tps"])
        self.assertEqual([s for steps in line()["steps"].values() for s in steps if s["verdict"] != "unlike"], [])
        why = "the question did not reach the model, which read 9 tokens (3 of 3 runs)"
        self.assertIn(f"No number: {why}.", self.page().replace("\xa0", " "))
        # a newer version that got the question: the reason stays beside the older one, in the list of all measurements
        self.results.session("2026-10-15", [("litert-lm-gpu", "v0.19.0", 60.0, 160.0, chat)])
        self.assertIn(f"<small>no number: {why}</small>", self.page().replace("\xa0", " "))
        self.assertEqual({s["prev_engine"] for steps in line()["steps"].values() for s in steps}, {"v0.16.0"})
        # a native benchmark names its own counts, and a record without a count says nothing
        self.assertFalse(records.run_flags.lost_question({"task": "native-benchmark-8x128", "prompt_tokens": "8"}))
        self.assertFalse(records.run_flags.lost_question({"task": "short-chat", "prompt_tokens": ""}))

    def test_a_long_input_has_no_order_without_a_sound_answer(self):
        """long-context-rule: the page asks what the leaderboard asks. A benchmark of 7,168 tokens in stands with the reply to a text of 8K."""
        speed = [("litert-lm-gpu", "v0.21.0", 100, 1000, {"task": "native-benchmark-7168x256", "contextTokens": 8192}),
                 ("llama.cpp-gpu", "b13500", 50, 500, {"task": "native-benchmark-7168x256", "contextTokens": 7424})]

        def ways(**checks):
            """The order of the two, measured together, with these replies, the words in its way, and the two speeds."""
            self.fresh()
            replies = [(arm, version, 90, 900, {"task": "long-context-8192-gen256", "contextTokens": 8192, "textCheck": check})
                       for arm, version, *_ in speed if (check := checks.get(arm[:5]))]
            self.results.session("2026-12-24", speed + replies, run="0001")
            tables = news.compute(records.read(self.results.path), "LiteRT-LM")["tables"]
            row, = next(rows for (*_, task), rows in tables.items() if task == "native-benchmark-7168x256")
            way, why = standings.stands(row, "llama.cpp", "decode_tps")
            return way, [words for words, *_ in why], [line["current"]["decode_tps"] for _, line in sorted(row["cells"].items())]
        passed, failed = {"status": "PASS"}, {"status": "FAIL", "flags": ["reply-broken"]}
        self.assertEqual(ways(liter=passed, llama=passed), ("ahead", [], [100, 50]))
        self.assertEqual(ways(), (None, ["no answer at this length"], [100, 50]))
        self.assertIn("have no certain order for decode: no answer at this length", self.page())
        self.assertEqual(ways(liter=passed), (None, ["no answer at this length"], [100, 50]))
        self.assertEqual(ways(liter=passed, llama=failed), (None, [], [100, None]))      # a fast wrong answer is no result
        self.assertIn("the answer at this length failed the text check (the reply was empty or only broken characters, so the model did not run correctly here (3 of 3 runs))", self.page().replace("\xa0", " "))
        # one answer, three runs of the speed: the count is the answer's, as in the leaderboard
        self.fresh()
        self.results.session("2026-12-24", speed, run="0001")
        self.results.session("2026-12-24", [("litert-lm-gpu", "v0.21.0", 90, 900, {"task": "long-context-8192-gen256", "contextTokens": 8192, "textCheck": failed})],
                             run="0002", runs=1, tag="answer", at="11:00")
        shown = self.page().replace("\xa0", " ")
        self.assertIn("the answer at this length failed the text check (the reply was empty or only broken characters, so the model did not run correctly here (1 of 1 runs))", shown)
        self.assertNotIn("(3 of 3 runs)", shown)

    def test_a_short_question_has_no_prompt_speed_to_compare(self):
        """On a Mac or an iPhone it is no first answer, so that rule does not keep it out."""
        with unittest.mock.patch.object(news, "first_full_pass", lambda *_: False):
            for task, found in (("short-chat", 0), (LONG, 1)):
                self.results.session(f"2026-12-{16 + found}", [("litert-lm-gpu", version, 100, prompt, {"task": task, "cold": True})
                                                               for version, prompt in (("v0.20.0", 1000), ("v0.21.0", 300))], run=f"{16 + found:04d}")
                changes = self.digest()[1]
                self.assertEqual(([c["metric"] for c in changes["cells"]], changes["open"]), (["prefill_tps"] * found, []), task)

    def test_the_memory_is_of_the_runs_behind_the_speed(self):
        """The first run of a process has its own kind of speed and can hold another amount of memory: it stands behind neither."""
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 50, 500, {"cold": True, "memory": 1200.0}),
                                            ("litert-lm-gpu", "v0.21.0", 100, 1000, {"memory": 900.0})], run="0001")
        page = self.page()
        table = page[page.index('<table class="log">'):]
        table = table[:table.index("</table>")]
        rows = [re.findall(r"<td>([^<]*)</td>", tr) for tr in re.findall(r"<tr>(.*?)</tr>", table)[1:]]
        self.assertEqual([row[4] for row in rows], ["900"] * 3)
        self.assertRegex(page, r'<a href="#[^"]*">900</a>')         # over all six it was 1,050
        rows = [{**dict.fromkeys(DEVICE_FIELDS + ["_build", "_sha256", "_unit"], ""), **dict(
            campaign="c", source="r.jsonl", _record=str(i), platform="mac", device="Mac", runtime="litert-lm-gpu", engine_version="v1", model_id="org/M",
            model_file="m.litertlm", task=LONG, timestamp=f"2026-12-23T10:0{i}:00Z", cold_run=str(i == 0), decode_tps="100", prefill_tps="1000",
            mem_footprint_median_mb=str(mb), mem_footprint_peak_mb=str(mb))} for i, mb in enumerate((1200, 900, 910, 920))]
        self.assertEqual(news._side(standings.make_point("c", "v1", rows), "mem_peak_mb"), {"median": 910, "low": 900, "high": 920, "n": 3})
        self.assertIn("3\u00a0runs counted of 6.", page)
        self.assertNotIn("1,200", table)

    def test_a_memory_that_the_way_of_running_made_has_no_order(self):
        """The number stays with a mark, and no version is said to need more or less. Any other memory is compared: in one session that ran
        both versions, or over two nights of the newer one. After its first night the change is open."""
        for arm, beside, nights in (("litert-lm-gpu", True, 1), ("litert-lm-gpu", False, 1), ("litert-lm-cpu", False, 1), ("litert-lm-cpu", False, 2)):
            for word in (judge.NEW_ENGINE_MEMORY, judge.CACHE_BUILT, ""):
                with self.subTest(arm=arm, word=word, beside=beside, nights=nights), unittest.mock.patch.object(judge, "memory_apart", lambda r: word):
                    self.setUp()
                    rows = [(arm, version, 100, 1000, {"memory": memory}) for version, memory in (("v0.20.0", 900.0), ("v0.21.0", 1800.0))]
                    for at, some in enumerate([rows] if beside else [rows[:1]] * 6 + [rows[1:]] * nights):
                        self.results.session(f"2026-12-{10 + at}", some, run=f"{at + 1:04d}")
                    changes = self.digest()[1]
                    told = [] if word else ["mem_peak_mb"]
                    self.assertEqual([[c["metric"] for c in changes[k]] for k in ("cells", "open")], [told, []] if beside or nights > 1 else [[], told])
                    page = self.page()
                    self.assertEqual([page_module.esc(why) in page for why in judge.MEM_APART.values()], [word == one for one in judge.MEM_APART])
                    self.assertIn("1,800", page)

    def test_a_memory_compared_with_none_is_named_with_its_reason(self):
        """The versions lie on two days. A memory that is set apart, of the new version, of the old one or of both, has no order, and "What
        changed" says why, in words and not with the mark's name."""
        engine, cache = "a new engine was opened for each run", "each launch prepared the model's weights anew"
        for word, of, why in ((judge.NEW_ENGINE_MEMORY, ("v0.20.0", "v0.21.0"), f"with both versions {engine}"),
                              (judge.NEW_ENGINE_MEMORY, ("v0.21.0",), f"with v0.21.0 {engine}"), (judge.NEW_ENGINE_MEMORY, ("v0.20.0",), f"with v0.20.0 {engine}"),
                              (judge.CACHE_BUILT, ("v0.20.0", "v0.21.0"), f"with both versions {cache}"),
                              (judge.CACHE_BUILT, ("v0.21.0",), f"with v0.21.0 {cache}"), (judge.CACHE_BUILT, ("v0.20.0",), f"with v0.20.0 {cache}"), ("", (), None)):
            with self.subTest(word=word, of=of), unittest.mock.patch.object(judge, "memory_apart", lambda r: word if r["engine_version"] in of else ""):
                self.fresh()
                for n, (version, memory) in enumerate((("v0.20.0", 900.0), ("v0.21.0", 1800.0))):
                    self.results.session(f"2026-12-{10 + n}", [("litert-lm-gpu", version, 100, 1000, {"memory": memory})], run=f"{n + 1:04d}")
                changes = news.compute(records.read(self.results.path), "LiteRT-LM")["changes"]
                self.assertEqual([(c["metric"], c["prev_engine"], c["why"][0].split(", and ")[0]) for c in changes["unlike"]],
                                 [("mem_peak_mb", "v0.20.0", f"the peak memory: {why}")] if why else [])
                self.assertEqual(len(changes["open"] + changes["few"]), 0 if why else 1)       # any other memory is compared, once
                text = html.unescape(self.page())
                changed = text[text.index('<section id="changed">'):].split("</section>")[0]
                self.assertEqual(f"Not comparable with v0.20.0: LiteRT-LM v0.21.0 on the Galaxy S26 (cloud), GPU: the peak memory: {why}" in changed, bool(why))
                self.assertFalse([w for w in judge.MEM_APART if w in changed])

    def test_a_night_of_which_every_launch_built_the_caches_keeps_its_number_and_calls_nothing(self):
        """The first night of v0.21.0 compiled the GPU's programs in every launch: its numbers stand with these words, and no version is said to be slower. The next night has launches that count and
        gives the number of the version; a third one that compiled again changes nothing of that."""
        words, seen = "every launch compiled its GPU programs first", []
        for n, (version, speed, built) in enumerate((("v0.20.0", 100, False), ("v0.21.0", 50, True), ("v0.21.0", 70, False), ("v0.21.0", 40, True)), 1):
            self.results.session(f"2026-12-{7 * n:02d}", [("litert-lm-gpu", version, speed, 10 * speed, {"launchFirstEver": True} if built else {})], run=f"{n:04d}")
            data = news.compute(records.read(self.results.path), "LiteRT-LM")
            line, page = data["lines"][0], html.unescape(self.page())
            called = [c for key in ("new", "still", "back", "open", "moved", "few") for c in data["changes"][key]]
            seen.append((line["current"]["decode_tps"], line["current"]["cache_words"], sorted({(c["metric"], c["prev_engine"]) for c in called if c["metric"] == "decode_tps"}), words in page))
            if built:
                self.assertEqual([c for c in called if c["point"]["cache_words"] or c["prev"]["cache_words"]], [])
                self.assertEqual({p["decode_tps"] for p in line["points"] if p["cache_words"]}, {50} if n == 2 else {50, 40})
                self.assertEqual({len(p["runs"]) for p in line["points"]}, {3})
            if n == 2:
                self.assertEqual({(c["metric"], c["why"][0]) for c in data["changes"]["unlike"]} >= {("decode_tps", f"with v0.21.0 {words}")}, True, [(c["metric"], c["why"]) for c in data["changes"]["unlike"]])
        self.assertEqual([x[0] for x in seen], [100, 50, 70, 70])
        self.assertEqual([x[1] for x in seen], ["", words, "", ""])
        self.assertEqual([x[3] for x in seen], [False, True, True, True])
        self.assertEqual(seen[2][2], [("decode_tps", "v0.20.0")])       # the night with launches that count is held against the version before

    def test_every_memory_that_is_set_apart_stands_in_a_list(self):
        """In the repository's own records: of the last run none is left out without a word."""
        found = news.compute(records.read(os.path.join(records.ROOT, "results")), "LiteRT-LM")
        named = {(id(c["line"]), c["metric"]) for items in found["changes"].values() if isinstance(items, list) for c in items if "line" in c and "metric" in c}
        apart = [line for line in found["lines"] if line["family"] == "LiteRT-LM" and line["current"]["sitting"] in found["last"]
                 and not news.compares(line["current"], "mem_peak_mb") and news.regression_value(line["current"], "mem_peak_mb")
                 and any(news.regression_value(p, "mem_peak_mb") for p in line["points"]
                         if news.order_of(line, p["engine"]) < news.order_of(line, line["current"]["engine"]))]
        self.assertEqual([(line["device"], line["model"], line["task"]) for line in apart if (id(line), "mem_peak_mb") not in named], [])

    def memory_cells(self, page):
        """The memory of every row, in the wide table and in the narrow cards: the cell's own number and the line under it."""
        text = re.sub(r"<sup>.*?</sup>", "", page)
        return [re.findall(r"<td[^>]*>(?:<a [^>]*>)?([\d,—]+)(?:</a>)?<small[^>]*>(GPU [^<]*)</small></td>", table)
                for table in re.findall(r'<table class="lead wide">.*?</table>|<div class="card"><h4>.*?</table>', text, re.S)]

    def test_the_gpus_memory_is_a_second_number(self):
        """1,300 the program held, 1,900 the GPU at its peak and 1,500 for most of the time, 300 of these outside the 1,300: neither 3,200 nor
        1,600 stands anywhere."""
        mali = "dumpsys-gpu-gpumem"
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000, {"memory": 1300.0, "gpu": (mali, 1900.0, 300.0, 1500.0)}),
                                            ("llama.cpp-gpu", "b13000", 50, 500, {"memory": 700.0})], run="0001")
        page = self.page()
        self.assertEqual(self.memory_cells(page), [[("1,300", "GPU 1,900"), ("700", "GPU not measured")]] * 2)
        for added in ("3,200", "1,600"):
            self.assertNotIn(added, page)
        self.assertIn("The two numbers are never added: for most of the run 80 % of what the GPU held was already in the program's number.",
                      html.unescape(page).replace("\u00a0", " "))
        self.assertNotIn("is left out here", page)
        # the runs behind it have a column for it where one of them read it, and only there
        logs = re.findall(r'<table class="log">.*?</table>', page, re.S)
        self.assertEqual([(log.count("<th>GPU memory</th>"), log.count("<td>1,900</td>")) for log in logs], [(1, 3), (0, 0)])
        # it is no change of a version and no order
        self.assertEqual(self.digest()[1]["cells"], [])

    def test_what_the_page_says_of_the_gpus_part(self):
        """In the program's number, not in it, in part, not known, not measured: each in words, on the platform where it is so."""
        def said(platform="android", family="LiteRT-LM", processor="GPU", *held):
            lines = [{"family": family, "current": {"gpu_mem": one}} for one in held or (None,)]
            rows = [{"platform": platform, "processor": processor, "cells": {str(i): line for i, line in enumerate(lines)}}]
            return page_module.gpu_words(rows[0], lines[0]), page_module.memory_words(rows)
        for held, words in (([(1900.0, 1.0)], "100 % of what the GPU held was already in"), ([(1900.0, 0.0)], "Nothing of what the GPU held is in"),
                            ([(1000.0, 0.8), (1000.0, 0.7)], "70 to 80 % of what the GPU held was already in"),
                            ([(1000.0, 0.8), (1000.0, None)], "is not known"), ([(0.0, 0.0)], "Nothing of what the GPU held is in")):
            cell, text = said("android", "LiteRT-LM", "GPU", *held)
            self.assertEqual(cell, f"GPU {held[0][0]:,.0f}")
            self.assertIn(words, text)
        self.assertEqual(said()[0], "GPU not measured")
        self.assertIn("depends on the phone", said()[1])
        self.assertEqual(said("windows")[0], "GPU not measured")
        for family, cell, words in (("MLX (Swift package)", "GPU included", "what the GPU holds is in its number"),
                                    ("llama.cpp", "GPU not included", "the weights are not in its number"), ("LiteRT-LM", "GPU not included", "the weights are not in its number"),
                                    ("Core AI", "GPU not measured", "the same way.")):
            for platform in ("mac", "ios"):
                self.assertEqual(said(platform, family)[0], cell)
                self.assertIn(words, said(platform, family)[1])
        both = [{"family": family, "current": {"gpu_mem": None}} for family in ("LiteRT-LM", "llama.cpp")]
        self.assertIn(". LiteRT-LM and llama.cpp give the GPU the weights in a mapped file, so the weights are not in their numbers.",
                      page_module.memory_words([{"platform": "mac", "processor": "GPU", "cells": dict(enumerate(both))}]))
        self.assertIn("what the NPU holds is left out here", said(processor="NPU")[1])
        self.assertTrue(said(processor="CPU")[1].endswith("in the same way."))

    def test_the_part_inside_is_a_part_of_the_steady_state(self):
        """A phone whose GPU memory is all outside (PowerVR) has nothing inside, however high the load went."""
        for outside, steady, share in (("500", 500.0, 0), ("100", 500.0, 0.8), ("0", 500.0, 1), ("", 500.0, None), ("100", None, None)):
            got = standings.gpu_inside({"gpu_mem_peak_mb": "800", "gpu_mem_not_resident_mb": outside, "_gpu_steady_mb": steady})
            self.assertEqual(got, share, (outside, steady))

    def test_a_peak_in_the_load_puts_nothing_inside(self):
        """800 MB in the load, 500 for the rest, all of it outside: the page said 38 % when it counted from the peak."""
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000, {"gpu": ("dumpsys-gpu-gpumem", 800.0, 500.0, 500.0)})], run="0001")
        page = html.unescape(self.page())
        self.assertIn("Nothing of what the GPU held is in the program's number.", page)
        self.assertNotIn("38 %", page)

    def test_two_counters_give_no_number_of_the_gpu(self):
        runs = [{"gpu": ("kgsl-mappings", 100.0, 0.5)}, {"gpu": None}, {"gpu": ("kgsl-mappings", 300.0, 0.75)}]
        self.assertEqual(standings.gpu_memory(runs), (200.0, 0.625))
        self.assertEqual(standings.gpu_memory(runs + [{"gpu": ("kgsl-mappings", 300.0, None)}]), (300.0, None))
        self.assertIsNone(standings.gpu_memory(runs + [{"gpu": ("dumpsys-gpu-gpumem", 300.0, 0.7)}]))
        self.assertIsNone(standings.gpu_memory(runs[1:2]))

    def test_a_windows_launch_of_five_passes_is_one_run(self):
        """Its number is the middle one of its passes 2 to 4, and no pass alone has one. Two versions of it can be compared."""
        def point(version, speed):
            rows = [{**dict.fromkeys(DEVICE_FIELDS + ["_build", "_sha256", "_known_by", "_commit", "_unit"], ""), **dict(
                campaign=version, source="r.jsonl", _record=f"{at} {i}", platform="windows", device="PC", runtime="litert-lm-gpu", engine_version=version,
                model_id="org/M", model_file="m.litertlm", task="long-context-1024-gen256", timestamp=f"2026-12-23T{at:02}:00:00Z", cold_run=str(i == 1),
                decode_tps=str(speed * near), prefill_tps=str(speed * near * 10), counted_pass="5", launch_pass=str(i))}
                    for at in (1, 2, 3) for i, near in enumerate((0.2, 1 + at / 100, 1, 1.2, 1.5), 1)]
            return standings.make_point(version, version, rows)
        old, new = point("v1", 100), point("v2", 50)
        self.assertEqual([[round(r["decode_tps"]) for r in p["runs"]] for p in (old, new)], [[101, 102, 103], [50, 51, 52]])
        self.assertEqual(news._side(old, "decode_tps"), {"median": 102, "low": 101, "high": 103, "n": 3})

    def test_a_repetition_of_a_programs_own_test_is_named(self):
        import words
        self.assertIn("The prompt speed here is repetition 1 of 5, decode is repetition 2 of 5.", words.pass_words("prefill 1 of 5; decode 2 of 5 after 5 prompt passes"))
        self.assertIn("read here: prompt speed 1 of 5; decode mean, no log.", words.pass_words("prefill 1 of 5; decode mean, no log"))

    def test_the_record_holds_the_mean_only_where_it_does(self):
        """Until 2026-12-23 a record of llama.cpp's own test held the mean of the repetitions; since then it holds the one that the page shows."""
        import parsers
        prompt, reply = [50.0, 60.0, 60.0, 60.0, 70.0], [24.0, 25.0, 30.0, 30.0, 31.0]      # the first and the second count; means 60 and 28
        launches = [{"llamaBenchTests": [{"n_prompt": n, "n_gen": g, "avg_ts": sum(speeds) / 5, "samples_ts": speeds}]} for n, g, speeds in ((1024, 0, prompt), (0, 256, reply))]
        said = "The prompt speed here is repetition 1 of 5, decode is repetition 2 of 5"
        for run, decode, speed, words_of_it in (("0001", 28.0, 60.0, "; the two speeds in the record are the means of all of them."), ("0002", 25.0, 50.0, "."),
                                                ("0003", 28.0, 50.0, "; decode in the record is the mean of all of them.")):
            self.results.session(f"2026-12-{20 + int(run)}", [("llama.cpp", "b13500", decode, speed, {"spread": 0, "sampler": parsers.LLAMA_BENCH_SAMPLER, "launches": launches})], run=run)
            page = self.page()
            self.assertIn(said + words_of_it, page)
            self.assertIn("<td>25.0", page)

    def change_record(self, name, change):
        """The one record whose file has this name, changed in place."""
        path, = glob.glob(os.path.join(self.results.path, "raw", "*", "*", name))
        with open(path) as fh:
            record = json.load(fh)
        change(record["conditions"])
        with open(path, "w") as fh:
            json.dump(record, fh)

    def test_a_clock_held_down_is_counted_against_the_runs_that_count(self):
        """Four runs, all under a lowered clock, and the first one is left out: three of three, not three of four."""
        held = {"start_mhz": 2600.0, "protocolFlags": ["cpu-capped", "cpu-capped-at-start"], "cpusAllowedList": "0-5"}
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100, held)], run="0001", runs=4)
        self.change_record("*_run1.json", lambda conditions: conditions.update(launchFirstEver=True))
        page = self.page()
        self.assertIn("3\u00a0runs counted of 4.", page)
        self.assertIn("below its maximum from the start in 3 of 3 counted runs.", page)
        self.change_record("*_run2.json", lambda conditions: conditions.update(protocolFlags=[], cpuMaxFreqMHz={"policy0": {"start": 3600.0, "min": 3600.0, "hw": 3600.0, "cpus": "0-5"}}))
        self.assertIn("below its maximum from the start in 2 of 3 counted runs.", self.page())

    def test_a_warm_start_is_counted_against_the_runs_that_count(self):
        """LiteRT-LM's first run fills its cache and is left out, so the clock it began with says nothing about the number."""
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100, {"protocolFlags": ["clock-not-back-at-start"]})], run="0001", runs=4)
        self.change_record("*_run1.json", lambda conditions: conditions.update(launchFirstEver=True))
        self.assertIn("Before 3 of 3 counted runs the phone was still too warm", self.page())
        for run in (2, 3):
            self.change_record(f"*_run{run}.json", lambda conditions: conditions.update(protocolFlags=[]))
        self.assertIn("Before 1 of 3 counted runs the phone was still too warm", self.page())
        self.change_record("*_run4.json", lambda conditions: conditions.update(protocolFlags=[]))
        self.assertNotIn("still too warm", self.page())

    def test_the_first_run_left_out_has_an_owner(self):
        """Only LiteRT-LM writes a cache in its first run after an install; the first runs of llama.cpp count."""
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)], run="0001", runs=4)
        self.assertNotIn("after an install", self.page())
        self.change_record("*_litert-lm-gpu_run1.json", lambda conditions: conditions.update(launchFirstEver=True))
        page = self.page()
        self.assertIn("Left out are the runs that the records mark as the first after an install (LiteRT-LM on Android): the program writes its cache in them.</p>", page)
        self.assertIn("3\u00a0runs counted of 4.", page)
        self.assertIn("4\u00a0runs counted of 4.", page)

    def test_the_subject_is_marked(self):
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)], run="0001")
        page = self.page()
        self.assertIn('class="ours"><span class="nb">LiteRT-LM<', page)
        self.assertNotIn('class="ours"><span class="nb">llama.cpp<', page)
        self.assertEqual(self.run_command("page", "--subject", "nobody")[0], 2)

    def test_every_model_of_a_shared_repository_has_its_own_name(self):
        """Over the real list: a repository that holds more than one model names none of them. A record has the file with its folder,
        without it, or behind the repository in the id, and every other file of that model has the same name."""
        import names
        with open(os.path.join(names.ROOT, "models", "tracked-models.json"), encoding="utf-8") as fh:
            models = json.load(fh)["models"]
        holds = {}
        for model in models:
            for f in model["files"]:
                holds.setdefault(f["repo"], set()).add(model["name"])
        shared, given = {repo for repo, found in holds.items() if len(found) > 1}, {}
        self.assertTrue(shared, "no repository of the list holds several models any more: this test looks at nothing")
        for model in models:
            files = [(f["repo"], f["file"]) for f in model["files"]]
            found = {name for repo, path in files if repo in shared for name in (
                names.model_name(repo, path), names.model_name(repo, os.path.basename(path)), names.model_name(f"{repo}/{path}", os.path.basename(path)))}
            if found:
                found |= {names.model_name(repo, path) for repo, path in files}
                self.assertEqual(len(found), 1, f"{model['name']} has the names {found}")
                self.assertNotIn(min(found), given, f"the name of {given.get(min(found))} and of {model['name']}")
                given[min(found)] = model["name"]
        self.assertEqual([name for name in names.MODEL_NAMES.values() if name and re.search(r"\(Q\d", name)], [], "the bits belong to a file")

    def test_rows_that_take_turns_have_the_name_of_one_model(self):
        """The real weekly lists: rows with one turns= run one model, whichever publisher's file each runtime takes."""
        import names
        import records
        for name in ("ddp-weekly-v1.cells", "ddp-iphone-weekly-v1.cells"):
            groups = {}
            for cell in records._cells(os.path.join(names.ROOT, "matrices", name), name):
                groups.setdefault(cell["opts"].get("turns"), set()).add(names.model_name(cell["model_id"], cell["opts"].get("file", "")))
            groups.pop(None, None)
            self.assertTrue(groups, name)
            self.assertEqual({label: found for label, found in groups.items() if len(found) > 1}, {}, name)

    def test_no_name_of_a_model_is_a_guess(self):
        import names
        known = {"org/files": None, ("org/files", "granite-4.2-3b-q4_0-pure.gguf"): "Granite 4.2 3B", ("org/files", "model.gguf"): None, "org/one": "Lone-1B"}
        with unittest.mock.patch.dict(names.MODEL_NAMES, known):
            for model_id, file, name in (("org/files", "Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf", "Qwen 3 1.7B"), ("org/files/Qwen3-1.7B/x.gguf", "x.gguf", "Qwen 3 1.7B"),
                                         ("litert-community/Qwen3-1.7B", "any.litertlm", "Qwen 3 1.7B"), ("org/one", "any.gguf", "Lone-1B"),
                                         ("org/files", "granite-4.2-3b/granite-4.2-3b-Q4_0-pure.gguf", "Granite 4.2 3B"),
                                         # not in the list; two models have a file of that name; two names fit
                                         ("org/files", "Other-2B/Other-2B-Q4_0-pure.gguf", "Other-2B"), ("org/files", "model.gguf", "model"),
                                         ("org/files", "Qwen3-0.6B-drafts-for-Qwen3-4B-Q4_0.gguf", "Qwen3-0.6B-drafts-for-Qwen3-4B"),
                                         ("org/Qwen3-0.6B-drafts-for-Qwen3-4B-GGUF", "", "Qwen3-0.6B-drafts-for-Qwen3-4B")):
                self.assertEqual(names.model_name(model_id, file), name)

    def test_the_rows_of_a_shared_repository_meet_those_of_their_model(self):
        """Two runtimes with one model stand in one line, and a row without a number has the model's name too."""
        repo, file = "mlboydaisuke/edge-llm-bench-files", "Qwen3-1.7B-Q4_0-pure.gguf"
        gone = f"android llama.cpp {repo} {HEAD} backend=gpu file=Qwen3-1.7B/{file}"
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100, {"source": ("litert-community/Qwen3-1.7B", "Qwen3-1.7B.litertlm")}),
                                            ("llama.cpp", "b13500", 25, 50, {"source": (repo, file)})], run="0001",
                             rows_without_number=[{"row": gone, "reason": "the phone was lost"}])
        text = self.digest()[0]
        self.assertIn("Qwen 3 1.7B on the Galaxy S26 (cloud), CPU: decode LiteRT-LM 20.0 and llama.cpp 25.0", text)
        self.assertIn("1 sent row gave no number. llama.cpp with Qwen 3 1.7B on the Galaxy S26 (cloud), GPU: the phone was lost.", text)
        self.assertNotIn("27B", self.page())

    def test_two_spellings_of_one_version_are_named_alike_every_time(self):
        self.results.session("2026-12-23", [("litert-lm-npu", "0.21.0", 40, 400), ("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0001")
        self.assertTrue(self.digest()[0].startswith("LiteRT-LM v0.21.0 on "))

    def test_the_system_of_a_device_is_called_a_beta_where_it_was_one(self):
        runs = [{"os_version": "27.2", "os_build": "24B5099f"}, {"os_version": "27.0", "os_build": "24A437"}, {"os_version": "16"}, {"os_version": ""}]
        self.assertEqual(standings.systems_of(runs), ["16", "27.0", "27.2 beta 3"])

    def test_a_subject_without_a_number_is_no_error(self):
        self.results.session("2026-12-23", [("llama.cpp-gpu", "b13500", 80, 800)], run="0001")
        self.assertIn("LiteRT-LM (no new number), 23 December 2026", self.digest()[0])
        self.page()

    # ---------------------------------------------------------------- folders with little or bad content

    def test_one_session(self):
        rows = [("litert-lm-cpu", "v0.21.0", 20, 100), ("llama.cpp", "b13500", 25, 50), ("litert-lm-gpu", "v0.21.0", 30, 900), ("llama.cpp-gpu", "b13500", 20, 300)]
        self.results.session("2026-12-23", rows, run="0001", tag="first")
        page = self.page()
        self.assertEqual(re.findall(r'<th rowspan="2" class="device">(.*?)<small>', page)[:2], ["Galaxy S26 · CPU", "Galaxy S26 · GPU"])
        self.assertIn("System: Android 16.", page)
        self.assertIn("./litert-lm-cpu --fixture", page)
        text, changes = self.digest()
        self.assertEqual((len(text.splitlines()), changes["changed"], changes["run"]), (1, False, "0001"))
        self.assertIn("no older version", text)

    def test_a_reply_that_repeats_itself_has_a_note_at_its_number(self):
        loop, words = {"protocolFlags": ["text-repetition-loop"]}, "The reply repeats itself."
        for day, (mine, theirs) in enumerate((({}, {}), (loop, {}), ({}, loop), (loop, loop)), 20):
            with self.subTest(mine=mine, theirs=theirs):
                results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
                self.results = results
                results.session(f"2026-12-{day}", [("litert-lm-gpu", "v0.21.0", 20, 100, mine), ("llama.cpp-gpu", "b13500", 25, 50, theirs)], run="0001")
                page = self.page()
                first = page.split("<table")[1].split("</table>")[0]
                self.assertRegex(first, r">20\.0<")      # the numbers stand
                self.assertRegex(first, r">25\.0<")
                self.assertEqual(len(re.findall(r'>2[05]\.0<span class="note">※</span>', first)), sum(map(bool, (mine, theirs))))
                self.assertEqual(words in page, bool(mine or theirs))
                self.assertNotIn(words + ".", page)
                alike = bool(mine) == bool(theirs)       # where every runtime repeats itself the model does it, and the order stands
                self.assertEqual(re.findall(r'class="[^"]*\b(best|worst)"', first), ["best"])
                self.assertRegex(first, r'<td(?: class="first")?>20\.0(?:<|※)')
                self.assertEqual("a reply repeats itself or does not address the question" in page, not alike)

    def test_slower_numbers_carry_their_doubts_without_changing_the_order(self):
        import colour_evidence
        metric = "decode_tps"
        package = "our own build; the maker's package has not been measured here"
        draw = "Tokens were drawn at random and the cost for this number is unknown"
        collect = colour_evidence.collect

        def with_doubts(board, plat, task, where, line, values, speed, spans):
            effects, doubts = collect(board, plat, task, where, line, values, speed, spans)
            if speed == metric:
                for rt in line:
                    if rt != "llama.cpp":
                        doubts[rt].extend((package, draw))
            return effects, doubts

        for size in (2, 3):
            self.fresh()
            runs = [(*one[:2], v, 1000, {"model": "Tiny-1B"}) for one, v in zip((self.theirs, self.ours, self.third), (300, 200, 100))]
            self.results.session("2026-12-23", runs[:size], run="0001")
            data = news.compute(records.read(self.results.path), "LiteRT-LM")
            (row,), = data["tables"].values()
            row["id"] = "tiny"
            names = list(row["cells"])
            before = standings.visible_marks(row, metric)
            order = first_screen.proven(row, metric)
            self.assertEqual(first_screen.shown(row, metric)[0], "behind")
            with unittest.mock.patch.object(colour_evidence, "collect", with_doubts), \
                    unittest.mock.patch.object(page_module, "END", page_module.End()):
                after = standings.visible_marks(row, metric)
                self.assertEqual((after.marks, after.pairs), ({"llama.cpp": "best"}, before.pairs))
                self.assertEqual(after._replace(notes=before.notes), before)
                self.assertEqual(first_screen.proven(row, metric), order)
                self.assertEqual(first_screen.shown(row, metric), ("behind", True))
                self.assertIn("In decode, LiteRT-LM is behind in 1 row", digest.painted([row], "LiteRT-LM"))
                table = page_module.Colours(data, [row], names, [metric])
                for rt in names:
                    colour, sign = table.number(row, rt, metric)
                    self.assertEqual(colour, "best" if rt == "llama.cpp" else "")
                    if rt != "llama.cpp":
                        self.assertEqual(sign, page_module.MARK)
                        for reason in (package, draw):
                            self.assertEqual([whole for _, whole in after.notes[rt]].count(reason), 1)
                html = table.html()
                for reason in (package, draw):
                    self.assertEqual(html.count("※ " + page_module.esc(judge.note_words(reason))), 1)
                    self.assertIn(page_module.sentence(reason), page_module.END.reasons)
                self.assertIn("Tiny-1B", html)
                self.assertFalse(any(table.covered.values()))

    def test_record_doubts_only_for_columns_compared_with_green(self):
        self.results.session("2026-12-23", [self.ours, self.theirs, self.third, ("llama.cpp", "b13500", 30, 500)], run="0001")
        _, _, gpu = self.marks()
        cpu = self.marks(where="CPU")[2]
        row = dict(gpu, cells={**gpu["cells"], "CPU": cpu["cells"]["llama.cpp"]}, other_files=None)
        metric, marker = "decode_tps", "from the record"
        def visited(shown=None):
            with unittest.mock.patch.object(standings, "record_doubts", return_value=[marker]) as record:
                found = standings.visible_marks(row, metric, shown)
            seen = {rt for rt, notes in found.notes.items() if (marker, marker) in notes}
            self.assertEqual(record.call_count, len(seen))
            return seen
        self.assertEqual(visited(), set(gpu["cells"]))
        self.assertEqual(visited(["LiteRT-LM", "llama.cpp", "CPU"]), {"LiteRT-LM", "llama.cpp"})
        self.assertEqual(visited(["LiteRT-LM", "CPU"]), set())
        with unittest.mock.patch.object(judge, "colour_forms", return_value={"ONNX Runtime": "other build"}):
            self.assertEqual(visited(), {"LiteRT-LM", "llama.cpp"})
        row["cells"]["ONNX Runtime"] = dict(row["cells"]["ONNX Runtime"], fallback=True)
        self.assertEqual(visited(), {"LiteRT-LM", "llama.cpp"})

    def test_record_doubts_follow_the_measurements_and_keep_existing_notes(self):
        def notes(platform, arm, metric, said="", *, stamp="", task=LONG, model="org/model",
                  day="2026-12-22", clock="", total=1, recorded=True, fall=1, context=None, fixed=None):
            run = {"platform": platform, "runtime": arm, "task": task, "model_id": model,
                   "timestamp": day, "harness_stamp": stamp, "ttft_clock": clock,
                   "source": "run.json", "source_record": "one"}
            a = {"launch_records": {metric: [[("run.json", "one")]] if recorded else []},
                 "slowed": {}, "fall": {metric: fall}, "contexts": [context] if context else []}
            point = {"platform": platform, "arm": arm, "a": a, "rows": [run], "runs": [run] * total}
            with unittest.mock.patch.object(judge, "own_length", return_value=fixed):
                return list(standings.record_doubts(point, metric, said))

        old_app = "2026-07-30-protocol-r4"
        mlx = ("mac", "mlx-swift", "prefill_tps")
        self.assertEqual(notes(*mlx, stamp=old_app, task=HEAD), ["The test app chose MLX's prompt step size"])
        self.assertEqual(notes(*mlx, stamp=old_app + judge.MLX_STEP, task=HEAD), [])
        self.assertEqual(notes(*mlx, task=HEAD, stamp=old_app, recorded=False), [])
        model = "org/gemma-4-e2b"
        self.assertEqual(notes(*mlx, stamp=old_app, model=model), ["MLX ran without today's attention setting"])
        self.assertEqual(notes(*mlx, stamp=old_app + judge.mlx_variable(model), model=model), [])

        ort = ("mac", "onnxruntime-genai-cpu", "ttft_ms")
        clock = "prompt pass and first pick"
        self.assertEqual(notes(*ort, clock=clock), ["The first-token clock started after setup"])
        self.assertEqual(notes(*ort, clock=clock, day="2026-12-23"), [])
        self.assertEqual(notes(*ort, clock=judge.prompt_clock.FIRST_TEXT), [])

        iphone = ("ios", "executorch-xnnpack", "decode_tps")
        self.assertEqual(notes(*iphone, fall=1.1), ["Successive passes on this CPU lost speed"])
        self.assertEqual(notes(*iphone, "slowed down in this run", fall=1.1), [])
        self.assertEqual(notes(*iphone), [])

        llama = ("llama.cpp", "ttft_ms")
        self.assertEqual(notes("ios", *llama, stamp=old_app), ["The first-token clock included clearing the whole cache"])
        self.assertEqual(notes("ios", *llama, stamp=old_app + "+llama-clear-cells"), [])
        self.assertEqual(notes("mac", *llama, stamp=old_app), [])

        litert = ("mac", "litert-lm", "decode_tps")
        self.assertEqual(notes(*litert, context="2048", fixed=4096), ["This file needs a 4,096-token context"])
        self.assertEqual(notes(*litert, context="4096", fixed=4096), [])
        self.assertEqual(notes(*litert, context="2048"), [])
        self.assertEqual(notes(*litert, total=2), [])
        self.assertEqual(notes(*litert, total=3), ["Fewer than three runs timed this number"])

    def test_a_version_whose_reply_repeats_itself_is_named_with_that_reason(self):
        loop = {"protocolFlags": ["text-repetition-loop"]}
        for beside in (False, True):
            for mine, theirs in ((loop, {}), ({}, loop)):
                with self.subTest(beside=beside, mine=mine, theirs=theirs):
                    self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
                    old, new = ("litert-lm-gpu", "v1.4.0", 100, 1000, theirs), ("litert-lm-gpu", "v1.5.0", 100, 1000, mine)
                    self.results.session("2026-12-02", [old], run="0001")
                    said = []
                    for n in (9, 16):
                        self.results.session(f"2026-12-{n:02d}", [old, new] if beside else [new], run=f"{n:04d}")
                        text, changes = self.digest()
                        said.append("3 numbers: with v1.5.0 the reply repeats itself." in text if mine else "3 numbers: with v1.4.0 the reply repeats itself." in text)
                        self.assertNotIn("another way", text)
                        self.assertEqual((len(changes["not_comparable"]), changes["cells"]), (3, []))
                    self.assertEqual(said, [True, bool(mine)])      # the older version's reply is said once, the newest one's in every run

    def test_a_reply_does_not_hide_another_way_of_running(self):
        self.results.session("2026-12-02", [("litert-lm-gpu", "v1.4.0", 100, 1000)], run="0001")
        self.results.session("2026-12-09", [("litert-lm-gpu", "v1.5.0", 100, 1000, {"protocolFlags": ["text-repetition-loop"], "promptVersion": "v9"})], run="0002")
        self.assertIn("3 numbers: measured in a new way: the text of the task is another one.", self.digest()[0])

    def test_an_earlier_number_keeps_the_words_on_its_reply(self):
        self.results.session("2026-12-16", [("litert-lm-gpu", "v0.21.0", 19, 100, {"protocolFlags": ["text-repetition-loop"]})], run="0001")
        self.results.session("2026-12-22", [("litert-lm-gpu", "v0.21.0", 21, 100)], run="0002")
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 20, 100)], run="0003")
        page = self.page()
        earlier = page.split("All measurements of this file:")[1].split("</table>")[0].split("<tr>")
        self.assertEqual(["the reply repeats itself" in row for row in earlier if ">19.0<" in row or ">20.0<" in row], [False, True])
        # The table and chart keep the warning. The two later days can be compared.
        self.assertIn("the reply repeats itself", page.split('<figure class="chart">')[1].split("</figure>")[0])
        self.assertEqual(page.count("the reply repeats itself"), 2)

    def test_a_lab_phone_that_holds_its_clock_down_has_numbers(self):
        """Its CPU runs count, with a record of the low start; on a phone of one's own the 15 % line leaves them out."""
        held = {"start_mhz": 2600.0, "protocolFlags": ["cpu-capped", "cpu-capped-at-start"], "cpusAllowedList": "0-5"}
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100, held), ("llama.cpp", "b13500", 25, 50, held)], run="0001")
        stand = self.page().split('<section id="changed">')[0]
        self.assertEqual(self.ranked(stand), (["25.0"], ["20.0"]))      # held alike on both sides: an order
        self.assertRegex(stand, r'<td class="first">100<|<td>50\.0<')         # the prompt speeds have none
        self.assertNotIn("◇", stand)
        self.assertNotIn("lowered its CPU clock limit during the runs", stand)
        self.assertIn("below its maximum from the start in 3 of 3 counted runs.", stand)
        self.assertIn("CPU (clock up to 28 % down): LiteRT-LM is behind llama.cpp in decode (20.0 to 25.0 tokens per second); ", self.digest()[0])

    def test_a_run_past_the_clock_line_is_held_against_nothing(self):
        """A short question on a phone of one's own: the session before has a number, and all runs of the last one had a clock that is too far down to count."""
        held, chat, own = {"start_mhz": 2600.0, "protocolFlags": ["cpu-capped"], "cpusAllowedList": "0-5"}, {"task": "short-chat", "cold": True}, {"ddp": None}
        self.results.session("2026-12-16", [("litert-lm-cpu", "v0.21.0", 20, 100, chat), ("llama.cpp", "b13500", 25, 50, chat)], phone=own)
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100, {**chat, **held}), ("llama.cpp", "b13500", 25, 50, chat)], phone=own)
        self.assertIn("LiteRT-LM (no new number), 23 December 2026: no number of LiteRT-LM could be compared with an earlier one.", self.digest()[0])
        self.assertIn("Qwen3-0.6B", self.page())

    def test_one_runtime_only(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        self.assertNotIn("Where LiteRT-LM stands", self.page())
        none = "With 1,024 tokens in, 256 tokens out, the last run has no number of LiteRT-LM that stands beside another runtime's."
        self.assertIn(none, self.digest()[0])
        # an older run has both: the sentence speaks of the last run, and the table still shows the two
        self.results.session("2026-12-09", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)], run="0000")
        self.assertIn(none, self.digest()[0])
        page = self.page()
        self.assertIn('<table class="lead">', page)
        self.assertIn("the last run has no number of LiteRT-LM", page)

    def test_no_litert_lm_number(self):
        self.results.session("2026-12-23", [("llama.cpp", "b13500", 25, 50)], run="0001")
        self.assertIn("llama.cpp", self.page())
        self.digest()

    def test_empty_folders(self):
        self.assertIn("No number yet", self.page())
        self.assertIn("No number yet", self.digest()[0])
        os.rmdir(os.path.join(self.results.path, "raw"))
        for command in ("page", "digest"):
            code, printed = self.run_command(command)
            self.assertEqual((code, len(printed.splitlines())), (2, 1), printed)
        self.assertEqual(history.main(["page", "--results", os.path.join(self.results.path, "nowhere")]), 2)

    def test_broken_records_are_named(self):
        name = self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        folder = os.path.join(self.results.path, "raw", name, "app-path-android")
        for file, content in (("cut.json", '{"runtime": "litert-lm-cpu", "metr'), ("list.json", "[1, 2]"), ("bare.json", '{"runtime": "litert-lm-cpu"}'),
                              ("time.json", json.dumps({**self.results.record("litert-lm-cpu", "v0.21.0", 20, 100, "yesterday")})),
                              ("day.json", json.dumps({**self.results.record("litert-lm-cpu", "v0.21.0", 20, 100, "2026-12-23")}))):
            with open(os.path.join(folder, file), "w") as fh:
                fh.write(content)
        with open(os.path.join(self.results.path, "raw", name, "SESSION.json"), "w") as fh:
            fh.write("{")
        page = self.page()
        self.assertIn("3 record files left out: not readable", page)
        self.assertIn("3 record files left out: without a usable number", page)
        self.assertIn("(3 runs, 1 device, 3 files without a usable number left out, 3 unreadable files left out)", self.run_command("page")[1])
        for file in ("cut.json", "list.json", "bare.json", "time.json", "day.json", "SESSION.json"):
            self.assertIn(file, page)
        self.digest()

    def test_the_two_files_of_the_digest_beside_the_records_are_no_records(self):
        """A run may keep them in its own folder under raw/."""
        name = self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        self.run_command("digest", "--out", os.path.join(self.results.path, "raw", name))
        self.assertTrue(os.path.isfile(os.path.join(self.results.path, "raw", name, "changes.json")))
        self.assertNotIn("not readable", self.page())
        self.assertIn("(3 runs, 1 device)", self.run_command("page")[1])

    def test_the_week_counts_sent_rows_by_phone_and_runtime(self):
        rows = [{"row": f"android {rt} example/{model}-1B {HEAD} backend=gpu", "reason": f"runtime={rt} not_available"}
                for rt, model in (("llama.cpp", "A"), ("litert-lm", "B"), ("litert-lm", "C"))]
        rows.append({"row": f"android llama.cpp example/D-1B {HEAD} backend=gpu", "reason": news.NEVER[0]})
        self.results.session("2026-12-23", [self.ours], run="0001", rows_without_number=rows)
        self.assertIn("3 sent rows gave no number. LiteRT-LM on the Galaxy S26 (cloud), 2 rows: the runtime was unavailable. "
                      "llama.cpp on the Galaxy S26 (cloud), 1 row: the runtime was unavailable. The plan left out 1 row.", self.digest()[0])
        self.assertIn("3 sent rows gave no number. The plan left out 1 row.", self.page())
        self.results.session("2026-12-30", [self.ours], run="0002", rows_without_number=rows[-1:])
        self.assertIn("The plan left out 1 row.", self.digest()[0])
        self.assertNotIn("sent row", self.digest()[0] + self.page())
        with open(os.path.join(HERE, "..", "cloud_week", "first_look.py"), encoding="utf-8") as fh:
            source = fh.read()
        for why in news.LEFT_TO_THE_WEEK:
            self.assertIn(f'"{why}"', source)

    def test_rows_without_a_number_are_named_with_the_reason(self):
        missing = [{"row": "android litert-lm litert-community/Other-1B native-benchmark-1024x256 backend=gpu file=x.litertlm", "reason": "the phone was lost"}]
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001", rows_without_number=missing)
        self.assertIn("The phone was lost.", self.page())
        self.assertIn("1 sent row gave no number. LiteRT-LM with Other-1B on the Galaxy S26 (cloud), GPU: the phone was lost.", self.digest()[0])
        self.assertEqual(self.digest()[1]["without_number"][0]["processor"], "GPU")

    def test_a_file_without_a_number_is_named_where_another_file_of_the_model_has_one(self):
        """A model ran with two files, and one gave no number. "No number: LiteRT-LM with Qwen 3.5 0.8B" cannot stand beside its number."""
        head, whole = "android litert-lm litert-community/Qwen3.5-0.8B native-benchmark-1024x256 backend=cpu", "Qwen3.5-0.8B_dynamic_wi8_afp32.litertlm"
        ours = ("litert-lm-cpu", "v0.21.0", 31.8, 400, {"source": ("litert-community/Qwen3.5-0.8B", whole)})
        lost = [("litert-lm-gpu", "v0.21.0", 90, 900, {"source": ("litert-community/Qwen3.5-0.8B", "Qwen3.5-0.8B_int8_gpu_composite_v0190.litertlm")})]
        cases = (
                ([ours], "Qwen3.5-0.8B_mixed48_h1024.litertlm", "", "Qwen 3.5 0.8B 4-bit"), ([ours], "Qwen3.5-0.8B_new_int4.litertlm", "", "Qwen 3.5 0.8B 4-bit"),
                ([ours], "Qwen3.5-0.8B_int8_other.litertlm", "", "Qwen 3.5 0.8B (Qwen3.5-0.8B_int8_other.litertlm)"), (lost, whole, "", "Qwen 3.5 0.8B"),
                ([ours], whole, "long", "Qwen 3.5 0.8B"))
        for n, (why, (rows, file, task, shown)) in enumerate(((why, case) for why in ("exit code 139", "over the limit of 30 dollars") for case in cases), 1):
            row = f"{head.replace(HEAD, LONG) if task else head} file={file}"
            self.results.session(f"2026-12-{n:02d}", rows, run=f"{n:04d}", rows_without_number=[{"row": row, "reason": why}])
            text, changes = self.digest()
            self.assertIn(f"Not measured in the last run, {why}: {shown} on the Galaxy S26 (cloud)." if n > len(cases) else
                          f"1 sent row gave no number. LiteRT-LM with {shown} on the Galaxy S26 (cloud), CPU{' (a long text)' if task else ''}: {why}.", text)
            self.assertEqual([(m["model"], m["file"]) for m in changes["without_number"]], [(shown, file)])
            self.assertIn(f"<tr><td>{page_module.model_words(shown)}<small>", self.page())

    ours, theirs = ("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)

    def test_two_files_of_one_model_that_both_gave_no_number_are_two_rows(self):
        head, lost, over = "android litert-lm litert-community/Qwen3.5-0.8B native-benchmark-1024x256 backend=cpu", "the phone was lost", "over the limit of 30 dollars"
        where, both = "on the Galaxy S26 (cloud)", ("Qwen 3.5 0.8B 8-bit", "Qwen 3.5 0.8B 4-bit")
        for n, (end, whys, *said) in enumerate((
                ("", (lost, lost), f"2 sent rows gave no number. LiteRT-LM {where}, 2 rows: {lost}."),
                ("", (lost, over), f"1 sent row gave no number. LiteRT-LM with {both[0]} {where}, CPU: {lost}.", f"{over}: {both[1]} {where}."),
                ("", (over, over), f"Not measured in the last run, {over}: {both[0]} {where}, {both[1]} {where}."),
                (" turns=qwen-own", (lost, lost), f"2 sent rows gave no number. LiteRT-LM {where}, 2 rows: {lost}."),
                (" turns=qwen-own", (over, over), f"Not measured in the last run, {over}: Qwen 3.5 0.8B with each runtime's own file {where}.")), 1):
            self.results.session(f"2026-12-{n:02d}", [("llama.cpp", "b13500", 20, 200)], run=f"{n:04d}", rows_without_number=[
                {"row": f"{head} file=Qwen3.5-0.8B_{file}.litertlm{end}", "reason": why} for file, why in zip(("dynamic_wi8_afp32", "mixed48_h1024"), whys)])
            text, changes = self.digest()
            for words in said:
                self.assertIn(words, text)
            self.assertEqual([(m["model"], m["reason"]) for m in changes["without_number"]], list(zip(both, whys)))

    def test_what_the_limit_left_out_is_named(self):
        """A model without any number, the new version of one that has a number, and a second job: each once by name, not row by row."""
        head = "android litert-lm litert-community/{} native-benchmark-1024x256 backend=gpu file={} turns={}"
        qwen, over = "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "over the limit of 36 dollars"
        cut = [(head.format("Other-1B", "Other-1B_int4.litertlm", "other-1b"), over + " by the estimate"),
               ("android llama.cpp ggml-org/Other-1B-GGUF native-benchmark-1024x256 file=Other-1B-Q4_0.gguf turns=other-1b", over + " by the estimate"),
               (head.format("Qwen3-0.6B", qwen, "qwen3-0.6b") + " beside=v0.22.0", over),
               (head.format("Qwen3-0.6B", "Qwen3-0.6B_mixed.litertlm", "qwen3-0.6b-own"), over)]
        rows = [{"row": row, "reason": why} for row, why in cut]
        name = self.results.session("2026-12-23", [self.ours, self.theirs], run="0001", rows_without_number=rows)
        said = ("Not measured in the last run, over the limit of 36 dollars: Other-1B on the Galaxy S26 (cloud), LiteRT-LM v0.22.0 with Qwen 3 0.6B on the "
                "Galaxy S26 (cloud), Qwen 3 0.6B with each runtime's own file on the Galaxy S26 (cloud).")
        text, page = self.digest()[0], self.page()
        self.assertIn(said, text)
        self.assertNotIn("No number for", text)
        self.assertIn(html.escape(said), page.split('<section id="changed">')[0], "at the top, before the changes")
        table = [re.sub(r"<[^>]+>", " ", row).split() for row in re.findall(r"<tr>.*?</tr>", page.split('<section id="not-measured">')[1])[1:]]
        why = "Not measured in the last run: over the limit of 36 dollars"
        self.assertEqual(sorted(" ".join(row).replace("\u00a0", " ") for row in table), [
            f"Other-1B {self.where(page)} LiteRT-LM and llama.cpp 2 rows {why} by the estimate.",
            f"Qwen3-0.6B {self.where(page)} LiteRT-LM v0.22.0 1 row {why}.",
            f"Qwen3-0.6B {self.where(page)}, with each runtime's own file LiteRT-LM 1 row {why}."])
        self.assertEqual(len(self.digest()[1]["without_number"]), 4, "a program gets every row")
        with open(os.path.join(self.results.path, "raw", name, "SESSION.json")) as fh:
            doc = json.load(fh)
        doc["rows_without_number"] = [{"row": head.format(f"Model{n}-1B", "x.litertlm", n), "reason": over} for n in range(6)]
        self.note(name, "SESSION.json", json.dumps(doc))
        self.assertIn("Model3-1B on the Galaxy S26 (cloud), and 2 more.", self.digest()[0])
        self.assertIn("Model5-1B", self.page())

    def test_what_the_limits_of_a_mac_left_out_is_named(self):
        """The disk and the hours of a week on a Mac of one's own (this_mac.py, cut), beside a phone that the money left out."""
        disk = "left out: {} GB of files do not fit into what is left of the 200 GB of a week (disk_gb)"
        rows = [{"row": f"mac {runtime} {repo} native-benchmark-1024x256 runs=4 cooldown=60 context-tokens=2048", "reason": why} for runtime, repo, why in (
            ("litert-lm", "litert-community/Big-7B/Big-7B_int8", disk.format(19)), ("llama.cpp", "ggml-org/Big-7B-GGUF/Big-7B-Q8_0", disk.format(19)),
            ("litert-lm", "litert-community/Slow-4B/Slow-4B_int4", "left out: 41 minutes do not fit into what is left of the 6 hours of a week (hours)"),
            ("litert-lm", "litert-community/Huge-30B/Huge-30B_int4", "too large for this Mac: 32.9 GB file, 48 GB memory"))]
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001", rows_without_number=[
            {"row": "android litert-lm litert-community/Other-1B native-benchmark-1024x256 backend=gpu file=x.litertlm", "reason": "over the limit of 36 dollars"}])
        self.results.session("2026-12-23", [], run="0001", tag="mac", at="10:00", device="this-mac", device_name="Mac16,5 (Apple M4 Max, 128 GB)", platform="mac",
                             device_identifier="Mac16,5", rows_without_number=rows)
        text, page = self.digest()[0], self.page()
        top, table = re.split('<section id="[^"]+">', page)[0], page.split('<section id="not-measured">')[1]
        mac = " on the Mac16,5 (Apple M4 Max, 128 GB)"
        for where, limit, model, words in (("", "36 dollars", "Other-1B on the Galaxy S26 (cloud)", "over the limit of 36 dollars"),
                                           (mac, "200 GB of files a week", "Big-7B", "19 GB of files do not fit into what is left of the 200 GB of a week"),
                                           (mac, "6 hours a week", "Slow-4B", "41 minutes do not fit into what is left of the 6 hours of a week")):
            said = f"Not measured in the last run{where}, over the limit of {limit}: {model}."
            self.assertEqual((said in text, said in top), (True, True), (said, text))
            self.assertIn(f"<td>Not measured in the last run: {words}.</td>", table)
        self.assertEqual((text.count("Big-7B"), top.count("Huge-30B"), text.count("left out: ")), (1, 0, 0), "once, not for each row; what is too large for the Mac is no limit")

    def where(self, page):
        """The device as the table of the rows without a number writes it."""
        return re.search(r"<small>(Galaxy S26 [^<,]*)", page.split('<section id="not-measured">')[1])[1]

    def test_a_first_token_the_test_does_not_report(self):
        self.results.session("2026-12-23", [self.theirs], run="0001")
        point = self.points()["b13500"]
        point["ttft_ms"] = None
        for row in point["rows"]:
            row["ttft_ms"] = ""
        point["a"].update(run_ended_n=1, run_ended_flags="engine-exit-124")
        self.assertEqual(standings.why_empty(point, "ttft_ms"), "this llama.cpp test does not report time to the first token")
        cell = page_module.log_value(point, "ttft_ms", None)
        self.assertIn('title="This llama.cpp test does not report time to the first token."', cell)
        point["status"] = "run-ended:engine-timeout"
        self.assertIn("ended early", standings.why_empty(point, "decode_tps"))

    def test_a_dash_uses_only_the_reason_for_its_own_test_and_processor(self):
        row = "android llama.cpp example/Other-1B native-benchmark-1024x256 exclude=its-file-is-over-the-size-this-run-takes"
        name = self.results.session("2026-12-23", [self.ours, self.theirs, (*self.ours, {"model": "Other-1B"})],
                                    run="0001", list={"file": "week.cells"},
                                    rows_without_number=[{"row": row, "reason": "its file is over the size this run takes"}])
        self.note(name, "list.cells", row)
        data = news.compute(records.read(self.results.path), "LiteRT-LM")
        gpu = next(r for rows in data["tables"].values() for r in rows if r["model"] == "Other-1B")
        cpu = dict(gpu, processor="CPU")
        def reason(row):
            return page_module.why_missing(data, row, "llama.cpp")

        page = self.page()
        self.assertIn("llama.cpp: not in the list.", page)
        self.assertNotIn("llama.cpp: its file is over the size this run takes.", page)
        self.assertNotIn("LiteRT-LM: its file is over the size", page)
        self.assertNotIn("over the size", self.digest()[0])
        self.assertEqual(reason(cpu), "llama.cpp: its file is over the size this run takes.")
        self.assertEqual(reason(gpu), "llama.cpp: not in the list.")
        self.assertEqual(reason(dict(cpu, task="short-chat")), "llama.cpp: not in the list.")
        data["missing"][0]["label"] = "4-bit"
        self.assertEqual(reason(dict(cpu, label="mixed")), "llama.cpp: not in the list.")

    def test_the_reason_of_one_row_is_not_the_reason_of_another(self):
        """A row with exclude= that names a file or a processor speaks of that row alone."""
        rows = ["android litert-lm litert-community/Other-1B long-context-1024-gen256 backend=gpu file=x.litertlm exclude=gpu-garbage-text-at-2k-prefill",
                "android litert-lm litert-community/Other-1B native-benchmark-1024x256 backend=cpu exclude=needs-more-memory-than-the-phone-has-on-cpu"]
        self.results.session("2026-12-23", [self.ours, self.theirs, (*self.theirs, {"model": "Other-1B"})], run="0001", rows_without_number=[
            {"row": row, "reason": row.split("exclude=")[1].replace("-", " ")} for row in rows])
        page = self.page()
        self.assertIn("No run of LiteRT-LM with this model and task could be used.", page)
        self.assertNotIn("LiteRT-LM: gpu garbage", page)
        self.assertNotIn("LiteRT-LM: needs more memory", page)
        self.assertIn("Gpu garbage text at 2k prefill.", page.split('<section id="not-measured">')[1])

    def test_a_run_without_any_number_says_what_was_left_out(self):
        self.results.session("2026-12-23", [], run="0001", less=["Nothing was asked."], rows_without_number=[
            {"row": "android litert-lm litert-community/Other-1B native-benchmark-1024x256 backend=gpu file=x.litertlm", "reason": "over the limit of 1 dollars"}])
        self.assertIn("Not measured in the last run, over the limit of 1 dollars: Other-1B on the Galaxy S26 (cloud).", self.digest()[0])
        self.assertNotIn("No number for", self.digest()[0])
        self.assertIn("<li>Nothing was asked.</li>", self.page())

    def test_what_the_run_did_not_do_stands_before_the_numbers(self):
        """SESSION.json's `less`: whole sentences of the run, each once, also where no number is."""
        less = ["The newest list of models could not be fetched; this run measured the list of its own version.", "Second <b>thing</b>."]
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001", less=less)
        self.results.session("2026-12-23", [self.ours], run="0001", tag="more", less=less[:1])
        page = self.page()
        top = page.split('<section id="changed">')[0]
        self.assertEqual([page.count(html.escape(words)) for words in less], [1, 1])
        self.assertTrue(all(html.escape(words) in top for words in less))
        self.results.session("2026-12-30", [self.ours, self.theirs], run="0002")
        self.assertNotIn("less than was asked", self.page(), "the run after it did all")
        self.results.session("2027-01-06", [], run="0003", less="no list")
        self.assertNotIn("less than was asked", self.page())

    def missing(self):
        return [(m["runtime"], m["processor"], m["model"], m["reason"]) for m in self.digest()[1]["without_number"]]

    def note(self, sitting, name, *lines):
        with open(os.path.join(self.results.path, "raw", sitting, name), "w") as fh:
            fh.write("".join(line + "\n" for line in lines))

    def test_sampler_rows_keep_their_own_records_and_commands(self):
        name = "sampler-mac"
        folder = Path(self.results.path, "raw", name)
        folder.mkdir()
        path = "matrices/sampler-mac.cells"
        self.note(name, "session_provenance.txt", f"cells: {path}")
        cells = records.list_lines(os.path.join(records.ROOT, path))[:2]
        self.note(name, "FAILURES.txt", f"FAIL litert-lm {cells[0]['model_id']} short-chat sampler=top1 rc=137")
        for i, c in enumerate(cells + cells[::-1]):
            pick = c["opts"]["sampler"]
            top = pick == "top1"
            with (folder / f"{pick}.jsonl").open("a") as out:
                for j in range(4):
                    r = self.results.record("litert-lm", "v0.21.0", 120 if top else 100, 1000, f"2026-12-23T01:0{i}:0{j}Z",
                                            task=c["task"], cold=j == 0, source=(c["model_id"], FILES["litert-lm"][1]),
                                            stamp="app+litert-top1" if top else "app+litert-file-sampler",
                                            sampler="greedy" if top else "model file: top-k 20, temperature 0.6")
                    r["device"] = dict(modelIdentifier="Mac16,9", systemName="macOS", systemVersion="27")
                    print(json.dumps(r), file=out)
        read = records.read(self.results.path)
        self.assertEqual(len(read.rows), 16)
        self.assertEqual(judge.arm_row(read.rows)["warm"], 100)
        lines = standings.build_lines(read)
        self.assertEqual(len(lines), 2)
        for line in lines:
            point = line["current"]
            pick = "top1" if point["decode_tps"] == 120 else "file"
            self.assertEqual({records.sampler_of(r) for r in point["rows"]}, {pick})
            here = {(name, line["arm"], point["model_id"], line["task"]): set(map(news._what_ran, point["rows"]))}
            self.assertEqual(news._failed(read, line, point, here)[0], int(pick == "top1"))
            self.assertIn(f"sampler={pick}", news.list_row(read, line, point)["row"])
            self.assertIn(f"sampler={pick}", page_module.command_block({"folder": read}, point))
        read.planned[name] = cells
        read.rows = [r for r in read.rows if records.sampler_of(r) == "file"]
        self.assertIn("sampler=top1", news._vanished(read, name)[0][-1])

    def test_a_row_shows_its_own_line_of_the_list(self):
        """Two files of one model, and one file with two context sizes: the line of the other row would measure something else."""
        head, made = "android litert-lm litert-community/Tiny-1B native-benchmark-1024x256 backend=gpu", []
        for bits, tokens in (("int8", 2048), ("int4", 2048), ("int4", 4096)):
            made.append((f"{head} file=Tiny-1B_{bits}.litertlm context-tokens={tokens}",
                         ("litert-lm-gpu", "v0.21.0", 50, 1000, {"model": "Tiny-1B", "bits": bits, "contextTokens": tokens, "engineCommand": f"./{bits}-{tokens}"})))
        self.note(self.results.session("2026-12-09", [row for _, row in made], run="0001", list={"file": "week.cells"}), "list.cells", *(line for line, _ in made))
        shown = re.findall(r"<pre>\./(int\d)-(\d+)</pre><p>The line of the list <code>week\.cells</code>:</p><pre>([^<]*)</pre>", self.page())
        self.assertEqual(sorted(shown), sorted((bits, tokens, f"{head} file=Tiny-1B_{bits}.litertlm context-tokens={tokens}")
                                               for bits, tokens in (("int8", "2048"), ("int4", "2048"), ("int4", "4096"))))

    def test_a_row_that_the_list_leaves_out_is_on_the_page_and_not_in_the_text(self):
        """Its reason is the same every week: nothing to read in a text about what changed."""
        why = "no public file with the same bits"
        row = "android llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=gpu exclude=" + why.replace(" ", "-")
        self.results.session("2026-12-09", [self.ours], run="0001", rows_without_number=[{"row": row, "reason": why}])
        text, changes = self.digest()
        self.assertEqual([(m["runtime"], m["reason"], m["never"]) for m in changes["without_number"]], [("llama.cpp", why, True)])
        self.assertNotIn("No number", text)
        self.assertIn(f"{why[0].upper()}{why[1:]}.", self.page())

    def test_a_note_of_the_list_hides_no_failure(self):
        """Two rows of one model, runtime and processor: one that the list leaves out and one that is measured and stops."""
        row = "android llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=gpu "
        note = {"row": row + "exclude=no-public-file-with-the-same-bits", "reason": "no public file with the same bits"}
        failure = {"row": row + "file=Qwen3-0.6B-Q4_0.gguf", "reason": "the runtime stopped with an error"}
        for run, rows in enumerate(([note, failure], [failure, note]), 1):
            self.results.session(f"2026-12-{run + 8:02d}", [self.ours], run=f"{run:04d}", rows_without_number=rows)
            text, changes = self.digest()
            self.assertEqual([(m["reason"], m["never"]) for m in changes["without_number"]], [(failure["reason"], False)])
            self.assertIn("1 sent row gave no number. llama.cpp", text)

    def test_a_row_that_the_list_leaves_out_is_not_one_that_is_gone(self):
        """The sitting has its own copy of the list, with a row that was never to be run."""
        ours = "android litert-lm litert-community/Qwen3-0.6B native-benchmark-1024x256 backend=gpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
        why = "no public file with the same bits"
        note = "android llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=gpu exclude=" + why.replace(" ", "-")
        for run, said in enumerate(([], [{"row": note, "reason": why}]), 1):
            name = self.results.session(f"2026-12-{run + 8:02d}", [self.ours], run=f"{run:04d}", list={"file": "week.cells"}, rows_without_number=said)
            self.note(name, "list.cells", ours, note)
            self.assertEqual([(m["reason"], m["never"]) for m in self.digest()[1]["without_number"]], [(why, True) for _ in said])

    def test_a_session_explains_a_row_in_its_copy_of_the_list(self):
        row = "android llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=gpu file=Qwen3-0.6B-Q4_0.gguf"
        why = "llama.cpp's GPU build runs on Adreno GPUs only, this phone has none"
        name = self.results.session("2026-12-09", [self.ours], run="0001", list={"file": "week.cells"},
                                    rows_without_number=[{"row": row, "reason": why}])
        self.note(name, "list.cells", row)
        self.assertEqual([(m["reason"], m["never"]) for m in self.digest()[1]["without_number"]], [(why, True)])
        self.assertIn(why[0].upper() + why[1:], html.unescape(self.page()))
        self.note(name, "FAILURES.txt", "FAIL llama.cpp-gpu ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 rc=139")
        self.assertIn("exit code 139", self.missing()[0][-1])

    def test_a_row_that_is_gone_is_named(self):
        """A row that left no record and no reason, by the list of its sitting or by the run before."""
        rows = ["android litert-lm litert-community/Qwen3-0.6B native-benchmark-1024x256 backend=gpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm",
                "android llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=gpu file=Qwen3-0.6B-Q4_0.gguf an-option-of-another-checkout=1"]
        listed = "no record of it was found, although it was in the list"
        self.note(self.results.session("2026-12-09", [self.ours, self.theirs], run="0001", list={"file": "week.cells"}), "list.cells", *rows)
        self.assertEqual(self.missing(), [])
        name = self.results.session("2026-12-16", [self.ours], run="0002", list={"file": "week.cells"})
        self.note(name, "list.cells", *rows)
        self.assertEqual(self.missing(), [("llama.cpp", "GPU", "Qwen 3 0.6B", listed)])
        self.assertIn(f"nothing changed (2 comparisons with earlier runs of the same version). 1 sent row gave no number. llama.cpp with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: {listed}.", self.digest()[0])
        self.assertIn("No record of it was found, although it was in the list.", self.page())
        aside = os.path.join(self.results.path, "raw", name, "device-jsonl-flagged")
        os.makedirs(aside)
        with open(os.path.join(aside, "r1.json"), "w") as fh:
            json.dump(self.results.record("llama.cpp-gpu", "b13500", 80, 800, "2026-12-16T09:30:00Z"), fh)
        self.assertEqual(self.missing(), [("llama.cpp", "GPU", "Qwen 3 0.6B", "its runs were set aside in the folder device-jsonl-flagged")])
        self.note(name, "SKIPPED.txt", "SKIP llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=gpu reason=the phone was lost")
        self.assertEqual(self.missing(), [("llama.cpp", "GPU", "Qwen 3 0.6B", "the phone was lost")])
        # a sitting whose list nobody has any more: what the run before had a record of
        self.results.session("2026-12-22", [self.ours, self.theirs], run="0003", cells="matrices/nowhere.cells")
        self.assertEqual(self.missing(), [])
        self.results.session("2026-12-23", [self.ours], run="0004", cells="matrices/nowhere.cells")
        self.assertEqual(self.missing(), [("llama.cpp", "GPU", "Qwen 3 0.6B", "no record of it was found, although the run before had it")])
        # a second attempt at a part of that list lost nothing: it has as many rows as it expected
        self.results.session("2026-12-24", [self.ours], run="0005", cells="matrices/nowhere.cells", cells_expected=1)
        self.assertEqual(self.missing(), [])

    head = "litert-community/Qwen3-0.6B native-benchmark-1024x256"

    def lost_versions(self):
        """[(runtime, version, reason)] of the rows without a number; the text names the first one."""
        text, changes = self.digest()
        found = [(m["runtime"], m["version"], m["reason"]) for m in changes["without_number"]]
        if found:
            runtime, version, reason = found[0]
            self.assertIn(f"{' '.join(filter(None, (runtime, version)))} with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: {reason}", text)
        return found

    def test_a_new_release_that_stops_beside_the_old_one_is_named(self):
        """The old version has its number for the row, the new one has numbers for another row only."""
        old, new = (("litert-lm-gpu", version, 100, 1000) for version in ("v0.21.0", "v0.22.0"))
        other = [(*side, {"model": "Other-1B"}) for side in (old, new)]
        lines = [f"android litert-lm {row} backend=gpu file={file}{build}" for row, file in
                 ((self.head, "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"), ("litert-community/Other-1B native-benchmark-1024x256", "Other-1B_int4.litertlm"))
                 for build in ("", " engine-build=v0.22.0-pregpu beside=v0.22.0")]
        crash, listed = "the runtime stopped with an error (exit code 139)", "no record of it was found, although it was in the list"
        # by FAILURES.txt, which names no version; by SESSION.json; by the list alone
        failed = self.results.session("2026-12-01", [old, *other], run="0001")
        self.note(failed, "FAILURES.txt", *[f"FAIL litert-lm-gpu {self.head} rc=139"] * 3)
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v0.22.0", crash)])
        self.assertIn("LiteRT-LM v0.22.0<small>", self.page())
        self.note(failed, "SKIPPED.txt", *(f"SKIP {rt} org/{n}-1B native-benchmark-1024x256 backend=gpu reason=too-large" for rt in ("litert-lm", "llama.cpp") for n in "AB"))
        self.assertIn(f"1 sent row gave no number. LiteRT-LM v0.22.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: {crash}. 4 rows were skipped.", self.digest()[0])
        self.results.session("2026-12-02", [old, *other], run="0002", rows_without_number=[{"row": lines[1], "reason": "every run failed, exit code 139"}])
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v0.22.0", "every run failed, exit code 139")])
        self.note(self.results.session("2026-12-03", [old, *other], run="0003", list={"file": "week.cells"}, cells_expected=2), "list.cells", *lines)
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v0.22.0", listed)])
        # the old one stops beside the new one
        self.note(self.results.session("2026-12-04", [new, *other], run="0004", list={"file": "week.cells"}), "list.cells", *lines)
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v0.21.0", listed)])
        # both stop: the row has no number at all, one entry without a version
        both = self.results.session("2026-12-05", other, run="0005", list={"file": "week.cells"})
        self.note(both, "list.cells", *lines)
        self.note(both, "FAILURES.txt", f"FAIL litert-lm-gpu {self.head} rc=139", f"FAIL litert-lm-gpu {self.head} beside=v0.22.0 rc=139")
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", None, crash)])
        # a second attempt that gives the new one its number repairs it; one of the old version does not
        crashed = self.results.session("2026-12-06", [old, *other], run="0006", list={"file": "week.cells"})
        self.note(crashed, "list.cells", *lines)
        self.note(crashed, "FAILURES.txt", f"FAIL litert-lm-gpu {self.head} rc=139")
        self.results.session("2026-12-06", [old], run="0006", at="12:00", tag="again")
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v0.22.0", crash)])
        self.results.session("2026-12-06", [new], run="0006", at="13:00", tag="more")
        self.assertEqual(self.lost_versions(), [])
        # a line of SESSION.json without beside= is about the old one: the new one had no such row
        self.results.session("2026-12-07", other, run="0007", rows_without_number=[{"row": lines[0], "reason": "the phone was lost"}])
        self.results.session("2026-12-07", [old], run="0007", at="12:00", tag="again")
        self.assertEqual(self.lost_versions(), [])
        # no version has a number: the new one is named only where it alone was asked, by SESSION.json or by the list
        for run, asked, version in (("0008", lines[1:2], "v0.22.0"), ("0009", lines[:2], None)):
            self.results.session(f"2026-12-{run[2:]}", other, run=run, rows_without_number=[{"row": line, "reason": "the phone was lost"} for line in asked])
            self.assertEqual(self.lost_versions(), [("LiteRT-LM", version, "the phone was lost")])
        alone = self.results.session("2026-12-10", other, run="0010", list={"file": "new.cells"})
        self.note(alone, "list.cells", *lines[1:])
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v0.22.0", listed)])
        self.note(alone, "FAILURES.txt", f"FAIL litert-lm-gpu {self.head} rc=139")
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v0.22.0", crash)])

    def test_a_number_of_an_earlier_day_does_not_hide_a_crash(self):
        """Sittings without a run number: all of one week are the last run."""
        old, new = (("litert-lm-gpu", version, 100, 1000) for version in ("v0.21.0", "v0.22.0"))
        self.results.session("2026-12-18", [old], run="")
        name = self.results.session("2026-12-23", [(*new, {"model": "Other-1B"})], run="")
        self.note(name, "FAILURES.txt", f"FAIL litert-lm-gpu {self.head} rc=139")
        crash = "the runtime stopped with an error (exit code 139)"
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v0.22.0", crash)])
        # nothing ran that day: which version stopped is not known, and an earlier number says nothing about it
        name = self.results.session("2026-12-24", [self.theirs], run="")
        self.note(name, "FAILURES.txt", f"FAIL litert-lm-gpu {self.head} rc=1")
        self.assertIn(("LiteRT-LM", None, "a run of it ended with an error (exit code 1)"), self.lost_versions())
        self.results.session("2026-12-24", [new], run="", at="15:00", tag="again")
        self.assertEqual(self.lost_versions(), [])

    def test_a_number_of_an_earlier_day_stands_for_a_row_that_only_was_not_run_again(self):
        """No error, no record, nothing of the runtime that day: the number of the same week is there."""
        for day, rows in (("2026-12-22", [self.ours, self.theirs]), ("2026-12-23", [self.ours])):
            self.results.session(day, rows, run="", cells="matrices/nowhere.cells")
        self.assertEqual(self.missing(), [])

    def test_a_line_that_names_no_processor_means_the_rows_of_the_list(self):
        import records

        def arms(platform, arm, *listed, ran=(), gone=(), failed=True, **session):      # listed: a * marks a row with exclude=
            row = {"platform": platform, "model_id": "org/m", "task": "short-chat"}
            folder = types.SimpleNamespace(commands={"s": [{**row, "arm": one.rstrip("*"), "opts": {"exclude": "why"} if "*" in one else {}} for one in listed]},
                                           rows=[{**row, "campaign": "s", "runtime": one} for one in ran], sessions={"s": session})
            return news._arms(folder, "s", platform, arm, "org/m", "short-chat", failed, [(one, "org/m", "", "short-chat") for one in gone])
        self.assertEqual(arms("mac", "executorch", "executorch-xnnpack"), ["executorch-xnnpack"])
        self.assertEqual(arms("android", "litert-lm", "litert-lm-gpu", ran=["litert-lm-cpu"]), ["litert-lm-cpu", "litert-lm-gpu"])
        # the GPU's row on a Mac has no processor in its name: a number of the CPU's row is not its own
        self.assertEqual(arms("mac", "litert-lm", ran=["litert-lm-cpu"]), ["litert-lm"])
        self.assertEqual(arms("android", "litert-lm-gpu", ran=["litert-lm-cpu"]), ["litert-lm-gpu"])
        # llama.cpp: the runner names a failed GPU row in full, a skipped one never
        both = ("llama.cpp", "llama.cpp-gpu*")
        self.assertEqual([arms("android", "llama.cpp", *both, failed=failed) for failed in (True, False)], [["llama.cpp"], ["llama.cpp-gpu"]])
        # without a list: what is gone since the run before; the rows with records if every row has some, and the row was not skipped
        ran, every = ["litert-lm-cpu"], {"cells_expected": 4, "cells_with_records": 4}
        self.assertEqual(arms("android", "litert-lm", ran=ran, gone=["litert-lm-gpu"]), ["litert-lm-gpu"])
        self.assertEqual(arms("android", "litert-lm", ran=ran, **every), ran)
        self.assertEqual(arms("android", "litert-lm", ran=ran, **every, failed=False), [None])
        self.assertEqual(arms("android", "litert-lm", ran=ran, cells_expected=4, cells_with_records=3), [None])
        self.assertEqual(arms("", "mlx-swift"), [None])     # a sitting that does not say what it ran on
        self.assertEqual(records.row_of("android litert-lm org/m short-chat backend=cpu ynnpack=1 an-option-of-another-checkout=1"),
                         ("litert-lm-cpu-ynnpack", "org/m", "short-chat"))
        self.assertIsNone(records.row_of("# a comment of the list"))

    def test_a_failure_says_what_its_line_says(self):
        """The runtime stopped only where a signal ended it. A smaller code can be the bench's, and a job without a report never ran."""
        for day, (rest, why) in enumerate((("rc=139", "the runtime stopped with an error (exit code 139)"),
                                           ("exit=133", "the runtime stopped with an error (exit code 133)"), ("rc=5", "a run of it ended with an error (exit code 5)"),
                                           ("ddp=m1q-36 session=s job=j no-job-report", "the device lab gave no report of its job"),
                                           ("ddp=m1q-36 session=s job=j execution=e result=SUCCEEDED clean=0/3", "a run of it ended with an error"),
                                           ("preflight (exit 3)", "the check before the run stopped it (exit 3)")), 1):
            name = self.results.session(f"2026-12-{day:02d}", [self.theirs], run=f"{day:04d}")
            self.note(name, "FAILURES.txt", f"FAIL litert-lm-gpu {self.head} {rest}")
            self.assertEqual(self.lost_versions(), [("LiteRT-LM", None, why)])

    def test_a_version_whose_runs_all_fail_a_check_is_named(self):
        """Its records are there, so no list of failures has it, and the text said no word of it. One good run is enough for a number."""
        old, new, early = ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 100, 1000), {"protocolFlags": ["engine-timeout"]}
        why = "the runs ended early (engine-timeout (3 of 3 runs))"
        self.results.session("2026-12-02", [old, self.theirs], run="0001")
        self.assertEqual(self.lost_versions(), [])
        self.results.session("2026-12-09", [old, (*new, early), self.theirs], run="0002")
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v1.5.0", why)])
        name = self.results.session("2026-12-16", [old, (*new, early), self.theirs], run="0003")
        self.note(name, "FAILURES.txt", f"FAIL litert-lm-gpu {self.head} beside=v1.5.0 rc=139")
        self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v1.5.0", "the runtime stopped with an error (exit code 139)")], "one row, once")
        self.results.session("2026-12-23", [old, (*new, early), self.theirs], run="0004")
        self.results.session("2026-12-23", [new], run="0004", runs=1, at="15:00", tag="again")
        self.assertEqual(self.lost_versions(), [])
        # another file of the same model has a number: the text names the model, and "no number" would be false of it
        source = ("litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32_gpu.litertlm")
        self.results.session("2026-12-30", [old, (*new, early), (*new, {"source": source}), self.theirs], run="0005")
        self.assertEqual(self.lost_versions(), [])

    def failed(self):
        return [(m["runtime"], m["version"], m["failed"], m["runs"], m["exit_codes"], m["tell"]) for m in self.digest()[1]["failed_runs"]]

    def crash(self, name, version, count, code=139):
        """The first runs of a version in a sitting end like this: the record is there, without a number."""
        folder = os.path.join(self.results.path, "raw", name, "app-path-android")
        for file in sorted(os.listdir(folder)):
            with open(os.path.join(folder, file)) as fh:
                record = json.load(fh)
            if record["engineVersion"] == version and count:
                count -= 1
                record["conditions"]["exitCode"] = code
                record["metrics"] = {"memoryPeakResidentMB": 900.0, "harnessStamp": record["metrics"]["harnessStamp"]}
                with open(os.path.join(folder, file), "w") as fh:
                    json.dump(record, fh)
        self.assertEqual(count, 0)

    def test_a_new_version_that_stops_in_some_runs_is_told(self):
        """Its number is that of the run that came through, and the text said that nothing changed."""
        old, new = (("litert-lm-gpu", version, 100, 1000) for version in ("v1.4.0", "v1.5.0"))
        self.results.session("2026-12-02", [old, self.theirs], run="0001")
        self.assertEqual((self.failed(), "failed-runs" in self.page()), ([], False))
        said = "Some runs ended with an error: LiteRT-LM v1.5.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU, 2 of 3 runs (exit code 139)."
        self.crash(self.results.session("2026-12-09", [old, new, self.theirs], run="0002"), "v1.5.0", 2)
        text, changes = self.digest()
        self.assertEqual((self.failed(), changes["tell"], changes["cells"], self.lost_versions()), ([("LiteRT-LM", "v1.5.0", 2, 3, [139], True)], True, [], []))
        self.assertTrue(text.startswith(said), text)
        self.assertNotIn("othing changed", text)
        page = self.page()
        self.assertIn("<h2>Runs that ended with an error in the last run</h2>", page)
        self.assertIn("<td>2 of 3\u00a0runs (exit code 139).</td>", page)
        # the same a week later is said again, and nobody gets a message for it
        self.crash(self.results.session("2026-12-16", [old, new, self.theirs], run="0003"), "v1.5.0", 1)
        self.assertEqual((self.failed(), self.digest()[1]["tell"]), ([("LiteRT-LM", "v1.5.0", 1, 3, [139], False)], False))
        self.assertRegex(self.digest()[0], r"[Nn]o change is certain \(2 comparisons with earlier runs of the same version\)\. Cannot tell for 3 numbers of LiteRT-LM v1\.5\.0 with .*: 3 and 2 runs, 3 a side are needed\. "
                                           r"Some runs ended with an error: .*, GPU, 1 of 3 runs \(exit code 139\)\.")
        self.results.session("2026-12-23", [old, new, self.theirs], run="0004")
        self.assertEqual((self.failed(), "nothing changed" in self.digest()[0]), ([], True))
        # no run came through: that is a row without a number, and named once
        self.crash(self.results.session("2026-12-30", [old, new, self.theirs], run="0005"), "v1.5.0", 3)
        self.assertEqual((self.failed(), [v for _, v, _ in self.lost_versions()]), ([], ["v1.5.0"]))

    def test_a_failure_that_left_no_record_is_counted_where_one_row_is_meant(self):
        old, new = (("litert-lm-gpu", version, 100, 1000) for version in ("v1.4.0", "v1.5.0"))
        line = f"FAIL litert-lm-gpu {self.head}"
        for run, (rows, lines, expected) in enumerate((
                ([new], [f"{line} rc=139"] * 2, [("LiteRT-LM", "v1.5.0", 2, 5, [139], True)]),
                ([new], [f"{line} round=2", f"{line} rc=1"], []),                                        # not known to be the runtime's own end
                ([old, new], [f"{line} rc=139"], []),                                                    # whose?
                ([old, new], [f"{line} beside=v1.5.0 rc=139"], [("LiteRT-LM", "v1.5.0", 1, 4, [139], False)]),
                ([new], [f"FAIL litert-lm {self.head} backend=gpu rc=134"], [("LiteRT-LM", "v1.5.0", 1, 4, [134], False)]),
                ([new], [f"{line} ddp=m1q-36 session=s job=j execution=e result=SUCCEEDED clean=1/3"], []),      # the records say it
                ([new], [f"{line} ddp=m1q-36 session=s job=j no-job-report"], []),
                ([new], [f"FAIL litert-lm-cpu {self.head} rc=139"], []),
                ([new], [f"{line} file=another.litertlm rc=139"], []),
                ([new], [f"{line} context-tokens=2048 rc=139"], [("LiteRT-LM", "v1.5.0", 1, 4, [139], False)]),
                ([new], [f"{line} ctx=4096 rc=139"], [])), 1):
            with self.subTest(lines=lines):
                self.note(self.results.session(f"2026-12-{run:02d}", [*rows, self.theirs], run=f"{run:04d}"), "FAILURES.txt", *lines)
                self.assertEqual(self.failed(), expected)
        # a release beside the pinned one has its own lines: the others are about the pinned one, also where that left no record at all
        beside = {"beside": {"litert-lm": "v1.5.0"}}
        self.note(self.results.session("2026-12-15", [new, self.theirs], run="0015", **beside), "FAILURES.txt", *[f"{line} rc=139"] * 3)
        self.assertEqual((self.failed(), "v1.5.0" in [v for _, v, _ in self.lost_versions()]), ([], False))
        self.note(self.results.session("2026-12-16", [old, new, self.theirs], run="0016", **beside), "FAILURES.txt", f"{line} rc=139")
        self.assertEqual(self.failed(), [("LiteRT-LM", "v1.4.0", 1, 4, [139], True)])
        name = self.results.session("2026-12-18", [new, (*new, {"model": "Other-1B"}), self.theirs], run="0018")
        self.note(name, "FAILURES.txt", *[f"{line} rc=139"] * 2, "FAIL litert-lm-gpu litert-community/Other-1B native-benchmark-1024x256 rc=139")
        self.assertIn("with Other-1B on the Galaxy S26 (cloud), GPU, 1 of 4 runs (exit code 139). 1 more row had such runs.", self.digest()[0])
        # a record and a line about the same run are one
        name = self.results.session("2026-12-20", [new, self.theirs], run="0020")
        self.crash(name, "v1.5.0", 2)
        self.note(name, "FAILURES.txt", *[f"{line} rc=139"] * 2)
        self.assertEqual(self.failed(), [("LiteRT-LM", "v1.5.0", 2, 3, [139], False)])

    def test_a_lost_row_names_its_task(self):
        name = self.results.session("2026-12-02", [("litert-lm-gpu", "v1.4.0", 100, 1000), self.theirs], run="0001")
        self.note(name, "FAILURES.txt", "FAIL litert-lm-gpu litert-community/Qwen3-0.6B short-chat rc=139")
        self.assertIn("1 sent row gave no number. LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU (a short question): the runtime stopped with an error (exit code 139).",
                      self.digest()[0])

    def test_a_first_run_that_gave_nothing_says_why(self):
        name = "2026-12-02-cloud-week-m1q-36-android"
        os.makedirs(os.path.join(self.results.path, "raw", name))
        with open(os.path.join(self.results.path, "raw", name, "SESSION.json"), "w") as fh:
            json.dump({"schema": "cloud-week-session.v1", "run": "0001", "device": "m1q-36", "device_name": "Galaxy S26", "platform": "android",
                       "device_identifier": "SM-S942U1 (DDP m1q-36)", "started": "2026-12-02T09:00:00Z", "state": "partial", "rows_without_number": []}, fh)
        self.assertEqual(self.digest()[0], "No number yet: this folder has no records.\n")
        self.note(name, "FAILURES.txt", f"FAIL litert-lm-gpu {self.head} rc=139")
        self.assertEqual(self.digest()[0], "No number yet: every row was skipped or stopped. 1 sent row gave no number. LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: "
                                           "the runtime stopped with an error (exit code 139).\n")
        self.assertIn("No number yet: every row was skipped or stopped. The reasons are below.", self.page())

    def test_a_failure_without_a_processor_is_put_on_no_row_that_only_ran(self):
        """The phones' runner may write litert-lm where the record says litert-lm-cpu."""
        lost = [("LiteRT-LM", None, "Qwen 3 0.6B", "a run of it ended with an error (exit code 1)")]
        for run, expected, missing in (("0001", 1, []), ("0002", 2, lost)):
            name = self.results.session(f"2026-12-{run[2:]}", [("litert-lm-cpu", "v0.21.0", 20, 100)], run=run, cells_expected=expected, cells_with_records=1)
            self.note(name, "FAILURES.txt", *[f"litert-lm {self.head} rc=1"] * 3)
            self.assertEqual(self.missing(), missing)
        self.assertIn("LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), processor not recorded: a run of it ended with an error", self.digest()[0])
        self.assertIn(", processor not recorded</small>", self.page())
        self.note(name, "SKIPPED.txt", *(f"CELL_SKIP litert-lm {self.head} reason={why}" for why in ("too-large", "no-text")))
        self.assertEqual([m[1:2] + m[3:] for m in self.missing()], [(None, lost[0][3]), (None, "too large"), (None, "no text")])

    def test_a_skipped_row_of_a_model_that_left_the_list_is_told_no_more(self):
        rows = [f"android litert-lm {self.head} backend=gpu", "android llama.cpp ggml-org/Qwen3-4B-GGUF short-chat backend=gpu exclude=too-large"]
        gap = [("llama.cpp", "GPU", "Qwen 3 4B", "too large")]
        name = self.results.session("2026-12-22", [self.ours], run="0001", cells="week.cells", cells_expected=1)
        self.note(name, "SKIPPED.txt", "CELL_SKIP llama.cpp ggml-org/Qwen3-4B-GGUF short-chat backend=gpu reason=too-large")

        def in_a_checkout_with(*listed):
            checkout = tempfile.TemporaryDirectory()
            self.addCleanup(checkout.cleanup)
            if listed:
                with open(os.path.join(checkout.name, "week.cells"), "w") as fh:
                    fh.write("\n".join(listed) + "\n")
            with unittest.mock.patch("records.ROOT", checkout.name):
                return self.missing(), "Qwen3-4B" in self.page()
        self.assertEqual(in_a_checkout_with(), (gap, True))
        self.assertEqual(in_a_checkout_with(*rows), (gap, True))
        self.assertEqual(in_a_checkout_with(rows[0]), ([], False))
        self.note(name, "list.cells", *rows)        # the sitting's own copy of its list stands before the one of the checkout
        self.assertEqual(in_a_checkout_with(rows[0]), (gap, True))

    def test_todays_list_stands_for_an_older_sitting_only_when_it_has_as_many_rows(self):
        checkout = tempfile.TemporaryDirectory()
        self.addCleanup(checkout.cleanup)
        with open(os.path.join(checkout.name, "week.cells"), "w") as fh:
            fh.write(f"android litert-lm {self.head} backend=gpu\nandroid llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=gpu\n")
        with unittest.mock.patch("records.ROOT", checkout.name):
            self.results.session("2026-12-22", [self.ours], run="0001", cells="week.cells", cells_expected=3)
            self.assertEqual(self.missing(), [])
            self.results.session("2026-12-23", [self.ours], run="0002", cells="week.cells", cells_expected=2)
            self.assertEqual([m[0] for m in self.missing()], ["llama.cpp"])
            # nor does it hide a version that it does not know
            both = [(rt, version, 100, 1000, {"model": "Other-1B"}) for rt, version in (("litert-lm-gpu", "v0.21.0"), ("litert-lm-gpu", "v0.22.0"))]
            name = self.results.session("2026-12-24", [self.ours, self.theirs, *both], run="0003", cells="week.cells", cells_expected=2)
            self.note(name, "FAILURES.txt", f"FAIL litert-lm-gpu {self.head} rc=139")
            self.assertEqual(self.lost_versions(), [("LiteRT-LM", "v0.22.0", "the runtime stopped with an error (exit code 139)")])

    def test_a_printed_command_runs_as_printed(self):
        """A list that lies in this checkout is run again by one command on the same kind of device. For a phone of a test lab, and for
        a list that is not here, the page names the copy beside the records instead."""
        row = f"android litert-lm {self.head} backend=gpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
        own = {"device_identifier": "SM-S942U1", "phone": {"ddp": None}}
        checkout = tempfile.TemporaryDirectory()
        self.addCleanup(checkout.cleanup)
        with open(os.path.join(checkout.name, "week.cells"), "w") as fh:
            fh.write(row + "\n")
        with unittest.mock.patch("records.ROOT", checkout.name):
            self.results.session("2026-12-21", [self.ours], run="0001", tag="own", cells="week.cells", **own)
            self.assertIn("<pre>./bench matrix week.cells --platform android</pre>", self.page())
            for day, more in (("2026-12-22", {}), ("2026-12-23", own)):
                name = self.results.session(day, [self.ours], run=day[-2:], tag="list", list={"file": "week.cells" if not more else "gone.cells"}, **more)
                self.note(name, "list.cells", row)
                page = self.page()
                block = page[page.rindex("<p>The line of the list"):]
                self.assertIn(f"<p>The whole list lies beside the records: <code>raw/{name}/list.cells</code>.</p>", page)
                self.assertEqual(page.count("./bench matrix"), 1 if not more else 0, block[:400])

    def test_each_number_has_the_command_that_says_where_its_time_goes(self):
        """The finished ./bench profile line under a number names the row of that number, and stands under none that it cannot run."""
        import shlex
        import subprocess
        self.results.session("2026-12-22", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("litert-lm-cpu", "v0.21.0", 20, 100), ("llama.cpp", "b13368", 18, 90),
                                            ("llama.cpp-gpu", "b13368", 90, 900)], run="0001")
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 21, 100, {"task": "short-chat"})], run="0002", tag="own", phone={"ddp": None},
                             device_identifier="SM-S942U1")
        self.results.session("2026-12-23", [("litert-lm-gpu", "main-5dcf06020", 90, 900, {"model": "Other-1B"})], run="0003")
        named, page = [], self.page()
        self.assertIn("main-5dcf06020", page)              # nobody else can get that build: its row has no line
        for block in page.split("<h4>")[1:]:
            command = re.search(r"<pre>(\./bench profile [^<]*)</pre>", block)
            if not command:
                continue
            said = subprocess.run([sys.executable, *shlex.split(html.unescape(command[1])), "--dry-run"], cwd=records.ROOT, capture_output=True, text=True)
            row = re.search(r"^The row: .+ (\S+) (\S+) (\S+) (\S+) ctx2048$", said.stdout, re.M)
            self.assertTrue(row, said.stdout + said.stderr)
            self.assertIn(f"File: <code>{row[3]}</code> from <code>{row[2]}</code>", block)
            self.assertEqual("LiteRT-LM" if row[1].startswith("litert") else "llama.cpp", block.split()[0])
            named.append((row[1], row[4], "--ddp m1q-36" in block))
        self.assertEqual(sorted(named), [("litert-lm-cpu", self.head.split()[1], True), ("litert-lm-cpu", "short-chat", False),
                                         ("litert-lm-gpu", self.head.split()[1], True), ("llama.cpp", self.head.split()[1], True)])

    def test_a_copy_beside_the_records_is_told_by_its_rows(self):
        """A list from outside the checkout is named by its copy: another name in every sitting, or list.cells alone in all of them."""
        row, other = (f"android litert-lm {self.head} backend={backend}" for backend in ("gpu", "cpu"))

        def run(number, day, named, **lists):
            for tag, rows in lists.items():
                name = f"{day}-cloud-{tag}-m1q-36-android"
                self.assertEqual(self.results.session(day, [self.ours], run=number, tag=tag, cells=named.format(name)), name)
                self.note(name, "list.cells", *rows)
            return [(m["list"], m["seen_in_run"]) for m in self.digest()[1]["absent"]]
        for week, named in enumerate(("results/raw/{}/list.cells", "list.cells")):
            days, numbers = [f"2026-12-{7 * week + n:02d}" for n in range(1, 7)], [f"{6 * week + n:04d}" for n in range(1, 7)]
            with self.subTest(named):
                run(numbers[0], days[0], named, one=[row], two=[row, other])
                self.assertEqual(run(numbers[1], days[1], named, one=["# another comment", row], two=[row, other]), [])
                lost = named.format(f"{days[1]}-cloud-two-m1q-36-android")
                self.assertEqual(run(numbers[2], days[2], named, one=[row]), [(lost, numbers[1])])
                # it ran with one row more, then in another order: not missing
                run(numbers[3], days[3], named, one=[row], two=[row, other])
                self.assertEqual(run(numbers[4], days[4], named, one=[row], two=[row, other, f"{other} cooldown=60"]), [])
                self.assertEqual(run(numbers[5], days[5], named, one=[row], two=[f"{other} cooldown=60", other, row]), [])

    def test_a_phone_that_the_run_before_had_is_missed(self):
        other = {"device": "p10-36", "device_name": "Pixel 10", "device_identifier": "GLBW0 (DDP p10-36)", "list": {"file": "p10.cells"}, "tag": "other"}

        def run(number, day, *lists, **more):
            for name in lists:
                self.results.session(day, [self.ours], run=number, **(other if name == "p10.cells" else {"list": {"file": name}}), **more)
            text, changes = self.digest()
            return [(m["device_name"], m["list"], m["seen_in_run"], m["seen_on"]) for m in changes["absent"]], text
        run("0001", "2026-12-03", "s26.cells", "p10.cells")
        self.assertEqual(run("0002", "2026-12-10", "s26.cells", "p10.cells")[0], [])
        # a look at a new release measures one phone, and misses none
        self.assertEqual(run("llama.cpp-b13600", "2026-12-15", "p10.cells")[0], [])
        run("0090", "2026-12-16", "s26.cells", admitted=False, reason="the phone was warm")      # does not count: not the run before
        found, text = run("0003", "2026-12-17", "s26.cells")
        line = "Nothing yet in this run from the Pixel 10 (cloud), unlike the run of 10 December 2026."
        self.assertEqual(found, [("Pixel 10", "p10.cells", "0002", "2026-12-10")])
        self.assertIn(line, text)
        self.assertIn(f"<h2>No number in the last run</h2><p>{line}</p>", self.page())
        # a first try has a list of its own: it is not the week's run
        self.assertEqual(run("0004", "2026-12-18", "first.cells", at="08:00")[0], [])
        # said once: the run before did not have the phone either
        self.assertEqual(run("0005", "2026-12-24", "s26.cells")[0], [])
        self.assertEqual(run("", "2026-12-30", "s26.cells")[0], [])
        # a SESSION.json without a start cannot be put in order, and does not stop the page
        name = self.results.session("2026-12-31", [self.ours], run="0006")
        with open(os.path.join(self.results.path, "raw", name, "SESSION.json"), "w") as fh:
            json.dump({"schema": "cloud-week-session.v1", "run": "0006", "device": "m1q-36", "list": {"file": "s26.cells"}}, fh)
        self.assertEqual(self.digest()[1]["absent"], [])

    def test_a_failure_that_a_second_attempt_repaired_is_no_missing_number(self):
        name = self.results.session("2026-12-23", [self.ours], run="0001")
        self.note(name, "FAILURES.txt", "FAIL llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=gpu rc=137 round=1")
        self.assertEqual(self.missing(), [("llama.cpp", "GPU", "Qwen 3 0.6B", "the runtime stopped with an error (exit code 137)")])
        self.assertIn("No number in the last run", self.page())
        self.results.session("2026-12-23", [self.theirs], run="0001", at="12:00", tag="again")
        self.assertEqual(self.missing(), [])
        self.assertNotIn("No number in the last run", self.page())

    def test_a_cut_night_keeps_its_reason_until_a_night_that_counts_finished_it(self):
        row = "android llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=gpu"
        self.results.session("2026-12-23", [self.ours], run="0001", interrupted=True, rows_without_number=[{"row": row, "reason": "the night was cut"}])
        lost = [("llama.cpp", "GPU", "Qwen 3 0.6B", "the night was cut")]
        self.assertEqual(self.missing(), lost)
        for hour, counts in (("12:00", {"admitted": False, "reason": "the phone was warm"}), ("15:00", {})):
            self.results.session("2026-12-23", [self.ours], run="0001", at=hour, tag=f"rest-{hour[:2]}", jobs=[{"state": "failed", "rows": [row]}], **counts)
            self.assertEqual(self.missing(), lost if counts else [])

    def test_runs_that_do_not_count_are_not_called_unmeasured(self):
        short = [("litert-lm-cpu", "v0.21.0", 30, 100, {"task": "native-benchmark-20x128"}), ("llama.cpp", "b13500", 35, 50, {"task": "native-benchmark-20x128"})]
        self.results.session("2026-12-22", short, run="0001")
        self.assertIn("There is no measurement with exactly 1,024 tokens in, 256 tokens out here yet.", self.page())
        late = {"protocolFlags": ["engine-timeout"]}
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100, late), ("llama.cpp", "b13500", 25, 50, late), *short], run="0002")
        page = self.page()
        self.assertNotIn("There is no measurement", page)
        self.assertIn("With exactly 1,024 tokens in, 256 tokens out, 3\u00a0runs of LiteRT-LM were made here, the last on 23 December 2026. "
                      "None counts: the runs ended early (engine-timeout", page)
        self.subject = ()
        self.assertIn("256 tokens out, 6\u00a0runs were made here, the last on 23 December 2026. None counts: ", self.page(*self.subject))

    def test_the_change_that_is_named_is_the_subjects_own(self):
        """Half the speed of the subject on another day is told before 9 % of another runtime side by side."""
        for n in range(5):
            self.results.session(f"2026-11-{n * 7 + 1:02d}", [("litert-lm-gpu", "v1.4.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)], run=f"{n + 1:04d}")
        self.results.session("2026-12-16", [("litert-lm-gpu", "v1.5.0", 50, 500), ("llama.cpp-gpu", "b13500", 80, 800)], run="0005", tag="first")
        self.results.session("2026-12-23", [("litert-lm-gpu", "v1.5.0", 50, 500), ("llama.cpp-gpu", "b13500", 80, 800), ("llama.cpp-gpu", "b13900", 73, 800)], run="0006")
        text = self.digest()[0]
        self.assertRegex(text, r"(?m)^Lower: LiteRT-LM (decode|prompt speed) with Qwen 3 0\.6B .* 50 % lower, not confirmed side by side yet\.")
        self.assertIn("2 more numbers got worse (LiteRT-LM 1, llama.cpp 1).", text)

    def test_an_empty_cell_does_not_say_why_nobody_measured_it(self):
        """A runtime that crashed in an earlier run has no record, like one that was never in a list: the page cannot tell them apart."""
        name = self.results.session("2026-12-16", [self.ours, (*self.ours, {"model": "Other-1B"}), (*self.theirs, {"model": "Other-1B"})], run="0001")
        self.note(name, "FAILURES.txt", "FAIL llama.cpp-gpu ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 rc=139")
        self.results.session("2026-12-23", [self.ours], run="0002")
        page = self.page()
        self.assertIn("No run of llama.cpp with this model and task could be used.", page)
        self.assertNotIn("not in the list", page)

    def test_how_two_versions_met_is_said_as_it_was(self):
        """Two sessions of one day are no two days, and a clock that moved in both of them stood neither higher nor lower."""
        for n in range(5):
            self.results.session(f"2026-11-{n * 7 + 1:02d}", [("litert-lm-gpu", "v1.4.0", 100, 1000)], run=f"{n + 1:04d}")
        self.results.session("2026-12-16", [("litert-lm-gpu", "v1.5.0", 80, 1000)], run="0005", tag="first")
        self.results.session("2026-12-23", [("litert-lm-gpu", "v1.4.0", 100, 1000)], run="0006", at="05:00")
        self.results.session("2026-12-23", [("litert-lm-gpu", "v1.5.0", 80, 1000)], run="0007", at="19:00", tag="late")
        self.assertEqual([c["measured"] for c in self.digest()[1]["cells"]], ["on one day, not side by side"])
        page = self.page()
        self.assertIn("measured on one day, but not side by side", page)
        self.assertNotIn("measured on different days;", page)
        starts = [{"policy0": {"start": mhz, "min": mhz, "hw": 3600.0, "cpus": "0-5"}} for mhz in (3600.0, 3240.0, 3600.0)]
        for day, version, run in (("2026-12-24", "v1.4.0", "0008"), ("2026-12-31", "v1.5.0", "0009")):
            self.results.session(day, [("litert-lm-cpu", version, 20, 100, {"each": [(20, 100, clock) for clock in starts]})], run=run)
        self.assertIn("the phone's CPU clock moved from run to run in both sessions.", self.digest()[0])

    def test_a_speed_that_stands_in_the_records_is_not_called_absent(self):
        """The runs hold a speed, and none of them is of the kind that the number is read from: the reason says which kind."""
        text = {"task": "long-context-1024-gen256"}
        absent = "The records do not have this number"
        self.results.session("2026-12-16", [("litert-lm-gpu", "v0.21.0", 100, 1000, text)], run="0001", runs=2)
        page = self.page()
        self.assertIn("Only later runs gave a number, and the page reads it from the first run after a start here.", page)
        self.assertNotIn(absent, page)
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000, {"cold": True, "launchFirstEver": True, **text})], run="0002", runs=1)
        page = self.page()
        self.assertIn("every launch compiled its GPU programs first", page)       # the number stands, with these words
        self.assertNotIn(absent, page)
        built = next(r for r in records.read(self.results.path).rows if r["first_ever"] == "True")
        self.assertEqual("the only run with a number does not count: it was the first run after an install", standings.run_kind_words([built], "decode_tps", "cold"))
        # the other way round on a Mac, whose numbers are those of later runs
        run = {**records.read(self.results.path).rows[0], "platform": "mac", "cold_run": "True", "first_ever": ""}
        self.assertIn("only a first run after a start gave a number", standings.run_kind_words([run], "decode_tps", "warm"))

    def test_the_text_is_not_shown_where_the_log_is_public(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        before = os.environ.get("CI")
        os.environ["CI"] = "true"
        self.addCleanup(lambda: os.environ.update({"CI": before} if before is not None else {}))
        self.assertNotIn("LiteRT-LM", self.run_command("digest", "--print")[1])
        os.environ.pop("CI")
        self.assertIn("LiteRT-LM", self.run_command("digest", "--print")[1])

    def test_the_runs_of_a_comparison_are_told_by_its_own_report(self):
        name = self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100), ("llama.cpp", "b13368", 20, 100)])
        self.note(name, "compare.json", "{}")
        count = len(glob.glob(os.path.join(self.results.path, "raw", name, "app-path-android", "*.json")))
        for command in ("page", "digest"):
            code, said = self.run_command(command)
            self.assertEqual((code, sum(x.startswith("bench: ") for x in said.splitlines())), (2, 1), said)
            self.assertIn(f"{self.results.path} holds {count} records of ./bench compare. What they say: `./bench compare --report {self.results.path}`.", said)
        self.assertFalse(os.path.exists(os.path.join(self.results.path, "page")))
        self.results.path, whole = os.path.join(self.results.path, "raw", name), self.results.path      # the comparison's folder itself
        self.assertEqual(self.run_command("page")[0], 2)
        self.results.path = os.path.join(whole, "my copy")      # somebody can take the printed line as it is
        shutil.copytree(os.path.join(whole, "raw", name), self.results.path)
        self.assertIn(f"`./bench compare --report '{self.results.path}'`", self.run_command("page")[1])
        shutil.rmtree(self.results.path)
        self.results.path = whole
        self.results.session("2026-12-24", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        code, said = self.run_command("page")
        self.assertEqual((code, "1 folder of ./bench compare left out" in said), (0, True), said)

    def test_a_ynnpack_comparison_leaves_the_page_as_it_is(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        before = self.page()
        name = self.results.session("2026-12-24", [("litert-lm-cpu", "v0.21.0", 50, 100)], run="0002")
        self.note(name, "compare.json", '{"purpose": "ynnpack-onoff"}')
        self.note(name, "FAILURES.txt", "litert-lm-gpu example/m native-benchmark-1024x256 rc=137\n")
        self.assertEqual(self.page(), before)

    def test_a_stray_file_beside_a_comparison_is_no_run(self):
        raw = os.path.join(self.results.path, "raw")
        folder = os.path.join(raw, "2026-12-23-compare-x-mac")
        os.makedirs(folder)
        self.note(folder, "compare.json", "{}")
        self.note(raw, "notes.txt", "mine")
        for name in ("page", "digest"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(history.main([name, "--results", self.results.path]), 2)
            self.assertIn("is from ./bench compare and holds no record", err.getvalue())
        self.note(raw, "runs.jsonl", "")        # a file of this kind can hold runs of a list
        self.assertEqual(records.only_comparisons(self.results.path), [])

    def test_the_first_line_counts_the_cases_with_an_order(self):
        for day, theirs, count in ((16, 40, "1 of 1 case"), (23, 100, "0 of 1 case")):
            self.results.session(f"2026-12-{day}", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13368", theirs, theirs * 10)], run=f"{day:04d}")
            for subject in ((), self.subject):
                said = io.StringIO()
                with contextlib.redirect_stdout(said), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(history.main(["page", *subject, "--results", self.results.path]), 0)

    def test_a_long_command_says_how_far_it_is(self):
        out = io.StringIO()
        with unittest.mock.patch.multiple(history.Progress, FIRST=0.01, NEXT=0.01), contextlib.redirect_stderr(out):
            with history.Progress() as say:
                say("read 1 of 2 folders")
                while out.getvalue().count("read 1 of 2") < 2:
                    time.sleep(0.01)
                say("writing the page")
                while "writing" not in out.getvalue():
                    time.sleep(0.01)
        self.assertRegex(out.getvalue(), r"^bench: (begun|read 1 of 2 folders) \(0 s\)\n")
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        told = []
        records.read(self.results.path, told.append)
        self.assertIn("of 1 of 1 folders", told[-2])

    def test_a_clone_without_the_records_names_the_line_that_brings_them(self):
        def git(*args, cwd):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)

        def command(name, *more):
            out = io.StringIO()
            with unittest.mock.patch.object(records, "ROOT", small), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                return history.main([name, *more]), out.getvalue()
        for day, run in (("2026-12-16", "0001"), ("2026-12-23", "0002")):
            self.results.session(day, [("litert-lm-cpu", "v0.21.0", 20, 100)], run=run)
        full = os.path.dirname(self.results.path)
        small, line = os.path.join(full, "small"), "git sparse-checkout disable"
        os.makedirs(os.path.join(self.results.path, "summary"))
        with open(os.path.join(self.results.path, "summary", "device-runs.csv"), "w") as fh:
            fh.write("source\n")
        os.makedirs(os.path.join(full, "ops", "dashboard-v1"))
        with open(os.path.join(full, "ops", "dashboard-v1", "schedule.json"), "w") as fh:
            json.dump({"cells": "matrices/none.cells", "devices": {}}, fh)
        git("init", "-q", cwd=full)
        git("add", "results", "ops", cwd=full)
        git("commit", "-q", "-m", "x", cwd=full)
        git("clone", "-q", "--sparse", full, small, cwd=full)
        for left_out in (["!/results/raw/"], ["!/results/", *(f"/{folder}/" for folder in asked.STORED)]):       # the README's clone, and the cloud week's
            git("sparse-checkout", "set", "--no-cone", "/*", *left_out, cwd=small)
            for name in ("page", "digest"):
                code, said = command(name)
                self.assertEqual((code, f"`{line}` first" in said, len(said.splitlines())), (2, True, 1), said)
            # the same after a ./bench compare in it, whose records are then the only ones
            own = os.path.join(small, "results", "raw", "2026-12-23-compare-x-mac")
            os.makedirs(own)
            self.note(own, "compare.json", "{}")
            code, said = command("page")
            self.assertEqual((code, line in said, "is from ./bench compare and holds no record" in said), (2, True, True), said)
            shutil.rmtree(os.path.join(small, "results", "raw"))
        # somebody's own folder without records is no matter of the clone
        os.makedirs(os.path.join(full, "mine"))
        code, said = command("page", "--results", os.path.join(full, "mine"))
        self.assertEqual((code, line in said, "has no raw/ folder" in said), (2, False, True), said)
        # one folder fetched: both work on it and say that it is not everything
        git("sparse-checkout", "add", "/results/raw/2026-12-23-cloud-week-m1q-36-android/", cwd=small)
        for fetched, said_so in ((1, True), (2, False)):
            self.assertEqual(len(os.listdir(os.path.join(small, "results", "raw"))), fetched)
            for name in ("page", "digest"):
                code, said = command(name)
                self.assertEqual((code, "leaves out records" in said and line in said), (0, said_so), said)
            git(*line.split()[1:], cwd=small)

    # ---------------------------------------------------------------- the share of the memory's bandwidth under a reply speed

    def test_a_reply_speed_stands_with_its_share_of_the_bandwidth(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 100.0, 1000.0), ("llama.cpp", "b13500", 25.0, 50.0)], run="0001")
        page = self.page()
        with open(os.path.join(records.ROOT, "devices", "memory-bandwidth.json")) as fh:
            gbps = json.load(fh)["devices"]["SM-S942U1 (DDP m1q-36)"]["gbps"]
        with open(os.path.join(records.ROOT, "models", "artifact-bytes.json")) as fh:
            found = [e for e in json.load(fh)["artifacts"] if e["arm"] == "litert-lm-cpu" and e["model_id"] == FILES["litert-lm"][0]
                     and e.get("platform") in (None, "", "android") and FILES["litert-lm"][1] in (e.get("files") or [])]
        entry = max(found, key=lambda e: e.get("since") or "")
        share = 100.0 * (entry.get("streamed_bytes") or entry["bytes"]) / (gbps * 1e9) * 100
        about = html.unescape(page.split("<h2>About these tables</h2>")[1])
        self.assertEqual(page.count("How much of the memory's bandwidth") + html.unescape(page).count("How much of the memory's bandwidth"), 1)
        self.assertRegex(about, rf"<b>Qwen3-0.6B</b>, Galaxy S26, CPU, 1,024 tokens in, 256 tokens out: LiteRT-LM ~{share:.1f}%")
        self.assertEqual(about.count("Far below 100\u00a0%, a speed may still get faster"), 1)

    def test_a_speed_without_a_share_has_nothing_at_it_and_one_line_below_says_why(self):
        nbsp = "\u00a0"
        for phone, model, said in (
                (PHONE, "Made-Up-1B", "The size of the model file here is not recorded"),
                (PHONE, "Qwen4-35B-A3B", "A mixture-of-experts model reads only a part of its file for one token"),
                ({"modelIdentifier": "Pixel 8a", "ddp": None}, "", "The memory bandwidth of some devices here is not known"),
                ({"modelIdentifier": "Pixel 8a", "ddp": None}, "Made-Up-1B", "The memory bandwidth of some devices here is not known")):
            with self.subTest(said=said, model=model):
                self.setUp()
                self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 20.0, 200.0, {"model": model} if model else {})],
                                     run="0001", phone=phone)
                page = html.unescape(self.page()).replace(nbsp, " ")
                self.assertIn(said, page)
                self.assertNotIn("How much of the memory's bandwidth a decode speed uses</h3><ul><li>An estimate", page)
                self.assertNotIn("<small></small>", page)
                if "some devices" in said:     # no size of a file helps there, so no count of them stands beside it
                    self.assertNotIn("size of the model file", page)
                # no head that explains a share where no share stands
                self.assertNotIn("Far below 100 %", page)

    def test_the_line_below_a_table_counts_the_files_whose_size_is_recorded(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 100.0, 1000.0),
                                            ("litert-lm-cpu", "v0.21.0", 100.0, 1000.0, {"model": "Made-Up-1B"})], run="0001")
        page = html.unescape(self.page())
        self.assertIn("is recorded for 1 of the 2 files here; a speed of another file stands without one.", page)
        self.assertIn("How much of the memory's bandwidth a decode speed uses", page)

    def test_the_line_below_a_table_without_any_recorded_size_says_so(self):
        notes = page_module.Notes()
        for name in ("one", "two"):
            notes.size((name, name), False)
        self.assertIn("is not recorded for any of the 2 files here, so their speeds stand without one.", notes.share_line())

    def test_a_helper_models_speed_has_no_share_and_is_not_counted_as_a_missing_size(self):
        notes = page_module.Notes()
        point = {"arm": "litert-lm-cpu-drafter-on", "model_id": FILES["litert-lm"][0], "platform": "android",
                 "file": FILES["litert-lm"][1], "captured": "2026-12-23", "sitting": "s", "task": "short-chat",
                 "decode_tps": 100.0, "device": "SM-S942U1 (DDP m1q-36)", "sha256": ""}
        with unittest.mock.patch.object(page_module, "share_of_rows", return_value=None):
            self.assertEqual(page_module.share_of_bandwidth(point, notes), "")
        self.assertEqual(notes.share_line(), "With a helper model one pass over the file gives several tokens, "
                                             "so those speeds say nothing of the bandwidth.")


    # ---------------------------------------------------------------- the first lines: the rows of the first screen

    def first_lines(self, rows, subject=None):
        """What the first lines say of this list: {speed: [{words: rows} of each place, then of all, the marked rows, {word: rows} proven]}. self.more: the lines of
        a speed after these; self.last: those at the end, with the names of the rows without a comparison."""
        with unittest.mock.patch.object(first_screen, "listed", lambda root=None: rows):
            lines = first_screen.lines(news.compute(records.read(self.results.path), subject))
        blocks = [block.splitlines() for block in re.split(r"\n(?! )", "\n".join(lines))]
        self.last, self.more, out = blocks.pop(), {}, {}
        self.assertEqual(self.last[0], "These lines count the runs stored in this repository.")
        for speed, (head, *said) in zip(("reply speed", "prompt speed"), blocks):
            self.assertEqual(head, f"{subject or 'LiteRT-LM'}, {speed}, 1,024 tokens in, 256 tokens out. Each row is read by the rule that colours the tables:")
            found = [match.groups() for line in said if (match := re.match(r"  (?:.*, |All )(\d+) rows?: (.*)$", line))]
            counts = [{words: int(n) for words, n in re.findall(r"([a-z][a-z' ]*) (\d+)", words)} for _, words in found]
            for (rows_there, _), count in zip(found, counts):
                self.assertEqual(sum(count.values()), int(rows_there), said)
            self.assertEqual([int(found[-1][0]), sum(int(n) for n, _ in found[:-1])], [len(rows)] * 2, said)
            marked, orders, *self.more[speed] = said[len(found):]
            out[speed] = [*counts, int(re.fullmatch(r"  Rows in which a note \(※\) says that an order is not proven: (\d+)", marked)[1]),
                          {word: int(n) for word, n in re.findall(r"(ahead|behind|about the same) in (\d+)", orders)}]
            self.assertTrue(orders.startswith("  Proven orders only, against every other runtime of a row: "), orders)
        self.assertEqual(list(out), ["reply speed", "prompt speed"])
        return out

    PHONE_ROW = dict(platform="android", device="SM-S942U1 (DDP m1q-36)", processor="GPU", model="Qwen 3 0.6B")

    def test_a_test_repository_never_supplies_the_front_number(self):
        repo = "mlboydaisuke/gemma-4-E4B-it-litert-lm-rope-composite"
        name = "another-name.litertlm"
        stock = "litert-community/gemma-4-E4B-it"
        self.results.session("2026-12-23", [
            ("litert-lm-gpu", "v0.21.0", 300, 1500, {"source": (repo, name), "sha": "a" * 64}),
            ("litert-lm-gpu", "v0.21.0", 100, 1000, {"source": (stock, "ordinary.litertlm"), "sha": "b" * 64})], run="0001")
        data = news.compute(records.read(self.results.path))
        row, = next(iter(data["tables"].values()))
        self.assertEqual(row["cells"]["LiteRT-LM"]["file"], "ordinary.litertlm")
        other, = row["fold"]
        point = other["cells"]["LiteRT-LM"]["current"]
        self.assertEqual(point["decode_tps"], 300)
        with unittest.mock.patch.object(judge, "_not_public", side_effect=lambda a: public_files.TEST_FILE if public_files.test_file(a["model_id"]) else ""):
            self.assertIn(public_files.TEST_FILE, page_module.render(data))
        self.fresh()
        self.results.session("2026-12-23", [
            ("litert-lm-gpu", "v0.21.0", 300, 1500, {"source": (repo, name), "sha": "a" * 64}),
            ("llama.cpp-gpu", "b13368", 60, 1000, {"model": "Gemma-4-E4B"})], run="0001")
        data = news.compute(records.read(self.results.path))
        row, = next(iter(data["tables"].values()))
        self.assertFalse(row["cells"]["LiteRT-LM"]["current"]["decode_tps"])
        other, = row["fold"]
        self.assertEqual(len(other["cells"]), 2)
        self.assertIn("Other files of these models", page_module.render(data))

    def test_an_unpublished_file_keeps_its_number_and_its_note(self):
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0001")
        with unittest.mock.patch.object(judge, "_not_public", return_value=judge.public_files.NOT_PUBLISHED):
            row, = next(iter(news.compute(records.read(self.results.path))["tables"].values()))
            self.assertFalse(row["eligible"])
            point = row["cells"]["LiteRT-LM"]["current"]
            self.assertEqual(point["decode_tps"], 100)
            self.assertIn(judge.public_files.NOT_PUBLISHED, judge.file_notes("android", point["arm"], point["a"]))
            self.assertFalse(row["fold"])

    def by_hand(self):
        """The phone of these records is a machine that this bench does not measure regularly."""
        patch = unittest.mock.patch.object(judge, "measured_regularly", return_value=False)
        patch.start()
        self.addCleanup(patch.stop)

    ONE_ROW = {"LiteRT-LM": ("litert-lm-cpu", "v0.21.0"), "llama.cpp": ("llama.cpp", "b13368"), "ExecuTorch": ("executorch", "v1.5.1")}

    def days_of(self, *days):
        """days: (day of December, {runtime: speed, or (speed, its options)}, options of the session), each set in turns on a phone's CPU -> (the data, its one row,
        {runtime: (reply speed, day)} as the row shows them)."""
        for day, speeds, *more in days:
            rows = []
            for name, speed in speeds.items():
                speed, options = speed if isinstance(speed, tuple) else (speed, {})
                arm, version = self.ONE_ROW[name]
                rows.append((arm, options.get("version", version), speed, 10 * speed, {k: v for k, v in options.items() if k != "version"}))
            self.results.session(f"2026-12-{day:02d}", rows, run=f"{day:04d}", **(more[0] if more else {}))
        data = news.compute(records.read(self.results.path))
        row, = next(iter(data["tables"].values()))
        shown = {rt: (line["stands"] or line)["current"] for rt, line in row["cells"].items()}
        return data, row, {rt: (round(p["decode_tps"], 1), int(p["captured"][-2:])) for rt, p in shown.items()}

    @staticmethod
    def to_run(data):
        return [(one[0], other[0], why) for *_, one, other, why in standings.apart(data)]

    def test_the_numbers_of_a_row_come_from_one_set_of_runs(self):
        """On day 20 LiteRT-LM ran alone and slower. In turns the two are level, and no colour may say another thing."""
        data, row, shown = self.days_of((10, {"LiteRT-LM": 62, "llama.cpp": 62.5}), (20, {"LiteRT-LM": 40}))
        self.assertEqual(shown, {"LiteRT-LM": (62, 10), "llama.cpp": (62.5, 10)})
        self.assertEqual(row["apart"], [])
        self.assertEqual(standings.marks(row, "decode_tps").marks, {"LiteRT-LM": "best", "llama.cpp": "best"})
        # the newer number stays below, with its day, and asks for another run, for it is too far away
        page = page_module.render(data)
        self.assertIn("LiteRT-LM: the numbers of this row are of 10 December 2026, from the set of runs that has llama.cpp too. The set of 20 December 2026 "
                      "(<code>2026-12-20-cloud-week-m1q-36-android</code>) gave prompt speed 396 tok/s, decode 40.0 tok/s, first token", page)
        self.assertIn("too far from the decode and prompt speed of this row", page)
        self.assertEqual(self.to_run(data), [("LiteRT-LM", "llama.cpp", standings.FAR_FROM_ITSELF)])
        for said in ("20 Dec", "40.0"):
            self.assertIn(said, page.partition("All measurements of this file")[2])

    def test_a_number_that_leaves_the_row_near_the_other_asks_for_nothing(self):
        data, _, shown = self.days_of((10, {"LiteRT-LM": 62, "llama.cpp": 62.5}), (20, {"LiteRT-LM": 61}))
        self.assertEqual(shown["LiteRT-LM"], (62, 10))
        self.assertEqual(self.to_run(data), [])
        self.assertNotIn("another run in turns", page_module.render(data))

    def test_what_the_last_run_did_is_told_of_its_own_number(self):
        """The row shows day 10. The fall of day 20 is news all the same."""
        data, _, shown = self.days_of((10, {"LiteRT-LM": 62, "llama.cpp": 62.5}), (20, {"LiteRT-LM": 40}))
        self.assertEqual(shown["LiteRT-LM"][1], 10)
        told = [c for kind in ("new", "open", "still", "few") for c in data["changes"][kind] if c["runtime"] == "LiteRT-LM" and c["metric"] == "decode_tps"]
        self.assertEqual([round(c["value"]) for c in told], [40])

    def test_a_row_starts_from_the_set_with_litert_lm_and_the_fastest_other_runtime(self):
        """No set has all three. ExecuTorch ran beside LiteRT-LM on day 14, and that set is newer than the one with the fastest runtime."""
        data, row, shown = self.days_of((10, {"LiteRT-LM": 60, "llama.cpp": 80}), (14, {"LiteRT-LM": 58, "ExecuTorch": 30}), (20, {"LiteRT-LM": 50}), (24, {"ExecuTorch": 25}))
        self.assertEqual(shown, {"LiteRT-LM": (60, 10), "llama.cpp": (80, 10), "ExecuTorch": (30, 14)})
        self.assertEqual({frozenset(pair[:2]): pair[2] for pair in row["apart"]},
                         {frozenset(("LiteRT-LM", "ExecuTorch")): True, frozenset(("llama.cpp", "ExecuTorch")): False})
        # ExecuTorch's number is of a set of which the row shows no other number. The words and the next run name who ran there.
        self.assertIn("ExecuTorch: the numbers of this row are of 14 December 2026, from the set of runs that has LiteRT-LM too. The set of 24 December 2026", page_module.render(data))
        self.assertIn(("ExecuTorch", "LiteRT-LM", standings.FAR_FROM_ITSELF), self.to_run(data))

    def test_the_newest_set_with_every_runtime_gives_the_row(self):
        both = {"LiteRT-LM": 60, "llama.cpp": 80, "ExecuTorch": 30}
        _, row, shown = self.days_of((8, both), (12, {k: v + 1 for k, v in both.items()}), (16, {"LiteRT-LM": 64, "llama.cpp": 84}), (20, {"ExecuTorch": 20}))
        self.assertEqual(shown, {"LiteRT-LM": (61, 12), "llama.cpp": (81, 12), "ExecuTorch": (31, 12)})
        self.assertEqual(row["apart"], [])

    def test_a_runtime_in_no_set_with_the_others_keeps_its_number(self):
        data, _, shown = self.days_of((10, {"LiteRT-LM": 60, "llama.cpp": 80}), (18, {"ExecuTorch": 30}), (20, {"LiteRT-LM": 50}))
        self.assertEqual(shown, {"LiteRT-LM": (60, 10), "llama.cpp": (80, 10), "ExecuTorch": (30, 18)})
        self.assertEqual(sorted(sorted(x[:2]) for x in self.to_run(data) if x[2] == standings.NO_COMMON_SET), [["ExecuTorch", "LiteRT-LM"], ["ExecuTorch", "llama.cpp"]])

    def test_a_row_without_litert_lm_starts_from_the_two_fastest(self):
        with unittest.mock.patch.dict(self.ONE_ROW, {"ONNX": ("onnxruntime-genai-cpu", "onnxruntime-genai 0.17.0")}):
            _, _, shown = self.days_of((10, {"ONNX": 50, "llama.cpp": 80}), (14, {"llama.cpp": 78, "ExecuTorch": 30}), (20, {"llama.cpp": 60}))
        self.assertEqual({rt.split(" (")[0]: v for rt, v in shown.items()}, {"ONNX Runtime": (50, 10), "llama.cpp": (80, 10), "ExecuTorch": (30, 14)})

    def test_two_numbers_without_a_set_in_common_say_so(self):
        data, row, shown = self.days_of((10, {"LiteRT-LM": 60}), (20, {"llama.cpp": 80}))
        self.assertEqual(shown, {"LiteRT-LM": (60, 10), "llama.cpp": (80, 20)})
        self.assertEqual(self.to_run(data), [("LiteRT-LM", "llama.cpp", standings.NO_COMMON_SET)])
        self.assertIsNone(standings.stands(row, "llama.cpp", "decode_tps")[0])
        found = standings.visible_marks(row, "decode_tps")
        self.assertEqual(found.marks, {"llama.cpp": "best"})
        self.assertIn("measured on different days", {pair[0] for pair in (found.note, found.days) if pair})
        # another reason for the whole row does not hide the days
        noted = found._replace(note=("not timed in the same state", "not timed in the same state"))
        with unittest.mock.patch.object(standings, "marks", return_value=noted):
            self.assertEqual(standings.visible_marks(row, "decode_tps").days[0], "measured on different days")
            self.assertIn("measured on different days", page_module.render(data))

    def test_a_new_version_alone_keeps_the_front(self):
        """No set has the new version and another runtime. The others still come from one set."""
        _, row, shown = self.days_of((10, {"LiteRT-LM": (70, {"version": "v0.20.0"}), "llama.cpp": 80, "ExecuTorch": 30}), (18, {"llama.cpp": 60}), (20, {"LiteRT-LM": 50}))
        self.assertEqual(row["cells"]["LiteRT-LM"]["current"]["engine"], "v0.21.0")
        self.assertEqual(shown, {"LiteRT-LM": (50, 20), "llama.cpp": (80, 10), "ExecuTorch": (30, 10)})

    def test_a_withdrawn_set_gives_no_row(self):
        gone = {"admitted": False, "withdrawn": {"day": "2026-12-24", "why": "the phone lay on a heater", "before": {"admitted": True}}}
        both = {"LiteRT-LM": 60, "llama.cpp": 80}
        _, _, shown = self.days_of((10, both), (14, {"LiteRT-LM": 30, "llama.cpp": 90}, gone), (20, {"LiteRT-LM": 50}))
        self.assertEqual(shown, {"LiteRT-LM": (60, 10), "llama.cpp": (80, 10)})

    def test_a_number_that_was_measured_again_for_a_reason_does_not_come_back(self):
        """On day 14 the phone held LiteRT-LM's clock down. Its number of day 20 replaced that one."""
        low = {"policy0": {"start": 3600.0, "min": 1800.0, "hw": 3600.0, "cpus": "0-5"}}
        held = {"LiteRT-LM": (30, {"each": [(30, 300, low)] * 3, "protocolFlags": ["cpu-capped"]}), "llama.cpp": 80}
        data, _, shown = self.days_of((14, held), (20, {"LiteRT-LM": 50}))
        self.assertEqual(shown, {"LiteRT-LM": (50, 20), "llama.cpp": (80, 14)})
        self.assertEqual(self.to_run(data), [("LiteRT-LM", "llama.cpp", standings.NO_COMMON_SET)])
        self.fresh()
        _, _, shown = self.days_of((10, {"LiteRT-LM": 60, "llama.cpp": 82}), (14, held), (20, {"LiteRT-LM": 50}))
        self.assertEqual(shown, {"LiteRT-LM": (60, 10), "llama.cpp": (82, 10)})

    def test_a_set_that_is_older_than_the_page_shows_gives_no_row(self):
        """The set with both is nine weeks older than the last run. A row with a number of this week is never called old by it."""
        self.results.session("2026-10-18", [("litert-lm-cpu", "v0.21.0", 60, 600), ("llama.cpp", "b13368", 80, 800)], run="0001")
        data, _, shown = self.days_of((20, {"LiteRT-LM": 50}))
        self.assertEqual(shown, {"LiteRT-LM": (50, 20), "llama.cpp": (80, 18)})
        self.assertEqual(self.to_run(data), [("LiteRT-LM", "llama.cpp", standings.NO_COMMON_SET)])
        self.assertNotIn("last measured more than 8 weeks before the last run", page_module.render(data))
        self.fresh()
        self.results.session("2026-10-26", [("litert-lm-cpu", "v0.21.0", 60, 600), ("llama.cpp", "b13368", 80, 800)], run="0001")
        self.assertEqual(self.days_of((20, {"LiteRT-LM": 50}))[2], {"LiteRT-LM": (60, 26), "llama.cpp": (80, 26)})

    def test_a_file_that_waits_for_its_week_moves_no_other_number(self):
        """On a Mac the shorter file comes to the front at once. Its older set holds the other runtimes too, but they keep the numbers of the newest week. A number after the week gives way to it."""
        others = ("mlx-swift", -20), ("llama.cpp", -30)
        self.of_mac("20", False, (self.OTHER, 6), ("mlx-swift", -22), ("llama.cpp", -33))
        self.of_mac("23", True, (self.MINE, 0), *others)
        row, file = self.front()
        self.assertEqual(file, self.OTHER)
        self.assertEqual({rt: line["current"]["captured"][-2:] for rt, line in row["cells"].items()}, {"LiteRT-LM": "20", "MLX (Swift package)": "23", "llama.cpp": "23"})
        self.assertEqual(row["apart"], [])
        self.fresh()
        self.of_mac("23", True, (self.MINE, 0), *others)
        self.of_mac("25", False, ("mlx-swift", -10))
        row, file = self.front()
        self.assertEqual({rt: line["current"]["captured"][-2:] for rt, line in row["cells"].items()}, dict.fromkeys(row["cells"], "23"))

    def test_a_set_with_single_launches_gives_no_row(self):
        _, _, shown = self.days_of((10, {"LiteRT-LM": 60, "llama.cpp": 80}), (14, {"LiteRT-LM": 30, "llama.cpp": 90}, {"runs": 1}), (20, {"LiteRT-LM": 50}))
        self.assertEqual(shown, {"LiteRT-LM": (60, 10), "llama.cpp": (80, 10)})

    def test_the_rows_below_take_one_set_of_runs_too(self):
        """Two sizes of file: the 8-bit row lies in the fold, and its two numbers stand side by side there."""
        files = {bits: {arm: (f"fixture/{arm}-{bits}", f"model-{bits}.{end}") for arm, end in (("litert-lm-cpu", "litertlm"), ("llama.cpp", "gguf"))} for bits in ("int4", "int8")}
        def rows(bits, *speeds):
            return [(arm, version, speed, 10 * speed, {"source": files[bits][arm], "bits": bits, "sha": ("a" if bits == "int4" else "b") * 63 + str(n)})
                    for n, (speed, (arm, version)) in enumerate(zip(speeds, list(self.ONE_ROW.values())[:2])) if speed]
        with unittest.mock.patch.object(standings, "model_name", lambda *a: "Qwen 3 0.6B"):
            self.results.session("2026-12-10", rows("int4", 60, 80) + rows("int8", 40, 50), run="0001")
            self.results.session("2026-12-20", rows("int8", 30, None), run="0002")
            row, = next(iter(news.compute(records.read(self.results.path))["tables"].values()))
        below, = [old for old in row["fold"] if len(old["cells"]) == 2]
        self.assertEqual({rt: round(line["current"]["decode_tps"]) for rt, line in below["cells"].items()}, {"LiteRT-LM": 40, "llama.cpp": 50})

    def test_the_check_counts_the_pairs_and_names_the_files_to_run(self):
        import row_sets
        data, *_ = self.days_of((10, {"LiteRT-LM": 60, "llama.cpp": 80}), (14, {"LiteRT-LM": 58, "ExecuTorch": 30}), (20, {"LiteRT-LM": 40}))
        self.assertEqual(row_sets.check(data), "Pairs of two runtimes whose numbers are of two sets of runs: 2; of them without a set in common: 1. "
                                               "Numbers below a row that lie too far from the row's own: 1.")
        found = [(line[3], line[7], line[-1]) for line in row_sets.pairs(data)]
        self.assertEqual({(frozenset(x[:2]), x[2]) for x in found}, {(frozenset(("llama.cpp", "ExecuTorch")), standings.NO_COMMON_SET), (frozenset(("LiteRT-LM", "llama.cpp")), standings.FAR_FROM_ITSELF)})

    def test_a_row_with_numbers_of_two_days_says_so_of_every_build(self):
        """A build without a release is in no choice of a set, but its number stands in the row and has a colour."""
        self.results.session("2026-12-10", [("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0001")
        self.results.session("2026-12-14", [("llama.cpp-gpu", "main-abc", 80, 800)], run="0002")
        data = news.compute(records.read(self.results.path))
        row, = next(iter(data["tables"].values()))
        self.assertEqual((row["eligible"], row["apart"]), ({"LiteRT-LM"}, []))
        for metric in ("decode_tps", "prefill_tps"):
            found = standings.visible_marks(row, metric)
            self.assertEqual([pair[0] for pair in (found.note, found.days) if pair], ["measured on different days"])
        page = page_module.render(data)
        self.assertIn("※ measured on different days: Qwen3-0.6B", page)
        self.assertNotIn("※ measured in different sets of runs", page)
        # a table that shows one of the two has nothing to say
        self.assertIsNone(standings.visible_marks(row, "decode_tps", ["LiteRT-LM"]).days)

    def test_a_set_of_runs_past_midnight_is_no_two_days(self):
        self.results.session("2026-12-10", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13368", 80, 800)], run="0001")
        row, = next(iter(news.compute(records.read(self.results.path))["tables"].values()))
        ours, theirs = (row["cells"][rt]["current"] for rt in ("LiteRT-LM", "llama.cpp"))
        theirs["captured"] = "2026-12-11"
        self.assertEqual((ours["sitting"], standings.two_days(row, "decode_tps")), (theirs["sitting"], []))
        theirs["sitting"] = "another set"
        self.assertEqual(sorted(standings.two_days(row, "decode_tps")), ["LiteRT-LM", "llama.cpp"])

    def test_a_folded_row_with_numbers_of_two_days_says_so(self):
        files = {bits: {arm: (f"fixture/{arm}-{bits}", f"model-{bits}.{end}") for arm, end in (("litert-lm-gpu", "litertlm"), ("llama.cpp-gpu", "gguf"))} for bits in ("int4", "int8")}
        def one(bits, arm, version, speed):
            return arm, version, speed, 10 * speed, {"source": files[bits][arm], "bits": bits, "sha": ("a" if bits == "int4" else "b") * 63 + str(len(arm) % 10)}
        with unittest.mock.patch.object(standings, "model_name", lambda *a: "Qwen 3 0.6B"):
            self.results.session("2026-12-10", [one("int8", "litert-lm-gpu", "v0.21.0", 40)], run="0001")
            self.results.session("2026-12-14", [one("int8", "llama.cpp-gpu", "b13368", 50)], run="0002")
            self.results.session("2026-12-20", [one("int4", "litert-lm-gpu", "v0.21.0", 90), one("int4", "llama.cpp-gpu", "b13368", 80)], run="0003")
            row, = next(iter(news.compute(records.read(self.results.path))["tables"].values()))
        below, = [old for old in row["fold"] if len(old["cells"]) == 2]
        found = standings.visible_marks(standings.now(below), "decode_tps")
        self.assertIn("measured on different days", [pair[0] for pair in (found.note, found.days) if pair])
        found = standings.visible_marks(standings.now(row), "decode_tps")
        self.assertNotIn("measured on different days", [pair[0] for pair in (found.note, found.days) if pair])

    def sets_of_a_mac(self, *sets):
        """sets: (day of December, how many cores other programs took, (runtime, version, speed, is it LiteRT-LM's older way?) ...) -> (the data, {runtime: day of its number in the row})."""
        arms, mlx = {"LiteRT-LM": "litert-lm", "llama.cpp": "llama.cpp", "MLX": "mlx-swift"}, unittest.mock.patch.dict(FILES, {"mlx-swift": ("Qwen/Qwen3-0.6B-MLX-4bit", "", "int4")})
        for n, (day, cores, *rows) in enumerate(sets):
            rows = [
                (arms[name], version, speed, 10 * speed, {"busyCoresBeforeLaunch": cores, **({} if older or name != "LiteRT-LM" else {"way": judge.prompt_clock.ONE_ENGINE})})
                for name, version, speed, older in rows]
            with mlx:
                self.results.session(f"2026-12-{day}", rows, run=f"{n:04d}", tag=f"set{n}", platform="mac", device="m4max", phone={"modelIdentifier": "Mac16,9", "systemName": "macOS", "ddp": None})
        data = news.compute(records.read(self.results.path))
        row, = next(iter(data["tables"].values()))
        return data, {rt.split(" (")[0]: int((line["stands"] or line)["current"]["captured"][-2:]) for rt, line in row["cells"].items()}

    LITERT, LLAMA, MLX = ("LiteRT-LM", "v0.21.0", 100, False), ("llama.cpp", "b13500", 60, False), ("MLX", "v1.0.0", 90, False)

    def test_the_line_below_a_row_names_what_keeps_the_newer_set_out(self):
        """The newer set has every runtime of the row, too. It ran one of them in the older way."""
        data, days = self.sets_of_a_mac(("20", 0, self.LITERT, self.LLAMA), ("22", 0, (*self.LITERT[:3], True), self.LLAMA))
        self.assertEqual(days, {"LiteRT-LM": 20, "llama.cpp": 20})
        self.assertIn("The row does not take its numbers from there: LiteRT-LM ran there in an older way than today&#x27;s programs do.</p>", page_module.render(data))
        self.fresh()
        data, days = self.sets_of_a_mac(("20", 0, self.LITERT, self.LLAMA), ("22", 0, self.LLAMA))
        self.assertEqual(days, {"LiteRT-LM": 20, "llama.cpp": 20})
        self.assertIn("from there: LiteRT-LM gave no number there with the file and the release of this row.</p>", page_module.render(data))

    def test_the_line_below_a_row_whose_number_stands_alone_in_its_set(self):
        """No other runtime of the row ran in the set of runs that gives llama.cpp's number."""
        data, _ = self.sets_of_a_mac(("20", 0, self.LITERT, self.LLAMA), ("22", 0, (*self.LITERT[:3], True), self.LLAMA))
        row, = next(iter(data["tables"].values()))
        other = row["cells"]["LiteRT-LM"]
        (other["stands"] or other)["every"] = []
        text = page_module.left_block(row)
        self.assertIn("llama.cpp: the numbers of this row are of 20 December 2026, from a set of runs with no other runtime of this row. The set of 22 December 2026", text)

    def test_a_set_that_is_out_says_what_its_runtime_did_there(self):
        """The words come from the test that keeps the set out."""
        self.sets_of_a_mac(("18", 0, ("LiteRT-LM", "v0.20.0", 99, False)), ("20", 0, self.LITERT), ("22", 0, (*self.LITERT[:3], True)))
        self.results.session("2026-12-23", [("litert-lm", "v0.21.0", 100, 1000, {"way": judge.prompt_clock.ONE_ENGINE})], run="0009", tag="short", runs=1, platform="mac",
                             device="m4max", phone={"modelIdentifier": "Mac16,9", "systemName": "macOS", "ddp": None})
        line, = news.compute(records.read(self.results.path))["lines"]
        front = next(p for p in line["every"] if p["captured"] == "2026-12-20")
        sets, out = judge._stand_ins(front, line["every"], "")
        self.assertEqual([p["captured"] for p in sets.values()], ["2026-12-20"])
        self.assertEqual({folder[8:10]: why for folder, why in out.items()}, {"18": "ran another release there", "22": judge.OLDER_WAY,
                                                                             "23": "made fewer launches or passes there than a number takes"})

    def test_a_newer_quiet_set_with_the_two_leaders_goes_before_an_older_busy_one_with_all(self):
        """The quiet set lacks the third runtime. That one keeps its number of the busy set, the only one it has."""
        every = self.LITERT, self.LLAMA, self.MLX
        for busy, newer, want in ((2.3, 0, 22), (2.3, 2.3, 20), (0, 0, 20), (0.9, 0, 20)):      # from one core on a set is busy here
            with self.subTest(older=busy, newer=newer):
                self.fresh()
                _, days = self.sets_of_a_mac(("20", busy, *every), ("22", newer, self.LITERT, self.MLX))
                self.assertEqual(days, {"LiteRT-LM": want, "MLX": want, "llama.cpp": 20})
        self.fresh()        # a quiet set without one of the two leaders is no base
        _, days = self.sets_of_a_mac(("20", 2.3, *every), ("22", 0, self.LITERT, self.LLAMA))
        self.assertEqual({rt: days[rt] for rt in ("LiteRT-LM", "MLX")}, {"LiteRT-LM": 20, "MLX": 20})
        self.fresh()        # the newest set is a busy one with the two alone: the line below the row says why it gives no number
        data, days = self.sets_of_a_mac(("20", 2.3, *every), ("22", 0, self.LITERT, self.MLX), ("24", 2.3, self.LITERT, self.MLX))
        self.assertEqual(days, {"LiteRT-LM": 22, "MLX": 22, "llama.cpp": 20})
        self.assertEqual(page_module.render(data).count("from there: other programs ran beside it.</p>"), 2)

    def test_an_older_quiet_set_never_takes_the_place_of_a_newer_busy_one(self):
        every, two = (self.LITERT, self.LLAMA, self.MLX), (self.LITERT, self.MLX)
        for name, older, newer, more in (("each has every runtime", every, every, ()), ("the quiet one has the two leaders alone", two, every, ()),
                                         ("no set has every runtime", two, two, (("18", 0, self.LLAMA),)), ("a third set ran one of them alone", every, every, (("24", 0, self.LITERT),))):
            with self.subTest(name):
                self.fresh()
                _, days = self.sets_of_a_mac(("20", 0, *older), ("22", 2.3, *newer), *more)
                self.assertEqual({rt: days[rt] for rt in ("LiteRT-LM", "MLX")}, {"LiteRT-LM": 22, "MLX": 22})
                self.assertEqual(days["llama.cpp"], 18 if newer == two else 22)

    def test_the_page_says_by_what_the_other_runtime_is_the_fastest(self):
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        self.assertIn("LiteRT-LM and the fastest other runtime by reply speed", self.page())

    def test_the_function_reads_plain_points(self):
        """Another page can ask it with points of its own. It changes none of them."""
        data, *_ = self.days_of((10, {"LiteRT-LM": 60, "llama.cpp": 80}), (20, {"LiteRT-LM": 50}))
        keys = ("sitting", "engine", "time", "captured", "arm", "decode_tps", "rows", "a")
        lines = {line["runtime"]: [{k: p[k] for k in keys} for p in line["every"]] for line in data["lines"]}
        before = {rt: [p["sitting"] for p in points] for rt, points in lines.items()}
        found = judge.one_set("android", HEAD, {rt: (points[-1], points) for rt, points in lines.items()})
        self.assertEqual({rt: p["sitting"][:10] for rt, p in found.points.items()}, dict.fromkeys(lines, "2026-12-10"))
        self.assertEqual((found.apart, {rt: [p["sitting"] for p in points] for rt, points in lines.items()}), ([], before))
        found = judge.one_set("android", HEAD, {rt: (points[-1], points) for rt, points in lines.items()}, since="2026-12-11")
        self.assertEqual({rt: p["sitting"][:10] for rt, p in found.points.items()}, {"LiteRT-LM": "2026-12-20", "llama.cpp": "2026-12-10"})

    def two_files(self, first="b13368", second="b13369", model="LFM3-1.7B", speeds=(86.3, 54.7), arm="llama.cpp-gpu", task=LONG):
        self.results.session("2026-12-23", [
            (arm, version, speed, 1000, {"model": model, "bits": bits, "sha": letter * 64, "task": task, "cold": True})
            for version, speed, bits, letter in ((first, speeds[0], "int4", "a"), (second, speeds[1], "int8", "b"))], run="0001")
        lines, last, *_ = news.judged_lines(records.read(self.results.path))
        standings.mark_newest(lines, last)
        return sorted(lines, key=lambda x: x["current"]["sha256"])

    def test_one_content_uses_its_last_run_then_its_newest_line(self):
        fast, slow = self.two_files(model="Qwen3.5-0.8B", speeds=(137, 107))
        fast["current"].update(sha256=slow["current"]["sha256"], time="2026-12-20", sitting="old")
        for last, want in ((set(), slow), ({"old"}, fast)):
            self.assertIs(judge.front_file("ios", LONG, [fast, slow], set(), asked.identity, last=last)[0], want)

    def test_a_release_beats_a_build_and_only_builds_keep_the_former_cell(self):
        fast, slow = self.two_files("between-releases", "v0.21.0", "Qwen3-0.6B", (122, 33.1), "litert-lm-cpu", "short-chat")
        self.assertIs(judge.front_file("android", "short-chat", [fast, slow], set(), asked.identity)[0], slow)
        slow["current"]["engine"] = "between-releases"
        slow["current"]["time"] = "2026-12-24"
        for x in (fast, slow):
            x["runtime"] = "LiteRT-LM (YNNPACK)"
            x["current"]["bits"]["class"] = 4
        rows, = standings.build_rows([fast, slow], set()).values()
        self.assertFalse(rows[0]["eligible"])
        self.assertEqual(rows[0]["cells"]["LiteRT-LM (YNNPACK)"]["current"]["decode_tps"], 33.1)

    def test_an_earlier_release_can_win_on_the_sum_of_both_times(self):
        self.by_hand()
        fast, slow = self.two_files()
        self.assertIs(judge.front_file("ios", LONG, [fast, slow], set(), asked.identity)[0], fast)
        fast["current"]["a"]["ttft"] = 10000
        self.assertIs(judge.front_file("ios", LONG, [fast, slow], set(), asked.identity)[0], slow)

    def test_a_number_of_an_older_release_leads_only_where_it_is_5_percent_shorter(self):
        self.by_hand()
        patch = self.pinned()
        patch.start()
        self.addCleanup(patch.stop)
        for first, second, arm in (("b13368", "b13369", "llama.cpp-gpu"), ("v0.19.0", "v0.21.0", "litert-lm-gpu"), ("v1.5.1", "v1.6.0", "executorch")):
            for speeds, older in (((86.3, 84), False), ((86.3, 54.7), True)):
                for one, leads in ((first, older), (second, True)):     # in one release the smaller sum leads, however near the two are
                    self.fresh()
                    fast, slow = self.two_files(one, second, arm=arm, speeds=speeds)
                    self.assertIs(judge.front_file("ios", LONG, [fast, slow], set(), asked.identity)[0], fast if leads else slow, (arm, one, speeds))
                    # an order reads the file in front: here as two files of one size
                    rows = {i: (arm, dict(x["current"]["a"], quant="int4", model_file=f"{i}.file", warm=x["current"]["decode_tps"])) for i, x in enumerate((fast, slow))}
                    with unittest.mock.patch.object(judge, "_not_public", return_value=""):
                        read = judge.read_files("ios", LONG, rows, runs={})
                    self.assertEqual([bool(read[i][1].get("other_file")) for i in (0, 1)], [not leads, leads], (arm, one, speeds))
                    self.assertEqual("with a number of an older release" in read[0][1].get("other_file", ""), not leads)
        names = {1: "a", 2: "b", 3: "c"}.get
        self.assertEqual(judge.leading({1: 95, 2: 100, 3: 99}, {1: "b9999", 2: "b13683", 3: "b13368"}, names), 1)
        self.assertEqual(judge.leading({1: 96, 2: 100, 3: 99}, {1: "b9999", 2: "b13683", 3: "b13368"}, names), 2)
        self.assertEqual(judge.leading({1: 1, 2: 100, 3: 99}, {1: "b9999", 2: "b13683", 3: "b13368"}, names, regular=True), 2)
        # ONNX Runtime's name holds two programs: the release is the one that the bench starts
        onnx = "onnxruntime-genai 0.{} + onnxruntime 1.{}.0".format
        self.assertEqual(judge.leading({1: 99, 2: 100}, {1: onnx("17.0", 31), 2: onnx("17.1", 30)}, names), 2)
        self.assertEqual(judge.leading({1: 50, 2: 100}, {1: onnx("9.0", 31), 2: onnx("17.1", 30)}, names, regular=True), 2)
        self.assertTrue(judge.older_release(onnx("9.0", 31), onnx("17.1", 30)))
        self.assertTrue(judge.older_release("litertlm-android:0.9.0", "litertlm-android:0.12.0"))
        self.assertIsNone(judge.version_key(onnx("17.1", 30)))      # everything else reads the name as before
        # one that is only tried beside the pinned release counts where there is no other
        self.assertEqual(judge.leading({1: 90, 2: 100}, {1: "b13642", 2: "b13368"}, names, tried={1}), 2)
        self.assertEqual(judge.leading({1: 100, 2: 90}, {1: "b13642", 2: "b13368"}, names, regular=True, tried={1}), 2)
        self.assertEqual(judge.leading({1: 90, 2: 100}, {1: "b13642", 2: "b13642"}, names, tried={1, 2}), 1)

    def test_the_laptops_programs_have_the_numbers_of_their_releases(self):
        for engine, want in (("b11721-win-cpu-x64", (11721,)), ("b11721-win-cuda-13.4-x64", (11721,)), ("b13368-win-vulkan-x64", (13368,)), ("b11469-snapdragon", (11469,)),
                             ("b13368", (13368,)), ("v0.21.0", (0, 21, 0)), ("head-lm2ef6baeb", None), ("b13368-win-made-up", None), ("", None), (None, None)):
            self.assertEqual(judge.version_key(engine), want, engine)
        names = {1: "a", 2: "b"}.get
        self.assertEqual(judge.leading({1: 99, 2: 100}, {1: "b11721-win-vulkan-x64", 2: "b13368-win-vulkan-x64"}, names), 2)
        for one, other, same in (("b13368-win-cpu-x64", "b13368-win-vulkan-x64", False), ("b13368-win-cpu-x64", "b13368-snapdragon", False),
                                 ("b13368", "b13368-snapdragon", True), ("b13368-win-cpu-x64", "b13368-win-cpu-x64", True)):
            self.assertTrue(standings.same_version(one, other))
            self.assertEqual(news._one_name(one, other), same)      # the line of the new versions names each program

    def test_the_orders_read_the_file_in_front_of_a_machine_with_rounds(self):
        fast, slow = self.two_files("v0.19.0", "v0.21.0", arm="litert-lm-gpu")      # 38 % shorter
        rows = {i: ("litert-lm-gpu", dict(x["current"]["a"], quant="int4", model_file=f"{i}.file", warm=x["current"]["decode_tps"])) for i, x in enumerate((fast, slow))}
        with unittest.mock.patch.object(judge, "_not_public", return_value=""):
            for regular in (True, False):
                with unittest.mock.patch.object(judge, "measured_regularly", return_value=regular):
                    self.assertIs(judge.front_file("ios", LONG, [fast, slow], set(), asked.identity)[0], slow if regular else fast)
                    read = judge.read_files("ios", LONG, rows, runs={})
                    self.assertEqual([bool(read[i][1].get("other_file")) for i in (0, 1)], [regular, not regular])

    def waits(self, *args):
        """(the exit code, the lines) of scripts/front_files.py over this folder, and the first row of its page."""
        folder = records.read(self.results.path)
        self.data = news.compute(folder)
        out = io.StringIO()
        with unittest.mock.patch.object(front_files.records, "read", return_value=folder), \
                unittest.mock.patch.object(front_files, "left_out_records", return_value=[]), \
                unittest.mock.patch.object(front_files.news, "compute", return_value=self.data), contextlib.redirect_stdout(out):
            code = front_files.main(args)
        return code, out.getvalue().splitlines()

    def test_the_schedule_says_which_machines_have_rounds(self):
        for device, want in (("SM-S942Q", True), ("SM-S942U1 (DDP m1q-36)", True), ("iPhone19,2", True), ("Mac16,9", True),
                             ("Stealth 16 AI+ B3WI (Core Ultra 9 386H / RTX 5080 Laptop)", True), ("AMD Ryzen 7 5800X 8-Core Processor", True),
                             ("iPhone18,1", False), ("SM-S942U1", False), ("a phone that nobody named", False)):
            self.assertEqual(judge.measured_regularly(device), want, device)
        hand = {"identifier": "by hand", "auto": False}
        with unittest.mock.patch.object(judge, "_scheduled", return_value=[hand, dict(hand, identifier="its own rounds", own_rounds=True)]):
            self.assertEqual([judge.measured_regularly.__wrapped__(device) for device in ("by hand", "its own rounds")], [False, True])

    def test_a_faster_file_of_an_older_release_waits_for_a_run_where_a_machine_has_rounds(self):
        repo = FILES["litert-lm"][0]

        def run(day, version, *rows, week="0001"):
            self.results.session(day, [*(("litert-lm-gpu", version, speed, 10 * speed, {"source": (repo, f"{name}_int4.litertlm"), "sha": name[0] * 64})
                                         for name, speed in rows), ("llama.cpp-gpu", "b13368", 50, 900)], run=week)

        def ran():
            code, lines = self.waits("--week")
            row, = next(iter(self.data["tables"].values()))
            return row["cells"]["LiteRT-LM"]["file"], code, lines[1].partition("waiting for a run: ")[2]
        sentence = "<p>A faster file (aold_int4.litertlm) waits. It ran only with v0.19.0.</p>"
        run("2026-11-24", "v0.19.0", ("aold", 160), ("bnew", 120), week="0001")
        self.assertEqual(ran(), ("aold_int4.litertlm", 0, "0"))
        self.assertNotIn("ran only with", page_module.render(self.data))
        run("2026-12-03", "v0.21.0", ("bnew", 100), week="0002")        # the new release made it slower, and the old number is 38 % shorter
        where = f"Qwen 3 0.6B, LiteRT-LM, {HEAD}, SM-S942U1 (DDP m1q-36): aold_int4.litertlm (ran only with v0.19.0, waits since "
        self.assertEqual(ran(), ("bnew_int4.litertlm", 0, f"1; {where}0 rounds)"))
        row, = next(iter(self.data["tables"].values()))
        self.assertFalse(row["cells"]["LiteRT-LM"]["current"]["a"].get("other_file"))       # the orders read the file in front
        self.assertIn(sentence, page_module.render(self.data))
        self.assertNotIn("Not measured regularly here", page_module.render(self.data))
        wait, = row["waiting"]["LiteRT-LM"]
        with unittest.mock.patch.dict(row["waiting"], {"LiteRT-LM": [(*wait[:3], "ran with v0.21.0 and gave no number there")]}):
            self.assertIn("waits. It ran with v0.21.0 and gave no number there.</p>", page_module.render(self.data))
        self.assertEqual(self.waits("--waiting"), (0, [
            "device\truntime\tmodel\tfile\ttask\tran with\tin front\tseconds\tfront seconds",
            f"SM-S942U1 (DDP m1q-36)\tlitert-lm-gpu\tQwen 3 0.6B\taold_int4.litertlm\t{HEAD}\tv0.19.0\tv0.21.0\t2.8914\t4.6263"]))      # the first token was not timed: 1.83 reply steps
        below, = [x for x in self.data["tables"].popitem()[1][0]["older"] if x["runtime"] == "LiteRT-LM"]
        self.assertEqual((below["current"]["engine"], round(below["current"]["decode_tps"])), ("v0.19.0", 160))      # in the fold, with its number
        run("2026-12-13", "v0.21.0", ("bnew", 101), week="0003")
        self.assertEqual(ran()[1:], (0, f"1; {where}0 rounds)"))        # the week that has begun does not count
        run("2026-12-14", "v0.21.0", ("bnew", 101), week="0004")
        self.assertEqual(ran()[1:], (0, f"1; {where}1 round)"))
        run("2026-12-22", "v0.21.1", ("bnew", 101), week="0005")        # a release more, and the file waits on
        self.assertEqual(ran()[1:], (1, f"1; {where}2 rounds)"))
        with unittest.mock.patch.object(judge, "measured_regularly", return_value=False):
            code, lines = self.waits("--week")
            self.assertEqual((code, lines[1]), (0, "A faster number of an older release: on machines without rounds: 1, waiting for a run: 0; "
                                                   f"Qwen 3 0.6B, LiteRT-LM, {HEAD}, SM-S942U1 (DDP m1q-36): aold_int4.litertlm (v0.19.0)"))
            row, = next(iter(self.data["tables"].values()))
            self.assertTrue(standings.older(row["cells"]["LiteRT-LM"]))
            self.assertEqual(standings.stands(dict(row, against="LiteRT-LM"), "llama.cpp", "decode_tps"), (None, []))       # no order
            page = page_module.render(self.data)
            self.assertIn("Not measured regularly here: Galaxy S26 (cloud phone m1q-36). A faster number of an older release can stay in front there, with ※.", page)
            self.assertNotIn("ran only with", page)
        run("2026-12-23", "v0.21.1", ("aold", 90), week="0005")         # it ran, and the new release made it slower too
        self.assertEqual(ran(), ("bnew_int4.litertlm", 0, "0"))
        self.assertEqual(self.waits("--waiting")[1][1:], [])

    def test_a_file_that_ran_only_with_a_release_on_trial_waits_for_the_one_in_use(self):
        repo = FILES["litert-lm"][0]

        def run(day, *rows, week):
            self.results.session(day, [*(("litert-lm-gpu", version, speed, 10 * speed, {"source": (repo, f"{name}_int4.litertlm"), "sha": name[0] * 64})
                                         for name, version, speed in rows), ("llama.cpp-gpu", "b13368", 50, 900)], run=week)
        run("2026-12-01", ("aold", "v0.21.0", 100), ("bnew", "v0.22.0", 160), ("aold", "v0.22.0", 100), week="0001")
        with self.pinned("v0.22.0"):
            for regular in (True, False):
                with unittest.mock.patch.object(judge, "measured_regularly", return_value=regular):
                    code, lines = self.waits("--week")
                    self.assertEqual((code, lines[1].partition("lease: ")[2]), (0, f"on machines without rounds: 0, waiting for a run: 1; Qwen 3 0.6B, LiteRT-LM, {HEAD}, "
                                                                                   "SM-S942U1 (DDP m1q-36): bnew_int4.litertlm (ran only with v0.22.0, waits since 0 rounds)"))
                    row, = next(iter(self.data["tables"].values()))
                    line = row["cells"]["LiteRT-LM"]
                    self.assertEqual((line["file"], (line["stands"] or line)["current"]["engine"], (line["stands"] or line)["current"]["a"].get("other_file")), ("aold_int4.litertlm", "v0.21.0", None))
                    below, = row["older"]
                    marked = judge.read_files("android", HEAD, {i: standings._asked((x["stands"] or x)["current"]) for i, x in enumerate((line, below))}, runs={})
                    self.assertEqual(["tried beside the pinned one" in marked[i][1].get("other_file", "") for i in (0, 1)], [False, True])
            for day, week in (("2026-12-08", "0002"), ("2026-12-15", "0003"), ("2026-12-22", "0004")):
                run(day, ("aold", "v0.21.0", 100), week=week)
            self.assertEqual(self.waits("--week")[0], 1)
        with self.pinned():         # the pin moves: now it is the newest release, and leads
            self.waits("--week")
            row, = next(iter(self.data["tables"].values()))
            self.assertEqual((row["cells"]["LiteRT-LM"]["file"], row["waiting"]), ("bnew_int4.litertlm", {}))

    def test_a_file_waits_from_the_day_on_which_the_front_became_slower(self):
        repo = FILES["litert-lm"][0]
        for n, (day, version, rows) in enumerate((("2026-11-10", "v0.19.0", (("aold", 100),)), ("2026-11-17", "v0.20.0", (("bnew", 120),)),
                                                  ("2026-11-24", "v0.20.0", (("bnew", 120),)), ("2026-12-01", "v0.20.0", (("bnew", 120),)),
                                                  ("2026-12-08", "v0.21.0", (("bnew", 90),)))):
            self.results.session(day, [("litert-lm-gpu", version, speed, 10 * speed, {"source": (repo, f"{name}_int4.litertlm"), "sha": name[0] * 64})
                                       for name, speed in rows], run=f"{n:04d}")
        self.assertIn("aold_int4.litertlm (ran only with v0.19.0, waits since 0 rounds)", self.waits("--week")[1][1])

    def test_the_rows_of_the_waiting_files_have_the_build_of_the_front_row(self):
        repo = FILES["litert-lm"][0]
        self.results.session("2026-12-01", [("litert-lm-gpu", "v0.19.0", 160, 1600, {"source": (repo, "aold.litertlm"), "sha": "a" * 64})], run="0001")
        self.results.session("2026-12-08", [("litert-lm-gpu", "v0.21.0", 100, 1000, {"source": (repo, "bnew.litertlm"), "sha": "b" * 64})], run="0002")
        line = f"android litert-lm {repo} {HEAD} backend=gpu"
        for n, (old, new, build) in enumerate((
                ("engine-build=v0.19.0-pregpu beside=v0.19.0-pregpu ", "engine-build=v0.21.0-pregpu ", " engine-build=v0.21.0-pregpu"),
                ("engine-build=v0.19.0-pregpu ", "", ""), ("", "engine-build=v0.21.0-pregpu ", " engine-build=v0.21.0-pregpu"))):
            lists = os.path.join(self.results.path, f"made-up-{n}.cells")
            with open(lists, "w") as fh:
                fh.write(f"{line} {old}file=aold.litertlm runs=5\n{line} {new}file=bnew.litertlm\n")
            with unittest.mock.patch.object(front_files.remeasure, "listed_lines", lambda records, folder: records._cells(lists, "made-up.cells")):
                code, rows = self.waits("--cells", "s26-ddp")
            self.assertEqual((code, rows), (0, [f"{line} file=aold.litertlm{build} runs=3 regime=warm"]))
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.waits("--cells", "winpc")

    def test_an_older_release_does_not_take_the_front_from_a_macs_week(self):
        for before, after, want in (("v0.21.0", "v0.21.0", self.OTHER), ("v0.21.0", "v0.22.0", self.MINE)):
            with self.subTest(week=after):
                self.fresh()
                self.of_mac("20", False, (self.OTHER, 6), engine=before)
                self.of_mac("23", True, (self.MINE, 0), ("llama.cpp", -30), engine=after)
                row, file = self.front()
                self.assertEqual(file, want)
                waits = [(x[0]["file"], x[3]) for x in row["waiting"].get("LiteRT-LM", ())]
                self.assertEqual(waits, [] if want == self.OTHER else [(self.OTHER, "ran only with v0.21.0")])
                self.assertEqual(row["cells"]["LiteRT-LM"]["current"]["a"].get("other_file"), standings.NO_WEEK_YET if want == self.OTHER else None)
                self.assertEqual("It ran only with v0.21.0." in page_module.render(self.data), want == self.MINE)
        self.fresh()        # not 5 % shorter: the next week does not run it, so it waits for nothing
        self.of_mac("20", False, (self.OTHER, 2))
        self.of_mac("23", True, (self.MINE, 0), engine="v0.22.0")
        row, file = self.front()
        self.assertEqual((file, row["waiting"]), (self.MINE, {}))

    def test_the_file_of_an_older_release_stays_below_with_its_number_and_version(self):
        repo = FILES["litert-lm"][0]
        self.results.session("2026-12-23", [
            ("litert-lm-gpu", "v0.19.0", 102, 1020, {"source": (repo, "older_int4.litertlm"), "sha": "a" * 64}),
            ("litert-lm-gpu", "v0.21.0", 100, 1000, {"source": (repo, "newer_int4.litertlm"), "sha": "b" * 64}),
            ("llama.cpp-gpu", "b13368", 50, 900)], run="0001")
        data = news.compute(records.read(self.results.path))
        row, = next(iter(data["tables"].values()))
        line = row["cells"]["LiteRT-LM"]
        self.assertEqual((line["file"], line["current"]["engine"]), ("newer_int4.litertlm", "v0.21.0"))
        self.assertFalse(line["current"]["a"].get("other_file"))
        below, = [x["cells"]["LiteRT-LM"] for x in row["files"]]
        self.assertEqual((below["file"], below["current"]["engine"], below["current"]["decode_tps"]), ("older_int4.litertlm", "v0.19.0", 102))
        folded = page_module.render(data).partition("Other files of these models")[2]
        for said in ("102", "v0.19.0"):
            self.assertIn(said, folded)

    def test_age_alone_does_not_replace_a_public_file(self):
        self.by_hand()
        fast, slow = self.two_files("v0.20.0", "v0.21.0", "Qwen3-0.6B", (122, 33.1), "litert-lm-gpu", "short-chat")
        fast["current"]["a"]["date"] = "2026-09-10"
        def choose():
            return judge.front_file("ios", "short-chat", [fast, slow], set(), asked.identity)[0]
        self.assertIs(choose(), fast)

    def test_a_replaced_file_gives_way_to_its_new_content_only(self):
        self.by_hand()
        fast, slow = self.two_files("v0.20.0", "v0.21.0", "Qwen3-0.6B", (122, 33.1), "litert-lm-gpu", "short-chat")
        fast["current"]["a"]["date"] = "2026-09-10"
        def choose(name):
            for x, file in ((fast, "mixed.litertlm"), (slow, name)):
                x["current"]["a"].update(model_id="litert-community/Qwen3-0.6B", model_file=file)
            return judge.front_file("ios", "short-chat", [fast, slow], set(), asked.identity)[0]
        with unittest.mock.patch.object(judge, "_not_public", return_value=""), unittest.mock.patch.object(
                public_files, "replaced", side_effect=lambda *args: public_files.REPLACED if args[3] == "2026-09-10" else ""):
            self.assertIs(choose("other.litertlm"), fast)       # the new content has no number here: this one stays, with its mark
            self.assertIs(choose("mixed.litertlm"), slow)       # the new content has one

    def test_the_front_and_the_order_ask_the_same_question_about_a_lighter_file(self):
        fast, slow = self.two_files()
        why = "a lighter file of this model than MLX's, whose right answers are not counted yet"
        def wait(arm, a, size):
            return why if a is fast["current"]["a"] else ""
        with unittest.mock.patch.object(judge, "_lighter_file", side_effect=wait):
            choice, waiting = judge.front_file("ios", LONG, [fast, slow], set(), asked.identity)
            self.assertIs(choice, slow)
            self.assertEqual(waiting[0][-1], why)
            self.assertIs(waiting[0][0], fast)
            self.assertLess(waiting[0][1], waiting[0][2])
            self.assertIsNone(judge.front_file("ios", LONG, [fast], set(), asked.identity)[0])
            self.assertIn(why, judge.read_files("ios", LONG, {0: standings._asked(fast["current"])}, runs={})[0][1]["other_file"])

    def test_a_file_that_waits_for_its_answers_is_in_the_counting_list(self):
        import answers
        import front_files
        repo, mlx = FILES["litert-lm"][0], (4.5, "c" * 64, "mlx-community/x-4bit", "d" * 40)

        def listed(waits, other=""):
            """The letters of the files that the list reads speeds of. waits: those whose answers are not counted; other: held for another reason."""
            why = {**dict.fromkeys(waits, judge.NOT_COUNTED), **dict.fromkeys(other, "a lighter file of this model with fewer right answers than MLX's")}
            with unittest.mock.patch.object(judge, "_lighter_file", side_effect=lambda arm, a, size: why.get(a["model_sha256"][:1], "")), \
                    unittest.mock.patch.object(judge, "mlx_file", return_value=mlx):
                data = news.compute(records.read(self.results.path))
                return "".join(sorted({sha[0] for line in answers.table_lines(data["tables"], data["pairs"]) if line["current"]["decode_tps"] for sha in answers.contents(line).values()}))
        self.results.session("2026-12-25", [
            ("litert-lm-gpu", "v0.21.0", speed, 1000, {"source": (repo, f"{letter}_int4.litertlm"), "sha": letter * 64}) for speed, letter in ((160, "a"), (100, "b"), (120, "e"))]
            + [("llama.cpp-gpu", "b13368", 50, 900, {"sha": "f" * 64})], run="0001")
        self.assertEqual(listed(""), "af")
        self.assertEqual(listed("a"), "acef", "the file that waits, the MLX file and the one in front")
        self.assertEqual(listed("", "a"), "ef", "a file with fewer right answers waits for nothing")
        self.assertEqual(listed("abe"), "abcef", "with no file that can lead, all of them wait")

        def said(*files, counts=()):
            models = [{"name": "Some-1B", "files": [dict(runtime=rt, repo=mlx[2] if rt == "mlx-swift" else repo, file=name, sha256=letter * 64, bytes=1) for rt, name, letter in files]}]
            with unittest.mock.patch.object(judge, "_lighter_file", side_effect=lambda arm, a, size: judge.NOT_COUNTED if a["model_sha256"][:1] == "a" else ""), \
                    unittest.mock.patch.object(judge, "mlx_file", return_value=mlx), unittest.mock.patch.object(answers.model_list, "load", return_value={"models": models}), \
                    unittest.mock.patch.object(answers.model_list, "mlx_content", side_effect=lambda repo, sha, revision="": sha), \
                    unittest.mock.patch.object(asked, "count", side_effect=lambda line: {"record": {}} if min(asked.contents_of(line))[0] in counts else None), \
                    unittest.mock.patch.object(records, "read", return_value=records.read(self.results.path)), contextlib.redirect_stdout(io.StringIO()) as out:
                code = front_files.main([])     # not the arguments of this test program
            return code, next(line for line in out.getvalue().splitlines() if line.startswith("Files that wait"))
        words = "Files that wait for their right answers: 1, of them in no list of files to count: "
        light, plain = ("litert-lm", "a_int4.litertlm", "a"), ("mlx-swift", "", "c")
        self.assertEqual(said(light, plain), (0, words + "0."))
        with unittest.mock.patch.object(answers, "by_the_table", return_value=(["x"], [])):
            self.assertEqual(said(light, plain), (1, words + "0."), "a file of a model that is not asked is in the list")
        self.assertEqual(said(plain, counts="a"), (0, words + "0."), "only MLX's count is missing")
        for files, counts in (((light,), ""), ((plain,), ""), ((light, plain), "ac"), ((("litert-lm", "a_int4.sm8750.litertlm", "a"), plain), "")):
            self.assertEqual(said(*files, counts=counts), (1, words + "1 (LiteRT-LM a_int4.litertlm)."), (files, counts))
        real, front = answers.missing, ("litert-lm", "e_int4.litertlm", "e")
        self.assertEqual(said(light, plain, front), (0, words + "0."))
        with unittest.mock.patch.object(answers, "missing", lambda *a, **more: (real(*a, **more)[0][::-1], True)):
            self.assertEqual(said(light, plain, front), (1, words + f"0. The list of files to count begins with a file that does not wait: {repo}/e_int4.litertlm."))

    def test_the_list_of_files_to_count_follows_the_table_of_models_that_are_not_asked(self):
        import answers
        import front_files
        self.results.session("2026-12-25", [("litert-lm-gpu", "v0.21.0", 100, 1000, {"source": FILES["litert-lm"][:2], "sha": "a" * 64}), ("llama.cpp-gpu", "b13368", 50, 900, {"sha": "f" * 64}),
                                            ("llama.cpp-gpu", "b13368", 40, 900, {"model": "Near-2B", "source": ("x/Near-2B-GGUF", "near.gguf"), "sha": "b" * 64})], run="0001")
        data = news.compute(records.read(self.results.path))
        name = next(row["model"] for rows in data["tables"].values() for row in rows if row["model"] != "Near-2B")
        models = [{"name": model, "files": [dict(runtime=rt, repo=repo, file=file, sha256=letter * 64, bytes=1) for rt, repo, file, letter in files]} for model, files in (
            (name, (("litert-lm", *FILES["litert-lm"][:2], "a"), ("llama.cpp", *FILES["llama.cpp"][:2], "f"))), ("Near-2B", (("llama.cpp", "x/Near-2B-GGUF", "near.gguf", "b"),)))]

        def said(model, files=None):
            with unittest.mock.patch.object(judge.right_answers, "not_asked", side_effect=lambda root, one: one == model and {"why": "not asked: made for translation"}), \
                    unittest.mock.patch.object(judge.right_answers, "not_asked_lines", return_value=("one",)), \
                    unittest.mock.patch.object(answers.model_list, "load", return_value={"models": models}), contextlib.redirect_stdout(io.StringIO()):
                if files is not None:
                    with unittest.mock.patch.object(answers, "missing", return_value=(files, True)):
                        return front_files.not_asked(data)
                return front_files.not_asked(data)
        words = "Models that are not asked for right answers: 1, of their files in the list of files to count: {}. Files of the other models of the model list that have no count and are missing there: {}."
        (ours, theirs), (near,) = (model["files"] for model in models)
        for model in (name, "Near-2B", "nobody"):
            self.assertEqual(said(model), (words.format(0, 0), True), model)
        self.assertEqual(said("Near-2B", [ours, theirs, near]), (words.format("1 (x/Near-2B-GGUF/near.gguf)", 0), False))
        self.assertEqual(said("Near-2B", [ours]), (words.format(0, f"1 ({'/'.join(FILES['llama.cpp'][:2])})"), False))

    def test_with_too_few_right_answers_of_300_the_list_asks_all_questions_once(self):
        import answers
        import front_files
        repo, mlx, every = FILES["litert-lm"][0], (4.5, "c" * 64, "mlx-community/x-4bit", "d" * 40), answers.maths.ALL
        self.results.session("2026-12-25", [
            ("litert-lm-gpu", "v0.21.0", speed, 1000, {"source": (repo, f"{letter}_int4.litertlm"), "sha": letter * 64}) for speed, letter in ((160, "a"), (120, "e"))]
            + [("llama.cpp-gpu", "b13368", 50, 900, {"sha": "f" * 64})], run="0001")
        models = [{"files": [dict(runtime=rt, repo=x_repo, file=name, sha256=letter * 64, bytes=1) for rt, x_repo, name, letter in (
            ("litert-lm", repo, "a_int4.litertlm", "a"), ("litert-lm", repo, "e_int4.litertlm", "e"), ("mlx-swift", mlx[2], "", "c"), ("llama.cpp", *FILES["llama.cpp"][:2], "f"))]}]
        listed = "Files that wait for their right answers: 1, of them in no list of files to count: 0."
        given_up = listed.replace("1", "0", 1) + " Files with too few right answers of all questions to judge them by: 1 (LiteRT-LM a_int4.litertlm)."
        front = dict(e=(200, 300), f=(200, 300))      # the file in front and the other program's, both counted
        for counts, want, words in ((dict(front, c=(59, 300)), dict(a=every, c=every), listed), (dict(front, a=(41, 300), c=(1, 300)), dict(a=every, c=every), listed),
                                    (dict(front, c=(60, 300)), dict(a=300), listed), (dict(front, a=(41, 300)), dict(c=300), listed),
                                    (dict(front, a=(11, 300), c=(60, every)), dict(a=every), listed), (dict(front, a=(11, every), c=(11, 300)), dict(c=every), listed),
                                    (dict(front, a=(11, 300), c=(59, every)), {}, given_up), (dict(front, a=(59, every), c=(59, every)), {}, given_up),
                                    (dict(c=(59, 300)), dict(a=every, c=every, e=300, f=300), listed)):
            count = {letter: {"record": {"right": "0" * (of - right) + "1" * right if of == every else "1" * right + "0" * (of - right)}} for letter, (right, of) in counts.items()}
            why = judge.TOO_FEW if {"a", "c"} <= counts.keys() else judge.NOT_COUNTED
            with self.subTest(counts), \
                    unittest.mock.patch.object(judge, "_lighter_file", side_effect=lambda arm, a, size: why if a["model_sha256"][:1] == "a" else ""), \
                    unittest.mock.patch.object(judge, "mlx_file", return_value=mlx), unittest.mock.patch.object(judge, "mlx_count", return_value=count.get("c", {}).get("record")), \
                    unittest.mock.patch.object(answers.model_list, "load", return_value={"models": models}), \
                    unittest.mock.patch.object(answers.model_list, "mlx_content", side_effect=lambda repo, sha, revision="": sha), \
                    unittest.mock.patch.object(asked, "count", side_effect=lambda line: count.get(min(asked.contents_of(line))[0])), \
                    contextlib.redirect_stdout(io.StringIO()):
                data = news.compute(records.read(self.results.path))
                files, _ = answers.missing(answers.table_lines(data["tables"], data["pairs"]), models, ask_hub=False)
                self.assertEqual({f["sha256"][0]: f.get("questions", 300) for f in files}, want)
                self.assertEqual(front_files.counting(data), (words, True))

    TWO_FILES = [("litert-lm-gpu", "v0.21.0", speed, prompt, {"source": (FILES["litert-lm"][0], name), "sha": letter * 64})
                 for name, letter, speed, prompt in (("fast_int4.litertlm", "a", 160, 800), ("early_int4.litertlm", "b", 100, 1600))]

    def test_the_orders_read_the_file_of_the_front_number(self):
        """The reply and the wait alone would name the other file: 2.9 s against 3.2. With the prompt it is 4.2 against 3.8."""
        self.results.session("2026-12-23", [*self.TWO_FILES, ("llama.cpp-gpu", "b13368", 50, 900)], run="0001")
        row, = next(iter(news.compute(records.read(self.results.path))["tables"].values()))
        line = row["cells"]["LiteRT-LM"]
        self.assertEqual((line["file"], line["current"]["a"].get("other_file")), ("early_int4.litertlm", None))
        self.assertEqual([x["current"]["file"] for x in row["older"]], ["fast_int4.litertlm"])

    def test_colours_depend_on_the_file_and_the_first_screen_counts_it(self):
        self.results.session("2026-12-23", [*self.TWO_FILES, ("llama.cpp-gpu", "b13368", 130, 1200)], run="0001")
        data = news.compute(records.read(self.results.path))
        row, = next(iter(data["tables"].values()))
        metric = "decode_tps"
        self.assertEqual(row["cells"]["LiteRT-LM"]["current"][metric], 100)
        front = dict(row, other_files=None)
        before = standings.visible_marks(front, metric)
        self.assertEqual(before.marks, {"llama.cpp": "best"})
        got = standings.visible_marks(row, metric)
        self.assertEqual((got.marks, got.notes, got.pairs), ({}, before.notes, before.pairs))
        self.assertEqual(got.files, ("the colours depend on the file",
                                    "no green for the reply speed: another public file changes which numbers are green (LiteRT-LM with fast_int4, 160 tok/s)"))
        for folded in row["fold"]:
            self.assertIsNone(standings.visible_marks(standings.now(folded), metric).files)
        ours, theirs = dict(row, against="LiteRT-LM"), dict(front, against="LiteRT-LM")
        self.assertIn("In decode, in 1 row the colours depend on the file.", digest.painted([ours], "LiteRT-LM"))
        self.assertNotIn("depend on the file", digest.painted([theirs], "LiteRT-LM"))
        self.assertRegex(digest.painted([theirs, ours], "LiteRT-LM"), "In decode, LiteRT-LM is behind in 1 row;.* in 1 other row the colours depend on the file[.]")
        listed = [dict(self.PHONE_ROW, model=row["model"])]
        with unittest.mock.patch.object(first_screen, "listed", return_value=listed):
            for who in ("LiteRT-LM", "llama.cpp"):
                table, _, marked, _ = self.first_lines(listed, who)["reply speed"]
                self.assertTrue(digest.green(front, metric, who)[1])
                self.assertEqual((table, marked), ({"depends on the file": 1}, 0))
                self.assertEqual(first_screen.counts_json(dict(data, subject=who))["speeds"][metric]["all"], table)
        html = page_module.render(data)
        self.assertIn("the colours depend on the file", html)
        self.assertIn("LiteRT-LM with fast_int4, 160 tok/s", html)

    def test_a_file_change_leaves_no_second_note_for_earlier_passes(self):
        self.results.session("2026-12-23", [*self.TWO_FILES, ("llama.cpp-gpu", "b13368", 130, 1200)], run="0001")
        row, = next(iter(news.compute(records.read(self.results.path))["tables"].values()))
        metric = "decode_tps"
        row["cells"]["LiteRT-LM"]["current"]["a"]["fall"][metric] = 2
        front = standings.visible_marks(dict(row, other_files=None), metric)
        self.assertEqual(front.marks, {"llama.cpp": "best"})
        self.assertTrue(any("green by the numbers shown" in few for few, _ in front.notes["llama.cpp"]))
        found = standings.visible_marks(row, metric)
        self.assertEqual(found.marks, {})
        self.assertIn("LiteRT-LM with fast_int4, 160 tok/s", found.files[1])
        self.assertFalse(any(standings.GREEN_NOTE.search(few) for group in found.notes.values() for few, _ in group))

    def test_green_across_public_file_choices(self):
        metric = "decode_tps"
        for case, alternate, rivals, front, wanted in (
            ("ordinary numbers move", 160, (300, 140), {"llama.cpp": "best"}, {"llama.cpp": "best"}),
            ("green moves", 160, (130, 90), {"llama.cpp": "best"}, {}),
            ("all within the width", 110, (108, 105), dict.fromkeys(("LiteRT-LM", "llama.cpp", "ExecuTorch"), "best"),
             dict.fromkeys(("LiteRT-LM", "llama.cpp", "ExecuTorch"), "best")),
        ):
            with self.subTest(case=case):
                self.fresh()
                fast, early = self.TWO_FILES
                self.results.session("2026-12-23", [(fast[0], fast[1], alternate, *fast[3:]), early,
                                                    ("llama.cpp-gpu", "b13368", rivals[0], 1200),
                                                    ("executorch-vulkan", "v1.5.1", rivals[1], 800)], run="0001")
                row, = next(iter(news.compute(records.read(self.results.path))["tables"].values()))
                self.assertEqual(row["cells"]["LiteRT-LM"]["current"][metric], 100)
                self.assertEqual(standings.marks(dict(row, other_files=None), metric, evidence=False).marks, front)
                found = standings.marks(row, metric, evidence=False)
                self.assertEqual(found.marks, wanted)
                with unittest.mock.patch.object(standings, "record_doubts", return_value=["from the record"]) as record:
                    visible = standings.visible_marks(row, metric)
                self.assertEqual(visible.marks, wanted)
                self.assertEqual(record.call_count, 3 if wanted else 0)
                if wanted:
                    self.assertIsNone(found.files)
                else:
                    self.assertIn("LiteRT-LM with fast_int4, 160 tok/s", found.files[1])

    def test_a_table_that_leaves_a_column_out_asks_for_the_others_alone(self):
        self.results.session("2026-12-23", [*self.TWO_FILES, ("llama.cpp-gpu", "b13368", 130, 1200), ("executorch-vulkan", "v1.5.1", 90, 800)], run="0001")
        row, = next(iter(news.compute(records.read(self.results.path))["tables"].values()))
        metric, two = "decode_tps", ["llama.cpp", "ExecuTorch"]
        for shown in (None, list(row["cells"]), ["LiteRT-LM", "llama.cpp"]):
            self.assertEqual((standings.marks(row, metric, shown).marks, bool(standings.marks(row, metric, shown).files)), ({}, True), shown)
        without = dict(row, cells={rt: row["cells"][rt] for rt in two})
        # as the tables have it: each cell already is the version that stands in the row
        read = standings.now(dict(row, cells={rt: dict(line, stands={k: v for k, v in line.items() if k != "stands"}) for rt, line in row["cells"].items()}))
        self.assertNotIn("stands", read["cells"]["llama.cpp"])
        for got in (standings.marks(row, metric, two), standings.marks(without, metric), standings.marks(read, metric, two), standings.marks(standings.now(read), metric, two)):
            self.assertEqual((got.marks, got.files), ({"llama.cpp": "best"}, None))

    def test_a_file_that_moves_the_colour_to_another_build_of_the_runtime_takes_none_away(self):
        """MLX's two packages are one runtime in the colours. With another file its other package is the faster one and carries the green: MLX is the fastest
        either way. A file that takes the green from MLX takes the colours away."""
        judge = standings.judge
        front = {rt: {"arm": arm, "a": {}, "decode_tps": 1, "prefill_tps": v} for rt, arm, v in (
            ("MLX (Python package)", "mlx-lm", 103), ("MLX (Swift package)", "mlx-swift", 100), ("LiteRT-LM", "litert-lm", 80))}
        point = dict(front["MLX (Swift package)"], prefill_tps=104)
        others = {"MLX (Swift package)": [(point, [point])]}
        for after, want in (({"MLX (Swift package)": "best"}, {}), ({"LiteRT-LM": "best"}, {"prefill_tps"})):
            def colours(metric, swaps):
                return judge.RowMarks(after if swaps else {"MLX (Python package)": "best"}, (), {}, None, {}, None)
            with self.subTest(after=after), unittest.mock.patch.object(judge, "one_set", side_effect=lambda plat, task, line, since: unittest.mock.Mock(
                    points={k: found[0] for k, found in line.items()})), unittest.mock.patch.object(judge, "_wrong_itself", return_value=False):
                found = judge.file_colours("mac", "long-context-1024-gen256", front, others, ("prefill_tps",), lambda p, m: p[m], colours)
                self.assertEqual(set(found), set(want))

    def test_a_row_without_colours_for_its_files_gives_no_second_reason(self):
        """The note about the files says why no colour stands. That one of them would also fall for another reason is said only where the files leave them."""
        lost = ("MLX, prompt speed: no green, because LiteRT-LM could be at 96 tok/s (clock estimate). Time the first word.", "the same with its records")
        other = ("still getting faster", "still getting faster from pass to pass")
        kept = standings.judge.RowMarks({"MLX": "best"}, (), {"MLX": [lost, other]}, None, {}, None)
        row = {"platform": "mac", "task": "short-chat", "cells": {}}
        for files, marks, want in ((None, {"MLX": "best"}, [lost, other]), ("the files", {}, [other])):
            found = kept._replace(marks=marks) if files is None else standings.FileRowMarks(*kept._replace(marks=marks), files)
            with unittest.mock.patch.object(standings, "marks", return_value=found), unittest.mock.patch.object(standings, "_two_sets", return_value=None), \
                    unittest.mock.patch.object(standings, "record_doubts", return_value=[]), self.subTest(files=files):
                row["cells"]["MLX"] = {"current": {}}
                self.assertEqual(standings.visible_marks(row, "prefill_tps").notes, {"MLX": want})

    def test_a_speed_that_has_no_colour_of_its_own_depends_on_no_file(self):
        self.results.session("2026-12-23", [*self.TWO_FILES, ("llama.cpp-gpu", "b13368", 130, 1200), ("executorch-vulkan", "v1.5.1", 90, 800)], run="0001")
        row, = next(iter(news.compute(records.read(self.results.path))["tables"].values()))
        metric, every = "decode_tps", list(row["cells"])
        self.assertTrue(standings.file_colours_at(row, metric, "ExecuTorch"))
        self.assertIsNone(standings.file_colours_at(row, metric, "ExecuTorch", [rt for rt in every if rt != "ExecuTorch"]), "the table does not show it")
        self.assertIsNone(standings.file_colours_at(row, metric, "MLX"), "it has no number here")
        line = row["cells"]["ExecuTorch"]
        blank = dict(row, cells={**row["cells"], "ExecuTorch": dict(line, stands=None, current=dict(line["current"], decode_tps=None))})
        self.assertIsNone(standings.file_colours_at(blank, metric, "ExecuTorch"), "its place is empty")
        grey = dict.fromkeys(["ExecuTorch"], "grey")
        with unittest.mock.patch.object(standings, "marks", return_value=unittest.mock.Mock(marks=grey)):
            self.assertIsNone(standings.file_colours_at(row, metric, "ExecuTorch", every))

    def test_waiting_files_take_no_colours_away(self):
        for waits in ("right answers", "newer release"):
            with self.subTest(waits=waits):
                self.fresh()
                fast, early = self.TWO_FILES
                if waits == "newer release":
                    fast = (fast[0], "v0.20.0", *fast[2:])
                self.results.session("2026-12-23", [fast, early, ("llama.cpp-gpu", "b13368", 130, 1200)], run="0001")
                folder = records.read(self.results.path)
                def row():
                    return next(iter(news.compute(folder)["tables"].values()))[0]

                with unittest.mock.patch.object(judge, "_lighter_file", return_value=""):
                    if waits == "right answers":
                        self.assertTrue(standings.file_colours(row(), "decode_tps"))
                        with unittest.mock.patch.object(judge, "_lighter_file", side_effect=lambda arm, a, size: "waits for answers" if a["model_file"] == "fast_int4.litertlm" else ""):
                            held = row()
                    else:
                        held = row()
                        with unittest.mock.patch.object(judge, "may_lead", side_effect=lambda plat, task, lines, *args: [line["stands"] or line for line in lines]):
                            self.assertTrue(standings.file_colours(row(), "decode_tps"))
                self.assertFalse(standings.file_colours(held, "decode_tps"))
                self.assertEqual(standings.marks(held, "decode_tps").marks, {"llama.cpp": "best"})
                self.assertIn("fast_int4.litertlm", [standings.file_title(line) for line in held["older"]])

    def test_a_grey_number_stays_grey_and_another_processor_keeps_its_colours(self):
        self.results.session("2026-12-23", [*self.TWO_FILES, ("llama.cpp-gpu", "b13368", 130, 1200), ("executorch-vulkan", "v1.5.1", 90, 800),
                                            ("litert-lm-cpu", "v0.21.0", 60, 600), ("llama.cpp", "b13368", 40, 400)], run="0001")
        metric = "decode_tps"
        known_wrong = judge.known_wrong

        def wrong(plat, task, arm, a, metric):
            return "a wrong number" if arm == "executorch-vulkan" and metric == "decode_tps" else known_wrong(plat, task, arm, a, metric)

        with unittest.mock.patch.object(judge, "known_wrong", side_effect=wrong):
            data = news.compute(records.read(self.results.path))
            rows = {key[2]: rows[0] for key, rows in data["tables"].items()}
            gpu, cpu = rows["GPU"], rows["CPU"]
            self.assertFalse(standings.file_colours(cpu, metric))
            cpu_marks = standings.marks(cpu, metric)
            self.assertEqual(cpu_marks.marks, {"LiteRT-LM": "best"})
            front = dict(gpu, cells={**gpu["cells"], **{f"{rt} CPU": line for rt, line in cpu["cells"].items()}}, other_files=None)
            self.assertTrue(standings.file_colours(gpu, metric))
            alternative, _ = standings.file_colours(gpu, metric)["GPU"]["faster"]["LiteRT-LM"]
            mixed = dict(front, other_files=({"LiteRT-LM": [alternative]}, "", frozenset(front["cells"]), {}))
            self.assertEqual(list(standings.file_colours(mixed, metric)), ["GPU"])
            before = standings.marks(front, metric)
            self.assertEqual(before.marks, {"llama.cpp": "best", "ExecuTorch": "grey",
                                            "LiteRT-LM CPU": "best"})
            got = standings.marks(mixed, metric)
            self.assertEqual(got.marks, {"ExecuTorch": "grey", "LiteRT-LM CPU": "best"})
            self.assertEqual(got.why, {"ExecuTorch": "a wrong number"})
            for who, said in (("ExecuTorch", None), ("llama.cpp", "depends on the file"), ("LiteRT-LM", "depends on the file")):      # a grey number is left out either way
                self.assertEqual(first_screen.shown(dict(gpu, against=who), metric)[0], said)
            columns = ["LiteRT-LM CPU", "llama.cpp CPU"]
            self.assertEqual(standings.visible_marks(mixed, metric, columns), standings.visible_marks(front, metric, columns))

    def test_a_front_number_for_another_file_carries_a_mark_and_no_order(self):
        # The file in front has not run for two weeks. The comparison reads the one that runs.
        fast, early = self.TWO_FILES
        self.results.session("2026-12-09", [early], run="0001")
        self.results.session("2026-12-23", [(*fast[:2], 60, *fast[3:]), ("llama.cpp-gpu", "b13368", 50, 900)], run="0002")
        data = news.compute(records.read(self.results.path))
        row, = next(iter(data["tables"].values()))
        line = row["cells"]["LiteRT-LM"]
        self.assertEqual(line["file"], "early_int4.litertlm")
        a = line["current"]["a"]
        self.assertIn("the comparison reads fast_int4.litertlm", a["other_file"])
        self.assertTrue(a["replaced"])
        for metric in standings.SPEEDS:
            self.assertIsNone(standings.stands(row, "llama.cpp", metric)[0])
            self.assertNotIn("LiteRT-LM", standings.ranking(row, metric))
        self.assertIn("the comparison reads fast_int4.litertlm", page_module.render(data))

    def test_the_first_screen_reads_one_whole_file_across_sizes(self):
        self.results.session("2026-12-23", [
            ("litert-lm-gpu", "v0.21.0", 120, 500, {"model": "Tiny-2B", "bits": "int4", "sha": "a" * 64}),
            ("litert-lm-gpu", "v0.21.0", 100, 2000, {"model": "Tiny-2B", "bits": "int8", "sha": "b" * 64}),
            ("llama.cpp-gpu", "b13368", 60, 1000, {"model": "Tiny-2B"})], run="0001")
        with unittest.mock.patch.object(judge.prompt_clock, "first_steps", lambda: []):      # the first token stays the fixture's own
            data = news.compute(records.read(self.results.path))
        (rows,) = data["tables"].values()
        row, = rows
        self.assertEqual(row["label"], "")
        self.assertTrue(row["fold"])
        self.assertNotIn("bit", page_module.row_name(dict(row, id="a"), list(row["cells"])))
        counts = first_screen.count(data, "LiteRT-LM", "decode_tps", rows=[dict(self.PHONE_ROW, model=row["model"])])
        self.assertEqual(len(counts), 1)
        line = counts[0][1]["cells"]["LiteRT-LM"]
        self.assertEqual(line["current"]["sha256"], "b" * 64)
        self.assertEqual([round(line["current"][m]) for m in standings.METRICS[:3]], [100, 2000, 512])
        with unittest.mock.patch.object(asked, "count", lambda x: {"of": 300, "right": 203, "record": {}} if x is line else None):
            self.assertEqual(page_module.answer_numbers(row, list(row["cells"])), {"LiteRT-LM": "203 of 300"})

    def test_a_front_file_changes_once_and_a_folded_drop_is_still_news(self):
        def session(day, run, engine, second):
            self.results.session(day, [("litert-lm-gpu", engine, speed, 1000,
                                        {"source": ("litert-community/Qwen3-0.6B", name), "sha": sha * 64})
                                       for speed, name, sha in [(100, "first_int4.litertlm", "a"), (second, "second_int4.litertlm", "b")]], run=run)

        session("2026-12-09", "0001", "v0.19.0", 120)
        session("2026-12-16", "0002", "v0.20.0", 80)
        data = news.compute(records.read(self.results.path))
        row, = next(iter(data["tables"].values()))
        self.assertEqual(row["cells"]["LiteRT-LM"]["file"], "first_int4.litertlm")
        self.assertEqual(len(row["fold"]), 1)
        self.assertEqual(digest.text(data).count("changed from second_int4.litertlm to first_int4.litertlm."), 1)
        self.fresh()
        session("2026-12-16", "0001", "v0.20.0", 80)
        session("2026-12-23", "0002", "v0.20.0", 40)
        data = news.compute(records.read(self.results.path))
        drops = [c for key in ("new", "open") for c in data["changes"][key] if c["metric"] == "decode_tps"]
        self.assertEqual(len(drops), 1)
        self.assertIn("second_int4.litertlm", drops[0]["row"]["label"])
        self.assertEqual(digest.text(data).count("second_int4.litertlm"), 1)

    def test_the_first_lines_count_what_the_tables_show_out_of_the_list(self):
        rows = [self.PHONE_ROW, dict(self.PHONE_ROW, model="Qwen 3.5 0.8B"), dict(self.PHONE_ROW, processor="CPU"),
                dict(platform="mac", device="Mac16,9", processor="GPU", model="Gemma 4 E2B")]
        kinds = "fastest", "level with the fastest", "behind", "no run stored"

        def reply(subject=None):
            said = self.first_lines(rows, subject)["reply speed"]
            return [[place.get(kind, 0 if "fastest" in place and kind == kinds[-1] else None) for kind in kinds] for place in said[:-2]], *said[-2:]
        self.results.session("2026-12-21", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13368", 40, 400)], run="0001")
        first = reply()
        nothing = [None] * 3 + [1]
        self.assertEqual(first, ([[1, 0, 0, 1], nothing, nothing, [1, 0, 0, 3]], 0, {"ahead": 1, "behind": 0, "about the same": 0}))
        self.assertEqual(reply("LiteRT-LM"), first)
        self.assertEqual(self.ranked(self.page())[0], ["100"])      # the number that is counted is the one that the table colours
        self.assertEqual(self.last[1:], ["  LiteRT-LM has no stored run of this test for: Qwen 3.5 0.8B on the GPU of the Galaxy S26 (cloud); Qwen 3 0.6B on the CPU of "
                                         "the Galaxy S26 (cloud); Gemma 4 E2B on the GPU of the Mac Studio (M4 Max)."])
        self.assertEqual(reply("llama.cpp"), ([[0, 0, 1, 1], nothing, nothing, [0, 0, 1, 3]], 0, {"ahead": 0, "behind": 1, "about the same": 0}))
        # The listed model counts once, whatever its size.
        eight = (("litert-community/Qwen3.5-0.8B", "Qwen3.5-0.8B_int8.litertlm"), ("ggml-org/Qwen3.5-0.8B-GGUF", "Qwen3.5-0.8B-Q8_0.gguf"))
        self.results.session("2026-12-22", [(arm, version, speed, speed * 10, more) for arm, version, speed, source in (
            ("litert-lm-gpu", "v0.21.0", 90, eight[0]), ("llama.cpp-gpu", "b13368", 30, eight[1])) for more in ({"model": "Tiny-2B"}, {"source": source})], run="0002")
        self.assertEqual(reply()[0][0], [2, 0, 0, 0])
        self.assertEqual(self.first_lines([rows[1]])["reply speed"][0], {"fastest": 1, "level with the fastest": 0, "behind": 0})
        # one runtime alone has nothing beside it; with the other one it is level
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0003")
        self.assertEqual(self.first_lines(rows)["reply speed"][1], {"no other runtime's number": 1})
        self.assertEqual(self.last[1:], ["  LiteRT-LM has no stored run of this test for: Gemma 4 E2B on the GPU of "
                                         "the Mac Studio (M4 Max).", "  No other runtime has a number in this test for: Qwen 3 0.6B on the CPU of the Galaxy S26 (cloud)."])
        self.assertEqual(self.first_lines(rows, "llama.cpp")["reply speed"][1], {"no run stored": 1})
        self.assertIn("  llama.cpp has no stored run of this test for: Qwen 3 0.6B on the CPU", self.last[1])
        self.results.session("2026-12-24", [("litert-lm-cpu", "v0.21.0", 20, 100), ("llama.cpp", "b13368", 20, 100)], run="0004")
        self.assertEqual(reply()[0][1:], [[0, 1, 0, 0], nothing, [2, 1, 0, 1]])
        # The 8-bit LiteRT-LM file has a fixed 4,096-token context.
        self.assertEqual(reply()[1:], (1, {"ahead": 2, "behind": 0, "about the same": 1}))
        # Different bits alone leave no mark. The order still names the kind.
        four = (("litert-community/Qwen3.5-0.8B", "Qwen3.5-0.8B_mixed48_h1024.litertlm"), ("bartowski/Qwen_Qwen3.5-0.8B-GGUF", "Qwen_Qwen3.5-0.8B-Q4_K_M.gguf"))
        self.results.session("2026-12-25", [("litert-lm-gpu", "v0.21.0", 100, 1000, {"source": four[0]}), ("llama.cpp-gpu", "b13368", 40, 400, {"source": four[1]})],
                             run="0005")
        self.assertEqual(reply()[0][0], [2, 0, 0, 0])
        self.assertEqual(reply()[1:], (0, {"ahead": 1, "behind": 0, "about the same": 1}))
        self.assertIn("  Rows in which the order is one of the files, which have not the same bits: 1", self.more["reply speed"])

    def test_a_number_of_an_older_version_counts_as_the_tables_colour_it(self):
        """The number of LiteRT-LM is the lower one and of an older version: the row is behind, with a note, and never not measured."""
        self.results.session("2026-11-03", [("litert-lm-gpu", "v0.19.0", 40, 400), ("llama.cpp-gpu", "b13368", 100, 1000)], run="0001")
        self.results.session("2026-12-22", [("litert-lm-gpu", "v0.21.0", 90, 900, {"model": "Tiny-2B"})], run="0002")
        table, _, marked, orders = self.first_lines([self.PHONE_ROW])["reply speed"]
        self.assertEqual((table, marked, orders), ({"fastest": 0, "level with the fastest": 0, "behind": 1}, 1, {"ahead": 0, "behind": 0, "about the same": 0}))

    def test_a_row_without_a_number_says_whether_runs_of_it_are_stored(self):
        self.assertEqual(self.first_lines([self.PHONE_ROW])["reply speed"][0], {"no run stored": 1})
        self.results.session("2026-12-22", [("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0002", admitted=False, reason="the phone was warm")
        self.assertEqual(self.first_lines([self.PHONE_ROW])["reply speed"][0], {"no usable run": 1})
        self.assertIn("Qwen 3 0.6B on the GPU", self.last[1])

    def test_the_first_line_counts_both_forms_of_a_runtime_and_the_orders_the_one_that_the_comparison_reads(self):
        def line(family, arm, speed, other="", bits=4):
            return {"family": family, "arm": arm, "own": "", "newest": True, "stands": None, "current": {"decode_tps": speed, "bits": {"class": bits, "text": ""}, "a": {"other_file": other} if other else {}}}

        def held(*pages):
            data = {"tables": {("mac", "Mac16,9", "GPU", standings.HEAD_TASK): [{"model": "M", "cells": cells} for cells in pages]}}
            with unittest.mock.patch.object(standings, "regression_value", lambda point, metric: point[metric]):
                found = first_screen.on_page(data, dict(platform="mac", device="Mac16,9", processor="GPU", model="M"), "LiteRT-LM", "decode_tps")
            return found and (found["against"], found["cells"][found["against"]]["current"]["decode_tps"], sorted(found["cells"]),
                              sorted(first_screen.one_form(found)["cells"]))
        swift, python = line("MLX (Swift package)", "mlx-swift", 90, "a slower form"), line("MLX (Python package)", "mlx-lm", 80)
        mine, eight = line("LiteRT-LM", "litert-lm", 50), line("llama.cpp", "llama.cpp", 70, bits=8)
        both = {"LiteRT-LM": mine, "S": swift, "P": python}
        want = ("LiteRT-LM", 50, ["LiteRT-LM", "P", "S"], ["LiteRT-LM", "P"])
        self.assertEqual(held(both), want)
        self.assertEqual(held({"LiteRT-LM": mine, "S": swift, "8": eight}), ("LiteRT-LM", 50, *[["8", "LiteRT-LM", "S"]] * 2))      # the form that is read is not here
        branch = line("LiteRT-LM", "litert-lm-gpu", 99)
        self.assertEqual(held({"LiteRT-LM (main)": branch, **both}), want)
        self.assertEqual(held({"LiteRT-LM (main)": branch, "LiteRT-LM": line("LiteRT-LM", "litert-lm", 60, bits=8)}), ("LiteRT-LM", 60, *[["LiteRT-LM"]] * 2))
        self.assertIsNone(held({"P": python}))

    def test_an_order_is_asked_of_one_form_of_a_runtime_only(self):
        def line(family, arm, other=""):
            return {"family": family, "arm": arm, "own": "", "outdated": False, "current": {"engine": "v1.2.0", "a": {"other_file": other}}}
        cells = {"LiteRT-LM": line("LiteRT-LM", "litert-lm"), "S": line("MLX (Swift package)", "mlx-swift", "a slower form"), "P": line("MLX (Python package)", "mlx-lm")}
        found, asked = {"subject": "LiteRT-LM", "against": "LiteRT-LM", "cells": cells}, []
        with unittest.mock.patch.multiple(first_screen, listed=lambda root=None: [dict(self.PHONE_ROW)], on_page=lambda *_: found, shown=lambda *_: ("behind", True)), \
                unittest.mock.patch.object(standings, "stands", lambda row, rt, metric: asked.append(rt) or ("ahead", [])):
            count = first_screen.count({}, "LiteRT-LM", "decode_tps")
        self.assertEqual(([said[2:] for said in count], asked), ([("behind", True, "ahead")], ["P"]))

    def test_two_numbers_that_are_alike_are_level_in_both_first_lines(self):
        self.results.session("2026-12-21", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13368", 100.2, 1002)], run="0001")
        table, _, marked, orders = self.first_lines([self.PHONE_ROW])["reply speed"]
        self.assertEqual(table, {"fastest": 0, "level with the fastest": 1, "behind": 0})
        self.assertEqual((marked, orders), (0, {"ahead": 0, "behind": 0, "about the same": 1}))

    def test_the_first_line_asks_the_function_that_colours_the_tables(self):
        self.results.session("2026-12-21", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13368", 40, 400)], run="0001")
        pairs = dict.fromkeys((("LiteRT-LM", "llama.cpp"), ("llama.cpp", "LiteRT-LM")), "numbers")
        for colours, note, held, want in (({"LiteRT-LM": "best"}, None, pairs, "fastest"),
                                          ({"LiteRT-LM": "best", "llama.cpp": "best"}, ("few words", "a reason"), pairs, "level with the fastest"),
                                          ({"llama.cpp": "best"}, None, pairs, "behind"), ({"llama.cpp": "best"}, None, pairs, "behind"),
                                          ({"LiteRT-LM": "grey"}, None, {}, "left out of the colours")):
            said = judge.RowMarks(colours, {}, {}, note, held, None)
            with unittest.mock.patch.object(standings, "marks", lambda row, metric, runtimes=None, said=said: said):
                table, _, marked, _ = self.first_lines([self.PHONE_ROW])["reply speed"]
            self.assertEqual(([words for words, n in table.items() if n], marked), ([want], int(bool(note))))

    def test_an_order_is_proven_against_every_other_runtime_or_not_at_all(self):
        row = {"subject": "A", "against": "A", "cells": {rt: {"family": rt, "own": False, "outdated": False, "current": {"engine": "v1.2.0"}} for rt in "ABC"}}
        no, files = (None, [("why", "", "")]), (None, [("why", "", standings.HIGHER)])
        for b, c, want in ((("behind", []), no, "behind"), (("ahead", []), no, None), (("ahead", []), ("ahead", []), "ahead"), (("ahead", []), ("level", []), "level"),
                           (("level", []), no, None), (("ahead", []), files, "files"), (files, no, None), (no, no, None)):
            with unittest.mock.patch.object(standings, "stands", lambda row, rt, metric: {"B": b, "C": c}[rt]):
                self.assertEqual(first_screen.proven(row, "decode_tps"), want, (b, c))
        for change in ({"outdated": True}, {"current": {"engine": "main-0123456"}}):       # the same order, of a number that is no release of today
            for rt, want in (("A", None), ("B", None), ("C", "behind")):
                cells = {**row["cells"], rt: {**row["cells"][rt], **change}}
                with unittest.mock.patch.object(standings, "stands", lambda row, rt, metric: {"B": ("behind", []), "C": ("ahead", [])}[rt]):
                    self.assertEqual(first_screen.proven({**row, "cells": cells}, "decode_tps"), want, (rt, change))

    def test_the_first_lines_stand_before_the_page_and_only_for_the_repositorys_records(self):
        self.results.session("2026-12-21", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13368", 40, 400)], run="0001")
        root = os.path.dirname(self.results.path)
        for mine in (True, False):
            out, seen = io.StringIO(), []
            with unittest.mock.patch("page.render", lambda *_: seen.append(out.getvalue()) or "a page"), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(io.StringIO()), unittest.mock.patch.object(records, "ROOT", root if mine else records.ROOT):
                self.assertEqual(history.main(["page", "--results", self.results.path]), 0)
            self.assertEqual([text.count("Each row is read by the rule that colours the tables:\n") for text in seen], [2 if mine else 0])
            self.assertTrue(seen[0].startswith("LiteRT-LM, reply speed, 1,024 tokens in") if mine else not seen[0], seen)

    def test_first_tables_and_printed_lines_follow_the_same_list(self):
        runs = [("litert-lm-gpu", "v0.21.0", 22, 100), ("llama.cpp-gpu", "b13500", 30, 120)]
        for ident in ("Alpha", "Zulu"):
            self.results.session("2026-12-23", runs, phone=dict(OWN, modelIdentifier=ident), tag=ident)
        data = news.compute(records.read(self.results.path))
        for order in (["Zulu", "Alpha"], ["Alpha", "Zulu"]):
            rows = [dict(self.PHONE_ROW, device=device) for device in order]
            with unittest.mock.patch.object(first_screen, "listed", return_value=rows):
                page = page_module.render(data)
                lines = first_screen.lines(data)
            printed = [match[1] for line in lines if (match := re.match(r"  (.*), GPU, \d+ rows?:", line))]
            self.assertEqual(printed, order * 2)
            for tag in ("th", "h3"):
                self.assertEqual(re.findall(fr'<{tag} [^>]*class="device">([^<]+) · GPU<', page.split("</section>", 1)[0]), printed[:2])

    def test_listed_places_come_before_the_other_processors_and_devices(self):
        runs = [(arm + "-" + processor, version, 22, 100) for processor in ("cpu", "gpu")
                for arm, version in (("litert-lm", "v0.21.0"), ("llama.cpp", "b13500"))]
        for ident in ("Zulu", "Bravo", "alpha", "Tango", "Victor"):
            date = "2026-12-23" if ident in ("Victor", "Tango") else "2026-12-13"
            self.results.session(date, runs, phone=dict(OWN, modelIdentifier=ident), tag=ident)
        rows = [dict(self.PHONE_ROW, device=device) for device in ("Zulu", "Victor")]
        with unittest.mock.patch.object(first_screen, "listed", return_value=rows):
            data = news.compute(records.read(self.results.path))
            page = page_module.render(data)
            lines = first_screen.lines(data)
        expected = ["Victor · GPU", "Zulu · GPU", "Victor · CPU", "Tango · CPU", "Tango · GPU",
                    "Zulu · CPU", "alpha · CPU", "alpha · GPU", "Bravo · CPU", "Bravo · GPU"]
        self.assertEqual(re.findall(r'<h3 class="device">([^<]+)<', page), expected)
        details = re.findall(r'<h3 class="t" id="[^"]+">([^<]+) <small>', page)
        self.assertEqual(details, [place.replace(" · ", ", ") for place in expected])
        self.assertEqual([line.split(",")[0].strip() for line in lines if ", GPU, 1 row:" in line], ["Victor", "Zulu"] * 2)
        self.assertEqual(page.count('id="victor"'), 1)

    def test_place_key_accepts_record_names_and_unlisted_places(self):
        listed = list(dict.fromkeys((r["platform"], r["device"], r["processor"]) for r in first_screen.listed()))
        others = [("linux", device, processor) for device in ("alpha", "Bravo") for processor in ("CPU", "GPU", "NPU")]
        expected = listed + others
        self.assertEqual(sorted(reversed(expected), key=lambda place: first_screen.place_key(*place)), expected)

    def test_the_list_of_the_first_screen_names_what_the_page_names(self):
        rows = first_screen.listed()
        models = set(names.MODEL_NAMES.values()) | {names.model_row(pattern) for pattern, _ in names.LOGICAL_MODELS}
        for row in rows:        # a name written in another way would stand as "no run of this test stored" for ever
            self.assertIn(row["model"], models)
            self.assertIn(row["device"], names.DEVICE_DISPLAY)
            self.assertIn(row["platform"], records.PLATFORMS)
            self.assertIn(row["processor"], ("CPU", "GPU", "NPU"))
        self.assertEqual(len({tuple(row.values()) for row in rows}), len(rows))
        self.assertNotIn("bits", first_screen.COLUMNS)


class ShortQuestions(unittest.TestCase):
    """What the stored answer checks say about the files of the page: the records of this repository until 22 December 2026, so that
    a later check changes nothing here."""
    place, subject = HistoryPage.place, HistoryPage.subject
    run_command, page = HistoryPage.run_command, HistoryPage.page
    THINKING = ("litert-community/LFM2.5-1.2B-Thinking", "LFM2.5-1.2B-Thinking_int4_v0200.litertlm")
    THINKING_SHA = "8cf87a5596a01012dced29a32fce46f301802e7b92384aa30ad3955ac3d01da9"
    OLMO = ("litert-community/Olmo-3-7B-Think", "Olmo-3-7B-Think_int8.litertlm")
    OLMO_SHA = "62cb69ea46f2dc1fca7a82289f63858a8bdf081387617c6d2981331b2aa1f403"

    def setUp(self):
        HistoryPage.setUp(self)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        kept = os.path.join(scratch.name, "results", "answer-check")
        os.makedirs(kept)
        for day in ("2026-12-19", "2026-12-20", "2026-12-21", "2026-12-22"):
            os.symlink(os.path.join(records.ROOT, "results", "answer-check", day), os.path.join(kept, day))
        self.stored = scratch.name
        for module, root in ((asked.model_list, pathlib.Path(scratch.name)), (asked, scratch.name)):
            patched = unittest.mock.patch.object(module, "ROOT", root)
            patched.start()
            self.addCleanup(patched.stop)
        self.forget()
        self.addCleanup(self.forget)

    def forget(self):
        for cached in (asked.model_list.records, asked.checked, asked.counted, asked._load):
            cached.cache_clear()

    def count(self, runtime, engine, source, sha, right, **more):
        """A stored count of ten school maths questions."""
        folder = os.path.join(self.stored, "results", "school-maths", "2026-12-23")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, f"{runtime}-{len(os.listdir(folder))}.jsonl"), "w") as fh:
            json.dump({"ref": "/".join(source), "runtime": runtime, "sha256": sha, "engine": engine, "on": "Linux x86_64", "machine": "Some CPU", "backend": "cpu",
                       "date": "2026-12-23", "questions": {"set": "made up", "words": "ten questions"}, "how": "Greedy.", "token_limit": 2048,
                       "cut": 0, "right": right, **more}, fh)

    def answers(self, *rows):
        """Read the answer counts under the reply speeds in the first table."""
        if rows:
            self.results.session("2026-12-23", list(rows), run="0001")
        self.text = html.unescape(self.page())
        found = re.search(r'<table class="lead">.*?</table>', self.text, re.S)
        return re.findall(r'<small class="right">(\d+/\d+) right', found[0]) if found else []

    def test_the_answers_of_the_file_that_was_timed(self):
        self.assertEqual(self.answers(("litert-lm-cpu", "v0.21.0", 100, 1000, {"source": self.THINKING, "sha": self.THINKING_SHA})), [])
        self.assertIn("Short questions: 4 of 4 right. Asked on 21 December 2026 on Linux x86_64, CPU, with LiteRT-LM 0.21.0. Record: "
                      "<code>results/answer-check/2026-12-21/litert-lm__litert-community_LFM2.5-1.2B-Thinking_", self.text)
        self.assertIn("four questions with one right answer each", self.text)
        self.assertIn("They show whether a file answers at all, not which one answers better", self.text)
        self.assertNotIn("Files that got one of the four short questions wrong", self.text)

    def test_a_reply_that_the_limit_ended_is_told_as_cut(self):
        self.answers(("litert-lm-gpu", "v0.21.0", 100, 1000, {"source": self.OLMO, "sha": self.OLMO_SHA}))
        self.assertIn("Short questions: 3 of 4 right, 1 cut at the token limit.", self.text)
        self.assertIn("<h3>Files that got one of the four short questions wrong</h3><ul><li>LiteRT-LM, Olmo 3 7B Think: ", self.text)
        self.assertIn("To “What is 12 plus 30? Answer with the number only.” it said nothing.", self.text)

    def test_another_version_or_another_file_is_never_taken_over(self):
        self.answers(("litert-lm-gpu", "v0.21.0", 100, 1000, {"source": self.THINKING, "sha": "f" * 64}))
        self.assertRegex(self.text, r"LiteRT-LM on Galaxy S26, LFM2\.5-1\.2B-Thinking: another version of this file was checked: 4 of 4 right\.")
        self.assertRegex(self.text, r"LiteRT-LM on Galaxy S26, LFM2\.5-1\.2B-Thinking: not asked yet\.")
        self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
        self.answers(("litert-lm-gpu", "v0.21.0", 100, 1000, {"source": (self.THINKING[0], "LFM2.5-1.2B-Thinking_new.litertlm"), "sha": "f" * 64}))
        self.assertRegex(self.text, r"Short questions: not checked\. Another file of this model was: litert-community/LFM2\.5-1\.2B-Thinking/\S+, 4 of 4 right")

    def test_a_check_with_another_program_and_a_match_by_name_say_so(self):
        """The runs of a file without its hash, and an engine version that did not ask."""
        self.answers(("litert-lm-gpu", "v0.20.0", 100, 1000, {"source": self.THINKING}))
        self.assertIn("LiteRT-LM on Galaxy S26, LFM2.5-1.2B-Thinking: asked with LiteRT-LM 0.21.0, another version than the one timed here.", self.text)
        self.assertIn("Matched by the file's name, not by its content.", self.text)
        mlx = {"arm": "mlx-swift", "processor": "GPU", "repo": "mlx-community/LFM2.5-1.2B-Thinking-4bit", "file": "", "model": "LFM2.5-1.2B-Thinking",
               "current": {"sha256": "", "engine": "3.33.0", "arm": "mlx-swift"}}
        said = asked.of(mlx)
        self.assertEqual(said["right"], "4 of 4 right")
        self.assertEqual(said["notes"], ["asked with MLX's Python package 0.32.2, not with the program timed here", asked.BY_NAME])

    def test_a_python_mlx_row_finds_its_folder_check(self):
        repo, revision = "mlx-community/Qwen3-1.7B-4bit", "3b1b1768f8f8cf8351c712464f906e86c2b8269e"
        sha = "269c957e7fa9059431ef67b6702d3780f470851ef0838c49f2486a34ebc7f7d9"
        line = {"arm": "mlx-lm", "processor": "GPU", "repo": repo, "model": "Qwen 3 1.7B"}
        point = {"arm": "mlx-lm", "engine": "0.32.2", "sha256": ""}
        for file, current in ((revision, point), ("", dict(point, rows=[{"_revision": revision}])),
                              ("model.safetensors", dict(point, sha256=sha))):
            with self.subTest(file=file, current=current):
                said = asked.of(dict(line, file=file, current=current))
                self.assertEqual(said["right"], "4 of 4 right")
                self.assertNotIn(asked.BY_NAME, said["notes"])
        self.assertEqual(asked.of(dict(line, file="b" * 40, current=point))["right"], "not checked")
        self.assertIn(asked.BY_NAME, asked.of(dict(line, file="", current=point))["notes"])

    def test_no_check_is_said_for_every_runtime(self):
        made_up = {"model": "Made-Up-1B"}
        self.assertEqual(self.answers(("litert-lm-gpu", "v0.21.0", 100, 1000, made_up), ("llama.cpp-gpu", "b12986", 80, 900, made_up)), [])
        for runtime in ("LiteRT-LM", "llama.cpp"):
            self.assertIn(f"{runtime} on Galaxy S26, Made-Up-1B: not asked yet.", self.text)
        self.assertIn("Short questions: not checked.</p>", self.text)

    GGUF = ("ggml-org/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_0.gguf")
    LITERT = ("litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm")

    def pair(self):
        return (("litert-lm-cpu", "v0.21.0", 100, 1000, {"source": self.LITERT, "sha": "a" * 64}),
                ("llama.cpp", "b13368", 80, 900, {"source": self.GGUF, "sha": "b" * 64}))

    def test_two_counts_of_the_same_questions_stand_in_place_of_the_four(self):
        self.count("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64, "1111100000")
        self.count("llama.cpp", "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a)", self.GGUF, "b" * 64, "0111111000")
        self.assertEqual(self.answers(*self.pair()), ["5/10", "6/10"])
        self.assertIn("<h3>The 300 questions: whose files, and how sure a distance is</h3>", self.text)
        self.assertIn("Qwen3-0.6B: LiteRT-LM 5 with litert-community/Qwen3-0.6B/Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm on Some CPU (CPU); llama.cpp 6 with "
                      "ggml-org/Qwen3-0.6B-GGUF/Qwen3-0.6B-Q4_0.gguf on Some CPU (CPU). "
                      "LiteRT-LM and llama.cpp: too close to tell apart. 1 question only LiteRT-LM had right, 2 only llama.cpp; if both were equally good, chance "
                      "alone would split them this unevenly about 100 times in 100 (exact McNemar test, p = 1). Replies that had not ended: LiteRT-LM 0, llama.cpp 0.", self.text)
        self.assertIn("A reply that had not ended by itself within the room its file has, at most 2,048 tokens, counts as wrong. The same file asked twice can differ by a few questions. The number read from each reply is stored with the count.", self.text)
        self.assertIn("These counts compare these files, not the runtimes with every file.", self.text)
        self.assertIn('<div id="word-right-answers">', self.text)
        self.assertIn("School maths: 5 of 10 right, ten questions. Asked on 23 December 2026 on Linux x86_64, CPU, with LiteRT-LM 0.21.0.", self.text)

    def test_the_number_a_reply_is_judged_by(self):
        for reply, number in (("so 6 x 3 = 18\n#### 18", "18"), ("#### $1,200.00", "1200"), ("\\boxed{70{,}000}", "70000"), ("#### **18** eggs, not 20", "18"), ("#### \\boxed{18} in 7 days", "18"),
                              ("The total is 15.\n\\boxed{15 + 9 + 8 = 32}", "32"), ("#### Step 2: subtract\n\\boxed{6}", "6"), ("#### <number> 25", "25"),
                              ("The result is 1.5 a pen, for 8 pens $12.00", "12"), ("30 - 5 = 25", "25"), ("#### -15", "-15"), ("I do not know.", None)):
            self.assertEqual(extract(reply), number, reply)

    def test_every_stored_count_can_be_counted_again(self):
        known = school_maths.known_files(records.ROOT)
        for path in Path(records.ROOT, "results/school-maths").glob("*/*.jsonl"):
            with self.subTest(path=path):
                school_maths.checked(path.read_bytes(), known)

    def test_counts_stand_under_reply_speeds_even_in_a_split_table(self):
        self.count("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64, "1111100000")
        self.count("llama.cpp", "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a)", self.GGUF, "b" * 64, "0111111000")
        others = [(arm, version, *speeds, {"model": model}) for model in ("Near-2B", "Far-3B") for arm, version, *speeds in (("litert-lm-cpu", "v0.21.0", 50, 500), ("llama.cpp", "b13368", 40, 450))]
        self.results.session("2026-12-23", [*self.pair(), *others], run="0001")
        for size in (12, 4, 2):
            with unittest.mock.patch.object(page_module, "MOST_COLUMNS", size):
                text = self.page()
            first = text.split('<div class="wide-only">', 1)[1].split('<div class="narrow">', 1)[0]
            tables = re.findall(r'<table class="lead">.*?</table>', first, re.S)
            self.assertEqual(len(tables), 2 if size == 2 else 1)
            self.assertNotIn(">Right answers <small>", first)
            self.assertEqual(first.count("<p class=\"notes\">Right answers: of 300 school maths questions, under the reply speed. 4 of 6 have no count yet.</p>"), 1)
            cells = re.findall(r"<td[^>]*>(.*?)</td>", tables[0], re.S)
            self.assertRegex(cells[0], r'100.*<small class="right">5/10 right</small>')
            self.assertRegex(cells[1], r'80.0.*<small class="right">6/10 right</small>')
            self.assertEqual(first.count('<small class="right">'), 2)
            self.assertIn("<th>right answers</th>", text)
            self.assertIn("<td>5 of 10</td>", text)
            self.assertIn("td small.right { white-space: nowrap; }", text)

    def test_a_model_that_is_not_asked_says_why_in_place_of_its_counts(self):
        self.count("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64, "1111100000")
        self.count("llama.cpp", "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a)", self.GGUF, "b" * 64, "0111111000")
        others = [(arm, version, *speeds, {"model": "Near-2B"}) for arm, version, *speeds in (("litert-lm-cpu", "v0.21.0", 50, 500), ("llama.cpp", "b13368", 40, 450))]
        self.results.session("2026-12-23", [*self.pair(), *others], run="0001")
        before = self.page()
        line = {"model": "qwen3-0.6b", "job": "translation", "page": "https://example.org/q", "words": "A \"small\" translator", "read_on": "2026-12-26"}
        self.enterContext(unittest.mock.patch.object(asked, "counted", return_value=asked.counted()))
        os.makedirs(os.path.join(self.stored, "models"))
        Path(self.stored, "models/tracked-models.json").write_text(json.dumps({"models": [{"id": line["model"], "name": "Qwen3-0.6B"}]}))
        self.addCleanup(judge.right_answers.not_asked.cache_clear)
        judge.right_answers.not_asked.cache_clear()
        with unittest.mock.patch.object(judge.right_answers, "not_asked_lines", return_value=(line,)):
            after = self.page()
        cell = '<small title="The questions are school maths in text. The publisher says what this model is for: “A &quot;small&quot; translator”">not asked: made for translation</small>'
        wide, _, cards = after.partition('<div class="narrow">')
        self.assertEqual(wide.count(cell), 2)
        self.assertNotIn('class="right"', after)
        self.assertNotIn("5 of 10", after, "a stored count is shown nowhere")
        self.assertIn("2 of 2 have no count yet.", wide)
        below = '<p class="notes">Right answers: not asked: made for translation. The questions are school maths in text. The publisher says what this model is for: “A &quot;small&quot; translator”</p>'
        card = r'<div class="{}"><h4>(?:(?!</div>).)*' + re.escape(below)
        self.assertEqual((len(re.findall(card.format("one"), after, re.S)), after.count(below)), (1, 1), "once below its card, where a phone has no title to point at")
        self.assertNotIn("<th>right answers</th>", cards)
        self.assertIn('School maths: not asked: made for translation. The questions are school maths in text. The publisher says what this model is for: '
                      '“A &quot;small&quot; translator” (example.org/q, read on 26 December 2026).', after)

        def colours(text):
            return [(css, re.sub("<.*", "", number)) for css, number in re.findall(r'<td class="([^"]*)">(.*?)</td>', text.partition('<div class="narrow">')[0])]
        self.assertEqual(colours(after), colours(before), "every colour stays")
        # A model with a number of one runtime only stands in the tables of all measures.
        self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
        self.results.session("2026-12-23", [self.pair()[0], *others], run="0001")
        judge.right_answers.not_asked.cache_clear()
        with unittest.mock.patch.object(judge.right_answers, "not_asked_lines", return_value=(line,)):
            after = self.page()
        self.assertEqual((after.count(cell), len(re.findall(card.format("card"), after, re.S)), after.count(below)), (1, 1, 1))

    def test_built_in_gpu_has_its_own_table_and_single_runtime_fold(self):
        self.subject = ()
        rows = [("litert-lm-gpu", "v0.21.0", 100, 1000), ("litert-lm-gpu-igpu", "v0.21.0", 20, 200), ("llama.cpp-gpu", "b13368", 50, 500)]
        self.results.session("2026-12-23", rows, run="0001")
        text = self.page()
        self.assertEqual(text.count('<table class="lead">'), 2)
        separate, own = re.findall(r'<table class="lead">.*?</table>', text, re.S)
        self.assertNotIn("integrated GPU", separate)
        self.assertIn('<td>50.0', separate)
        self.assertNotIn("worst", separate)
        self.assertIn(' · built-in GPU<small>', own)
        self.assertIn('>20.0<', own)
        self.assertIn(' · built-in GPU: 1 model with a number of one runtime only</summary>', text)
        self.assertIn(' · built-in GPU<small>', text.split('<table class="lead wide">')[-1])

    def test_a_gap_that_chance_hardly_gives_is_not_called_zero_times(self):
        self.count("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64, "1111111111")
        self.count("llama.cpp", "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a)", self.GGUF, "b" * 64, "0000000000")
        self.assertEqual(self.answers(*self.pair()), ["10/10", "0/10"])
        self.assertIn("chance alone would split them this unevenly fewer than 1 time in 100 (exact McNemar test, p = 0.002)", self.text)

    def test_two_sentences_with_one_reason_name_their_speeds(self):
        reason = "this holds for every row of this table: files of different bits."
        for texts, said in (((f"Except for A, {reason}", f"Except for B and A, {reason}"), [f"Decode: except for A, {reason}", f"Prompt speed: except for B and A, {reason}"]),
                            ((f"T{reason[1:]}", f"Except for A, {reason}"), [f"Decode: {reason}", f"Prompt speed: except for A, {reason}"]),
                            ((f"Except for A, {reason}",) * 2, [f"Except for A, {reason}"]), ((f"Except for A, {reason}", ""), [f"Except for A, {reason}"])):
            with unittest.mock.patch.object(judge, "table_note", side_effect=[(text, {}) for text in texts]):
                self.assertEqual(list(page_module.Colours({}, [], [], standings.SPEEDS).sentences), said)

    def test_a_sentence_names_every_speed_it_is_about(self):
        reason = "this holds for every row of this table: other number of threads."
        with unittest.mock.patch.object(judge, "table_note", side_effect=[(text, {}) for text in (f"Except for A, {reason}", f"Except for A, {reason}", f"T{reason[1:]}", "")]):
            self.assertEqual(list(page_module.Colours({}, [], [], standings.METRICS).sentences), [f"Decode and prompt speed: except for A, {reason}", f"First token: {reason}"])

    def test_a_whole_reason_is_kept_where_its_few_words_are_there(self):
        """And its place names the test, where it is not the one of the first tables."""
        colours, end = page_module.Colours({}, [], [], standings.SPEEDS), page_module.End()
        colours.of["r", "decode_tps"] = types.SimpleNamespace(notes={"MLX": [("ended early", "one side ended early")]}, why={}, marks={})
        colours.name["r"], colours.place["r"] = "A-1B", "Some phone GPU"
        with unittest.mock.patch.object(page_module, "END", end):
            self.assertEqual(colours.number({"id": "r", "model": "A 1B", "label": ""}, "MLX", "decode_tps", [("ended early", "the reply ended after 23 tokens (limit 128)")]), ("", page_module.MARK))
        self.assertEqual([list(places) for places in end.reasons.values()], [["MLX, A 1B, Some phone GPU"]] * 2)
        self.assertIn("The reply ended after 23 tokens (limit 128).", end.reasons)
        self.assertEqual(list(colours.words), ["ended early"])
        rows = [{"id": task, "device": "Some phone", "processor": "GPU", "task": task, "model": "A 1B", "label": task, "cells": {}} for task in (standings.HEAD_TASK, "short-chat")]
        place = page_module.Colours({"folder": types.SimpleNamespace(named=list)}, rows, [], ()).place
        self.assertEqual([place[row["id"]] for row in rows], ["Some phone GPU", "Some phone GPU (a short question)"])

    def test_cpu_inventory_from_runs_or_their_summary(self):
        import answers
        root = Path(self.results.path).parent
        pins = list(judge.right_answers.cpu_files(school_maths.ROOT))
        runs = []
        for f in pins:
            arm, engine = ("onnxruntime-genai-cpu", "0.20.0") if "graph" in f else ("executorch-xnnpack", "1.5.1")
            runs.append((arm, engine, 40, 800, dict(source=(f.get("made_from", f)["repo"], f["file"]), sha=f.get("graph", f["sha256"]))))
        self.results.session("2026-12-23", runs, run="0001")
        self.results.summary()
        inventory = root / "files.json"
        patch = unittest.mock.patch.object
        with patch(answers.compare, "ROOT", root), patch(answers.compare, "this_computer", return_value="linux-cpu"), \
                patch(answers.compare, "require_memory"), patch(answers, "installed", return_value=True), \
                patch(answers.model_list, "compiled_ids", return_value={}), patch(answers, "on_main", side_effect=AssertionError), \
                patch(answers.bench_common, "left_out_records", return_value=set()):
            for raw in (True, False):
                if not raw:
                    (root / "results/raw").rename(root / "away")
                for flags in ([], ["--runtime", "executorch", "--runtime", "onnxruntime-genai"]):
                    with self.subTest(raw=raw, flags=flags):
                        self.assertEqual(answers.main(["--missing", "--inventory", str(inventory), "--include-counted", *flags]), 0)
                        self.assertEqual(sorted(f["sha256"] for f in json.loads(inventory.read_bytes())), sorted(f["sha256"] for f in pins))

    def test_a_count_stands_alone_beside_an_uncounted_file(self):
        self.count("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64, "1111100000")
        self.count("llama.cpp", "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a)", self.GGUF, "c" * 64, "0111111000")
        self.assertEqual(self.answers(*self.pair())[0], "5/10")

    def test_a_count_joins_a_speed_by_the_content_of_the_file_only(self):
        """The names of both files are right, and the runs of one of them did not record which content they used."""
        self.count("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64, "1111100000")
        self.count("llama.cpp", "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a)", self.GGUF, "b" * 64, "0111111000")
        self.assertEqual(self.answers(self.pair()[0], ("llama.cpp", "b13368", 80, 900, {"source": self.GGUF}))[0], "5/10")
        self.assertNotIn("6 of 10", self.text)
        line = {"arm": "llama.cpp", "processor": "CPU", "repo": self.GGUF[0], "file": self.GGUF[1], "model": "Qwen 3 0.6B",
                "current": {"sha256": "", "engine": "b13368", "arm": "llama.cpp"}}
        self.assertIsNone(asked.count(line))
        self.assertIn("does not say which content (sha256) it ran", page_module.why_no_answers(line))
        self.assertEqual(page_module.asked_when({"date": "2026-12-23", "days": {"2026-12-17": 7, "2026-12-23": 3}, "on": "Linux x86_64", "backend": "cpu", "engine": "litert-lm 0.21.0"}),
                         "Asked on 17 December 2026 and 23 December 2026 on Linux x86_64, CPU, with LiteRT-LM 0.21.0.")
        line["current"]["sha256"] = "c" * 64
        self.assertIn("is not the one recorded for this row", page_module.why_no_answers(line))
        line["current"]["sha256"] = "b" * 64
        self.assertEqual(asked.count(line)["right"], 6)
        # a record that names the files its run opened: every counted run has to have opened the file that was asked
        record = {"model": {"file": self.GGUF[1]}, "conditions": {"openedFiles": [{"file": "config.json", "sha256": None}, {"file": self.GGUF[1], "sha256": "b" * 64}]}}
        opened, silent = (records._details(types.SimpleNamespace(results=self.stored, raw=self.stored), os.path.join(self.stored, "x.json"), one, "") for one in (record, {}))
        self.assertEqual((opened["_opened"], opened["_sha256"], silent["_opened"]), (("b" * 64,), "", ()))
        for runs, right in (([opened, opened], 6), ([opened, silent], None), ([], None)):
            line["current"].update(sha256="", rows=runs)
            self.assertEqual((asked.count(line) or {}).get("right"), right)

    def test_too_few_right_answers_stand_in_the_rows_of_their_model(self):
        said = "Few right answers for this model: these counts say little about how good a file is."
        llama = "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a)"
        ours, theirs = ("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64), ("llama.cpp", llama, self.GGUF, "b" * 64)
        other = ("llama.cpp", llama, ("ggml-org/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q8_0.gguf"), "c" * 64)
        stranger = ("llama.cpp", llama, ("ggml-org/Qwen3-1.7B-GGUF", "Qwen3-1.7B-Q8_0.gguf"), "c" * 64)
        _, sha, repo, _ = judge._mlx_files()[1][judge._one_model("Qwen3-0.6B"), 4]
        mlx = ("mlx-swift", "mlx-lm 0.32.2", (repo,), sha)
        first, counted = None, judge.right_answers.counted
        for counts, few in (([], False), ([(ours, 41, 300), (theirs, 11, 300)], True), ([(ours, 59, 300)], True), ([(ours, 60, 300), (theirs, 0, 300)], False),
                            # A counted file of the model that is in no row counts too, a file of another model does not.
                            ([(ours, 0, 300), (other, 100, 300)], False), ([(ours, 0, 300), (stranger, 300, 300)], True),
                            # MLX's own count decides alone where there is one.
                            ([(ours, 100, 300), (mlx, 59, 300)], True), ([(ours, 11, 300), (mlx, 60, 300)], False),
                            ([(ours, 100, 300), (mlx, 263, 1319)], True), ([(ours, 11, 300), (mlx, 264, 1319)], False)):
            with self.subTest([(x[0], right, of) for x, right, of in counts]):
                self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
                shutil.rmtree(os.path.join(self.stored, asked.STORED[1]), ignore_errors=True)
                for x, right, of in counts:
                    self.count(*x, "1" * right + "0" * (of - right))
                self.forget()
                with unittest.mock.patch.object(judge.right_answers, "counted", return_value=counted(self.stored)):
                    numbers = self.answers(*self.pair())
                self.assertEqual(numbers, [f"{right}/300" for x, right, _ in counts if x in (ours, theirs)])
                wide, _, cards = self.text.partition('<div class="narrow">')
                self.assertEqual((said in wide, said in cards.partition("</section>")[0]), (few, few))
                colours = [(css, re.sub("<.*", "", number)) for css, number in re.findall(r'<td class="([^"]*)">(.*?)</td>', self.text)]
                first = first or colours
                self.assertEqual(colours, first, "every colour stays")
        rows = [{"id": n, "model": n, "cells": {}} for n in "ab"]
        with unittest.mock.patch.object(asked, "rights", return_value=["0" * 300]):
            self.assertEqual(page_module.few_right_words(rows, dict.fromkeys("ab", {"x": "0 of 300"})), f'<p class="notes">{said.replace("this model", "a and b")}</p>')
            self.assertEqual(page_module.few_right_words(rows, {"a": {}, "b": {}}), "", "a row without a number needs no sentence")

    def test_an_mlx_count_joins_the_folder_and_each_pinned_shard(self):
        repo = "mlx-community/gemma-4-12B-it-4bit"
        folder = next(f for model in asked.model_list.load()["models"] for f in model["files"] if f["repo"] == repo)
        first, second = [f["sha256"] for f in public_files.load(public_files.TABLE)[1][repo.lower()]
                         if f["revision"] == folder["revision"]]
        arm = "mlx-swift"
        line = {"repo": repo, "file": "", "model": "Gemma 4 12B", "processor": "GPU", "arm": arm,
                "current": {"sha256": first, "engine": "3.33.0", "arm": arm}}
        self.count(arm, "mlx-lm 0.32.2", (repo,), folder["sha256"], "1111110000")
        for sha in (first, second, " / ".join((first, second))):
            with self.subTest(sha=sha):
                line["current"]["sha256"] = sha
                words = page_module.asked_facts(line)
                self.assertEqual(words.count("School maths: 6 of 10 right"), 1)
                self.assertIn("Asked with MLX's Python package 0.32.2", html.unescape(words))
        line["current"].update(sha256="", rows=[{"_opened": [second]}])
        self.assertEqual(asked.count(line)["right"], 6)
        for different in (dict(line, file="b" * 40), dict(line, repo="other/gemma-4-12B-it-4bit"),
                          dict(line, current=dict(line["current"], rows=[]))):
            self.assertIsNone(asked.count(different))
        self.count(arm, "mlx-lm 0.32.2", (repo,), first, "1111111100", date="2026-12-24")
        asked.counted.cache_clear()
        line["current"]["sha256"] = folder["sha256"]
        self.assertEqual(asked.count(line)["right"], 8)
        line["current"]["sha256"] = first
        self.assertEqual(asked.count(line)["right"], 8)

    def test_a_file_with_less_room_keeps_its_count_beside_the_other(self):
        """One file holds 2,048 tokens of the question and the reply together, the other one was given as many for the reply alone."""
        room = "2,048 tokens for the prompt and the reply together"
        self.count("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64, "1111100000", cut=2, room=room)
        self.count("llama.cpp", "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a)", self.GGUF, "b" * 64, "0111111000", cut=1)
        self.assertEqual(sorted(set(self.answers(*self.pair()))), ["5/10", "6/10"])
        self.assertIn(f"2 of the 10 replies had not ended within {room}; they count as wrong", self.text)
        self.assertIn("1 of the 10 replies had not ended within 2,048 tokens for the reply; they count as wrong", self.text)
        self.assertIn(f"The files had different room for a reply (LiteRT-LM {room}, 2 of 10 replies had not ended; llama.cpp 2,048 tokens for the reply, 1 of 10 replies "
                      "had not ended), and each count is what the file did under its own condition.", self.text)
        self.assertIn(f"Replies that had not ended within {room}: 2.", self.text)
        self.assertIn("Cut at the limit of 2,048 tokens: 1.", self.text)

    def test_one_count_under_two_names_is_one_count(self):
        """LiteRT-LM on the CPU and on the integrated GPU of a laptop, one file: asked once."""
        self.count("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64, "1111100000")
        line = {"arm": "litert-lm-gpu", "processor": "GPU", "repo": self.LITERT[0], "file": self.LITERT[1], "model": "Qwen 3 0.6B",
                "current": {"sha256": "a" * 64, "engine": "v0.21.0", "arm": "litert-lm-gpu"}}
        other = {**line, "arm": "llama.cpp-gpu", "repo": self.GGUF[0], "file": self.GGUF[1],
                 "current": {"sha256": "b" * 64, "engine": "b13368", "arm": "llama.cpp-gpu"}}
        cells = {"LiteRT-LM": line, "LiteRT-LM (integrated GPU)": line, "llama.cpp": other}

        row = {"processor": "GPU", "cells": cells}
        self.assertEqual(page_module.answer_numbers(row, list(cells)), {"LiteRT-LM": "5 of 10", "LiteRT-LM (integrated GPU)": "5 of 10"})
        self.count("llama.cpp", "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a)", self.GGUF, "b" * 64, "0111111000")
        self.forget()
        self.assertEqual(page_module.answer_numbers(row, list(cells)), {"LiteRT-LM": "5 of 10", "LiteRT-LM (integrated GPU)": "5 of 10", "llama.cpp": "6 of 10"})
        self.assertEqual(page_module.by_record(asked.counts(cells)), [["LiteRT-LM", "LiteRT-LM (integrated GPU)"], ["llama.cpp"]])
        self.assertEqual([gap[:2] for gap in page_module.gaps(asked.counts(cells))], [("LiteRT-LM", "llama.cpp")])

    def test_how_sure_a_gap_is_has_one_rule_for_every_pair(self):
        """Only the questions that one of the two had right say anything: 20 against 36 is rare by chance, 18 against 20 is not."""
        def pair(first, second, both=100, neither=20):
            return ("1" * first + "0" * second + "1" * both + "0" * neither, "0" * first + "1" * second + "1" * both + "0" * neither)

        for first, second, p, words in ((20, 36, 0.044, 0), (36, 20, 0.044, 0), (18, 20, 0.87, 1), (0, 0, 1, 1), (0, 5, 0.0625, 1), (0, 6, 0.03125, 0)):
            found = asked.gap(*pair(first, second))
            self.assertEqual(found[:2], (first, second))
            self.assertAlmostEqual(found[2], p, 2)
            self.assertEqual(found[3], asked.GAP_WORDS[words])

    def test_three_counts_say_it_for_each_pair(self):
        right = {"LiteRT-LM": "1" * 10 + "0" * 10, "llama.cpp": "1" * 9 + "0" * 11, "MLX": "0" * 20}
        counts = {rt: {"record": {"path": rt, "right": text}} for rt, text in right.items()}
        self.assertEqual([(one, two, said[-1]) for one, two, said in page_module.gaps(counts)], [
            ("LiteRT-LM", "llama.cpp", "too close to tell apart"), ("LiteRT-LM", "MLX", "a gap that chance alone would rarely give"),
            ("llama.cpp", "MLX", "a gap that chance alone would rarely give")])

    def test_counts_of_different_questions_or_limits_are_shown_and_not_compared(self):
        self.results.session("2026-12-23", list(self.pair()), run="0001")
        for other in ({"questions": {"set": "others", "words": "x"}}, {"token_limit": 1024}):
            with self.subTest(other=other):
                self.count("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64, "1111100000")
                self.count("llama.cpp", "llama.cpp version: 1.2.0-dev (build 13368, commit 7b923e60a)", self.GGUF, "b" * 64, "0111111000", **other)
                self.forget()
                self.assertEqual(self.answers(), ["5/10", "6/10"])
                self.assertNotIn("McNemar", self.text)

    def test_the_page_chooses_one_span_and_keeps_the_first_300_beside_speeds(self):
        lite = ("litert-lm", "litert-lm 0.21.0", self.LITERT, "a" * 64)
        llama = ("llama.cpp", "llama.cpp version: 1.2.0-dev (build 13368)", self.GGUF, "b" * 64)
        ones = "1" * 1319
        self.results.session("2026-12-23", list(self.pair()), run="0001")
        for right, n, visible, only, words in (
            ("0" * 8 + "1" * 1311, 1319, 292, (8, 8), "no difference was seen"),
            ("1" * 300 + "0" * 8 + "1" * 1011, 1319, 300, (8, 0), "a gap that chance alone would rarely give"),
            ("0" * 8 + "1" * 292, 300, 292, (8, 0), "a gap that chance alone would rarely give"),
        ):
            with self.subTest(n=n, visible=visible, only=only):
                self.count(*lite, ("1" * 300 + "0" * 8 + "1" * 1011 if only == (8, 8) else ones),
                           questions=school_maths.question_info(1319), cut=int(only == (8, 8)), cut_replies=[307] if only == (8, 8) else [])
                self.count(*llama, right, questions=school_maths.question_info(n), cut_replies=[])
                self.forget()
                expected = ["300/300", f"{visible}/300"]
                self.assertEqual(self.answers(), expected)
                found = re.findall(r"of (300|1,319) questions: (.*?)\. ([0-9]+) questions? only LiteRT-LM had right, ([0-9]+) only llama.cpp", self.text)
                self.assertEqual(len(found), 1)
                span, verdict, first, second = found[0]
                self.assertEqual((span, int(first), int(second)), (f"{n:,}", *only))
                self.assertIn(words, verdict)
                if only == (8, 8):
                    self.assertIn("95 % interval", verdict)
                self.assertNotIn("1 of 300 replies cut", self.text)
                folder = Path(self.stored) / "results/school-maths/2026-12-23"
                for path in folder.glob("*.jsonl"):
                    path.unlink()

    def test_the_newest_version_comes_first_and_then_the_whole_set(self):
        line = {"arm": "litert-lm", "processor": "CPU", "repo": self.LITERT[0], "file": self.LITERT[1], "model": "Qwen 3 0.6B",
                "current": {"sha256": "a" * 64, "engine": "v0.21.0", "arm": "litert-lm"}}
        for day, (number, n, chosen) in enumerate((("0.9.0", 1319, ("0.9.0", 1319)), ("0.21.0", 300, ("0.21.0", 300)), ("0.21.0", 1319, ("0.21.0", 1319)),
                                                   ("0.21.0", 300, ("0.21.0", 1319)), ("0.20.1", 1319, ("0.21.0", 1319))), 1):
            self.count("litert-lm", f"litert-lm {number}", self.LITERT, "a" * 64, "1" * n, date=f"2026-12-0{day}",
                       questions=school_maths.question_info(n), cut_replies=[])
            self.forget()
            record = asked.count(line)["record"]
            self.assertEqual((asked.version(record)[1], len(record["right"])), chosen)

    def test_no_discordant_answers_still_have_a_range(self):
        self.assertEqual(asked.no_difference(0, 0, 1319),
                         "no difference was seen (95 % interval for the first minus the second, -0.3 to +0.3 percentage points)")

    def test_a_copy_without_the_checks_calls_nothing_unchecked(self):
        """A sparse checkout, as a weekly run on GitHub has it: the line is left out, and the page says once why."""
        os.remove(os.path.join(self.stored, "results", "answer-check", "2026-12-19"))
        for day in ("2026-12-20", "2026-12-21", "2026-12-22"):
            os.remove(os.path.join(self.stored, "results", "answer-check", day))
        self.results.session("2026-12-23", list(self.pair()), run="0001")
        page = self.page()
        self.assertNotIn("not checked", page)
        self.assertNotIn('class="asked"', page)
        self.assertEqual(page.count("does not have the stored checks of what each file answers (results/answer-check)"), 1)

    def test_the_weekly_run_on_github_checks_out_what_the_page_reads(self):
        with open(os.path.join(records.ROOT, ".github", "workflows", "cloud-week.yml")) as fh:
            patterns = re.search(r"sparse-checkout: \|\n((?: {12}\S+\n)+)", fh.read())[1].split()
        with open(os.path.join(records.ROOT, "docs", "cloud-week.md")) as fh:
            guide = re.search(r"git sparse-checkout set --no-cone ((?:'[^']+' ?)+)", fh.read())[1].replace("'", "").split()
        repo = os.path.join(self.stored, "repo")
        kept, left = [f"{folder}/2026-12-23/a.json" for folder in asked.STORED] + ["bench"], ["results/raw/one/a.json", "results/summary/runs.csv"]
        for path in kept + left:
            os.makedirs(os.path.dirname(os.path.join(repo, path)), exist_ok=True)
            open(os.path.join(repo, path), "w").close()
        git = ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.org"]
        for command in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "all"]):
            subprocess.run([*git, *command], check=True, capture_output=True)
        for some, gone in ((patterns, left), (guide, left[:1])):        # the job's checkout, and the one that the guide shows to a person
            subprocess.run([*git, "sparse-checkout", "set", "--no-cone", *some], check=True, capture_output=True)
            self.assertEqual([os.path.exists(os.path.join(repo, path)) for path in kept + gone], [True] * len(kept) + [False] * len(gone), some)

    def test_the_words_of_a_reply_without_an_end(self):
        """A loop is no cut: the record of LFM2-2.6B-Exp says Tuesday again and again until the limit."""
        found = [c for c in asked.checked()["litert-lm"] if any(r.endswith("LFM2-2.6B-Exp_int4_v0200.litertlm") for r in c["refs"])]
        self.assertEqual([asked.words(asked._load(c["answers"]["cpu"]["record"])) for c in found], ["4 of 4 right, 1 without an end"])


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    import in_parts
    sys.exit(in_parts.main())

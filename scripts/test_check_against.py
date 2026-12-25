#!/usr/bin/env python3
"""Tests of check_against.py: public sittings of this repo against each other, and small files made here.
No device, no network. python3 scripts/test_check_against.py"""
import contextlib
import csv
import functools
import glob
import hashlib
import html
import io
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from collections import Counter
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import check_against as ca  # noqa: E402
from bench_common import get_records, left_out_records  # noqa: E402
import hub_history  # noqa: E402
import render_leaderboard  # noqa: E402
from render_leaderboard import agreement, arm_row, ceilings_alike, why_not_counted  # noqa: E402

RUNS = os.path.join(ROOT, "results", "summary", "device-runs.csv")
OLD, NEW = ("results/raw/2026-12-20-dashboard-v1-s26-t-android", "results/raw/2026-12-23-dashboard-v1-s26-t-android")
LAB = "results/raw/2026-12-23-dashboard-v1-s26-ddp-m1q-36-android"
NATIVE = "results/raw/2026-12-23-dashboard-v1-s26-native-t-android"   # llama-bench on the phone, two launches a run
ALONE = "none known. Not known: device unit (neither side)"   # every condition a sheet can give is the same


_read_file, _held = ca.read_file, {}


def read_once(path, m):
    """ca.read_file, which reads the repository's own table (14 MB) once for all tests. Each call gets rows of its own."""
    if os.path.realpath(path) != os.path.realpath(RUNS):
        return _read_file(path, m)
    how = tuple(m.get(k) for k in ("skip_lines", "delimiter", "rows"))
    if how not in _held:
        _held[how] = _read_file(path, m)
    records, header, *rest = _held[how]
    return ([dict(r) for r in records], list(header), *rest)


ca.read_file = read_once


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        hub = mock.patch.object(hub_history, "fetch", side_effect=hub_history.NoAnswer("no network in a test"))
        real = hub_history.fetch
        self.hub = hub.start()
        self.hub.temp_original = real
        self.addCleanup(hub.stop)

    def need_records(self, *folders):
        """The README's small clone holds no results/raw: a test that reads records of ours is skipped there."""
        if not all(os.path.isdir(os.path.join(ROOT, f)) for f in folders):
            self.skipTest("the raw records are not here")

    def file(self, name, text):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(text if isinstance(text, str) else json.dumps(text))
        return path

    def pair(self, theirs, ours, *more):
        return self.bench(self.file("theirs.csv", SHEET + theirs), "--ours", self.file("ours.csv", SHEET + ours), *more)

    def table(self, name, rows):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        return path

    def bench(self, *argv):
        """(exit code, stdout + stderr, the rows of --csv)."""
        out, table = io.StringIO(), os.path.join(self.dir, "out.csv")
        if os.path.exists(table):
            os.remove(table)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = ca.main([*map(str, argv), "--csv", table])
        rows = []
        if os.path.exists(table):
            with open(table, encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
        return code, out.getvalue(), rows


@functools.cache
def runs_of():
    """{campaign: its rows of the repository's table}"""
    out = {}
    with open(RUNS, encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            out.setdefault(r["campaign"], []).append(r)
    return out


def sitting(campaign):
    return [dict(r) for r in runs_of()[campaign]]


SHEET = ("Device,Model,Runtime,Version,Accelerator,Prompt tokens,Output tokens,Run,Threads,File,Bits,Decode (tok/s),Prefill (tok/s),"
         "TTFT (ms),Date,SHA256,Context,Clock limit\n")


def line(device="Pixel 8a", model="Qwen3 0.6B", runtime="LiteRT-LM", version="0.21.0", accelerator="CPU", prompt=1024,
         output=256, run="first", threads=4, file="a-qwen3.litertlm", bits="int8", decode=20.0, prefill=100.0, ttft=1000,
         date="2026-12-01", sha=None, context=2048, clock=0):
    """A row that gives every condition. Another file name is another file, unless `sha` says otherwise."""
    sha = (hashlib.sha256(file.encode()).hexdigest() if file else "") if sha is None else sha
    return ",".join(map(str, (device, model, runtime, version, accelerator, prompt, output, run, threads, file, bits, decode,
                              prefill, ttft, date, sha, context, clock))) + "\n"


# the conditions of line(), for a small file that has no column for them
GIVEN = [x for name, value in dict(version="0.21.0", run="first", threads=4, file="a-qwen3.litertlm", bits="int8", context=2048, clock=0, output_tokens=256,
                                   file_sha256=hashlib.sha256(b"a-qwen3.litertlm").hexdigest()).items() for x in ("--set", f"{name}={value}")]


class Names(unittest.TestCase):
    def test_one_model_written_in_many_ways(self):
        for same in (("litert-community/Qwen3.5-0.8B", "Qwen 3.5 0.8B", "Qwen3.5 0.8B (Q4_K_M)",
                      "bartowski/Qwen_Qwen3.5-0.8B-GGUF", "bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M",
                      "/data/local/tmp/Qwen_Qwen3.5-0.8B-Q4_K_M.gguf", "mlx-community/Qwen3.5-0.8B-MLX-4bit"),
                     ("litert-community/gemma-4-E2B-it-litert-lm", "Gemma 4 E2B", "gemma4-e2b", "gemma_4_e2b",
                      "mlx-community/gemma-4-e2b-it-qat-OptiQ-4bit", "unsloth/gemma-4-E2B-it-GGUF"),
                     ("litert-community/LFM3-1.7B-LiteRT/mixed_int4_ekv2048", "LFM3 1.7B", "LiquidAI/LFM3-1.7B-GGUF"),
                     ("litert-local/Acme2.5-0.7B-wi8b64-main", "Acme 2.5 0.7B", "acme/Acme2.5-0.7B"),
                     ("litert-community/Qwen3-0.6B/dynamic_int8", "qwen3_0_6b_mixed_int4.litertlm", "Qwen3 0.6B int8")):
            self.assertEqual(len({ca.model_key(x) for x in same}), 1, {x: ca.model_key(x) for x in same})

    def test_other_models_stay_apart(self):
        names = ["Qwen3 0.6B", "Qwen3.5 0.8B", "Qwen3 1.7B", "Qwen3 4B", "Qwen3.5-4B", "Qwen3.5-4B-3D-Coder", "LFM3 1.7B",
                 "LFM3-VL-2B", "LFM3-Omni-2B", "LFM2-2.6B", "LFM2-2.6B-Exp", "Gemma 4 E2B", "Gemma 4 E4B", "Gemma 3n E2B",
                 "Qwen3-TTS-12Hz-0.6B-Base", "Qwen3-0.6B-Base", "Qwen3-ASR-0.6B", "MiniCPM5 1B", "MiniCPM5 2B",
                 "DeepSeek-R1-Distill-Qwen-1.5B", "Qwen2.5-1.5B", "LFM2.5-1.2B", "LFM2 1.2B", "granite-4.0-350m",
                 "granite-4.0-h-350m", "Qwen3 8B", "Qwen3 14B", "Llama 3.2 1B", "Llama 3.2 3B"]
        self.assertEqual(len({ca.model_key(x) for x in names}), len(names), sorted(map(ca.model_key, names)))

    def test_devices(self):
        self.assertEqual({ca.device_key(x) for x in ("SM-S942Q", "SM-S942U1", "Samsung Galaxy S26", "S26", "galaxy s26", "m1q-36",
                                                     "SM-S942U1 (DDP m1q-36)")}, {"galaxys26"})
        self.assertEqual(ca.device_key("Mac16,9"), ca.device_key("Mac Studio (M4 Max)"))
        self.assertEqual(ca.device_key("iPhone18,1"), ca.device_key("iPhone 17 Pro"))
        apart = ["Galaxy S26", "Galaxy S26+", "Galaxy S26 Ultra", "Galaxy S25", "SM-S938U1", "Pixel 8", "Pixel 8a", "Pixel 11 Pro", "Pixel 11",
                 "iPhone 17 Pro", "iPhone 17 Pro Max", "M4 Max", "Mac16,9"]
        self.assertEqual(len({ca.device_key(x) for x in apart}), len(apart))

    def test_engines(self):
        for words, want in ((("LiteRT-LM", "GPU"), ("litert-lm", "gpu", None)), (("litert-lm-cpu-ynnpack", None), ("litert-lm", "cpu", "ynnpack")),
                            (("llama.cpp", "Metal"), ("llama.cpp", "gpu", "metal")), (("llama.cpp-npu", None), ("llama.cpp", "npu", None)),
                            (("ExecuTorch XNNPACK", None), ("executorch", "cpu", "xnnpack")), (("mlx-swift", None), ("mlx", "gpu", "Swift package")),
                            (("mlx-lm", None), ("mlx", "gpu", "Python package")), (("MLX", None), ("mlx", "gpu", None)),
                            (("llama.cpp", None), ("llama.cpp", None, None)), (("core-ai-ane", None), ("core-ai", "npu", "ane"))):
            self.assertEqual(ca.engine_of(*words), want)
        with self.assertRaises(ca.CannotCompare):
            ca.engine_of("LiteRT-LM", "TPU")

    def test_runs(self):
        for word, want in (("1", "first"), ("2", "later"), ("cold", "first"), ("Warm", "later"), ("second run", "later"),
                           ("first ever", "first-ever"), ("True", "first"), ("False", "later")):
            self.assertEqual(ca.run_of(word), want)
        with self.assertRaises(ca.CannotCompare):
            ca.run_of("average")


class Numbers(unittest.TestCase):
    def test_decimal_mark(self):
        self.assertEqual(ca.decimal_mark(["152,7", "2.384,6"], "f"), ",")
        self.assertEqual(ca.decimal_mark(["152.7", "2,384"], "f"), ".")
        self.assertEqual(ca.decimal_mark(["2,384,000"], "f"), ".")
        for texts in (["152,7", "73.9"], ["2,384"]):
            with self.assertRaises(ca.CannotCompare):
                ca.decimal_mark(texts, "f")
        self.assertEqual([ca.number(x, ",") for x in ("2.384,6", "2.384", "48,3", "2 384,6")], [2384.6, 2384, 48.3, 2384.6])
        self.assertEqual([ca.number(x) for x in ("2,384.6", "OOM", "", None, True, "nan")], [2384.6] + [None] * 5)
        self.assertEqual([ca.number(x) for x in ("30 31", "1 20", "2 384 1", "2 384", "12'384.5", " 20 ", "1 234 567")], [None] * 3 + [2384, 12384.5, 20, 1234567])

    def test_headers(self):
        for header, want in (("TTFT (s)", ("ttft", "s")), ("ttft_ms", ("ttft", "ms")), ("decode_tps", ("decode", "tok/s")),
                             ("Prefill [tok/s]", ("prefill", "tok/s")), ("Peak memory GB", ("peak memory", "GB")),
                             ("Prompt tokens", ("prompt tokens", None)), ("TTFT (median)", ("ttft", None)), ("Decode (tokens / s)", ("decode", "tok/s")),
                             ("Prefill tokens/second", ("prefill", "tok/s")), ("First token (second)", ("first token", "s")), ("Run second", ("run second", None))):
            self.assertEqual(ca.split_header(header), want)


class PublicSittings(Case):
    """Two sittings of one phone, three days apart, both in results/summary/device-runs.csv."""

    def test_two_sittings_counted_again_by_other_code(self):
        self.need_records(OLD, NEW)
        code, text, rows = self.bench(RUNS, "--where", f"campaign={OLD}", "--ours-where", f"campaign={NEW}")
        self.assertEqual(code, 1, text)
        self.assertNotIn("no row of ours", {r["result"] for r in rows})
        columns = {"decode": "decode_tps", "prompt speed": "prefill_tps", "first token": "ttft_ms"}

        def plain(campaign):
            cells = {}
            for r in sitting(campaign):
                if arm_row([r])["n"]:
                    cells.setdefault((r["model_id"], r["runtime"], r["task"], r["cold_run"]), []).append(r)
            return cells
        old, new, seen = plain(OLD), plain(NEW), 0
        self.assertEqual(set(old), set(new))
        for (model, runtime, task, cold), theirs in old.items():
            for label, column in columns.items():
                a, b = ([float(r[column]) for r in side if r[column]] for side in (theirs, new[(model, runtime, task, cold)]))
                if not a or not b:
                    continue
                family = "llama.cpp cpu" if runtime == "llama.cpp" else runtime.replace("-cpu", " cpu").replace("-gpu", " gpu")
                hit, = [r for r in rows if (r["model"], r["runtime"], r["task"], r["number"]) == (model, family, task, label)
                        and r["run"].startswith("first" if cold == "True" else "second")]
                ma, mb = statistics.median(a), statistics.median(b)
                far = abs(mb - ma) > 0.05 * ma
                inside = min(b) <= ma <= max(b) and (max(b) - min(b)) <= 0.15 * mb
                word = "agree" if not far else "close" if inside else "differ"
                if runtime == "llama.cpp":  # between the two nights it had another version
                    word = "not compared"
                    self.assertEqual(hit["first_difference"], "version: b12986 theirs, b13368 ours")
                self.assertEqual((float(hit["theirs"]), float(hit["ours"]), hit["result"]), (round(ma, 3), round(mb, 3), word), hit)
                seen += word != "not compared"
        self.assertEqual(seen, sum(r["number"] in columns and r["result"] != "not compared" for r in rows))
        self.assertGreater(seen, 30)

    def test_decode_is_the_number_of_the_tables(self):
        """Where a table shows a phone's median, this program compares the same median."""
        _, _, rows = self.bench(RUNS, "--where", f"campaign={OLD}", "--ours-where", f"campaign={NEW}")
        cells, seen = {}, 0
        for r in sitting(NEW):
            cells.setdefault((r["model_id"], r["task"], "gpu" if "gpu" in r["runtime"] else "cpu"), []).append(r)
        for (model, task, accel), runs in cells.items():
            a = arm_row(runs)
            hit = {r["number"]: float(r["ours"]) for r in rows if r["model"] == model and r["task"] == task
                   and r["runtime"].endswith(accel) and r["run"].startswith("first")}
            if hit:
                self.assertEqual((hit["decode"], hit["prompt speed"]), (round(a["cold_median"], 3), round(a["prefill"], 3)))
                seen += 1
        self.assertEqual((len(cells), seen), (13, 13))

    def renamed(self, name, rows):
        """The same runs as another set's: a results folder of its own, whose records carry other names."""
        out = []
        for r in rows:
            new = r["source"].replace(".json", "_theirs.json")
            path = os.path.join(self.dir, "their", new)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            if not os.path.exists(os.path.join(ROOT, r["source"])):
                self.skipTest("the raw records are not here")
            shutil.copy(os.path.join(ROOT, r["source"]), path)
            out.append(dict(r, source=new))
        return self.table(f"their/results/summary/{name}", out)

    def test_planted_change(self):
        rows = sitting(NEW)
        code, text, got = self.bench(self.renamed("same.csv", rows), "--ours-where", f"campaign={NEW}")
        self.assertEqual((code, {r["result"] for r in got}), (0, {"agree", "not compared"}), text)
        for r in got:  # llama.cpp's short chats hold no command, so nobody knows their threads
            self.assertEqual(r["result"] == "not compared", (r["runtime"], r["task"]) == ("llama.cpp cpu", "short-chat"), r)
            self.assertEqual("threads (neither side)" in r["not_known"], r["result"] == "not compared")
        planted = [dict(r, decode_tps=float(r["decode_tps"]) * 1.12) if r["runtime"] == "litert-lm-gpu" and "Qwen3.5" in r["model_id"]
                   and r["task"] == "short-chat" else r for r in rows]
        code, text, got = self.bench(self.renamed("planted.csv", planted), "--ours-where", f"campaign={NEW}")
        self.assertEqual(code, 1, text)
        bad = [r for r in got if r["result"] not in ("agree", "not compared")]
        self.assertEqual([(r["model"], r["runtime"], r["task"], r["number"], r["result"], r["diff_pct"]) for r in bad],
                         [("litert-community/Qwen3.5-0.8B", "litert-lm gpu", "short-chat", "decode", "differ", "-10.71")])
        self.assertEqual(bad[0]["first_difference"], "none, all known ones are the same")

    def test_the_memory_is_the_steady_value_and_else_the_peak(self):
        """As render_leaderboard.memory_number: a middle that holds the load, which the summary does not call steady, is no number of a row."""
        rows = [dict(r, mem_way="middle", mem_footprint_median_mb="", mem_resident_median_mb="1000", mem_footprint_peak_mb="", mem_resident_peak_mb="1500")
                for r in sitting(NEW) if r["runtime"] == "litert-lm-cpu"]
        for theirs, ours, want in (("middle", "middle", {"1000.0"}), ("", "middle", {"1500.0"}), ("", "", {"1500.0"})):
            with self.subTest(theirs=theirs, ours=ours):
                sides = [self.table(f"{name}.csv", [dict(r, mem_way=way, campaign=f"results/raw/{name}", source_record=f"{name}-{i}") for i, r in enumerate(rows)])
                         for name, way in (("a", theirs), ("b", ours))]
                sets = [ca.load_set(path, "device-runs", side) for path, side in zip(sides, ("theirs", "ours"))]
                numbers = [n for p in ca.check(*sets, ca._tolerance(None)).pairs for n in p.numbers if n.name == "memory"]
                self.assertTrue(numbers)
                self.assertEqual({str(x) for n in numbers for x in (n.theirs, n.ours)}, want)

    def test_a_measurement_is_not_compared_with_itself(self):
        code, text, rows = self.bench(RUNS, "--where", f"campaign={NEW}", "--ours-where", f"campaign={NEW}")
        self.assertEqual((code, {r["result"] for r in rows}), (3, {"no row of ours"}), text)
        code, text, rows = self.bench(self.table("copy.csv", sitting(NEW)), "--ours-where", f"campaign={NEW}")
        self.assertEqual((code, {r["result"] for r in rows}), (3, {"no row of ours"}), text)

    def test_another_device_matches_nothing(self):
        rows = [dict(r, device="Pixel 11 Pro", source=r["source"] + "x") for r in sitting(OLD)]
        code, text, got = self.bench(self.table("other.csv", rows), "--ours-where", "device=SM-S942Q")
        self.assertEqual((code, {r["result"] for r in got}), (3, {"no row of ours"}), text)
        self.assertIn("ours has no Pixel 11 Pro. It has: SM-S942Q", text)

    def test_the_folder_of_one_run(self):
        """A run's folder gives the same rows as the table made from it."""
        if not os.path.isdir(os.path.join(ROOT, NEW)):
            self.skipTest("the raw records are not here")
        _, _, want = self.bench(RUNS, "--where", f"campaign={OLD}", "--ours-where", f"campaign={NEW}")
        code, text, got = self.bench(os.path.join(ROOT, OLD), "--ours", os.path.join(ROOT, NEW))
        keep = ("device", "model", "runtime", "task", "run", "number", "theirs", "ours", "result", "first_difference")
        self.assertEqual(sorted([r[k] for k in keep] for r in got), sorted([r[k] for k in keep] for r in want), text)
        self.assertEqual(code, 1)
        self.assertEqual({r["our_record"].split("/")[-2] for r in got}, {"app-path-android"})

    def test_the_unit_is_known_from_the_records(self):
        """One phone on two days is one unit; a lab phone of the same model is another."""
        if not all(os.path.isdir(os.path.join(ROOT, d)) for d in (OLD, NEW, LAB)):
            self.skipTest("the raw records are not here")
        _, text, rows = self.bench(RUNS, "--where", f"campaign={OLD}", "--ours-where", f"campaign={NEW}")
        self.assertNotIn("device unit", text)
        self.assertIn("none, all known ones are the same", {r["first_difference"] for r in rows})
        _, text, rows = self.bench(RUNS, "--where", f"campaign={LAB}", "--ours-where", f"campaign={NEW}")
        compared = [r for r in rows if r["ours"]]
        self.assertGreater(len(compared), 10)
        for r in compared:
            self.assertRegex(r["all_differences"], r"device unit: SM-S942U1 \(DDP m1q-36\) unit [0-9a-f]{6} theirs, SM-S942Q unit [0-9a-f]{6} ours")

    def test_a_command_without_a_thread_count_is_the_engines_default(self):
        """LiteRT-LM's records hold the command and it names no thread count; llama.cpp's says -t 4, or there is no command."""
        if not os.path.isdir(os.path.join(ROOT, NEW)):
            self.skipTest("the raw records are not here")
        _, text, rows = self.bench(RUNS, "--where", f"campaign={OLD}", "--ours-where", f"campaign={NEW}")
        self.assertEqual({(r["runtime"], r["task"]) for r in rows if "threads" in r["not_known"]}, {("llama.cpp cpu", "short-chat")})
        cpu = {(r["runtime"], r["model_id"]): dict(r, source="x.json") for r in sitting(NEW)
               if r["runtime"] in ("litert-lm-cpu", "llama.cpp") and r["task"].startswith("long-") and "Qwen3.5" in r["model_id"]}.values()
        theirs = {}
        for word in ("4", "engine default", "Default"):
            path = self.table("their.csv", [dict(r, Threads=word) for r in cpu])
            columns = json.load(open(os.path.join(ca.MAPS, "device-runs.json"), encoding="utf-8"))
            columns["columns"]["threads"] = "Threads"
            columns.pop("counting", None)
            _, text, rows = self.bench(path, "--map", self.file("map.json", columns), "--ours-where", f"campaign={NEW}")
            theirs[word] = {r["runtime"]: r["not_known"] + r["all_differences"] for r in rows if r["ours"]}
        self.assertIn("threads (not clear: 4 theirs, engine default ours)", theirs["4"]["litert-lm cpu"])
        self.assertNotIn("threads", theirs["4"]["llama.cpp cpu"])
        for word in ("engine default", "Default"):
            self.assertNotIn("threads", theirs[word]["litert-lm cpu"])
            self.assertIn("threads (not clear: engine default theirs, 4 ours)", theirs[word]["llama.cpp cpu"])

    def test_the_clock_limit_is_a_condition(self):
        """A CPU's number is compared when both limits were free at the start. How far the limit fell in the run does not count,
        and the GPU's numbers do not follow it."""
        for runtime in ("litert-lm-cpu", "litert-lm-gpu"):
            rows = [r for r in sitting(NEW) if r["runtime"] == runtime and r["task"].startswith("long-context")]
            for start, want in (("0.0", "agree"), ("4.9", "agree"), ("", "CPU clock limit (not in theirs)"),
                                ("40", "CPU clock limit: 40 % down at the start theirs, not down at the start ours")):
                changed = [dict(r, cpu_cap_start_drop_pct=start, cpu_cap_drop_pct="58") for r in rows]
                _, text, got = self.bench(self.renamed("clock.csv", changed), "--ours-where", f"campaign={NEW}")
                self.assertTrue(got and all(r["ours"] for r in got), text)
                cpu = runtime.endswith("cpu") and want != "agree"
                self.assertEqual({r["result"] for r in got}, {"not compared" if cpu else "agree"}, text)
                self.assertTrue(want == "agree" or want in text, text)
                self.assertEqual("differs and does not count here: CPU clock limit" in text, runtime.endswith("gpu") and start == "40")

    def test_the_old_prompt_clock(self):
        with open(RUNS, encoding="utf-8", newline="") as fh:
            old = next(r for r in csv.DictReader(fh) if r["runtime"] == "llama.cpp" and r["platform"] == "mac" and r["task"] == "short-chat"
                       and r["cold_run"] == "False" and r["timestamp"] < "2026-12-05")
        theirs = self.table("theirs.csv", [dict(old, source="x.jsonl", timestamp="2026-12-20T00:00:00Z", run_flags="")])
        for flags, left in (("prompt-clock-early", True), ("another,prompt-clock-early", True), ("", False)):
            if flags.startswith("another") and "run_ended_n" in arm_row([old]):
                continue  # there a flag nobody knows leaves the whole run out
            _, text, rows = self.bench(theirs, "--ours", self.table("ours.csv", [dict(old, run_flags=flags)]))
            self.assertEqual("prompt speed" in [r["number"] for r in rows], not left, text)
            self.assertIn("decode", [r["number"] for r in rows])
            self.assertEqual("prompt speed left out: until 2026-12-05" in text, left, text)

    def test_a_file_made_for_the_gpu_stands_beside_our_number(self):
        run = next(r for r in sitting(NEW) if r["runtime"] == "litert-lm-cpu" and r["task"] == "short-chat" and arm_row([r])["n"])
        for file, said in (("LFM3-1.7B_mixed_int4_gpu_ekv2048.litertlm", True), ("LFM3-1.7B_mixed_int4_ekv2048.litertlm", False)):
            ours = dict(run, model_file=file)
            theirs = self.table("theirs.csv", [dict(ours, source="x.jsonl", timestamp="2026-12-20T00:00:00Z")])
            _, text, rows = self.bench(theirs, "--ours", self.table("ours.csv", [ours]))
            self.assertIn("decode", [r["number"] for r in rows], text)
            self.assertEqual("ran with the file made for the GPU" in text, said, text)

    def test_what_a_reply_says_of_our_number_stands_beside_it(self):
        run = next(r for r in sitting(NEW) if r["runtime"] == "litert-lm-cpu" and r["task"] == "short-chat" and arm_row([r])["n"])
        theirs = self.table("theirs.csv", [dict(run, source="x.jsonl", timestamp="2026-12-20T00:00:00Z")])
        for change, want in (({"text_check": "MARKED:reply-repeats-itself"}, "; the reply repeats itself"),
                             ({"run_flags": "reply-stopped-58-of-128"}, "; the reply ended after 58 tokens (limit 128)"),
                             ({"run_flags": "reply-in-portuguese"}, "; the reply is in Portuguese, to an English question"), ({}, "")):
            _, text, rows = self.bench(theirs, "--ours", self.table("ours.csv", [dict(run, **change)]))
            self.assertIn("decode", [r["number"] for r in rows])
            self.assertEqual("; the reply " in text, bool(want), text)
            self.assertIn(want, text)


class MacAndIPhone(Case):
    """A sheet that gives every condition, beside stored runs of the Mac and the iPhone: ours has to know its own side of each."""
    MAC = "results/raw/2026-12-23-dashboard-v1-m4max-oc-qwen3-5-9b-w8-mac"
    PHONE = "results/raw/2026-12-04-dashboard-v1-iphone18pro-v0201-r9-ctx-ios"
    LFM3 = "results/raw/2026-12-23-dashboard-v1-iphone18pro-lfm3native-ios"
    HEAD = SHEET[:-1] + ",Model revision,Which repetition counts\n"

    def beside(self, campaign, revision="", counted="", **row):
        if not os.path.isdir(os.path.join(ROOT, campaign)):
            self.skipTest("the raw records are not here")
        theirs = line(run="second", **row)[:-1] + f",{revision},{counted}\n"
        _, text, rows = self.bench(self.file("t.csv", self.HEAD + theirs), "--ours-where", f"campaign={campaign}")
        self.assertTrue(rows, text)
        return rows[0]["not_known"], rows[0]["all_differences"], text

    def test_every_runtime(self):
        gguf = dict(device="iPhone 18 Pro", model="LiquidAI/LFM2-2.6B-GGUF", runtime="llama.cpp", version="b12973", accelerator="CPU", bits="Q4_K_M",
                    file="LFM2-2.6B-Q4_K_M.gguf", sha="384bc877b6c37064982f96885bef69e4475919f5969218ed4e3b9399ae0340df")
        mlx = dict(device='"Mac16,9"', model="mlx-community/Qwen3.5-9B-MLX-8bit", runtime="mlx-swift", accelerator="GPU", bits="8bit", file="", sha="",
                   version="ca661dc6885f8603e911746838b60d312439a368", threads="", context="", clock="")
        lfm3 = dict(device="iPhone 18 Pro", model="litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048", version="0.21.0", bits="", threads="default",
                    file="LFM3-1.7B_mixed_int4_gpu_ekv2048.litertlm", sha="e8c6469c94b13bc713dee589ffa52dcffcd2d66dff416e8923467cbb9b718b64")
        for campaign, more, row in (
                (self.PHONE, dict(counted="runs 2 to 4 of 4"), gguf), (self.PHONE, dict(counted="run 3 of 4"), gguf),
                (self.MAC, dict(counted="runs 2-4"), dict(gguf, device='"Mac16,9"', model="unsloth/Qwen3.5-9B-GGUF/Qwen3.5-9B-Q8_0", version="b13368", accelerator="GPU",
                                                          bits="Q8_0", file="Qwen3.5-9B-Q8_0.gguf", sha="809626574d0cb43d4becfa56169980da2bb448f2299270f7be443cb89d0a6ae4")),
                (self.MAC, dict(revision="84f7c2deea248d8df56240f88102def51c7ed5d6"), mlx), (self.LFM3, {}, lfm3)):
            unknown, differs, text = self.beside(campaign, **more, **row)
            self.assertEqual((differs, "NOT COMPARED" in text), ("", False), text)
        for more, row, want in ((dict(counted="run 1 of 4"), gguf, "repetition"), (dict(counted="mean of 5"), gguf, "repetition"),
                                (dict(counted="runs 2 to 4"), dict(gguf, threads=6), "threads"), (dict(counted="runs 2 to 4"), dict(gguf, clock=30), "clock")):
            unknown, differs, text = self.beside(self.PHONE, **more, **row)
            self.assertTrue(want in differs + unknown and "NOT COMPARED" in text, (want, text))


class CloudWeek(Case):
    """The folder a weekly run on cloud phones leaves: records in app-path-*/ and a SESSION.json."""

    def record(self, i, runtime, model, decode, low, task="short-chat"):   # a long input counts under any clock limit (cpu-cap-rule)
        return {"schemaVersion": 1, "id": f"id-{runtime}-{i}", "runtime": runtime, "engineVersion": "v0.21.0",
                "model": {"id": model, "quantization": "int8", "file": "a_qwen3_06b.litertlm", "sha256": "ab" * 32}, "task": task,
                "timestamp": f"2026-12-24T01:0{i}:00Z",
                "device": {"serialSha256": "c0ffee" * 10, "modelIdentifier": "SM-S942U1", "systemName": "Android", "systemVersion": "16", "ddp": {"deviceId": "m1q-36"}},
                "conditions": {"cpusAllowedList": "0-7", "cpuMaxFreqMHz": {"policy0": {"min": low, "start": low, "hw": 1000, "cpus": "0-7"}},
                               "contextTokens": 2048, "protocolFlags": ["cpu-capped"] if low < 1000 else [],
                               "engineCommand": "./engine --num_cpu_threads=6 --x"},
                "metrics": {"promptTokensPerSecond": 500.0, "decodeTokensPerSecond": decode, "coldRun": False, "promptTokenCount": 1024,
                            "generatedTokenCount": 256, "firstTokenLatencyMS": 2000.0, "initialThermalState": "nominal"}}

    def folder(self, schema):
        base = "week/raw/2026-12-24-cloud-week-m1q-36-android"
        for i in range(1, 4):
            self.file(f"{base}/app-path-android/cpu_{i}.json", self.record(i, "litert-lm-cpu", "litert-community/Qwen3-0.6B", 30.0 + i, 700))
            self.file(f"{base}/app-path-android/gpu_{i}.json", self.record(i, "litert-lm-gpu", "litert-community/Qwen3-0.6B", 60.0 + i, 1000))
        self.file(f"{base}/SESSION.json", {"schema": schema, "state": "partial", "rows_without_number": [
            {"row": "android llama.cpp unsloth/Qwen3-0.6B-GGUF native-benchmark-1024x256 runs=3", "reason": "the phone never came"}]})
        return os.path.join(self.dir, base)

    def their(self, **more):
        both = dict(device="SM-S942U1", prefill=500, ttft=2000, run="second", threads=6, sha="ab" * 32, clock=31, **more)
        return self.file("their.csv", SHEET + line(decode=32, **both) + line(accelerator="GPU", decode=62, **both)
                         + line(**dict(both, runtime="llama.cpp", version="b13368")))

    def test_a_run_of_cloud_phones(self):
        folder = self.folder("cloud-week-session.v1")
        code, text, rows = self.bench(self.their(), "--ours", folder)
        self.assertEqual(code, 0, text)
        self.assertEqual({r["runtime"]: r["result"] for r in rows},
                         {"litert-lm cpu": "agree", "litert-lm gpu": "agree", "llama.cpp cpu": "no row of ours"})
        self.assertIn("the clock limit fell in 3 of 3 runs, by up to 30 %", text)
        self.assertIn("has no number: the phone never came", text)
        self.assertIn("not known: device unit (not in theirs)", text)
        self.assertEqual(self.bench(self.their(), "--ours", folder, "--need-all")[0], 2)
        # the results folder above it, once with the records alone and once with the summary build_summary.py makes
        week = os.path.join(self.dir, "week")
        subprocess.run([sys.executable, os.path.join(HERE, "build_summary.py"), "--raw-dir", os.path.join(week, "raw"),
                        "--out-dir", os.path.join(week, "summary")], check=True, stdout=subprocess.DEVNULL)
        again = self.bench(self.their(), "--ours", week)
        self.assertEqual(again[0], 0, again[1])
        self.assertEqual([(r["runtime"], r["ours"], r["result"], r["all_differences"]) for r in again[2]],
                         [(r["runtime"], r["ours"], r["result"], r["all_differences"]) for r in rows])

    def test_only_the_runs_of_cloud_phones_count_under_a_low_limit(self):
        """Two runs in one results folder: the one of cloud phones keeps its rule to itself."""
        self.folder("cloud-week-session.v1")
        other = "week/raw/2026-12-25-own-phone-android"
        for i in range(1, 4):
            record = self.record(i, "litert-lm-cpu", "litert-community/Qwen3-1.7B", 30.0 + i, 700)
            self.file(f"{other}/app-path-android/cpu_{i}.json", dict(record, id=f"own-{i}"))
        self.file(f"{other}/SESSION.json", {"schema": "another.v1"})
        both = dict(device="SM-S942U1", decode=32, prefill=500, ttft=2000, run="second", threads=6, sha="ab" * 32, clock=30)
        their = self.file("t.csv", SHEET.replace("TTFT (ms)", "TTFT printed (ms)") + line(**both) + line(model="Qwen3 1.7B", **both))
        _, text, rows = self.bench(their, "--ours", os.path.join(self.dir, "week"))
        self.assertEqual([(r["model"], r["result"]) for r in rows], [("Qwen3 0.6B", "agree")] * 3 + [("Qwen3 1.7B", "no row of ours")], text)

    def test_a_low_clock_limit_elsewhere(self):
        folder = self.folder("another.v1")
        code, text, rows = self.bench(self.their(), "--ours", folder)
        self.assertEqual({r["runtime"]: r["result"] for r in rows}["litert-lm cpu"], "no row of ours", text)
        self.assertIn("3 runs: the CPU's clock limit was too low (--include-cpu-capped counts such runs)", text)
        code, text, rows = self.bench(self.their(), "--ours", folder, "--include-cpu-capped")
        self.assertEqual({r["runtime"]: r["result"] for r in rows}["litert-lm cpu"], "agree", text)


class Sheets(Case):
    def test_verdicts_at_the_edge(self):
        for value, want in ((20.0, "agree"), (21.0, "agree"), (19.0, "agree"), (21.02, "differ"), (18.98, "differ")):
            code, text, rows = self.pair(line(), line(decode=value))
            self.assertEqual((rows[0]["result"], code), (want, int(want == "differ")), text)
        self.assertIn("-5.10 %" if "-5.10 %" in text else "-5.1 %", text)
        self.assertEqual(self.pair(line(), line(decode=21.8), "--tolerance", "10")[0], 0)
        self.assertEqual(self.pair(line(), line(decode=21.8), "--tolerance", "first_token=10")[0], 1)

    def test_close_is_inside_our_own_runs(self):
        def nights(*speeds):
            return "".join(line(decode=v, date=f"2026-12-0{i}") for i, v in enumerate(speeds, 1))
        runs = nights(19, 21, 21.5)   # the newest is compared: 21.5 beside 19.5, 10 %
        code, text, rows = self.pair(line(decode=19.5), runs)
        self.assertEqual((code, rows[0]["result"], rows[0]["ours_low"], rows[0]["ours_high"]), (0, "close", "19.0", "21.5"), text)
        # outside the runs, or inside runs that lie too far apart, it differs
        self.assertEqual(self.pair(line(decode=18.9), runs)[2][0]["result"], "differ")
        code, text, rows = self.pair(line(decode=17), nights(15, 21, 21.5))
        self.assertEqual((code, rows[0]["result"]), (1, "differ"))
        self.assertIn("our own repeated runs lie 30 % apart", text)

    def test_other_sittings_are_repeated_runs(self):
        older = line(decode=19, date="2026-11-20") + line(decode=21, date="2026-12-01")
        self.assertEqual(self.pair(line(decode=19.5), older)[2][0]["result"], "close")
        # with another version they are not
        self.assertEqual(self.pair(line(decode=19.5), line(decode=19, date="2026-11-20", version="0.20.0")
                                   + line(decode=21))[2][0]["result"], "differ")

    def test_our_row_is_chosen_by_conditions_and_date_never_by_the_number(self):
        ours = line(decode=20, date="2026-11-01") + line(decode=30, date="2026-12-01")
        code, _, rows = self.pair(line(), ours)
        self.assertEqual((code, rows[0]["ours"], rows[0]["our_date"]), (1, "30.0", "2026-12-01"))
        ours = line(decode=30, version="0.21.0", date="2026-11-01") + line(decode=20, version="0.22.0", date="2026-12-01")
        code, _, rows = self.pair(line(), ours)
        self.assertEqual((code, rows[0]["ours"]), (1, "30.0"))
        code, _, rows = self.pair(line(run="second"), line(run="first", decode=20) + line(run="second", decode=40))
        self.assertEqual((code, rows[0]["ours"]), (1, "40.0"))

    def test_first_condition_that_differs(self):
        for change, want in (({"version": "0.20.0"}, "version: 0.21.0 theirs, 0.20.0 ours"),
                             ({"file": "b-qwen3.litertlm"}, "file: a-qwen3.litertlm theirs, b-qwen3.litertlm ours"),
                             ({"threads": 8}, "threads: 4 theirs, 8 ours"),
                             ({"run": "second"}, "first or second run: first of a process theirs, second or later in a process ours"),
                             ({"version": "0.20.0", "threads": 8, "bits": "int4", "file": "b-qwen3.litertlm"}, "version: 0.21.0 theirs, 0.20.0 ours"),
                             ({}, ALONE)):
            code, text, rows = self.pair(line(), line(decode=30, **change))
            self.assertEqual((code, rows[0]["result"], rows[0]["first_difference"]), (3, "not compared", want) if change else (1, "differ", want), text)
            self.assertEqual(rows[0]["all_differences"].count(" theirs, "), len(change))
            self.assertEqual("several conditions differ at once" in text, len(change) > 1)

    def test_equal_numbers_under_other_conditions_are_no_agreement(self):
        for change in ({"version": "0.20.0"}, {"version": ""}, {"file": "", "bits": ""}, {"threads": ""}, {"run": ""}, {"output": ""}, {"context": ""},
                       {"clock": ""}, {"sha": ""}):
            code, text, rows = self.pair(line(**change), line())
            self.assertEqual((code, {r["result"] for r in rows}), (3, {"not compared"}), (change, text))
            self.assertIn("Nothing to compare: their one row does not have", text)
            self.assertNotRegex(text, r"(?i)agree\b(?!ment)")
            self.assertEqual(text.strip().splitlines()[-1], "Nothing to compare.")
        # one row that can be compared decides, and the other is counted
        code, text, _ = self.pair(line() + line(model="LFM3 1.7B", version="0.20.0"), line() + line(model="LFM3 1.7B"))
        self.assertEqual((code, text.strip().splitlines()[-1]), (0, "Nothing new differs. 1 of their rows was not compared."))
        self.assertEqual(self.pair(line() + line(model="LFM3 1.7B", version="0.20.0"), line() + line(model="LFM3 1.7B"), "--need-all")[0], 2)

    def test_one_task_name_over_two_lengths(self):
        task = [self.file(n, "Task," + SHEET + "short-chat," + line(prompt=p)) for n, p in (("t.csv", 512), ("o.csv", 20))]
        code, text, rows = self.bench(task[0], "--ours", task[1])
        self.assertEqual((code, rows[0]["result"], rows[0]["first_difference"]), (3, "not compared", "prompt length: 512 theirs, 20 ours"), text)

    def test_what_comes_after_the_prompt_does_not_go_with_its_speed(self):
        def with_task(text):
            return "Task," + SHEET + "chat," + text
        theirs = self.file("t.csv", with_task(line(output=128)))
        ours = self.file("o.csv", with_task(line(output=512, prefill=200, decode=30)))
        _, text, rows = self.bench(theirs, "--ours", ours)
        first = {r["number"]: r["first_difference"] for r in rows}
        self.assertEqual(first["decode"], "output length: 128 theirs, 512 ours")
        self.assertEqual(first["prompt speed"], ALONE, text)

    def test_what_is_not_known_is_said(self):
        head = "Device,Model,Runtime,Accelerator,Prompt tokens,Output tokens,Decode\n"
        code, text, rows = self.bench(self.file("t.csv", head + "Pixel 8a,Qwen3 0.6B,LiteRT-LM,CPU,1024,256,30\n"),
                                      "--ours", self.file("o.csv", SHEET + line()))
        self.assertEqual(code, 3)
        self.assertEqual(rows[0]["first_difference"], "none known. Not known: version (not in theirs), file (not in theirs), "
                         "threads (not in theirs), first or second run (not in theirs), bits (not in theirs), context size (not in theirs), "
                         "device unit (neither side), CPU clock limit (not in theirs)")
        # "int4" beside a recipe is not the same bits, and not other bits either
        _, _, rows = self.pair(line(bits="int4", file=""), line(bits="Q4_K_M", file="", decode=30))
        self.assertIn("bits (not clear: int4 theirs, Q4_K_M ours)", rows[0]["not_known"])
        _, _, rows = self.pair(line(bits="Q4_0", file=""), line(bits="Q4_K_M", file="", decode=30))
        self.assertEqual(rows[0]["first_difference"], "bits: Q4_0 theirs, Q4_K_M ours")

    def test_which_file(self):
        for theirs, ours, want in (("int4", "Qwen3-0.6B_mixed_int4_ekv2048.litertlm", "not known"),
                                   ("model.gguf", "Qwen3-0.6B-Q4_K_M.gguf", "not known"),
                                   ("wi8_afp32", "Qwen3-0.6B_mixed_int4.litertlm", "differs"),
                                   ("Qwen3-0.6B-Q4_K_M", "unsloth_Qwen3-0.6B-GGUF_Qwen3-0.6B-Q4_K_M.gguf", "same name"),
                                   ("Qwen3-0.6B.litertlm", "Qwen3-0.6B_mixed_int4.litertlm", "differs"),
                                   ("Qwen3-0.6B.task", "Qwen3-0.6B.litertlm", "differs")):
            _, _, rows = self.pair(line(file=theirs, sha=""), line(file=ours, sha=""))
            got = "differs" if "file: " in rows[0]["all_differences"] else "same name" if "file (same name, no sha256 on either side)" in rows[0][
                "not_known"] else "not known" if "file (" in rows[0]["not_known"] else "same"
            self.assertEqual(got, want, (theirs, ours))
        for theirs, ours, want in (("ab" * 32, "", "file (same name, no sha256 on ours)"), ("", "ab" * 32, "file (same name, no sha256 on theirs)"),
                                   ("abcdef12", "ab" * 32, "file (same name, no sha256 on theirs)")):
            self.assertIn(want, self.pair(line(sha=theirs), line(sha=ours))[2][0]["not_known"])
        # the same bytes under two names are one file
        self.assertEqual(self.pair(line(file="x.litertlm", sha="ab" * 32), line(sha="AB" * 32))[0], 0)

    def test_a_hub_commit_says_which_bytes(self):
        head = SHEET[:-1] + ",Model revision\n"
        for theirs, ours, want in (("a" * 40, "a" * 40, 0), ("a" * 40, "b" * 40, 3), ("a" * 40, "", 3), ("main", "main", 3)):
            row = line(model="litert-community/Qwen3-0.6B", sha="")[:-1]
            code, text, _ = self.bench(self.file("t.csv", head + f"{row},{theirs}\n"), "--ours", self.file("o.csv", head + f"{row},{ours}\n"))
            self.assertEqual(code, want, text)

    def test_two_files_never_become_one_number(self):
        """Without a column for the bits, a file's or a model's name tells its rows apart, and two rows in one place give none."""
        head = SHEET.replace(",Bits", "")
        def row(model, decode, file=""):
            return line(model=model, runtime="MLX", accelerator="GPU", file=file, bits="@", decode=decode).replace(",@", "")
        for one, other in ((("mlx-community/Qwen3-0.6B-8bit", ""), ("mlx-community/Qwen3-0.6B-4bit", "")), (("Qwen3 0.6B int8", ""), ("Qwen3 0.6B int4", "")),
                           (("Qwen3 0.6B", "Qwen3-0.6B-Q8_0.gguf"), ("Qwen3 0.6B", "Qwen3-0.6B-Q4_K_M.gguf"))):
            theirs = self.file("t.csv", head + row(one[0], 316.87, one[1]) + row(other[0], 383.52, other[1]))
            _, text, rows = self.bench(theirs, "--ours", self.file("o.csv", SHEET + line(model="Qwen3 0.6B", runtime="MLX", accelerator="GPU")))
            self.assertEqual(sorted(r["theirs"] for r in rows if r["number"] == "decode"), ["316.87", "383.52"], text)
        self.assertEqual([ca.bits_in_name(x) for x in ("Qwen3-0.6B-UD-Q4_K_M.gguf", "a/b-4bit", "x_dynamic_wi4b32_afp32.litertlm", "Qwen3.5-0.8B_mixed48_h1024",
                                                       "LFM3-1.7B_mixed_int4_gpu_ekv2048", "gemma-4-E2B-it.litertlm", "Qwen3-4B", "phi-F16")],
                         ["UD-Q4_K_M", "4bit", "wi4b32", "mixed48", "mixed_int4", None, None, "F16"])

    def test_the_newer_of_two_sittings_of_theirs(self):
        old, new = line(decode=30, date="2026-12-01"), line(date="2026-12-09")
        for theirs in (old + new, new + old):
            code, text, rows = self.pair(theirs, line())
            self.assertEqual((code, rows[0]["theirs"]), (0, "20.0"), text)
            self.assertIn("Left out: 1 earlier row of theirs", text)

    def test_a_zero_is_said(self):
        for value in ("0", "0.0", "-3.5"):
            code, text, rows = self.pair(line(decode=value), line())
            self.assertEqual((code, [r["number"] for r in rows]), (0, ["prompt speed", "first token"]))
            self.assertIn(f"decode: theirs says {value}, and nobody can measure that", text)
            self.assertIn(f"theirs says {value}", rows[0]["note"])
            code, text, _ = self.pair(line(decode=value, prefill=value, ttft=value), line())
            self.assertEqual(code, 3, text)
            self.assertEqual(text.count(f"theirs says {value}, and nobody can measure that"), 3, text)

    def test_mlx_has_two_packages(self):
        mlx = {"accelerator": "GPU", "version": "0.32.5", "file": "", "threads": ""}
        _, text, rows = self.pair(line(runtime="MLX", **mlx), line(runtime="mlx-swift", **mlx))
        self.assertIn("backend (not in theirs)", rows[0]["not_known"])
        _, text, rows = self.pair(line(runtime="MLX (Python package)", **mlx), line(runtime="mlx-swift", **mlx))
        self.assertEqual((rows[0]["runtime"], rows[0]["all_differences"]),
                         ("mlx gpu (Python package)", "backend: Python package theirs, Swift package ours"))
        ours = line(runtime="mlx-swift", **mlx) + line(runtime="mlx-lm", **dict(mlx, decode=30.0))
        _, _, rows = self.pair(line(runtime="MLX (Swift package)", **mlx), ours)
        self.assertEqual(rows[0]["ours"], "20.0")
        _, _, rows = self.pair(line(runtime="MLX", **mlx), ours)
        self.assertIn("theirs does not say which backend, and ours has several", rows[0]["note"])

    def test_lengths(self):
        self.assertEqual(self.pair(line(prompt=1024), line(prompt=1359))[0], 3)
        self.assertEqual(self.pair(line(output=128), line(output=256))[0], 3)
        code, text, rows = self.pair(line(prompt=1042), line())   # LiteRT-LM fills 128 tokens at a time: 1,042 take one step more
        self.assertEqual((code, rows[0]["first_difference"]), (3, "prompt length: 1,042 theirs, 1,024 ours"))
        code, text, rows = self.pair(line(output=255), line())
        self.assertEqual(code, 0)
        self.assertIn("nearly the same: output length: 255 theirs, 256 ours", text)
        code, text, _ = self.pair(line(prompt=2048), line())
        self.assertIn("other lengths: theirs is 2,048 in, 256 out; ours has 1,024 in, 256 out", text)

    def test_several_rows_of_ours_fit(self):
        head = "Device,Model,Runtime,Accelerator,Prompt tokens,Output tokens,Decode\n"
        code, text, rows = self.bench(
            self.file("t.csv", head + "Pixel 8a,Qwen3 0.6B,LiteRT-LM,CPU,1024,256,20\n"), "--ours",
            self.file("o.csv", SHEET + line(date="2026-12-03") + line(file="b-qwen3.litertlm", bits="int4", decode=40)))
        self.assertEqual((code, rows[0]["ours"]), (3, "20.0"))
        self.assertIn("theirs does not say which file, bits, and ours has several; the newest of the nearest is used", rows[0]["note"])

    def test_the_nearest_row_of_ours(self):
        """What theirs does not say is not known beside any row of ours, so a row that says it is no further away than one that is silent.
        A file of which we know weights of another width than theirs names is further away."""
        theirs = line(version="9.9.9", file="x-int4.litertlm", bits="int4", threads="", clock="")
        mixed = line(file="a-mixed.litertlm", bits="mixed: MLP INT4 block-32 and others INT8", decode=30, date="2026-12-05")
        plain = line(runtime="litert-lm-cpu-xnnpack", file="b-qwen3.litertlm", bits="", decode=40)
        for ours in (mixed + plain, plain + mixed):
            _, text, rows = self.pair(theirs, ours)
            self.assertEqual({r["ours"] for r in rows if r["number"] == "decode"}, {"40.0"}, text)
            self.assertIn("backend (not in theirs)", text)
        # one condition that ours lacks is nearer than two, wherever they stand in the order
        for ours in ((dict(threads=""), dict(context="", clock="")), (dict(context="", clock=""), dict(threads=""))):
            _, text, rows = self.pair(line(version="9.9.9"), "".join(line(decode=40 if "threads" in more else 30, **more) for more in ours))
            self.assertEqual({r["ours"] for r in rows if r["number"] == "decode"}, {"40.0"}, text)
        # with the same kind of file on both sides the run with the usual backend is taken, and a row that can be compared comes first
        _, text, rows = self.pair(theirs, line(file="c.litertlm", bits="int4", decode=30) + plain)
        self.assertEqual({r["ours"] for r in rows if r["number"] == "decode"}, {"30.0"}, text)
        code, text, rows = self.pair(line(), line(runtime="litert-lm-cpu-xnnpack", decode=40) + line(decode=20.2))
        self.assertEqual((code, {r["ours"] for r in rows if r["number"] == "decode"}), (0, {"20.2"}), text)

    def test_rows_that_a_column_nobody_reads_tells_apart(self):
        """Two rows of another set are never made into one number, whichever side they are on."""
        head, page = SHEET[:-1] + ",Fan\n", os.path.join(self.dir, "p.html")
        two = self.file("t.csv", head + line(decode=15)[:-1] + ",off\n" + line(decode=25)[:-1] + ",on\n")
        one = self.file("o.csv", SHEET + line())
        for form in ((), ("--table",)):
            code, text, rows = self.bench(two, "--ours", one, "--html", page, *form)
            self.assertEqual((code, [(r["result"], r["theirs"]) for r in rows]), (3, [("several rows in one place", "")]), text)
            with open(page, encoding="utf-8") as fh:
                for shown in (text, fh.read()):
                    self.assertIn("2 rows (lines 2, 3) have the same conditions here, so no number is taken from them. They differ in Fan: off, on", shown)
                    self.assertIn("Columns of theirs that are not read: Fan.", shown)
                    self.assertNotIn("20.0", shown)
        code, text, _ = self.bench(one, "--ours", two, "--table")
        self.assertEqual(code, 3)
        self.assertIn("Which of our 2 rows? 2 rows (lines 2, 3)", text)
        self.assertIn("No other column tells them apart", self.pair(line(decode=15) + line(decode=25), line())[1])
        # one row: what the column says stands under it
        for form in ((), ("--table",)):
            code, text, _ = self.bench(self.file("t.csv", head + line()[:-1] + ",on\n"), "--ours", one, "--html", page, *form)
            self.assertEqual(code, 0)
            with open(page, encoding="utf-8") as fh:
                self.assertTrue("not read: Fan: on" in text and "not read: Fan: on" in fh.read(), text)

    def test_the_last_line_counts_what_was_not_compared(self):
        code, text, _ = self.pair(line() + line(device="Pixel 9"), line())
        self.assertEqual((code, text.strip().splitlines()[-1]), (0, "Nothing new differs. 1 of their rows was not compared."))

    def test_one_odd_row_does_not_stop_the_others(self):
        code, text, rows = self.pair(line() + line(accelerator="TPU") + line(run="average") + line(decode="", prefill="", ttft=""), line())
        self.assertEqual((code, [r["result"] for r in rows][3:]), (0, ["not read"] * 3), text)
        self.assertIn("line 3 has the accelerator 'TPU', none of cpu, gpu, npu", text)
        self.assertIn("line 5 holds no number", text)
        self.assertEqual(self.pair(line() + line(accelerator="TPU"), line(), "--need-all")[0], 2)

    def test_a_lab_phone_is_named(self):
        _, text, rows = self.pair(line(), line(device="Pixel 8a (DDP akita-35)"))
        self.assertEqual(rows[0]["our_device"], "Pixel 8a (DDP akita-35)")
        self.assertIn("ours: Pixel 8a (DDP akita-35), line 2", text)

    def test_no_partner_says_what_is_missing(self):
        for theirs, want in ((line(device="Pixel 9"), "ours has no Pixel 9. It has: Pixel 8a"),
                             (line(model="Qwen3 0.6B Base"), "ours has no Qwen3 0.6B Base on this device. Similar names: Qwen3 0.6B"),
                             (line(accelerator="GPU"), "with litert-lm cpu, not with litert-lm gpu")):
            code, text, rows = self.pair(theirs, line())
            self.assertEqual((code, rows[0]["result"]), (3, "no row of ours"))
            self.assertIn(want, text)

    def test_missing_columns(self):
        ours = self.file("o.csv", SHEET + line())
        sheet = self.file("t.csv", "Model,Runtime,Accelerator,Prompt tokens,Decode\nQwen3 0.6B,LiteRT-LM,CPU,1024,20\n")
        code, text, _ = self.bench(sheet, "--ours", ours)
        self.assertEqual(code, 2)
        self.assertIn("has no column for the device", text)
        self.assertIn("Its columns: Model, Runtime, Accelerator, Prompt tokens, Decode", text)
        self.assertEqual(self.bench(sheet, "--ours", ours, "--set", "device=Pixel 8a")[0], 3)
        self.assertEqual(self.bench(sheet, "--ours", ours, "--set", "device=Pixel 8a", *GIVEN)[0], 0)
        m = self.file("m.json", {"columns": {"device": "Phone", "model": "Model", "runtime": "Runtime", "decode": "Decode"}})
        code, text, _ = self.bench(sheet, "--ours", ours, "--map", m)
        self.assertEqual(code, 2)
        self.assertIn("has no column 'Phone', which the map gives for device", text)
        code, text, _ = self.bench(self.file("a.csv", "Device,Model,Runtime,Decode\nPixel 8a,Qwen3 0.6B,LiteRT-LM,20\n"), "--ours", ours)
        self.assertEqual(code, 2)
        self.assertIn("does not say whether LiteRT-LM ran on the cpu, the gpu or the npu", text)

    def test_milliseconds_and_seconds(self):
        ours = self.file("o.csv", SHEET + line(ttft=1000))
        head = "Device,Model,Runtime,Accelerator,Prompt tokens,Output tokens,{}\nPixel 8a,Qwen3 0.6B,LiteRT-LM,CPU,1024,256,{}\n"
        for column, value in (("TTFT (s)", "1.02"), ("ttft_ms", "1020"), ("First token [ms]", "1020")):
            code, text, rows = self.bench(self.file("t.csv", head.format(column, value)), "--ours", ours, *GIVEN)
            self.assertEqual((code, rows[0]["theirs"], rows[0]["result"]), (0, "1020.0", "agree"), text)
        code, text, _ = self.bench(self.file("t.csv", head.format("TTFT", "1.02")), "--ours", ours)
        self.assertEqual(code, 2)
        self.assertIn("the unit of 'TTFT' is not said", text)
        # a wrong unit is seen, and named as one
        code, text, _ = self.bench(self.file("t.csv", head.format("TTFT (ms)", "1.02")), "--ours", ours, *GIVEN)
        self.assertEqual(code, 1)
        self.assertIn("a factor of about 1,000", text)

    def test_the_unit_of_a_speed(self):
        head = "Device,Model,Runtime,Accelerator,Prompt tokens,{}\nPixel 8a,Qwen3 0.6B,LiteRT-LM,CPU,1024,{}\n"
        ours = self.file("o.csv", SHEET + line())
        for column, value, theirs, read_as in (("Decode (ms/token)", "50", "20.0", False), ("Decode (s/tok)", "0.05", "20.0", False),
                                               ("Decode (tok/s)", "20", "20.0", False), ("Decode", "50", "50.0", True)):
            for form in ((), ("--table",)):
                code, text, rows = self.bench(self.file("t.csv", head.format(column, value)), "--ours", ours, *GIVEN, *form)
                self.assertEqual((code, rows[0]["theirs"]), (int(read_as), theirs), text)
                self.assertEqual("Read as: the column 'Decode' names no unit; its numbers are taken as tok/s." in text, read_as, text)

    def test_memory_units_and_kinds(self):
        head = "Device,Model,Runtime,Accelerator,Prompt tokens,Output tokens,{}\nPixel 8a,Qwen3 0.6B,LiteRT-LM,CPU,1024,256,{}\n"
        ours = self.file("o.csv", SHEET[:-1] + ",RSS (MB)\n" + line()[:-1] + ",2048\n")
        code, text, _ = self.bench(self.file("t.csv", head.format("RSS (GB)", "2")), "--ours", ours, *GIVEN)
        self.assertEqual(code, 0)
        self.assertIn("+0.0 % (median)  agree", text)
        for column, kind in (("Peak RSS (MB)", "resident peak"), ("Memory (MB)", "kind not said"), ("Peak memory (MB)", "peak")):
            for value in ("2048", "999"):
                code, text, rows = self.bench(self.file("t.csv", head.format(column, value)), "--ours", ours, *GIVEN)
                self.assertEqual((code, rows[0]["result"], rows[0]["theirs"]), (3, "no number in common", ""), text)
                self.assertIn(f"memory: not the same kind of memory: {kind} theirs, resident ours", text)

    def test_decimal_commas(self):
        ours = self.file("o.csv", SHEET + line(decode=48.3, prefill=2384.6))
        head = "Device;Model;Runtime;Accelerator;Prompt tokens;Output tokens;Decode;Prefill\n"
        code, text, rows = self.bench(self.file("t.csv", head + "Pixel 8a;Qwen3 0.6B;LiteRT-LM;CPU;1.024;256;48,3;2.384,6\n"), "--ours", ours, *GIVEN)
        self.assertEqual((code, [r["theirs"] for r in rows]), (0, ["48.3", "2384.6"]), text)
        quoted = head.replace(";", ",") + 'Pixel 8a,Qwen3 0.6B,LiteRT-LM,CPU,1024,256,"48,3","2384,6"\n'
        self.assertEqual(self.bench(self.file("t.csv", quoted), "--ours", ours, *GIVEN)[0], 0)
        code, text, _ = self.bench(self.file("t.csv", quoted.replace('"', "")), "--ours", ours)
        self.assertEqual(code, 2)
        self.assertIn("is a decimal comma inside a comma-separated file?", text)

    def test_one_row_per_model_with_a_block_per_runtime(self):
        wide = self.file("wide.csv", "Model,LiteRT decode,llama decode,llama TTFT\nQwen3 0.6B,20,OOM,2\n")
        m = self.file("m.json", {"fixed": {"device": "Pixel 8a", "accelerator": "cpu", "prompt_tokens": 1024, "output_tokens": 256},
                                 "columns": {"model": "Model"},
                                 "per_row": [{"fixed": {"runtime": "LiteRT-LM"}, "columns": {"decode": "LiteRT decode"}},
                                             {"fixed": {"runtime": "llama.cpp"}, "columns": {
                                                 "decode": "llama decode", "first_token": {"column": "llama TTFT", "unit": "s"}}}]})
        code, text, rows = self.bench(wide, "--map", m, "--ours", self.file("o.csv", SHEET + line() + line(runtime="llama.cpp", ttft=2000)), *GIVEN)
        self.assertEqual((code, [(r["runtime"], r["number"], r["result"]) for r in rows]),
                         (0, [("litert-lm cpu", "decode", "agree"), ("llama.cpp cpu", "first token", "agree")]), text)
        self.assertIn("decode: theirs says 'OOM'", text)

    def test_json_and_json_lines(self):
        ours = self.file("o.csv", SHEET + line())
        rec = {"phone": {"name": "Pixel 8a"}, "model": "Qwen3-0.6B", "engine": "LiteRT-LM", "backend": "CPU", "prompt tokens": 1024, "decode": 20.4}
        m = self.file("m.json", {"rows": "data", "columns": {"device": "phone.name", "model": "model", "runtime": "engine", "accelerator": "backend",
                                                            "prompt_tokens": "prompt tokens", "decode": "decode"}})
        self.assertEqual(self.bench(self.file("t.json", {"data": [rec]}), "--map", m, "--ours", ours, *GIVEN)[0], 0)
        self.assertEqual(self.bench(self.file("t.jsonl", json.dumps(rec) + "\n" + json.dumps(rec) + "\n"), "--map",
                                    m, "--ours", ours)[0], 2)  # no "data" in it
        one, other = (json.dumps(dict(rec, device="Pixel 8a", model=m)) for m in ("Qwen3-0.6B", "LFM3 1.7B"))
        self.assertEqual(self.bench(self.file("t.jsonl", one + "\n" + other), "--ours", ours, *GIVEN)[0], 0)
        self.assertEqual(self.bench(self.file("t.jsonl", one + "\n" + one), "--ours", ours, *GIVEN)[0], 3)

    def test_their_own_run_numbers_and_dates(self):
        code, text, rows = self.pair(line(run=1) + line(run=2, decode=40), line() + line(run="second", decode=40))
        self.assertEqual((code, len({r["run"] for r in rows})), (0, 2), text)
        self.assertIn("their run 1 is read as the first run of a process", text)
        code, text, _ = self.pair(line(date="12/1/2026", decode=30) + line(date="12/9/2026"), line())
        self.assertEqual(code, 0, text)
        self.assertIn("their dates are not written as YYYY-MM-DD", text)


class LlamaBench(Case):
    def made(self, pairs, build=13368, threads=4, **more):
        """v is the repetition that counts: the first of a prompt test, the second of a reply test."""
        def runs(p, v):
            return [v, v * 0.7, v * 0.8] if p else [v * 1.4, v, v * 0.9]
        return [{"build_commit": "abc1234", "build_number": build, "backends": "CPU", "devices": "auto", "n_gpu_layers": -1,
                 "model_filename": "/data/local/tmp/Qwen3-0.6B-Q4_K_M.gguf", "model_type": "qwen3 0.6B Q4_K - Medium",
                 "n_threads": threads, "n_prompt": p, "n_gen": n, "n_depth": d, "test_time": "2026-12-20T00:00:00Z",
                 "avg_ts": statistics.mean(runs(p, v)), "samples_ts": runs(p, v), **more} for p, n, d, v in pairs]

    def go(self, path, *more, ours=None, counted="prefill 1 of 5; decode 2 of 5 after 3 prompt passes", depth=0):
        """llama-bench names no phone, no hash and no context size: --set gives them."""
        given = ("device=Pixel 8a", "file_sha256=" + "ab" * 32, "context=2048", "clock=0")
        ours = ours or self.file("o.csv", SHEET[:-1] + ",Which repetition counts,Depth\n" + line(
            runtime="llama.cpp", version="b13368", run="second", bits="Q4_K_M", decode=50, sha="ab" * 32,
            file="unsloth_Qwen3-0.6B-GGUF_Qwen3-0.6B-Q4_K_M.gguf", prefill=300, ttft="")[:-1] + f",{counted},{depth}\n")
        return self.bench(path, *(x for g in given for x in ("--set", g)), "--ours", ours, *more)

    def test_json_and_csv(self):
        tests = self.made([(1024, 0, 0, 303.0), (0, 256, 0, 49.0)])
        as_json = self.file("b.json", tests)
        as_csv = self.table("b.csv", [{k: v for k, v in t.items() if k != "samples_ts"} for t in tests])
        code, text, rows = self.go(as_json)
        self.assertEqual((code, [(r["number"], r["theirs"], r["result"]) for r in rows]),
                         (0, [("decode", "49.0", "agree"), ("prompt speed", "303.0", "agree")]), text)
        self.assertIn("map llama-bench", text)
        self.assertIn("one repetition is taken", text)
        self.assertEqual((rows[0]["all_differences"], rows[0]["not_known"]), ("", "device unit (neither side)"), text)
        for ours in ("prefill 1 of 5; decode 2 of 5", "prefill mean of 5; decode mean of 5"):  # the CSV holds a mean and does not say of how many
            code, text, rows = self.go(as_csv, counted=ours)
            self.assertEqual((code, rows[0]["result"], rows[0]["all_differences"]), (3, "not compared", ""), text)
            self.assertIn("which repetition counts (not clear: ", rows[0]["not_known"])
        self.assertEqual(self.go(as_csv, "--set", "counted=mean of 5", counted="mean of 5")[0], 1)  # 257 and 54 beside 300 and 50
        for counted, depth, want in (("", 0, "which repetition counts (not in ours)"),
                                     ("prefill 1 of 5; decode 2 of 5 after 3 prompt passes", "", "tokens before the reply (not in ours)")):
            code, text, rows = self.go(as_json, counted=counted, depth=depth)
            self.assertEqual((code, rows[0]["result"], rows[0]["not_known"]), (3, "not compared", f"device unit (neither side), {want}"), text)
        code, text, _ = self.bench(as_json, "--ours", self.file("o.csv", SHEET + line()))
        self.assertEqual(code, 2)
        self.assertIn("--set device=", text)

    def test_conditions(self):
        path = self.file("b.json", self.made([(1024, 0, 0, 303.0), (0, 256, 1024, 40.0)], build=13000, threads=6))
        code, text, rows = self.go(path)
        self.assertEqual((code, rows[0]["first_difference"]), (3, "version: b13000 theirs, b13368 ours"))
        self.assertIn("threads: 6 theirs, 4 ours", text)

    def own_run(self):
        """(a llama.cpp record of our phone, the tests that llama-bench wrote into its log)."""
        self.need_records(NATIVE)
        folder = os.path.join(ROOT, NATIVE, "app-path-android")
        for name in sorted(os.listdir(folder)):
            if name.startswith("llama.cpp") and name.endswith(".json"):
                with open(os.path.join(folder, name), encoding="utf-8") as fh:
                    record = json.load(fh)
                with open(os.path.join(folder, record["provenance"]["rawLog"]), encoding="utf-8") as fh:
                    return record, [t for block in re.findall(r"(?ms)^\[$.*?^\]$", fh.read()) for t in json.loads(block)]

    def beside_own(self, record, tests, *more, clock=0):
        """The tests as somebody's file, one a line, beside our rows of that night."""
        path = self.file("theirs.jsonl", "".join(json.dumps(t) + "\n" for t in tests))
        return self.bench(path, "--ours", os.path.join(ROOT, NATIVE), "--include-cpu-capped", "--set", "device=SM-S942Q", "--set",
                          f"clock={clock}", "--set", "file_sha256=" + record["model"]["sha256"], *more)

    def test_a_windows_launch_of_five_passes(self):
        """Our number is the page's, the middle one of passes 2 to 4, beside that of the first passes; no pass is called a first run after an install."""
        some = sitting("results/raw/2026-11-10-windows-qos-e2b-litert")[0]
        def table(day):
            return self.table(f"{day}.csv", [dict(some, campaign=f"results/raw/{day}-w", source=f"{day}.jsonl", source_record=f"{at} {i}",
                                                  timestamp=f"{day}T{at:02}:00:00Z", first_ever="", cold_run=str(i == 1), run_flags="", text_check="",
                                                  decode_tps=str(speed), counted_pass="5", launch_pass=str(i))
                                             for at in (1, 2, 3) for i, speed in enumerate((20, 100, 101, 102, 150), 1)])
        _, text, _ = self.bench(table("2026-12-24"), "--ours", table("2026-12-25"))
        self.assertEqual(re.findall(r"decode +([\d.]+) theirs +([\d.]+) ours", text), [("20.0", "20.0"), ("101.0", "101.0")], text)
        self.assertNotIn("after an install", text)

    def test_a_native_row_and_its_twin(self):
        """A llama-bench file with every condition of our own native row stands beside it, and its number is the repetition ours is."""
        record, tests = self.own_run()
        prompt, reply = (t["samples_ts"] for t in tests)
        code, text, rows = self.beside_own(record, tests)
        self.assertEqual((code, [(r["number"], float(r["theirs"]), r["result"]) for r in rows]),
                         (0, [("decode", round(reply[1], 3), "agree"), ("prompt speed", round(prompt[0], 3), "agree")]), text)
        self.assertEqual({(r["all_differences"], r["not_known"]) for r in rows}, {("", "device unit (not in theirs)")}, text)
        short = [dict(t, samples_ts=t["samples_ts"][:k], avg_ts=statistics.mean(t["samples_ts"][:k])) for t, k in zip(tests, (1, 2))]
        self.assertEqual([r["theirs"] for r in self.beside_own(record, short)[2]], [r["theirs"] for r in rows])   # -r 1 and -r 2

    def test_a_native_row_and_another_pass(self):
        record, tests = self.own_run()
        first = [dict(t, samples_ts=t["samples_ts"][:1], avg_ts=t["samples_ts"][0]) for t in tests]
        no_list = [{k: v for k, v in t.items() if k != "samples_ts"} for t in tests]
        for theirs, more, differs, unknown in (
                (first, (), "which repetition counts: prefill 1 of 1; decode first of 1 theirs, prefill 1 of 5; decode 2 of 5 ours", ""),
                (no_list, ("--set", "counted=mean of 5"), "which repetition counts: mean of 5 theirs, prefill 1 of 5; decode 2 of 5 ours", ""),
                (no_list, (), "", "which repetition counts (not clear: "),
                (tests, ("--set", "threads=6"), "threads: 6 theirs, 4 ours", ""),
                (tests, ("--set", "context=4096"), "context size: 4,096 theirs, 1,280 ours", ""),
                ([dict(t, n_ubatch=64) for t in tests], (), "", "settings (n_ubatch=64 theirs, not in ours)"),
                (tests, ("--set", "settings=taskset 7c"), "", "settings (taskset 7c theirs, not in ours)"),
                ([dict(t, n_ubatch=64) for t in tests], ("--set", "settings=taskset 7c"), "", "settings (taskset 7c n_ubatch=64 theirs, not in ours)")):
            code, text, rows = self.beside_own(record, theirs, *more)
            self.assertEqual((code, {r["result"] for r in rows}, {r["all_differences"] for r in rows}), (3, {"not compared"}, {differs}), text)
            self.assertIn(unknown, rows[0]["not_known"], text)

    def test_a_table_made_on_windows(self):
        """llama-bench names its file by the whole path. A Windows one reads the same on a Mac or on Linux as a path of theirs."""
        tests, name = self.made([(1024, 0, 0, 303.0), (0, 256, 0, 49.0)]), "unsloth_Qwen3-0.6B-GGUF_Qwen3-0.6B-Q4_K_M.gguf"
        there, here = (self.go(self.file(f"{n}.json", [dict(t, model_filename=folder + name) for t in tests]))
                       for n, folder in enumerate(("C:\\Users\\me\\models\\", "/home/me/models/")))
        self.assertEqual((there[0], there[2]), (here[0], here[2]), there[1])
        self.assertEqual([r["result"] for r in there[2]], ["agree"] * 2, there[1])

    def test_a_test_that_ran_after_others(self):
        """The passes before it have warmed the phone, whatever they were: repetition 1 of the second test is no first pass."""
        record, (prompt, reply) = self.own_run()
        for tests, said in (([dict(prompt, n_prompt=512), prompt, reply], "prefill 1 of 5 after 5 other passes"),
                            ([dict(prompt, n_threads=6), prompt, reply], "prefill 1 of 5 after 5 other passes"),
                            ([dict(prompt, model_filename="other-1B-Q8_0.gguf"), prompt, reply], "prefill 1 of 5 after 5 other passes"),
                            ([dict(prompt, n_gen=256), prompt, reply], "prefill 1 of 5 after 5 other passes"),
                            ([reply, prompt], "prefill 1 of 5 after 5 other passes"),
                            ([prompt, dict(reply, n_gen=64), reply], "decode 2 of 5 after 5 other passes"),
                            ([prompt, dict(reply, n_depth=0), reply], "decode 2 of 5 after 5 other passes")):
            code, text, rows = self.beside_own(record, tests)
            self.assertEqual((code, [r for r in rows if r["result"] in ("agree", "close", "differ")]), (3, []), text)
            self.assertTrue(any(said in r["all_differences"] for r in rows), (said, text))
        # a prompt test with a repetition that holds no speed has run all the same, and the reply comes after no other test
        _, text, rows = self.beside_own(record, [dict(prompt, samples_ts=[0] + prompt["samples_ts"][1:]), reply])
        self.assertIn("prefill mean of unknown; decode 2 of 5", rows[0]["not_known"], text)
        self.assertNotIn("other passes", text)
        # a prompt test at a depth, before the reply test of the same command
        self.assertEqual(self.beside_own(record, [dict(prompt, n_depth=1024), reply])[0], 3)

    def test_every_option_is_named(self):
        """An option at another value than llama-bench's own, and one that this tool has never seen, keep a row out by name."""
        record, tests = self.own_run()
        for change, said in ((dict(flash_attn=0), "flash_attn=0"), (dict(flash_attn=False), "flash_attn=False"), (dict(flash_attn=1), "flash_attn=1"),
                             (dict(backends="Vulkan", n_gpu_layers=0), "n_gpu_layers=0"), (dict(n_gpu_layers=10), "n_gpu_layers=10"),
                             (dict(load_mode="none"), "load_mode=none"), (dict(split_mode="row"), "split_mode=row"), (dict(type_k="q8_0"), "type_k=q8_0"),
                             (dict(poll=0), "poll=0"), (dict(cpu_mask="0xf0", cpu_strict=True), "cpu_mask=0xf0 cpu_strict=True"),
                             (dict(no_op_offload=1), "no_op_offload=1"), (dict(shiny=3), "shiny=3 (an option that is not known here)")):
            code, text, rows = self.beside_own(record, [dict(t, **change) for t in tests])
            self.assertEqual((code, {r["result"] for r in rows}, {r["all_differences"] for r in rows}), (3, {"not compared"}, {""}), text)
            self.assertIn(f"settings ({said} theirs, not in ours)", rows[0]["not_known"])
        for change in (dict(flash_attn=-1), dict(backends="OpenCL", n_gpu_layers=99, devices="none"), dict(shiny=None), dict(shiny="")):
            self.assertEqual(self.beside_own(record, [dict(t, **change) for t in tests])[0], 0, change)
        old = dict(build_number=8999, flash_attn=False)   # until then llama-bench left it off by itself
        self.assertEqual([ca._bench_settings(dict(tests[0], **x)) for x in (old, dict(old, build_number=9000), dict(old, build_number=None))],
                         [None, "flash_attn=False", "flash_attn=False"])

    def test_our_own_logs_run_on_the_values_of_the_table(self):
        """A new llama.cpp may bring an option or another value of its own: then this test names it, and the table follows."""
        self.need_records(NATIVE)
        odd, seen = set(), 0
        for path in glob.glob(os.path.join(ROOT, "results/raw/*-android/app-path-android/llama.cpp*_native-benchmark-*.log")):
            with open(path, encoding="utf-8", errors="replace") as fh:
                for block in re.findall(r"(?ms)^\[$.*?^\]$", fh.read()):
                    for test in json.loads(block):
                        seen += 1
                        odd.add((ca._bench_settings(test), "npu" if "HTP" in str(test.get("devices")) else ""))
        self.assertGreater(seen, 0)
        self.assertLessEqual(odd, {(None, ""), ("n_ubatch=1024", "npu")})

    def test_a_run_whose_launches_had_other_threads(self):
        record, tests = self.own_run()
        record["conditions"]["launches"][1]["engineCommand"] = record["conditions"]["launches"][1]["engineCommand"].replace("-t 4", "-t 6")
        row = SimpleNamespace(repository=None, record=("r.json", None), side=SimpleNamespace(roots=[self.dir]), accel="cpu", threads=None, revision=None,
                              file_sha256="ab", context=None, chip=None, depth=1024, prompt_tokens=1024, output_tokens=256,
                              counted="prefill 1 of 5; decode 2 of 5", settings=None)
        record["conditions"].update(contextTokens="llama-bench-managed", ubatch="1024")
        self.file("r.json", record)
        ca.from_record(row)
        self.assertEqual((row.threads, row.context, row.settings), (None, 1280, "n_ubatch=1024"))

    def test_words_for_the_repetition(self):
        ours = "prefill 1 of 5; decode 2 of 5"
        for a, b, want in ((ours, ours, ca.SAME), (ours, "prefill 1 of 1; decode 2 of 2", ca.SAME), ("Prompt: 1 of 5; Reply: 2 of 5", ours, ca.SAME),
                           ("prefill 1 of 5; decode 3 of 5", ours, ca.DIFFERS), (ours + " after 5 prompt passes", ours, ca.DIFFERS),
                           ("prefill 1 of 5; decode first of 1", ours, ca.DIFFERS), ("mean of 5", ours, ca.DIFFERS),
                           ("mean of 5", "prefill mean of 5; decode mean of 5", ca.SAME), ("mean of 5", "mean of 3", ca.DIFFERS),
                           ("prefill 1 of 5", ours, ca.UNKNOWN), (None, ours, ca.UNKNOWN), (None, None, ca.UNKNOWN),
                           ("mean of 5 without the first", "mean of 5", ca.UNKNOWN), ("best of 5", ours, ca.UNKNOWN),
                           ("prefill 1 of 5 after 5 other passes; decode 2 of 5", ours, ca.DIFFERS),
                           (ours + " after 5 prompt passes and 5 other passes", ours + " after 5 prompt passes", ca.DIFFERS),
                           ("runs 2 to 4 of 4", "runs 2-10", ca.SAME), ("run 3", "runs 2 to 4", ca.SAME), ("run 1 of 4", "runs 2 to 4", ca.DIFFERS),
                           ("runs 1 to 5", "runs 2 to 4", ca.DIFFERS), ("runs 1 to 5", "run 1", ca.DIFFERS),
                           ("runs 2 to 4", ours, ca.DIFFERS), (ours + " after a pause of 5 passes", ours, ca.UNKNOWN), (ours + " after 5 prompt passes",) * 2 + (ca.SAME,),
                           ("decode mean, no log; prefill mean, no log",) * 2 + (ca.UNKNOWN,)):
            rows = [SimpleNamespace(counted=c, medians={("prefill", None): 1.0, ("decode", None): 1.0}) for c in (a, b)]
            self.assertEqual(ca.status("counted", *rows), want, (a, b))
            self.assertEqual(ca.status("counted", *rows[::-1]), want, (b, a))
        # a phase that only one side measured is no condition
        rows = [SimpleNamespace(counted=c, medians={(f, None): 1.0 for f in m}) for c, m in (("prefill 1 of 5", ["prefill"]), (ours, ["prefill", "decode"]))]
        self.assertEqual(ca.status("counted", *rows), ca.SAME)

    def test_the_app_has_no_repetitions(self):
        """On the Mac and the iPhone the app times llama.cpp itself: `run` says which of its calls a row is."""
        def row(platform, counting=True):
            return SimpleNamespace(platform=platform, side=SimpleNamespace(counting=counting), family="llama.cpp", accel="gpu", depth=None,
                                   task="native-benchmark-1024x256", counted=None)
        for a, b, want in ((row("mac"), row("mac"), ""), (row("ios"), row("ios"), ""), (row("android"), row("android"), "out"),
                           (row("mac", False), row("mac"), "out")):
            self.assertEqual(ca.weighs("counted", a, b), want)

    def test_a_number_that_found_its_partner_is_not_listed_again(self):
        path = self.file("b.json", self.made([(1024, 0, 0, 303.0), (0, 256, 0, 49.0), (128, 0, 0, 200.0)]))
        code, text, rows = self.go(path)
        self.assertEqual([r["result"] for r in rows], ["agree", "agree", "no row of ours"], text)   # the prompt test of 128 tokens
        path = self.file("b.json", self.made([(1024, 0, 0, 303.0), (0, 256, 0, 49.0), (0, 64, 0, 49.0)]))
        self.assertEqual([r["result"] for r in self.go(path)[2]],
                         ["agree", "agree", "no row of ours"])

    def test_settings_repeats_and_joint_tests(self):
        # two micro-batch sizes are two rows, and ours says none; the same command twice gives no number
        path = self.file("b.json", self.made([(1024, 0, 0, 303.0)], n_ubatch=512) + self.made([(1024, 0, 0, 150.0)], n_ubatch=64))
        code, text, rows = self.go(path)
        self.assertEqual((code, sorted((r["theirs"], r["runtime"]) for r in rows)),
                         (3, [("150.0", "llama.cpp cpu (n_ubatch=64)"), ("303.0", "llama.cpp cpu (n_ubatch=512)")]), text)
        self.assertRegex(rows[0]["not_known"], r"settings \(n_ubatch=\d+ theirs, not in ours\)")
        path = self.file("b.json", self.made([(1024, 0, 0, 303.0)]) + self.made([(1024, 0, 0, 297.0)]))
        code, text, rows = self.go(path)
        self.assertEqual((code, [(r["result"], r["theirs"]) for r in rows]), (3, [("no number in common", "")]), text)
        self.assertRegex(text, r"prompt speed: theirs has 2 rows for it \(lines \d+, \d+\), so none is taken")
        # each reply test goes with the prompt of its own depth; -pg measures neither speed
        path = self.file("b.json", self.made([(1024, 0, 0, 303.0), (0, 256, 1024, 49.0), (128, 0, 0, 200.0), (0, 256, 128, 60.0),
                                              (1024, 256, 0, 120.0)]))
        code, text, rows = self.go(path, depth=1024, counted="prefill 1 of 5; decode 2 of 5")
        self.assertEqual([(r["task"], r["result"]) for r in rows], [
            ("native-benchmark-1024x256", "agree"), ("native-benchmark-1024x256", "agree"),
            ("native-benchmark-128x256", "no row of ours"), ("", "not read")], text)

    def test_accelerator(self):
        for more, want in (({"devices": "GPUOpenCL", "backends": "OpenCL,HTP", "n_gpu_layers": 99}, "llama.cpp gpu (opencl)"),
                           ({"devices": "HTP0", "backends": "OpenCL,HTP", "n_gpu_layers": 99}, "llama.cpp npu (hexagon)"),
                           ({"backends": "MTL,BLAS", "n_gpu_layers": 99}, "llama.cpp gpu (metal)"),
                           ({"backends": "MTL,BLAS", "n_gpu_layers": 0}, "llama.cpp cpu (n_gpu_layers=0)"),
                           ({"backends": "MTL,BLAS", "n_gpu_layers": 0, "no_op_offload": 1}, "llama.cpp cpu"),
                           ({"backends": "MTL,BLAS", "n_gpu_layers": 99, "devices": "none"}, "llama.cpp cpu")):
            path = self.file("b.json", self.made([(1024, 0, 0, 303.0)], **more))
            self.assertEqual(self.go(path)[2][0]["runtime"], want)


class Table(Case):
    """--table: numbers side by side only under equal conditions, else one question and no number."""

    def show(self, theirs, ours, *more):
        """(exit code, what stands under the same conditions, what cannot be compared, the page)."""
        page = os.path.join(self.dir, "t.html")
        code, text, _ = self.bench(self.file("t.csv", SHEET + theirs), "--ours", self.file("o.csv", SHEET + ours), "--table", "--html", page, *more)
        with open(page, encoding="utf-8") as fh:
            page = fh.read()
        upper, _, lower = text.partition("CANNOT BE COMPARED")
        return code, upper, lower, page

    def test_equal_rows_above_and_one_question_for_each_other(self):
        code, upper, lower, page = self.show(line(decode=20.5, prefill=111) + line(model="LFM3 1.7B", version="0.20.0", threads=6, decode=77.7, prefill=333),
                                             line(decode=23.5, prefill=112) + line(model="LFM3 1.7B", decode=88.8, prefill=444))
        self.assertEqual(code, 1)
        self.assertEqual(upper.splitlines()[0], "2 rows of theirs: 1 beside ours, 0 complete on our side and waiting only for columns of their sheet, "
                                                "1 need their file or build (version 1), 0 not measured by us yet.")
        self.assertRegex(upper, r"decode, tok/s +20\.5 +23\.5\n")
        self.assertRegex(upper, r"prompt speed, tok/s +111\.0 +112\.0\n")
        self.assertIn("both: version 0.21.0, file a-qwen3.litertlm, threads 4, bits int8", upper)
        self.assertIn("Same version? 0.20.0 theirs, 0.21.0 ours. 1 more condition is not the same or not known.", lower)
        self.assertNotIn("threads", lower)
        for word in ("differ ", "agree", "%", "77.7", "88.8", "333", "444"):
            self.assertNotIn(word, upper.split("THE SAME")[1] + lower.split("Exit code")[0], word)
        first, _, second = page.partition("Cannot be compared</h3>")
        self.assertIn('<td class="n">20.5</td><td class="n">23.5</td>', first)
        self.assertIn("Same version? 0.20.0 theirs, 0.21.0 ours.", second)
        for word in ("77.7", "88.8", "333", "444", 'class="n"'):
            self.assertNotIn(word, page if word[0].isdigit() else second)
        self.assertTrue(page.isascii())

    def test_every_condition_can_be_the_question(self):
        for change, want in ((dict(version="0.20.0"), "Same version? 0.20.0 theirs, 0.21.0 ours."), (dict(version=""), "Same version? Theirs does not say, ours is 0.21.0."),
                             (dict(file="b-qwen3-4.litertlm"), "Same file? b-qwen3-4.litertlm theirs, a-qwen3.litertlm ours."),
                             (dict(threads=6), "Same number of threads? 6 theirs, 4 ours."), (dict(run="second"), "Same run of the process? second or later in a process theirs, first of a process ours."),
                             (dict(threads=""), "Same number of threads? Theirs does not say, ours is 4."), (dict(run=""), "Same run of the process? Theirs does not say, ours is first of a process."),
                             (dict(file="", bits="int4"), "Same bits? int4 theirs, int8 ours."), (dict(prompt=512), "Same prompt and output length? Other lengths: theirs is 512 in, 256 out; ours has 1,024 in, 256 out."),
                             (dict(device="Pixel 9"), "Same device? Ours has no Pixel 9. It has: Pixel 8a."), (dict(context=""), "Same context size? Theirs does not say, ours is 2,048."),
                             (dict(clock=""), "Same CPU clock limit? Theirs does not say, ours is not down at the start."), (dict(clock=30), "Same CPU clock limit? 30 % down at the start theirs, not down at the start ours."),
                             (dict(sha=""), "Same file? Same name, no sha256 on theirs."), (dict(sha="0" * 64), "Same file? a-qwen3.litertlm (sha256 00000000) theirs, a-qwen3.litertlm (sha256 "),
                             (dict(bits="int4"), "Same bits? int4 theirs, int8 ours."), (dict(prompt=1042), "Same prompt length? 1,042 theirs, 1,024 ours."), (dict(model="LFM3 1.7B"), "Same model? Ours has no LFM3 1.7B on this device."),
                             (dict(accelerator="GPU"), "Same runtime and accelerator? Ours has this model on this device with litert-lm cpu, not with litert-lm gpu.")):
            _, upper, lower, _ = self.show(line(**change), line())
            self.assertIn(want, lower, change)
            self.assertNotIn("THE SAME CONDITIONS", upper, change)
        _, _, lower, _ = self.show(line(threads=""), line(threads=""))
        self.assertIn("Same number of threads? Neither side says.", lower)

    def test_what_another_set_can_hardly_give_stands_beside_the_row(self):
        _, upper, lower, _ = self.show(line(device="SM-S942Q"), line(device="SM-S942Q"))
        self.assertIn("not known: device unit (neither side)", upper)
        self.assertEqual(lower, "")
        gpu = dict(accelerator="GPU")   # its numbers follow neither the CPU's threads nor its clock limit
        _, upper, lower, _ = self.show(line(threads="", clock="", **gpu), line(**gpu))
        self.assertIn("not known: threads (not in theirs), device unit (neither side), CPU clock limit (not in theirs)", upper)
        self.assertNotIn("Same", lower)

    def test_a_name_that_two_chips_share(self):
        """A Galaxy S26 without its model number may have another chip."""
        for theirs, ours, want in (("Galaxy S26", "SM-S942Q", "Same chip? Galaxy S26 (chip not given) theirs, SM-S942Q (chip not given) ours."),
                                   ("SM-S942B", "SM-S942Q", "Same chip? SM-S942B (chip not given) theirs, SM-S942Q (chip not given) ours. 1 more"),
                                   ("Galaxy S26", "Galaxy S26", "Same chip? ")):
            code, upper, lower, _ = self.show(line(device=theirs), line(device=ours))
            self.assertEqual(code, 3)
            self.assertIn(want, lower)
        head = SHEET[:-1] + ",Chip\n"
        for theirs, ours, code in (("SM8850", "sm8850", 0), ("Snapdragon 8 Elite Gen 5 (SM8850)", "SM8850", 0), ("Snapdragon 8 Elite Gen 5", "SM8850", 3),
                                   ("SM8750", "SM8850", 3)):
            rows = [self.file(n, head + line(device="Galaxy S26")[:-1] + f",{c}\n") for n, c in (("t.csv", theirs), ("o.csv", ours))]
            self.assertEqual(self.bench(rows[0], "--ours", rows[1])[0], code, (theirs, ours))

    def test_a_mistaken_unit_is_said_beside_the_numbers(self):
        _, upper, _, _ = self.show(line(ttft=1), line(ttft=1000))
        self.assertIn("first token: a factor of about 1,000: are both in the same unit (ms or s)?", upper)

    def test_a_row_without_a_common_number(self):
        _, _, lower, _ = self.show(line(prefill="", ttft="") + line(model="LFM3 1.7B"), line(decode="", ttft="") + line(model="LFM3 1.7B"))
        self.assertIn("Do both sides give the same number? decode: only theirs has it.", lower)

    def test_the_exit_code_is_the_reports(self):
        for ours, want in ((line(), 0), (line(decode=40), 1), (line(device="Pixel 9"), 3), (line(version="0.20.0"), 3)):
            code, upper, lower, _ = self.show(line(), ours)
            self.assertEqual(code, want)
            self.assertIn(f"Exit code {want}: ", upper + lower)
            self.assertEqual("nothing to compare" in upper + lower, want == 3)
            self.assertEqual("THE SAME CONDITIONS" in upper, want != 3)   # a true twin stays in the table

    def test_which_repetition_counts(self):
        head = SHEET[:-1] + ",Which repetition counts\n"
        for runtime, theirs, ours, want in (("LiteRT-LM", "", "", 0), ("LiteRT-LM", "mean of 5", "", 3), ("LiteRT-LM", "mean of 5", "mean of 5", 0),
                                            ("LiteRT-LM", "mean of 5", "2 of 5", 3)):
            rows = [self.file(n, head + line(runtime=runtime)[:-1] + f",{c}\n") for n, c in (("t.csv", theirs), ("o.csv", ours))]
            self.assertEqual(self.bench(rows[0], "--ours", rows[1], "--table")[0], want, (theirs, ours))
        # llama-bench repeats each test: when neither side says which repetition it is, that is open
        rows = [self.file(n, "Task," + SHEET + "native-benchmark-1024x256," + line(runtime="llama.cpp")) for n in ("t.csv", "o.csv")]
        code, text, _ = self.bench(rows[0], "--ours", rows[1], "--table")
        self.assertEqual(code, 3)
        self.assertIn("Same repetition counted? Neither side says.", text)

    def test_public_sittings(self):
        if not all(os.path.isdir(os.path.join(ROOT, d)) for d in (OLD, NEW, LAB)):
            self.skipTest("the raw records are not here")
        _, text, rows = self.bench(RUNS, "--where", f"campaign={OLD}", "--ours-where", f"campaign={NEW}", "--table")
        upper, _, lower = text.partition("CANNOT BE COMPARED")
        whole = {tuple(r[k] for k in ca.TITLE) for r in rows}
        self.assertEqual(upper.count("our record: ") + len(re.findall(r"^    \S.*\?", lower, re.M)), len(whole))
        equal = {tuple(r[k] for k in ca.TITLE) for r in rows if r["result"] != "not compared"}
        self.assertGreater(len(equal), 5)
        for row in whole:
            self.assertEqual(" | ".join(row) in upper, row in equal, row)
        _, text, _ = self.bench(RUNS, "--where", f"campaign={LAB}", "--ours-where", f"campaign={NEW}", "--table")
        self.assertNotIn("THE SAME CONDITIONS", text)   # a lab phone is another phone
        self.assertIn("Same device unit? SM-S942U1 (DDP m1q-36) unit ", text)


class Rules(unittest.TestCase):
    """What render_leaderboard.py decides for this program."""

    def test_agreement(self):
        for args, want in (((100, 105, 105, 105), "agree"), ((100, 95, 95, 95), "agree"), ((100, 105.1, 105.1, 105.1), "differ"),
                           ((100, 106, 99, 107), "close"), ((100, 106, 100.5, 107), "differ"), ((100, 110, 90, 111), "differ"),
                           ((100, 106, 99, 107, 10), "agree"), ((100, 110, 90, 111, 5, 20), "close")):
            self.assertEqual(agreement(*args), want, args)

    def test_clock_ceilings(self):
        """In percent below the maximum at the start: both free, or of one job, or held within 2 points."""
        for args, want in ((([0, 5], [0, 0]), True), (([0, 6], [0, 0]), False), (([4, 4], [6, 6]), True), (([28.3, 28.3], [30.3, 30.3]), True),
                           (([28.3, 28.3], [30.4, 30.4]), False), (([28.3, 34], [28.3, 34]), False), (([28.3, 34], [0, 0], True), True),
                           ((None, [0, 0]), None), ((None, None), None), (([0, 0], None, True), None)):
            self.assertEqual(ceilings_alike(*args), want, args)
        with open(os.path.join(HERE, "render_leaderboard.py"), encoding="utf-8") as fh:
            text = fh.read()
        for name in ("START_DROP", "HELD_WITHIN"):   # one place for the rule: a second definition would win silently
            self.assertEqual(len(re.findall(rf"^{name}\b.*=", text, re.M)), 1, name)

    def test_a_run_that_counts_nowhere_says_why(self):
        run = dict(next(r for r in sitting(NEW) if r["runtime"] == "litert-lm-cpu" and r["task"] == "short-chat" and arm_row([r])["n"]))
        self.assertEqual(why_not_counted(run), "")
        for change, want in (({"first_ever": "True"}, "it was the first run after an install"), ({"text_check": "FAIL:x"}, "its text check failed (x)"),
                             ({"cpu_capped": "true", "cpu_cap_drop_pct": "15.1", "cpu_cap_start_drop_pct": ""}, "the CPU's clock limit was too low"),
                             ({"cpu_capped": "true", "cpu_cap_drop_pct": "15.1", "cpu_cap_start_drop_pct": "5.1"}, "the CPU's clock limit was too low"),
                             ({"cpu_capped": "true", "cpu_cap_drop_pct": "60", "cpu_cap_start_drop_pct": "5"}, ""),
                             ({"backend_registered": "false"}, "it ran on another device than asked for")):
            self.assertEqual(why_not_counted(dict(run, **change)), want)
        self.assertEqual(why_not_counted(dict(run, cpu_capped="true", cpu_cap_drop_pct="60", cpu_cap_start_drop_pct=""), include_cpu_capped=True), "")


class Known(Case):
    def go(self, known, decode=30.0, *more):
        return self.bench(self.file("t.csv", SHEET + line()), "--ours", self.file("o.csv", SHEET + line(decode=decode)),
                          "--known", self.file("known.json", known), *more)

    def entry(self, **more):
        return {"device": "Pixel 8a", "model": "Qwen3 0.6B", "runtime": "LiteRT-LM", "accelerator": "cpu", "prompt_tokens": 1024,
                "output_tokens": 256, "number": "decode", "diff_pct": 50, "reason": "their file has other bits", "date": "2026-12-02", **more}

    def test_known_ones(self):
        code, text, rows = self.go([self.entry()])
        self.assertEqual((code, rows[0]["result"], rows[0]["known_reason"]), (0, "known", "their file has other bits"), text)
        self.assertIn("reason: their file has other bits (2026-12-02)", text)
        # it has grown, it is another number, another run, another version: new
        for change, decode in (({}, 34.0), ({"number": "prefill"}, 30.0), ({"run": "second"}, 30.0), ({"version": "0.20.0"}, 30.0),
                               ({"prompt_tokens": 128}, 30.0), ({"accelerator": "gpu"}, 30.0), ({"diff_pct": -50}, 30.0)):
            self.assertEqual(self.go([self.entry(**change)], decode)[0], 1, change)
        code, text, _ = self.go([self.entry()], 34.0)
        self.assertIn("known at +50.0 % (their file has other bits, 2026-12-02), now +70.0 %: counted as new", text)
        self.assertEqual(self.go([self.entry(within=25)], 34.0)[0], 0)

    def test_agrees_again_and_not_seen(self):
        code, text, rows = self.go([self.entry()], 20.0)
        self.assertEqual((code, rows[0]["result"]), (0, "agree"))
        self.assertIn("no longer differs (their file has other bits, 2026-12-02); take it off the list", text)
        code, text, _ = self.go([self.entry(), self.entry(device="Pixel 9")])
        self.assertEqual(code, 0)
        self.assertIn("Pixel 9, Qwen3 0.6B, LiteRT-LM cpu, decode: not compared this time", text)

    def test_an_entry_without_a_reason_or_date_does_not_count(self):
        for change, lacks in (({"reason": ""}, "reason"), ({"date": "soon"}, "date as YYYY-MM-DD"), ({"diff_pct": None}, "diff_pct")):
            code, text, _ = self.go([self.entry(**change)])
            self.assertEqual(code, 1)
            self.assertIn(f"is not used: it lacks {lacks}", text)
        self.assertEqual(self.go({"a": 1})[0], 2)

    def test_written_entries_need_a_reason(self):
        new = os.path.join(self.dir, "new.json")
        code, _, _ = self.go([], 30.0, "--write-known", new)
        self.assertEqual(code, 1)
        with open(new, encoding="utf-8") as fh:
            entries = json.load(fh)
        self.assertEqual([(e["number"], e["diff_pct"], e["reason"]) for e in entries], [("decode", 50.0, "")])
        self.assertEqual(self.go(entries)[0], 1)
        self.assertEqual(self.go([dict(entries[0], reason="looked at")])[0], 0)

    def test_it_covers_the_conditions_it_was_written_for(self):
        """A difference that begins under other conditions is a new one, however equal its size."""
        path = os.path.join(self.dir, "known.json")
        ours = self.file("o.csv", SHEET + line(decode=30) + line(threads=8, decode=30))
        self.bench(self.file("t.csv", SHEET + line() + line(threads=8, decode=30)), "--ours", ours, "--write-known", path)
        with open(path, encoding="utf-8") as fh:
            entries = json.load(fh)
        self.assertEqual([(e["threads"], e["context"], e["bits"], len(e["file_sha256"])) for e in entries], [(4, 2048, "int8", 64)])
        self.file("known.json", [dict(e, reason="looked at") for e in entries])
        for four, eight, code in ((20, 30, 0), (30, 20, 1), (20, 20, 1)):
            _, text, _ = got = self.bench(self.file("t.csv", SHEET + line(decode=four) + line(threads=8, decode=eight)), "--ours", ours, "--known", path)
            self.assertEqual(got[0], code, text)
        for change, code in (({"context": 4096}, 1), ({"bits": "int4"}, 1), ({"file": "b-qwen3.litertlm"}, 1), ({"file_sha256": "0" * 64}, 1), ({"threads": "8"}, 1),
                             ({"threads": "4"}, 0), ({"context": "2,048"}, 0), ({"prompt_tokens": "1,024"}, 0), ({"file": "a-qwen3.litertlm"}, 0)):
            self.assertEqual(self.go([self.entry(**change)])[0], code, change)
        self.assertEqual(self.go([self.entry(prompt_tokens="many")])[0], 1)

    def test_new_ones_go_beside_the_old(self):
        """The list that is read can be the one that is written: an entry somebody gave a reason stays."""
        old, path = [self.entry(device="Pixel 9"), self.entry(diff_pct=20)], os.path.join(self.dir, "known.json")

        def entries():
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        for more in (("--known", path), ()):
            self.file("known.json", old)
            for _ in range(2):   # the second time replaces what the first one wrote, and no reason is lost
                code, text, _ = self.bench(self.file("t.csv", SHEET + line()), "--ours", self.file("o.csv", SHEET + line(decode=30)), *more, "--write-known", path)
                self.assertEqual((code, entries()[:2], [(e["diff_pct"], e["reason"]) for e in entries()[2:]]), (1, old, [(50.0, "")]), text)
        self.assertEqual(self.go([self.entry(within="2,5")])[0], 2)
        self.file("known.json", {"a": 1})
        self.assertEqual(self.bench(self.file("t.csv", SHEET + line()), "--ours", self.file("o.csv", SHEET + line(decode=30)), "--write-known", path)[0], 2)
        self.assertEqual(entries(), {"a": 1})


class Cells(Case):
    """A cell that can be read in a wrong way is not read at all."""

    def test_a_comma_that_is_no_thousands_comma(self):
        for theirs, more, named in (({}, ("--tolerance", "2,5"), "--tolerance"), ({}, ("--tolerance", "decode=2,5"), "--tolerance"), ({}, ("--tolerance", "2,500"), "--tolerance"),
                                    ({"clock": ""}, ("--set", "clock=2,5"), "CPU clock limit"), ({"clock": '"2,5"'}, (), "CPU clock limit"),
                                    ({"prompt": '"1024,0"'}, (), "prompt length"), ({"context": '"2048,0"'}, (), "context size"), ({"threads": '"4,0"'}, (), "threads")):
            code, text, rows = self.pair(line(**theirs), line(decode=24.0), *more)
            self.assertEqual((code, rows), (2, []), (theirs, more, text))
            self.assertRegex(text, rf"{named} '[\d,]+' has a comma.*; write [\d.]+\n")
            self.assertNotIn("agree", text)
        self.assertEqual(self.pair(line(prompt='"1,024"', context='"2,048"'), line())[0], 0)
        with self.assertRaises(ca.TwoReadings):
            ca.number("1,5e3")
        self.assertEqual([ca.number("1.5e3"), ca.number("1,5E3", ","), ca.number("1,024.5e1")], [1500, 1500, 10245])

    def test_a_file_with_decimal_commas_has_them_everywhere(self):
        text = (SHEET + line(clock="2,5C", decode="20,5C", prefill="100,0C")).replace("2,5C", "2|5").replace("20,5C", "20|5").replace("100,0C", "100|0")
        path = self.file("t.csv", text.replace(",", ";").replace("|", ","))
        single = ca.load_set(path, None, "theirs").singles[0]
        self.assertEqual((single["clock"], single["numbers"][("decode", None)], single["prompt_tokens"]), (2.5, 20.5, 1024))

    def test_a_cell_with_two_accelerators(self):
        both = line() + line(model="LFM3 1.7B")
        for change in ({"accelerator": "CPU+GPU"}, {"accelerator": '"GPU, CPU"'}, {"accelerator": "NPU with CPU fallback"}, {"runtime": "LiteRT-LM CPU", "accelerator": "GPU"},
                       {"runtime": "LiteRT-LM CPU/GPU", "accelerator": ""}):
            code, text, rows = self.pair(line(**change) + line(model="LFM3 1.7B"), both)
            self.assertEqual((code, [r["result"] for r in rows if r["model"] != "LFM3 1.7B"]), (0, ["not read"]), text)
            self.assertIn("names more than one accelerator", text)
            self.assertIn("1 not read.", text.splitlines()[0])
        for change in ({"accelerator": "CPU (XNNPACK)"}, {"runtime": "LiteRT-LM CPU"}):
            self.assertNotIn("more than one accelerator", self.pair(line(**change), both)[1], change)

    def test_what_is_written_never_takes_the_place_of_what_is_read(self):
        text = SHEET + line()
        with open(os.path.join(ca.MAPS, "sheet.json"), encoding="utf-8") as fh:
            sheet = fh.read()
        given = {"t.csv": text, "o.csv": text, "k.json": "[]", "m.json": sheet}
        for option in ("--html", "--write-known", "--csv"):
            for name in given if option != "--write-known" else ("t.csv", "o.csv", "m.json"):
                t, o, k, m = (self.file(n, x) for n, x in given.items())
                done = subprocess.run([sys.executable, ca.__file__, t, "--ours", o, "--known", k, "--map", m, option, os.path.join(self.dir, name)], capture_output=True, text=True)
                self.assertEqual((done.returncode, done.stdout), (2, ""), done.stderr)
                self.assertIn(f"{option} would write over", done.stderr)
                for n, x in given.items():
                    with open(os.path.join(self.dir, n), encoding="utf-8") as fh:
                        self.assertEqual(fh.read(), x)
            code, said, _ = self.bench(t, "--ours", o, "--html", os.path.join(self.dir, "none", "p.html"))
            self.assertEqual((code, "there is no folder" in said, "Traceback" in said), (2, True, False), said)
            os.makedirs(os.path.join(self.dir, "there"), exist_ok=True)
            code, said, _ = self.bench(t, "--ours", o, "--html", os.path.join(self.dir, "there"))
            self.assertEqual((code, "is a folder; name a file" in said), (2, True), said)

    def test_words_for_a_run_that_can_be_read_both_ways(self):
        for word in ("warm, first run discarded", "warm (first 3 dropped)", "not the first", "2nd (1st excluded)", "after the first", "first run left out", "not warm"):
            with self.assertRaises(ca.CannotCompare, msg=word):
                ca.run_of(word)
        for word, want in (("cold, first run", "first"), ("warm, after 3 runs", "later"), ("first after install", "first-ever"), ("first of a process", "first"),
                           ("second or later in a process", "later")):
            self.assertEqual(ca.run_of(word), want)
        code, text, _ = self.pair(line(run='"warm, first run discarded"', decode=20), line(decode=10) + line(run="second", decode=20))
        self.assertEqual(code, 2, text)

    def test_what_a_message_asks_for_works_as_it_is_written(self):
        """A map with that one line adds to the ready map. The message names every word it can be and picks none: the wrong one
        puts another number of ours beside theirs."""
        word = "warm, first run discarded"
        ours = self.file("o.csv", SHEET + line(decode=10) + line(run="second", decode=20))
        theirs = self.file("t.csv", SHEET + line(run=f'"{word}"', decode=20))
        code, text, _ = self.bench(theirs, "--ours", ours)
        self.assertEqual((code, '"words": {"run": {"' + word + '": "first" or "later"}} (for every row of the sheet)' in text), (2, True), text)
        for said, want in (("later", 0), ("first", 1)):
            code, text, _ = self.bench(theirs, "--ours", ours, "--map", self.file("m.json", {"words": {"run": {word: said}}}))
            self.assertEqual(code, want, text)
        for cell in ("CPU (no GPU)", "Tile 7"):
            theirs = self.file("t.csv", SHEET + line(accelerator=cell))
            code, text, _ = self.bench(theirs, "--ours", self.file("o.csv", SHEET + line()))
            self.assertEqual((code, '"words": {"accelerator": {"' + cell + '": "cpu" or "gpu" or "npu"}}' in text), (2, True), text)
            code, text, _ = self.bench(theirs, "--ours", self.file("o.csv", SHEET + line()), "--map", self.file("m.json", {"words": {"accelerator": {cell: "cpu"}}}))
            self.assertEqual(code, 0, text)
        theirs = self.file("t.csv", "Speeds, December, all phones, by hand\n" + SHEET + line())
        code, text, _ = self.bench(theirs, "--ours", self.file("o.csv", SHEET + line()), "--map", self.file("m.json", {"skip_lines": 1}))
        self.assertEqual(code, 0, text)

    def test_a_point_before_three_digits_between_semicolons(self):
        """A German sheet writes 1234 as 1.234."""
        def sheet(**change):
            return (SHEET + line(ttft="", **change)).replace(",", ";")
        ours = self.file("o.csv", SHEET + line())
        code, text, _ = self.bench(self.file("t.csv", sheet(prefill="1.234", decode="20")), "--ours", ours)
        self.assertEqual((code, "'1.234' can be read two ways" in text), (2, True), text)
        for change, want in ((dict(prefill="1.234", decode="20.5"), 1.234), (dict(prefill="1.234", decode="20|5"), 1234), (dict(prefill="123.4567", decode="20"), 123.4567)):
            path = self.file("t.csv", sheet(**change).replace("|", ","))
            self.assertEqual(ca.load_set(path, None, "theirs").singles[0]["numbers"][("prefill", None)], want)

    def test_a_line_above_the_column_names(self):
        body = (SHEET + line()).replace(",", ";")
        code, text, _ = self.bench(self.file("t.csv", "sep=;\n" + body), "--ours", self.file("o.csv", SHEET + line()))
        self.assertEqual((code, "line 3" in text), (0, True), text)
        _, text, _ = self.bench(self.file("t.csv", "Speeds, December, all phones, by hand\n" + SHEET + line()), "--ours", self.file("o.csv", SHEET + line()))
        self.assertIn("line 1 has 4 cells and line 2 has 18", text)
        self.assertIn('"skip_lines": 1', text)


class FirstLine(Case):
    """The line on top: every row of theirs in one group, and the numbers add up to all of them."""

    maxDiff = None

    def first(self, theirs, ours, *more):
        """The first line; the same on top of the table, of both pages and of the report."""
        t, o, page = self.file("t.csv", SHEET + theirs), self.file("o.csv", SHEET + ours), os.path.join(self.dir, "p.html")
        found = set()
        for form in ((), ("--table",)):
            _, text, _ = self.bench(t, "--ours", o, "--html", page, *form, *more)
            with open(page, encoding="utf-8") as fh:
                found |= {text.splitlines()[0], html.unescape(re.search("<p>(.*?)</p>", fh.read()).group(1))}
        self.assertEqual(len(found), 1, found)
        said = found.pop()
        numbers = [int(x) for x in re.findall(r"(?:: |, )(\d+) [a-z]", said)]
        self.assertEqual(int(said.split()[0]), sum(numbers), said)
        self.assertNotIn("agree", said)
        return said

    def test_each_row_is_in_one_group(self):
        two = dict(runtime="llama.cpp", version="b13000", accelerator="GPU")
        said = self.first(
            line() + line(model="Gemma 4 E2B", threads="", clock="", sha="") + line(model="Gemma 4 E4B", threads="") + line(model="LFM3 1.7B", version="0.20.0", threads=6)
            + line(model="LFM2 1.2B", threads=6) + line(device="Pixel 9") + line(model="Qwen3 4B") + line(model="Qwen3 1.7B", decode="", prefill="")
            + line(model="Qwen3 8B") + line(model="Qwen3 8B", decode=21) + line(model="Qwen3 14B", **two) + line(runtime=""),
            line() + line(model="Gemma 4 E2B") + line(model="Gemma 4 E4B") + line(model="LFM3 1.7B") + line(model="LFM2 1.2B") + line(model="Qwen3 4B", threads="")
            + line(model="Qwen3 1.7B", ttft="") + line(model="Qwen3 8B") + line(model="Qwen3 14B", **dict(two, version="b13000-snapdragon")))
        self.assertEqual(said, "12 rows of theirs: 1 beside ours, 3 complete on our side and waiting only for columns of their sheet (threads 2, file sha256 1, "
                               "CPU clock limit 1, kind of release file 1), 1 need their file or build (version 1), 1 not measured by us yet, "
                               "1 measured by us under another condition (threads 1), 1 waiting for a column on our side (threads 1), "
                               "1 without a number that both sides have, 2 with several rows under the same conditions, 1 not read.")

    def test_a_length_that_our_record_leaves_out(self):
        """The gap is ours, whatever else their sheet lacks."""
        t, o = (self.file(n, "Task," + SHEET + "long," + line(**gone)) for n, gone in (("t.csv", dict(threads="")), ("o.csv", dict(prompt="", output=""))))
        _, text, _ = self.bench(t, "--ours", o)
        self.assertIn("0 complete on our side", text.splitlines()[0])
        self.assertIn("1 waiting for a column on our side (prompt length 1, output length 1).", text.splitlines()[0])

    def test_a_row_that_may_be_the_same_is_nearer_than_one_that_is_not(self):
        said = self.first(line(), line(version="0.20.0") + line(threads="", clock="", context="", date="2026-11-01"))
        self.assertIn("1 waiting for a column on our side (threads 1, context size 1, CPU clock limit 1)", said)


class Builds(Case):
    def test_one_build_and_the_kind_of_its_file(self):
        for theirs, ours, want in (("b13000", "b13000-snapdragon", "theirs does not say which file of that build, ours is b13000-snapdragon"),
                                   ("b13000-snapdragon", "b13000", "ours does not say which file of that build, theirs is b13000-snapdragon"),
                                   ("13000", "b13000-snapdragon", "theirs does not say which file"), ("0.21.0", "v0.21.0-pregpu", "theirs does not say which file")):
            code, text, rows = self.pair(line(version=theirs), line(version=ours))
            self.assertEqual((code, rows[0]["all_differences"]), (3, ""), text)
            self.assertIn(f"version ({want}", rows[0]["not_known"])
        for theirs, ours, code in (("b13000-snapdragon", "b13000-snapdragon", 0), ("b13000-0123abcde", "b13000", 0), ("b13000-vulkan", "b13000-snapdragon", 3),
                                   ("b13001", "b13000-snapdragon", 3), ("0.21.0-rc1", "0.21.0", 3), ("b13000", "b13000", 0)):
            got, text, rows = self.pair(line(version=theirs), line(version=ours))
            self.assertEqual((got, "version" in rows[0]["all_differences"]), (code, code == 3), text)
        _, text, _ = self.pair(line(version="b13000"), line(version="b13000-snapdragon"), "--table")
        self.assertIn("Same version? Theirs does not say which file of that build, ours is b13000-snapdragon.", text)


class SeveralSets(Case):
    """--ours more than once: the sets are read beside each other, and each row names the file it comes from."""

    def rows(self, **change):
        return [dict(r, **change) for r in sitting(NEW) if r["runtime"] == "litert-lm-gpu" and r["model_id"] == "litert-community/Qwen3-0.6B"
                and r["task"] == "long-context-1024-gen256" and r["cold_run"] == "True" and r["decode_tps"]]

    def test_a_second_set_beside_the_first(self):
        sheet = self.file("t.csv", SHEET + line() + line(model="LFM3 1.7B", decode=30))
        first, second = self.file("a/o.csv", SHEET + line()), self.file("b/o.csv", SHEET + line(model="LFM3 1.7B", decode=40))
        self.assertEqual([r["result"] for r in self.bench(sheet, "--ours", first)[2]][-1], "no row of ours")
        code, text, rows = self.bench(sheet, "--ours", first, "--ours", second)
        self.assertEqual((code, {(r["model"], r["result"]) for r in rows if r["number"] == "decode"}), (1, {("Qwen3 0.6B", "agree"), ("LFM3 1.7B", "differ")}), text)
        self.assertIn(f"Ours:   {first} (map sheet)\n        {second} (map sheet)\n", text)

    def test_the_folder_of_a_run_beside_a_summary(self):
        """The records are read where they are, and the row names them there. A run that both hold is one row."""
        self.need_records(NATIVE)
        source = os.path.join(ROOT, NATIVE)
        with open(os.path.join(source, "app-path-android", next(n for n in sorted(os.listdir(os.path.join(source, "app-path-android")))
                                                                if n.startswith("llama.cpp_") and n.endswith(".json"))), encoding="utf-8") as fh:
            record = json.load(fh)
        run = os.path.join(self.dir, "2026-12-23-mine-android")
        self.file("2026-12-23-mine-android/app-path-android/a.json", record)
        theirs = self.table("t.csv", [dict(r, source="results/raw/x/a.json", campaign="x", timestamp="2026-12-22T00:00:00Z") for r in sitting(NATIVE)
                                      if r["model_id"] == record["model"]["id"] and r["runtime"] == record["runtime"]])
        only, both = (self.bench(theirs, *ours, "--include-cpu-capped") for ours in (("--ours", run), ("--ours", RUNS, "--ours", run)))
        self.assertIn(os.path.join(run, "app-path-android/a.json"), {r["our_record"] for r in only[2]}, only[1])
        self.assertTrue({r["our_record"] for r in both[2]}, both[1])
        self.assertIn(f"        {run} (map device-runs)", both[1])
        ours = ca.joined([ca.load_set(p, None, "ours") for p in (run, run)])
        ca.collect_all(ours)
        alone = ca.load_set(run, None, "ours")
        ca.collect_all(alone)
        self.assertEqual(len(ours.rows) + len(ours.uncounted) // 2, len(alone.rows) + len(alone.uncounted))


class Closeness(Case):
    """How near the speeds lie when no row could be compared. The line claims nothing: a condition differs or is not known in every row."""

    MODELS = ("Qwen3 0.6B", "LFM3 1.7B", "Gemma 4 E2B", "Qwen3.5 0.8B")

    def said(self, *rows, **change):
        """The line for rows of (prompt speed, reply speed) in per cent of theirs; ours ran with twice the threads."""
        sheets = ["".join(line(model=m, prefill="" if p is None else at(200, p), decode="" if d is None else at(100, d), **more) for m, (p, d) in zip(self.MODELS, rows))
                  for at, more in ((lambda full, pct: full, {}), (lambda full, pct: round(full * (1 + pct / 100), 6), {"threads": 8, **change}))]
        code, text, _ = self.pair(*sheets)
        lines = text.splitlines()
        found = [i for i, x in enumerate(lines) if x.startswith("Not compared, and no proof")]
        if not found:
            return None
        self.assertEqual((code, len(found), lines[found[0] - 1].split(":")[0]), (3, 1, "Nothing to compare"), text)
        return lines[found[0]]

    def test_the_line(self):
        start, end = "Not compared, and no proof of agreement: in the ", " In each of these rows at least one condition differs or is not known."
        for rows, want in ((((1, -4), (7, 9), (-12, 15.2)), "3 rows with numbers on both sides, 2 of 6 speeds lie within 5 % of theirs, 4 within 10 %, all within 16 %."),
                           (((1, -4), (5, -5)), "2 rows with numbers on both sides, all 4 speeds lie within 5 % of theirs."),
                           (((1, 5.01), (10, 2)), "2 rows with numbers on both sides, 2 of 4 speeds lie within 5 % of theirs, all within 10 %."),
                           (((6, 7), (8, 30)), "2 rows with numbers on both sides, none of 4 speeds lies within 5 % of theirs, 3 within 10 %, all within 30 %."),
                           (((16, None), (None, -20)), "2 rows with numbers on both sides, none of 2 speeds lies within 5 % of theirs, none within 10 %, all within 20 %."),
                           (((1, 20), (30, None)), "2 rows with numbers on both sides, 1 of 3 speeds lies within 5 % of theirs, 1 within 10 %, all within 30 %."),
                           (((1, 2), (None, None)), "one row with numbers on both sides, all 2 speeds lie within 5 % of theirs.")):
            end_of = end.replace("each of these rows", "this row") if want.startswith("one row") else end
            self.assertEqual(self.said(*rows), start + want + end_of, rows)
        for speed, want in ((3, "the one speed lies within 5 % of theirs."), (6.5, "the one speed lies within 7 % of theirs.")):
            self.assertIn("in the one row with numbers on both sides, " + want + " In this row", self.said((speed, None)))

    def test_only_speeds_and_only_when_nothing_was_compared(self):
        self.assertIsNone(self.said((None, None)))                      # the first token alone is no speed
        self.assertIsNone(self.said((1, 2), (3, 4), threads=4))         # these rows are compared
        code, text, _ = self.pair(line() + line(model="LFM3 1.7B"), line(threads=8) + line(model="LFM3 1.7B"))
        self.assertEqual(code, 0, text)
        self.assertNotIn("Not compared, and no proof of agreement", text)

    def test_the_tolerance_does_not_move_it(self):
        sheets = self.file("t.csv", SHEET + line()), "--ours", self.file("o.csv", SHEET + line(threads=8, decode=21.4, prefill=101))
        lines = [[x for x in self.bench(*sheets, *more)[1].splitlines() if x.startswith("Not compared, and no proof")] for more in ((), ("--tolerance", "20"))]
        self.assertEqual(lines[0], lines[1])
        self.assertIn("1 of 2 speeds lies within 5 % of theirs, all within 7 %.", lines[0][0])


class AtTheEnd(Case):
    """The line at the end: how many rows agree. It counts by the rule of "agree" and "close" and judges nothing new."""
    MODELS = ("Qwen3 0.6B", "Qwen3 1.7B", "Qwen3 4B", "LFM3 1.7B")
    RULE = "each number is within 5 % of theirs, or theirs lies inside the spread of our own repeated runs."
    NONE = "each has a number that is not within 5 % of theirs, and the spread of our own repeated runs does not explain it."
    CANNOT = "This comparison cannot tell: no row has all conditions in common. What differs or is not known: "

    def end(self, theirs, ours, *more):
        _, text, _ = self.pair(theirs, ours, *more)
        found = [x for x in text.splitlines() if x.startswith(("Do the two sides agree? ", "This comparison cannot tell"))]
        self.assertLessEqual(len(found), 1, text)
        if found:  # the last line but the one that says the exit code in words
            self.assertEqual([x for x in text.splitlines() if x][-2], found[0], text)
        return found[0].replace("Do the two sides agree? ", "") if found else None, text

    def rows(self, *speeds, **more):
        return "".join(line(model=m, decode=s, **more) for m, s in zip(self.MODELS, speeds))

    def test_the_line(self):
        ours = self.rows(20, 20, 20, 20)
        for theirs, want in ((self.rows(20, 20.5, 19.5, 20), f"4 of 4 compared rows do: {self.RULE}"),
                             (self.rows(20, 30, 19.5, 20), f"3 of 4 compared rows do: {self.RULE} The other row is listed first above."),
                             (self.rows(20, 30, 40, 30), f"1 of 4 compared rows does: {self.RULE} The other 3 rows are listed first above."),
                             (self.rows(30, 30), f"None of 2 compared rows does: {self.NONE}"),
                             (self.rows(20), f"1 of 1 compared row does: {self.RULE}"),
                             (self.rows(20, 20, 30, threads=8), f"{self.CANNOT}threads (3). In 2 of 3 rows {self.RULE} That is no proof of agreement."),
                             (self.rows(30, threads=8, version=""), f"{self.CANNOT}threads (1), version (1)."),
                             (self.rows(20, 30) + line(model="Qwen3 4B", decode=20, threads=8) + line(model="LFM3 1.7B", decode=40, threads=8),
                              f"1 of 2 compared rows does: {self.RULE} The other row is listed first above. Of 2 rows with a condition that differs or is not known, 1 lies as near. "
                              "That is no proof of agreement."),
                             (self.rows(20) + line(model="Qwen3 4B", decode=40, threads=8),
                              f"1 of 1 compared row does: {self.RULE} Of 1 row with a condition that differs or is not known, none lies as near.")):
            said, text = self.end(theirs, ours)
            self.assertEqual(said, want, text)
        self.assertIsNone(self.end(self.rows(20), line(device="Pixel 9"))[0])          # no number on both sides
        self.assertIn("each number is within 60 % of theirs", self.end(self.rows(30), ours, "--tolerance", "60")[0])
        self.assertIn("each number is within its limit of theirs (decode 60 %, prompt speed 5 %, first token 5 %, memory 5 %), or", self.end(self.rows(30), ours, "--tolerance", "decode=60")[0])

    def test_our_own_spread_counts(self):
        """Theirs is 7.5 % away, and one of our own runs was there too. One number outside is enough for a row to be outside."""
        for days, want in (((20, 21.5, 20), "1 of 1 compared row does"), ((20, 20, 20), "None of 1 compared row does")):
            said, text = self.end(line(decode=21.5), "".join(line(decode=x, date=f"2026-12-0{i}") for i, x in enumerate(days, 1)))
            self.assertTrue(said.startswith(want), text)
        self.assertTrue(self.end(line(prefill=100), line(prefill=150))[0].startswith("None of 1 compared row does"))
        # runs of ours that lie too far apart explain nothing, also when theirs lies between them
        said, text = self.end(line(decode=27), "".join(line(decode=x, date=f"2026-12-0{i}") for i, x in enumerate((10, 30, 20), 1)))
        self.assertEqual(said, f"None of 1 compared row does: {self.NONE}", text)
        self.assertIn("our own repeated runs lie 100 % apart: measure ours again", text)

    def test_the_rows_outside_stand_first(self):
        """In the report and on its page, also among the rows that were not compared. The csv keeps the order of their file."""
        first = lambda text, words: sorted(self.MODELS, key=lambda m: text.index(m, text.index(words)))[0]
        for change, words in (({}, "DIFFER"), ({"threads": 8}, "NOT COMPARED")):
            theirs, ours = self.rows(20, 20, 40, 20, **change), self.rows(20, 20, 20, 20)
            _, text, rows = self.pair(theirs, ours)
            self.assertEqual(first(text, words), "Qwen3 4B")
            self.assertEqual([r["model"] for r in rows if r["number"] == "decode"], list(self.MODELS))
            page = os.path.join(self.dir, "p.html")
            self.pair(theirs, ours, "--html", page)
            self.assertEqual(first(open(page, encoding="utf-8").read(), "<tbody>"), "Qwen3 4B")
            self.assertIn("This comparison cannot tell" if change else "Do the two sides agree? ", open(page, encoding="utf-8").read())
        said, text = self.end(self.rows(20, 20, 40, 20), self.rows(20, 20, 20, 20), "--table")   # it judges nothing, and keeps the order of their file
        self.assertEqual((said, first(text, "THE SAME CONDITIONS")), (None, "Qwen3 0.6B"))


# started by a git hook, the tests would write into its repository; and their commits have names of their own
for name in (*hub_history.PLACES, "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
    os.environ.pop(name, None)


class FakeHub(Case):
    """Repositories on the disk in place of the Hub: each large file is the small text with its sha256 that git keeps for it."""
    A, B, C = ("a" * 64, "b" * 64, "c" * 64)

    def setUp(self):
        super().setUp()
        self.asked = []

        def fetch(name, folder, real=self.hub.temp_original):
            self.asked.append(name)
            return real(name, folder)
        self.hub.side_effect = fetch
        for name, value in (("HUB", "file://" + os.path.join(self.dir, "hub")), ("SECONDS", 900)):  # on a full machine git itself is slow
            patch = mock.patch.object(hub_history, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def publish(self, name, *states):
        """A repository; each state is (day, {path: sha256, text or None for a file taken away}), and the committer when it is not the Hub. -> the commits"""
        folder, commits = os.path.join(self.dir, "hub", name), []
        os.makedirs(folder)

        def git(*args, day="2026-01-01", who="system@huggingface.co"):
            when = f"{day}T12:00:00Z"
            return subprocess.run(["git", "-c", "user.name=t", "-c", f"user.email={who}", "-c", "init.defaultBranch=main", *args], cwd=folder, check=True, capture_output=True,
                                  text=True, env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}).stdout.strip()
        git("init", "-q")
        git("config", "uploadpack.allowFilter", "true")
        for day, files, *who in states:
            for path, sha in files.items():
                full = os.path.join(folder, path)
                os.makedirs(os.path.dirname(full), exist_ok=True)
                if sha is None:
                    os.remove(full)
                    continue
                with open(full, "w", encoding="utf-8") as fh:
                    fh.write(f"version https://git-lfs.github.com/spec/v1\noid sha256:{sha}\nsize 123\n" if re.fullmatch("[0-9a-f]{64}", sha) else sha)
            git("add", "-A", day=day)
            git("commit", "-q", "-m", "x", day=day, **({"who": who[0]} if who else {}))
            commits.append(git("rev-parse", "HEAD"))
        return commits


class FileHistory(FakeHub):
    """hub_history.py: which bytes a name of a public repository stood for, and when."""

    def spans(self, name, repo="acme/m"):
        return [(c.sha256[0], c.since[:10], c.until and c.until[:10]) for c in hub_history.Repository(repo).contents(name)]

    def test_every_content_and_its_days(self):
        self.publish("acme/m", ("2026-01-01", {"README.md": "x"}), ("2026-02-01", {"m.litertlm": self.A}), ("2026-02-05", {"README.md": "y"}), ("2026-03-01", {"m.litertlm": self.B}),
                     ("2026-04-01", {"m.litertlm": self.A}), ("2026-05-01", {"m.litertlm": None, "gguf/n.gguf": self.C}), ("2026-06-01", {"m.litertlm": self.C}))
        self.assertEqual(self.spans("m.litertlm"), [("a", "2026-02-01", "2026-03-01"), ("b", "2026-03-01", "2026-04-01"), ("a", "2026-04-01", "2026-05-01"), ("c", "2026-06-01", None)])
        self.assertEqual(self.spans("M.LiteRTLM"), self.spans("m.litertlm"))
        self.assertEqual(self.spans("n.gguf"), [("c", "2026-05-01", None)])
        self.assertEqual(self.spans("gguf/n.gguf"), self.spans("n.gguf"))

    def test_started_by_a_git_hook(self):
        """The hook's repository has a file of the same name. The answer is that of the Hub."""
        self.publish("acme/m", ("2026-02-01", {"m.litertlm": self.A}))
        self.publish("somebody/own", ("2026-02-01", {"m.litertlm": self.B}))
        own = os.path.join(self.dir, "hub", "somebody/own")
        with mock.patch.dict(os.environ, {"GIT_DIR": os.path.join(own, ".git"), "GIT_WORK_TREE": own, "GIT_INDEX_FILE": os.path.join(own, ".git", "index")}):
            self.assertEqual([c.sha256 for c in hub_history.Repository("acme/m").contents("m.litertlm")], [self.A])

    def test_one_question_for_a_repository(self):
        self.publish("acme/m", ("2026-01-01", {"a.gguf": self.A, "b.gguf": self.B}))
        r = hub_history.Repository("acme/m")
        self.assertEqual([r.contents(x)[0].sha256 for x in ("a.gguf", "b.gguf", "a.gguf")], [self.A, self.B, self.A])
        self.assertEqual(self.asked, ["acme/m"])

    def test_what_cannot_be_found(self):
        self.publish("acme/m", ("2026-01-01", {"x/a.gguf": self.A, "y/a.gguf": self.B, "small.txt": "no hash", "big.txt": "z" * 3000}))
        for repo, name, said in (("acme/m", "a.gguf", "2 different files of this repository have this name: give the folder too"), ("acme/m", "none.gguf", "never had a file of this name"),
                                 ("acme/m", "small.txt", "gives no sha256"), ("acme/m", "big.txt", "gives no sha256"), ("acme/none", "a.gguf", "shows no repository acme/none without a sign-in")):
            with self.assertRaisesRegex(hub_history.NotFound, said):
                hub_history.Repository(repo).contents(name)
        with self.assertRaisesRegex(hub_history.NotFound, "revision 000000000000 is not in the history of the repository's main branch"):
            hub_history.Repository("acme/m").at("0" * 40, "x/a.gguf")

    def test_one_name_in_two_folders(self):
        """A person rarely writes the folder. Then every file that ever had the name counts, and different bytes settle nothing."""
        self.publish("acme/moved", ("2026-01-01", {"m.gguf": self.A}), ("2026-02-01", {"m.gguf": None, "q4/m.gguf": self.B}))
        self.publish("acme/same", ("2026-01-01", {"m.gguf": self.A}), ("2026-02-01", {"m.gguf": None, "q4/m.gguf": self.A}))
        both, = self.publish("acme/both", ("2026-01-01", {"m.gguf": self.A, "q4/M.gguf": self.B}))
        for repo in ("acme/moved", "acme/both"):
            with self.assertRaisesRegex(hub_history.NotFound, "2 different files"):
                hub_history.Repository(repo).contents("m.gguf")
        with self.assertRaisesRegex(hub_history.NotFound, "2 different files"):
            hub_history.Repository("acme/both").at(both, "m.gguf")
        self.assertEqual(self.spans("q4/m.gguf", "acme/moved"), [("b", "2026-02-01", None)])
        self.assertEqual(self.spans("m.gguf", "acme/same"), [("a", "2026-01-01", None)])
        self.assertEqual(hub_history.Repository("acme/both").at(both[:7], "q4/M.gguf"), self.B)

    def test_a_commit_that_was_pushed_later(self):
        """A commit made on somebody's computer may have come to the Hub at any time until the Hub's own next commit."""
        self.publish("acme/m", ("2026-01-01", {"m.gguf": self.A}), ("2026-02-01", {"m.gguf": self.B}, "me@example.com"), ("2026-04-01", {"README.md": "x"}), ("2026-05-01", {"m.gguf": self.C}, "me@example.com"))
        self.assertEqual(self.spans("m.gguf"), [("a", "2026-01-01", "2026-04-01"), ("b", "2026-02-01", None), ("c", "2026-05-01", None)])

    def test_no_answer(self):
        for error, kind, said in (("remote: We had to rate limit your IP\nfatal: unable to access: The requested URL returned error: 429", hub_history.NoAnswer, "too many questions"),
                                  ("fatal: unable to access: Could not resolve host: huggingface.co", hub_history.NoAnswer, "cannot be reached"),
                                  ("fatal: could not read Username for 'https://huggingface.co': terminal prompts disabled", hub_history.NotFound, "without a sign-in")):
            with mock.patch.object(hub_history.subprocess, "run", return_value=subprocess.CompletedProcess([], 128, "", error)), self.assertRaisesRegex(kind, said):
                hub_history.Repository("acme/m").contents("a.gguf")
        for error, said in ((subprocess.TimeoutExpired("git", 900), "did not answer within 900 seconds"), (FileNotFoundError(2, "No such file or directory"), "git cannot be started")):
            with mock.patch.object(hub_history.subprocess, "run", side_effect=error), self.assertRaisesRegex(hub_history.NoAnswer, said):
                hub_history.Repository("acme/m").contents("a.gguf")


class NamedFile(FakeHub):
    """A file that a sheet names by repository and name. A file is its sha256: the Hub's history gives it, a name alone never does."""
    HEAD = "Phone,Model,Repository,File,Runtime,Accelerator,Version,Prompt tokens,Output tokens,Run,Threads,Context,Clock limit,Decode (tok/s),{}\n"
    ROW = "Pixel 8a,Qwen3 0.6B,{},{},LiteRT-LM,CPU,0.21.0,1024,256,first,4,2048,0,20,{}\n"

    def ask(self, extra="", cell="", *more, repo="acme/Qwen3-0.6B", file="m.litertlm", ours=None):
        """The pair of their one row with ours, which holds the bytes A."""
        code, text, rows = self.bench(self.file("t.csv", self.HEAD.format(extra or "Fan") + self.ROW.format(repo, file, cell)), "--ours",
                                      self.file("o.csv", SHEET + (ours or line(sha=self.A, file="m.litertlm"))), *more)
        return code, text, rows

    def test_one_content(self):
        self.publish("acme/Qwen3-0.6B", ("2026-02-01", {"m.litertlm": self.A}), ("2026-03-01", {"README.md": "x"}))
        code, text, rows = self.ask()
        self.assertEqual((code, rows[0]["result"]), (0, "agree"), text)
        self.assertIn("file: looked up on the Hub: one content since 2026-02-01", text)
        # the address of the file says the same, and so does a model with its owner
        for how in (dict(repo="", file="https://huggingface.co/acme/Qwen3-0.6B/blob/main/m.litertlm"), dict(repo="https://huggingface.co/acme/Qwen3-0.6B/tree/main"), dict(repo="hf.co/acme/Qwen3-0.6B")):
            self.assertEqual(self.ask(**how)[0], 0, how)
        sheet = self.HEAD.replace("Model,Repository", "Repository,Model").format("Fan") + self.ROW.format("", "m.litertlm", "").replace("Qwen3 0.6B,", ",acme/Qwen3-0.6B").replace("Qwen3-0.6B,m.", "Qwen3-0.6B,m.")
        self.assertIn("one content since", self.bench(self.file("t.csv", sheet), "--ours", self.file("o.csv", SHEET + line(sha=self.A)))[1])
        # other bytes than ours are another file
        code, text, rows = self.ask(ours=line(sha=self.B, file="m.litertlm"))
        self.assertEqual(rows[0]["first_difference"][:4], "file", text)
        self.assertIn("one content since", text)
        # theirs is older than the file
        code, text, rows = self.ask("Date", "2026-01-20")
        self.assertIn("file (public under this name since 2026-02-01, and theirs is of 2026-01-20)", text)
        self.assertEqual(rows[0]["result"], "not compared")

    def test_two_contents(self):
        first, second = self.publish("acme/Qwen3-0.6B", ("2026-02-01", {"m.litertlm": self.B}), ("2026-03-01", {"m.litertlm": self.A}))
        code, text, rows = self.ask()
        self.assertEqual((code, rows[0]["result"]), (3, "not compared"))
        self.assertIn("file (2 files were public under this name, from 2026-02-01 and 2026-03-01: give the date of the measurement or the revision)", text)
        self.assertIn("a row needs to be compared: Date (1). docs/check-against.md says how to write each.\nWhat to type next: --their-date … could bring 1 row beside ours.\n", text)
        self.assertIn("Same file? 2 files were public under this name", self.ask("Fan", "", "--table")[1])
        for how in (("Date", "2026-04-01"), ("Fan", "", "--their-date", "2026-04-01"), ("Model revision", second)):
            code, text, rows = self.ask(*how)
            self.assertEqual((code, rows[0]["result"]), (0, "agree"), text)
        self.assertIn(f"file: looked up on the Hub at revision {second[:8]}", text)
        self.assertIn("file: looked up on the Hub: 2 contents, the one from 2026-03-01 on, by the date of theirs", self.ask("Date", "2026-04-01")[1])
        for how in (("Date", "2026-02-15"), ("Model revision", first)):  # the older bytes, which ours are not
            self.assertEqual(self.ask(*how)[2][0]["first_difference"][:4], "file")
        for day in ("2026-02-28", "2026-03-01", "2026-03-02"):  # a day of theirs may be another day in UTC
            _, text, rows = self.ask("Date", day)
            self.assertIn(f"and the date of theirs, {day}, does not settle which: give the revision or the sha256", text)
            self.assertIn("needs to be compared: Model revision (1)", text)
            self.assertEqual(rows[0]["result"], "not compared")

    def test_a_revision_that_cannot_be_used(self):
        """It is never passed over: the date or the only content would answer for another state than the one that was named."""
        first, second = self.publish("acme/Qwen3-0.6B", ("2026-02-01", {"m.litertlm": self.B}), ("2026-03-01", {"m.litertlm": self.A}))
        for state, result in ((second[:7], "agree"), (second[:12].upper(), "agree"), (first[:10], "not compared"), ("main", "agree")):
            _, text, rows = self.ask("Model revision,Date", f"{state},2026-04-01")
            self.assertEqual(rows[0]["result"], result, text)
            self.assertEqual(rows[0]["first_difference"][:4], "" if result == "agree" else "file", text)
        for state, said in (("0123456789", "file (revision 0123456789 is not in the history of the repository's main branch)"), ("v2", "file (the revision 'v2' is no commit, and only the main branch is looked at"),
                            (first[:6], "is no commit")):
            _, text, rows = self.ask("Model revision,Date", f"{state},2026-04-01")
            self.assertIn(said, text)
            self.assertEqual(rows[0]["result"], "not compared")
        for link, said in (("blob/4bit", "the revision '4bit' is no commit"), ("resolve/refs/pr/3", "is no commit"), (f"blob/{second}", "looked up on the Hub at revision"), ("resolve/main", "the one from 2026-03-01 on")):
            self.assertIn(said, self.ask("Date", "2026-04-01", repo="", file=f"https://huggingface.co/acme/Qwen3-0.6B/{link}/m.litertlm?download=true")[1])

    def test_a_date_and_a_commit_that_was_pushed_later(self):
        self.publish("acme/Qwen3-0.6B", ("2026-01-01", {"m.litertlm": self.B}), ("2026-02-01", {"m.litertlm": self.A}, "me@example.com"), ("2026-04-01", {"README.md": "x"}))
        for day, said in (("2026-02-15", "does not settle which"), ("2026-05-01", "the one from 2026-02-01 on, by the date of theirs"), ("2026-01-20", "the one from 2026-01-01 until 2026-04-01 by the date of theirs")):
            self.assertIn(said, self.ask("Date", day)[1])
        text = self.ask()[1]  # no date is promised to settle it
        self.assertIn("from 2026-01-01 and 2026-02-01: give the revision)", text)
        self.assertIn("needs to be compared: Model revision (1)", text)
        self.assertNotIn("--their-date", text)

    def test_a_slow_repository(self):
        """It does not keep the others from being asked; after a second one without an answer the Hub is left alone."""
        for name in ("acme/A", "acme/C"):
            self.publish(name, ("2026-02-01", {"m.litertlm": self.A}))
        real = self.hub.side_effect

        def fetch(name, folder):
            if "slow" in name:
                self.asked.append(name)
                raise hub_history.NoAnswer("the Hub did not answer within 20 seconds")
            return real(name, folder)
        self.hub.side_effect = fetch
        pool = ca.concurrent.futures.ThreadPoolExecutor
        for repos, asked, agree in ((("slow/1", "acme/A", "acme/C"), 3, 2), (("slow/1", "slow/2", "acme/A"), 2, 0)):
            self.asked.clear()
            sheet = self.HEAD.format("Fan") + "".join(self.ROW.format(r, "m.litertlm", "").replace("Pixel 8a", f"Pixel {i}") for i, r in enumerate(repos, 5))
            with mock.patch.object(ca.concurrent.futures, "ThreadPoolExecutor", lambda n: pool(1)):  # one after the other
                _, text, rows = self.bench(self.file("t.csv", sheet), "--ours", self.file("o.csv", SHEET + "".join(line(device=f"Pixel {i}", sha=self.A, file="m.litertlm") for i in (5, 6, 7))))
            self.assertEqual((len(self.asked), sum(r["result"] == "agree" for r in rows)), (asked, agree), text)

    def test_a_folder_and_a_file_in_parts(self):
        """Ours is one hash of all files of such a model. The hash of one of them says neither that it is the same nor that it is another."""
        both = dict(runtime="MLX", accelerator="GPU", threads="", clock="", model="acme/Qwen3-0.6B")
        self.publish("acme/Qwen3-0.6B", ("2026-02-01", {"model.safetensors": self.A, "m-00001-of-00002.gguf": self.B}))
        for file in ("", "model.safetensors", "Qwen3-0.6B"):
            _, text, rows = self.pair(line(file=file, sha="", **both), line(file="", sha=self.C, **both))
            self.assertEqual((rows[0]["result"], self.asked), ("not compared", []), text)
            self.assertIn("file (an MLX model is a folder: give the commit on the Hub, with all 40 digits)", text)
            self.assertIn("needs to be compared: Model revision (1)", text)
        part = dict(file="m-00001-of-00002.gguf", model="acme/Qwen3-0.6B", runtime="llama.cpp")
        for sha, said in (("", "the file is one part of its model: give the commit on the Hub, with all 40 digits"),
                          (self.B, "same name, but the sha256 of theirs is that of one part or of other files")):
            _, text, rows = self.pair(line(sha=sha, **part), line(sha=self.C, **part))
            self.assertEqual((rows[0]["result"], self.asked), ("not compared", []), text)
            self.assertIn(f"file ({said})", text)
            self.assertNotIn("first condition that differs: file", text)
        sheet = lambda name, sha, commit: self.file(name, f"{SHEET.strip()},Model revision\n{line(sha=sha, **part).strip()},{commit}\n")
        for commit, compared in (("a" * 40, True), ("b" * 40, False)):
            _, text, rows = self.bench(sheet("t.csv", "", commit), "--ours", sheet("o.csv", self.C, "a" * 40))
            self.assertEqual((rows[0]["result"] != "not compared", self.asked), (compared, []), text)

    def test_what_is_not_asked(self):
        self.publish("acme/Qwen3-0.6B", ("2026-02-01", {"m.litertlm": self.A}))
        self.ask("SHA256", self.A)                                   # the sheet says it
        self.ask(ours=line(sha=self.A, device="Pixel 9"))            # no row of ours to compare it with
        self.assertIn("needs to be compared: Repository (1)", self.ask(repo="")[1])
        self.assertIn("needs to be compared: File (1)", self.ask(file="")[1])
        _, text, _ = self.ask("Fan", "", "--offline")
        self.assertEqual(self.asked, [], text)
        self.assertIn("file (the Hub was not asked (--offline); this repository's own list has no file of this name)", text)

    def test_without_a_network(self):
        """Then the lists of this repository answer for the files they know, and only when nobody here has met other bytes under that name."""
        self.hub.side_effect = hub_history.NoAnswer("the Hub cannot be reached")
        self.addCleanup(ca._listed_files.cache_clear)
        models = {"models": [{"files": [{"repo": "acme/Qwen3-0.6B", "file": "m.litertlm", "revision": "1" * 40, "sha256": self.A}]}]}
        bits = {self.B: {"read_from": "acme/Qwen3-0.6B/m.litertlm"}}
        for listed, known, said, result in ((models, {}, "from this repository's own list, the one content it knows", "agree"), (models, bits, "this repository knows 2 files of this name", "not compared"),
                                            ({}, {self.A: bits[self.B]}, "the one content it knows", "agree"), ({}, {}, "own list has no file of this name", "not compared")):
            with mock.patch.object(ca, "MODEL_LIST", self.file("list.json", listed)), mock.patch.object(ca, "FILE_BITS", self.file("bits.json", known)):
                ca._listed_files.cache_clear()
                _, text, rows = self.ask()
            self.assertIn("the Hub cannot be reached; ", text)
            self.assertIn(said, text)
            self.assertEqual(rows[0]["result"], result, text)
        # a revision that is given names one state, and the list answers for no other
        for state, said, result in (("1" * 40, "own list, revision 11111111", "agree"), ("1" * 9, "own list, revision 11111111", "agree"), ("0" * 40, "no file of this name at revision 000000000000", "not compared")):
            with mock.patch.object(ca, "MODEL_LIST", self.file("list.json", models)), mock.patch.object(ca, "FILE_BITS", self.file("bits.json", {self.A: bits[self.B]})):
                ca._listed_files.cache_clear()
                _, text, rows = self.ask("Model revision", state)
            self.assertIn(said, text)
            self.assertEqual(rows[0]["result"], result, text)
        # our own runs met other bytes: the list alone does not settle it
        with mock.patch.object(ca, "MODEL_LIST", self.file("list.json", models)), mock.patch.object(ca, "FILE_BITS", self.file("bits.json", {})):
            ca._listed_files.cache_clear()
            text = self.ask(ours=line(sha=self.C, model="acme/Qwen3-0.6B", file="acme_Qwen3-0.6B_m.litertlm"))[1]
        self.assertIn("this repository knows 2 files of this name", text)


class SaidOnce(FakeHub):
    """What is the same for a whole sheet is said on the command line, and the report repeats it."""
    ONCE = ("--their-run", "first", "--their-context", "2048", "--their-version", "v0.21.0", "--their-runtime", "LiteRT-LM", "--their-accelerator", "gpu", "--their-prompt-tokens", "1024",
            "--their-output-tokens", "256")

    def test_a_tidy_sheet_of_ten_rows(self):
        """Model, repository and file, phone and reply speed: with what is the same for all rows said once, every row stands beside ours."""
        files = {f"m{i}.litertlm": hashlib.sha256(str(i).encode()).hexdigest() for i in range(5)}
        self.publish("acme/Qwen3-0.6B", ("2026-02-01", files))
        phones = ("Pixel 8a", "Pixel 11 Pro")
        sheet = "Model,Repository,File,Phone,Reply speed (tok/s)\n" + "".join(f"Qwen3 0.6B,acme/Qwen3-0.6B,{f},{p},{20 + i}\n" for p in phones for i, f in enumerate(files))
        ours = "".join(line(device=p, accelerator="GPU", file=f, sha=sha, decode=20 + i, threads="") for p in phones for i, (f, sha) in enumerate(files.items()))
        theirs, ours = self.file("t.csv", sheet), self.file("o.csv", SHEET + ours)
        code, text, rows = self.bench(theirs, "--ours", ours, *self.ONCE)
        self.assertEqual((code, Counter(r["result"] for r in rows)), (0, {"agree": 10}), text)
        self.assertIn("You said this for the whole sheet: runtime LiteRT-LM, accelerator gpu, version v0.21.0, run first, context 2048, prompt tokens 1024, output tokens 256.\n", text)
        self.assertNotIn("Nothing to compare", text)
        self.assertEqual(self.asked, ["acme/Qwen3-0.6B"])
        # without them the command asks for all that no row can do without, at once
        code, text, _ = self.bench(theirs, "--ours", ours)
        self.assertEqual(code, 2)
        self.assertIn('has no column for the runtime, the accelerator, the prompt length. Call them "Runtime", "Accelerator", "Prompt tokens", or say what is the same for all rows with '
                      '--their-runtime "…" --their-accelerator "…" --their-prompt-tokens "…".', text)

    def test_the_sheet_wins(self):
        row = line(version="0.20.0") + line(version="", device="Pixel 9")
        code, text, rows = self.pair(row, line() + line(device="Pixel 9"), "--their-version", "0.21.0")
        self.assertEqual({r["device"]: r["result"] for r in rows}, {"Pixel 8a": "not compared", "Pixel 9": "agree"}, text)
        self.assertIn("You said this for the whole sheet: version 0.21.0. The sheet itself says something else, and that counts: version in 1 row.", text)
        self.assertEqual({r["result"] for r in self.pair(row, line() + line(device="Pixel 9"), "--set", "version=0.21.0")[2]}, {"agree"})  # --set wins over the sheet
        code, text, _ = self.pair(row, line(), "--set", "version=0.21.0", "--their-version", "0.21.0")
        self.assertEqual(code, 2)
        self.assertIn("--their-version and --set version= say the same thing; give one of them", text)

    def test_the_runtime_cell_stops_an_option(self):
        """A sheet that compares two releases writes them behind the runtime's name. An option must not make them one."""
        gpu, ours = dict(version="", accelerator="", threads=""), line(accelerator="GPU", threads="")
        option = ("--their-version", "v0.21.0")
        code, text, rows = self.pair(line(runtime="LiteRT-LM v0.20.0 GPU", **gpu), ours, *option)
        self.assertEqual((code, rows), (2, []), text)
        self.assertIn("names version v0.20.0 in 'LiteRT-LM v0.20.0 GPU', and that is not --their-version v0.21.0: the option is not taken for such a row. "
                      "Write the right one in a column of its own", text)
        text = self.pair(line(runtime="LiteRT-LM old GPU", **gpu), ours, *option, "--their-threads", "4")[1]
        self.assertIn("has 'old' in 'LiteRT-LM old GPU', and this program does not know what that changes: --their-version, --their-threads are not taken for such a row. "
                      "Write the version and the threads, each in a column of its own", text)
        sheet = "".join(line(runtime=f"LiteRT-LM {cell}", **gpu) for cell in ("v0.20.0 GPU", "GPU (median of 5)", "v0.21.0 GPU"))
        _, text, rows = self.pair(sheet, ours, *option)
        self.assertEqual({r["result"] for r in rows}, {"agree", "not read"}, text)
        self.assertRegex(text, r"^3 rows of theirs: 1 beside ours, .*, 2 not read\.", "only the rows with another release or an unclear number are left out")
        self.assertEqual(self.pair(line(runtime="LiteRT-LM v0.20.0 GPU", **gpu), ours, "--set", "version=0.21.0")[2][0]["result"], "agree")

    def test_the_runtime_cell_never_makes_a_row_agree(self):
        """Without the option every one of these rows is not compared, however plain its cell is. With it, only a plain cell is."""
        gpu = dict(accelerator="", threads="")
        for field, option, value, mine, stopped, plain in (
                ("version", "--their-version", "v0.21.0", line(version="v0.21.0", accelerator="GPU", threads=""),
                 ("GPU v0.20.0", "GPU 0.20.0", "GPU r0.20", "GPU v.0.20.0", "GPU rev0.20.0", "GPU v020", "GPU 0_20_0", "GPU 20", "GPU (nightly)", "v0.20.0 / v0.21.0 GPU", "GPU before v0.21.0",
                  "GPU < v0.21.0", "GPU >= v0.21.0", "GPU ~0.21.0", "GPU (not v0.21.0)", "GPU v0.21.0 + our patch", "GPU v0.21.0 x2", "GPU v0.21.0-ish", "GPU (December build)", "GPU v0.21.0 (\u65e7)",
                  "beta GPU", "old GPU", "self-built GPU", "GPU with our patch"),
                 ("GPU", "GPU v0.21.0", "0.21.0 GPU", "GPU version 0.21.0", "v0.21.0 GPU (Adreno 840)", "v0.21.0 GPU (Android 16)", "GPU v0.21.0 int4", "GPU (Snapdragon 8 Elite)", "GPU 7",
                  "GPU (Kotlin API)", "GPU v0.21.0 (5 runs)")),
                ("threads", "--their-threads", "4", line(threads=4),
                 ("CPU -t 8", "CPU 8 threads", "CPU T8", "CPU threads.8", "CPU (up to 4 threads)", "CPU 4+4 threads", "CPU 2x4 threads", "CPU >4 threads", "CPU (not 4 threads)",
                  "CPU (all but 4 threads)", "CPU 4-8 threads", "CPU 4 threads per core", "CPU single-threaded", "CPU (all threads)", "CPU octa-core"),
                 ("CPU", "CPU -t 4", "CPU 4 threads", "CPU with 4 threads", "CPU threads=4", "CPU (5 runs)")),
                ("context", "--their-context", "2048", line(context=2048),
                 ("CPU -c 4096", "CPU ctx=4096", "CPU 4k context", "CPU (up to 2048 context)", "CPU (more than 2048 context)"), ("CPU", "CPU ctx=2048", "CPU 2048 context")),
                ("run", "--their-run", "first", line(run="first"),
                 ("CPU (warm)", "CPU (run 2 of 3)", "CPU (2nd run)", "CPU steady state", "CPU (first run discarded)", "CPU (excl. first run)", "CPU w/o first run", "CPU (first run thrown away)",
                  "CPU (first run = warm-up)", "CPU (first 2 runs)", "CPU (mean of first 5 runs)", "CPU (best of first 3)", "CPU (runs 1 to 5)", "CPU (no cold start)", "CPU after run 1",
                  "CPU R2", "CPU run.2", "CPU (cached)", "CPU (5 runs)", "CPU (median of 5 runs)"),
                 ("CPU", "CPU (cold)", "CPU cold start", "CPU first run", "CPU first launch", "CPU run 1", "CPU (run 1 of 3)")),
                ("run", "--their-run", "later", line(run="later"),
                 ("CPU (cold)", "CPU run 1", "CPU (no warm-up)", "CPU (not warm)", "CPU (warm runs excluded)", "CPU (second run discarded)", "CPU before the second run"),
                 ("CPU", "CPU (warm)", "CPU (run 2 of 3)", "CPU second run", "CPU steady state"))):
            for cell in stopped + plain:
                theirs = line(runtime="LiteRT-LM " + cell, **{**(gpu if field == "version" else dict(accelerator="")), field: ""})
                _, text, rows = self.pair(theirs, mine)
                self.assertEqual({r["result"] for r in rows}, {"not compared"}, (cell, text))
                code, text, rows = self.pair(theirs, mine, option, value)
                self.assertEqual({r["result"] for r in rows}, set() if cell in stopped else {"agree"}, (cell, option, text))
                if cell in stopped:
                    self.assertEqual(code, 2, (cell, text))
                    self.assertIn("in a column of its own", text)

    def test_threads_or_context_without_a_number(self):
        """In "Snapdragon 8 threads" the 8 may be the chip's or the threads'. Then no option says how many threads there were."""
        for option, value, field, stopped, plain in (
                ("--their-threads", "4", "threads", ("Snapdragon 8 threads", "Tensor 8 threads", "Android 16 threads", "Python 3.8 threads", "Gen 8 threads", "driver 8 threads", "int8 threads"),
                 ("Snapdragon 8 Gen 3, 4 threads", "Android 16, 4 threads", "int4, 4 threads", "Snapdragon 8 Elite")),
                ("--their-context", "2048", "context", ("Snapdragon 8 context", "Adreno 840 ctx", "driver 4096 context"), ("Tensor G3, ctx 2048", "int4, context 2048", "Android 16"))):
            for cell in stopped + plain:
                code, text, rows = self.pair(line(runtime=f"LiteRT-LM CPU, {cell}".replace(",", ";"), accelerator="", **{field: ""}), line(), option, value)
                self.assertEqual({r["result"] for r in rows}, set() if cell in stopped else {"agree"}, (cell, text))
                if cell in stopped:
                    self.assertIn("in a column of its own", text)

    def runs(self, sheet, *more, header="Run", words=None, column=None):
        """sheet: (cell for the run, "f" or "l" for what is true, more). Ours: 20 tok/s in a first run, 40 in a later one, so a row that is read wrongly differs."""
        ours = self.file("ours.csv", SHEET + line() + line(run="later", decode=40))
        rows = [line(run=cell, decode=dict(f=20, l=40)[true], date=f"2026-12-{i:02}", **dict(*rest)) for i, (cell, true, *rest) in enumerate(sheet, 1)]
        own = self.file("m.json", {**({"words": {"run": words}} if words else {}), **({"columns": {**ca.load_map("sheet")["columns"], "run": column}} if column else {})})
        _, text, rows = self.bench(self.file("theirs.csv", SHEET.replace("Run,", header + ",") + "".join(rows)), "--ours", ours, *more, *(("--map", own) if words or column else ()))
        self.assertNotIn("differ", {r["result"] for r in rows}, (sheet, more, header, text))
        return sorted(r["run"][0] for r in rows if r["result"] == "agree" and "decode" in r["number"].lower()), text

    def test_a_numbered_run_on_another_device_does_not_reverse_a_cold_flag(self):
        sheet = [(0, "l"), (1, "f"), (2, "l", dict(device="Pixel 9"))]
        self.assertEqual(self.runs(sheet, header="Cold or warm")[0], ["f", "s"])

    def test_runs_that_count_from_0(self):
        """0 is the first run of a process, and 1 a later one."""
        zero, one = "Read as: their run 0 is read as the first run of a process, run 1 and up as later runs of", "Read as: their run 1 is read as the first run of a process, run 2 and up as later runs of"
        yes = "Read as: in their column for the run a 1 is read as the first run of a process, and a 0 as a later one"
        other, named, bare = dict(runtime="llama.cpp"), lambda x: dict(runtime=f"LiteRT-LM CPU {x}", accelerator=""), dict(accelerator="")
        both, turned = [(0, "f"), (1, "l")], [(1, "f"), (0, "l")]
        for sheet, more, want, said in (
                (both, {}, "fs", zero), ([(0, "f")], {}, "f", zero), ([(1, "l"), (2, "l"), (0, "f")], {}, "fs", zero), ([(1, "f"), (2, "l")], {}, "fs", one), ([(1, "f")], {}, "f", one),
                ([("0 (cold)", "f"), (1, "l")], {}, "fs", zero),
                # two programs in one sheet: a 1 without a 0 beside it is not clear, a 2 is
                ([(1, "f"), (2, "l"), (0, "f", other), (1, "l", other)], {}, "s", zero), ([(1, "f"), (2, "l"), (0, "f", dict(device="Pixel 9"))], {}, "s", zero),
                *(([(0, "f", more), (1, "l", more), (2, "l"), (1, "f")], {}, "s", zero) for more in (dict(accelerator="GPU"), dict(version="0.20.0"), dict(threads=8), dict(context=4096), dict(sha="b" * 64))),
                ([("1 (cold)", "f"), (0, "l")], {}, "f", None),
                # the name of the column says it
                (both, dict(header="Run (0 = cold; 1 = warm)"), "fs", zero), (both, dict(header="Iteration (0 = first)"), "fs", zero), (both, dict(header="Run [cold = 0]"), "fs", zero),
                (turned, dict(header="Run (0 = warm)"), "fs", yes), ([(1, "l")], dict(header="Cold or warm (warm = 1)"), "s", zero), ([(1, "f"), (2, "l")], dict(header="Run (1 = cold; 2 = warm)"), "fs", one),
                (turned, dict(header="Cold or warm"), "fs", yes), ([(1, "f"), (2, "l")], dict(header="Cold or warm"), "fs", one),
                (both, dict(header="Run (0/1 = cold/warm)"), "", None), (both, dict(header="Run (0-based)"), "", None),
                (turned, dict(header="isCold", column="isCold"), "fs", yes), (turned, dict(header="First run", column="First run"), "fs", yes), (both, dict(header="Trial", column="Trial"), "fs", zero),
                (both, dict(header="Warm", column="Warm"), "", None), ([(1, "l")], dict(header="Warm", column="Warm"), "", None), (both, dict(header="Runs since cold start", column="Runs since cold start"), "", None),
                (both, dict(header="Not first", column="Not first"), "", None), ([("i0", "f"), ("i1", "l")], dict(column={"column": "Run", "pattern": "i(\\d)"}), "fs", zero),
                # and so does a map
                (both, dict(words={"0": "first"}), "fs", zero), (both, dict(words={"1": "warm"}), "fs", zero), (turned, dict(words={"0": "warm"}), "fs", yes), (turned, dict(words={"1": "cold"}), "fs", yes),
                (both, dict(words={"0": "1", "1": "2"}), "fs", one), ([("A", "f"), ("B", "l")], dict(words={"A": "0", "B": "1"}), "fs", zero)):
            found, text = self.runs(sheet, **more)
            self.assertEqual((found, [x for x in (zero, one, yes) if x in text]), (list(want), [said] if said else []), (sheet, more, text))
            if not want:
                self.assertIn("does not make clear whether that is a first or a later one: write first or later there", text)
        for sheet, options, want in (
                (both, ("--where", "Run=1"), "s"), ([(1, "l"), (0, "f", dict(prefill="", ttft="", device="Pixel 8a"))], (), "fs"),  # the 0 stands in a row that is left aside
                ([("", "f")], ("--their-run", "0"), "f"), ([(0, "f"), ("", "l")], ("--their-run", "1"), "fs"), ([(1, "f"), ("", "f")], ("--their-run", "0"), "f"), ([(0, "f"), (1, "f")], ("--set", "run=1"), "f"),
                # behind the runtime's name
                ([("", "f", named("run 0"))], ("--their-run", "first"), "f"), ([("", "f", named("run 0"))], ("--their-run", "later"), ""), ([("", "f", named("run 0")), ("", "l", named("run 1"))], ("--their-run", "later"), "s"),
                ([("", "f", named("run 0")), ("", "l", named("run 1"))], ("--their-run", "first", "--where", "Runtime=*run 1"), ""), ([(0, "f", named("run 0")), (1, "l", named("run 1"))], (), "fs"),
                ([("", "f", named("run 1")), ("", "f", dict(runtime="llama.cpp CPU run 0", **bare))], ("--their-run", "later"), ""), ([("first", "f", named("run 1")), ("first", "f", dict(runtime="llama.cpp CPU run 0", **bare))], (), "f"), ([("", "f", named("run 1")), ("", "l", named("run 2"))], ("--their-run", "first"), "f")):
            self.assertEqual(self.runs(sheet, *options)[0], list(want), (sheet, options))
        self.assertIn(one, self.runs(both[:1], "--set", "run=1")[1])  # the line speaks of the option then, and not of the column

    def test_the_runtime_cell_against_the_columns(self):
        """The cell and the column of one row name two things: one of them is wrong. Words are no matter here, for the column says it."""
        gpu, vulkan = dict(accelerator="GPU", threads=""), dict(runtime="llama.cpp Vulkan", accelerator="", threads="")
        for name, columns, mine, stopped, fine in (
                ("LiteRT-LM", dict(gpu, version="v0.21.0"), dict(gpu, version="v0.21.0"),
                 ("v0.20.0", "0.20.0-rc1", "0.20.0.dev1", "0.20.x", "nightly", "beta", "78ab1ed22", "v0.21.0-rc1", "v0.21.0 patched", "v0.20.0 v0.21.0", "v.0.20.0", "rev0.20.0", "0_20_0", "20"),
                 ("v0.21.0", "0.21", "(median of 5)", "(8 cores)", "(Galaxy S26)", "(2026-12-20)", "Qwen3-0.6B", "1024/256", "(our phone)")),
                ("llama.cpp Vulkan", dict(vulkan, version="b13642"), dict(vulkan, version="b13642"),
                 ("b13368", "13368", "build 13368", "b.13368", "rev13368", "b13642-1", "b13642 patched"), ("b13642", "13642", "build 13642", "1024/256", "(2026-12-20)")),
                ("LiteRT-LM CPU", dict(accelerator="", threads=4), dict(threads=4), ("8 threads", "-t 8", "4 or 8 threads"), ("4 threads", "(up to 4 threads)", "-t 4", "4+4 threads", "(4 big + 4 small)")),
                ("LiteRT-LM CPU", dict(accelerator="", context=2048), dict(context=2048), ("ctx=4096", "-c 4096"), ("ctx=2048", "context 2048")),
                ("LiteRT-LM CPU", dict(accelerator="", run="first"), dict(run="first"), ("(warm)", "run 2", "(first run discarded)", "(excl. first run)", "(first run = warm-up)"),
                 ("(cold)", "run 1", "(no warm-up)")),
                ("LiteRT-LM CPU", dict(accelerator="", run="later"), dict(run="later"), ("(cold)", "run 1", "(no warm-up)", "(not warm)"),
                 ("(warm)", "run 2", "(first run discarded)", "(warm; first run excluded)", "after warm-up"))):
            for cell in stopped + fine:
                code, text, rows = self.pair(line(**{**columns, "runtime": f"{name} {cell}"}), line(**mine))
                self.assertEqual({r["result"] for r in rows}, set() if cell in stopped else {"agree"}, (name, cell, text))
                if cell in stopped:
                    self.assertEqual(code, 2, (cell, text))
                    self.assertIn("the column for it says ", text)

    def test_which_run_the_words_speak_of(self):
        for run, cells in (("first", ("first run", "cold", "cold start", "run 1", "1st launch", "no warm-up", "not warm", "without warm start", "before warm-up", "before the second run", "cold, not warm",
                                      "first run, no warm-up", "first run, not warm", "first run, without MTP", "cold, no thinking", "warm runs excluded", "second run discarded", "excl. later runs", "first included")),
                           ("later", ("warm", "2nd run", "run 2", "steady state", "after warm-up", "warm-up excluded", "not the first run", "after the first run", "after run 1", "first run discarded",
                                      "first run excluded", "first run not counted", "first run was dropped", "first of 5 runs removed", "excl. first run", "excl first", "w/o first run", "minus first run",
                                      "all but first", "skipping the first run", "no cold start", "cold start excluded", "warm, first run discarded", "warm, not the first run", "warm, not cold", "second run, not the first", "not a cold start", "not measured cold", "run 1 dropped", "later run")),
                           (None, ("first run = warm-up", "cold and warm", "runs 1 and 2, first and second run"))):
            for cell in cells:
                self.assertEqual(ca._runs_in(cell), {run} if run else {"first", "later"}, cell)
                for column in ("first", "later"):  # against a column that says it
                    _, text, rows = self.pair(line(runtime=f"LiteRT-LM CPU ({cell.replace(',', ';')})", accelerator="", run=column), line(run=column))
                    self.assertEqual({r["result"] for r in rows}, {"agree"} if run == column else set(), (cell, column, text))

    def test_the_two_names_of_our_own_with_threads(self):
        theirs = line(runtime="litert-lm-cpu-threads8", accelerator="", threads="")
        self.assertEqual(self.pair(theirs, line(threads=8))[2][0]["result"], "agree")
        self.assertEqual(self.pair(theirs, line(), "--their-threads", "4")[2][0]["result"], "not compared")
        self.assertEqual(self.pair(line(runtime="our litert-lm-cpu-threads8", accelerator="", threads=""), line(threads=8))[2][0]["result"], "not compared")

    def test_what_stands_in_the_runtime_cell(self):
        """Each number in it is placed, or named as one that nobody can place."""
        for cell, want in (("LiteRT-LM_v0.20.0 GPU", {"version": ("v0.20.0",)}), ("LiteRT-LM 0.20.0rc1 GPU", {"version": ("0.20.0rc1",)}),
                           ("LiteRT-LM 0.20.0.dev20261130 GPU", {"version": ("0.20.0.dev20261130",)}), ("LiteRT-LM GPU ver.0.20.0", {"version": ("0.20.0",)}),
                           ("LiteRT-LM GPU v0.20.0.", {"version": ("v0.20.0",)}), ("LiteRT-LM GPU (0.20.x)", {"version": ("0.20.x",)}),
                           ("LiteRT-LM OpenCL 0.20.0", {"version": ("0.20.0",)}), ("LiteRT-LM v0.21.0-pregpu GPU", {"version": ("v0.21.0-pregpu",)}),
                           ("LiteRT-LM v0.21.0 / 0.21.0 GPU", {"version": ("0.21.0",)}), ("LiteRT-LM v0.21.0 GPU, driver 512.819.2", {"version": ("v0.21.0",)}),
                           ("ExecuTorch QNN 1.5.1", {"version": ("1.5.1",)}), ("ExecuTorch Vulkan 1.5.1", {"version": ("1.5.1",)}),
                           ("ExecuTorch Android 1.5.1 CPU", {"version": ("1.5.1",)}), ("ONNX Runtime CUDA 1.30.0", {"version": ("1.30.0",)}),
                           ("MLX Metal 3.31.4", {"version": ("3.31.4",)}), ("llama.cpp build 13368 CPU", {"version": ("b13368",)}),
                           ("llama.cpp Vulkan 13368", {"version": ("b13368",)}), ("llama.cpp HTP 13368", {"version": ("b13368",)}),
                           ("llama.cpp b13368-snapdragon OpenCL", {"version": ("b13368-snapdragon",)}), ("llama.cpp (a1b2c3d4) CPU 4t", {"version": ("a1b2c3d4",), "threads": ("4",)}),
                           ("LiteRT-LM CPU -t 8 -c 4096", {"threads": ("8",), "context": ("4096",)}), ("LiteRT-LM CPU, threads: 8", {"threads": ("8",)}),
                           ("LiteRT-LM CPU, 4 threads, run 2 of 3", {"threads": ("4",), "run": ("later",)}), ("LiteRT-LM CPU, warm, first run discarded", {"run": ("later",)}),
                           ("LiteRT-LM CPU, cold and warm", {"run": ("first", "later")})):
            found, _, left, _ = ca._in_the_runtime_cell(cell)
            self.assertEqual((found, left), (want, ()), cell)
        for beside in ("(Adreno 840)", "(Adreno (TM) 830)", "Snapdragon 8 Elite Gen 5", "(Mali-G715)", "Android 16", "iOS 26.1", "macOS 27.0.1", "Ubuntu 24.04", "(OpenCL 3.0)",
                       "(OpenGL ES 3.2)", "Vulkan 1.3", "QNN 2.31", "driver 512.819", "int4", "4-bit", "8da4w", "arm64-v8a", "x86_64", "0"):
            self.assertEqual(ca._in_the_runtime_cell(f"LiteRT-LM GPU {beside}"), ({}, {"version": (), "run": ()}, (), ()), beside)
        for cell, may_be, left, words in (("litert_lm_main GPU", {}, (), ()), ("LiteRT-LM CPU (8 cores)", {}, ("8",), ("cores",)), ("LiteRT-LM GPU 1024/256", {}, ("1024", "256"), ()),
                                          ("LiteRT-LM 7 GPU", {}, ("7",), ()), ("LiteRT-LM GPU, runs 2-5", {}, ("2-5",), ()), ("LiteRT-LM GPU, 5 runs", {"run": ("5 runs",)}, (), ()),
                                          ("ExecuTorch Vulkan 1.4", {"version": ("Vulkan 1.4",)}, (), ())):
            self.assertEqual(ca._in_the_runtime_cell(cell), ({}, {"version": (), "run": (), **may_be}, left, words), cell)
        self.assertEqual(ca._in_the_runtime_cell("Another Engine 2 beta GPU"), ({}, {}, (), ()), "its whole cell is its name, so it never meets a row of ours")

    def test_a_number_nobody_can_place(self):
        """An option would say what it is without a word. The row is left out then, and only then."""
        gpu = dict(version="", accelerator="", threads="")
        for cell, runtime, number_ in (("LiteRT-LM 7 GPU", "LiteRT-LM", "7"), ("ExecuTorch Vulkan 1.4", "ExecuTorch (Vulkan)", "Vulkan 1.4")):
            mine = line(runtime=runtime, accelerator="GPU", threads="")
            code, text, rows = self.pair(line(runtime=cell, **gpu), mine, "--their-version", "0.21.0")
            self.assertEqual((code, rows), (2, []), text)
            self.assertIn(f"has {number_!r} in {cell!r}, and this program does not know what that changes: --their-version is not taken for such a row. Write the version in a column of its own", text)
            self.assertIn("Not known: version", self.pair(line(runtime=cell, **gpu), mine)[1])
            self.assertEqual(self.pair(line(runtime=cell, **gpu), mine, "--set", "version=0.21.0")[2][0]["result"], "agree")

    def test_no_warm_up_is_no_later_run(self):
        """In a column for the run too. And no words are a first or a later run here that were none before."""
        for run in ("no warm-up", "not warm", "without warm start", "first run = warm-up", "first run discarded", "excl. first run", "w/o first run", "first run removed"):
            for mine in ("first", "later"):
                self.assertEqual(self.pair(line(run=run), line(run=mine))[0], 2, (run, mine))

    def test_each_option_is_named_where_it_helps(self):
        alone = line(version="", run="", context="")
        for theirs, said in ((alone, "What to type next: --their-version … --their-run … --their-context … could bring 1 row beside ours."),
                             (alone + line(device="Pixel 9", run="") + line(device="Pixel 11 Pro"), "What to type next: --their-version … --their-run … --their-context … could bring 2 more rows beside ours."),
                             # the file is open too: then the options alone are not enough
                             (line(version="", run="", sha="", file=""), "What is the same for every row can be said once: --their-version, --their-run.")):
            text = self.pair(theirs, line() + line(device="Pixel 9") + line(device="Pixel 11 Pro"))[1]
            self.assertIn(said, text)
        self.assertNotIn("What to type next", text)
        self.assertNotIn("What to type next", self.pair(line(version="0.20", run=""), line())[1])   # another version stays another version
        # what the line promises comes
        self.assertEqual(self.pair(alone, line(), "--their-version", "0.21.0", "--their-run", "first", "--their-context", "2048")[2][0]["result"], "agree")


class AnotherShape(Case):
    """Sheets as other people write them. Each is either read, or the report says what to write instead."""
    HEAD = "Phone,Network,Engine,Backend,{}\n"
    ROW = "Pixel 8a,Qwen3 0.6B,LiteRT-LM,CPU,{}\n"

    def ask(self, text, *more, name="t.csv", ours=None):
        return self.bench(self.file(name, text), "--ours", self.file("o.csv", SHEET + (ours or line())), *more)

    def sheet(self, columns, cells, *more, **kw):
        return self.ask(self.HEAD.replace("Network", "Model").format(columns) + self.ROW.format(cells), *more, *GIVEN, **kw)

    def test_speeds_under_other_names(self):
        for columns in ("Decode (tokens / s),Prefill (tokens/second)", "Output tokens/sec,Input tokens/sec", "Output (tok/s),Prompt (tok/s)", "Generated tokens/s,PP t/s"):
            code, text, rows = self.sheet(columns + ",Prompt,Output", "20,100,1024,256")
            self.assertEqual((code, [(r["number"], r["theirs"], r["result"]) for r in rows]), (0, [("decode", "20.0", "agree"), ("prompt speed", "100.0", "agree")]), text)
        for column in ("tokens/sec", "TPS", "tok / s"):
            _, text, rows = self.sheet(f"{column},Prefill (tok/s),Prompt", "20,100,1024")
            self.assertIn(f"The column {column!r} looks like a speed and is not read: call it Decode (tok/s).", text)
            self.assertEqual([r["number"] for r in rows], ["prompt speed"])
            self.assertIn("looks like a speed and is not read: call it Decode (tok/s) or Prefill (tok/s)", self.sheet(f"{column},Prompt", "20,1024")[1])
        self.assertNotIn("looks like a speed", self.sheet("Decode (tok/s),Decode p90 (tok/s),Prefill (tok/s),Prompt", "20,19,100,1024")[1])
        m = self.file("m.json", {"columns": {"device": "Phone", "model": "Model", "runtime": "Engine", "accelerator": "Backend", "prompt_tokens": "Prompt", "decode": "TPS"}})
        self.assertIn("The column 'Prefill (tok/s)' looks like a speed and is not read: add it to the map as \"prefill\".", self.sheet("TPS,Prefill (tok/s),Prompt", "20,100,1024", "--map", m)[1])

    def test_a_cell_with_its_unit(self):
        for decode, ttft in (("20 tok/s", "1.0 s"), ("20.0 tokens/sec", "1.0 sec"), ("20 T/s", "1")):
            code, text, rows = self.sheet("Decode (tok/s),TTFT (s),Prompt", f"{decode},{ttft},1024")
            self.assertEqual((code, [(r["number"], r["theirs"]) for r in rows]), (0, [("decode", "20.0"), ("first token", "1000.0")]), text)
        self.assertEqual(self.sheet("Decode (tok/s),Prompt", '"20,5 tok/s",1024')[2][0]["theirs"], "20.5")
        # the unit that a map gives is the column's, whatever its name says
        for unit, cell, want in (("ms/tok", "50 ms/tok", "20.0"), ("ms/tok", "20 tok/s", None), ("tok/s", "20 tok/s", "20.0"), ("tok/s", "50 ms/tok", None)):
            _, text, rows = self.sheet("Decode,Prefill (tok/s),Prompt", f"{cell},100,1024", "--map", self.file("m.json", {"columns": {
                "device": "Phone", "model": "Model", "runtime": "Engine", "accelerator": "Backend", "prompt_tokens": "Prompt", "decode": {"column": "Decode", "unit": unit}, "prefill": "Prefill (tok/s)"}}))
            self.assertEqual([r["theirs"] for r in rows if r["number"] == "decode"], [want] if want else [], text)
            self.assertEqual(f"theirs says {cell!r}; write one number there" in text, not want, text)
        # another unit than the column's, a guess, a range or a spread is no number that can be compared
        for cell in ("1000 ms", "~1", "1-2", "1 2", "1.0 ± 0.1", ">1", "1 (first)"):
            _, text, rows = self.sheet("Decode (tok/s),TTFT (s),Prompt", f"20,{cell},1024")
            self.assertIn(f"first token: theirs says {cell!r}; write one number there and nothing else", text)
            self.assertEqual([r["number"] for r in rows], ["decode"])
        self.assertRegex(self.sheet("Decode (tok/s),TTFT (s),Prompt", "20,OOM,1024")[1], r"first token: theirs says 'OOM'\n")

    def test_a_sheet_that_is_no_list_of_measurements(self):
        ready = "Device,Model,Runtime,Accelerator,Decode (tok/s),Prompt tokens\nPixel 8a,Qwen3 0.6B,LiteRT-LM,CPU,20,1024\n"
        for text, said in ((self.HEAD.format("Decode") + self.ROW.format(20), 'no column for the model, the prompt length. Call them "Model", "Prompt tokens", or say what is the same for all rows with --set model="…" --their-prompt-tokens "…". Each measurement needs a row of its own'),
                           ("Model,CPU speed\nQwen3 0.6B,20\n", 'Call them "Device", "Runtime", "Accelerator", "Prompt tokens"'), (",Pixel 8a,Pixel 9\nQwen3 0.6B,20,30\n", "Each measurement needs a row of its own under these names. Its columns: , Pixel 8a, Pixel 9\n"),
                           ("| Device | Model |\n|---|---|\n| Pixel 8a | Qwen3 0.6B |\n", "It is a Markdown table: put it into a spreadsheet and save that as CSV"),
                           ("Week 51,made up,,,,\n" + ready, 'seem to stand in line 2: delete the lines above it, or write "skip_lines": 1 in a map'),
                           ("Pixel 8a runs Qwen3 0.6B at 20 tok/s\n", "holds one line of text. It needs a line with the names of the columns"),
                           (ready.replace("Prompt tokens", "Decode (tok/s)"), "two columns are called 'Decode (tok/s)'; give each a name of its own"),
                           (ready.replace("Decode (tok/s)", "CPU speed"), "The names are Decode (tok/s), Prefill (tok/s), TTFT (ms), Peak RSS (MB). Each measurement needs a row of its own"),
                           (ready.replace("Decode (tok/s)", "TPS"), "The column 'TPS' looks like a speed and is not read"),
                           (ready.replace("Decode (tok/s)", "TTFT (parsec)"), "the unit of 'TTFT (parsec)' is 'parsec', which is not known here: write one of ms, s"),
                           (ready.replace(",CPU,", ",,"), "fill in 'Accelerator', or --their-accelerator gpu")):
            code, out, _ = self.ask(text)
            self.assertEqual(code, 2, out)
            self.assertIn(said, out)
        # titles with one filled cell are passed over, and the lines keep their numbers
        code, out, _ = self.ask("Results,,,,,\nmade up,,,,,\n,,,,,\n" + ready + ",,,GPU,30,1024\n", *GIVEN)
        self.assertEqual(code, 0, out)
        self.assertIn("theirs: line 5", out)
        self.assertIn("line 6 has nothing under 'Device': fill it in on every line", out)

    def test_the_map_that_the_message_shows(self):
        wide = "Device,Model,Runtime,Prompt tokens,CPU speed,GPU speed\nPixel 8a,Qwen3 0.6B,LiteRT-LM,1024,20,40\n"
        shown = re.search(r"such as (\{.*\})", self.ask(wide)[1])[1]
        code, text, rows = self.ask(wide, "--map", self.file("m.json", shown), *GIVEN, ours=line() + line(accelerator="GPU", decode=40))
        self.assertEqual((code, [(r["runtime"], r["theirs"], r["result"]) for r in rows]), (0, [("litert-lm cpu", "20.0", "agree"), ("litert-lm gpu", "40.0", "agree")]), text)

    def test_what_a_row_still_needs(self):
        text = self.ask("Device,Model,Runtime,Accelerator,Decode (tok/s),Prompt tokens,Threads\nPixel 8a,Qwen3 0.6B,LiteRT-LM,CPU,20,1024,big cores\n")[1]
        want = "Version (1), File (1), Threads (1), Run (1), Output tokens (1), Context size (1), Clock limit (1)"
        self.assertIn(f"Their sheet leaves out what a row needs to be compared: {want}. docs/check-against.md says how to write each. What is the same for every row can be said once: --their-version, "
                      "--their-run, --their-context, --their-threads, --their-clock, --their-output-tokens.", text)
        self.assertIn("threads ('big cores' is no number, theirs)", text)
        for name in want.replace(" (1)", "").split(", "):  # each name is one that a sheet is read by
            self.assertIn(ca.split_header(name)[0], [n for names in ca.load_map("sheet")["columns"].values() for n in names if isinstance(n, str)])
        self.assertNotIn("leaves out what a row needs", self.pair(line() + line(version="0.20"), line())[1])
        # what ours does not say either would not help
        self.assertIn("Their sheet leaves out what a row needs to be compared: Run (1). docs", self.pair(line(clock="", run=""), line(clock=""))[1])

    def test_which_lengths_and_names_we_have(self):
        head = "Device,Model,Runtime,Accelerator,Decode (tok/s),Prompt\n{},{},LiteRT-LM,CPU,20,{}\n"
        self.assertIn("theirs gives no prompt length ('1K' is no number of tokens). Ours has 1,024 in, 256 out. Write ",
                      self.ask(head.format("Pixel 8a", "Qwen3 0.6B", "1K"))[1])
        self.assertIn("ours has no Llama 3.2 1B on this device. It has: Qwen3-0.6B\n", self.ask(head.format("Pixel 8a", "Llama 3.2 1B", 1024), ours=line(model="acme/Qwen3-0.6B/int8"))[1])
        self.assertIn("ours has no M4 Max. It has: Mac16,9 (Mac Studio, M4 Max), Pixel 8a, SM-S942Q (Galaxy S26)\n",
                      self.ask(head.format("M4 Max", "Qwen3 0.6B", 1024), ours="".join(line(device=d) for d in ('"Mac16,9"', "SM-S942Q", "Pixel 8a (DDP akita-35)")))[1])

    def test_a_version_with_a_word_before_it(self):
        for a, b, family in (("build 13368", "b13368", "llama.cpp"), ("Build: b13368", "b13368", "llama.cpp"), ("version 0.21", "v0.21.0", "litert-lm"), ("release v0.21.0", "0.21.0", "litert-lm")):
            self.assertTrue(ca._same_version(a, b, family), (a, b))
        self.assertFalse(ca._same_version("build 13369", "b13368", "llama.cpp"))


class OwnRunsApart(Case):
    """How far two sets of our own runs have been apart on the machine (devices/sittings-differ.json), beside a difference that is smaller."""
    SAID = "on our SM-S942Q two sets of runs under the same conditions have differed by up to 12 % (at least 36 pairs counted); this difference is smaller"

    def note(self, theirs, ours=100, metric="decode_tps", table=None, one=None, other=None, **change):
        """The notes of a number of theirs beside one of ours, each out of a set of runs of its own."""
        row = dict(next(r for r in sitting(NEW) if r["runtime"] == "litert-lm-gpu" and r["decode_tps"] and r["cold_run"] == "True" and r["task"] == "long-context-1024-gen256"),
                   **{"decode_tps": 50, "prefill_tps": 500, "ttft_ms": "", "run_flags": "", **change})
        sides = [self.table(f"{name}.csv", [{**row, metric: v, "campaign": name, "source": f"results/raw/{name}/a.json", "timestamp": f"2026-12-{day}T00:00:00Z", **more}])
                 for name, v, day, more in (("t", theirs, 20, one or {}), ("o", ours, 22, other or {}))]
        key = ("SM-S942Q", "GPU", "long-context-1024-gen256", "first")
        with mock.patch.object(render_leaderboard, "_sittings_differ", lambda: {key: {"decode_tps": 12, "prefill_tps": 9, "pairs": 36}} if table is None else table):
            _, text, rows = self.bench(sides[0], "--ours", sides[1])
        self.assertTrue(rows, text)
        name = {"decode_tps": "decode", "prefill_tps": "prompt speed"}[metric]
        return next(r["note"] for r in rows if r["number"] in (name, {"prompt speed": "prefill"}.get(name)))

    def test_only_a_difference_that_is_smaller(self):
        for theirs, decode, prefill in ((93, True, True), (90, True, False), (108.9, True, True), (109.1, True, False), (111.9, True, False), (112.1, False, False),
                                        (89.2, False, False), (80, False, False), (130, False, False), (96, False, False), (104.9, False, False), (100, False, False)):
            self.assertEqual(self.SAID in self.note(theirs), decode, theirs)
            self.assertEqual(self.SAID.replace("12 %", "9 %") in self.note(theirs, metric="prefill_tps"), prefill, theirs)
        self.assertIn(self.SAID, self.note(90, other=dict(engine_version="v9.9.9")))   # two builds side by side
        for apart, pairs in ((15, 5), (12, 5)):
            table = {("SM-S942Q", "GPU", "long-context-1024-gen256", "first"): {"decode_tps": apart, "pairs": pairs}}
            self.assertIn(f"up to {apart} % (at least {pairs} pairs counted)", self.note(90, table=table))

    def test_nothing_where_nobody_counted_it(self):
        for change in (dict(table={}), dict(device="Pixel 99"), dict(runtime="litert-lm-cpu"), dict(task="short-chat"), dict(cold_run="False"),
                       dict(table={("SM-S942Q", "GPU", "long-context-1024-gen256", "first"): {"prefill_tps": 12, "pairs": 36}}),
                       dict(table={("SM-S942Q", "GPU", "long-context-1024-gen256", "first"): {"decode_tps": 15.1, "pairs": 36}}),   # too far apart to say anything
                       dict(table={("SM-S942Q", "GPU", "long-context-1024-gen256", "first"): {"decode_tps": 12, "pairs": 4}})):   # too few pairs
            self.assertNotIn("have differed by up to", self.note(90, **change), change)
        self.assertNotIn("have differed by up to", self.note(90, one=dict(device="SM-S942B")))     # not known to be the same chip
        self.assertNotIn("have differed by up to", self.note(90, one=dict(device="Galaxy S26")))
        self.assertNotIn("have differed by up to", self.note(90, cold_run=""))   # not known whether a first or a later run
        self.assertNotIn("have differed by up to", self.note(90, one=dict(model_file="b-int8.litertlm", model_sha256="b" * 64)))   # another file: a difference with a reason
        self.assertNotIn("have differed by up to", self.note(90, one=dict(campaign="o", engine_version="v9.9.9", timestamp="2026-12-22T01:00:00Z")))   # one set of runs

    def test_a_sheet_of_ones_own_on_our_side(self):
        """Its columns may be called as ours are, and its rows still get the numbers of the processor they ran on."""
        cells = {"device": "Mac16,9", "model": "Qwen3 0.6B", "accelerator": "gpu", "task": "long-context-1024-gen256", "version": "0.21.0", "run": "second", "file": "a.litertlm"}
        key = ("Mac16,9", "GPU", "long-context-1024-gen256", "counted")
        table = {key: {"decode_tps": 9, "pairs": 36}, (key[0], "CPU", *key[2:]): {"decode_tps": 14, "pairs": 87}}
        for column in ("runtime", "Runtime", "engine"):
            for theirs, said in ((93, True), (89, False)):
                sides = [self.table(f"{name}.csv", [{**cells, column: "litert-lm", "decode (tok/s)": v, "date": day}]) for name, v, day in (("t", theirs, "2026-12-20"), ("o", 100, "2026-12-22"))]
                with mock.patch.object(render_leaderboard, "_sittings_differ", lambda: table):
                    text = self.bench(sides[0], "--ours", sides[1])[1]
                self.assertEqual("on our Mac16,9 two sets of runs under the same conditions have differed by up to 9 % (at least 36 pairs counted)" in text, said, text)
                self.assertNotIn("14 %", text)

    def test_the_table_itself(self):
        rows = render_leaderboard._sittings_differ()
        (device, where, task, state), row = next((k, r) for k, r in rows.items() if "decode_tps" in r)
        self.assertEqual(render_leaderboard.sets_apart(device, where, task, state == "first", "decode_tps"), (row["decode_tps"], row["pairs"]))
        self.assertIsNone(render_leaderboard.sets_apart(device, where, task, state == "first", "no such number"))
        self.assertIsNone(render_leaderboard.sets_apart("no such machine", where, task, True, "decode_tps"))


class OneTable(Case):
    """Both sides out of one table: a run is not set beside itself, and two builds or two settings are."""

    def rows(self):
        one = next(r for r in sitting(NEW) if r["runtime"] == "litert-lm-gpu" and r["decode_tps"] and r["cold_run"] == "True")
        return [dict(one, engine_version=v, decode_tps=d, source=f"results/raw/x/{v}.json", campaign="x") for v, d in (("own-first-0123abc4", 30), ("own-second-567def89", 25))]

    def test_two_builds_of_one_sitting(self):
        both = self.table("both.csv", self.rows())
        one, two = "engine_version=own-first-0123abc4", "engine_version=own-second-567def89"
        for more in (("--where", one, "--ours-where", two), ("--where", one)):
            code, text, rows = self.bench(both, "--ours", both, *more)
            found = [r for r in rows if r["number"] == "decode"]
            self.assertEqual([(r["result"], r["theirs"], r["ours"]) for r in found], [("not compared", "30.0", "25.0")], (more, text))
            self.assertIn("version: own-first-0123abc4 theirs, own-second-567def89 ours", text)
            self.assertNotIn("the same measurement", text)
        code, text, _ = self.bench(both, "--ours", both, "--where", one, "--ours-where", one)
        self.assertEqual(code, 3)
        self.assertIn("ours holds only the same measurement", text)

    def test_a_sheet_without_records(self):
        sheet = self.file("s.csv", SHEET + line() + line(version="0.20.0", decode=30) + line(threads=8, decode=40))
        for where, want in (("version=0.20.0", "version"), ("threads=8", "threads")):
            column, value = where.split("=")
            _, text, rows = self.bench(sheet, "--ours", sheet, "--where", f"{column.title()}={value}", "--ours-where", "Version=0.21.0", "--ours-where", "Threads=4")
            self.assertEqual([r["first_difference"].split(":")[0] for r in rows if r["number"] == "decode"], [want], text)
        _, text, _ = self.bench(sheet, "--ours", sheet, "--where", "Threads=8", "--ours-where", "Threads=8")
        self.assertIn("ours holds only the same measurement", text)


class Launches(Case):
    """Which launches a number is taken over: ours are all that count, unless theirs says that it leaves out the first."""

    def runs(self):
        return [r for r in sitting(NEW) if r["runtime"] == "litert-lm-gpu" and r["decode_tps"] and r["cold_run"] == "True"][:1]

    def beside(self, speeds, *more, **change):
        rows = [dict(r, **change) for r in self.runs()]
        ours = self.table("o.csv", [dict(rows[0], decode_tps=v, prefill_tps=100, ttft_ms="", timestamp=f"2026-12-23T00:0{i}:00Z", source=f"results/raw/x/{i}.json",
                                         campaign="x") for i, v in enumerate(speeds)])
        given = self.file("t.csv", "Task," + SHEET + rows[0]["task"] + "," + line(device=rows[0]["device"], model=rows[0]["model_id"], accelerator="GPU", prompt="",
                                                                                   output="", ttft="", run="second" if change.get("cold_run") == "False" else "first"))
        return self.bench(given, "--ours", ours, *more)

    def test_without_the_first_launch(self):
        _, text, rows = self.beside((10, 19, 21))
        found = next(r for r in rows if r["number"] == "decode")
        self.assertEqual(found["ours"], "19.0", text)
        self.assertIn("ours is the median of 3 launches; without the first it is 20.0", found["note"])
        for words in ("without the first", "median of 2 without the first launch", "first launch left out", "skips the first"):
            _, text, rows = self.beside((10, 19, 21), "--set", f"launches={words}")
            found = next(r for r in rows if r["number"] == "decode")
            self.assertEqual((found["ours"], found["ours_runs"]), ("20.0", "2"), (words, text))
            self.assertIn("without the first launch, as theirs", text)
            self.assertNotIn("median of 3 launches", text)
        for words in ("3", "5 Launches"):   # how many they made says nothing about the first
            _, text, _ = self.beside((10, 19, 21), "--set", f"launches={words}")
            self.assertIn("ours is the median of 3 launches; without the first it is 20.0", text)
        for words in ("all", "all 3 launches", "median of 3"):
            _, text, rows = self.beside((10, 19, 21), "--set", f"launches={words}")
            self.assertEqual(next(r for r in rows if r["number"] == "decode")["ours"], "19.0", text)
            self.assertNotIn("without the first", text)
        # two sets of this bench are counted in one way
        same = [self.table(f"{n}.csv", [dict(r, source=f"results/raw/{n}/{i}.json", campaign=n, decode_tps=v, timestamp=f"2026-12-2{d}T00:0{i}:00Z")
                                        for i, (r, v) in enumerate(zip(self.runs() * 3, (10, 19, 21)))]) for d, n in ((1, "x"), (2, "y"))]
        self.assertNotIn("without the first", self.bench(same[0], "--ours", same[1])[1])

    def test_when_there_is_no_such_number(self):
        for speeds, words, said in (((19,), "without the first", "ours holds no launch after the first"), ((10, 19, 21), "best of 3", "and that is not known here")):
            code, text, rows = self.beside(speeds, "--set", f"launches={words}")
            self.assertEqual((code, {r["result"] for r in rows}), (3, {"no number in common"}), text)
            self.assertIn(said, text)
        # the later runs of our iPhone and Mac records do not say which launch they belong to; those of an Android launch have its time
        _, text, _ = self.beside((10, 19, 21), "--set", "launches=without the first", cold_run="False", platform="ios")
        self.assertIn("theirs leaves out the first launch, and ours does not say which of its runs that is", text)
        self.assertNotIn("holds no launch", text)
        _, text, _ = self.beside((10, 19, 21), "--set", "launches=without the first", cold_run="False")
        self.assertIn("without the first launch, as theirs", text)

    def test_the_first_launch_after_an_install_was_the_first(self):
        """It counts nowhere, so the next one is not left out as well."""
        rows = self.runs()
        ours = self.table("o.csv", [dict(rows[0], decode_tps=v, timestamp=f"2026-12-23T00:0{i}:00Z", source=f"results/raw/x/{i}.json", campaign="x",
                                         first_ever="" if i else "True") for i, v in enumerate((5, 10, 19, 21))])
        s = ca.load_set(ours, None, "ours")
        ca.collect_all(s)
        found = {row.run: row for row in s.rows}
        self.assertEqual(found["first"].rest[0][("decode", None)], [10, 19, 21], found)


class FirstTokenClocks(Case):
    """LiteRT-LM prints a time to the first token that it computes. The measured one stands beside it, and the two are never compared."""
    RUN = "results/raw/2026-12-23-dashboard-v1-s26-a-android"

    def setUp(self):
        super().setUp()
        for name in glob.glob(os.path.join(ROOT, self.RUN, "app-path-android", "litert-lm-gpu_litert-community_Qwen3-0.6B_short-chat*")):
            os.makedirs(os.path.join(self.dir, "run", "app-path-android"), exist_ok=True)
            shutil.copy(name, os.path.join(self.dir, "run", "app-path-android"))
        self.run_folder = os.path.join(self.dir, "run")
        self.rows = [{**{k: v for k, v in r.items() if k}, "source": "run/" + r["source"]} for r in ca._raw_records(self.run_folder)]
        # the same runs as those of another night: one measurement is not compared with itself
        self.again = [dict(r, timestamp=r["timestamp"].replace("12-22", "12-21")) for r in self.rows]
        self.now = self.table("now.csv", self.again)

    def before(self, name, rows):
        """A table written before the measured time was read."""
        since = {"ttft_how", "ttft_least_ms", "ttft_most_ms", "ttft_engine_ms"}
        return self.table(name, [{k: v for k, v in dict(r, ttft_ms=r["ttft_engine_ms"]).items() if k not in since} for r in rows])

    def first_token(self, theirs, ours, *more):
        code, text, rows = self.bench(theirs, "--ours", ours, *more)
        return code, next(((float(r["theirs"]), float(r["ours"]), r["result"], r["note"]) for r in rows if r["number"] == "first token"), None), text

    def test_the_records_and_the_table_made_from_them_agree(self):
        measured = statistics.median(float(r["ttft_ms"]) for r in self.rows)
        self.assertGreater(measured, 3 * statistics.median(float(r["ttft_engine_ms"]) for r in self.rows))
        for theirs, ours in ((self.run_folder, self.now), (self.now, self.run_folder), (self.table("one.csv", self.rows), self.now)):
            code, found, text = self.first_token(theirs, ours)
            self.assertEqual((code, found[2]), (0, "agree"), text)
            self.assertAlmostEqual(found[0], measured, 2)
            self.assertAlmostEqual(found[1], measured, 2)
            self.assertNotIn("prints", found[3])

    def test_a_table_from_before_is_compared_by_the_printed_number(self):
        printed = statistics.median(float(r["ttft_engine_ms"]) for r in self.rows)
        old, again = self.before("old.csv", self.rows), self.before("again.csv", self.again)
        for theirs, ours, lacks in ((old, self.now, "theirs"), (self.now, old, "ours"), (again, self.run_folder, "theirs")):
            code, found, text = self.first_token(theirs, ours)
            self.assertEqual((code, *found[:3]), (0, printed, printed, "agree"), text)
            self.assertIn(f"both are the engine's own number (LiteRT-LM prints a time that it computes); {lacks} has no measured one", found[3])
        self.assertEqual(self.first_token(old, again)[1], (printed, printed, "agree", ""))
        # a real difference is still one
        code, found, text = self.first_token(old, self.table("far.csv", [dict(r, ttft_engine_ms=2 * float(r["ttft_engine_ms"])) for r in self.again]))
        self.assertEqual((code, found[2]), (1, "differ"), text)

    def test_a_number_is_measured_when_every_run_of_it_is(self):
        rows = [dict(self.rows[0], ttft_how="estimate", ttft_ms=self.rows[0]["ttft_engine_ms"]), *self.rows[1:]]
        code, found, text = self.first_token(self.table("partly.csv", rows), self.now)
        self.assertEqual((code, found[2]), (0, "agree"), text)
        self.assertIn("theirs has no measured one", found[3])

    def test_a_table_from_before_the_question_counted(self):
        """ONNX Runtime's own clock starts when its generator is made: an older table holds that number, ours the whole time beside it."""
        def rows(of, **extra):
            return [dict(r, runtime="onnxruntime-genai-cpu", ttft_ms="322.8", ttft_engine_ms="86.2", ttft_how="timed", ttft_before_ms="236.6", **extra) for r in of]
        now, old = self.table("ort.csv", rows(self.again)), self.before("ort_old.csv", [{k: v for k, v in r.items() if k != "ttft_before_ms"} for r in rows(self.rows)])
        for theirs, ours, want in ((old, now, (86.2, 86.2, "agree")), (now, old, (86.2, 86.2, "agree")), (self.table("one.csv", rows(self.rows)), now, (322.8, 322.8, "agree"))):
            code, found, text = self.first_token(theirs, ours)
            self.assertEqual((code, *found[:3]), (0, *want), text)
            self.assertEqual("ONNX Runtime's own clock starts when its generator is made" in found[3], want[0] < 100, found[3])

    def test_a_sheet_has_to_say_which_number_it_holds(self):
        measured, printed = (statistics.median(float(r[k]) for r in self.rows) for k in ("ttft_ms", "ttft_engine_ms"))
        r = self.rows[0]
        same = line(device=r["device"], model=r["model_id"], accelerator="GPU", version=r["engine_version"], prompt=r["prompt_tokens"], output=r["gen_tokens"],
                    file=r["model_file"], sha=r["model_sha256"], bits="", context=ca.FILE_DEFAULT, decode=statistics.median(float(x["decode_tps"]) for x in self.rows),
                    prefill="", ttft="{}", threads="default")
        for name, value, want in (("TTFT printed (ms)", printed, (0, "agree")), ("TTFT measured (ms)", measured, (0, "agree")), ("TTFT measured (ms)", printed, (1, "differ")),
                                  ("TTFT (ms)", printed, (0, None)), ("TTFT (ms)", measured, (0, None))):
            sheet = self.file("t.csv", SHEET.replace("TTFT (ms)", name) + same.format(value))
            code, found, text = self.first_token(sheet, self.now)
            self.assertEqual((code, found and found[2]), want, (name, value, text))
            self.assertEqual("without a word on its clock theirs" in text, want[1] is None, text)
        # another runtime has one time, and a clock read it
        ours = self.table("other.csv", [dict(x, runtime="mlx-swift", ttft_engine_ms="", ttft_how="timed") for x in self.again])
        for name in ("TTFT (ms)", "TTFT printed (ms)", "TTFT measured (ms)"):
            sheet = self.file("t.csv", SHEET.replace("TTFT (ms)", name) + same.format(measured).replace("LiteRT-LM", "MLX"))
            _, found, text = self.first_token(sheet, ours)
            self.assertEqual(found[:2], (measured, measured), text)
        # and so has LiteRT-LM's text task on a Mac, by our own clock: the engine's number stands beside none of ours
        mac = self.table("mac.csv", [dict(x, runtime="litert-lm-gpu", platform="mac", ttft_engine_ms="", ttft_how="timed") for x in self.again])
        for name, want in (("TTFT (ms)", True), ("TTFT measured (ms)", True), ("TTFT printed (ms)", False)):
            _, found, text = self.first_token(self.file("t.csv", SHEET.replace("TTFT (ms)", name) + same.format(measured)), mac)
            self.assertEqual((bool(found), "not by the same clock" in text, "name the column" in text), (want, not want, False), text)


class OurRecords(Case):
    """A condition that our own record leaves out, and when something else says it."""
    def record(self):
        self.need_records(NATIVE)
        folder = os.path.join(ROOT, NATIVE, "app-path-android")
        name = next(n for n in sorted(os.listdir(folder)) if n.startswith("litert-lm-cpu_litert-community_Qwen3.5") and n.endswith(".json"))
        with open(os.path.join(folder, name), encoding="utf-8") as fh:
            return json.load(fh)

    def test_threads_of_a_litert_row_without_a_command(self):
        r = self.record()
        self.assertNotIn("engineCommand", r["conditions"])
        head = ("Device,Model,Runtime,Version,Accelerator,Task,Prompt tokens,Output tokens,Run,Threads,File,SHA256,Context size,Clock limit,"
                "Settings,Decode (tok/s),Prefill (tok/s)\n")
        for threads, settings, want, unknown in (("default", "", 0, ""), (4, "", 3, "threads (not clear: 4 theirs, engine default ours)"),
                                                 ("", "", 3, "threads (not in theirs)"), ("default", "taskset f0", 3, "settings (taskset f0 theirs, not in ours)")):
            row = (r["device"]["modelIdentifier"], r["model"]["id"], "LiteRT-LM", r["engineVersion"], "CPU", r["task"], 1024, 256, "second", threads,
                   r["model"]["file"], r["model"]["sha256"], r["conditions"]["contextTokens"], 0, settings, r["metrics"]["decodeTokensPerSecond"],
                   r["metrics"]["promptTokensPerSecond"])
            code, text, rows = self.bench(self.file("t.csv", head + ",".join(map(str, row)) + "\n"), "--ours", os.path.join(ROOT, NATIVE),
                                          "--include-cpu-capped")
            self.assertEqual((code, rows[0]["all_differences"]), (want, ""), text)
            self.assertIn(unknown, rows[0]["not_known"], text)
            self.assertIn("threads: the engine's default, the runner sets none (the record holds no command)", text)

    def test_onnx_threads_set_in_the_model_folder(self):
        self.file("r.json", {"runtime": "onnxruntime-genai-cpu", "model": {"id": "org/model"},
                            "conditions": {"threads": "engine default", "intraOpThreads": 6, "threadsChosenBy": "model"}})
        row = SimpleNamespace(repository=None, record=("r.json", None), side=SimpleNamespace(roots=[self.dir]), family="onnxruntime-genai",
                              accel="cpu", threads=None, revision=None, file_sha256="ab", context=2048, counted=None, settings=None, notes=[])
        ca.from_record(row)
        self.assertEqual(row.threads, 6)

    def test_only_what_is_known_of_the_runner(self):
        """The Android runner gives LiteRT-LM no thread count; of another program nobody has said so. A mask is a setting."""
        for harness, mask, want in (("android/bench/run_cell.py", "none", ("engine default", None)),
                                    ("android/bench/run_cell.py", "taskset f0", ("engine default", "taskset f0")),
                                    ("some/other/runner.py", "none", (None, None))):
            r = self.record()
            r["provenance"]["harness"], r["conditions"]["cpuAffinity"] = harness, mask
            self.file("r.json", r)
            row = SimpleNamespace(repository=None, record=("r.json", None), side=SimpleNamespace(roots=[self.dir]), family="litert-lm", accel="cpu", threads=None,
                                  revision=None, file_sha256="ab", context=2048, chip=None, depth=None, counted=None, settings=None, notes=[])
            ca.from_record(row)
            self.assertEqual((row.threads, row.settings), want)
            self.assertEqual(len(row.notes), 1 if want[0] else 0)


class SmallClone(Case):
    """The README's small clone: a sparse checkout without results/raw."""
    RUN = "results/raw/2026-12-23-none-android/app-path-android/a.json"

    def test_the_command_gets_the_folder_and_no_other(self):
        def git(*args, cwd=None):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout
        full, small = os.path.join(self.dir, "full"), os.path.join(self.dir, "small")
        for name in ("a", "b", "c"):
            self.file(f"full/results/raw/{name}/app-path-android/x.json", "{}")
        self.file("full/results/summary/device-runs.csv", "source\n")
        git("init", "-q", cwd=full)
        git("add", ".", cwd=full)
        git("commit", "-q", "-m", "x", cwd=full)
        git("clone", "-q", "--sparse", full, small)
        git("sparse-checkout", "set", "--no-cone", "/*", "!/results/raw/", cwd=small)
        self.assertEqual(len(left_out_records(small)), 3)
        said = get_records(["results/raw/a/app-path-android/x.json", "results/raw/b"])
        subprocess.run(re.search("`(.*)`", said).group(1), shell=True, cwd=small, check=True)
        self.assertEqual(left_out_records(small), {"results/raw/c/app-path-android/x.json"})
        self.assertIn("git sparse-checkout disable", get_records([f"results/raw/{i}/x.json" for i in range(4)]))
        self.assertIn("git sparse-checkout disable", get_records(["results/raw"]))

    def test_the_clone_without_results(self):
        """docs/cloud-week.md: the summary is missing too. The printed command brings it, and the comparison comes."""
        def git(*args, cwd=None):
            return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout
        row = next(r for r in sitting(NEW) if r["runtime"] == "litert-lm-gpu" and r["decode_tps"] and r["cold_run"] == "True")
        full, small = os.path.join(self.dir, "full"), os.path.join(self.dir, "small")
        self.table("full/results/summary/device-runs.csv", [row])
        self.file("full/README.md", "x")
        theirs = self.table("t.csv", [dict(row, source="results/raw/mine/a.json", campaign="mine", timestamp="2026-12-21T00:00:00Z")])
        git("init", "-q", cwd=full)
        git("add", ".", cwd=full)
        git("commit", "-q", "-m", "x", cwd=full)
        git("clone", "-q", "--sparse", full, small)
        git("sparse-checkout", "set", "--no-cone", "/*", "!/results/", cwd=small)
        with mock.patch.object(ca, "ROOT", small), mock.patch.object(ca, "OURS", os.path.join(small, "results", "summary", "device-runs.csv")):
            code, text, _ = self.bench(theirs)
            self.assertEqual((code, text.strip()), (2, "could not compare: this clone leaves out results/summary/device-runs.csv: "
                                                       "run `git sparse-checkout add '/results/summary/'` first"))
            subprocess.run(text.split("`")[1], shell=True, cwd=small, check=True)
            code, text, rows = self.bench(theirs)
        self.assertIn("decode", {r["number"] for r in rows}, text)
        self.assertNotIn("could not compare", text)

    def test_a_row_without_its_record(self):
        row = dict(next(r for r in sitting(NEW) if r["runtime"] == "litert-lm-gpu" and r["decode_tps"] and r["cold_run"] == "True"),
                   source=self.RUN, campaign="2026-12-23-none-android")
        ours = self.table("results/summary/device-runs.csv", [row])
        theirs = self.table("t.csv", [dict(row, source="results/raw/mine/a.json", campaign="mine", timestamp="2026-12-21T00:00:00Z")])
        for left, want in (({self.RUN}, True), (set(), False)):
            with mock.patch.object(ca, "left_out_records", lambda root: left):
                for more in ((), ("--table",)):
                    _, text, _ = self.bench(theirs, "--ours", ours, *more)
                    line = "This clone leaves out the record of one row below."
                    self.assertEqual(line in text, want, text)
                    self.assertEqual("`git sparse-checkout add '/results/raw/2026-12-23-none-android/'`" in text, want, text)

    def test_a_folder_that_is_not_there(self):
        with mock.patch("bench_common.left_out_records", lambda root, *under: {self.RUN}):
            code, text, _ = self.bench(os.path.join(ROOT, "results/raw/2026-12-23-none-android"))
            self.assertEqual((code, "`git sparse-checkout add '/results/raw/2026-12-23-none-android/'` first" in text), (2, True), text)
            code, text, _ = self.bench(os.path.join(ROOT, os.path.dirname(self.RUN)), "--ours", os.path.join(ROOT, "results/raw/2026-12-22-gone-android"))
            self.assertEqual((code, text.count("2026-12-22-gone")), (2, 0), text)   # a name that is in no record is no left out folder
            code, text, _ = self.bench(os.path.join(ROOT, "results/raw/2026-12-24-none-android"))
            self.assertEqual((code, "sparse" in text), (2, False), text)
        with mock.patch("bench_common.left_out_records", lambda root, *under: {self.RUN, self.RUN.replace("12-23", "12-20")}):
            code, text, _ = self.bench(*(x for day in ("23", "20") for x in ([] if day == "23" else ["--ours"]) + [
                os.path.join(ROOT, f"results/raw/2026-12-{day}-none-android")]))
            self.assertIn("`git sparse-checkout add '/results/raw/2026-12-20-none-android/' '/results/raw/2026-12-23-none-android/'` first", text)


class Output(Case):
    def test_html(self):
        out = os.path.join(self.dir, "o.html")
        self.bench(self.file("t.csv", SHEET + line(version="<b>1</b> é") + line(device="Pixel 9")), "--ours",
                   self.file("o.csv", SHEET + line(decode=30)), "--html", out)
        with open(out, encoding="ascii") as fh:
            page = fh.read()
        self.assertEqual((page.count("<table>"), page.count("</table>"), page.count("<section"), page.count("<script")), (1, 1, 1, 0))
        self.assertNotIn("<b>1</b>", page)
        self.assertNotRegex(page, r"https?://|<html|<body")
        self.assertEqual(len(re.findall(r'<tr class="(\w+)">', page)), 4)   # three numbers and the row without a partner
        for row in re.findall(r"<tr class.*?</tr>", page, re.S):
            self.assertEqual(sum(int(n or 1) for n in re.findall(r'<td(?:[^>]*colspan="(\d+)")?', row)), 12, row)

    def test_an_error_is_never_a_disagreement(self):
        self.assertEqual(self.bench(os.path.join(self.dir, "none.csv"))[0], 2)
        self.assertEqual(self.bench(self.file("e.csv", ""))[0], 2)
        self.assertEqual(self.bench(self.file("h.csv", SHEET))[0], 2)
        self.assertEqual(self.bench(self.file("x.xlsx", "PK\x03\x04"))[0], 2)
        self.assertEqual(self.bench(self.file("t.csv", SHEET + line()), "--map", "nosuch")[0], 2)
        keep, ca.check = ca.check, None
        self.addCleanup(setattr, ca, "check", keep)
        self.assertEqual(self.bench(self.file("t.csv", SHEET + line()), "--ours", self.file("o.csv", SHEET + line()))[0], 2)

    def test_through_the_command(self):
        t, o = self.file("t.csv", SHEET + line()), self.file("o.csv", SHEET + line(decode=30))
        done = subprocess.run([sys.executable, os.path.join(ROOT, "bench"), "check-against", t, "--ours", o], capture_output=True, text=True)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn("Compared 1 of their 1 row, 3 numbers: 1 differs", done.stdout)


if __name__ == "__main__":
    unittest.main()

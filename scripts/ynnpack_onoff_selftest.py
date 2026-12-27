#!/usr/bin/env python3
"""Exercise the comparison with made-up sessions and stored records."""
import csv
import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ynnpack_onoff as tool
import ynnpack_round as starter

ON, OFF, GPU = "litert-lm-cpu-ynnpack", "litert-lm-cpu-xnnpack", "litert-lm-gpu"
TASK = "native-benchmark-1024x256"


def speed(arm, launch=1, **change):
    return dict({"device": "Phone", "model_id": "repo/model", "model_file": "model.litertlm",
                 "engine_version": "v1.2.3", "campaign": "results/raw/sitting", "runtime": arm,
                 "engine_artifact": "program", "model_sha256": "a" * 64, "model_bytes": 1234,
                 "timestamp": "2026-12-24T12:00:00Z", "task": TASK, "context_tokens": "2048",
                 "launch_index": launch, "round_number": (launch - 1) % 2 + 1, "launch_pass": "2", "counted_pass": "2",
                 "cold_run": "False", "prefill_tps": "240", "decode_tps": "60",
                 "cpu_cap_pass_start_drop_pct": "5", "rest_seconds": 120,
                 "start_limit_c": 28.5, "start_temperature_c": 27}, **change)


def answer(arm, **change):
    return dict(speed(arm), **{"task": "long-context-1024-gen256", "text_check": "PASS", **change})


def sitting():
    return [speed(ON), speed(ON, 2), speed(OFF, 3, prefill_tps="100", decode_tps="30"),
            speed(OFF, 4, prefill_tps="140", decode_tps="50"), answer(ON), answer(OFF)]


class TableTests(unittest.TestCase):
    def row(self, rows):
        (_, result, _), = tool.compare(rows)
        return result

    def test_identity(self):
        for field in ("device", "model_file", "model_id", "campaign"):
            separate = list(tool.compare(dict(r, **{field: "different"}) if r["runtime"] == OFF else r for r in sitting()))
            self.assertEqual(len(separate), 2)
            self.assertTrue(all(r["why_no_ratio"] and "ratio_prefill" not in r for _, r, _ in separate))

    def test_cpu_arms_and_their_builds_must_match(self):
        for arm, word in ((ON, "on"), (OFF, "off")):
            self.assertIn(f"missing CPU {word}", self.row(r for r in sitting() if r["runtime"] != arm)["why_no_ratio"])
        for field, value, reason in (("engine_artifact", "other", "program, task or context"),
                                     ("task", "native-benchmark-512x256", "program, task or context"),
                                     ("context_tokens", "4096", "program, task or context"),
                                     ("model_sha256", "b" * 64, "model file hashes"),
                                     ("engine_version", "v2.0.0", "engine versions")):
            rows = sitting()
            rows[2][field] = value
            row = self.row(rows)
            self.assertIn(reason, row["why_no_ratio"])
            self.assertNotIn("ratio_prefill", row)

    def test_gpu_build_and_cell(self):
        gpu = speed(GPU, 5, engine_artifact="gpu-build", prefill_tps="360", rest_seconds=0)
        self.assertEqual(self.row(sitting() + [gpu])["gpu_prefill_median"], "360.00")
        self.assertNotIn("gpu_prefill_median", self.row(sitting() + [dict(gpu, context_tokens="4096")]))
        row = self.row(sitting() + [gpu, dict(gpu, launch_index=6, engine_artifact="other")])
        self.assertIn("GPU programs differ", row["why_no_ratio"])
        self.assertNotIn("gpu_prefill_median", row)
        line = f"android litert-lm repo/model {TASK} backend=gpu file=model.litertlm context-tokens="
        for context, reason in (("2048", "build absent"), ("4096", "")):
            self.assertEqual(tool.side_reason({"not_run": [{"row": line + context, "said": "build absent"}]}, row, "gpu"), reason)
        self.assertEqual(tool.side_reason({}, row, "gpu"), "")

    def test_cache_builders_do_not_count(self):
        rows = sitting() + [speed(arm, 8, first_ever="True", prefill_tps="600", decode_tps="200") for arm in (ON, OFF, GPU)]
        row = self.row(rows)
        self.assertEqual([row[k] for k in ("on_launches", "off_launches", "gpu_launches", "ratio_prefill", "ratio_decode")],
                         [2, 2, 0, "2.00", "1.50"])
        self.assertIn("gpu: cache-building launch left out", row["why_no_ratio"])
        rows[0]["first_ever"] = "True"
        row = self.row(rows)
        self.assertIn("on: fewer than two launches", row["why_no_ratio"])
        self.assertIn("on: cache-building launch left out", row["why_no_ratio"])
        self.assertNotIn("ratio_prefill", row)
        row = self.row(dict(r, first_ever="True") for r in rows)
        self.assertIn("no counted speed launches", row["why_no_ratio"])
        self.assertTrue(all(f"{side}: cache-building launch left out" in row["why_no_ratio"] for side in tool.SIDES))
        self.assertFalse(any(f"{side}_launches" in row for side in tool.SIDES))

    def test_only_warm_counted_launches_with_rates(self):
        base = sitting()
        for change in ({"launch_pass": "1"}, {"launch_pass": "3", "counted_pass": "3"}, {"cold_run": "True"},
                       {"run_flags": "warm-start"}, {"run_flags": "engine-exit-139"}, {"start_temperature_c": None},
                       *({"prefill_tps": rate} for rate in ("", "no", "inf", "NaN", "0", "-1"))):
            self.assertEqual(self.row(base + [speed(ON, 8, **change)])["on_launches"], 2)
        legacy = speed(ON, 8, launch_pass="", counted_pass="", source="file__warm_time.json")
        self.assertEqual(self.row(base + [legacy])["on_launches"], 3)
        self.assertEqual(self.row(base + [dict(legacy, source="cold.json")])["on_launches"], 2)

    def test_launch_identity_and_medians(self):
        rows = sitting()
        rows[0].update(launch_index="", source="runs.jsonl", source_record="a")
        rows[1] = dict(rows[0], source_record="b")
        row = self.row(rows + [rows[0]])
        self.assertEqual(row["on_launches"], 2)
        self.assertEqual([row[f"off_prefill_{stat}"] for stat in ("median", "min", "max")], ["120.00", "100.00", "140.00"])
        for r, decode in zip(rows, ("11.00", "11.01", "11.28", "11.29")):
            r["decode_tps"] = decode
        row = self.row(rows)
        self.assertEqual((row["on_decode_median"], row["off_decode_median"], row["ratio_decode"]), ("11.01", "11.29", "0.98"))

    def test_block_retry_keeps_numbers_but_withholds_the_ratio(self):
        rows = sitting()
        for row in rows[:2]:
            row.pop("round_number")
        row = self.row(rows)
        self.assertIn("one side was measured again on its own", row["why_no_ratio"])
        self.assertTrue(all(f"ratio_{metric}" not in row for metric in tool.METRICS))
        self.assertEqual((row["on_prefill_median"], row["off_prefill_median"]), ("240.00", "120.00"))

    def test_a_side_that_only_crashes_says_so(self):
        def ended(arm, code, launch=7):
            return speed(arm, launch, run_flags=f"engine-exit-{code}", prefill_tps="", decode_tps="")

        for code, word in ((132, "crashes"), (134, "crashes"), (139, "crashes"), (1, None), (124, None), (137, None), (143, None)):
            row = self.row(sitting() + [ended(GPU, code), ended(GPU, code, 8)])
            self.assertEqual((row.get("gpu_word"), row["gpu_launches"], row["ratio_prefill"]), (word, 0, "2.00"))
        row = self.row(sitting() + [ended(GPU, 139), speed(GPU, 8)])
        self.assertEqual((row.get("gpu_word"), row["gpu_launches"]), (None, 1))      # one launch that ended well is no crash word
        row = self.row(sitting() + [ended(GPU, 139), ended(GPU, 143, 8)])
        self.assertIsNone(row.get("gpu_word"))                                       # one of the two was ended from outside
        row = self.row(sitting()[2:] + [ended(ON, 139), speed(ON, 8, run_flags="warm-start")])
        self.assertFalse(row.get("on_word") == "crashes")                            # one ended well and only started too warm
        row = self.row(sitting()[2:] + [ended(ON, 139), ended(ON, 139, 8), answer(ON, run_flags="engine-exit-139")])
        self.assertEqual((row["on_word"], row["why_no_ratio"], row["off_decode_median"]), ("crashes", "on: crashes", "40.00"))
        self.assertNotIn("ratio_prefill", row)
        self.assertIsNone(self.row(sitting() + [ended(GPU, 139)]).get("gpu_word"))      # one launch is not enough, as for a number
        row = self.row([ended(arm, 139, i) for i, arm in enumerate((ON, OFF, GPU) * 2, 1)])
        self.assertEqual({row.get(f"{side}_word") for side in tool.SIDES}, {"crashes"})
        row = self.row([ended(GPU, 139), ended(GPU, 139, 8), speed(ON), speed(OFF),
                        answer(ON, run_flags="reply-loop"), answer(OFF, text_check="FAIL:reply-empty")])
        self.assertEqual([row.get(f"{side}_word") for side in tool.SIDES], ["answer repeats itself", "answer check failed", "crashes"])

    def test_holds_ratio_for_clock_rest_and_start_limit(self):
        for change, reason in (
                ({"cpu_cap_pass_start_drop_pct": "5.01"}, "second-pass clock below 95%"),
                ({"cpu_cap_pass_start_drop_pct": None}, "second-pass clock missing"),
                ({"rest_seconds": 0}, "pass rests differ"), ({"rest_seconds": None}, "pass rest missing"),
                ({"start_limit_c": 35}, "start-temperature limits differ"),
                ({"start_limit_c": None, "rest_seconds": None}, "start-temperature limit missing")):
            rows = sitting()
            rows[2].update(change)
            row = self.row(rows)
            self.assertIn(reason, row["why_no_ratio"])
            self.assertNotIn("ratio_prefill", row)
            if change.get("cpu_cap_pass_start_drop_pct") == "5.01":
                self.assertEqual(row["off_start_clock_pct"], "94.9")
        self.assertIn("pass rest missing", row["why_no_ratio"])

    def test_answer_belongs_to_the_cpu_arm_and_cell(self):
        for change, word in (({"context_tokens": "4096"}, "answer not on record"),
                             ({"text_check": "FAIL:reply-empty"}, "answer check failed"),
                             ({"run_flags": "reply-loop"}, "answer repeats itself"),
                             ({"run_flags": "engine-exit-139"}, "answer not on record")):
            row = self.row(sitting()[:-1] + [answer(OFF, **change)])
            self.assertEqual(row["off_word"], word)
            self.assertNotIn("off_decode_median", row)
            self.assertEqual(row["on_decode_median"], "60.00")
        row = self.row(sitting() + [answer(ON, run_flags="engine-exit-139")])      # a good reply is there too
        self.assertEqual((row["on_word"], "ratio_prefill" in row), ("answer not on record", False))
        self.assertIn("ratio_prefill", self.row(sitting() + [answer(ON, run_flags="engine-exit-143")]))
        row = self.row(sitting() + [answer(ON, engine_artifact="other")])
        self.assertIn("on: answer program differs", row["why_no_ratio"])

    def test_raw_readings_and_old_temperature(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp, "record.json")
            source.with_name("answer.txt").write_text("The answer is on:on:on:on.")
            raw = {"model": {"file": "model.litertlm", "bytes": 1234},
                   "task": "long-context-1024-gen256", "provenance": {"decodedText": "answer.txt"},
                   "conditions": {"startTemperature": 28.4, "restBeforeSecondPassSeconds": 120,
                                  "cpuMaxFreqPassMHz": {"policy4": {"start": 2850, "hw": 3000}}}}
            row = tool.measurements(speed(ON), source, raw, {})
            fields = ("start_limit_c", "start_temperature_c", "rest_seconds", "cpu_cap_pass_start_drop_pct", "model_bytes")
            self.assertEqual(tuple(row[k] for k in fields), (None, 28.4, 120, 5, 1234))
            self.assertEqual(tool.answer_word([row]), "answer repeats itself")
            raw.update(conditions={"startTemperature": {"startC": [], "gateC": "28.5"},
                                   "cpuMaxFreqPassMHz": {"policy4": {"hw": [], "start": 3000}},
                                   "restBeforeSecondPassSeconds": True, "textCheck": {"flags": [[]]}},
                       engineArtifact=[], model={"sha256": {}}, provenance={"rawLog": 1}, outputSample=True)
            row = tool.measurements(speed(ON), source, raw, {})
            self.assertTrue(all(row[k] is None for k in (*fields, "reply")))
            self.assertEqual((row["engine_artifact"], row["model_sha256"]), ("", ""))

    def test_repeats_and_ordinary_replies(self):
        for text in ("on:on:on:on", "start and then go|go|go|go", "aaaaaaa", "nananananana", "继续继续继续继续",
                     "1. The phone can run this model. 1. The phone can run", "1. 1. 1. 1."):
            self.assertTrue(tool.repeats(text), text)
        for text in ("The answer is on.", "I was very, very tired.", "- red\n- red\n- red",
                     "| Name | Choice |\n| A | yes |\n| B | yes |", "Name, Amount\nA, 10\nB, 10",
                     "1. Buy milk. 2. Buy eggs.", "I sing the same refrain\nIn snow and rain\nI sing the same refrain"):
            self.assertFalse(tool.repeats(text), text)


class ReportTests(unittest.TestCase):
    def test_only_the_rounds_admitted_comparisons_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cells = "ynnpack-onoff-v1-s26-example-android.cells"
            (root / "matrices").mkdir()
            (root / "matrices" / cells).write_text(
                f"android litert-lm repo/model {TASK} backend=cpu regime=warm ynnpack=1 file=model.litertlm\n")
            meta = dict(purpose=tool.PURPOSE, phone="s26", list=cells, version="v0.21.0")
            for name, purpose, admitted in (("named-anchor-android", tool.PURPOSE, True),
                                             ("refused-anchor-android", tool.PURPOSE, False),
                                             ("ordinary-android", None, True),
                                             ("another-compare-android", "compare", True)):
                camp = root / "results/raw" / name
                camp.mkdir(parents=True)
                info = dict(admitted=admitted, phase="anchor", device_key="s26", cells=cells)
                if purpose:
                    (camp / "compare.json").write_text(json.dumps(dict(meta, purpose=purpose)))
                (camp / "SESSION.json").write_text(json.dumps(info))
            rows = list(tool.reports(root, []))
            self.assertEqual(len(rows), 1)
            self.assertIn("only anchor results", rows[0]["why_no_ratio"])

    def test_completion_needs_two_counted_launches_or_a_crash_word(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pin = "v0.21.0"
            cells = "ynnpack-onoff-v1-s26-one-android.cells"
            (root / "matrices").mkdir()
            matrix = root / "matrices" / cells
            matrix.write_text(f"android litert-lm repo/model {TASK} backend=cpu file=model.litertlm ynnpack=1\n")
            folder = root / "results/raw/named-android"
            raw = folder / "app-path-android"
            raw.mkdir(parents=True)
            meta = dict(purpose=tool.PURPOSE, phone="s26", list=cells, version=pin)
            (folder / "compare.json").write_text(json.dumps(meta))
            session = dict(admitted=True, phase="payload", device_key="s26", verdict="COMPLETED", runner_exit=0,
                           failures=[f"{OFF} repo/model {TASK} file=model.litertlm rc=137"])      # the runner's own code: no crash word from it
            def write_session():
                (folder / "SESSION.json").write_text(json.dumps(session))
            def write_run(arm, build, task=TASK, launch=1, ended=0, built=False):
                rec = dict(id=f"{arm}-{task}-{launch}", runtime=arm, task=task, engineVersion=build, engineArtifact="tool/" + build,
                           model=dict(id="repo/model", file="model.litertlm", sha256="test-only"),
                           device=dict(modelIdentifier="Synthetic"),
                           metrics=dict(promptTokensPerSecond=4, decodeTokensPerSecond=2, coldRun=False, firstEver=built),
                           conditions=dict(exitCode=ended, contextTokens=2048, nativeBenchmark=dict(measuredIteration=2), roundPlace={"round": launch},
                                           textCheck=dict(status="PASS")))
                (raw / f"{arm}_{task}__warm_run{launch}.json").write_text(json.dumps(rec))
            write_session()
            write_run(ON, pin)
            write_run(ON, pin, "long-context-1024-gen256")
            write_run(GPU, "v0.22.0")
            self.assertEqual(tool.measured(root, root, "s26", pin), set())
            write_run(GPU, pin)
            write_run(GPU, pin, launch=2)
            self.assertEqual(tool.measured(root, root, "s26", pin), set())
            write_run(ON, pin, launch=2)
            self.assertEqual(tool.measured(root, root, "s26", pin), set())
            write_run(OFF, pin, ended=139)
            self.assertEqual(tool.measured(root, root, "s26", pin), set())
            write_run(OFF, pin, launch=2, ended=139)
            self.assertEqual(tool.measured(root, root, "s26", pin), {cells})
            write_run(GPU, pin, built=True)      # the launch that built the engine's cache does not count, so the lists have a third
            self.assertEqual(tool.measured(root, root, "s26", pin), set())
            write_run(GPU, pin, launch=3)
            self.assertEqual(tool.measured(root, root, "s26", pin), {cells})
            (raw / f"{GPU}_{TASK}__warm_run3.json").unlink()
            write_run(GPU, pin)
            (raw / f"{GPU}_{TASK}__warm_run2.json").unlink()
            self.assertEqual(tool.measured(root, root, "s26", pin), set())
            write_run(GPU, pin, launch=2)
            row, = tool.reports(root, [])
            self.assertEqual((row["on_prefill_median"], row["off_word"], row["gpu_prefill_median"]),
                             ("4.00", "crashes", "4.00"))
            write_run(OFF, pin, launch=2, ended=143)
            self.assertEqual(tool.measured(root, root, "s26", pin), set())
            write_run(OFF, pin, launch=2, ended=139)
            session["verdict"] = "TIMEOUT"
            write_session()
            self.assertEqual(tool.measured(root, root, "s26", pin), set())

    def test_explicit_checkout_reads_its_own_phones_lists_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            here, other = Path(tmp, "here"), Path(tmp, "other")
            (here / "matrices").mkdir(parents=True)
            names = {key: f"matrices/ynnpack-onoff-v1-{key}-a-android.cells" for key in ("s26", "orchid")}
            for name in names.values():
                (here / name).write_text("android litert-lm example/model short-chat backend=cpu file=example.litertlm\n")
            for root, name, key, cells in (
                (here, "run-here", "s26", names["s26"]),
                (here, "left-out-here", "orchid", names["orchid"]),
                (other, "run-there", "orchid", names["orchid"]),
                (other, "wrong-phone", "s26", names["orchid"]),
            ):
                folder = root / "results/raw" / name
                folder.mkdir(parents=True)
                meta = dict(purpose=tool.PURPOSE, phone=key, list=Path(cells).name, version="v0.21.0")
                (folder / "compare.json").write_text(json.dumps(meta))
                (folder / "SESSION.json").write_text(json.dumps(
                    {"phase": "payload", "admitted": True, "device_key": key, "cells": cells}))
            for args, expected in (([], {"run-here"}),
                                   (["--other-checkout", str(other)], {"run-here", "run-there"})):
                with patch.object(tool, "ROOT", here), patch.object(tool.published_devices, "pattern", return_value=re.compile("orchid")), \
                        redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(tool.main(args), 0)
                self.assertEqual({Path(row["campaign"]).name for row in csv.DictReader(io.StringIO(out.getvalue()))}, expected)

    def test_speed_rounds_keep_each_files_three_arms_together(self):
        bench = tool.ROOT / "android/bench"
        with patch.object(sys, "path", [str(bench), *sys.path]):
            from run_campaign import payload_schedule
        for path in sorted((tool.ROOT / "matrices").glob("ynnpack-onoff-v1-*-android.cells")):
            rows = []
            for line in tool.list_copy.rows_of(path):
                _, _, _, task, opts = tool.parse_line(line)
                if task == TASK:
                    rows.append({"opts": opts})
            for round_number, sides in ((1, ("1", "0", "gpu")), (2, ("gpu", "0", "1")), (3, ("gpu",))):
                arms = [(cell["opts"]["file"], cell["opts"].get("ynnpack", "gpu"))
                        for rnd, _, _, cell in payload_schedule(rows) if rnd == round_number]
                self.assertEqual(len(arms), len({cell["opts"]["file"] for cell in rows}) * len(sides), path.name)
                for i in range(0, len(arms), len(sides)):
                    self.assertEqual(len({file for file, _ in arms[i:i + len(sides)]}), 1, path.name)
                    self.assertEqual(tuple(side for _, side in arms[i:i + len(sides)]), sides, path.name)


class StarterTests(unittest.TestCase):
    def test_repins_copy_and_asks_the_job_once_with_its_own_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "ynnpack-onoff-v1-pixel11pro-a-android.cells"
            original = f"android litert-lm example/m {TASK} engine-build=v0.21.0-pregpu\n"
            path.write_text(original)
            args = SimpleNamespace(phone="pixel11pro", release_by="11:00", no_post=True, dry_run=True)
            with patch.object(starter, "ROOT", root), patch.object(starter.subprocess, "run") as child, redirect_stdout(io.StringIO()) as out:
                child.return_value = SimpleNamespace(returncode=3, stdout="already held\n")
                self.assertEqual(starter.start(args, path, "v0.22.0", root), 3)
            self.assertEqual(out.getvalue(), "a already held BUSY\n")
            command, kwargs = child.call_args
            command = command[0]
            self.assertEqual(command[:3], [sys.executable, str(root / "scripts/dashboard_job.py"), "pixel11pro"])
            copied = Path(command[command.index("--cells") + 1])
            self.assertEqual((copied.name, copied.read_text(), path.read_text()),
                             (path.name, original.replace("v0.21.0", "v0.22.0"), original))
            self.assertTrue({"--once", "--no-post", "--dry-run"} <= set(command))
            self.assertEqual((kwargs["env"]["BENCH_COOL_START_C"], kwargs["env"]["BENCH_COOL_REGIME"]), ("33.0", "warm"))
            self.assertEqual((kwargs["env"]["BENCH_WARM_REST"], kwargs["env"]["GATE_RETRY"]), ("120", "0"))
            self.assertEqual(tool.read_object(Path(command[command.index("--comparison") + 1]))["version"], "v0.22.0")

    def test_payload_attempts_count_and_a_list_starts_once_per_round(self):
        class Morning(datetime):
            @classmethod
            def now(cls):
                return cls(2099, 1, 4, 8)

        with tempfile.TemporaryDirectory() as tmp:
            root, other = Path(tmp) / "here", Path(tmp) / "other"
            (root / "matrices").mkdir(parents=True)
            (root / "android").mkdir()
            (root / "ops/dashboard-v1").mkdir(parents=True)
            pin = "v0.21.0"
            (root / "android/engine-pins.json").write_text(json.dumps(
                {"android_pins": {"litert-lm": pin}, "litert-lm": {pin: {}, pin + "-pregpu": {}}}))
            (root / "ops/dashboard-v1/schedule.json").write_text(json.dumps(
                {"devices": {"s26": {"identifier": "Synthetic"}}}))
            def save(tag, n, phase):
                name = f"ynnpack-onoff-v1-s26-{tag}-android.cells"
                folder = other / "results/raw" / f"{tag}-{n}{'-anchor' if phase == 'anchor' else ''}-android"
                folder.mkdir(parents=True)
                (folder / "compare.json").write_text(json.dumps(
                    dict(purpose=tool.PURPOSE, phone="s26", list=name, version=pin)))
                (folder / "SESSION.json").write_text(json.dumps(dict(phase=phase, admitted=phase == "payload")))

            for tag, count, runs in (("fast", 1, 2), ("slow", 0, 3), ("middle", 0, 2), ("finished", 0, 1),
                                     ("failed", 2, 1), ("refused", 2, 1)):
                name = f"ynnpack-onoff-v1-s26-{tag}-android.cells"
                (root / "matrices" / name).write_text(
                    f"android litert-lm example/m {TASK} backend=cpu file=x.litertlm ynnpack=1 runs={runs}\n")
                for n in range(count):
                    save(tag, n, "anchor" if tag == "refused" else "payload")

            def start_list(args, path, pin, log):
                tag = tool.LIST.fullmatch(path.name)["tag"]
                if tag == "refused":
                    save(tag, len(tool.attempts(other, "s26", pin)[path.name]), "payload")
                return 3 if tag == "fast" else 5

            with patch.object(starter, "ROOT", root), patch.object(starter, "datetime", Morning), \
                    patch.object(starter.other_repository, "route", return_value=SimpleNamespace(
                        keys={"s26"}, lost=False, path=other)), \
                    patch.object(tool, "measured", return_value={"ynnpack-onoff-v1-s26-finished-android.cells"}) as measured, \
                    patch.object(starter, "start", side_effect=start_list) as start, redirect_stdout(io.StringIO()) as out:
                self.assertEqual(starter.main(["s26", "--release-by", "10:30"]), 3)
                self.assertEqual([tool.LIST.fullmatch(call.args[1].name)["tag"] for call in start.call_args_list],
                                 ["refused", "middle", "slow", "fast"])
                self.assertEqual({call.args[0].release_by for call in start.call_args_list}, {"10:15"})
                start.reset_mock()
                for release in ("08:15", "08:16"):
                    self.assertEqual((starter.main(["s26", "--release-by", release]), start.call_count), (3, 0))
                for code in (143, -9):      # a list that was ended by a signal ends the round
                    start.reset_mock()
                    start.side_effect = lambda *_, code=code: code
                    self.assertEqual((starter.main(["s26", "--release-by", "10:30"]), start.call_count), (code, 1))
            self.assertTrue(all(call.args[0] == other for call in measured.call_args_list))
            self.assertIn("failed v0.21.0: left after two incomplete sittings", out.getvalue())


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""./bench page and ./bench digest on made-up results folders. No device, no network, no browser.

    python3 scripts/history_page/test_history_page.py [-v]
"""
import contextlib
import csv
import datetime
import glob
import html
import importlib.machinery
import importlib.util
import io
import itertools
import json
import os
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

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
import digest  # noqa: E402
import history  # noqa: E402
import news  # noqa: E402
import page as page_module  # noqa: E402
import records  # noqa: E402
import regression_watch  # noqa: E402
import render_leaderboard as judge  # noqa: E402
import standings  # noqa: E402
from reasons import reason_text  # noqa: E402
from build_summary import DEVICE_FIELDS  # noqa: E402

judge.fastest_forms.TABLE = "none"      # the records here are made up, and the repository's own table says nothing of them
HEAD, LONG = "native-benchmark-1024x256", "long-context-1024-gen256"
PHONE = {"modelIdentifier": "SM-S942U1", "systemName": "Android", "systemVersion": "16", "ddp": {"deviceId": "m1q-36"}}
# two files whose bits models/file-bits.json knows, 4 in every group, and one whose bits neither it nor its name tells
FILES = {"litert-lm": ("litert-community/Qwen3-0.6B", "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "int4"),
         "llama.cpp": ("ggml-org/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_0.gguf", "Q4_0"),
         "executorch": ("fixture/Qwen3-0.6B-ExecuTorch", "Qwen3-0.6B.pte", "int4"),
         "onnxruntime": ("onnx-community/Qwen3-0.6B-ONNX", "cpu-int4-kld-block-128", "int4 + int8 mixed")}


class Results:
    """A results folder under construction."""

    def __init__(self, base):
        self.path, self.count = os.path.join(base, "results"), 0
        os.makedirs(os.path.join(self.path, "raw"))

    def session(self, day, rows, run=None, runs=3, tag="week", at="09:00", phone=PHONE, **extra):
        """One sitting: rows = [(arm, version, decode, prompt speed, options)], measured in turns, `runs` times each, every second
        round backwards. The option each = the (decode, prompt speed) of every single run instead, and the clocks at its start."""
        name = f"{day}-cloud-{tag}-m1q-36-android"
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
                if "ddp" in phone:      # one session is one job of the lab here, on one phone
                    record["conditions"].setdefault("ddp", {"jobId": f"job of {name}"})
                with open(os.path.join(folder, f"r{minute:03d}_{arm}_run{turn + 1}.json"), "w") as fh:
                    json.dump(record, fh)
        if run is not None:
            with open(os.path.join(self.path, "raw", name, "SESSION.json"), "w") as fh:
                json.dump({"schema": "cloud-week-session.v1", "run": run, "device": "m1q-36", "device_name": "Galaxy S26", "platform": "android",
                           "device_identifier": "SM-S942U1 (DDP m1q-36)", "started": f"{day}T{at}:00Z", "state": "complete",
                           "rows_without_number": [], **extra}, fh)
        return name

    def record(self, arm, version, decode, prompt, at, task=HEAD, memory=900.0, sha="", start_mhz=3600.0, model="", bits="", build="", source=None, gpu=None,
               first_step=None, stamp="fixture+llama-bench-d", **conditions):
        self.count += 1
        cold = conditions.pop("cold", False)
        repo, name, label = FILES[next(k for k in FILES if arm.startswith(k))]
        if model:   # a made-up one, its bits in the file's name
            repo, name = (f"litert-community/{model}", f"{model}_{bits or 'int4'}.litertlm") if arm.startswith("litert") else \
                (f"ggml-org/{model}-GGUF", f"{model}-{bits or 'Q4_0'}.gguf")
        repo, name = source or (repo, name)
        forced = re.fullmatch(r"native-benchmark-(\d+)x(\d+)", task)
        asked, given = map(int, forced.groups()) if forced else (19, 100) if task == "short-chat" else (1010, 256)
        counter, *parts = gpu or ("",)      # (counter, MB the GPU held at its peak, MB outside the resident memory or None, MB it held most of the time)
        held = {k: v for k, v in zip(("memoryPeakGpuMB", "memoryGpuNotInResidentMB"), parts) if v is not None}
        conditions = {**conditions, **({"gpuMemory": {"counter": counter, "steadyMB": parts[2]}} if gpu else {})}
        clock = {"policy0": {"start": start_mhz, "min": start_mhz, "hw": 3600.0, "cpus": "0-5"}}
        return {"schemaVersion": 1, "id": f"r{self.count}", "runtime": arm, "engineVersion": version, "engineArtifact": f"sha-{version}{build}",
                "model": {"id": repo, "quantization": label, "file": name, **({"sha256": sha} if sha else {})},
                "task": task, "timestamp": at, "device": {**PHONE, "serialSha256": "0" * 64},
                "conditions": {"contextTokens": 2048, "cpuMaxFreqMHz": clock, "engineCommand": f"./{arm} --fixture" + " -t 4" * arm.startswith(("llama.cpp", "executorch")), "protocolFlags": [], **conditions},
                "metrics": {"decodeTokensPerSecond": decode, "promptTokensPerSecond": prompt, "firstTokenLatencyMS": asked / prompt * 1000,
                            "promptTokenCount": asked, "generatedTokenCount": given, "coldRun": cold, "harnessStamp": stamp,
                            "memoryMedianResidentMB": memory, "memoryPeakResidentMB": memory, **held,
                            **({"firstStepMS": first_step} if first_step else {})}}

    def weeks(self, versions, **changes):
        """One sitting a week, the same rows each time: versions = LiteRT-LM's version of every week."""
        first = datetime.date(2026, 10, 1)
        for n, version in enumerate(versions):
            wobble = 1 + 0.01 * ((n % 3) - 1)          # one version alone moves by up to 2 %
            decode, prompt = (v * wobble for v in changes.get(version, (100.0, 1000.0)))
            self.session(str(first + datetime.timedelta(days=7 * n)), [("litert-lm-gpu", version, decode, prompt)], run=f"{n + 1:04d}")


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
        for name, options, words, said in (
            ("a fall", {"decode": 80.0}, "lower than with v1.4.0", ([("decode_tps", "lower")], [])),
            ("more memory", {"memory": 1200.0}, "more memory than with v1.4.0", ([("mem_peak_mb", "more memory")], [])),
            ("runs that overlap", wide, "not decided yet: the runs of the two versions overlap", ([], ["decode_tps"])),
            ("a short question", {"task": "short-chat", "cold": True, "prompt": 600.0}, "not compared: too few prompt tokens for a speed", ([], [])),
            ("the same version built again", {"version": "v1.4.0", "build": "b", "decode": 80.0}, "not decided yet: 1 session so far", ([], ["decode_tps"])),
            ("memory of the same version built again", {"version": "v1.4.0", "build": "b", "memory": 1200.0}, "no verdict: ./bench digest does not compare these two", ([], [])),
        ):
            with self.subTest(name):
                self.setUp()
                self.before(**{k: v for k, v in options.items() if k in ("task", "cold")})
                last = self.night("2026-10-08", options.pop("version", "v1.5.0"), **options)
                lines, notes, out = self.notice(last)
                self.assertEqual([line.split("  ")[0] for line in lines], [re.split(": | than ", words)[0]], lines)
                self.assertTrue(lines[0].endswith(f"| {words} | red on the page"), lines)
                # whatever the verdict is, the drop is measured again, and the note says so in one piece: the ledger cuts at a semicolon
                self.assertEqual((len(notes), len(out["respond"]["queued"])), (1, 1))
                self.assertRegex(notes[0], re.escape(f" ({words}): measured again in the device's next session (retake "))
                self.assertNotIn(";", notes[0])
                self.assertNotRegex("".join(lines + notes), "regression|within-spread|unjudged|same-build")
                self.assertEqual(self.digest_of(last), said)
                self.assertEqual([word for _, word in said[0]], [lines[0].split("  ")[0]] * out["meta"]["worse"])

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
        import track
        from cloud_week import settings

        models = track.model_list.load()
        phones = json.loads((track.ROOT / "android/ddp/devices.json").read_text())
        guide = (track.ROOT / "docs/cloud-week.md").read_text()
        for device in settings.DEFAULTS["devices"]:
            iphone = settings.kind_of(device) == "iphone"
            jobs = track.jobs_of(models, "ios" if iphone else "android")
            phone = "iPhone 16 Pro" if iphone else phones[device]["display"]
            count = settings.models_of(settings.DEFAULTS, device)
            for job in jobs[count:5 if iphone else settings.DEFAULTS["models"]["android"]]:
                label = job["label"]
                self.assertIn((phone, label), settings.NOT_MEASURED)
                name, why = settings.NOT_MEASURED[phone, label]
                self.assertTrue(why.strip(), (phone, label))
                self.assertTrue(any(all(x in line for x in (name, phone, why)) for line in guide.splitlines()))
                model = next(m for m in models["models"] if m["id"] == job["model"])
                self.assertTrue(any(all(x in line for x in (name, phone, why)) for line in track.standing(models, model, False)))
                self.fresh()
                self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 40, 400)], run="0001",
                                     phone={**PHONE, "modelIdentifier": phone, "ddp": {"deviceId": device}},
                                     device=device, device_name=phone, device_identifier=f"{phone} (DDP {device})", list={"later": [label], "omitted": "Raise dollars_per_week."})
                page = self.page()
                self.assertIn(f"{name} was not measured this week because {why}.", page)
                self.assertEqual(page.count("Raise dollars_per_week."), 1)

    def test_a_row_that_is_not_measured_again_keeps_its_numbers(self):
        """Its reason stands under the reply speed; no number, order or count moves."""
        self.results.weeks(["v0.20.0", "v0.21.0"])
        plain, told, words = self.page(), self.digest()[0], "not measured on this phone since 7 October 2026"
        with unittest.mock.patch.object(judge, "not_again", return_value=words):
            page = self.page()
            self.assertGreaterEqual(page.count(f"<small>{words}</small>"), 2)          # the first table and the device's own
            self.assertEqual((page.replace(f"<small>{words}</small>", ""), self.digest()[0]), (plain, told))

    def test_a_row_of_one_day_waits_for_its_chart(self):
        self.results.weeks(["v0.21.0"])
        self.assertIn("1 model without a chart: not measured a second time yet.", self.page().replace("\xa0", " "))

    subject = ("--subject", "litert-lm")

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

    def test_a_file_made_for_the_gpu_on_a_cpu(self):
        """The words stand at each speed of the CPU, in the first tables and in those of the device, never at the GPU's; the first tables lose
        them with the first run of the other file."""
        wrong, right = (("litert-community/LFM3-1.7B-LiteRT", f"LFM3-1.7B_mixed_int4_{x}ekv2048.litertlm") for x in ("gpu_", ""))
        for day, file, times in (("2026-10-08", wrong, (2, 6)), ("2026-10-15", right, (0, None))):    # both speeds; the two and the first token, twice
            self.results.session(day, [("litert-lm-cpu", "v0.21.0", 40.0, 400.0, {"source": file}), ("litert-lm-gpu", "v0.21.0", 60.0, 900.0, {"source": wrong}),
                                       ("llama.cpp", "b9000", 30.0, 300.0, {"source": ("LiquidAI/LFM3-1.7B-GGUF", "LFM3-1.7B-Q4_K_M.gguf")})])
            page = self.page()
            front, device = page.split('<section id="changed">')[0], re.search(r'<section id="sm-[^"]*">(.*?)</section>', page, re.S).group(1)
            found = [[c for c in re.findall(r"<td[^>]*>(.*?)</td>", text, re.S) if "ran with the file made for the GPU" in c] for text in (front, device)]
            for cells, count in zip(found, times):
                self.assertIn(count, (None, len(cells)), day)
                self.assertFalse([c for c in cells if re.search(r"\b([36]0\.0|[39]00)\b", c)], "at a number of the GPU or of llama.cpp")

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
        cells = {name: [re.sub(r"(<[^>]*>|\s)+", " ", c) for c in re.findall(r"<td[^>]*>(.*?)</td>", text, re.S)] for name, text in sections}
        words = "a release that reads a long prompt too slowly on this phone"
        at = {name: sum(words in c for c in found) for name, found in cells.items()}
        self.assertEqual({name: n for name, n in at.items() if n}, {"front": 4, "pixel-8a": 6, "sm-s942q": 6})     # both speeds; the two and the first token, twice
        self.assertFalse([c for found in cells.values() for c in found if words in c and not re.search(r"\b(4[01]|24,976)\b", c)])     # at ONNX Runtime's numbers only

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
            self.assertIn(outside, ("https://github.com/john-rocky/edge-llm-bench",
                                    "https://github.com/john-rocky/edge-llm-bench/blob/main/methodology/memory.md#peak-memory",
                                    "https://github.com/john-rocky/edge-llm-bench/blob/main/docs/what-the-numbers-mean.md",
                                    page_module.BUILD_PAGE))
        self.assertTrue(text.startswith("<!DOCTYPE html>") and text.endswith("</html>\n"))
        return text

    def ranked(self, page):
        """(the numbers called the fastest, the ones called the slowest) in the first tables for decode. Whether a prompt speed has an
        order is the judge's matter: test_a_pair_has_the_answer_of_the_judge."""
        tables = "".join(t for t in re.findall(r'<table class="small">.*?</table>', page, re.S) if "<b>Decode</b>" in t)
        return tuple(re.findall(rf'<td class="{rank}">([\d,.]+)', tables) for rank in ("best", "worst"))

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
        judge = page_module.S.judge
        said = judge._build_question(judge.TRIED_ON, "long-context-1024-gen256", {"engine": judge.TRIED_BUILD}, "prefill_tps")
        self.assertEqual(said.count(page_module.BUILD_WORDS), 1, said)
        self.assertEqual(page_module.linked(said + " <b>"), said.replace(page_module.BUILD_WORDS, f'<a href="{page_module.BUILD_PAGE}">{page_module.BUILD_WORDS}</a>') + " &lt;b&gt;")
        self.assertEqual(page_module.linked("not timed in the same state"), "not timed in the same state")

    def test_a_slowdown_of_8_percent_is_reported(self):
        self.results.weeks(["v0.20.0"] * 6 + ["v0.21.0"], **{"v0.21.0": (92.0, 1000.0)})
        text, changes = self.digest("--link", "https://example.org/p")
        (cell,) = changes["cells"]
        self.assertEqual((cell["metric"], cell["direction"], cell["worse"], cell["measured"]), ("decode_tps", "lower", True, "on different days"))
        self.assertEqual((cell["before"]["version"], cell["now"]["version"], cell["runtime"]), ("v0.20.0", "v0.21.0", "LiteRT-LM"))
        self.assertIn("Lower: LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: ", text)
        self.assertIn("10 % lower, not confirmed side by side yet.", text)   # 8 % and the week's 2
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
        self.results.weeks(["v1.3.0"] * 4 + ["v1.4.0"] * 5 + ["v1.5.0"], **slow)
        older, newest = sorted(os.listdir(os.path.join(self.results.path, "raw")))[-2:]
        week = self.answer(self.run_command("digest", *self.subject))
        self.assertEqual((week[0], [c[4:6] for c in week[1]]), (10, [("v1.4.0", "v1.5.0")]))
        about = ("digest", *self.subject, "--run", newest)
        for chosen in ((), ("--baseline", "engine:v1.4.0"), ("--baseline", "engine:v1.4"), ("--baseline", "campaign:2026-11-26")):
            self.assertEqual(self.answer(self.run_command(*about, *chosen)), week, chosen)
        # an older one: what lies between the two is left out, and the text names the version it was held against
        self.assertEqual({c[4:6] for part in self.answer(self.run_command(*about, "--baseline", "engine:v1.3.0"))[1:3] for c in part}, {("v1.3.0", "v1.5.0")})
        # each device has its own newest version: here the other phone still runs v1.4.0
        pixel = self.results.session("2026-12-04", [("litert-lm-gpu", "v1.4.0", 50, 500)], tag="pixel", phone={**PHONE, "modelIdentifier": "Pixel 8a", "ddp": {"deviceId": "akita-35"}})
        both = self.answer(self.run_command(*about, "--run", pixel, "--baseline", "engine:v1.3.0"))
        self.assertEqual({c[4:6] for part in both[1:3] for c in part}, {("v1.3.0", "v1.5.0")})
        # another folder of the same week is none of its business
        self.results.session("2026-12-04", [("litert-lm-gpu", "v1.4.0", 50, 500, {"model": "Other-1B"})], run=None, tag="other")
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
        self.assertEqual((codes[0], codes[4]), (10, 10), codes)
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
            old, new = ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 68, 1000)
            self.place(120.0, True)     # one session decides nothing here
            self.results.session("2026-12-02", [old, self.theirs])
            chosen = ("--engine", "litert-lm", "--baseline", "engine:v1.4.0")
            code, text, ran = self.regress([old, new, self.theirs], *chosen, "--version", "v1.5.0", "--campaign", "first")
            self.assertEqual((code, ran), (0, ["first"]))
            self.assertIn("Not decided yet: 32 % lower in one session", text)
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
        line = "  LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 1,024 ms with v1.4.0, 1,000 ms with v1.5.0"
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
        self.results.weeks(["v0.20.0"] * 6 + ["v0.21.0"], **{"v0.21.0": (92.0, 1000.0)})
        with unittest.mock.patch.dict(names.SHOWN, {"Qwen 3 0.6B": "Qwen 3 0.6B (text only)"}):
            text, changes = self.digest()
            page = self.page()
        self.assertIn("decode with Qwen 3 0.6B (text only) on the Galaxy S26", text)
        self.assertIn("Qwen 3 0.6B (text only)", page)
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
        self.assertIn("<h3>Not decided yet, a second night is missing: 1</h3>", self.page())
        text, changes = self.again(201)
        self.assertTrue(text.startswith("Lower: LiteRT-LM v0.21.0 prompt speed with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU: 400 on 8 Oct, 201 tokens per second now, "
                                        "50 % lower with the same version in 2 runs in a row.\nLiteRT-LM v0.21.0 on "), text)
        self.assertEqual([(c["direction"], c["times"], c["before"]["value"], c["now"]["value"]) for c in changes["cells"]], [("lower", 2, 400, 201)])
        self.assertEqual((changes["tell"], changes["open"]), (False, []))
        page = self.page()
        self.assertIn("<h3>Slower than before with the same version: 1</h3>", page)
        self.assertIn("1 number fell with the same version</a>, in more than one run in a row.", page)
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
        self.assertEqual(page.count("<small>beside other programs: 2.7 cores busy</small>"), 4)     # both speeds, the wide table, the narrow one
        self.assertIn("Other programs kept up to 2.7 processor cores busy beside these runs.", page)
        self.week = 10
        self.again(200)
        self.assertNotIn("beside other programs", self.page())       # a load that is not on record is none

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
        self.assertIn("No number for 2 rows: ", text)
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
            self.assertEqual(f"Cannot tell for {counts[1]} numbers</a>: too few runs." in page.split('<section id="changed">')[0], runs < 3)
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
        old, new = ("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 70, 1000)
        for n, rows in enumerate(([old, new], [old, new], [new]), 1):
            self.results.session(f"2026-12-{7 * n:02d}", [*rows, self.theirs], run=f"{n:04d}", runs=2)
        text, changes = self.digest()
        self.assertEqual([(c["change_pct"], c["why_open"], c["in_this_run"]) for c in changes["open"]], [(-30.0, ["cannot tell: 2 runs a side, 3 are needed"], False)])
        self.assertIn(": no change is certain (2 comparisons with earlier runs of the same version). Not decided: LiteRT-LM decode with ", text)

    def test_a_run_too_short_to_replace_the_one_before_it(self):
        """The row keeps the number of the full run, and the text said that nothing changed."""
        self.place(5.0, True)
        gpu, cpu = ([(f"litert-lm-{processor}", version, speed, 10 * speed) for version in ("v1.4.0", "v1.5.0")] for processor, speed in (("gpu", 100), ("cpu", 20)))
        self.results.session("2026-12-02", [*gpu, *cpu], run="0001")
        self.results.session("2026-12-09", gpu, run="0002")
        self.results.session("2026-12-09", [cpu[0], ("litert-lm-cpu", "v1.5.0", 12, 200)], run="0002", runs=1, tag="second", at="11:00")
        text, changes = self.digest()
        self.assertIn(": no change is certain (3 comparisons with an older version, 2 with earlier runs of the same version). Cannot tell for 3 numbers of LiteRT-LM v1.5.0 with "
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
        self.assertIn("Cannot tell for 3 numbers of LiteRT-LM with file bbbbbbbb for Qwen 3 0.6B 4-bit on the Galaxy S26 (cloud), GPU: 2 runs a side, 3 are needed.", text)
        self.assertEqual({(c["before"]["sha256"][0], c["now"]["sha256"][0], "worse" in c) for c in changes["cannot_tell"]}, {("a", "b", False)})
        text = self.files({"a": 100}, {"b": 100}, runs=1)[0]
        self.assertIn("about the same; cannot tell: 1 run a side, 2 are needed; the two files were not measured side by side.", text)
        self.assertIn(", no change; the two files were not measured side by side.", self.files({"a": 100}, {"b": 100}, runs=2)[0])

    def test_nothing_changed_is_not_said_beside_a_row_that_cannot_be_compared(self):
        self.results.session("2026-12-02", [("litert-lm-cpu", "v1.4.0", 20, 200, {"sha": "a" * 64})], run="0001")
        self.results.session("2026-12-09", [("litert-lm-gpu", version, 100, 1000) for version in ("v1.4.0", "v1.5.0")] + [("litert-lm-cpu", "v1.5.0", 20, 200, {"sha": "b" * 64})], run="0002")
        self.assertIn("No change is certain (3 comparisons with an older version).\nNot comparable with v1.4.0: LiteRT-LM v1.5.0 on the Galaxy S26 (cloud), CPU, 3 numbers: "
                      "the model file is another one.", self.digest()[0])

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
        self.assertIn("measured side by side, one night so far", text)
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
        self.assertIn("1 number worse</b>, 1 better</a>, all with both versions side by side.", page)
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
        self.assertIn("Not decided for another reason: 1 number; the page says why.", text)
        page = self.page()
        self.assertIn("2 numbers moved by more than 5 %, but cannot be decided yet</a>: 1 for the worse, 1 for the better.", page)
        self.assertIn("<h3>Not decided yet, a second night is missing: 1</h3>", page)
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
                self.assertEqual([(c["metric"], c["tell"], c["limit_pct"], c["why_open"]) for c in changes["open"]], [("prefill_tps", True, None, ["one night so far"])])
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

    def test_two_sessions_that_disagree_wait_for_nothing_where_nobody_was_told(self):
        self.place(50.0, False)
        for day, run, now in (("2026-12-23", "0001", 92.0), ("2026-12-24", "0002", 170.0)):
            self.results.session(day, [("llama.cpp", "b13000", 100.0, 1000.0), ("llama.cpp", "b13500", now, 1000.0)], run=run)
            text, changes = self.digest("--subject", "litert-lm")
            self.assertEqual((changes["tell"], changes["back"]), (False, []))
        self.assertEqual([c["why_open"] for c in changes["open"]], [["the 2 sessions do not agree"]])
        self.assertNotIn("Not decided yet", text)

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
        self.assertIn("measured side by side, on 2 nights.", text)

    def test_one_night_over_midnight_is_one_night(self):
        self.place(50.0, True)
        rows = [("litert-lm-cpu", "v1.4.0", 20.0, 100.0), ("litert-lm-cpu", "v1.5.0", 20.0, 75.0)]
        self.results.session("2026-12-23", rows, run="0001", at="21:10")
        self.results.session("2026-12-24", rows, run="0002", at="03:10")
        text, changes = self.digest()
        self.assertEqual((changes["cells"], [c["times"] for c in changes["open"]]), ([], [1]))
        self.assertIn("Not decided yet: 25 % lower in one night; no session is planned.", text)
        self.assertEqual(changes["open"][0]["why_open"], ["one night so far, too small to tell"])

    def test_one_night_decides_nothing_where_one_version_alone_has_doubled(self):
        self.place(120.0, True)
        rows = [("litert-lm-cpu", "v1.4.0", 20.0, 100.0), ("litert-lm-cpu", "v1.5.0", 20.0, 30.0)]
        self.results.session("2026-12-23", rows, run="0001")
        text, changes = self.digest()
        self.assertEqual((changes["cells"], [c["limit_pct"] for c in changes["open"]]), ([], [None]))
        self.assertIn("Not decided yet: 70 % lower in one session; no session is planned.", text)
        self.assertEqual(changes["open"][0]["why_open"], ["one night cannot judge this: one version alone has doubled or halved here"])
        self.results.session("2026-12-24", rows, run="0002")
        self.assertIn("70 % slower in prompt speed than v1.4.0", self.digest()[0])

    # made up: four runs of each version in turns, (decode, prompt speed). The prompt speed falls by 20 %, decode rises by 6 %
    FELL = {"v1.4.0": [(49.0, 480.0), (49.5, 490.0), (50.5, 510.0), (51.0, 520.0)], "v1.5.0": [(52.0, 380.0), (52.8, 390.0), (53.2, 410.0), (54.0, 420.0)]}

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
        for table in ("small", "wide"):     # the first tables, and those of the device
            found = re.findall(rf'<table class="{table}">.*?</table>', page, re.S)
            self.assertTrue(found and all("<small>both (1,921 of 2,091 operations on YNNPACK)</small>" in t for t in found), table)
        self.assertIn("The library that does the arithmetic on the CPU: both (1,921 of 2,091 operations on YNNPACK).", page)
        self.assertRegex(page, r'<td class="left">v0\.19\.0<small>XNNPACK</small></td>')
        self.assertEqual(page.count("Below each number of LiteRT-LM: which library did the arithmetic on the CPU: XNNPACK or its successor YNNPACK; "
                                    "LiteRT-LM chooses by model since v0.21.0."), 2)      # above the first tables and above the device's own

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
            self.assertIn(f"on 2 nights. On 9 Dec it was 40 %.{library}\n", self.weeks_of_two((60.0,), (94.0,))[0])
            self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
            self.weeks_of_two((60.0,), (60.0,))
            self.results.session("2026-12-23", [("litert-lm-gpu", "v1.5.0", 101.0, 1000)], run="0003")
            self.assertIn(f"on 2 nights. Alone it read 101 on 23 Dec.{library}\n", self.digest()[0])

    def test_a_library_that_stayed_or_is_not_known_is_no_change(self):
        rows = [("litert-lm-cpu", "v0.18.0", 20.0, 100.0), ("litert-lm-cpu", "v0.19.0", 10.0, 50.0)]
        self.results.session("2026-12-23", rows, run="0001", tag="known")
        self.assertNotIn("changed too", self.digest()[0] + self.page())
        self.results.session("2026-12-30", [("litert-lm-cpu", "v0.19.0", 20.0, 100.0), ("litert-lm-cpu", "v0.21.0", 10.0, 50.0)], run="0002")
        self.assertNotIn("changed too", self.digest()[0] + self.page())
        self.assertIn("<small>library not recorded</small>", self.page())
        # a later run of the same version and file kept its log: the engine chooses by the file, so the earlier run had YNNPACK on too
        took = {"backendRegistered": ["Replacing 2034 out of 2091 node(s) with delegate (YNNPackDelegate) node, yielding 59 partitions for subgraph 2 (decode)."]}
        self.results.session("2027-01-06", [("litert-lm-cpu", "v0.21.0", 10.0, 50.0, took)], run="0003")
        page = self.page()
        self.assertNotIn("library not recorded", page)
        self.assertIn("<small>YNNPACK on, share not recorded</small>", page)

    def test_the_gpu_has_no_word_about_the_library(self):
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 90, 900)], run="0001")
        self.assertNotRegex(self.page(), "XNNPACK|YNNPACK|library")

    def test_a_column_named_after_its_library_does_not_repeat_it(self):
        self.results.session("2026-12-23", [("litert-lm-cpu-xnnpack", "v0.21.0", 20, 100, {"backendRegistered": ["enable_ynnpack: 0"]}), ("llama.cpp", "b13500", 15, 120)],
                             run="0001")
        self.assertNotIn("<small>XNNPACK</small>", self.page().split("commands, runs and earlier numbers")[0])

    def pair(self, old=(100.0, 1000.0), new=(100.0, 750.0), arm="litert-lm-cpu", names=("v1.4.0", "v1.5.0"), more=({}, {}), day="2026-12-23", run="0001", **rest):
        self.results.session(day, [(arm, name, *speeds, options) for name, speeds, options in zip(names, (old, new), more)], run=run, **rest)

    def pair_that_fell(self, day="2026-12-23", run="0001"):
        self.pair(more=[{"each": each} for each in self.FELL.values()], day=day, run=run, runs=4)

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
            said = f"ot decided yet: 20 % lower in one session; {planned}"
            self.assertTrue(text.startswith(f"N{said}. LiteRT-LM prompt speed with Qwen 3 0.6B"), text)
            self.assertIn("CPU: 500 with v1.4.0, 400 tokens per second with v1.5.0. Not decided for another reason: 1 number; the page says why.", text)
            self.assertEqual((changes["changed"], changes["cells"], changes["tell"], changes["next_session"]), (False, [], True, given[1] if given else None))
            fall, gain = changes["open"]
            self.assertEqual((fall["metric"], fall["change_pct"], fall["direction"], fall["worse"], fall["tell"], fall["said"]),
                             ("prefill_tps", -20.0, "lower", True, True, f"n{said}"))
            self.assertEqual((gain["metric"], gain["change_pct"], gain["direction"], gain["tell"], "said" in gain), ("decode_tps", 6.0, "higher", False, False))
            page = self.page(*self.subject, *given)
            self.assertIn("<h3>Not decided yet, a second night is missing: 1</h3>", page)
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
        self.assertIn("ot decided yet: 20 % lower in one session", text)
        self.assertNotIn("nothing changed", text)

    # made up: two versions in turns while the clock limit of the phone's CPU sinks for both. At the start it is the same in turns
    # 1, 2 and 4, and 5 points apart in turn 3. (decode, prompt speed, limit in MHz of 4000)
    SANK = {"v1.4.0": [(25.0, 250.0, 2800), (25.1, 251.0, 2800), (25.2, 252.0, 2000), (24.9, 250.5, 1800)],
            "v1.5.0": [(27.5, 300.0, 2800), (27.0, 303.0, 2800), (27.6, 301.0, 2200), (27.7, 300.5, 1800)]}
    CLOCKS_ARE_COMPARED = "over all runs"       # or "turn by turn"

    def test_the_clock_sank_for_both_versions(self):
        """The case that parts the two ways to compare the clocks: over all runs of both sides no number of nights decides, turn by
        turn the second night does."""
        self.lab_phone()
        wanted = {"over all runs": [([], "the CPU clock at the start was not the same in all runs")] * 2,
                  "turn by turn": [([], "20 % higher; one night so far"), (["faster"], "faster in prompt speed than v1.4.0")]}
        ceiling = lambda mhz: {"policy6": {"start": mhz, "min": 1700, "hw": 4000, "cpus": "6-7"}}
        sides = [{"each": [(decode, prompt, ceiling(mhz)) for decode, prompt, mhz in runs]} for runs in self.SANK.values()]
        for night, (day, (called, words)) in enumerate(zip(("2026-12-23", "2026-12-24"), wanted[self.CLOCKS_ARE_COMPARED]), 1):
            self.pair(names=tuple(self.SANK), more=sides, day=day, run=f"{night:04d}", runs=4)
            text, changes = self.digest()
            self.assertEqual(([c["direction"] for c in changes["cells"] if c["metric"] == "prefill_tps"], changes["tell"]), (called, False))
            self.assertIn(words, text)

    def test_what_is_open_for_another_reason_keeps_its_sentence(self):
        two = {"spread": 0.002}, {"spread": 0.002}
        for what, build, sentence in (
                ("the runs overlap", lambda: self.pair(more=({"spread": 0.4}, {"spread": 0.4})), "25 % lower; the runs of the two versions overlap."),
                ("under 5 %", lambda: self.pair(new=(100, 951), more=two), ""),
                ("the good direction", lambda: self.pair((25, 250), (25, 300), more=two), "20 % higher; one night so far; not enough history on this device yet"),
                ("two runs a side", lambda: self.pair(runs=2), "25 % lower; cannot tell: 2 runs a side, 3 are needed"),
                ("the clock stood lower", lambda: self.pair(more=({}, {"start_mhz": 2900.0})), "25 % lower; the CPU clock at the start was not the same in all runs"),
                ("another runtime fell", lambda: self.pair(arm="llama.cpp", names=("b13000", "b13500")), "25 % lower; one night so far; not enough history on this device yet"),
                ("two sessions", lambda: (self.results.session("2026-12-16", [("litert-lm-cpu", "v1.4.0", 100, 1000)], run="0001"),
                                          self.results.session("2026-12-23", [("litert-lm-cpu", "v1.5.0", 100, 750)], run="0002")), None)):
            with self.subTest(what), tempfile.TemporaryDirectory() as scratch:
                self.results = Results(scratch)
                self.lab_phone()
                build()
                text, changes = self.digest("--next", "2026-12-30")
                self.assertEqual((changes["tell"], [c for c in changes["open"] if c["tell"] or "said" in c]), (False, []))
                self.assertNotIn("ot decided yet:", text)
                self.assertNotIn("a second night is missing", self.page())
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
        for part in ("[worse]", "[better]" if "[better]" in text else "got better", "Not decided yet: 20 % lower", "[unlike]", "[versions]", "[missing]", "[link]"):
            self.assertIn(part, text)

    def test_when_the_next_session_is_must_be_a_day_or_a_time_with_its_zone(self):
        self.pair_that_fell()
        for wrong in ("tomorrow", "2026-13-01", "2026-12-30T09:05"):
            with self.assertRaises(SystemExit) as end, contextlib.redirect_stderr(io.StringIO()):
                history.main(["digest", "--results", self.results.path, "--next", wrong])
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
                      "3 numbers: Qwen 3 0.6B.", page)
        self.assertIn("3 numbers could not be compared with the version before</a>", page)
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
        self.assertIn("Not comparable with v0.20.0: LiteRT-LM v0.21.0 on the Galaxy S26 (cloud), GPU, 3 numbers: the model file is another one.", text)
        self.assertNotIn("nothing changed", text)
        self.assertEqual(re.findall(r'<path d="M[^z"]*" fill="none"', self.page()), [])      # and no line joins the two in the chart
        self.results.session("2026-12-30", [("litert-lm-gpu", "v0.21.0", 80, 1000, {"sha": "b" * 64})], run="0003")
        self.assertNotIn("Not comparable", self.digest()[0])       # it stays another file: said once in the text
        self.assertIn("Not comparable with v0.20.0", self.page())

    def app_week(self, number, prompt, *stamp, day="", runs=3):
        """A week of an iPhone, with two files on LiteRT-LM and two on llama.cpp. stamp: what the test app adds to the stamp of LiteRT-LM's rows."""
        phone, app = {"modelIdentifier": "iPhone17,1", "systemName": "iOS", "systemVersion": "18.3", "ddp": {"deviceId": "iphone16pro"}}, "2026-07-30-protocol-r4"
        rows = [(arm, version, decode, speed, {"model": model, "stamp": app + "".join(said)}) for model in ("Qwen3-0.6B", "Qwen3-1.7B")
                for arm, version, decode, speed, said in (("litert-lm", "v0.21.0", 40, prompt, stamp), ("llama.cpp", "b13368", 30, 900, ()))]
        day = day or str(datetime.date(2026, 12, 16) + datetime.timedelta(days=7 * number))
        name = self.results.session(day, rows, run=f"{number:04d}", runs=runs, phone=phone, device="iphone16pro", device_name="iPhone 16 Pro", platform="ios",
                                    device_identifier="iPhone17,1")
        os.rename(*(os.path.join(self.results.path, "raw", one) for one in (name, f"{day}-cloud-week-iphone16pro-ios")))
        return self.digest()

    def test_numbers_of_a_new_test_app_are_not_called_unchanged(self):
        """The first week with an app that measures LiteRT-LM in another way: its prompt speed is 30 % lower, and no earlier run can say whether that is
        a fall. Only the other runtime's numbers were compared, and only of those "nothing changed" is said."""
        one, row, self.subject = judge.prompt_clock.ONE_ENGINE, "LiteRT-LM v0.21.0 on the iPhone 16 Pro (cloud), GPU", ()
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
        self.assertIn("4 numbers could not be compared with earlier runs of the same version</a>", page)
        self.assertIn(f"<h3>Not comparable with earlier runs of the same version: 4</h3><ul><li>Not comparable with earlier runs: {row}: {why}. "
                      "4 numbers: Qwen 3 0.6B and Qwen 3 1.7B.</li></ul>", page)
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
        one, self.subject = judge.prompt_clock.ONE_ENGINE, ()
        first, both = self.results, {"decode_tps", "prefill_tps"}
        for prompt, runs, says, metrics in (
                (910, 3, "nothing changed among the numbers that could be compared (4 comparisons with earlier runs of the same version). ", both),
                (637, 3, "Not decided yet: 30 % lower in one session", {"decode_tps"}), (910, 1, "Cannot tell for 2 numbers of LiteRT-LM", both)):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(first.path)))
            self.app_week(1, 1300)
            self.app_week(2, 910, one, day="2026-12-28", runs=runs)
            text, changes = self.app_week(2, prompt, one)
            self.assertIn(says, text)
            self.assertIn(f"Not comparable with earlier runs: LiteRT-LM v0.21.0 on the iPhone 16 Pro (cloud), GPU, {2 * len(metrics)} numbers: the test app", text)
            self.assertEqual({c["metric"] for c in changes["not_comparable"]}, metrics, text)

    def test_what_changed_between_two_runs_of_one_version(self):
        """Why no earlier run can say whether a number moved, and when that is not said."""
        gpu, other, self.subject = ("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800), ()
        older = ("litert-lm-gpu", "v0.20.0", 100, 1000, {"stamp": "fixture-2"})
        for options, why, *more in (({"stamp": "fixture-2"}, "the task is run in another way"),
                                    ({"stamp": "fixture-2"}, None, older),       # it met an older version in the same run
                                    ({"task": "native-benchmark-3072x256"}, None),       # a row that nobody measured before
                                    ({"promptVersion": "2"}, "the prompt is another one now"),
                                    ({"cold": True}, "this time only first runs after a start gave a number"),
                                    ({"protocolFlags": ["text-repetition-loop"]}, "in the last run, the reply repeats itself")):
            self.results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
            self.results.session("2026-12-16", [gpu, other], run="0001")
            self.results.session("2026-12-23", [(*gpu, options), *more, other], run="0002")
            text = self.digest()[0]
            self.assertEqual("Not comparable with earlier runs" in text, bool(why), text)
            if why:
                self.assertIn(f"nothing changed among the numbers that could be compared (2 comparisons with earlier runs of the same version). Not comparable with "
                              f"earlier runs: LiteRT-LM v0.21.0 on the Galaxy S26 (cloud), GPU, 2 numbers: {why}.", text)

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
        self.assertIn('<p><a href="#changed">Another model file than before</a>: 1 number more than 5 % lower, 0 higher. Against older versions: <a href="#changed">nothing else changed</a>.</p>',
                      page)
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
        self.assertTrue(text.startswith("The model file changed: LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with file Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm "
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
                                        "tokens per second, measured side by side, one night so far.\n"), text)
        (cell,) = changes["cells"]
        self.assertEqual((cell["before"]["sha256"][0], cell["now"]["sha256"][0], cell["now"]["version"], changes["new_versions"]), ("a", "b", "v0.21.0", []))
        page = self.page()
        self.assertIn("40\u00a0% vs file aaaaaaaa", page)
        self.assertRegex(page, r"Against older versions and model files: <a href=.#changed.><b>1 number worse</b>, 0 better</a>, all with both versions side by side\.</p>")
        self.assertNotIn("The model file changed", text)     # its other numbers stand in changes.json
        self.assertEqual({c["metric"] for c in changes["other_files"]}, {"prefill_tps", "mem_peak_mb"})
        text = self.files({"a": 100}, {"a": 100, "b": 60}, {"a": 100, "b": 60})[0]
        self.assertTrue(text.startswith("Confirmed on a second night: LiteRT-LM with file bbbbbbbb is 40 % slower in decode than with file aaaaaaaa for "), text)
        text, changes = self.files({"a": 100}, {"a": 100, "b": 101})
        self.assertIn("nothing changed except model files (", text)
        self.assertIn("101 tokens per second with file bbbbbbbb, 1 % higher, no clear difference.", text)
        self.assertFalse(changes["tell"] or changes["changed"])
        self.assertEqual(self.files({"a": 100}, {"a": 100, "b": 101}, {"a": 100, "b": 101})[1]["other_files"], [])     # said in the first run of the two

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
        self.assertEqual(self.ranked(page.split('<section id="changed">')[0]), ([], []))        # of two runs, and not of one phone of the lab
        self.assertIn("v1.4.0", page)       # among the earlier numbers
        self.assertRegex(page, r"LiteRT-LM and llama.cpp: programs that run .* Last run: <b>23 December 2026</b> on ")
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
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.22.0", 50, 1000)], run="0002", admitted=False, reason="the phone was warm")
        self.assertEqual(self.digest()[1]["cells"], [])
        page = self.page()
        self.assertIn("1 session left out: the check before it failed", page)
        self.assertNotIn("v0.22.0", page)

    def own_build(self, decode, prompt=1000.0, day="2026-12-23", run="0001", label="own-main-0a1b2c3-1234abcd", **more):
        """The release and a build of one's own in turns; without a speed the own build leaves no record."""
        rows = [("litert-lm-gpu", "v0.21.0", 100.0, 1000.0), ("llama.cpp-gpu", "b13500", 80, 800)]
        self.results.session(day, rows + ([("litert-lm-gpu", label, decode, prompt)] if decode else []), run=run, **more)
        return self.digest()

    def test_a_build_of_ones_own_stands_beside_the_release(self):
        text, changes = self.own_build(120.0)
        (cell,) = changes["cells"]
        self.assertEqual((cell["metric"], cell["direction"], cell["measured"], cell["own_build"], cell["now"]["engine"], changes["new_versions"], changes["open"]),
                         ("decode_tps", "faster", "side by side", "main-0a1b2c3", "own-main-0a1b2c3-1234abcd", [], []))
        self.assertTrue(text.startswith("Faster: LiteRT-LM (own build main-0a1b2c3) is 20 % faster in decode than v0.21.0 with Qwen 3 0.6B on the Galaxy S26 "
                                        "(cloud), GPU: 100 to 120 tokens per second, measured side by side, one night so far.\nLiteRT-LM v0.21.0 on "), text)
        self.assertEqual(self.own_build(120.0, day="2026-12-30", run="0002")[1]["cells"], [], "the next run says it again")
        page = self.page()
        self.assertIn('<span class="nb">(own</span> <span class="nb">build</span> <span class="nb">main-0a1b2c3)</span><small>1234abcd</small>', page)
        self.assertIn("20\u00a0% vs v0.21.0", page)
        self.assertEqual(self.ranked(page), (["100"], ["80.0"]))

    def test_a_build_of_ones_own_that_got_slower_is_told(self):
        text, changes = self.own_build(10.0, 100.0)
        self.assertEqual([(c["metric"], c["direction"], c["change_pct"], c["own_build"]) for c in changes["cells"]],
                         [("decode_tps", "slower", -90.0, "main-0a1b2c3"), ("prefill_tps", "slower", -90.0, "main-0a1b2c3")])
        self.assertEqual(len(text.splitlines()), 2)
        self.assertRegex(text, r"^Slower: LiteRT-LM \(own build main-0a1b2c3\) is 90 % slower in \w+( speed)? than v0\.21\.0 .* 1 more number got worse")
        self.assertIn("Your own build against the release beside it</a>: 2 numbers worse, 0 better.", self.page())

    def test_a_build_of_ones_own_without_a_number_is_told(self):
        row = f"android litert-lm {self.head} backend=gpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm beside=own-main-0a1b2c3-1234abcd"
        text, changes = self.own_build(None, rows_without_number=[{"row": row, "reason": "the runtime stopped with an error"}])
        self.assertEqual([(m["runtime"], m["own_build"], m["never"]) for m in changes["without_number"]], [("LiteRT-LM", "main-0a1b2c3", False)])
        self.assertRegex(text, r"^No number for 1 row: LiteRT-LM .*main-0a1b2c3.* with Qwen 3 0\.6B on the Galaxy S26 \(cloud\), GPU: the runtime stopped with an error\.")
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
        self.assertIn("Your own build against the one of the run before</a>: 1 number lower, 0 higher.", page)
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
        self.assertIn("No number for 1 row:", self.digest()[0])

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
        self.assertIn("6 numbers moved by more than 5 %, but cannot be decided</a>: 6 for the worse, 0 for the better.", page)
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
        self.pair_that_fell()
        text = self.digest("--next", "2026-12-30")[0]
        self.assertIn("ot decided yet: 20 % lower in one session; the next session is 30 December 2026.", text)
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
                    self.assertRegex(text, r"(?m)^(Slower|Confirmed on a second night): .*\nWhich change in v0\.21\.0 made it slower\? .* \./bench bisect ")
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
        for night, says, more in (("a new fall", "[worse]", {**released, "confirmed_line": "[confirmed]"}), ("a fall confirmed", "Confirmed on a second night: ", {}),
                                  ("a fall confirmed, and a release", "Confirmed on a second night: ", released)):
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

    def test_a_row_that_a_device_can_never_run_is_on_the_page_only(self):
        """The words are the ones that the runner writes: with others, the text would repeat the row every week."""
        source = "".join(open(os.path.join(records.ROOT, *path), encoding="utf-8").read() for path in (("scripts", "cloud_week", "android.py"), ("android", "ddp", "run_ddp.py")))
        for words in news.NEVER:
            self.assertTrue(words in source or words.replace(" ", "-") in source, words)
            self.results.session(f"2026-12-{len(words) % 20 + 1:02d}", [self.ours], run=f"{len(words) % 20 + 1:04d}", rows_without_number=[
                {"row": f"android llama.cpp ggml-org/{model}-GGUF native-benchmark-1024x256 backend=gpu", "reason": why} for model, why in (("A-1B", words), ("B-1B", "the phone was lost"))])
            text, changes = self.digest()
            self.assertEqual([m["never"] for m in changes["without_number"]], [True, False])
            self.assertIn("No number for 1 row: llama.cpp with B-1B on the Galaxy S26 (cloud), GPU: the phone was lost.", text)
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
        self.assertIn("16 December 2026: nothing new (3 comparisons with an older version, 2 with earlier runs of the same version). Not confirmed: the 20 % fall of 9 Dec "
                      "did not come back. LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with v1.4.0, 100 tokens per second with v1.5.0.", text)
        page = self.page()
        self.assertIn('Against older versions: <a href="#changed">nothing new</a>. <a href="#changed">1 number is no longer what an earlier run said</a>.', page)
        self.assertIn("An earlier run said it, and the last one does not show it any more: 1</h3>", page)
        self.assertIn("the 20\u00a0% fall of 9 Dec did not come back</small>", page)
        self.assertEqual((self.weeks_of_two((100.0,))[1]["back"], self.digest()[1]["tell"]), ([], False), "said once")

    def test_the_next_session_answers_whatever_it_shows(self):
        """A smaller fall with runs that overlap, one inside the limit, the other direction: each is one message, and the week after there is none."""
        lapped = {"each": [(70.0, 1000.0), (100.0, 1000.0), (102.0, 1000.0)]}
        for second, said in (((88.0, {}, lapped), "of the 40 % fall of 9 Dec 12 % is left. LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with "
                              "v1.4.0, 88.0 tokens per second with v1.5.0; the runs of the two versions overlap in 1 of 2 sessions."),
                             ((98.0,), "of the 40 % fall of 9 Dec 2 % is left. LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with v1.4.0, "
                              "98.0 tokens per second with v1.5.0."),
                             ((120.0,), "the 40 % fall of 9 Dec did not come back. LiteRT-LM decode with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 with v1.4.0, "
                              "120 tokens per second with v1.5.0; the 2 sessions do not agree.")):
            self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
            self.weeks_of_two((60.0,))
            text, changes = self.weeks_of_two(second)
            self.assertIn(f"Not confirmed: {said}", text)
            self.assertEqual((changes["changed"], changes["tell"], [(c["metric"], c["tell"]) for c in changes["back"]], changes["open"]),
                             (False, True, [("decode_tps", True)], []))
            changes = self.weeks_of_two(second)[1]
            self.assertEqual((changes["tell"], changes["back"]), (False, []))

    def test_a_fall_that_was_taken_back_and_comes_again_is_told_again(self):
        """As a new one: told, and confirmed by the session after it."""
        for speeds, want in (((60.0, 100.0, 60.0, 60.0, 60.0, 100.0, 100.0), ["Slower (told)", "Not confirmed (told)", "Slower (told)", "Confirmed (told)", "Still slower", "No longer slower (told)", ""]),
                             # with a level week between, the version fell below its own earlier runs
                             ((60.0, 100.0, 100.0, 60.0, 60.0), ["Slower (told)", "Not confirmed (told)", "", "Not decided yet (told)", "Lower (told)"])):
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
            got.append(next((words for words in ("Not confirmed", "No longer", "Confirmed", "Not decided yet", "Slower", "Lower", "Still", "When last measured")
                             if words in self.text), "") + "*" * (self.changes["changed"] or self.changes["tell"]) + "+" * bool(found))
        return got

    def test_a_fall_that_comes_again_after_a_recovery_is_told_again(self):
        """However the older version was measured, and with one level week between the two falls. A speed that only stays low, or comes
        half way back, is told and confirmed once."""
        level = [("v1.4.0", 100.0 + n % 3) for n in range(6)]
        first, told, sure = "Slower*", "Not decided yet*+", "Lower*+"
        for name, how, again, stays, half in (
                ("beside it every week", {"beside": 9}, [first, "Not confirmed*", "Slower*+", "Confirmed*", "No longer*"], [first, "Confirmed*", "Still"], None),
                ("beside it in two weeks", {"beside": 2}, [first, "Not confirmed*", told, sure, "No longer*"], [first, "Confirmed*", "When last measured"], None),
                ("on days before it", {"before": level}, ["Lower*", "Not confirmed*", told, sure, "No longer*"], ["Lower*", "Still", "Still"], None),
                ("never, two weeks of its own before", {"before": [("v1.5.0", 100.0), ("v1.5.0", 101.0)]},
                 ["Not decided yet*", "Not confirmed*", told, sure, "No longer*"], ["Not decided yet*", "Lower*", "Still"], None)):
            with self.subTest(name):
                self.assertEqual(self.course((60.0, 100.0, 60.0, 60.5, 100.0), **how), again)
                self.assertEqual(self.course((60.0, 60.5, 60.0), **how), stays)
                self.assertEqual(self.course((60.0, 80.0, 60.0), **how), half or stays)
        # two and three low weeks before the recovery, and again and again
        self.assertEqual(self.course((60.0, 60.5, 100.0, 60.0), beside=3)[2:], ["No longer*", told])
        self.assertEqual(self.course((60.0, 60.5, 100.0, 101.0, 60.0), beside=9)[2:], ["No longer*", "", told])
        self.assertEqual(self.course((60.0, 60.5, 60.0, 100.0, 60.0), before=[("v1.5.0", 100.0)] * 2)[3:], ["No longer*", told])
        self.assertEqual(self.course((60.0, 100.0, 60.0, 100.0, 60.0), beside=2)[2:], [told, "Not confirmed*", told])

    def test_a_build_of_ones_own_that_falls_again_is_told_in_one_line(self):
        """Beside the release: two low weeks, two level ones, and low again. The run before was higher, and that is the same fall."""
        for week, speed in enumerate((60.0, 60.5, 100.0, 100.5, 60.0)):
            self.results.session(str(datetime.date(2026, 10, 1) + datetime.timedelta(days=7 * week)),
                                 [("litert-lm-gpu", "v1.4.0", 100.0, 1000.0), ("litert-lm-gpu", "own-main-0a1b2c3-1234abcd", speed, 1000.0)], run=f"{week + 1:04d}")
            text, changes = self.digest()
        self.assertEqual((text.count("60.0"), changes["tell"]), (1, True), text)
        self.assertIn("Not decided yet: 40 % lower in one session; ", text)
        self.assertIn(" It had recovered on 15 Oct.", text)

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
                                             "60.0 tokens per second, measured side by side, one night so far. It had recovered on 8 Oct.\n"), self.text)
        self.assertEqual([c["recovered"] for c in self.changes["cells"]], ["2026-10-08"])
        # taken back with 12 % of the loss left, by runs that overlap: the next fall is new, but the speed had not recovered
        self.results, self.week = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path))), 0
        text, changes = self.weeks_of_two((60.0,), (88.0, {}, {"each": [(70.0, 1000.0), (100.0, 1000.0), (102.0, 1000.0)]}), (60.0,))
        self.assertTrue(text.startswith("Slower: "), text)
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
        for speed in (60.0, 101.0):
            self.week += 1
            day = datetime.date(2026, 12, 2) + datetime.timedelta(days=7 * self.week)
            self.results.session(str(day), [("litert-lm-gpu", "v1.5.0", speed, 1000)], run=f"{self.week:04d}")
            text, changes = self.digest()
            self.assertIn(": nothing new (2 comparisons with earlier runs of the same version). When last measured side by side, on 16 December 2026: LiteRT-LM v1.5.0 "
                          "was 40 % slower in decode than v1.4.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 to 60.0 tokens per second, on 2 nights. "
                          f"Alone it read {'60.0' if speed == 60 else '101'} on {day.day} Dec.\n", text)
            self.assertNotRegex(text, "[Ss]till|[Nn]o longer|confirmed")
            self.assertEqual((changes["changed"], changes["tell"], changes["back"], [(c["metric"], c["now"]["day"], c["in_this_run"]) for c in changes["still"]]),
                             (False, False, [], [("decode_tps", "2026-12-16", False)]))
            page = self.page()
            self.assertIn('<a href="#changed">1 number was worse than v1.4.0 when last measured side by side</a>', page)
            self.assertIn("Worse when both versions last ran side by side, which this run did not measure: 1</summary>", page)
            self.assertRegex(page, rf">{speed:.3g}\.?0?</a>[^\n]*?<small>16 Dec: 40.% slower than v1\.4\.0</small>")
            self.assertIn("both ran side by side on that day, and this number is newer", page)
            self.assertNotRegex(page, "vs v1.4.0|[Ss]till worse")
            self.assertEqual(self.board(), ([], [], ""))
        text, changes = self.weeks_of_two((60.0,))      # a later run has both again
        self.assertIn("Still slower: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 ", text)
        self.assertEqual([c["in_this_run"] for c in changes["still"]], [True])

    def test_what_the_release_reads_alone_comes_from_the_same_answer(self):
        self.beside((300, 300), (300, 300), old={"later": 400}, new={"later": 280})
        for day, later, said in (("2026-12-09", 281, True), ("2026-12-16", None, False)):
            self.results.session(day, [("litert-lm-cpu", "v1.4.0", 20, speed, {"task": LONG, "cold": speed == 300}) for speed in (300, later) if speed], run=f"12{day[8:]}")
            text = self.digest()[0]
            self.assertIn("LiteRT-LM v1.4.0 was 30 % slower in prompt speed of the later answers than v1.3.0 with ", text)
            self.assertEqual("on 2 nights. Alone it read 281 on 9 Dec." in text, said, text)
            self.assertEqual("Alone" in text, said, "the first answer is another number")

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
        self.assertIn("o change is certain (", text)
        self.assertIn("300 with v1.3.0 (1 Dec), 210 tokens per second with v1.4.0 (1 Dec), 30 % lower; one night so far, ", text)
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

    def test_one_high_session_at_the_start_is_no_fall_of_the_later_ones(self):
        """The sessions after it read alike, and the one right before the last two is no higher than they are."""
        self.again(400)
        self.again(300, spread=0.4)         # its runs overlap those of the first session
        for prompt in (300, 299, 301):
            text, changes = self.again(prompt)
            self.assertEqual((changes["changed"], changes["tell"], changes["open"]), (False, False, []), text)

    def test_a_same_version_that_was_called_slower_and_is_back(self):
        self.again(400, 200, 200)
        self.assertIn("No longer lower: LiteRT-LM v0.21.0 prompt speed with Qwen 3 0.6B on the Galaxy S26 (cloud), CPU read 401 tokens per second; on 22 Oct it was "
                      "50 % lower.", self.again(401)[0])

    def test_a_higher_number_that_does_not_hold_is_taken_back(self):
        """Two versions of different days: what an earlier run called higher reads as before in this one."""
        self.results.weeks(["v1.4.0"] * 6 + ["v1.5.0"], **{"v1.5.0": (120.0, 1000.0)})
        self.assertEqual([c["direction"] for c in self.digest()[1]["cells"]], ["higher"])
        self.results.session("2026-11-19", [("litert-lm-gpu", "v1.5.0", 101.0, 1000)], run="0009")
        text, changes = self.digest()
        self.assertEqual((changes["cells"], [c["tell"] for c in changes["back"]]), ([], [False]), "a gain that is gone is no alarm")
        self.assertRegex(text, r"Not confirmed: the \d+ % rise of 12 Nov did not come back\. LiteRT-LM decode with .*: \d+\.?\d* with v1\.4\.0 \(5 Nov\), 101 tokens per second with v1\.5\.0 \(19 Nov\)\.")

    def test_a_number_on_the_same_side_as_before_is_no_longer_clearly_so(self):
        text, changes = self.weeks_of_two((100.0, {"memory": 800.0}), (100.0, {"memory": 800.0}), (100.0, {"memory": 880.0}))
        self.assertEqual(([c["metric"] for c in changes["back"]], changes["tell"]), (["mem_peak_mb"], False))
        self.assertIn("No longer clearly less memory: LiteRT-LM memory with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 900 with v1.4.0, 880 MB with v1.5.0; "
                      "on 16 Dec it needed 11 % less memory.", text)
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
            self.assertEqual("still worse" in self.page(), bool(listed))

    def test_the_second_night_answers_whoever_was_told_after_the_first(self):
        """Three weeks with the same slower release: told, confirmed, then named without a message."""
        text, changes = self.weeks_of_two((60.0,))
        self.assertTrue(text.startswith("Slower: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 "), text)
        self.assertIn("measured side by side, one night so far.\n", text)
        self.assertEqual((changes["changed"], changes["tell"], changes["still"]), (True, False, []))
        text, changes = self.weeks_of_two((60.0,))
        self.assertEqual(text, "Confirmed on a second night: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: "
                               "100 to 60.0 tokens per second, measured side by side, on 2 nights.\nLiteRT-LM v1.5.0 on Galaxy S26 (cloud), 16 December 2026: nothing "
                               "else is new (3 comparisons with an older version, 2 with earlier runs of the same version).\n")
        self.assertEqual((changes["changed"], changes["tell"], [(c["tell"], c["said"], c["times"]) for c in changes["still"]]),
                         (False, True, [(True, "40 % slower, confirmed on a second night", 2)]))
        page = self.page()
        self.assertIn('<p>Against older versions: <a href="#changed"><b>1 number worse, confirmed on a second night</b></a>; '
                      '<a href="#changed">nothing else is new</a>.</p>', page)
        self.assertLess(page.index("<h3>Confirmed on a second night: 1</h3>"), page.index("<b>Nothing else is new.</b>"))
        self.assertIn("measured side by side, on 2 nights; a change counts from 3\u00a0%</small>", page)
        self.assertNotRegex(text + page, "[Nn]othing changed|Still worse, as|not decided yet:|one night so far</small>")
        text, changes = self.weeks_of_two((60.0,))
        self.assertEqual((changes["changed"], changes["tell"], [(c["tell"], "said" in c) for c in changes["still"]]), (False, False, [(False, False)]))
        self.assertIn(": nothing new (3 comparisons with an older version, 2 with earlier runs of the same version). Still slower: ", text)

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
        self.assertTrue(first.startswith("Confirmed on a second night: LiteRT-LM v1.5.0 is 40 % slower in decode than v1.4.0 "), text)
        self.assertNotIn("Still", text)
        self.assertIn('Known before: <a href="#changed"><b>1 number worse, confirmed on a second night</b></a>.', self.page())

    def test_a_version_that_is_still_slower_is_still_named(self):
        for speed in (60.0, 60.0, 60.0):
            text, changes = self.weeks_of_two((speed,))
        self.assertEqual((changes["changed"], changes["cells"], changes["tell"], [(c["metric"], c["direction"], c["times"]) for c in changes["still"]]),
                         (False, [], False, [("decode_tps", "slower", 3)]))
        self.assertIn(": nothing new (3 comparisons with an older version, 2 with earlier runs of the same version). Still slower: LiteRT-LM v1.5.0 is 40 % slower in decode than "
                      "v1.4.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 to 60.0 tokens per second, measured side by side, on 3 nights.", text)
        page = self.page()
        self.assertIn('nothing new</a>. <a href="#changed">1 number is still worse than v1.4.0, as an earlier run said</a>.', page)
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
            self.assertIn('Against older versions: <a href="#changed">no change is certain</a>.', page)
            self.assertNotRegex(text + page, "[Nn]othing changed")
        self.assertIn("overlap in 2 of 3 sessions.", self.weeks_of_two((60.0,))[0])

    def test_sessions_that_do_not_agree_decide_nothing(self):
        self.assertEqual([c["direction"] for c in self.weeks_of_two((80.0,))[1]["cells"]], ["slower"])
        text, changes = self.weeks_of_two((120.0,))
        self.assertEqual((changes["cells"], changes["open"], [(c["said"], c["why_open"]) for c in changes["back"]]),
                         ([], [], [("the 20 % fall of 9 Dec did not come back", ["the 2 sessions do not agree"])]))
        self.assertIn("120 tokens per second with v1.5.0; the 2 sessions do not agree.", text)
        # the third one begins anew
        self.assertEqual([c["direction"] for c in self.weeks_of_two((120.0,))[1]["cells"]], ["faster"])

    def test_a_second_night_of_another_size(self):
        """Two nights of more than 3 % are a change, and the size of the first one stands beside it."""
        self.assertIn("is 6 % slower in decode than v1.4.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: 100 to 94.0 tokens per second, measured side by side, "
                      "on 2 nights. On 9 Dec it was 40 %.\n", self.weeks_of_two((60.0,), (94.0,))[0])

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
        self.assertIn('Against older versions: <a href="#changed">there is no older version to compare with yet</a>.', page)
        # a new version that reads the same: a release week says so too
        self.results.session("2026-12-09", [("litert-lm-gpu", "v1.4.0", 100, 1000), ("litert-lm-gpu", "v1.5.0", 100, 1000), self.theirs], run="0002")
        self.assertIn("). Nothing changed (3 comparisons with an older version).", self.digest()[0])
        # its file has a new name: nothing it could stand beside, whatever the other runtime has
        self.results.session("2026-12-16", [("litert-lm-gpu", "v1.5.0", 50, 500, {"source": ("org/Qwen3-0.6B", "another_int4.litertlm")}), self.theirs], run="0003")
        self.assertIn(f"N{none}.", self.digest()[0])
        self.assertIn(f"n{none}</a>.", self.page())
        # nothing ran
        name = "2026-12-23-cloud-week-m1q-36-android"
        os.makedirs(os.path.join(self.results.path, "raw", name, "app-path-android"))
        with open(os.path.join(self.results.path, "raw", name, "SESSION.json"), "w") as fh:
            json.dump({"schema": "cloud-week-session.v1", "run": "0004", "device": "m1q-36", "device_name": "Galaxy S26", "platform": "android",
                       "device_identifier": "SM-S942U1 (DDP m1q-36)", "started": "2026-12-23T09:00:00Z", "state": "failed", "rows_without_number": [
                           {"row": f"android litert-lm {self.head} backend=gpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "reason": "the phone was lost"}]}, fh)
        text = self.digest()[0]
        self.assertTrue(text.startswith(f"LiteRT-LM (no new number), 23 December 2026: n{none}. No number for 1 row: "), text)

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
        self.assertLess(page.index('<div class="board">'), page.index("Against older versions"))
        for target in re.findall(r'href="#([^"]+)"', board):
            self.assertIn(f' id="{target}"', page)
        heads = [html.unescape(re.sub(r"<[^>]+>", "", head)).strip() for head in re.findall(r"<h2>(.*?)</h2>", board)]
        return heads, re.findall(r'<li class="(\w+)">', board), html.unescape(board).replace("\u00a0", " ")

    def test_a_change_from_an_earlier_day_is_not_drawn_like_one_seen_side_by_side(self):
        self.results.weeks(["v0.20.0"] * 6 + ["v0.21.0"], **{"v0.21.0": (92.0, 1400.0)})
        heads, rows, board = self.board()
        self.assertEqual(heads, ["▼ LiteRT-LM speed down: 1", "▲ LiteRT-LM speed up: 1"])
        self.assertEqual(rows, ["between", "between"])
        for text in ("Galaxy S26 (cloud), GPU", "LiteRT-LM v0.20.0 → v0.21.0", "5 Nov", "12 Nov", "on another day", "width:90.2%"):
            self.assertIn(text, board)
        self.assertNotIn("swatch called", board)

    def test_one_number_below_several_older_versions_is_one_row(self):
        rows = [("litert-lm-gpu", f"v1.{n}.0", 100, 1000) for n in (1, 2, 3, 4)] + [("litert-lm-gpu", "v1.5.0", 70, 1000)]
        self.results.session("2026-12-23", rows, run="0001")
        heads, rows, board = self.board()
        self.assertEqual((heads[0], rows), ("▼ LiteRT-LM speed down: 1", ["called"]))
        self.assertIn("v1.4.0 → v1.5.0", board)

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
        for week, (version, held) in enumerate([("v0.20.0", 900.0)] * 6 + [("v0.21.0", 1400.0)]):
            self.results.session(str(datetime.date(2026, 10, 1) + datetime.timedelta(days=7 * week)), [("litert-lm-gpu", version, 100, 1000, {"memory": held})], run=f"{week + 1:04d}")
        self.assertIn("<b>1 number worse</b>, of memory, 0 better", self.page())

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

    def test_with_three_runtimes_the_memory_stands_in_a_table_of_its_own(self):
        def heads(page):
            return [re.findall(r'<th colspan="\d+" class="first left">(?:<a [^>]+>)?([^<]+)', table) for table in re.findall(r'<table class="wide">.*?</table>', page, re.S)]
        rows = [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)]
        self.results.session("2026-12-23", rows, run="0001")
        self.assertEqual(heads(self.page()), [["Decode", "Prompt speed", "First token", "Memory"]])
        self.results.session("2026-12-24", rows + [("executorch-vulkan", "v1.6.0", 60, 600)], run="0002")
        page = self.page()
        self.assertIn("thead a { overflow-wrap: normal; }", page)       # the head that is a link: "Mem / ory" on a phone's width
        self.assertEqual(heads(page), [["Decode", "Prompt speed"], ["First token", "Memory"]])
        self.assertEqual(page.count('<p class="soft">LiteRT-LM v0.21.0; ExecuTorch v1.6.0; llama.cpp b13500.</p>'), 1)

    def test_runs_two_fold_apart_stand_beside_their_number(self):
        stalled = {"each": [(0.5, 100.0), (0.9, 101.0), (0.4, 99.0)]}
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 1, 100, stalled), ("llama.cpp-gpu", "b13500", 13, 800)], run="0001")
        page = self.page()
        self.assertIn("runs 0.4 to 0.9", page)
        self.assertEqual(page.count("runs 0.4 to 0.9"), page.count(">0.5</"))     # beside every place the number stands
        self.assertNotIn("runs 99", page)

    def test_the_top_links_to_a_test_that_has_an_order(self):
        rows = [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 50, 500)]
        self.results.session("2026-12-23", rows, run="0001")
        self.assertNotIn("in these tests further down", self.page())
        self.results.session("2026-12-23", [(*row, {"task": "native-benchmark-20x128"}) for row in rows], run="0002", at="12:00", tag="chat")
        page = self.page()
        (link,) = re.findall(r'in these tests further down: <a href="#([^"]+)">Galaxy S26 \(cloud phone m1q-36\), GPU, 20 tokens in, 128 out</a>\.', page)
        self.assertIn(f'<details class="task" id="{link}">', page)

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
        (cell,) = changes["cells"]
        self.assertEqual((cell["runtime"], cell["direction"], cell["worse"]), ("llama.cpp", "higher", True))
        self.assertIn("Higher: llama.cpp decode with ", text)
        self.assertIn("50 % higher", text)
        self.assertIn("New versions: llama.cpp b13500 (before: b13000).", text)
        self.assertEqual([(g["rival"], g["metric"], g["was"], g["is"], g["grew"]) for g in changes["gaps"]],
                         [("llama.cpp", "decode_tps", "ahead", "behind", True)])
        self.assertIn("LiteRT-LM is now behind llama.cpp", self.page())

    def test_an_order_needs_files_of_equal_bits(self):
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800),
                                            ("executorch-vulkan", "v1.5.1", 200, 400)], run="0001")
        page = self.page()
        stand = page[page.index("Where LiteRT-LM stands"):page.index('<section id="changed">')]
        self.assertEqual(self.ranked(stand), (["100"], ["80.0"]))    # LiteRT-LM, not the 200 of a file with a label only
        self.assertIn("LiteRT-LM and ExecuTorch are not ranked:</p><ul><li><sup>1</sup> The files are not known to have the same bits; "
                      "each with its own file, ExecuTorch has the higher number.", stand)
        self.assertRegex(page, "<p>LiteRT-LM and ExecuTorch are not ranked for decode( and prompt speed)?: the files are not known to have the same bits[.;]")
        self.assertRegex(self.digest()[0], r"decode LiteRT-LM 100, ExecuTorch 200 and llama\.cpp 80\.0.*ExecuTorch not ranked: the files are not known to have the same bits")
        self.assertNotIn("higher number", self.digest()[0])     # the five lines say how runtimes stand: an order of own files says nothing there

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
        self.assertEqual(self.ranked(self.page().split('<section id="changed">')[0]), ([], []))
        self.assertIn("not ranked: not known to have run on the same phone of the lab", self.digest()[0])
        self.results.session("2026-12-24", [(*row, {"ddp": {"jobId": job}}) for row, job in zip(rows, ("one", "one"))], run="0002")
        self.assertEqual(self.ranked(self.page().split('<section id="changed">')[0]), (["40.0"], ["20.0"]))

    def test_two_builds_under_one_version_are_one_number(self):
        """The judge has to see both: with another set of runs on the other side they have no order."""
        self.results.session("2026-12-20", [("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0001")
        self.results.session("2026-12-21", [("llama.cpp-gpu", "b13500", 50, 500, {"build": build}) for build in "yz"], run="0001")
        self.assertIn("not ranked: the runs of one side are not all of one build", self.digest()[0])
        self.assertEqual(self.ranked(self.page()), ([], []))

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

    def test_a_faster_runtime_that_is_not_ranked_is_named(self):
        """Counted cases stand for the files of the same bits only; a higher number of another file is told beside the count."""
        faster = ("executorch-vulkan", "v1.5.1", 200, 400)
        for phone in self.phones:
            self.results.session("2026-12-23", [self.ours, self.theirs, faster], run="0001", **phone)
        count = "in 3 cases (model and processor): decode faster in 3; prompt speed not ranked in 3."
        beside = " ExecuTorch's decode number is higher in 3 of them, but it is not ranked: the files are not known to have the same bits."
        self.assertIn(f"LiteRT-LM against the fastest other runtime with a file of the same bits {count}{beside}", self.digest()[0])
        self.assertIn(f"LiteRT-LM against the fastest other runtime with a file of the same bits {count}", self.page())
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
                ([self.ours, timed, timed], "decode LiteRT-LM 3; prompt speed LiteRT-LM 2, not ranked in 1. " + case + "prompt speed LiteRT-LM 1,000 and llama.cpp "
                                            "800 tokens per second, LiteRT-LM not ranked: its first output token was not timed."),
                ([loop, timed, timed], "decode LiteRT-LM 2, not ranked in 1; prompt speed LiteRT-LM 2, not ranked in 1. " + case + "decode LiteRT-LM 100 and "
                                       "llama.cpp 80.0 tokens per second, LiteRT-LM not ranked: the reply repeats itself. " + case + "prompt speed LiteRT-LM "
                                       "1,000 and llama.cpp 800 tokens per second, LiteRT-LM not ranked: the reply repeats itself."),
                ([lower] * 3, "decode LiteRT-LM 3; prompt speed llama.cpp 3. ")):       # a lower one is in nobody's way
            self.fresh()
            for mine, phone in zip(ours, self.phones):
                self.results.session("2026-12-23", [mine, self.theirs, self.third], run="0001", **phone)
            text = self.digest()[0]
            self.assertIn(f"the fastest runtime among files of the same bits in 3 cases (model and processor): {words}", text)
            self.assertEqual(text.count("not ranked: "), words.count("not ranked: "))
            self.assertIn(words.strip(), html.unescape(self.page()))

    def test_the_count_above_a_table_names_nobody_beside_a_higher_number_in_no_order(self):
        rows = []
        for model in ("One-1B", "Two-2B"):
            self.same_bits((f"litert-community/{model}", f"{model}_int4.litertlm"), (f"ggml-org/{model}-GGUF", f"{model}-Q4_0.gguf"))
            rows += [(*row, {"model": model}) for row in (self.ours, self.theirs, self.third)]
        for run, day in enumerate(("2026-12-16", "2026-12-23")):
            self.results.session(day, rows, run=f"000{run}")
        self.subject = ()
        page = self.page()
        self.assertIn("<p>The fastest runtime among files of the same bits, 2 models: decode LiteRT-LM on 2; prompt speed not ranked on 2.</p>", page)
        # nor does the legend of the charts, which show the highest number and not the fastest runtime
        self.assertIn("Each chart shows the runtime with the highest decode number and, of the other runtimes in the last run, ", page)

    def test_an_order_without_a_fastest_one_is_not_denied(self):
        """Two are as fast as each other and the third is behind both: "the runtimes cannot be ranked" would be wrong."""
        self.same_bits(FILES["onnxruntime"][:2])
        for phone in self.phones:
            self.results.session("2026-12-23", [self.ours, (*self.theirs[:2], 101, 1000), self.third], run="0001", **phone)
        why = "in any of 3 cases (model and processor), most often for this reason: "
        self.subject = ()
        text = self.digest()[0]
        self.assertIn(f"With 1,024 tokens in, 256 tokens out, no runtime can be called the fastest {why}", text)
        self.assertIn(" LiteRT-LM has the highest prompt speed number in 3 of them, but it is not ranked: its first output token was not timed.", text)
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
                        (78, 1000): "LiteRT-LM is ahead of llama.cpp in prompt speed (1,000 to 800 tokens per second); decode llama.cpp 80.0 and LiteRT-LM 78.0 (no clear difference)",
                        (78, 600): "llama.cpp is ahead of LiteRT-LM in prompt speed (800 to 600 tokens per second); decode llama.cpp 80.0 and LiteRT-LM 78.0 (no clear difference)"}
        for ours, words in (
                ((100, 1000, step), "LiteRT-LM is ahead of llama.cpp in decode (100 to 80.0 tokens per second) and prompt speed (1,000 to 800)"),
                ((60, 600, step), "LiteRT-LM is behind llama.cpp in decode (60.0 to 80.0 tokens per second) and prompt speed (600 to 800)"),
                ((100, 600, step), "LiteRT-LM is ahead of llama.cpp in decode (100 to 80.0 tokens per second) and behind in prompt speed (600 to 800)"),
                ((78, 1000, step), "LiteRT-LM is ahead of llama.cpp in prompt speed (1,000 to 800 tokens per second); "
                                   "decode LiteRT-LM 78.0 and llama.cpp 80.0 (no clear difference)"),
                ((78, 600, step), "LiteRT-LM is behind llama.cpp in prompt speed (600 to 800 tokens per second); "
                                  "decode LiteRT-LM 78.0 and llama.cpp 80.0 (no clear difference)"),
                ((100, 1000, {}), "LiteRT-LM is ahead of llama.cpp in decode (100 to 80.0 tokens per second); "
                                  "prompt speed LiteRT-LM 1,000 and llama.cpp 800 (not ranked: LiteRT-LM's first output token was not timed)"),
                # shown higher, and behind by the clock that the order reads
                ((100, 840, {"first_step": 300}), "LiteRT-LM is ahead of llama.cpp in decode (100 to 80.0 tokens per second) and behind in prompt speed (840 to 800); "
                                                  "the order counts the first output token too, which LiteRT-LM's prompt speed leaves out")):
            for self.subject in ((), ("--subject", "litert-lm")):
                self.fresh()
                self.results.session("2026-12-23", [(*self.ours[:2], *ours), self.theirs], run="0001")
                said = words if self.subject else from_no_side.get(ours[:2], words)
                self.assertIn(f"With 1,024 tokens in, 256 tokens out: {case}{said}. There is no older version", self.digest()[0])
                self.assertIn(f"{case}{said}.</p>", html.unescape(self.page()))
        # two cases: a list on the page, with the same words
        self.fresh()
        self.results.session("2026-12-23", [(*self.ours, step), self.theirs, ("litert-lm-cpu", "v0.21.0", 20, 100), ("llama.cpp", "b13500", 40, 400)], run="0001")
        text, page = self.digest()[0], html.unescape(self.page())
        said = f"{case}LiteRT-LM is ahead of llama.cpp in decode (100 to 80.0 tokens per second) and prompt speed (1,000 to 800)."
        self.assertIn(said, text)
        self.assertIn(f"<li>{said}</li>", page)

    def test_three_runtimes_and_who_is_ahead_of_whom(self):
        self.same_bits(FILES["onnxruntime"][:2])
        step, unknown = {"first_step": 1}, ("executorch-vulkan", "v1.5.1", 200, 400)
        for rows, words in (
                ([(*self.ours, step), self.theirs, self.third], "LiteRT-LM is ahead of llama.cpp and ONNX Runtime in decode (100 to 80.0 and 50.0 tokens per second) "
                                                                "and prompt speed (1,000 to 800 and 400)."),
                ([(*self.ours[:2], 60, 600, step), self.theirs, self.third], "decode LiteRT-LM 60.0, llama.cpp 80.0 and ONNX Runtime 50.0 tokens per second, prompt speed 600, "
                                                                             "800 and 400; LiteRT-LM is ahead of ONNX Runtime and behind llama.cpp."),
                ([(*self.ours, step), self.theirs, unknown], "decode LiteRT-LM 100, ExecuTorch 200 and llama.cpp 80.0 tokens per second, prompt speed 1,000, 400 and 800; "
                                                             "LiteRT-LM is ahead of llama.cpp; ExecuTorch not ranked: the files are not known to have the same bits."),
                # the one it is about is in no order, the two others are
                ([(*self.ours, {"first_step": 1, "protocolFlags": ["text-repetition-loop"]}), self.theirs, self.third],
                 "decode LiteRT-LM 100, llama.cpp 80.0 and ONNX Runtime 50.0 tokens per second, prompt speed 1,000, 800 and 400; LiteRT-LM not ranked: "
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
        self.assertIn("decode LiteRT-LM 100 and llama.cpp 88.0 tokens per second (no clear difference), prompt speed", self.digest()[0])
        self.results.session("2026-12-30", [(*self.ours, wide), ("llama.cpp-gpu", "b13600", 88, 880, wide), ("executorch-vulkan", "v1.5.1", 50, 500)], run="0002")
        self.assertIn("(no clear difference to llama.cpp; ExecuTorch not ranked: the files are not known to have the same bits)", self.digest()[0])
    def test_two_context_sizes_are_two_rows(self):
        """Each beside the other runtime's number with the same size, and named with it."""
        self.results.session("2026-12-23", [(arm, version, speed + (30 if size > 2048 else 0), 1000, {"contextTokens": size}) for size in (8192, 2048)
                                            for arm, version, speed in (("litert-lm-gpu", "v0.21.0", 100), ("llama.cpp-gpu", "b13368", 50))], run="0001")
        import records
        (rows,) = news.compute(records.read(self.results.path), "LiteRT-LM")["tables"].values()
        self.assertEqual([(row["label"], {rt: round(line["current"]["decode_tps"]) for rt, line in row["cells"].items()}) for row in rows],
                         [("4-bit, context of 2,048 tokens", {"LiteRT-LM": 100, "llama.cpp": 50}),
                          ("4-bit, context of 8,192 tokens", {"LiteRT-LM": 130, "llama.cpp": 80})])
        self.assertIn("context of 8,192 tokens", self.page())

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
        self.assertIn("LiteRT-LM and llama.cpp are not ranked for decode: the CPU clock at the start was not the same in all runs "
                      "(LiteRT-LM began at 72 % of the maximum, llama.cpp at 47 %); for prompt speed: ", page)
        self.assertEqual(page.count("Before 3 of 3 counted runs the phone was still too warm for its usual CPU clock when the wait of up to two minutes ended. One program times the prompt, "
                                    "and a second one right after it the reply: in 3 of 3 counted runs the second began with the CPU clock up to 34 % lower."), 1)
        self.assertRegex(self.digest()[0], r"not ranked: the CPU clock at the start was not the same in all runs[;.]")

    def test_no_order_on_a_phone_cpu_between_two_sittings(self):
        self.results.session("2026-12-24", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        self.results.session("2026-12-24", [("llama.cpp", "b13500", 40, 50)], run="0001", tag="later")
        self.assertIn("not ranked: measured in different sessions", self.digest()[0])
        self.assertIn("LiteRT-LM and llama.cpp are not ranked:", self.page())

    def test_a_pair_has_the_answer_of_the_judge(self):
        """Every pair of the first tables against render_leaderboard.order on the same records: green and red where it names a
        runtime, no colour anywhere else; and a note exactly where it may name none."""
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
        rows, seen = records.read(self.results.path).rows, 0
        for processor, tables in zip(("cpu", "gpu"), re.split(r"<h3>", page)[1:]):
            for metric, table in zip(("decode_tps", "prefill_tps"), re.findall(r"<table class=\"small\">.*?</table>", tables, re.S)):
                for model, ours, theirs in re.findall(r'<th scope="row"><a [^>]*>([\w-]+)</a>.*?</th><td(.*?)</td><td(.*?)</td>', table, re.S):
                    arms = ("litert-lm-cpu", "llama.cpp") if processor == "cpu" else ("litert-lm-gpu", "llama.cpp-gpu")
                    sides = [(arm, judge.arm_row([r for r in rows if r["runtime"] == arm and model in r["model_id"]])) for arm in arms]
                    got = judge.order("android", HEAD, *sides, metric, 1)
                    want = {(0, judge.SAME_BITS): ("best", "worst"), (1, judge.SAME_BITS): ("worst", "best")}.get(got, ("", ""))
                    shown = tuple((re.match(r' class="(\w+)"', cell) or [None, ""])[1] for cell in (ours, theirs))
                    self.assertEqual(shown, want, (model, metric, got))
                    self.assertEqual("<sup>" in theirs, bool(judge.not_ranked("android", HEAD, *sides, metric, 1)), (model, metric))
                    seen += 1
        self.assertEqual(seen, 14)
        colours = re.findall(r'<td class="(best|worst)">', page)
        self.assertEqual(colours.count("best"), colours.count("worst"))
        self.assertGreaterEqual(colours.count("best"), 2)       # Ahead-1B and Turns-5B in decode; the prompt speeds as the judge has it

    def test_every_reason_of_the_judge_is_told_in_plain_words(self):
        """What the judge says to those who know the bench: a sitting, a launch, a pass."""
        import inspect
        import words
        source = "".join(inspect.getsource(f) for f in (judge.unlike, judge._phone_cpu_unlike, judge._cores_and_threads, judge._blocked, judge.held_back, judge._own_files, judge.not_ranked, judge._asked))
        bench_words = r"sitting|launch|\bpass(es)?\b|direction|heat state|kind of number"
        phrases = {re.sub(r"\{[^}]*\}", "3", p) for p in re.findall(r'"([a-z][^"]{14,})"', source)}
        # without the words of one side, which the page does not show, and a part of the two notes below
        phrases = {p for p in phrases if re.search(bench_words, p)} - {"one counted pass", "the launches of one side"}
        phrases |= {note.replace("these launches", "the launches of one side") for note in (judge.CEILING_NOTE, judge.CACHE_NOTE, judge.LOGIN_NOTE)}
        self.assertGreater(len(phrases), 10)
        for phrase in sorted(phrases):
            self.assertNotRegex(words.shorter(phrase), bench_words)
        self.assertEqual(words.shorter("one side has fewer than 2 counted passes"), "fewer than 2 runs on one side")
        self.assertEqual(words.shorter("one side has fewer than 3 launches"), "fewer than 3 runs on one side")
        self.assertEqual(words.shorter("other programs ran beside a launch (1.2 cores), and a lead of 10 % or less beside them proves nothing"),
                         "other programs were busy beside a run, and a lead of 10 % or less beside them proves nothing")
        # without the words of each side it is true of every pair of states, not of a first run and a later one only
        self.assertEqual(words.shorter("not timed in the same state"), "timed at different points after the start of the program")

    def test_a_table_holds_the_versions_its_title_names(self):
        """The first table must not open with a pair of October under a title with the versions of December."""
        big, mid = {"model": "Big-2B"}, {"model": "Mid-1B"}
        self.results.session("2026-10-05", [("litert-lm-cpu", "v0.16.0", 31, 72, big), ("llama.cpp", "b11000", 25, 50, big), ("llama.cpp", "b11000", 26, 52, mid)], run="0001")
        self.results.session("2026-12-22", [("litert-lm-cpu", "v0.21.0", 60, 360), ("llama.cpp", "b13500", 36, 100), ("litert-lm-cpu", "v0.21.0", 44, 340, mid)], run="0002")
        page = self.page()
        stand = page.split("<h2>Where LiteRT-LM stands</h2>")[1].split("</section>")[0]
        first, older = stand.split("<summary>2 more models with a number of another version</summary>")
        for words, new in (("v0.21.0", True), ("b13500", True), ("Qwen 3 0.6B", True), ("v0.16.0", False), ("b11000", False), ("Big-2B", False), ("Mid-1B", False)):
            self.assertEqual(words in first, new, words)
        for words in ("Big-2B", "v0.16.0, 5 Oct", "b11000, 5 Oct", "Mid-1B", "v0.21.0, 22 Dec"):
            self.assertIn(words, older)
        # the same below: the newest versions, with a word about the one that only an older version has, then the older ones
        fresh, older = page.split("<b>Other versions.</b>", 1)
        fresh = fresh.rsplit("</h3>", 1)[-1]
        self.assertNotIn("v0.16.0", fresh)
        self.assertIn("only another version was measured with this model (b11000, 5 Oct); it stands under Other versions.", page)
        self.assertRegex(older, r"31\.0.{0,60}v0\.16\.0.{0,20}5 Oct")      # each number with its version and day
        self.assertIn("decode LiteRT-LM 60.0 and llama.cpp 36.0", self.digest()[0])

    def test_a_note_about_the_folder_stands_at_the_head_of_the_page(self):
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        self.assertNotIn("made by hand", self.page())
        with open(os.path.join(self.results.path, "page-note.txt"), "w") as fh:
            fh.write("Not here: runs <of> 15 December,\nmade by hand.\n")
        page = self.page()
        self.assertIn("<p>Not here: runs &lt;of&gt; 15 December, made by hand.</p>", page)
        self.assertLess(page.index("made by hand"), page.index("<h2>"))

    def test_the_memory_column_and_the_foot_say_where_the_words_are_explained(self):
        self.results.session("2026-12-23", [self.ours, self.theirs], run="0001")
        page = self.page()
        memory = '<a href="https://github.com/john-rocky/edge-llm-bench/blob/main/methodology/memory.md#peak-memory">Memory</a>'
        heads = re.findall(r"<th[^>]*>(?:(?!</th>).)*Memory(?:(?!</th>).)*<small>(?:(?!</th>).)*</th>", page)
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
        self.assertIn("<h2>Which runtime is the fastest</h2>", page)
        self.assertNotIn('class="ours"', page)
        self.assertNotIn("Where LiteRT-LM stands", page)
        stand = page[page.index("<h2>Which"):page.index('<section id="changed">')]
        self.assertEqual(self.ranked(stand), (["100"], ["80.0"]))
        self.assertIn("LiteRT-LM and llama.cpp on Galaxy S26 (cloud)", self.digest()[0])
        # the other one is ahead after its new version: both changes are told, each for the runtime itself
        self.results.session("2026-12-23", [*rows, ("llama.cpp-gpu", "b13700", 130, 1200)], run="0002")
        text, changes = self.digest()
        self.assertEqual([(c["runtime"], c["direction"], c["worse"]) for c in changes["cells"]], [("llama.cpp", "faster", False)])
        self.assertEqual([(g["runtime"], g["rival"], g["was"], g["is"]) for g in changes["gaps"]], [("llama.cpp", "LiteRT-LM", "behind", "ahead")])
        self.assertIsNone(changes["subject"])
        self.assertIn("New versions: llama.cpp b13700 (before: b13500).", text)

    def test_without_a_subject_a_second_setting_stands_for_itself(self):
        """The default setting is named and ranked too, also where another setting of the same runtime is the fastest."""
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 400), ("litert-lm-cpu-xnnpack", "v0.21.0", 120, 400),
                                            ("llama.cpp", "b13500", 40, 400)], run="0001")
        self.subject = ()
        self.assertIn("decode llama.cpp 40.0, LiteRT-LM (XNNPACK) 120 and LiteRT-LM 20.0", self.digest()[0])
        self.run_command("page")
        with open(os.path.join(self.results.path, "page", "index.html")) as fh:
            self.assertEqual(self.ranked(fh.read()), (["120"], ["20.0"]))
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
        self.assertIn("<h3>Not decided yet, a second night is missing: 1</h3>", self.page())
        text, changes = self.beside((300, 210))
        self.assertTrue(text.startswith("Slower: LiteRT-LM v1.4.0 is 30 % slower in prompt speed of the first answer after the start than v1.3.0 with Qwen 3 0.6B "
                                        "on the Galaxy S26 (cloud), CPU (a long text): 300 to 210 tokens per second, measured side by side, on 2 nights.\n"), text)
        self.assertEqual((self.called(changes), changes["tell"], changes["open"]), ([("prefill_tps", "slower", -30.0, "first")], False, []))
        page = self.page()
        self.assertIn("<small>Prompt speed of the first answer after the start, measured side by side, on 2 nights; a change counts from 3\u00a0%</small>", page)
        self.assertRegex(page, "30.% vs v1.3.0, the first answer after the start</small>")

    def test_what_is_no_fall_of_the_first_answer(self):
        for _ in range(2):
            text, changes = self.beside((300, 300))
            self.assertEqual((changes["cells"], changes["open"], changes["back"], changes["tell"]), ([], [], [], False))
        self.assertIn(": nothing changed (", text)
        # the third night alone shows it, against the older version and against the two nights before
        changes = self.beside((300, 210))[1]
        self.assertEqual((changes["cells"], self.waiting(changes)), ([], [("prefill_tps", -30.0, False, "the runs of the two versions overlap in 2 of 3 sessions"),
                                                                          ("prefill_tps", -30.0, False, "1 session so far", news.FIRST_ANSWERS)]))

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
        self.assertEqual((changes["cells"], changes["tell"], self.waiting(changes)), ([], False, [("prefill_tps", 30.0, False, news.changed.FIRST_WORDS)]))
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
        self.assertIn('<a href="#changed">nothing changed except first answers</a>', page)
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
                ("the later answers fell too", 20.0, 210, 210, 180), ("the later answers fell by little", 20.0, 210, 210, 230),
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
        self.assertIn(">210</a>", page)      # the table keeps the first answer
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
        days = [("v1.3.0", 300 + n % 3) for n in range(6)] + [("v1.4.0", 200)]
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
        self.assertEqual(self.between_days([100, 101, 100, 99, 100, 101, 100], 80), ([("lower", -20.0)], []))
        self.assertIn('fill="var(--bad)"', self.page())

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

    def test_a_short_question_has_no_prompt_speed_to_compare(self):
        """On a Mac or an iPhone it is no first answer, so that rule does not keep it out."""
        with unittest.mock.patch.object(news, "first_full_pass", lambda *_: False):
            for task, found in (("short-chat", 0), (LONG, 1)):
                self.results.session(f"2026-12-{16 + found}", [("litert-lm-gpu", version, 100, prompt, {"task": task, "cold": True})
                                                               for version, prompt in (("v0.20.0", 1000), ("v0.21.0", 300))], run=f"{16 + found:04d}")
                changes = self.digest()[1]
                self.assertEqual(([c["metric"] for c in changes["cells"]], changes["open"]), (["prefill_tps"] * found, []), task)

    def test_the_runs_table_holds_every_run_behind_the_memory(self):
        """The first run of a process has its own kind of speed and stays out of it; its memory counts."""
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 50, 500, {"cold": True, "memory": 1200.0}),
                                            ("litert-lm-gpu", "v0.21.0", 100, 1000, {"memory": 900.0})], run="0001")
        page = self.page()
        table = page[page.index('<table class="log">'):]
        table = table[:table.index("</table>")]
        rows = [re.findall(r"<td>([^<]*)</td>", tr) for tr in re.findall(r"<tr>(.*?)</tr>", table)[1:]]
        self.assertEqual([row[1:] for row in rows if row[1] == "—"], [["—", "—", "—", "1,200"]] * 3)
        self.assertEqual([row[4] for row in rows if row[1] != "—"], ["900"] * 3)
        self.assertRegex(page, r'<a href="#[^"]*">1,050</a>')       # the middle value of all six
        self.assertIn("3\u00a0runs counted of 6.", page)
        self.assertIn("A run with memory only:", page)

    def memory_cells(self, page):
        """The memory of every row, in the wide table and in the narrow cards: the cell's own number and the line under it."""
        text = re.sub(r"<sup>.*?</sup>", "", page)
        return [re.findall(r"<td[^>]*>(?:<a [^>]*>)?([\d,—]+)(?:</a>)?<small[^>]*>(GPU [^<]*)</small></td>", table)
                for table in re.findall(r'<table class="wide">.*?</table>|<div class="card"><h4>.*?</table>', text, re.S)]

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
        self.assertIn("The two numbers are never added: for most of the run 80 % of what the GPU held was already in the program\'s number.", html.unescape(page))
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
            rows = [{**dict.fromkeys(DEVICE_FIELDS + ["_build", "_sha256", "_unit"], ""), **dict(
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
        self.assertIn("No number for 1 row: llama.cpp with Qwen 3 1.7B on the Galaxy S26 (cloud), GPU: the phone was lost.", text)
        self.assertNotIn("27B", self.page())

    def test_two_spellings_of_one_version_are_named_alike_every_time(self):
        self.results.session("2026-12-23", [("litert-lm-npu", "0.21.0", 40, 400), ("litert-lm-gpu", "v0.21.0", 100, 1000)], run="0001")
        self.assertTrue(self.digest()[0].startswith("LiteRT-LM v0.21.0 on "))

    def test_a_subject_without_a_number_is_no_error(self):
        self.results.session("2026-12-23", [("llama.cpp-gpu", "b13500", 80, 800)], run="0001")
        self.assertIn("LiteRT-LM (no new number), 23 December 2026", self.digest()[0])
        self.page()

    # ---------------------------------------------------------------- folders with little or bad content

    def test_one_session(self):
        rows = [("litert-lm-cpu", "v0.21.0", 20, 100), ("llama.cpp", "b13500", 25, 50), ("litert-lm-gpu", "v0.21.0", 30, 900), ("llama.cpp-gpu", "b13500", 20, 300)]
        self.results.session("2026-12-23", rows, run="0001", tag="first")
        page = self.page()
        self.assertIn("Galaxy S26 (cloud phone m1q-36), CPU", page)
        self.assertIn("System: Android 16.", page)
        self.assertIn("./litert-lm-cpu --fixture", page)
        text, changes = self.digest()
        self.assertEqual((len(text.splitlines()), changes["changed"], changes["run"]), (1, False, "0001"))
        self.assertIn("no older version", text)

    def test_a_reply_that_repeats_itself_takes_its_number_out_of_the_order(self):
        loop, words = {"protocolFlags": ["text-repetition-loop"]}, "<small>the reply repeats itself</small>"
        for day, (mine, theirs) in enumerate((({}, {}), (loop, {}), ({}, loop), (loop, loop)), 20):
            with self.subTest(mine=mine, theirs=theirs):
                results = Results(tempfile.mkdtemp(dir=os.path.dirname(self.results.path)))
                self.results = results
                results.session(f"2026-12-{day}", [("litert-lm-gpu", "v0.21.0", 20, 100, mine), ("llama.cpp-gpu", "b13500", 25, 50, theirs)], run="0001")
                page = self.page()
                first = page.split("<table")[1].split("</table>")[0]
                self.assertIn(">20.0<", first)      # the numbers stand
                self.assertIn(">25.0<", first)
                self.assertEqual(first.count(words), sum(map(bool, (mine, theirs))))
                alike = bool(mine) == bool(theirs)       # where every runtime repeats itself the model does it, and the order stands
                self.assertEqual(sorted(re.findall(r"class=\"[^\"]*(best|worst)\"", first)), ["best", "worst"] if alike else [])
                self.assertEqual("a reply repeats itself or does not address the question" in page, not alike)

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
        self.assertIn("3 numbers: the task is run in another way.", self.digest()[0])

    def test_an_earlier_number_keeps_the_words_on_its_reply(self):
        self.results.session("2026-12-16", [("litert-lm-gpu", "v0.21.0", 19, 100, {"protocolFlags": ["text-repetition-loop"]})], run="0001")
        self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 20, 100)], run="0002")
        page = self.page()
        earlier = page.split("All measurements of this file:")[1].split("</table>")[0].split("<tr>")
        self.assertEqual(["the reply repeats itself" in row for row in earlier if ">19.0<" in row or ">20.0<" in row], [False, True])
        # the table, the chart, and why the newest number is compared with nothing; not the newest number itself
        self.assertEqual((page.count("the reply repeats itself"), page.count(": in the run of 16 Dec, the reply repeats itself. 2 numbers: ")), (3, 1))

    def test_a_lab_phone_that_holds_its_clock_down_has_numbers(self):
        """Its CPU runs count, with the mark and the fall; on a phone of one's own the 15 % line leaves them out."""
        held = {"start_mhz": 2600.0, "protocolFlags": ["cpu-capped", "cpu-capped-at-start"], "cpusAllowedList": "0-5"}
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100, held), ("llama.cpp", "b13500", 25, 50, held)], run="0001")
        stand = self.page().split('<section id="changed">')[0]
        self.assertIn('<td class="worst">20.0 <span class="cap">◇ 28 %</span>', stand)      # held alike on both sides: an order
        self.assertIn('<td class="best">25.0 <span class="cap">◇ 28 %</span>', stand)
        self.assertIn('<td>50.0<sup>1</sup> <span class="cap">◇ 28 %</span>', stand)         # the prompt speeds have none
        self.assertIn("CPU (clock up to 28 % down): LiteRT-LM is behind llama.cpp in decode (20.0 to 25.0 tokens per second); ", self.digest()[0])

    def test_a_run_past_the_clock_line_is_held_against_nothing(self):
        """A short question on a phone of one's own: the session before has a number, and all runs of the last one had a clock that is too far down to count."""
        held, chat, own = {"start_mhz": 2600.0, "protocolFlags": ["cpu-capped"], "cpusAllowedList": "0-5"}, {"task": "short-chat", "cold": True}, {"ddp": None}
        self.results.session("2026-12-16", [("litert-lm-cpu", "v0.21.0", 20, 100, chat), ("llama.cpp", "b13500", 25, 50, chat)], phone=own)
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100, {**chat, **held}), ("llama.cpp", "b13500", 25, 50, chat)], phone=own)
        self.assertIn("LiteRT-LM (no new number), 23 December 2026: no number of LiteRT-LM could be compared with an earlier one.", self.digest()[0])
        self.assertIn("Qwen 3 0.6B", self.page())

    def test_one_runtime_only(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001")
        self.assertNotIn("Where LiteRT-LM stands", self.page())
        none = "With 1,024 tokens in, 256 tokens out, the last run has no number of LiteRT-LM that stands beside another runtime's."
        self.assertIn(none, self.digest()[0])
        # an older run has both: the sentence speaks of the last run, and the table still shows the two
        self.results.session("2026-12-09", [("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)], run="0000")
        self.assertIn(none, self.digest()[0])
        page = self.page()
        self.assertIn("Where LiteRT-LM stands", page)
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

    def test_rows_without_a_number_are_named_with_the_reason(self):
        missing = [{"row": "android litert-lm litert-community/Other-1B native-benchmark-1024x256 backend=gpu file=x.litertlm", "reason": "the phone was lost"}]
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 20, 100)], run="0001", rows_without_number=missing)
        self.assertIn("The phone was lost.", self.page())
        self.assertIn("No number for 1 row: LiteRT-LM with Other-1B on the Galaxy S26 (cloud), GPU: the phone was lost.", self.digest()[0])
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
                          f"No number for 1 row: LiteRT-LM with {shown} on the Galaxy S26 (cloud), CPU{' (a long text)' if task else ''}: {why}.", text)
            self.assertEqual([(m["model"], m["file"]) for m in changes["without_number"]], [(shown, file)])
            self.assertIn(f"<tr><td>{shown}<small>", self.page())

    ours, theirs = ("litert-lm-gpu", "v0.21.0", 100, 1000), ("llama.cpp-gpu", "b13500", 80, 800)

    def test_two_files_of_one_model_that_both_gave_no_number_are_two_rows(self):
        head, lost, over = "android litert-lm litert-community/Qwen3.5-0.8B native-benchmark-1024x256 backend=cpu", "the phone was lost", "over the limit of 30 dollars"
        where, both = "on the Galaxy S26 (cloud)", ("Qwen 3.5 0.8B 8-bit", "Qwen 3.5 0.8B 4-bit")
        for n, (end, whys, *said) in enumerate((
                ("", (lost, lost), f"No number for 2 rows: LiteRT-LM with {both[0]} {where}, CPU: {lost}, and 1 more."),
                ("", (lost, over), f"No number for 1 row: LiteRT-LM with {both[0]} {where}, CPU: {lost}.", f"{over}: {both[1]} {where}."),
                ("", (over, over), f"Not measured in the last run, {over}: {both[0]} {where}, {both[1]} {where}."),
                (" turns=qwen-own", (lost, lost), f"No number for 2 rows: LiteRT-LM with {both[0]} {where}, CPU: {lost}, and 1 more."),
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
            f"Qwen 3 0.6B {self.where(page)} LiteRT-LM v0.22.0 1 row {why}.",
            f"Qwen 3 0.6B {self.where(page)}, with each runtime's own file LiteRT-LM 1 row {why}."])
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
        top, table = page.split('<section id="changed">')[0], page.split('<section id="not-measured">')[1]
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

    def test_the_reason_of_the_list_stands_in_the_cell(self):
        """The list has one row with exclude= for a runtime without a file: its reason holds for every processor and task of the model."""
        self.results.session("2026-12-23", [(*side, {"model": model}) for model in ("Tiny-1B", "Other-1B") for side in (self.ours, self.theirs)
                                            if (model, side) != ("Other-1B", self.theirs)], run="0001", rows_without_number=[
            {"row": "android llama.cpp example/Other-1B native-benchmark-1024x256 exclude=its-file-is-over-the-size-this-run-takes turns=other-1b",
             "reason": "its file is over the size this run takes"}])
        page = self.page()
        self.assertIn("llama.cpp: its file is over the size this run takes.", page)
        self.assertNotIn("No run of llama.cpp with this model", page)
        self.assertNotIn("over the size", self.digest()[0], "the short text does not repeat it every week")
        self.assertNotIn("LiteRT-LM: its file is over the size", page)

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
            self.assertIn("No number for 1 row: llama.cpp", text)

    def test_a_row_that_the_list_leaves_out_is_not_one_that_is_gone(self):
        """The sitting has its own copy of the list, with a row that was never to be run."""
        ours = "android litert-lm litert-community/Qwen3-0.6B native-benchmark-1024x256 backend=gpu file=Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm"
        why = "no public file with the same bits"
        note = "android llama.cpp ggml-org/Qwen3-0.6B-GGUF native-benchmark-1024x256 backend=gpu exclude=" + why.replace(" ", "-")
        for run, said in enumerate(([], [{"row": note, "reason": why}]), 1):
            name = self.results.session(f"2026-12-{run + 8:02d}", [self.ours], run=f"{run:04d}", list={"file": "week.cells"}, rows_without_number=said)
            self.note(name, "list.cells", ours, note)
            self.assertEqual([(m["reason"], m["never"]) for m in self.digest()[1]["without_number"]], [(why, True) for _ in said])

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
        self.assertIn(f"nothing changed (2 comparisons with earlier runs of the same version). No number for 1 row: llama.cpp with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: {listed}.", self.digest()[0])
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
        self.assertIn(f"No number for 5 rows: LiteRT-LM v0.22.0 with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: {crash}, and 4 more.", self.digest()[0])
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
        import types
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
        for day, (rest, why) in enumerate((("rc=139", "the runtime stopped with an error (exit code 139)"), ("rc=5", "a run of it ended with an error (exit code 5)"),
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
        self.assertRegex(self.digest()[0], r"No change is certain\. Cannot tell for 3 numbers of LiteRT-LM v1\.5\.0 with .*: 3 and 2 runs, 3 a side are needed\. "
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
        self.assertIn("No number for 1 row: LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU (a short question): the runtime stopped with an error (exit code 139).",
                      self.digest()[0])

    def test_a_first_run_that_gave_nothing_says_why(self):
        name = "2026-12-02-cloud-week-m1q-36-android"
        os.makedirs(os.path.join(self.results.path, "raw", name))
        with open(os.path.join(self.results.path, "raw", name, "SESSION.json"), "w") as fh:
            json.dump({"schema": "cloud-week-session.v1", "run": "0001", "device": "m1q-36", "device_name": "Galaxy S26", "platform": "android",
                       "device_identifier": "SM-S942U1 (DDP m1q-36)", "started": "2026-12-02T09:00:00Z", "state": "partial", "rows_without_number": []}, fh)
        self.assertEqual(self.digest()[0], "No number yet: this folder has no records.\n")
        self.note(name, "FAILURES.txt", f"FAIL litert-lm-gpu {self.head} rc=139")
        self.assertEqual(self.digest()[0], "No number yet: every row was skipped or stopped. No number for 1 row: LiteRT-LM with Qwen 3 0.6B on the Galaxy S26 (cloud), GPU: "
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
                return self.missing(), "Qwen 3 4B" in self.page()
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
        self.assertIn("The only run with a number does not count: it was the first run after an install.", page)
        self.assertNotIn(absent, page)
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
        git("init", "-q", cwd=full)
        git("add", "results", cwd=full)
        git("commit", "-q", "-m", "x", cwd=full)
        git("clone", "-q", "--sparse", full, small, cwd=full)
        for left_out in ("!/results/raw/", "!/results/"):       # the README's clone, and the cloud week's
            git("sparse-checkout", "set", "--no-cone", "/*", left_out, cwd=small)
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
        said = f'<span class="share">bandwidth ~{share:.1f}%</span>'
        # in the first table, the wide one and the card of a narrow screen, each under a head that says how to read it
        self.assertEqual(page.count(said), 3, said)
        self.assertEqual(page.count("Far below 100\u00a0%, it may still get faster"), 3)

    def test_a_speed_without_a_share_has_nothing_at_it_and_one_line_below_says_why(self):
        nbsp = "\u00a0"
        for phone, model, said in (
                (PHONE, "Made-Up-1B", "The size of the model file here is not recorded"),
                (PHONE, "Qwen4-35B-A3B", "A mixture-of-experts model reads only a part of its file for one token"),
                ({"modelIdentifier": "Pixel 8a", "ddp": None}, "", "The memory bandwidth of this device is not known"),
                ({"modelIdentifier": "Pixel 8a", "ddp": None}, "Made-Up-1B", "The memory bandwidth of this device is not known")):
            with self.subTest(said=said, model=model):
                self.setUp()
                self.results.session("2026-12-23", [("litert-lm-gpu", "v0.21.0", 20.0, 200.0, {"model": model} if model else {})],
                                     run="0001", phone=phone)
                page = html.unescape(self.page()).replace(nbsp, " ")
                self.assertIn(said, page)
                self.assertNotIn('class="share"', page)
                self.assertNotIn("<small></small>", page)
                if "this device" in said:     # no size of a file helps there, so no count of them stands beside it
                    self.assertNotIn("size of the model file", page)
                # no head that explains a share where no share stands
                self.assertNotIn("Far below 100 %", page)

    def test_the_line_below_a_table_counts_the_files_whose_size_is_recorded(self):
        self.results.session("2026-12-23", [("litert-lm-cpu", "v0.21.0", 100.0, 1000.0),
                                            ("litert-lm-cpu", "v0.21.0", 100.0, 1000.0, {"model": "Made-Up-1B"})], run="0001")
        page = html.unescape(self.page())
        self.assertIn("is recorded for 1 of the 2 files here; a speed of another file stands without one.", page)
        self.assertIn('class="share">bandwidth ', page)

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
        with unittest.mock.patch.object(page_module, "bandwidth_utilization", return_value=None):
            self.assertEqual(page_module.share_of_bandwidth(point, notes), "")
        self.assertEqual(notes.share_line(), "With a helper model one pass over the file gives several tokens, "
                                             "so those speeds say nothing of the bandwidth.")


if __name__ == "__main__":
    unittest.main()

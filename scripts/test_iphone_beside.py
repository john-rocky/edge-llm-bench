#!/usr/bin/env python3
"""iphone_beside.py with a stand-in phone: four blocks, what ends a sitting, and which rows have a pair."""
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import signal
import shutil
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import build_summary
import dashboard_job
import night_report
import cell_gate
import iphone_beside as b
import iphone_store
import phone_line
import test_iphone_app
from test_iphone_app import PHONE, SCRIPTS, THIS

SMALL = "litert-community/Qwen3.5-0.8B/mixed48_h1024"
LARGE = "litert-community/LFM3-1.7B-LiteRT/mixed_int4_gpu_ekv2048"
ROWS = f"""# a list like any other
ios mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat anchor=1 runs=3
ios litert-lm {SMALL} short-chat context-tokens=2048 cooldown=0
ios llama.cpp bartowski/Qwen_Qwen3.5-0.8B-GGUF/Q4_K_M short-chat context-tokens=2048
ios litert-lm {LARGE} short-chat context-tokens=2048 cooldown=0
"""
OLD, NEW = "20261224.1", "20261224.2"
ENGINES = {"litert-lm": "v1", "llama.cpp": "b1", "mlx-swift": "0.33.0", "mlx-swift-lm": "l" * 40}
STAMPS = {"litert-lm": "v1", "llama.cpp": "b1", "mlx-swift": "l" * 40}
# what the app does in a launch: a record per run, with the rate this test set for the app that is installed
RECORDS = r'''def launched(args):
    from datetime import datetime, timezone
    said = lambda key, other=None: args[args.index(key) + 1] if key in args else other
    rt, model, task, runs = said("--runtime"), said("--model-id"), said("--task"), int(said("--runs"))
    app, turn = phone["apps"].get(phone["number"]) or {}, len(phone["results"])
    for run in range(runs):
        now = datetime.now(timezone.utc)
        rate = app.get("rates", [50])[phone["launches"].count(phone["number"] + model) % len(app.get("rates", [50]))]
        record = {"id": str(uuid.uuid4()), "runtime": rt, "engineVersion": app.get("stamps", {}).get(rt), "task": task,
                  "timestamp": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                  "model": {"id": model, "hfRepoId": "r", "primaryFile": "f"}, "outputSample": "a reply of a few words",
                  "device": {"appBuild": app.get("says", phone["number"]), "buildConfiguration": "Release", "systemVersion": "27.1", "modelIdentifier": "iPhone19,2"},
                  "metrics": {"coldRun": run == 0, "decodeTokensPerSecond": rate + run / 10, "promptTokensPerSecond": 900, "promptTokenCount": 20,
                              "firstTokenLatencyMS": 30, "memoryPeakTotalMB": 700, "initialThermalState": "nominal", "harnessStamp": "h"}, "conditions": {}}
        phone["results"][f"{rt}_{model}_{task}_{turn:04}{run}.json".replace("/", "_")] = record
        time.sleep(0.002)
    if said("--runs") != "1":
        phone["launches"].append(phone["number"] + model)
'''
COPY = '''elif args[:2] == ["info", "details"]:
    print("OS Version: 27.1")
elif args[:2] == ["copy", "from"]:
    from datetime import datetime
    for name, record in phone["results"].items():
        copied = pathlib.Path(args[args.index("--destination") + 1]) / name
        copied.write_text(json.dumps(record))
        os.utime(copied, (datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")).timestamp(),) * 2)     # a copy keeps the file's time
elif args[:2] == ["process", "launch"]:
'''


def gate(path, runs):
    """mac_beside.gate without a process of its own."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), mock.patch.object(sys, "argv", ["cell_gate.py", "--runs", str(runs), "--jsonl", str(path)]):
        with contextlib.suppress(SystemExit):
            cell_gate.main()
    return out.getvalue().strip()


class Beside(test_iphone_app.Base):
    PHONE = PHONE.replace("def launched(args):\n    pass\n", RECORDS).replace('elif args[:2] == ["process", "launch"]:\n', COPY)

    def setUp(self):
        super().setUp()
        self.assertEqual(self.PHONE.count("def launched"), 1)
        patch = mock.patch.object(b.mac_beside, "gate", gate)
        patch.start()
        self.addCleanup(patch.stop)
        (self.tmp / "bin/gtimeout").write_text('#!/bin/bash\nwhile [ "${1#--}" != "$1" ]; do shift; done; shift; exec "$@"\n')
        (self.tmp / "bin/gtimeout").chmod(0o755)
        (self.tmp / "scripts").symlink_to(SCRIPTS)
        (self.tmp / "android").symlink_to(SCRIPTS.parent / "android")      # the gate reads a reply with its parsers
        self.cells = self.tmp / "list.cells"
        self.cells.write_text(ROWS)
        self.app("20261224.3", None)
        self.app("20261224.4", "litert-lm=v2", {"litert-lm": "v2"}, {"litert-lm": "v2"})
        items = [i for i in iphone_store.items_of(self.cells) if i.runtime == "litert-lm"]
        self.assertEqual(len(items), 2)
        self.phone(number="20261224.3", results={}, launches=[], files={f"{i.folder}snapshots/x/{i.file}": 5 for i in items} | {"Documents/results/x.json": 1},
                   apps={"20261224.3": {"stamps": STAMPS, "rates": [50, 51]}, "20261224.4": {"stamps": {**STAMPS, "litert-lm": "v2"}, "rates": [40, 40.5]}})
        b.iphone_app.name_weekly(self.shelf, THIS, number="20261224.3")
        self.deadlines = []
        self.table("20261224.4")

    def table(self, *numbers):
        for number in numbers:
            b.build_ios_apps.enter(self.tmp / "apps", b.build_ios_apps.app_of(number, self.tmp)[1])

    def app(self, number, beside, engines={}, stamps={}):
        self.numbered(number, beside=beside, commit="c" * 40, code={"x": "1"}, xcode="27A1", sdk="27A2",
                      engines={**ENGINES, **engines}, stamps={**STAMPS, **stamps})

    def args(self, minutes=90, **more):
        until = time.strftime("%H:%M", time.localtime(time.time() + minutes * 60))
        return SimpleNamespace(**{"new": "20261224.4", "old": None, "cells": self.cells, "until": until, "device": THIS, "campaign": "c1", "phone": "p",
                                  "app_id": b.iphone_app.APP, "root": self.tmp, "runner": self.runner, **more})

    def runner(self, root, rows_file, campaign, device, app_id, deadline, end, spoil=lambda n, folder: None):
        """The runner without its waits: a launch per row, and what the phone wrote since."""
        folder = root / "results/raw" / campaign / "device-jsonl"
        folder.mkdir(parents=True)
        self.deadlines.append((deadline, end))
        before = set(self.now()["results"])
        for line in Path(rows_file).read_text().splitlines():
            row = b.Row(line)
            b.iphone_app.launch(device, app_id, ("--x", "--runtime", row.runtime, "--model-id", row.model, "--task", row.task, "--runs", str(row.runs)))
        for name, record in self.now()["results"].items():
            if name not in before:
                (folder / name).write_text(json.dumps(record))
        return spoil(len(self.deadlines), folder.parent) or 0

    def spoiled(self, spoil):
        return lambda *args: self.runner(*args, spoil=spoil)

    def sit(self, **more):
        code = b.sit(self.args(**more), sleep=lambda s: None)
        out = self.tmp / "results/raw/c1"
        read = lambda name: json.loads((out / name).read_text()) if (out / name).exists() else None
        text = (out / "BESIDE.txt").read_text() if (out / "BESIDE.txt").exists() else ""
        return code, (read("beside_pairs.json") or {}).get("pairs", []), text, read("compare.json")

    def installs(self):
        return self.now()["calls"].count("app")


class Sitting(Beside):
    def test_the_whole_road_with_the_real_runner(self):
        said_by_runner, own = self.tmp / "runner.txt", [os.dup(1), os.dup(2)]
        with said_by_runner.open("w") as stream:
            os.dup2(stream.fileno(), 1), os.dup2(stream.fileno(), 2)
        try:
            code, pairs, text, said = self.sit(runner=b.runner)
        finally:
            os.dup2(own[0], 1), os.dup2(own[1], 2)
        self.assertEqual(code, 0, self.err.getvalue()[-2000:] + said_by_runner.read_text()[-3000:])
        self.assertEqual([(p["runtime"], p["model"], p["tag"], p["counts"]) for p in pairs], [("litert-lm", SMALL, "v2", True), ("litert-lm", LARGE, "v2", True)])
        first = pairs[0]
        self.assertEqual([(x["side"], x["warmRuns"]) for x in first["launches"]], [("old", 3), ("new", 3), ("new", 3), ("old", 3)])
        self.assertAlmostEqual(first["old"]["decode"], 50.7)
        self.assertAlmostEqual(first["new"]["decode"], 40.45)
        self.assertAlmostEqual(first["changePct"]["decode"], -20.2)
        self.assertEqual((first["programs"]["old"]["number"], first["programs"]["new"]["number"], first["platform"]), ("20261224.3", "20261224.4", "ios"))
        self.assertIn("PAIR litert-lm", text)
        # two installs, the week's app is on the phone and nothing is open
        self.assertEqual((self.installs(), self.now()["number"], self.shelf.open()), (2, "20261224.3", None))
        self.assertEqual([x["app"] for x in said["blocks"]], ["20261224.3", "20261224.4", "20261224.4", "20261224.3"])
        self.assertNotIn(THIS, json.dumps(said) + json.dumps(pairs))
        # none of its records reaches the summary
        self.assertNotIn("mlx-swift", " ".join(p.name for p in (self.tmp / "results/raw/c1").glob("blocks/*/device-jsonl/*.json")))
        records = list((self.tmp / "results/raw/c1").glob("blocks/*/device-jsonl/*.json"))
        self.assertEqual(len(records), 4 * 2 * 4)
        self.assertEqual({build_summary.comparison_campaign_of(str(p), {}) for p in records}, {str(self.tmp / "results/raw/c1")})

    def test_a_launch_that_counts_for_nothing_goes_before_each_block(self):
        self.assertEqual(self.sit()[0], 0)
        calls = [c for c in self.now()["calls"] if c.startswith(("launch", "app")) and c != "apps"]
        short = ["install" if c == "app" else "nothing" if c.endswith("--runs 1") or " --runs 1 " in c else "row" for c in calls]
        block = ["nothing"] * 3 + ["row"] * 2           # MLX's small model, then one per model of the rows
        self.assertEqual(short, block + ["install"] + block + block + ["install"] + block)

    def test_a_week_app_without_a_number(self):
        self.phone(number="1", place="AAAAAAAA-0000-0000-0000-000000000001")
        b.iphone_app.name_weekly(self.shelf, THIS, app=self.plain)
        self.assertEqual(self.sit()[0], b.WAITS)                                  # nobody says which app is the pinned one of the pair
        code, pairs, _, _ = self.sit(old="20261224.3")
        self.assertEqual((code, len(pairs), self.installs(), self.now()["number"]), (0, 2, 4, "1"))

    def test_the_file_that_names_the_place_of_the_week_app(self):
        self.phone(number="1", place="AAAAAAAA-0000-0000-0000-000000000001")
        told = self.tmp / "out/install_back1.txt"
        b.iphone_app.name_weekly(self.shelf, THIS, app=self.plain, tell=told)
        seen = []
        self.assertEqual(self.sit(old="20261224.3", runner=self.spoiled(lambda n, folder: seen.append(told.exists())))[0], 0)
        self.assertEqual(seen, [False] * 4)
        self.assertIn(self.now()["place"], told.read_text())

    def test_the_file_is_missed(self):
        self.phone(number="1", place="AAAAAAAA-0000-0000-0000-000000000001", prints="0-0")
        b.iphone_app.name_weekly(self.shelf, THIS, app=self.plain, tell=self.tmp / "out/install_back1.txt")
        code, pairs, _, said = self.sit(old="20261224.3")
        self.assertEqual((code, len(pairs)), (1, 2))
        self.assertIn("is not written", said["untold"])

    def test_each_block_has_a_deadline_of_its_own(self):
        args = self.args()
        rows, until = b.rows_of(self.cells, "litert-lm"), b.clock(args.until)
        self.assertEqual(self.sit(until=args.until)[0], 0)
        self.assertEqual([round(d) for d, _ in self.deadlines], [round(until - b.rest_s(rows, n, True)) for n in (1, 2, 3)] + [round(until - b.BACK_S)])
        self.assertEqual({round(e) for _, e in self.deadlines}, {round(until - b.BACK_S)})


class Ends(Beside):
    """What ends a sitting: the week's app is back, and no row has half a pair."""

    def refused(self, got, why, code=1):
        self.assertEqual(got[0], code)
        self.assertEqual([p["counts"] for p in got[1]], [False, False])
        self.assertIn(why, got[2] + json.dumps(got[3]))
        self.assertEqual((self.now()["number"], self.shelf.open()), ("20261224.3", None))

    def test_the_phone_is_lost_in_a_block(self):
        def spoil(n, folder):
            if n == 2:
                (folder / "DEVICE_LOST.txt").write_text("DEVICE_LOST after a row")
        self.refused(self.sit(runner=self.spoiled(spoil)), "block 2 of 4: DEVICE_LOST after a row")
        self.assertEqual(len(self.deadlines), 2)

    def test_fault_with_the_other_app_installed(self):
        def fault(n, folder):
            if n == 2:
                raise ValueError("a line\r\nand another " + "x" * 300)
        code, pairs, _, said = self.sit(runner=self.spoiled(fault))
        self.assertEqual((code, [p["counts"] for p in pairs]), (4, [False, False]))
        self.assertEqual((self.now()["number"], self.shelf.open()), ("20261224.3", None))
        self.assertEqual(said["fault"], ("ValueError: a line and another " + "x" * 300)[:200])
        self.assertTrue(said["week_app_back"])

    def test_fault_after_four_launches_keeps_the_pairs(self):
        def fault(n, folder):
            if n == 4:
                raise RuntimeError("after the last row")
        code, pairs, _, said = self.sit(runner=self.spoiled(fault))
        self.assertEqual((code, [p["counts"] for p in pairs]), (4, [True, True]))
        self.assertEqual(said["fault"], "RuntimeError: after the last row")
        self.assertEqual(len(list((self.tmp / "results/raw").glob("*/SESSION.json"))), 1)

    def test_a_fault_on_the_way_back_keeps_the_note(self):
        with mock.patch.object(b.iphone_app, "back", side_effect=ValueError("restore failed")):
            code, pairs, _, said = self.sit(runner=self.spoiled(lambda n, folder: n == 2))
        self.assertEqual((code, [p["counts"] for p in pairs]), (b.LOST, [False, False]))
        self.assertEqual(said["fault"], "ValueError: restore failed")
        self.assertIsNotNone(self.shelf.open())

    def test_lost_wins_over_a_fault(self):
        def fault(n, folder):
            if n == 2:
                self.phone(broken="cable")
                raise TypeError("no reply")
        with mock.patch.object(b.iphone_app, "PAUSE_S", 0):
            code, pairs, _, said = self.sit(runner=self.spoiled(fault))
        self.assertEqual(code, b.LOST)
        self.assertEqual(said["fault"], "TypeError: no reply")
        self.assertIsNone(said["week_app_back"])
        self.assertIsNotNone(self.shelf.open())

    def test_the_warm_up_used_the_last_second(self):
        until = b.clock(self.args().until)
        now = [until - 5400]

        def warm(*args):
            now[0] = until - b.BACK_S

        with mock.patch.object(b.time, "time", lambda: now[0]), mock.patch.object(b.iphone_app, "launch", warm):
            self.assertEqual(self.sit()[0], 1)
        self.assertFalse(self.deadlines)

    def test_a_deletion_ends_with_the_time_of_the_phone(self):
        drops = [b.iphone_store.Drop(f"tmp/litert-v9-2026122{n}.1", 5) for n in (1, 2)]
        with mock.patch.object(b.time, "time", lambda: 100), mock.patch.object(b.iphone_store, "read_files", return_value={}),                 mock.patch.object(b.iphone_app, "old_caches", return_value=drops), mock.patch.object(b.iphone_store, "remove", return_value="") as gone:
            with b.iphone_app.by(107):
                b.iphone_app.drop_old_caches(self.shelf, THIS)
            self.assertEqual([call.kwargs["timeout"] for call in gone.call_args_list], [7, 7])
            with b.iphone_app.by(100):
                b.iphone_app.drop_old_caches(self.shelf, THIS)
        self.assertEqual(gone.call_count, 2)

    def test_the_last_install_cannot_borrow_time_from_the_next_firing(self):
        app = b.iphone_app
        app.put(self.shelf, THIS, "20261224.4")
        real = app.devicectl
        calls, now = [], [100]

        def ask(*args, timeout):
            calls.append((args[0], timeout))
            if args[0] == "install":
                now[0] += timeout
                return 124, "timeout"
            return real(*args, timeout=timeout)

        with mock.patch.object(app, "devicectl", ask), mock.patch.object(b.time, "time", lambda: now[0]), app.by(107):
            self.assertRaises(app.Phone, app.back, self.shelf, THIS, sleep=lambda s: self.fail("late pause"))
        self.assertEqual(calls, [("info", 7), ("install", 7)])
        self.assertIsNotNone(self.shelf.open())
        self.assertEqual(app.settle(self.shelf, THIS), "")

    def test_the_runner_fails(self):
        self.refused(self.sit(runner=self.spoiled(lambda n, folder: 124 if n == 3 else 0)), "block 3 of 4: the runner ended with 124")

    def test_records_of_another_version(self):
        self.phone(apps={**self.now()["apps"], "20261224.4": {"stamps": STAMPS}})
        self.refused(self.sit(), "block 2 of 4 names litert-lm v1, not v2")
        self.assertEqual(len(self.deadlines), 2)

    def test_records_of_another_app_with_the_same_version(self):
        self.phone(apps={**self.now()["apps"], "20261224.3": {"stamps": STAMPS, "says": "20261223.9"}})
        self.refused(self.sit(), "block 1 of 4 names app 20261223.9, not 20261224.3")

    def test_one_version_that_does_not_agree_with_itself(self):
        self.phone(apps={**self.now()["apps"], "20261224.4": {"stamps": {**STAMPS, "litert-lm": "v2"}, "rates": [40, 44]}})
        self.refused(self.sit(), "reason=drift")

    def test_a_launch_that_the_gate_does_not_pass(self):
        def hot(n, folder):
            for path in folder.glob("device-jsonl/*LFM3*0.json"):
                record = json.loads(path.read_text())
                record["metrics"]["initialThermalState"] = "serious"
                path.write_text(json.dumps(record))
        code, pairs, text, _ = self.sit(runner=self.spoiled(lambda n, folder: hot(n, folder) if n == 4 else None))
        self.assertEqual((code, [p["counts"] for p in pairs]), (1, [True, False]))
        self.assertIn("launch 4 of 4 (old) says HOT", text)

    def test_only_the_launches_of_complete_pairs_go_to_the_session(self):
        def spoil(n, folder):
            if n == 4:
                for p in folder.glob("device-jsonl/*LFM3*"):
                    p.unlink()
        self.assertEqual(self.sit(runner=self.spoiled(spoil))[0], 1)
        folder, = (self.tmp / "results/raw").glob("*-dashboard-v1-p-beside-litert-lm-v2-ios")
        info = json.loads((folder / "SESSION.json").read_text())
        self.assertEqual((info["device_key"], info["cells"], info["admitted"]), ("p", "list.cells", True))
        self.assertNotIn("device_display", info)        # this phone is in no schedule
        pair, = json.loads((folder / "beside_pairs.json").read_text())["pairs"]
        self.assertEqual(pair["model"], SMALL)
        sources = {p.name: p.read_bytes() for p in (self.tmp / "results/raw/c1").glob("blocks/*/device-jsonl/*Qwen*.json")}
        copies = {p.name.replace("__besidev2", ""): p.read_bytes() for p in folder.glob("device-jsonl/*.json")}
        self.assertEqual(copies, sources)
        self.assertEqual(len(list(folder.glob("device-jsonl/*__besidev2.json"))), 8)

    def test_pairs_wait_for_the_session_to_reach_the_post(self):
        code, pairs, _, said = self.sit()
        self.assertEqual(code, 0)
        raw = self.tmp / "results/raw"
        day = said["blocks"][0]["began"][:10]
        out = (raw / "c1").rename(raw / f"{day}-iphone-beside-litert-lm-v2-p")
        session = raw / b.session_name(day, "p", "litert-lm", "v2")
        # A stop before the final rename leaves only the working copy of the pairs.
        staged = session.rename(out / "staged")
        history = lambda: b.pairs_of(self.tmp, said["old"], said["new"])
        self.assertEqual(history(), ({}, 1))
        staged.rename(session)
        self.assertEqual(history(), ({p["slug"]: 1 for p in pairs}, 1))

    def test_the_session_names_the_phone_as_the_schedule_does(self):
        path = self.tmp / "ops/dashboard-v1/schedule.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"devices": {"p": {"display": "A phone", "identifier": "Phone1,1", "udid": "x"}}}))
        self.assertEqual(self.sit()[0], 0)
        folder, = (self.tmp / "results/raw").glob("*-dashboard-v1-p-beside-litert-lm-v2-ios")
        info = json.loads((folder / "SESSION.json").read_text())
        self.assertEqual((info["device_display"], info["device_identifier"], "udid" in info), ("A phone", "Phone1,1", False))

    def test_a_stop_signal(self):
        self.refused(self.sit(runner=self.spoiled(lambda n, folder: os.kill(os.getpid(), signal.SIGTERM) if n == 2 else 0)), "signal 15")
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)

    def test_a_stop_signal_on_the_way_back(self):
        real = b.iphone_app.back

        def back(*args, **more):
            os.kill(os.getpid(), signal.SIGTERM)
            return real(*args, **more)
        with mock.patch.object(b.iphone_app, "back", back):
            self.refused(self.sit(runner=self.spoiled(lambda n, folder: 1 if n == 2 else 0)), "the runner ended with 1")

    def test_the_cable_goes_and_stays_away(self):
        with mock.patch.object(b.iphone_app, "PAUSE_S", 0):
            code, pairs, _, said = self.sit(runner=self.spoiled(lambda n, folder: self.phone(broken="cable") if n == 2 else 0))
        self.assertEqual((code, [p["counts"] for p in pairs]), (b.LOST, [False, False]))
        self.assertIn("the week's app is not back", said["back"])
        self.assertIsNone(said["week_app_back"])
        self.assertIsNotNone(self.shelf.open())
        self.phone(broken="")
        self.assertEqual(b.iphone_app.settle(self.shelf, THIS), "")              # the next run brings it back
        self.assertEqual((self.now()["number"], self.shelf.open()), ("20261224.3", None))


class NotBegun(Beside):
    def nothing(self, code=b.WAITS, **more):
        got = self.sit(**more)
        self.assertEqual((got[0], self.installs()), (code, 0))
        return self.err.getvalue()

    def test_no_time(self):
        self.assertIn("no row fits", self.nothing(minutes=5))
        self.assertFalse((self.tmp / "results").exists())

    def test_only_the_rows_that_fit(self):
        rows = b.rows_of(self.cells, "litert-lm")
        code, pairs, text, _ = self.sit(minutes=int(b.rest_s(rows[:1], 0, True) / 60) + 2)
        self.assertEqual((code, len(pairs)), (0, 1))
        self.assertIn(f"LEFT OUT litert-lm {LARGE} short-chat beside=v2: no time", text)

    def test_a_model_that_is_not_on_the_phone(self):
        self.phone(files={p: n for p, n in self.now()["files"].items() if "LFM3" not in p})
        code, pairs, text, _ = self.sit()
        self.assertEqual((code, len(pairs)), (0, 1))
        self.assertIn(f"LEFT OUT litert-lm {LARGE} short-chat beside=v2: its model is not on the phone", text)

    def test_a_folder_that_is_there(self):
        (self.tmp / "results/raw/c1").mkdir(parents=True)
        self.assertIn("belongs to another run", self.nothing())

    def test_a_phone_that_does_not_answer(self):
        self.phone(broken="cable")
        self.nothing(code=b.LOST)

    def test_two_apps_that_are_no_pair(self):
        self.app("20261224.5", "litert-lm=v2", {"litert-lm": "v2", "llama.cpp": "b2"}, {"litert-lm": "v2"})
        self.app("20261224.6", "litert-lm=v2", {"litert-lm": "v2"}, {})
        self.numbered("20261224.7", beside="litert-lm=v2", commit="d" * 40, code={"x": "1"}, xcode="27A1", sdk="27A2",
                      engines={**ENGINES, "litert-lm": "v2"}, stamps={**STAMPS, "litert-lm": "v2"})
        for number, why in (("20261224.5", "differ in litert-lm, llama.cpp"), ("20261224.6", "would name litert-lm v1"),
                            ("20261224.7", "differ in commit"), ("20261224.3", "the second pinned"), ("20261224.9", "no app 20261224.9")):
            with self.subTest(number):
                self.assertIn(why, self.nothing(new=number))

    def test_mlx_moves_with_its_package(self):
        self.app("20261224.8", "mlx-swift=0.33.1", {"mlx-swift": "0.33.1", "mlx-swift-lm": "m" * 40}, {"mlx-swift": "0.33.1"})
        old, new = (b.build_ios_apps.app_of(n, self.tmp)[1] for n in ("20261224.3", "20261224.8"))
        self.assertEqual(b.pair_of(old, new), ("mlx-swift", ["mlx-swift-lm moves with it: lllllllll -> mmmmmmmmm"]))


class Job:
    """What morning() uses of dashboard_job.py, with every call in its order."""
    class Busy(Exception):
        pass

    class NotReady(Exception):
        pass

    def __init__(self, root, locked=None, hold="hold", code=0, breaks=False):
        self.ROOT, self.locked, self.hold, self.code, self.calls = str(root), locked, hold, code, []
        self.breaks, self.out = breaks, None      # breaks: the program ends before it has made its folder

    def device_lock(self, key):
        return self.locked

    def _unlock(self, name):
        self.calls.append("unlock")

    def hold_acquire(self, schedule, dev, until=None):
        assert until.strftime("%H:%M") == dev["beside"]["until"]
        self.calls.append("hold")
        if isinstance(self.hold, Exception):
            raise self.hold
        return self.hold

    def hold_release(self, hold):
        self.calls.append(f"release {hold}")

    def device_env(self, dev):
        return {"BENCH_UDID": dev["udid"]}

    def phone_gate_env(self, dev, args):
        return {"BENCH_PHONE_WAIT_TOOL": "x"}

    def owe_post(self, key, args, code, dirs):
        self.owed = key, dirs

    def run_on_phone(self, hold, cmd, env, timeout):
        self.calls.append((hold, cmd[2:], env["BENCH_UDID"], env["BENCH_PHONE_WAIT_TOOL"], timeout))
        if self.code in (0, 1) and not self.breaks:
            self.out = Path(self.ROOT) / "results/raw" / cmd[-1]
            self.out.mkdir(parents=True, exist_ok=True)
        return self.code


class Morning(Beside):
    def morning(self, minutes=90, wanted=2, **more):
        job = Job(self.tmp, **more)
        until = time.strftime("%H:%M", time.localtime(time.time() + minutes * 60))
        dev = {"platform": "iphone", "udid": THIS, "app": b.iphone_app.APP, "beside": {"cells": "list.cells", "until": until, "sittings": wanted}}
        said = b.morning(job, {"devices": {"p": dev, "q": {**dev, "beside": None}}}, "p")
        if job.out:
            job.out.rmdir()      # the next call is another morning, and its folder has another name
        return said, job.calls

    def made(self, n, counts, new="20261224.4", old="20261224.3"):
        out = self.tmp / f"results/raw/2026-12-2{n}-iphone-beside-litert-lm-v2-p"
        out.mkdir(parents=True)
        (out / "compare.json").write_text(json.dumps({"kind": b.KIND, "old": old, "new": new}))
        rows = b.rows_of(self.cells, "litert-lm")
        (out / "beside_pairs.json").write_text(json.dumps({"pairs": [{"slug": r.slug, "counts": c} for r, c in zip(rows, counts)]}))

    def test_the_schedule_is_silent_without_a_number(self):
        plan = json.loads((b.ROOT / "ops/dashboard-v1/schedule.json").read_text())["devices"]["iphone18pro"]
        self.assertEqual(plan["beside"]["sittings"], 2)
        self.assertLess(plan["beside"]["until"], plan["release_by"])
        self.assertEqual(plan["beside"]["cells"], "matrices/iphone-beside-v1.cells")
        self.shelf.write(self.shelf.path, dict(app=str(self.plain)))
        snapshot = lambda: {p: p.read_bytes() for p in self.tmp.rglob("*") if p.is_file()}
        before = snapshot()
        self.assertIsNone(b.morning(Job(self.tmp), {"devices": {"p": plan}}, "p"))
        self.assertEqual(before, snapshot())

    def test_a_sitting_under_the_hold(self):
        said, calls = self.morning()
        self.assertIn(": every row has its pair", said)
        self.assertEqual([c if isinstance(c, str) else "run" for c in calls], ["hold", "run", "release hold", "unlock"])
        hold, cmd, udid, tool, timeout = calls[1]
        self.assertEqual((hold, cmd[:3], udid, tool), ("hold", ["sit", "--new", "20261224.4"], THIS, "x"))
        self.assertEqual(cmd[cmd.index("--wanted") + 1], "2")
        self.assertRegex(cmd[-1], r"^20\d\d-\d\d-\d\d-iphone-beside-litert-lm-v2-p$")
        self.assertAlmostEqual(timeout, 90 * 60 + b.BACK_S, delta=62)

    def test_a_fault_calls_a_person_on_the_first_morning(self):
        day = time.strftime("%F")
        out = self.tmp / f"results/raw/{day}-iphone-beside-litert-lm-v2-p"
        out.mkdir(parents=True)
        (out / "compare.json").write_text(json.dumps({"fault": "TypeError: no reply"}))
        said = self.morning(code=4)[0]
        self.assertIn("ended by a fault of the program (TypeError: no reply), by a person: ", said)
        words = night_report.BY_PERSON.search(said)[1]
        self.assertTrue(night_report.A_COMMAND.match(words))
        self.assertIn(f"logs/dashboard-job/{day}-p.log", words)
        self.assertIn(f"logs/dashboard-job/{day}-auto.log", words)

    def test_the_words_when_the_week_app_is_not_back(self):
        said = self.morning(code=b.LOST)[0]
        self.assertIn("THE WEEK'S APP IS NOT ON THE PHONE", said)
        self.assertEqual(night_report.BY_PERSON.search(said)[1], "python3 scripts/iphone_app.py back --phone p")

    def test_an_end_by_force_with_the_app_still_away_calls_a_person(self):
        self.shelf.write(self.shelf.note, {"began": "today"})
        said, _ = self.morning(code=124)
        self.assertIn("THE WEEK'S APP IS NOT ON THE PHONE", said)
        self.assertEqual(night_report.BY_PERSON.search(said)[1], "python3 scripts/iphone_app.py back --phone p")
        self.assertIsNotNone(self.shelf.open())

    def test_an_app_that_never_begins_is_said_once(self):
        calls = lambda **how: "by a person" in (self.morning(**how)[0] or "")
        self.assertEqual([calls(code=b.WAITS) for _ in range(4)], [False, True, False, False])
        self.assertEqual([calls(code=code) for code in (0, b.WAITS, 1, b.WAITS, b.WAITS)], [False, False, False, False, True])
        self.assertEqual([calls(code=0), calls(hold=None), calls(hold=None)], [False, False, True])
        self.assertEqual([calls(code=0)] + [calls(minutes=20) for _ in range(8)], [False] * 7 + [True, False])
        # short mornings and mornings with time in one count: it never steps over the word, and says it once
        self.assertEqual([calls(code=0)] + [calls(minutes=20) for _ in range(3)] + [calls(code=b.WAITS), calls(code=b.WAITS), calls(minutes=20)],
                         [False] * 4 + [True, False, False])
        # a program that breaks before its folder is there has not begun, whatever it gives back
        self.assertEqual([calls(code=0)] + [calls(code=code, breaks=True) for code in (1, 2, 1)], [False, False, True, False])
        # the week's app not on the phone: a word of its own each time, and no morning of this count
        self.assertEqual([calls(code=code) for code in (0, b.WAITS, b.LOST, b.WAITS, b.WAITS)], [False, False, True, False, True])
        self.assertIsNotNone(night_report.BY_PERSON.search("x" + b.idle(self.shelf, "9", False, 1)))

    def test_an_app_that_is_given_up_is_said(self):
        with mock.patch.object(b, "due", lambda *args: args[-1].append(("20261224.3", "20261224.4", "litert-lm", 4, 1)) or []):
            self.assertIn("20261224.4 (litert-lm) does not run beside 20261224.3 again: 4 runs", self.morning()[0])

    def test_the_phone_goes_free_between_tries(self):
        job = Job(self.tmp)
        now = [0]
        room = b.rest_s(b.rows_of(self.cells, "litert-lm"), 0, True)
        dev = dict(platform="iphone", udid=THIS, app="x", beside=dict(cells="list.cells", until="07:50", sittings=2))

        def sleep(seconds):
            job.calls.append(seconds)
            now[0] += seconds

        def ask():
            now[0] = b.clock(dev["beside"]["until"]) - room - 185
            with mock.patch.multiple(b.time, time=lambda: now[0], sleep=sleep):
                return b.morning(job, {"devices": {"p": dev}}, "p")

        def take(*args, **kw):
            job.hold = next(answers)
            return Job.hold_acquire(job, *args, **kw)

        answers = iter([job.Busy("held"), job.NotReady("no reply"), "hold"])
        job.hold_acquire = take
        job.device_lock = mock.Mock(side_effect=[77, None, None, None])
        self.assertIn(": every row has its pair", ask())
        failed = ["hold", "release None", "unlock", 60]
        self.assertEqual([x if not isinstance(x, tuple) else "run" for x in job.calls],
                         [60, *failed, *failed, "hold", "run", "release hold", "unlock"])
        job.device_lock = lambda key: 77
        for warned in (False, True):
            job.calls.clear()
            self.assertEqual("by a person" in ask(), warned)
            self.assertEqual(job.calls, [60, 60, 60])

    def test_when_nothing_is_begun(self):
        room = b.rest_s(b.rows_of(self.cells, "litert-lm"), 0, True)
        last = int(time.time() // 60) * 60 - room - 20
        with mock.patch.object(b.time, "time", return_value=last):
            self.assertEqual(self.morning(minutes=room / 60 + 1, locked=77), ("a sitting is running on the phone", []))
        self.assertIn("a morning with more time (20261224.4", self.morning(minutes=20)[0])
        said, calls = self.morning(hold=None)                                    # no hold, no swap
        self.assertIn("cannot be held", said)
        self.assertEqual(calls, ["hold", "release None", "unlock"])
        with mock.patch.object(b.time, "time", return_value=last):
            said, calls = self.morning(minutes=room / 60 + 1, hold=Job.Busy("somebody measures"))
        self.assertEqual((said, calls), ("somebody measures", ["hold", "release None", "unlock"]))
        job = Job(self.tmp)
        self.assertIsNone(b.morning(job, {"devices": {"p": {"platform": "iphone"}}}, "p"))
        self.assertIsNone(b.morning(job, {"devices": {"p": {"platform": "android", "beside": {"cells": "x"}}}}, "p"))

    def test_what_is_due(self):
        due = lambda wanted=2: [(number, [r.model for r in rows]) for number, _, rows in b.due(self.tmp, self.shelf, self.cells, wanted)]
        self.assertEqual(due(), [("20261224.4", [SMALL, LARGE])])
        self.made(1, [True, False])
        self.made(2, [True, False])
        for n in (3, 4):
            self.made(n, [True, True], old="20261220.1")                         # beside another week's app: does not count
        self.assertEqual(due(), [("20261224.4", [LARGE])])
        self.app("20261224.5", "litert-lm=v3", {"litert-lm": "v3"}, {"litert-lm": "v3"})
        self.app("20261224.6", "llama.cpp=b2", {"llama.cpp": "b2"}, {"llama.cpp": "b2"})
        self.table("20261224.5", "20261224.6")
        self.assertEqual([n for n, _ in due()], ["20261224.5", "20261224.6"])    # the newest of each engine, never the one before it
        b.iphone_app.name_weekly(self.shelf, THIS, number="20261224.5")          # it is the week's app now, and no pair of anything
        self.assertEqual(due(), [])

    def test_only_consecutive_runs_without_a_pair_end_the_mornings(self):
        for n in range(3):
            self.made(n, [False, False])
        self.made(3, [True, False])
        gone = []
        for n in range(4, 8):
            self.assertEqual(len(b.due(self.tmp, self.shelf, self.cells, 2, gone)), 1)
            self.made(n, [False, False])
        self.assertEqual(b.due(self.tmp, self.shelf, self.cells, 2, gone), [])
        self.assertEqual(gone, [("20261224.3", "20261224.4", "litert-lm", 4, 2)])
        self.assertEqual(b.pairs_of(self.tmp, "20261224.3", "20261224.4")[1], 8)

    def test_an_app_that_never_gives_a_pair_is_left_to_a_person(self):
        for n in range(4):
            gone = []
            self.assertEqual((len(b.due(self.tmp, self.shelf, self.cells, 2, gone)), gone), (1, []))
            self.made(n, [False, False])
        self.assertEqual(b.due(self.tmp, self.shelf, self.cells, 2, gone), [])
        self.assertEqual([g[1:4] for g in gone], [("20261224.4", "litert-lm", 4)])
        said = b.left_out(self.shelf, gone)
        self.assertRegex(night_report.BY_PERSON.search(said)[1], "^read BESIDE.txt in results/raw/")
        self.assertEqual(b.left_out(self.shelf, gone), "")                       # once
        self.assertIn("20261224.5", b.left_out(self.shelf, [*gone, ("20261224.3", "20261224.5", "litert-lm", 4, 1)]))

    def order(self, *left, may_wait=True, until="07:50"):
        hours = {"long": 2.0, "half": 1.0, "short": 0.6}
        parts = [{"tag": tag, "expected_hours": hours[tag]} for tag in left]
        dev = {"beside": {"cells": "list.cells", "until": until, "sittings": 2}}
        return [p["tag"] for p in b.week_order(dev, "p", parts, "05:30", lambda part: may_wait, self.tmp)]

    def test_the_shortest_part_of_the_week_serves_another_version(self):
        self.assertEqual(self.order("long", "half", "short"), ["short", "long", "half"])         # one waits
        self.assertEqual(self.order("long", "half", "short", may_wait=False), ["short", "long", "half"])
        self.assertEqual(self.order("long", "half"), ["half", "long"])                            # the shortest is made: the next one
        self.assertEqual(self.order("long", "half", "short", until="05:40"), ["long", "half", "short"])      # no morning has the time
        self.assertEqual(self.order(), [])
        for n in (1, 2):
            self.made(n, [True, True])
        self.assertEqual(self.order("short", "long", "half"), ["long", "half", "short"])         # it has its pairs: none waits
        self.assertEqual(self.order("short", "long", "half", may_wait=False), ["short", "long", "half"])

    def test_only_the_missing_pairs_run_and_the_last_one_finishes_the_app(self):
        self.made(1, [True, False])
        files = self.now()["files"]

        def run(day):
            with mock.patch.object(b, "stamp", return_value=f"{day}T06:00:00"):
                name = f"{day}-iphone-beside-litert-lm-v2-p"
                return b.sit(self.args(campaign=name, wanted=2), sleep=lambda s: None)

        self.assertEqual(run("2026-12-22"), 1)
        self.assertEqual(self.now()["launches"], [n + m for n in ("20261224.3", "20261224.4", "20261224.4", "20261224.3")
                                                 for m in (LARGE, SMALL)])
        self.phone(files={p: n for p, n in files.items() if "LFM3" not in p}, launches=[])
        self.assertEqual(run("2026-12-23"), b.WAITS)
        self.assertIn(f"{LARGE} short-chat': 'its model is not on the phone", self.err.getvalue())
        self.assertEqual(self.now()["launches"], [])
        self.phone(files=files)
        self.assertEqual(run("2026-12-24"), 0)
        self.assertEqual(self.now()["launches"], [n + LARGE for n in ("20261224.3", "20261224.4", "20261224.4", "20261224.3")])
        self.assertEqual(b.due(self.tmp, self.shelf, self.cells, 2), [])

    def test_the_rows_with_the_fewest_pairs_go_first(self):
        self.made(1, [True, False])
        rows = b.chosen(self.args(), self.shelf)[3]
        self.assertEqual([r.model for r in rows], [LARGE, SMALL])


class Hooks(unittest.TestCase):
    """The two places of dashboard_job.py."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.lines, self.ran, self.code = [], [], 0
        for name, stand_in in (("ROOT", str(self.tmp)), ("ledger", self.lines.append), ("log", lambda text: None), ("device_key_of", lambda dev: "p"),
                               ("run_on_phone", lambda hold, cmd, timeout: self.ran.append(cmd) or self.code)):
            patch = mock.patch.object(dashboard_job, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.dict(os.environ, {"BENCH_IOS_APPS": str(self.tmp / "apps")})
        patch.start()
        self.addCleanup(patch.stop)

    def test_who_takes_the_phone_sees_to_the_week_app(self):
        dev = {"platform": "iphone", "udid": THIS, "app": "x"}
        dashboard_job.week_app(dev, "hold")
        self.assertEqual(self.ran, [])                                           # nobody changes apps on this computer
        shelf = b.iphone_app.Shelf("p", str(self.tmp))
        shelf.write(shelf.note, {"began": "x"})
        dashboard_job.week_app({**dev, "platform": "android"}, "hold")
        self.assertEqual(self.ran, [])
        dashboard_job.week_app(dev, "hold")
        self.assertEqual(self.ran[0][2:5], ["settle", "--device", THIS])
        self.code = 1
        with self.assertRaises(dashboard_job.NotReady) as no:
            dashboard_job.week_app(dev, "hold")
        words = night_report.BY_PERSON.search(str(no.exception))[1]              # the morning check calls a person with it
        self.assertEqual(words, "python3 scripts/iphone_app.py back --phone p")
        self.assertRegex(words, night_report.A_COMMAND)

    def test_the_week_of_the_schedule(self):
        schedule = json.loads((b.ROOT / "ops/dashboard-v1/schedule.json").read_text())
        dev = schedule["devices"]["iphone18pro"]
        (self.tmp / "matrices").symlink_to(b.ROOT / "matrices")
        now, day = datetime.datetime(2099, 1, 5, 5, 30).astimezone(), datetime.timedelta(days=1)
        parts = {p["tag"]: p for p in dev["parts"]}
        rows = b.rows_of(b.ROOT / dev["beside"]["cells"], "llama.cpp")

        def order(waiting, **days):
            ago = {"b1": 6, "t": 5, "a": 4, **days}
            covered = {tag: [(now - n * day,)] if n else [] for tag, n in ago.items()}
            with mock.patch.object(b, "due", lambda *args: waiting):
                left = dashboard_job.parts_in_order(schedule, "iphone18pro", dev, [parts[tag] for tag in ago], covered, now)
            return " ".join(p["tag"] for p in left)
        self.assertEqual(order([("20990104.2", "llama.cpp", rows)]), "t b1 a")
        self.assertEqual(order([]), "b1 a t")
        self.assertEqual(order([], t=15), "t b1 a")                              # it waited long enough
        self.assertEqual(order([], t=0), "t b1 a")                               # it was never measured
        said = []
        with mock.patch.object(dashboard_job, "log", said.append), mock.patch.object(b, "week_order", side_effect=OSError("no shelf")):
            self.assertEqual(order([]), "b1 t a")                                # a fault: the week's own order
        self.assertEqual(said, ["WARN the week's parts of iphone18pro keep their order: OSError: no shelf"])
        with mock.patch.object(b, "week_order", side_effect=AssertionError("asked")):
            self.assertEqual(dashboard_job.parts_in_order(schedule, "iphone18pro", {**dev, "beside": None}, [parts["t"]], {"t": []}, now), [parts["t"]])

    def order(self, platform, due):
        did = []
        dev = dict(platform=platform, beside=dict(cells="list.cells", sittings=2, until="07:00"))
        morning = b.morning

        def check(*args):
            did.append("check")
            return morning(*args)

        def pairs(job, schedule, key, root, cells, waiting, now, posts):
            if waiting:
                did.append("pair")

        with mock.patch.multiple(dashboard_job, take_owed=lambda *args: None, own_sittings=lambda *args: did.append("day") or 4,
                                 after_phone=lambda: did.append("posts")), \
                mock.patch.multiple(b, morning=check, due=lambda *args: due, pairs_of_the_morning=pairs):
            self.assertEqual(dashboard_job.own_firing({"devices": {"p": dev}}, SimpleNamespace(only="p")), 4)
        return did

    def test_iphone_due(self):
        self.assertEqual(self.order("iphone", ["app"]), ["day", "check", "pair", "posts"])

    def test_iphone_none_due(self):
        self.assertEqual(self.order("iphone", []), ["day", "check", "posts"])

    def test_android(self):
        self.assertEqual(self.order("android", ["app"]), ["day", "check", "posts"])

    def test_the_pair_keeps_the_phones_own_window(self):
        dev = dict(platform="iphone", auto_window="05:30-08:00", beside=dict(until="07:50"))
        schedule = {"devices": {"p": dev}}
        for hour, minute, calls in ((23, 59, 0), (5, 29, 0), (5, 30, 1), (8, 0, 0)):
            now = datetime.datetime(2026, 12, 31, hour, minute)
            with mock.patch.object(dashboard_job.datetime, "datetime", wraps=datetime.datetime) as clock, \
                    mock.patch.object(b, "morning", return_value=None) as morning:
                clock.now.return_value = now
                dashboard_job.newer_app(schedule, "p")
                self.assertEqual(morning.call_count, calls, now)

    def test_the_day_line_of_the_phone_stays_its_last(self):
        with mock.patch.object(b, "morning", lambda *args: "every row has its pair"):
            dashboard_job.newer_app({}, "p")
        with mock.patch.object(b, "morning", lambda *args: None):
            dashboard_job.newer_app({}, "p")
        with mock.patch.object(b, "morning", side_effect=OSError("no room")):
            dashboard_job.newer_app({}, "p")
        self.assertEqual([(x["device"], x["verdict"], x["reason"]) for x in self.lines],
                         [("beside-p", "BESIDE", "every row has its pair"), ("beside-p", "BESIDE", "stopped: OSError: no room; by a person: read the phone's log of the day in logs/dashboard-job")])


class Posts(Beside):
    def setUp(self):
        super().setUp()
        self.did = []
        self.dev = dict(platform="iphone", udid=THIS, app="x", beside=dict(cells="list.cells", sittings=2, until=self.args().until))
        self.args_for_job = SimpleNamespace(only="p", dry_run=False)
        self.day = "results/raw/day"
        (self.tmp / self.day).mkdir(parents=True)
        self.pair = "results/raw/" + b.session_name(time.strftime("%F"), "p", "litert-lm", "v2")
        patch = mock.patch.multiple(dashboard_job, ROOT=str(self.tmp), LOG_DIR=str(self.tmp / "logs"), _AFTER=[], _LOCKS={},
                                    NO_POST=False, ledger=lambda row: None, log=lambda text: None, own_sittings=self.day_list,
                                    phone_gate_env=lambda *a, **kw: {}, window_open=lambda gate: True, device_env=lambda dev: {},
                                    host_stage=lambda *a, **kw: contextlib.nullcontext(),
                                    post_noted=lambda key, dirs, extra: self.did.extend(dirs), device_lock=lambda key: None,
                                    hold_acquire=lambda *a, **kw: "held", hold_release=lambda hold: None)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(dashboard_job._unlock, ".post.lock.p")

    def day_list(self, schedule, args):
        dashboard_job.leave_summary({})
        dashboard_job.owe_post("p", args, 0, [self.day])
        dashboard_job.leave_post("p", self.dev, args, 0, [self.day])
        dashboard_job.after_phone(more=True)
        return 0

    def fire(self, run):
        def phone(*a, **kw):
            self.did.append("pair")
            return run()
        def step(cmd, **kw):
            self.did.append(Path(cmd[-1]).stem)
            return 0, ""
        with mock.patch.multiple(dashboard_job, run_on_phone=phone, sh=step):
            return dashboard_job.own_firing({"devices": {"p": self.dev}}, self.args_for_job)

    steps = ["build_summary", "render_leaderboard", "render_dashboard"]

    def test_even_a_free_host_waits_for_the_pair(self):
        with mock.patch.object(dashboard_job, "window_open", return_value=False):
            self.assertEqual(self.fire(lambda: b.WAITS), 0)
        self.assertEqual(self.did, ["pair", *self.steps, self.day])

    def test_without_another_version_the_host_does_not_wait(self):
        for waiting, first in (([], True), ([("n", "litert-lm", [1])], False)):
            seen = []
            with mock.patch.object(b, "due", return_value=waiting), mock.patch.object(dashboard_job, "take_owed", lambda *a: None), \
                    mock.patch.object(dashboard_job, "newer_app", lambda *a: None), mock.patch.object(dashboard_job, "_AFTER", [("post", None, lambda: seen.append("post"))]), \
                    mock.patch.object(dashboard_job, "own_sittings", lambda *a: dashboard_job.after_phone() or seen.append("sittings over") or 0):
                self.assertEqual(dashboard_job.own_firing({"devices": {"p": self.dev}}, self.args_for_job), 0)
            self.assertEqual(seen, ["post", "sittings over"] if first else ["sittings over", "post"])

    def test_pair_and_day_post_once(self):
        def ran():
            (self.tmp / self.pair).mkdir()
            (self.tmp / self.pair / "SESSION.json").write_text("{}")
            return 0
        self.assertEqual(self.fire(ran), 0)
        self.assertEqual(self.did, ["pair", *self.steps, self.day, self.pair])

    def test_cut_after_publication_leaves_both_posts(self):
        def cut():
            (self.tmp / self.pair).mkdir()
            (self.tmp / self.pair / "SESSION.json").write_text('{"admitted": true}')
            raise dashboard_job.Stopped(143)

        with self.assertRaises(dashboard_job.Stopped):
            self.fire(cut)
        dashboard_job._AFTER.clear()
        dashboard_job._unlock(".post.lock.p")
        with mock.patch.object(dashboard_job, "own_sittings", return_value=0), mock.patch.object(b, "due", return_value=[]):
            self.fire(None)
        self.assertEqual(self.did, ["pair", self.day, self.pair])

    def test_an_empty_plan_owes_no_post(self):
        def empty():
            path = Path(dashboard_job.LOG_DIR) / "p-post.json"
            self.did.extend(o["dirs"] for o in json.loads(path.read_text()))
            return b.WAITS

        self.fire(empty)
        self.assertIn([self.pair], self.did)
        self.assertEqual([o["dirs"] for o in dashboard_job.owed_posts("p")], [[self.day]])

    def test_no_measurement_without_the_note(self):
        with mock.patch.object(dashboard_job, "_write_owed", return_value=False):
            self.fire(lambda: 0)
        self.assertNotIn("pair", self.did)

    def test_exception_in_the_pair(self):
        def fault():
            raise RuntimeError("no reply")
        self.assertEqual(self.fire(fault), 0)
        self.assertEqual(self.did, ["pair", *self.steps, self.day])

    def test_hup_to_the_job_stops_the_second_block_and_restores(self):
        path = self.tmp / "hold"
        path.write_text(json.dumps({"pid": os.getpid()}))
        hold = dashboard_job.PhoneHold("cli", str(path), [str(path)])
        script = self.tmp / "block.sh"
        script.write_text('case "$CAMPAIGN" in */2-new) echo $$ > pid\n'
                          f'kill -HUP {os.getpid()}\nexec sleep 30 ;; esac\n')
        real = dashboard_job.run_on_phone

        def run(h, cmd, env, timeout):
            start = ("import sys; sys.path.insert(0, 'scripts'); import iphone_beside as b; "
                     "b.RUNNER = 'block.sh'; sys.exit(b.main())")
            return real(h, [cmd[0], "-c", start, *cmd[2:]], env, timeout=30)

        with mock.patch.multiple(dashboard_job, hold_acquire=lambda *a, **kw: hold, hold_release=lambda h: h.release(),
                                 sh=lambda *a, **kw: (1, ""), run_on_phone=run), self.assertRaises(dashboard_job.Stopped):
            dashboard_job.own_firing({"devices": {"p": self.dev}}, self.args_for_job)
        self.assertFalse(phone_line.pid_alive(int((self.tmp / "pid").read_text())))
        self.assertEqual((self.installs(), self.now()["number"], self.shelf.open()), (2, "20261224.3", None))
        self.assertFalse(path.exists())
        self.assertFalse(dashboard_job._PAIR_FIRST[0])

    def test_a_stopped_job_waits_until_the_app_is_back(self):
        # that can take longer than the ten seconds a run usually has to end
        waits, run = [], mock.Mock()
        run.p.poll.return_value = None

        def wait(timeout):
            waits.append(timeout)
            if len(waits) == 1:
                raise dashboard_job.Stopped(143)
            return 0
        run.p.wait.side_effect = wait
        with mock.patch.object(phone_line, "Run", return_value=run), self.assertRaises(dashboard_job.Stopped):
            dashboard_job.run_on_phone(mock.Mock(names=[]), ["x"], {"BENCH_BESIDE_UNTIL": str(time.time() + 600)}, timeout=700)
        run.p.terminate.assert_called_once_with()
        self.assertGreater(waits[1], 590)

    def test_stop_in_the_pair_leaves_the_day_for_the_next_firing(self):
        def stop():
            os.kill(os.getpid(), signal.SIGTERM)
        with self.assertRaises(dashboard_job.Stopped):
            self.fire(stop)
        self.assertEqual(self.did, ["pair"])
        dashboard_job._unlock(".post.lock.p")
        dashboard_job._AFTER.clear()
        with mock.patch.object(dashboard_job, "own_sittings", return_value=0), mock.patch.object(b, "due", return_value=[]):
            self.assertEqual(self.fire(None), 0)
        self.assertEqual(self.did, ["pair", self.day])


class Small(unittest.TestCase):
    def test_the_list_of_the_repository(self):
        cells = b.ROOT / "matrices/iphone-beside-v1.cells"
        weekly = {" ".join(line.split()) for path in b.ROOT.glob("matrices/dashboard-text-v1-ios-*.cells") for line in path.read_text().splitlines()}
        for runtime in ("litert-lm", "llama.cpp", "mlx-swift"):
            rows = b.rows_of(cells, runtime)
            self.assertEqual({r.task for r in rows}, {"short-chat", "long-context-1024-gen256"})
            self.assertGreaterEqual(len({r.model for r in rows}), 2)
            self.assertEqual([r.line for r in rows if r.line not in weekly], [])  # each row is one of the week's, with its options

    def test_drafter_rows(self):
        for rt, flag, repo in (("litert-lm", "--litert-drafter", ""), ("mlx-swift", "--mlx-drafter", " drafter-file=a/b")):
            rows = b.rows_in("".join(f"ios {rt} m/1 short-chat drafter={m}{repo}\n" for m in ("off", "on")), rt)
            self.assertEqual([r.arm for r in rows], [rt + "-drafter-off", rt + "-drafter-on"])
            for row, mode in zip(rows, ("off", "on")):
                args = (flag, mode) + (("--mlx-drafter-model", "a/b") if repo else ())
                self.assertEqual(row.warm_up()[-len(args):], args)
            self.assertEqual(b.fitting(rows, b.rest_s(rows[:1], 0, True), True), [])
        app = {"number": "7", "stamps": {"litert-lm": "v0.21.0"}}
        for arm, version, said in (("litert-lm-drafter-off", "v0.21.0", ""), ("litert-lm-cpu-drafter-on", "v0.21.0", ""),
                                   ("litert-lm-drafter-on", "v0.20.2", "litert-lm v0.20.2, not v0.21.0")):
            record = {"device": {"appBuild": "7"}, "runtime": arm, "engineVersion": version}
            with mock.patch.object(b, "records_of", lambda folder, record=record: [(None, record)]):
                self.assertEqual(b.other_versions("block", app), said)

    def test_sampler_rows(self):
        rows = b.rows_of(Path(__file__).resolve().parents[1] / "matrices/sampler-iphone.cells", "litert-lm")
        self.assertEqual(len({r.slug for r in rows}), 12)
        self.assertEqual([r.warm_up()[-2:] for r in rows[:2]], [("--litert-sampler", pick) for pick in ("file", "top1")])

    def test_rows(self):
        with mock.patch.object(Path, "read_text", lambda self, encoding: """ios litert-lm m/1 short-chat anchor=1
ios litert-lm m/1 short-chat backend=cpu cool-wait=5
ios litert-lm m/1 short-chat context-tokens=2048 # the GPU
ios litert-lm m/1 short-chat backend=cpu
ios litert-lm m/2 native-benchmark-1024x256
ios litert-lm m/3 short-chat exclude=x
mac litert-lm m/4 short-chat
"""):
            rows = b.rows_of("x", "litert-lm")
        self.assertEqual([(r.arm, r.model) for r in rows], [("litert-lm-cpu", "m/1"), ("litert-lm", "m/1")])
        self.assertEqual(rows[0].warm_up()[-2:], ("--litert-backend", "cpu"))
        self.assertEqual(rows[1].warm_up()[-2:], ("--context-tokens", "2048"))

    def test_the_time_of_a_sitting(self):
        rows = [b.Row("ios litert-lm m/1 short-chat"), b.Row("ios litert-lm m/1 long-context-1024-gen256"), b.Row("ios litert-lm m/2 short-chat cooldown=300")]
        self.assertEqual(b.block_s(rows), 3 * 20 + 2 * (100 + 40 + 32) + (300 + 40 + 32))
        block, swap = b.block_s(rows), b.SWAP_S + b.iphone_app.SWAP_WAIT_S
        self.assertEqual(b.rest_s(rows, 0, True), 4 * block + 2 * swap + b.BACK_S)
        self.assertEqual(b.rest_s(rows, 0, False), 4 * block + 3 * swap + b.BACK_S)      # and the way back, in BACK_S
        self.assertEqual(b.rest_s(rows, 2, True), 2 * block + swap + b.BACK_S)
        self.assertEqual(b.rest_s(rows, 3, True, wait=0), block + b.SWAP_S + b.BACK_S)
        with mock.patch.object(b.iphone_app, "SWAP_WAIT_S", 0):                       # sit --swap-wait 0
            self.assertEqual(b.rest_s(rows, 0, True), 4 * block + 2 * b.SWAP_S + b.BACK_S)
        self.assertEqual(b.fitting(rows, b.rest_s(rows, 0, True), True), rows)
        self.assertEqual(b.fitting([rows[2], rows[0]], b.rest_s(rows[:1], 0, True), True), rows[:1])     # the long one is passed over

    def test_a_child_that_ignores_term_outlives_the_shell(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(b, "RUNNER", "wait.sh"):
            root = Path(folder)
            (root / b.RUNNER).write_text("echo $$ > leader\n(trap '' TERM; exec sleep 60) &\necho $! > child\nwait\n")
            with mock.patch.object(os, "killpg", wraps=os.killpg) as sent:
                code = b.runner(root, "x", "c", "d", "a", time.time(), time.time() + 1)
            leader, child = (int((root / name).read_text()) for name in ("leader", "child"))
            try:
                self.assertEqual(code, 124)
                self.assertNotIn(child, phone_line.session_pids(leader))
                sent.assert_has_calls([mock.call(leader, signal.SIGTERM), mock.call(leader, signal.SIGKILL)])
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(leader, signal.SIGKILL)

    def test_no_runner_after_its_cutoff(self):
        with mock.patch.object(phone_line, "Run") as run:
            run.return_value.stop.return_value = []
            with self.assertRaises(b.Ended):
                b.runner(Path("."), "x", "c", "d", "a", 1, 1)
        run.assert_not_called()

    def test_a_runner_that_does_not_end(self):
        with mock.patch.object(b, "RUNNER", "test_iphone_beside_sleep.sh"), mock.patch.dict(os.environ):
            import tempfile
            with tempfile.TemporaryDirectory() as folder:
                (Path(folder) / b.RUNNER).write_text("sleep 60 & wait\n")
                began = time.time()
                self.assertEqual(b.runner(Path(folder), "x", "c", "d", "a", time.time(), time.time() + 1), 124)
                self.assertLess(time.time() - began, 15)

    def test_the_clock(self):
        for hours in (-1, 1, 11):
            at = time.time() + hours * 3600
            self.assertAlmostEqual(b.clock(time.strftime("%H:%M", time.localtime(at))), at, delta=61)


if __name__ == "__main__":
    unittest.main()

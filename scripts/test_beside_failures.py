#!/usr/bin/env python3
"""scripts/beside_failures.py: which failed launch of a newer release is a line of results/summary/beside-failures.csv, and what
android/bench/run_cell.py ends with. No phone, no model file, made-up campaigns."""
import contextlib
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "android", "bench")]
import beside_failures as bf  # noqa: E402
import build_summary  # noqa: E402
import dashboard_job  # noqa: E402
import run_campaign  # noqa: E402
import run_cell  # noqa: E402

NEW, OLD = "v0.22.0", "v0.19.0"
RAW = "results/raw/2026-01-05-phone-android"


def row(beside="", **more):
    """A row of device-runs.csv."""
    name = "litert-lm-cpu_example_m_short-chat" + (f"__beside{beside}" if beside else "") + "_2026-01-05T01-02-03_run1.json"
    return {**dict.fromkeys(build_summary.DEVICE_FIELDS, ""), "source": f"{RAW}/app-path-android/{name}", "campaign": RAW, "platform": "android",
            "timestamp": "2026-01-04T16:02:03Z", "runtime": "litert-lm-cpu", "engine_version": beside or OLD, "model_id": "example/m",
            "model_file": "m.litertlm", "task": "short-chat", "decode_tps": "20.5", "context_tokens": "2048", "device": "Phone 1",
            "text_check": "PASS", "first_ever": "False", "model_sha256": "a" * 64, **more}


def line(rc, release=NEW, runtime="litert-lm-cpu", tail=" context-tokens=2048 file=m.litertlm"):
    return f"{runtime} example/m short-chat beside={release}{tail} rc={rc}\n"


def on_a_mac(release="", runtime="executorch", **opts):
    """The name of a Mac's capture."""
    return dashboard_job.mac_capture_name(dict(runtime=runtime, model_id="example/M-1.5", task="short-chat",
                                               opts={**opts, **({"beside": release} if release else {})}))


class Names(unittest.TestCase):
    def test_each_computers_own_form(self):
        pte = dict(backend="xnnpack", file="m.pte", recipe="r1")
        for name, want in ((f"litert-lm-cpu_example_m_short-chat__beside{NEW}_2026-01-05T01-02-03_run1.json", NEW),
                           (f"litert-lm-cpu_example_m_short-chat__beside{NEW}__warm_2026-01-05T01-02-03_run1.json", NEW),
                           ("litert-lm-cpu_example_m_short-chat_2026-01-05T01-02-03_run1.json", ""),
                           ("llama.cpp-gpu_example_M-1.5-GGUF_short-chat__besideb99999.jsonl", "b99999"),
                           ("llama.cpp-gpu_example_M-1.5-GGUF_native-benchmark-1024x256__besideb99999__warm.jsonl", "b99999"),
                           ("llama.cpp-gpu_example_M-1.5-GGUF_native-benchmark-1024x256__warm.jsonl", ""),
                           (on_a_mac(NEW, **pte), NEW), (on_a_mac(**pte), ""), (on_a_mac("b99999", "llama.cpp"), "b99999"),
                           (on_a_mac(NEW, "litert-lm", backend="gpu", **{"context-tokens": "4096"}), NEW)):
            self.assertEqual(bf.beside_of({"source": f"{RAW}/{name}"}), want, name)


class Lines(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", self.root])

    def put(self, path, text):
        path = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def built(self, failures, rows=None, **more):
        self.put(f"{RAW}/app-path-android/FAILURES.txt", failures)
        self.put(f"{RAW}/SESSION.json", json.dumps({"cells": "matrices/week.cells"}))
        return bf.build(self.root, [row()] if rows is None else rows, **more)

    def test_a_line(self):
        found, = self.built(line(139) * 2 + line(65))
        self.assertEqual(found, {
            "day": "2026-01-05", "campaign": RAW, "list": "week.cells", "device": "Phone 1", "platform": "android", "runtime": "litert-lm-cpu",
            "engine_version": OLD, "beside_version": NEW, "model_id": "example/m", "model_file": "m.litertlm", "model_sha256": "a" * 64,
            "backend": "cpu", "task": "short-chat", "context_tokens": "2048", "what": "crashed", "tries": "3"})
        self.assertEqual(sorted(found), sorted(bf.FIELDS))

    def test_each_word(self):
        for rc, word in ((65, "reply failed its check"), (69, "did not start"), (124, "timed out"), (128, "crashed"), (134, "crashed"), (139, "crashed")):
            self.assertEqual([r["what"] for r in self.built(line(rc))], [word], rc)

    def test_what_is_not_the_release_is_no_line(self):
        for rc in (1, 2, 5, 66, 125, 127, 256, -15, "x"):
            self.assertEqual(self.built(line(rc)), [], rc)
        # the pinned release's own row
        for text in ("litert-lm-cpu example/m short-chat rc=139\n", "litert-lm-cpu example/m short-chat context-tokens=2048 file=m.litertlm rc=139\n"):
            self.assertEqual(self.built(text), [])
        self.assertEqual(self.built("the runner broke off\nlitert-lm-cpu example/m\n\n"), [])

    def test_only_beside_a_pinned_run_that_counts(self):
        for pinned in ([], [row(run_flags="engine-exit-139")], [row(text_check="FAIL:loop")], [row(backend_registered="false")], [row(first_ever="True")],
                       [row(decode_tps="")], [row(task="long-chat")], [row(model_id="example/n")], [row(runtime="litert-lm-gpu")], [row(NEW)], [row("v0.21.9")]):
            self.assertEqual(self.built(line(139), pinned), [], pinned)

    def test_a_run_of_the_release_that_counts_is_its_word(self):
        self.assertEqual(self.built(line(139), [row(), row(NEW)]), [])
        self.assertEqual(len(self.built(line(139), [row(), row("v0.21.9")])), 1)                     # another release's says nothing
        self.assertEqual(len(self.built(line(139), [row(), row(NEW, run_flags="engine-exit-139")])), 1)

    def test_the_pin_has_to_count_in_the_session(self):
        self.assertEqual(self.built(line(139), [row(session_rejected="anchor short")]), [])

    def test_the_failure_names_only_its_own_records(self):
        from session_check import Check
        failed = line(139, release="b99999", runtime="llama.cpp")
        record = {"platform": "android", "runtime": "llama.cpp", "task": "short-chat", "model": {"id": "example/m"}}
        stem = "llama.cpp_example_m_short-chat"
        pin = (stem + "_run1.json", record)
        new = (stem + "__besideb99999_run1.json", dict(record, conditions={"engineBuild": "b99999-snapdragon"}))
        other = (stem + "__besideb99998_run1.json", record)
        self.assertEqual(Check.cell_records(failed, [pin]), 0)
        self.assertEqual(Check.row_records(failed, [pin, new, other]), [new])
        self.assertEqual(Check.row_records("llama.cpp example/m short-chat rc=137", [pin, new]), [pin])

    def test_one_line_for_each_file(self):
        two = [row(), row(model_file="n.litertlm")]
        failures = line(139) + line(124, tail=" context-tokens=2048 file=n.litertlm")
        self.assertEqual([(r["model_file"], r["what"]) for r in self.built(failures, two)], [("m.litertlm", "crashed"), ("n.litertlm", "timed out")])
        self.assertEqual(self.built(line(139, tail=""), two), [])                                    # it does not say which of the two
        found, = self.built(line(139), [row(), row(context_tokens="4096")])
        self.assertEqual(found["context_tokens"], "2048")
        self.assertEqual(len(self.built(line(139, tail=" context-tokens=default file=auto"))), 1)

    def test_the_names_a_phone_has(self):
        """the file under its repository's name, a context that the record does not say; run_cell.py's own function gives the name"""
        kept = run_cell.device_name("example/m", "litert-lm", "m.litertlm")
        self.assertEqual(kept, "example_m_m.litertlm")
        found, = self.built(line(139), [row(model_file=kept, context_tokens=""), row(model_file="example_m_another_m.litertlm")])
        self.assertEqual((found["model_file"], found["context_tokens"]), (kept, ""))

    def test_the_processor(self):
        for runtime, platform, want in (("litert-lm-cpu", "android", "cpu"), ("litert-lm-cpu-xnnpack", "android", "cpu"), ("llama.cpp-npu", "android", "npu"),
                                        ("llama.cpp", "android", "cpu"), ("llama.cpp", "mac", ""), ("litert-lm", "mac", "")):
            found, = self.built(line(139, runtime=runtime), [row(runtime=runtime, platform=platform)])
            self.assertEqual(found["backend"], want, (runtime, platform))

    def test_a_computer_says_it_in_its_record(self):
        def pc(release="", **more):
            return row(platform="windows", device="PC 1", source=f"{RAW}/m" + (f"__beside{release}" if release else "") + ".jsonl",
                       engine_version=f"{release or OLD}-win-cpu-x64", **more)      # what the archive is called

        def mac(release="", **more):
            return row(platform="mac", runtime="executorch-xnnpack", engine_version=release or OLD, model_file="m.pte",
                       source=f"{RAW}/{on_a_mac(release, backend='xnnpack', file='m.pte')}", **more)
        for word, more in (("crashed", dict(run_flags="engine-exit-134")), ("crashed", dict(run_flags="cpu-capped,engine-exit--1073741819")),
                           ("timed out", dict(run_flags="engine-timeout")), ("reply failed its check", dict(text_check="FAIL:loop"))):
            found, = self.built("", [pc(), pc(NEW, **more), pc(NEW, **more)])
            self.assertEqual((found["what"], found["tries"], found["platform"], found["device"]), (word, "2", "windows", "PC 1"))
            self.assertEqual((found["engine_version"], found["beside_version"]), (f"{OLD}-win-cpu-x64", NEW))
            found, = self.built("", [mac(), mac(NEW, **more)])
            self.assertEqual((found["what"], found["platform"], found["beside_version"]), (word, "mac", NEW))
        for more in (dict(run_flags="engine-exit-1"), dict(run_flags="host-busy"), dict(backend_registered="false"), dict(decode_tps="")):
            self.assertEqual(self.built("", [pc(), pc(NEW, **more)]), [], more)
        self.assertEqual(self.built("", [pc(run_flags="engine-exit-134"), pc(NEW, run_flags="engine-exit-134")]), [])
        # a phone's launch that the end of the night cut short has such a flag as well
        self.assertEqual(self.built("", [row(), row(NEW, run_flags="engine-exit-137")]), [])

    def test_a_small_clone_keeps_the_lines_of_what_it_does_not_have(self):
        text = io.StringIO()
        out = csv.DictWriter(text, bf.FIELDS)
        out.writeheader()
        away = {k: "" for k in bf.FIELDS} | {"day": "2026-01-01", "campaign": "results/raw/2026-01-01-away", "what": "crashed"}
        out.writerows([away, {**away, "campaign": "results/raw/2026-01-02-gone"}])
        found = self.built(line(139), committed=text.getvalue(), left_out={"results/raw/2026-01-01-away/app-path-android/x.json"})
        self.assertEqual([r["campaign"] for r in found], ["results/raw/2026-01-01-away", RAW])

    def test_a_failed_iphone_reply_leaves_no_speed(self):
        from test_iphone_beside import Beside, LARGE, SMALL
        phone = Beside()
        phone.setUp()
        self.addCleanup(phone.doCleanups)

        def spoil(n, folder):
            if n == 2:
                for path in folder.glob("device-jsonl/*LFM3*.json"):
                    record = json.loads(path.read_text())
                    record["outputSample"] = "the same word " * 100
                    path.write_text(json.dumps(record))
        self.assertEqual(phone.sit(runner=phone.spoiled(spoil))[0], 1)
        out = str(phone.tmp / "results/summary")
        with mock.patch.object(build_summary, "ROOT", str(phone.tmp)), contextlib.redirect_stdout(io.StringIO()):
            build_summary.main(["--out-dir", out])
        with open(os.path.join(out, bf.NAME)) as fh:
            failed, = csv.DictReader(fh)
        self.assertEqual((failed["model_id"], failed["what"], failed["beside_version"]), (LARGE, "reply failed its check", "v2"))
        with open(os.path.join(out, "device-runs.csv")) as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 16)
        import render_leaderboard
        from session_check import page_slot
        self.assertEqual({(page_slot(r)[-1], render_leaderboard.beside_label(r, "ios", ({}, {}))) for r in rows},
                         {("", "litert-lm"), ("v2", "litert-lm v2")})
        self.assertEqual({(r["model_id"], r["engine_version"], bf.beside_of(r)) for r in rows}, {(SMALL, "v1", ""), (SMALL, "v2", "v2")})

    def test_the_summary_writes_it(self):
        self.put(f"{RAW}/app-path-android/FAILURES.txt", line(139))
        record = {"id": "1", "schemaVersion": "result.v1", "runtime": "litert-lm-cpu", "engineVersion": OLD, "task": "short-chat",
                  "timestamp": "2026-01-04T16:02:03Z", "model": {"id": "example/m", "file": "m.litertlm"},
                  "device": {"systemName": "Android", "modelIdentifier": "Phone 1"}, "conditions": {"contextTokens": 2048},
                  "metrics": {"decodeTokensPerSecond": 20.5, "coldRun": True}}
        self.put(f"{RAW}/app-path-android/litert-lm-cpu_example_m_short-chat_2026-01-05T01-02-03_run1.json", json.dumps(record))
        out = os.path.join(self.root, "out")
        with mock.patch.object(build_summary, "ROOT", self.root), contextlib.redirect_stdout(io.StringIO()) as said:
            build_summary.main(["--out-dir", out])
        with open(os.path.join(out, bf.NAME), newline="") as fh:
            found, = csv.DictReader(fh)
        self.assertEqual((found["what"], found["beside_version"], found["model_file"], found["campaign"]), ("crashed", NEW, "m.litertlm", RAW))
        self.assertIn(f"{bf.NAME} (1 rows)", said.getvalue())
        with open(os.path.join(out, "README.md")) as fh:
            self.assertIn(f"`{bf.NAME}` (omitted with `--raw-dir`) — 1 ", fh.read())


class Ends(unittest.TestCase):
    def test_the_code(self):
        for want, args in ((139, dict(exit_code=139)), (139, dict(exit_code=139, text_failed=True)), (65, dict(exit_code=0, text_failed=True, speed=9.0)),
                           (69, dict(exit_code=1)), (69, dict(exit_code=1, text_failed=True)), (1, dict(exit_code=1, speed=9.0)), (1, dict(exit_code=0)), (124, dict(exit_code=137, over=True)),
                           (1, dict(exit_code=139, ours=True)), (1, dict(exit_code=124, over=True, ours=True))):
            self.assertEqual(bf.end_code(**args), want, args)

    def test_a_line_of_the_campaign_names_the_file(self):
        cell = {"runtime": "litert-lm", "model_id": "example/m", "task": "short-chat",
                "opts": {"backend": "cpu", "beside": NEW, "engine-build": NEW, "file": "m.litertlm", "context-tokens": "2048"}}
        for beside, want in ((True, line(139)), (False, "litert-lm-cpu example/m short-chat rc=139\n")):
            with tempfile.TemporaryDirectory() as out, mock.patch.object(run_campaign.subprocess, "call", return_value=139), \
                    contextlib.redirect_stdout(io.StringIO()):
                opts = cell["opts"] if beside else {"backend": "cpu", "file": "m.litertlm"}
                self.assertEqual(run_campaign.run_cell_once({**cell, "opts": opts}, out, 1), 139)
                with open(os.path.join(out, "FAILURES.txt")) as fh:
                    self.assertEqual(fh.read(), want)

    def test_a_launch_that_was_cut(self):
        """at its own limit = the release's; at the night's end, or with an engine that stays on the phone = not said"""
        def cut(left, **env):
            with mock.patch.object(run_cell.beside_guard, "end_engine", return_value=left), mock.patch.dict(os.environ, env):
                return run_cell.end_of_cut("phone", time.time() - 5, 5)
        os.environ.pop("BENCH_SESSION_DEADLINE", None)
        self.assertEqual((cut(124), bf.what(cut(124))), (124, "timed out"))
        self.assertEqual(cut(124, BENCH_SESSION_DEADLINE=str(time.time() + 3600)), 124)
        self.assertEqual(cut(124, BENCH_SESSION_DEADLINE=str(time.time() + 3)), 1)
        self.assertEqual((cut(125), bf.what(125)), (125, None))


if __name__ == "__main__":
    unittest.main()

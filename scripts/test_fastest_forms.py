#!/usr/bin/env python3
"""The table of the fastest public forms (methodology/fastest-forms.tsv) and its check (scripts/check_fastest_forms.py): the table of this
repository against its lists and records, then small tables made here. No network, no device."""
import contextlib
import csv
import io
import json
import os
import re
import sys
import tempfile
import unittest
import unittest.mock

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_fastest_forms as forms  # noqa: E402
import fastest_forms  # noqa: E402
import form_answers  # noqa: E402
import render_leaderboard as board  # noqa: E402
from fastest_forms import one_model  # noqa: E402

COLUMNS = [*fastest_forms.COLUMNS, "name", "against", "package", "most", *forms.TRIED]
PINS = {"android_pins": {"llama.cpp": "b200", "litert-lm": "v0.21.0"}}
LOCK = {"arms": {"llama.cpp": {"tag": "b200"}, "litert-lm": {"default_tag": "v0.21.0"}}}
SCHEDULE = {"cells": "matrices/weekly.cells", "devices": {"s": {"identifier": "SM-1", "display": "Phone S"}, "p": {"identifier": "P 2", "display": "Phone P"}}}
CELL = "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat file=Qwen3-0.6B-Q4_K_M.gguf"
FILE = {"id": "f", "status": "file", "form": "4 bits: the plain file", "since": "-", "times": "Qwen3 0.6B @ short-chat, long-context-1024-gen256: decode_tps 1.3", "shows": "model_file~plain"}


def line(**x):
    base = {"id": "phone", "platform": "android", "devices": "all", "processor": "CPU", "runtime": "llama.cpp", "status": "fastest", "form": "b200, plain",
            "proof": "measured in turns", "found": "twice as fast", "source": "results", "times": "-", "shows": "-", "joins": {"fastest": "replaces", "open": "adds", "file": "adds, another file"}.get(x.get("status", "fastest"), "-"), "release": "b200", "since": "always",
            "checked_on": "2026-12-01", "watch": "github:ggml-org/llama.cpp", "trial": "-"}
    base.update(dict.fromkeys(forms.TRIED, "not tried" if x.get("status", "fastest") == "fastest" else "-"))
    base["name"] = "-" if x.get("status") in ("not taken", "kept") else "a short name"
    base["package"] = base["most"] = "-"
    base["against"] = "all: any" if x.get("times", "-") != "-" and x.get("proof", "measured in turns") in form_answers.MEASURED else "-"
    if x.get("processor", "CPU") != "CPU":
        base["tried_threads"] = "-"
    return {**base, **x}


def record(**x):
    base = dict.fromkeys(("model_file", "quantization", "source_record", "harness_stamp", "prefill_tps"), "")
    return {**base, "source": "r.json", "campaign": "2026-12-05-dashboard-v1-s-android", "platform": "android", "timestamp": "2026-12-05T01:00:00Z",
            "runtime": "llama.cpp", "engine_version": "b200", "model_id": "unsloth/Qwen3-0.6B-GGUF", "task": "short-chat", "decode_tps": "10", "device": "SM-1", **x}


def measured_models(measured):
    models = set()
    for model_id in measured:
        name = board.logical_model(model_id)
        models.add(one_model(name.split(" (")[0]))
        if name == model_id:    # Only a model without a short name goes by its repository too.
            models.add(one_model("/".join(model_id.split("/")[:2])))
    return models


class Made(unittest.TestCase):
    def table(self, *lines):
        path = os.path.join(self.root, "table.tsv")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# a remark\n" + "\t".join(COLUMNS) + "\n" + "".join("\t".join(x[c] for c in COLUMNS) + "\n" for x in lines))
        return forms.load(path)

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = self.dir.name
        os.mkdir(os.path.join(self.root, "matrices"))
        self.cells("weekly.cells", CELL)

    def tearDown(self):
        self.dir.cleanup()

    def cells(self, name, *lines):
        with open(os.path.join(self.root, "matrices", name), "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")

    def look(self, lines, records=(), pins=PINS, upstream=None):
        return forms.look(self.table(*lines), self.root, list(records), SCHEDULE, pins, LOCK, {}, {}, upstream)

    def test_only_a_model_without_a_short_name_goes_by_its_repository(self):
        models = measured_models(["org/Qwen3-0.6B/Qwen3-4B-Q4_K_M", "org/Other/Other-Q4_K_M"])
        self.assertIn(one_model("Qwen 3 4B"), models)
        self.assertNotIn(one_model("Qwen 3 0.6B"), models)
        self.assertIn(one_model("org/Other"), models)

    def test_a_fastest_form_needs_an_answer_for_every_kind_of_trial(self):
        for column in forms.TRIED:
            with self.subTest(column=column), self.assertRaisesRegex(forms.Broken, column):
                self.table(line(**{column: ""}))

    def test_a_table_that_is_not_whole_is_refused(self):
        for bad in ([line(), line()], [line(), line(id="b")], [line(devices="Phone S"), line(id="b")], [line(proof="heard")], [line(status="best")],
                    [line(times="any: decode_tps 0.9")], [line(times="any: speed 2")], [line(times="decode_tps 2")], [line(shows="engine_version b200")],
                    [line(since="-")], [line(since="not yet")], [line(found="")], [line(), line(id="k", status="kept")], [line(), line(id="o", status="open")],
                    [line(joins="-")], [line(joins="adds")], [line(tried_flags="yes")], [line(name="-")], [line(against="all: any")], [line(times="any: decode_tps 2", against="-")], [line(times="any: decode_tps 2", against="b200")], [line(name="x" * 71)], [line(), line(id="k", status="not taken", name="b1")], [line(tried_threads="-")], [line(processor="GPU", tried_threads="not tried")], [line(), line(id="k", status="not taken", tried_file="not tried")], [line(watch="-")], [line(watch="github:llama.cpp")], [line(watch="pypi:mlx-lm, pypi:mlx")], [line(), line(id="k", status="not taken", joins="adds")], [line(), line(**{**FILE, "times": "any: decode_tps 2"})],
                    [line(), line(**{**FILE, "form": "the plain file"})], [line(), line(**{**FILE, "shows": "-"})], [line(), line(**FILE), line(**{**FILE, "id": "g"})], [line(), line(id="o", status="open", since="-", times="any: decode_tps 2", trial="by hand: x")], [line(trial="android llama.cpp x")], [line(checked_on="today")]):
            with self.subTest(bad=bad[-1]), self.assertRaises(ValueError):
                self.table(*bad)
        self.assertEqual(len(self.table(line(tried_flags="open, not stated here yet"))), 1)
        self.assertEqual(len(self.table(line(devices="Phone S", tried_flags="2026-12-01 results/raw/2026-12-01-x-*"), line(id="b", devices="Phone P", watch="github:a/b; github:a/b@main"))), 2)

    def test_a_runtime_without_a_line_is_red_and_a_device_without_one_is_work(self):
        self.cells("other.cells", CELL + " backend=gpu engine-build=b200-snapdragon", "mac mlx-swift x/y asr-rtf-librispeech-82s")
        found = self.look([line()])
        self.assertEqual(len(found["red"]), 1)
        self.assertIn("no line for llama.cpp on android, GPU: 1 rows", found["red"][0])
        self.cells("other.cells", "# nothing")
        found = self.look([line(devices="Phone S")], [record(), record(device="P 2")])
        self.assertEqual(found["red"], [])
        self.assertIn("Phone P, CPU, llama.cpp: 1 numbers and no line for this device", [t for _, t in found["yellow"]])

    def test_a_new_record_in_an_older_form_is_red_until_a_line_gives_the_reason(self):
        old = record(engine_version="b199")
        self.assertIn("ran b199, not the form of phone", self.look([line()], [old])["red"][0])
        self.assertEqual(self.look([line()], [record()])["red"], [])
        self.assertEqual(self.look([line(checked_on="2026-12-05")], [old])["red"], [], "made before the form was written down")
        self.assertEqual(self.look([line(since="not yet", trial="by hand: x")], [old])["red"], [], "no list runs the form yet")
        self.assertEqual(self.look([line(since="2026-12-06")], [old])["red"], [])
        self.assertEqual(len(self.look([line(since="2026-12-04")], [old])["red"]), 1)
        self.assertEqual(self.look([line()], [dict(old, campaign="2026-12-05-trial")])["red"], [], "no page takes this session")
        self.assertEqual(self.look([line()], [dict(old, beside="two forms")])["rows"], [], "a session that compares two forms fills no table")
        kept = line(id="k", status="kept", since="-", shows="model_id~qwen3-0.6b", found="the newer build does not start")
        found = self.look([line(), kept], [old])
        self.assertEqual(found["red"], [])
        self.assertIn("1 numbers are kept on b200, plain: the newer build does not start. -", [t for _, t in found["yellow"]])
        self.assertEqual(len(self.look([line(), dict(kept, shows="model_id~qwen3-4b")], [old])["red"]), 1)

    def test_the_slower_file_of_the_same_release_is_red_too(self):
        first = line(shows="engine_version~snapdragon")
        self.assertEqual(len(self.look([first], [record()])["red"]), 1)
        self.assertEqual(self.look([first], [record(engine_version="b200-snapdragon")])["red"], [])
        either = line(shows="model_id!~qwen3 or engine_version~snapdragon; task~chat")
        self.assertEqual([len(self.look([either], [record(**x)])["red"]) for x in ({}, {"model_id": "a/gemma"}, {"engine_version": "b200-snapdragon"})], [1, 0, 0])

    def test_a_column_that_the_summary_lacks_leaves_it_to_the_day(self):
        flag = line(shows="engine_command~-ub 60", since="2026-12-04")
        self.assertEqual(self.look([flag], [record()])["red"], [])
        self.assertEqual(len(self.look([flag], [dict(record(), engine_command="llama-cli -t 4")])["red"]), 1)

    def test_a_weekly_row_that_names_an_older_build_is_red(self):
        row = CELL + " engine-build=b199-snapdragon"
        self.cells("weekly.cells", row)
        self.assertIn("matrices/weekly.cells:1: a weekly row runs b199-snapdragon", self.look([line()])["red"][0])
        for text in (CELL + " engine-build=b200-snapdragon", row + " exclude=known-fail", row + " beside=b199", CELL):
            self.cells("weekly.cells", text)
            self.assertEqual(self.look([line()])["red"], [], text)
        self.cells("weekly.cells", CELL)
        self.cells("once.cells", row)
        self.assertEqual(self.look([line()])["red"], [], "the weekly job does not run this list")

    def test_a_newer_release_asks_for_the_trial_again_and_is_not_red(self):
        tried = line(id="o", status="open", since="-", trial=CELL + " engine-build=b200-snapdragon", form="the other file")
        lines, newer = [line(trial=CELL), tried], {"android_pins": {"llama.cpp": "b201"}}
        for found, tag in ((self.look(lines, pins=newer), "pinned: b201"), (self.look(lines, upstream={"llama.cpp": "b250"}), "out: b250")):
            self.assertEqual(found["red"], [])
            text = next(t for x, t in found["yellow"] if x and x["id"] == "phone")
            self.assertIn(tag, text)
            self.assertIn(f"printf '%s\\n' '{CELL}' '{CELL} engine-build=b200-snapdragon' > trial.cells && ./bench matrix trial.cells --platform android", text)
        self.assertEqual(self.look(lines)["yellow"], [])
        self.assertEqual(self.look([line(release="b999")])["yellow"], [], "checked with a newer one than the pin")

    def test_a_measured_release_needs_no_second_trial(self):
        tried = line(id="k", status="not taken", release="b201")
        other = line(id="m", status="open", since="-", release="b201", proof="not measured", trial="by hand: x")
        pins = {"android_pins": {"llama.cpp": "b201"}}
        for extra, asked in (([tried], False), ([dict(tried, proof="not measured")], True),
                             ([dict(tried, release="b202")], True), ([dict(tried, devices="Another phone")], True),
                             ([tried, other], True)):
            found = self.look([line(), *extra], pins=pins)
            self.assertEqual(any("checked with b200" in text for _, text in found["yellow"]), asked, extra)

    def test_a_source_is_a_link_or_a_file_and_a_measured_form_names_its_records(self):
        os.makedirs(os.path.join(self.root, "results", "trials", "one"))
        for source, proof, wrong in (("results/trials/one; https://example.org", "measured in turns", 0), ("https://example.org", "measured in turns", 1),
                                     ("our trial", "not measured", 1), ("results/trials/two", "measured in turns", 1), ("results/raw/not-in-this-checkout", "measured in turns", 0),
                                     ("the cause: https://example.org", "by its maker's words", 0)):
            self.assertEqual(len(forms.sources(self.table(line(source=source, proof=proof)), self.root)), wrong, source)
        for folder, wrong in (("results/trials/one", 0), ("results/trials/two", 1), ("results/raw/not-in-this-checkout", 0)):
            self.assertEqual(len(forms.sources(self.table(line(source="https://example.org", proof="not measured", tried_flags="2026-12-01 " + folder)), self.root)), wrong, folder)

    def test_a_release_that_the_records_name_by_its_commit_carries_it(self):
        lock = {"arms": {**LOCK["arms"], "mlx-swift-lm": {"mac": {"tag": "3.34.0", "revision": "0123456789abcdef"}}}}
        for release, wrong in (("3.34.0", 1), ("3.34.0=ca661dc6885f", 1), ("3.34.0=0123456789ab", 0), ("3.33.0", 0)):
            x = line(platform="mac", processor="GPU", runtime="mlx-swift", release=release)
            found = forms.look(self.table(x, line(id="b")), self.root, [], SCHEDULE, PINS, lock, {}, {})
            self.assertEqual(len(found["red"]), wrong, (release, found["red"]))
            self.assertTrue(all("3.34.0=0123456789ab" in r for r in found["red"]))

    def test_versions(self):
        for version, want in (("v0.21.0", (0, 21, 0)), ("b13368-snapdragon", (13368,)), ("b11721-win-cuda-13.4-x64", (11721,)), ("3.33.0", (3, 33, 0)),
                              ("onnxruntime-genai 0.17.0 (release aar) + onnxruntime-android 1.30.0 (Maven)", (0, 17, 0)), ("main-20260821-selfbuilt", None),
                              ("ca661dc6885f8603e911746838b60d312439a368", None), ("1.0.0-10-gbd3c539", (1, 0, 0)), ("0.21.0.dev20261213", None), ("", None)):
            self.assertEqual(forms.numbers(version), want, version)
        self.assertTrue(forms.older("v0.9.0", "v0.21.0"))
        self.assertFalse(forms.older("v0.21.0", "0.21.0"))
        self.assertTrue(forms.older("main-20260821-selfbuilt", "v0.21.0"))
        mlx = "3.33.0=ca661dc6885f"      # the records of MLX hold a commit
        self.assertEqual([forms.older(v, mlx) for v in ("ca661dc6885f8603e911746838b60d312439a368", "60bd0d7880c82980f9481f8be78862e9b63c58a3", "3.33.0", "3.32.3", "3.33.1")], [False, True, False, True, False])
        self.assertFalse(forms.older(mlx, "3.33.0"))
        self.assertEqual([forms.older(v, mlx) for v in ("0.33.1", "0.34.0", "0.33.0", "0.32.6")], [False, False, True, True], "3.33.0 is built on mlx-swift 0.33.0")
        self.assertEqual([forms.older(v, "0.33.1") for v in (mlx, "3.33.1", "3.34.0")], [True, False, False])

    def told(self, *lines, mine=(), theirs=(), upstream=None):
        """The kinds of the answers about a lead of 1.9 that LiteRT-LM has over llama.cpp here, and the last answer."""
        litert = line(id="l", runtime="litert-lm", release="v0.21.0", form="v0.21.0")
        ahead = record(runtime="litert-lm-cpu", engine_version="v0.21.0", model_id="litert-community/Qwen3-0.6B", **{"decode_tps": "19", **dict(mine)})
        got = forms.leads(self.look([litert, *lines], [ahead, record(**dict(theirs))], upstream=upstream))
        self.assertTrue(all((a["runtime"], b["runtime"], metric) == ("litert-lm-cpu", "llama.cpp", "decode_tps") for a, b, metric, *_ in got))
        return [k for *_, k, _ in got], got[-1][-1] if got else None

    def test_package_prompt_time_gives_no_first_token_lead(self):
        def leads(stamp):
            rows = [dict(record(runtime=arm, ttft_ms=ms, harness_stamp=stamp), shown="Mac", model="M", place=("mac", "GPU", arm))
                    for arm, ms in (("mlx-lm", "50"), ("mlx-swift", "300"))]
            return [metric for _, _, metric, *_ in forms.leads(dict(rows=rows, beside=[], lines=[], newer={}))]
        self.assertEqual(leads("mlx-lm-mac-v1-2026-12-23"), [])
        self.assertEqual(leads(forms.prompt_clock.OUR_CLOCK_IN_PYTHON), ["ttft_ms"])

    def test_the_three_answers_about_a_lead(self):
        def form(size, who="Qwen3 0.6B @ short-chat", **x):
            return line(times=f"{who}: decode_tps {size}", since="not yet", trial="by hand: x", **x)
        def open_(**x):
            return line(**{"id": "o", "status": "open", "since": "-", "shows": "model_file~never", "trial": "by hand: x", "joins": "replaces", **x})
        for want, why, lines, more in (
                (1, "both ran the fastest form known", [line()], {}),
                (1, "tried, and not faster", [line(), line(id="k", status="not taken")], {}),
                (1, "a flag that nobody says is faster", [line(), open_(proof="not measured")], {}),
                (2, "measured here, larger than the lead", [form("5.5")], {}),
                (2, "measured here, and 3 % of the lead would be left", [form("1.85")], {}),
                (2, "measured on two days", [form("5.5", proof="measured, not in turns")], {}),
                (2, "a bound from a trial could turn it too", [form("<2")], {}),
                (2, "the build and the flag together", [form("1.5"), open_(times="Qwen3 0.6B @ short-chat: decode_tps 1.3", joins="adds")], {}),
                (3, "each of the two leaves enough of the lead, and nobody measured them together", [form("1.5"), open_(times="Qwen3 0.6B @ short-chat: decode_tps 1.3", joins="adds?")], {}),
                (2, "one of the two is enough by itself", [form("1.5"), open_(times="Qwen3 0.6B @ short-chat: decode_tps 1.85", joins="adds?")], {}),
                (2, "measured on this phone against the release that ran", [form("5.5", against="Phone S: b150, b200")], {}),
                (3, "measured on the other phone", [form("5.5", against="Phone P: any")], {}),
                (3, "measured against another release than the row ran", [form("5.5", against="all: b150")], {}),
                (3, "measured in another task", [line(times="Qwen3 0.6B: decode_tps ~5.5; Qwen3 0.6B @ long-context-1024-gen256: decode_tps 5.5", since="not yet", trial="by hand: x")], {}),
                (3, "measured here, too little to turn it", [form("1.5")], {}),
                (3, "the flag was measured on another model", [form("1.5"), open_(times="any: decode_tps ~1.3", joins="adds")], {}),
                (3, "measured on another model or phone", [form("~5.5")], {}),
                (3, "measured, and this model is not named", [form("5.5", who="any")], {}),
                (3, "nobody knows how much", [form("any")], {}),
                (3, "its maker's number", [form("5.5", proof="by its maker's words")], {}),
                (3, "one launch a side", [form("5.5", proof="measured once")], {}),
                (3, "a bound that nobody measured", [line(), open_(times="Qwen3 0.6B: decode_tps <5.5", proof="not measured")], {}),
                (3, "the row ran an older release", [line(checked_on="2026-12-06")], {"theirs": {"engine_version": "b100"}}),
                (3, "a newer release has a line and no size", [line(), open_(release="b201", proof="not measured", shows="-")], {}),
                (3, "a newer release is out and has no line", [line()], {"upstream": {"llama.cpp": "b300"}}),
                (1, "the release that is out is the one that ran", [line()], {"upstream": {"llama.cpp": "b200"}})):
            with self.subTest(why):
                kinds, got = self.told(*lines, **more)
                self.assertEqual(kinds, [want], got)
                self.assertEqual(bool(got.notes) or got.factor > 1, want > 1)
        notes = [(n.name, n.size, n.by) for lines in ([form("5.5", proof="by its maker's words")], [form("~5.5")], [form("any")], [line(), open_(times="Qwen3 0.6B: decode_tps <5.5", proof="not measured")]) for n in self.told(*lines)[1].notes]
        self.assertEqual(notes, [("a short name", 5.5, "maker"), ("a short name", 5.5, "elsewhere"), ("a short name", None, ""), ("a short name", 5.5, "bound")])
        self.assertEqual([(n.name, n.size) for n in self.told(line(), upstream={"llama.cpp": "b300"})[1].notes], [("b300", None)])
        self.assertEqual(self.told(line(), mine={"prefill_tps": "90"}, theirs={"prefill_tps": "10"})[0], [1], "the short chat has no prompt speed")
        self.assertEqual(self.told(form("5.5"), theirs={"model_file": "Qwen3-0.6B-Q8_0.gguf"}, mine={"model_file": "x_int4.litertlm"})[0], [], "8 bits and 4 bits are never set against each other")
        got = form_answers.Answer(1.8, [], [])
        self.assertEqual([form_answers.kind(got, 1.95), form_answers.kind(got, 1.95, line=1.10)], [3, 2], "between two sessions 10 % have to be left")
        for used, line_, exact in (([], 1.05, 2.1), ([], 1.10, 2.2), ([{"package": "faster"}], 1.05, 2.2)):      # exactly the size and the room: not larger, so no order
            got = form_answers.Answer(2.0, used, [])
            self.assertEqual([form_answers.kind(got, lead, line=line_) for lead in (exact - .001, exact, exact + .001)], [2, 2, 3], (used, line_))

    def test_how_much_a_lighter_file_may_gain_where_it_did_not_run(self):
        def file(most, times="Qwen3 0.6B: decode_tps ~1.1; Qwen3 0.6B @ native-benchmark-1024x256: decode_tps 1.1", **x):
            return line(**{"id": "o", "status": "open", "since": "-", "shows": "model_file~never", "trial": "by hand: x", "joins": "adds, another file", "times": times, "most": most, **x})
        for word, x, want in (
                ("no size of a step is known: the order stays with the note", file("-"), (3, 1, [], False)),
                ("the file could turn a lead of 1.9 in this task", file("Qwen3 0.6B: decode_tps 1.85"), (2, 1.85, ["o"], True)),
                ("it could not", file("Qwen3 0.6B: decode_tps 1.5"), (3, 1.5, ["o"], True)),
                ("the size of another model", file("Qwen3 4B: decode_tps 1.85", times="Qwen3 0.6B, Qwen3 4B: decode_tps ~1.1; Qwen3 4B @ native-benchmark-1024x256: decode_tps 1.1"), (3, 1, [], False)),
                ("measured in this task: the measured size counts", file("Qwen3 0.6B: decode_tps 1.85", times="Qwen3 0.6B @ short-chat: decode_tps 1.1"), (3, 1.1, ["o"], False)),
                ("`times` says nothing about this task", file("Qwen3 0.6B: decode_tps 1.85", times="Qwen3 0.6B @ native-benchmark-1024x256: decode_tps 1.1"), (2, 1.85, ["o"], True)),
                ("a line for every phone, measured on the other one", file("Qwen3 0.6B: decode_tps 1.85", against="Phone P: any"), (3, 1, [], False)),
                ("measured in this task with another release: the bytes are the same", file("Qwen3 0.6B: decode_tps 1.85", times="Qwen3 0.6B @ short-chat: decode_tps 1.1", against="all: b150"), (2, 1.85, ["o"], True)),
                ("measured on the other phone alone", file("Qwen3 0.6B: decode_tps 1.85", devices="Phone P"), (1, 1, [], False))):
            with self.subTest(word):
                kinds, got = self.told(line(), x)
                self.assertEqual((kinds, got.factor, [y["id"] for y in got.used], got.most), ([want[0]], *want[1:]))
                self.assertFalse(got.foreign)
                self.assertEqual(len(got.notes), 0 if want[0] == 1 or "in this task: the" in word else 1)
        kinds, got = self.told(line(), file("Qwen3 0.6B: decode_tps 1.85"), theirs={"model_file": "never"})
        self.assertEqual((kinds, got.factor), ([1], 1), "the number ran the form")
        bare = [{k: v for k, v in x.items() if k != "most"} for x in self.table(line(), file("-"))]
        self.assertEqual(form_answers.answer(dict(record(), place=("android", "CPU", "llama.cpp"), shown="Phone S", model="Qwen3 0.6B"), bare, "decode_tps").factor, 1, "a table without the column gives no such size")
        for bad in (file(""), file("much"), file("Qwen3 0.6B: prefill_tps 1.85", times="Qwen3 0.6B @ native-benchmark-1024x256: decode_tps 1.1 prefill_tps 1.1"), file("Qwen3 0.6B: decode_tps 1.05"), file("Qwen3 0.6B: decode_tps ~1.85"), file("Qwen3 0.6B: decode_tps any"), file("any: decode_tps 1.85"), file("Qwen3 4B: decode_tps 1.85"), file("Qwen3 4B: decode_tps 1.85", times="Qwen3 0.6B: decode_tps ~1.1"),
                    file("any @ short-chat: decode_tps 1.85"), file("Qwen3 0.6B @ long-context-1024-gen256: decode_tps 1.85"), file("Qwen3 0.6B: decode_tps 1.85; any @ short-chat: decode_tps 1.85"),
                    file("Qwen3 0.6B: decode_tps 1.85", proof="not measured"), line(id="o", most="Qwen3 0.6B: decode_tps 1.85")):
            with self.subTest(bad=bad["most"]), self.assertRaises(ValueError):
                self.table(line(devices="Phone P"), bad) if bad["status"] == "fastest" else self.table(line(), bad)

    def test_transfer_needs_the_same_file_change(self):
        x = line(id="o", status="open", since="-", trial="by hand: x", joins="adds, another file",
                 times="Qwen3 4B @ native-benchmark-1024x256: decode_tps 1.1; Qwen3 0.6B: decode_tps any",
                 most="Qwen3 0.6B: decode_tps 1.85", against="Phone S: any",
                 shows="model_file~light or model_file!~heavy")
        for change in (dict(against="all: any"), dict(joins="adds"), dict(shows="model_file~light"),
                       dict(times="Qwen3 4B @ native-benchmark-1024x256: decode_tps 1.1")):
            with self.subTest(change), self.assertRaises(ValueError):
                self.table(line(), dict(x, **change))
        for name in ("heavy", "light", "other", ""):
            _, got = self.told(line(), x, theirs={"model_file": name})
            self.assertEqual((got.foreign, got.factor), (True, 1.85) if name == "heavy" else (False, 1))

    def test_our_own_build_beside_the_maker_s_package(self):
        def package(**x):
            return line(**{"id": "p", "status": "open", "package": "unpaired", "proof": "not measured", "shows": "engine_artifact~wheel", "since": "-", "trial": "by hand: x", "joins": "replaces", **x})
        def paired(who, size="1.2", **x):
            return package(proof="measured in turns", times=f"{who} @ short-chat: decode_tps {size}", **x)
        own = {"engine_artifact": "own.exe sha256:1"}
        for word, x, theirs, says, kind, factor in (
                ("never paired", package(), own, "unpaired", 3, 1),
                ("a record that does not name its file is not taken for the package", package(), {}, "unpaired", 3, 1),
                ("the row ran the package", package(), {"engine_artifact": "the-wheel.whl"}, "", 1, 1),
                ("the package gained less than the lead of 1.9", paired("Qwen3 0.6B", package="faster"), own, "faster", 3, 1.2),
                ("a lead that is not larger than the gain and a tenth", paired("Qwen3 0.6B", "1.75", package="faster"), own, "faster", 2, 1.75),
                ("a lead that is a little larger than that", paired("Qwen3 0.6B", "1.72", package="faster"), own, "faster", 3, 1.72),
                ("a size from another release", paired("Qwen3 0.6B", "1.75", package="faster", against="all: b150"), own, "unpaired", 3, 1),
                ("faster with another model, whose size the line does not give to this one", paired("Qwen3 4B", "1.75", package="faster"), own, "other", 3, 1),
                ("a size taken over, and the lead is larger than that", paired("Qwen3 0.6B @ short-chat: decode_tps ~1.2; Qwen3 4B", package="faster"), own, "over", 3, 1.2),
                ("a size taken over, and the lead is not larger", paired("Qwen3 0.6B @ short-chat: decode_tps ~1.75; Qwen3 4B", "1.75", package="faster"), own, "over", 2, 1.75),
                ("the file runs another way than the measured one", paired("Qwen3 0.6B @ short-chat: decode_tps ~1.75; Qwen3 4B", "1.75", package="faster"),
                 {**own, "model_file": "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"}, "other", 3, 1),
                ("it ran this task too, and is faster at the first word alone", package(proof="measured in turns", package="faster", times="Qwen3 0.6B @ short-chat: ttft_ms 1.3"), own, "", 1, 1),
                ("it ran another task of this model", package(proof="measured in turns", package="faster", times="Qwen3 0.6B @ long-context-1024-gen256: ttft_ms 1.3"), own, "faster", 3, 1),
                ("shown the same", paired("Qwen3 0.6B", package="same"), own, "", 1, 1)):
            with self.subTest(word):
                kinds, got = self.told(line(), x, mine={"engine_artifact": ""}, theirs=theirs)
                note = ("a short name", factor, f"the maker's own package replies {factor:.1f} times as fast as our build here") if factor > 1 and says == "faster" else \
                    ("a short name", None, f"our own build; the maker's package is faster, {factor:.1f} times with Qwen3 4B, short chat") if says == "over" else ("a short name", None, form_answers.SAYS[says])
                self.assertEqual((kinds, got.factor, [(n.name, n.size, n.says) for n in got.notes]), ([kind], factor, [note] if says else []))
                self.assertEqual([y["id"] for y in got.used], ["p"] if factor > 1 else [])
        lines = self.table(line(), dict(paired("x", package="faster"), times="Qwen3 0.6B: decode_tps ~1.5; Qwen3 0.6B @ short-chat: decode_tps 1.75; Qwen3 4B @ short-chat: decode_tps 1.5; Qwen3 0.6B @ native-benchmark-1024x256: decode_tps ~1.3 ttft_ms ~3; Qwen3 4B @ native-benchmark-1024x256: decode_tps 1.3"))
        row = dict(record(**own), place=("android", "CPU", "llama.cpp"), shown="Phone S", model="Qwen3 0.6B")
        for word, x, metric, want in (("its own", {}, "decode_tps", (1.75, True)), ("no size of this kind", {}, "prefill_tps", (None, False)), ("none for this task", {}, "ttft_ms", (None, False)), ("taken over", {"task": "native-benchmark-1024x256"}, "ttft_ms", (3.0, False)),
                                      ("the task has another model's", {"task": "native-benchmark-1024x256"}, "decode_tps", (1.3, False)), ("the task has none", {"task": "long-context-1024-gen256"}, "decode_tps", (1.5, False)),
                                      ("a model that the line does not name", {"model": "Gemma 4 E2B"}, "decode_tps", (None, False)), ("other threads", {"runtime": "llama.cpp-threads8"}, "decode_tps", (1.75, False)),
                                      ("the package itself", {"engine_artifact": "the-wheel.whl"}, "decode_tps", (None, False)), ("another release", {"engine_version": "b150"}, "decode_tps", (1.75, True))):
            with self.subTest(word):
                self.assertEqual(form_answers.package_size(dict(row, **x), lines, metric), want)
        self.assertEqual([form_answers.borrowed(dict(row, **x), lines, "decode_tps") for x in ({"task": "long-context-1024-gen256"}, {"task": "native-benchmark-1024x256"}, {"runtime": "llama.cpp-threads8"})],
                         ["Qwen3 4B, short chat", "Qwen3 4B, 1,024 / 256", "Qwen3 0.6B, short chat"])
        self.assertEqual(form_answers.borrowed(dict(row, task="native-benchmark-1024x256"), lines, "ttft_ms"), "another model")
        self.assertEqual(set(form_answers.SAYS), {"", "unpaired", "faster", "other"})
        bare = [{k: v for k, v in x.items() if k != "package"} for x in self.table(line(id="o", times="Qwen3 0.6B @ short-chat: decode_tps 1.5", since="not yet", trial="by hand: x"))]
        self.assertEqual(form_answers.answer(row, bare, "decode_tps").factor, 1.5, "a table without the column is one where no maker's package is known")
        for bad in (package(package="new"), package(shows="-"), package(package="faster"), paired("Qwen3 0.6B")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.table(line(), bad)

    def test_a_number_asks_the_table_once(self):
        row, first, second = {"model": "Qwen3 0.6B"}, [line()], [line(id="o", status="open")]
        asked = ((row, first, "decode_tps"), (dict(row), first, "decode_tps"), (row, first, "ttft_ms"), (dict(row, model="Qwen3 4B"), first, "decode_tps"), (row, second, "decode_tps"))
        with unittest.mock.patch.object(board, "_FORM_ANSWERS", {}), unittest.mock.patch.object(form_answers, "answer", side_effect=lambda *x: x) as table:
            for *of, metric in asked:
                with unittest.mock.patch.object(board, "form_row", return_value=of):
                    self.assertEqual(board.form_answer("android", "short-chat", ("llama.cpp", {}), metric), (*of, metric))
        self.assertEqual([x.args for x in table.call_args_list], [asked[0], *asked[2:]], "only the second question was the same")

    def test_joined_gives_the_factor_and_the_lines_it_comes_from(self):
        def of(*lines, metric="decode_tps"):
            r = dict(record(), model="Qwen3 0.6B", day="2026-12-05")
            factor, used = fastest_forms.joined([(x, fastest_forms.factors(x, r)) for x in self.table(*lines)], metric)
            return factor, [x["id"] for x in used]
        plain = line(times="any: decode_tps 2 prefill_tps any")
        build, flag, file = (line(id=n, status="open", joins=j, since="-", times=f"any: decode_tps {f}", shows="model_file~never", trial="by hand: x")
                             for n, j, f in (("build", "replaces", 3), ("flag", "adds", "~1.5"), ("file", "adds?, another file", "<1.2")))
        self.assertEqual(fastest_forms.joined([], "decode_tps"), (1, []))
        self.assertEqual(of(plain), (2, ["phone"]))
        self.assertEqual(of(plain, build), (3, ["build"]), "one build replaces the other")
        factor, ids = of(plain, build, flag, file)
        self.assertAlmostEqual(factor, 3 * 1.5 * 1.2)
        self.assertEqual(sorted(ids), ["build", "file", "flag"], "estimates and bounds count")
        self.assertIsNone(of(plain, metric="prefill_tps")[0], "a gain without a size is no number")
        self.assertEqual(of(plain, metric="ttft_ms"), (1, []))

    def test_a_slower_file_with_the_faster_one_beside_it_is_in_no_lead(self):
        heavy, plain = record(model_file="heavy-Q4.gguf"), record(model_file="plain-Q4.gguf", decode_tps="13")
        table = [line(), line(**FILE)]
        found = self.look(table, [heavy, dict(heavy, model_file="heavy-Q8.gguf")])
        self.assertEqual([[r["model_file"] for r in rows] for _, rows in found["file"]], [["heavy-Q4.gguf"]])
        found = self.look(table, [heavy, plain])
        self.assertEqual((found["file"][0][1], [r["model_file"] for r in found["beside"][0][1]]), ([], ["heavy-Q4.gguf"]))
        self.assertEqual(len(self.look(table, [heavy, dict(plain, task="long-context-1024-gen256")])["file"][0][1]), 1, "another task")
        litert = record(runtime="litert-lm-cpu", engine_version="v0.21.0", model_id="litert-community/Qwen3-0.6B", decode_tps="19")
        told = forms.leads(self.look([line(id="l", runtime="litert-lm", release="v0.21.0"), *table], [litert, heavy, plain]))
        self.assertEqual([(b["model_file"], k) for _, b, _, _, k, _ in told], [("plain-Q4.gguf", 1)])
        told = forms.leads(self.look([line(id="l", runtime="litert-lm", release="v0.21.0"), *table], [litert, heavy]))
        self.assertEqual([(b["model_file"], k, got.factor) for _, b, _, _, k, got in told], [("heavy-Q4.gguf", 3, 1.3)])
        self.assertTrue(form_answers.ran("ca661dc6885f8603", "3.33.0=ca661dc6885f") and form_answers.ran("b13368-snapdragon", "b13368") and not form_answers.ran("main-1-selfbuilt", "b13368"))
        for name, want in (("gemma-4-e2b-it-qat-OptiQ-4bit", "4"), ("Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", "4"), ("LFM3-1.7B_mixed_int4_ekv2048.litertlm", "4"),
                           ("Qwen3.5-0.8B_mixed48_h1024.litertlm", "4"), ("Qwen3-0.6B-Q8_0.gguf", "8"), ("MiniCPM5-2B_int8_v0200.litertlm", "8"), ("model.onnx", None)):
            self.assertEqual(forms.width(record(model_id="x/y", model_file=name)), want, name)


class TheTrialFolders(unittest.TestCase):
    """A log below results/trials holds the command of a launch and what the program printed, a record what the runner measured."""
    NOT_IN_A_LOG = {
        "a mark of the script that started the launch": re.compile(r"^[A-Z]{2,}\d*_(?:LAUNCH|COMMAND|END|DONE)\b", re.M),
        "a file that a script stops at": re.compile(r"/[\w./-]*_stop\b|\becho STOPPED\b"),
        "names of other programs": re.compile(r'"(?:busyOthers|others)"\s*:\s*\[\s*"'),
        "a home folder": re.compile(r"/(?:Users|home)/\w|(?i:[a-z]:\\+users\\+\w)"),
    }

    def wrong(self, text):
        return [what for what, words in self.NOT_IN_A_LOG.items() if words.search(text)]

    def test_no_log_says_more_than_the_command_and_the_output(self):
        folder, told, read = os.path.join(forms.ROOT, "results", "trials"), [], 0
        for where, _, names in sorted(os.walk(folder)):
            for name in sorted(names):
                with open(os.path.join(where, name), encoding="utf-8", errors="replace") as fh:
                    told += [f"{os.path.relpath(os.path.join(where, name), folder)}: {what}" for what in self.wrong(fh.read())]
                read += 1
        self.assertEqual(told, [])
        self.assertGreater(read, 300)

    def test_what_is_found_and_what_is_not(self):
        for text, what in (("$ x\nRUN2_LAUNCH n=1", 0), ("RUN_DONE launches=4", 0), ("if [ -e /data/local/tmp/a_stop ]; then exit 9; fi", 1), ("then echo STOPPED; exit 9", 1),
                           ('{"busyOthers": ["editor:21%"]}', 2), ('"others": [ "editor:21%"', 2), ("/Users/someone/models", 3), ("ls /home/someone", 3), (r"C:\Users\someone\models", 3), (r"c:\\users\\someone", 3)):
            self.assertEqual(self.wrong(text), [list(self.NOT_IN_A_LOG)[what]], text)
        for text in ("$ llama-cli -m a.gguf -n 256", "main: n_launch = 1", '"finish": "max_tokens_or_stop"', '"busyOthers": []', '"others": 3', r"C:\models\a.gguf", "/data/local/tmp/trial/a", "STOPPED"):
            self.assertEqual(self.wrong(text), [], text)


class TheTableOfThisRepository(unittest.TestCase):
    def test_swift_release_trial_files(self):
        line = next(x for x in fastest_forms.table() if x["id"] == "ios-gpu-mlx-3.31")
        self.assertEqual(line["source"].split("; ")[0], "results/trials/2026-12-28-mlx-swift-lm-3.31.4-iphone18pro-gpu")
        with open(os.path.join(forms.ROOT, line["source"], "launches.tsv"), encoding="utf-8") as fh:
            launches = list(csv.DictReader(fh, delimiter="\t"))
        for model in {r["model"] for r in launches}:
            rows = [r for r in launches if r["model"] == model]
            self.assertEqual([r["release"] for r in rows], ["3.33.0", "3.31.4"] * 3)
            self.assertFalse(board._in_turns(*[dict(launches=[r["started_jst"] for r in rows if r["release"] == release])
                                               for release in ("3.33.0", "3.31.4")]))
        self.assertEqual(line["proof"], "measured, not in turns")
        self.assertIn("3.33.0 ran first each time", line["found"])
        self.assertTrue(line["trial"].startswith("by hand: "))
        with self.subTest("trial alone"):
            self.assertNotIn("results/summary", line["source"])
            self.assertNotIn("60bd0d78", str(line["shows"]))
        for model, task, file, other, gain in (
                ("Qwen3 1.7B", "long-context-1024-gen256", "Qwen/Qwen3-1.7B-MLX-4bit", "mlx-community/Qwen3-1.7B-8bit", 1.089),
                ("Gemma 4 E2B", "native-benchmark-1024x256", "mlx-community/gemma-4-e2b-it-4bit", "mlx-community/gemma-4-e2b-it-qat-OptiQ-4bit", 1.033)):
            row = dict(record(), model=model, model_id=file, task=task, place=forms.place_of(line), shown="iPhone 18 Pro", engine_version="ca661dc6885f")
            self.assertEqual(fastest_forms.known(row, [line]).gains["decode_tps"], gain)
            with self.subTest(file=other):
                self.assertIsNone(fastest_forms.known(dict(row, model_id=other), [line]))

    def test_mac_file_bound(self):
        lines = forms.load(os.path.join(forms.ROOT, forms.TABLE))
        change = dict(next(x for x in lines if x["id"] == "mac-gpu-llama.cpp-q4_0"), most="Qwen3 4B: decode_tps 1.101",
                      times=fastest_forms.read_times("Qwen3 0.6B @ native-benchmark-1024x256: decode_tps 1.08; "
                                                     "Qwen3 4B @ long-context-1024-gen256: decode_tps any", "a line whose file ran with another model"))
        row = dict(record(), model="Qwen3-4B", model_file="Qwen3-4B-Q4_K_M.gguf", shown="Mac Studio (M4 Max)",
                   place=("mac", "GPU", "llama.cpp"), task="long-context-1024-gen256")
        for other in (dict(shown="another Mac"), dict(place=("mac", "CPU", "llama.cpp")),
                      dict(place=("mac", "GPU", "litert-lm")), dict(model_file="Qwen3-4B-Q5_K_M.gguf"),
                      dict(model_file="Qwen3-4B-Q4_0-pure.gguf"), dict(task="short-chat"), dict(task="native-benchmark-1024x256")):
            self.assertFalse(form_answers.answer(dict(row, **other), [change], "decode_tps").foreign)
        got = form_answers.answer(row, [change], "decode_tps")
        self.assertEqual((got.foreign, got.factor), (True, 1.101))
        self.assertIsNone(fastest_forms.known(row, [change]))
        self.assertEqual(board.note_words("another public form of llama.cpp " + board._form_size(got)), "lighter file not run here")
        self.assertIn("lighter file", board._form_size(got))
        self.assertNotRegex(board._form_size(got), r"\d|times|faster")
        self.assertEqual([form_answers.kind(got, lead) for lead in (1.065, 1.088, 1.153, 1.16)], [2, 2, 2, 3])

    def test_mac_measurements_belong_to_one_chip(self):
        old, new = "Mac Studio (M4 Max)", "Mac Studio (M9 Max)"
        lines = fastest_forms.table()
        for x in lines:
            if x["platform"] == "mac" and x["proof"].startswith("measured"):
                self.assertIsNotNone(x["devices"], x["id"])
        base = record(platform="mac", device=new, model_file="Qwen3-0.6B-Q4_K_M.gguf", engine_version="b13368",
                      task="native-benchmark-1024x256")
        row, = forms.newest_rows([base], SCHEDULE)
        for device in (new, "MacBook Air (M3)"):
            here = dict(row, shown=device)
            self.assertIsNone(fastest_forms.known(here, lines))
            self.assertEqual(fastest_forms.state(here, lines), "not tried on this Mac")
            for task in (here["task"], "short-chat"):
                self.assertEqual(form_answers.answer(dict(here, task=task), lines, "decode_tps"), form_answers.Answer(1, [], []))
        here = dict(row, shown=old)
        self.assertEqual(fastest_forms.known(here, lines).gains["decode_tps"], 1.08)
        self.assertEqual(form_answers.answer(here, lines, "decode_tps").factor, 1.08)
        self.assertEqual(fastest_forms.state(here, lines), "faster")
        self.assertEqual(fastest_forms.factors(fastest_forms.known(here, lines).line, row), {})
        self.assertFalse(list(forms.mac_trials(lines, old)))
        mlx = dict(row, place=("mac", "GPU", "mlx-swift"), runtime="mlx-swift", model="Gemma 4 E2B",
                   model_id="mlx-community/gemma-4-e2b-it-qat-OptiQ-4bit", engine_version="3.33.0", task="long-context-1024-gen256")
        self.assertIsNone(fastest_forms.known(mlx, lines))
        self.assertEqual(form_answers.answer(mlx, lines, "decode_tps"), form_answers.Answer(1, [], []))
        self.assertEqual(form_answers.answer(dict(mlx, shown=old), lines, "decode_tps").factor, 1.16)
        with tempfile.TemporaryDirectory() as root:
            os.mkdir(os.path.join(root, "matrices"))
            found = forms.look([x for x in lines if forms.place_of(x) == row["place"]], root, [base], SCHEDULE, PINS, LOCK, {}, {})
        work = [text for x, text in found["yellow"] if new in text]
        self.assertEqual(len(work), 1)
        for word in ("GPU, llama.cpp", "not tried on this Mac", "-ub 2048", "Q4_0", "Q4_K_M"):
            self.assertIn(word, work[0])

    def test_mac_limits_and_clocks(self):
        new = "Mac Studio (M9 Max)"
        measured = board.widths.line("mac", "GPU", "ttft_ms", "short-chat", "Mac16,9")
        self.assertEqual(board.widths.width("mac", "GPU", "ttft_ms", "short-chat", "Mac16,9"), float(measured["width_percent"]))
        self.assertIsNone(board.widths.line("mac", "GPU", "ttft_ms", "short-chat", new))
        self.assertEqual(board._reserved_line("mac", ("llama.cpp", {"device": new}), "ttft_ms")["how"], "by its design")
        self.assertEqual(board._reserved_line("mac", ("llama.cpp", {"device": "Mac16,9"}), "ttft_ms")["how"], "measured")
        for device in (new, "Mac16,9"):
            line = board.prompt_clock.usual_step(record(platform="mac", runtime="litert-lm", device=device), "")
            self.assertEqual(line["whole"] == "1.2448", device == "Mac16,9")

    def test_the_leads_that_the_trials_of_2026_12_23_are_about(self):
        # The trials explain the leads on that day. A later run can change either side of a lead.
        newest = forms.newest_rows

        def on_trial_day(rows, schedule):
            return newest((r for r in rows if os.path.basename(r["campaign"])[:10] <= "2026-12-23"), schedule)

        with unittest.mock.patch.object(forms, "newest_rows", on_trial_day):
            _, found = forms.run(forms.ROOT)
        told = {(b["shown"], b["place"][1], b["model"]): k for a, b, metric, _, k, _ in forms.leads(found)
                if (a["place"][2], b["place"][2], metric, b["task"]) == ("litert-lm", "llama.cpp", "prefill_tps", "long-context-1024-gen256")}
        for device, place, model, want in (("Galaxy S26", "GPU", "Qwen 3 1.7B", 2), ("Galaxy S26", "GPU", "Qwen 3 4B", 2), ("Galaxy S26", "CPU", "Gemma 4 E2B", 3)):
            self.assertEqual(told[device, place, model], want, (device, place, model))

    def test_every_runtime_and_place_has_a_line_and_nothing_is_red(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = forms.main(["--next", "--rows", "--leads"])
        self.assertEqual((code, err.getvalue()), (0, ""), out.getvalue()[:4000] + err.getvalue())

    def test_the_report_has_one_line_and_once_a_week_the_list(self):
        short, whole = forms.report(forms.ROOT, False), forms.report(forms.ROOT, True)
        self.assertEqual((len(short), whole[0]), (1, short[0]))
        self.assertRegex(short[0], r"^\d+ numbers, \d+ not in that form or on an older release; 0 red, \d+ to do: ")
        self.assertGreater(len(whole), 5)
        with tempfile.TemporaryDirectory() as empty:
            self.assertRegex(forms.report(empty, True)[0], "^not known, the table could not be read: FileNotFoundError")

    def test_no_number_is_told_of_the_form_it_ran_in(self):
        lines, found = forms.run(forms.ROOT)
        for r in found["rows"]:
            told = fastest_forms.known(r, lines)
            if told:
                marks = [text for group in told.line["shows"] for _, wanted, text in group if wanted]
                held = " ".join(str(r[c]) for c in ("runtime", "engine_version", "engine_artifact", "model_id", "model_file", "harness_stamp", "run_flags")).lower()
                newer = told.line["status"] != "fastest" or not forms.older(r["engine_version"], told.line["release"])
                self.assertFalse(newer and (all(m in held for m in marks) if marks else told.line["since"] != "not yet" and not told.line["shows"]), (told.line["id"], held))

    def test_what_the_table_says_of_our_rows_is_true(self):
        lines = forms.load(os.path.join(forms.ROOT, forms.TABLE))
        with open(os.path.join(forms.ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            rows = [dict(r, engine=fastest_forms.engine(r["runtime"]), folder=r["campaign"].split("/")[-1]) for r in csv.DictReader(fh)]
        told = 0
        for x in lines:
            mine = [r for r in rows if (r["platform"], board.place(r["platform"], r["runtime"]), r["engine"]) == forms.place_of(x)]
            for release, runtime in re.findall(r"(\S+) has rows of its own|rows of its own as (\S+)", x["form"] + " " + x["found"]):
                self.assertTrue(any(release in r["engine_version"] for r in mine) if release else any(r["engine"] == runtime for r in rows), (x["id"], release or runtime))
                told += 1
            for revision in re.findall(r"our rows ran the revision ([0-9a-f]{8})", x["found"]):
                self.assertTrue(any(r["engine_version"].startswith(revision) for r in mine), x["id"])
                told += 1
            if "Both files in one run of our lists" in x["found"]:
                files = [name.split("/")[-1].lower() for name in x["form"].split("bits: ")[1].split(", beside ")]
                here = [{r["folder"] for r in mine if (r["model_file"] or r["model_id"]).lower().endswith(name)} for name in files]
                self.assertTrue(here[0] & here[1], (x["id"], here))
                told += 1
        self.assertGreater(told, 5)

    def test_a_measured_size_never_rests_on_a_file_that_nobody_can_download(self):
        for x in forms.load(os.path.join(forms.ROOT, forms.TABLE)):
            if x["times"] and x["proof"] in form_answers.MEASURED:
                self.assertNotRegex(x["form"] + " " + x["found"], r"not published|no released file|nobody can (repeat|download)", x["id"])
                for told in re.findall(r"For ([^.]*(?:\.\d[^.]*)*) the trial ran files that are in no public repository", x["found"]):
                    named = {one_model(m) for models, _, _ in x["times"] for m in models or ()}
                    hidden = {one_model(m) for m in re.split(r", | and ", told)}
                    self.assertGreater(len(hidden), 1)
                    self.assertFalse(named & hidden, x["id"])

    def test_the_board_s_list_of_builds_that_lack_something_says_the_same(self):
        lines, _ = forms.run(forms.ROOT)
        for where, models, _ in getattr(board, "OUR_BUILDS_LACK", {}).values():
            x = next(x for x in lines if x["package"] == "faster" and x["processor"] == where)
            measured = {one_model(m) for group, _, got in x["times"] if any(type(v) is float for v in got.values()) for m in group or ()}
            self.assertEqual(measured, set(map(one_model, models)), x["id"])

    def test_the_note_of_every_line_leaves_once_a_number_ran_that_form(self):
        for x in forms.load(os.path.join(forms.ROOT, forms.TABLE)):
            for group in x["shows"] if x["times"] else ():
                named, tasks, _ = x["times"][0]
                row = dict(record(), place=forms.place_of(x), shown=(x["devices"] or ["any"])[0], model=(named or ["Qwen3 0.6B"])[0], task=(tasks or ["long-context-1024-gen256"])[0], day="2099-01-01",
                           engine_version=x["release"].partition("=")[2] or x["release"], model_id="", model_file="")
                for column, wanted, text in group:
                    row[column] = (row.get(column) or "") + (" " + text if wanted else "")
                self.assertTrue(fastest_forms.fits([group], row), x["id"])
                self.assertIsNone(fastest_forms.known(row, [x]), x["id"])

    def test_a_named_model_and_device_exist(self):
        lines = forms.load(os.path.join(forms.ROOT, forms.TABLE))
        with open(os.path.join(forms.ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
            schedule = json.load(fh)
        with open(os.path.join(forms.ROOT, "results", "summary", "device-runs.csv"), encoding="utf-8", newline="") as fh:
            measured = {r["model_id"] for r in csv.DictReader(fh)}
        models = measured_models(measured)
        shown = {d["display"] for d in schedule["devices"].values()}
        for x in lines:
            self.assertLessEqual(set(x["devices"] or ()), shown, x["id"])
            for named, _, _ in x["times"]:
                self.assertLessEqual({one_model(m) for m in named or ()}, models, x["id"])


if __name__ == "__main__":
    unittest.main()

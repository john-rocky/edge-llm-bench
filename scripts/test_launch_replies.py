#!/usr/bin/env python3
"""How long the job takes a phone's list to be when a log is older than its launches' second reply (scripts/hold_eta.py). The
number of replies and the rests follow android/bench/run_cell.py. The example logs are synthetic. No phone.

  python3 scripts/test_launch_replies.py
"""
import datetime
import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "android", "bench")]
import hold_eta  # noqa: E402
import run_cell  # noqa: E402

ANCHOR = "llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat file=Qwen3-0.6B-Q4_K_M.gguf anchor=1"
Q17, E2B = "litert-community/Qwen3-1.7B", "litert-community/gemma-4-E2B-it-litert-lm"
LONG = "long-context-1024-gen256"


class Lists(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def plan(self, rows, lengths, passes=1, rounds=None, runs=None, hours=None):
        """(the run of a list with these rows, its Sitting) after logs with these launch lengths, each of `passes` replies.
        `rounds`: seconds of the whole run on record, `runs`: the launches it made (every row's, when None)."""
        path = os.path.join(self.dir, "list.cells")
        with open(path, "w") as fh:
            fh.write("".join(f"android {row}\n" for row in rows))
        key = f"matrix|{path}"
        hist = {"launches": {k: [float(s)] for k, s in lengths.items()}, "replies": {k: [passes] for k in lengths},
                "stages": {key: [rounds]} if rounds else {}, "rounds": {key: [rounds]} if rounds else {}, "leads": {},
                "made": {}, "passes": {key: [passes]} if rounds else {}}
        dev = {"extra_cells": [{"cells": path, "expected_hours": hours}] if hours else []}
        st = hold_eta.plan_stages([("matrix", path, "x")], dev, "s26", hist, root=self.dir)[0]
        if rounds:
            hist["made"][key] = [runs or {f"{label}|{n}": k for (label, n), k in st.owed().items()}]
        return st, hold_eta.Sitting([st], hist)

    def test_a_launch_of_each_kind(self):
        """Seconds of a launch up to the next one: with one reply on record, and with every reply now."""
        for row, label, took, takes in (
                # its reply once more, and 120 s of rest: 173 s are 53 of work and the next row's 120 s of rest
                (f"litert-lm {Q17} short-chat backend=cpu", f"litert-lm/cpu {Q17} short-chat", 173, 173 + 53 + 120),
                # a LiteRT-LM row that names its context has replied twice all along, without the rest (Galaxy S26, list a)
                (f"litert-lm {Q17} {LONG} backend=cpu context-tokens=2048", f"litert-lm/cpu {Q17} {LONG}", 164, 164 + 120),
                # llama.cpp has not, whatever its row names
                (f"llama.cpp unsloth/Qwen3-1.7B-GGUF {LONG} file=x.gguf context-tokens=2048", f"llama.cpp unsloth/Qwen3-1.7B-GGUF {LONG}",
                 150, 150 + 30 + 120),
                # the GPU and the NPU do not rest, and reply twice as well
                (f"litert-lm {Q17} short-chat backend=gpu", f"litert-lm/gpu {Q17} short-chat", 150, 150 + 30),
                (f"litert-lm {Q17} short-chat backend=npu", f"litert-lm/npu {Q17} short-chat", 131, 131 + 11),
                # LiteRT-LM before 0.21 cannot rest between two replies
                (f"litert-lm {Q17} short-chat backend=cpu engine-build=v0.20.0", f"litert-lm/cpu {Q17} short-chat", 173, 173 + 53),
                # the other engines reply twice as well, and rest on the CPU
                ("executorch Qwen/Qwen3-0.6B short-chat file=x.pte backend=xnnpack", "executorch/xnnpack Qwen/Qwen3-0.6B short-chat",
                 140, 140 + 20 + 120),
                # this one replies once
                (f"litert-lm {Q17} native-benchmark-1024x256 backend=cpu", f"litert-lm/cpu {Q17} native-benchmark-1024x256", 190, 190),
                # a row with a longer rest of its own
                (f"litert-lm {E2B} short-chat backend=cpu cooldown=300", f"litert-lm/cpu {E2B} short-chat", 320, 320 + 20 + 120)):
            st, sitting = self.plan([row], {f"{label}|1": took})
            self.assertEqual(sitting.length((label, 1), {}, st), takes, row)
            # a log whose launches say how often they replied counts as it is, and so does a history without a word on it
            st, sitting = self.plan([row], {f"{label}|1": took}, passes=2)
            self.assertEqual(sitting.length((label, 1), {}, st), took, row)
            del sitting.hist["replies"]
            self.assertEqual(sitting.length((label, 1), {}, st), took, row)

    def test_warm_native_rows_that_rest(self):
        """The rows of scripts/ynnpack_round.py: BENCH_WARM_REST puts a rest between the two iterations of a warm native launch on the
        CPU, and the first launch of a file, which writes the cache for both CPU rows, counts for none of them."""
        task, end = "native-benchmark-1024x256", "file=x.litertlm context-tokens=2048 regime=warm runs=1 engine-build=v0.21.0"
        rows = [f"litert-lm {Q17} {task} {end} backend=cpu ynnpack=1", f"litert-lm {Q17} {task} {end} backend=cpu ynnpack=0",
                f"litert-lm {Q17} {task} {end}-pregpu backend=gpu"]
        on, off, gpu = (f"{arm} {Q17} {task}" for arm in ("litert-lm-cpu-ynnpack", "litert-lm-cpu-xnnpack", "litert-lm/gpu"))
        # 168 s on record with one iteration are 120 s of rest and 48 s of work; the GPU does not rest between its two
        for rest, cpu, build in ((0, 168, 0), (120, 168 + 48 + 120, 168 + 48 + 120)):
            with mock.patch.object(run_cell, "WARM_REST", rest):
                st, sitting = self.plan(rows, {f"{label}|1": 168 for label in (on, off, gpu)})
                self.assertEqual([sitting.length((label, 1), {}, st) for label in (on, off, gpu)], [cpu, cpu, 168], rest)
                self.assertEqual(sitting._builds(st, {}), build, rest)
                self.assertEqual(sitting.start_length(st), hold_eta.DEFAULT_LEAD_S + 2 * cpu + 168 + build, rest)
                # a launch that says it made both counts as it is
                st, sitting = self.plan(rows, {f"{label}|1": 290 for label in (on, off, gpu)}, passes=2)
                self.assertEqual([sitting.length((label, 1), {}, st) for label in (on, off, gpu)], [290, 290, 290], rest)
        # the same list again: its files left the phone after the run, so the first launch writes the cache once more ("run 1/2")
        with mock.patch.object(run_cell, "WARM_REST", 120):
            took = hold_eta.DEFAULT_LEAD_S + 2 * 290 + 290 + 150
            st, sitting = self.plan(rows, {f"{on}|2": 580, f"{on}|1": 290, f"{off}|1": 290, f"{gpu}|1": 150}, passes=2, rounds=took,
                                    runs={f"{on}|2": 1, f"{off}|1": 1, f"{gpu}|1": 1})
            self.assertAlmostEqual(sitting.start_length(st), took, delta=60)
        # a cold row, a warm one on the GPU and one of another engine never rest
        with mock.patch.object(run_cell, "WARM_REST", 120):
            self.assertEqual([run_cell.warm_rest(*row) for row in (("litert-lm", "warm", "cpu"), ("litert-lm", "warm", "gpu"), ("litert-lm", None, "cpu"),
                                                                  ("onnxruntime-genai", "warm", "cpu"))], [120, 0, 0, 0])

    def test_the_rest_after_a_launch_is_the_next_rows(self):
        # The skipped row sets no rest. Of 350 seconds, 300 are rest before the next row.
        # Of 192 seconds, 120 are rest.
        rows = [f"llama.cpp unsloth/Qwen3-1.7B-GGUF {LONG} file=x.gguf", f"llama.cpp m/A {LONG} file=z.gguf cooldown=60 exclude-on=s26:no-room",
                f"llama.cpp unsloth/gemma-4-E2B-it-GGUF {LONG} file=y.gguf cooldown=300"]
        labels = [f"llama.cpp {m} {LONG}" for m in ("unsloth/Qwen3-1.7B-GGUF", "unsloth/gemma-4-E2B-it-GGUF")]
        st, sitting = self.plan(rows, {f"{labels[0]}|1": 350, f"{labels[1]}|1": 192})
        self.assertEqual([sitting.length((label, 1), {}, st) for label in labels], [350 + 50 + 120, 192 + 72 + 120])

    def test_the_rest_a_log_had_in_it(self):
        """The same row in another list: how long the phone rested in its length on record is that list's, read with the log."""
        first, second = f"llama.cpp unsloth/Qwen3-1.7B-GGUF {LONG}", f"llama.cpp unsloth/gemma-4-E2B-it-GGUF {LONG}"
        old = os.path.join(self.dir, "old.cells")
        with open(old, "w") as fh:
            fh.write(f"android {first} file=x.gguf\nandroid {second} file=y.gguf cooldown=300\n")
        with open(os.path.join(self.dir, "2026-12-22-s26.log"), "w") as fh:
            fh.write(f"[2026-12-22 02:00:00] $ gtimeout --kill-after=30 3600 ./bench matrix {old} --platform android\n"
                     f"=== {first} (02:02:00)\nrun 1/1 OK decode=30.1\n=== {second} (02:07:47)\nrun 1/1 OK decode=20.1\n"
                     f"=== {first} (02:10:59)\nrun 1/1 OK decode=30.1\n--- round 2/2 complete\n[2026-12-22 02:12:00] bench matrix exit 0\n")
        hist = hold_eta.history(self.dir, "s26")
        self.assertEqual((hist["launches"], hist["rests"]), ({f"{first}|1": [347.0], f"{second}|1": [192.0]}, {f"{first}|1": [300], f"{second}|1": [120]}))
        # a list whose next row rests 120 s: 47 s of work and not 227
        st, sitting = self.plan([f"{first} file=x.gguf"], {})
        sitting.hist = hist
        self.assertEqual(sitting.length((first, 1), {}, st), 347 + 47 + 120)
        # the list of that log is gone: by the rows of the new one
        os.unlink(old)
        sitting.hist = hold_eta.history(self.dir, "s26")
        self.assertEqual((sitting.hist["rests"][f"{first}|1"], sitting.length((first, 1), {}, st)), ([None], 347 + 227 + 120))

    def test_native_and_text_lists(self):
        """Compare a native list with a single-reply anchor and a text list with extra replies on the CPU."""
        native = [f"{rt} native-benchmark-1024x256 {more}" for rt, more in (
            (f"litert-lm {Q17}", "backend=cpu"), ("llama.cpp unsloth/Qwen3-1.7B-GGUF", "file=x.gguf"))]
        lengths = {"llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat|3": 360, f"litert-lm/cpu {Q17} native-benchmark-1024x256|1": 190,
                   "llama.cpp unsloth/Qwen3-1.7B-GGUF native-benchmark-1024x256|1": 400}
        whole = 60 + 360 + 3 * (190 + 400)          # a minute before its first launch
        st, sitting = self.plan([ANCHOR, *native], lengths, rounds=whole)
        self.assertEqual(sitting.start_length(st), whole)
        text = [f"litert-lm {Q17} short-chat backend=cpu", f"litert-lm {Q17} {LONG} backend=cpu context-tokens=2048",
                "llama.cpp unsloth/Qwen3-1.7B-GGUF short-chat file=x.gguf"]
        lengths = {f"litert-lm/cpu {Q17} short-chat|1": 180, f"litert-lm/cpu {Q17} {LONG}|1": 210, "llama.cpp unsloth/Qwen3-1.7B-GGUF short-chat|1": 150}
        whole = 60 + 3 * (180 + 210 + 150)
        added = 3 * ((60 + 120) + 120 + (30 + 120))
        cache = 0       # LiteRT-LM's goes by the context, and the short chat names the long prompt's now
        st, sitting = self.plan(text, lengths, rounds=whole)
        self.assertEqual(sitting.start_length(st), whole + added + cache)
        # after its first run with two replies the log has it all
        st, sitting = self.plan(text, dict(zip(lengths, (360, 330, 300))), passes=2, rounds=whole + added + cache)
        self.assertEqual(sitting.start_length(st), whole + added + cache)
        # another list has run one of its rows since, with two replies: the older run of this list lacks no more than it did
        st, sitting = self.plan(text, lengths, rounds=whole)
        name = f"litert-lm/cpu {Q17} short-chat|1"
        sitting.hist["launches"][name], sitting.hist["replies"][name] = [360.0, 180.0], [2, 1]
        self.assertEqual(sitting.start_length(st), whole + added)       # and its cache is there now
        # and a row that came new into the list since is added with its replies
        had = {k: 3 for k in list(lengths)[:2]}
        st, sitting = self.plan(text, lengths, rounds=whole - 3 * 150, runs=had)
        self.assertEqual(sitting.start_length(st), whole + added + cache)

    def test_hours_written_by_hand(self):
        """expected_hours of a list that no log has: of one reply a launch, so the rest comes on top; not used once a log has it."""
        row, label = f"litert-lm {Q17} short-chat backend=cpu", f"litert-lm/cpu {Q17} short-chat"
        now = 173 + 53 + 120
        for lengths, takes in (({f"{label}|1": 173}, 3600 + 3 * (53 + 120) + now),      # with the launch that builds the cache
                               ({}, 3600 + 3 * (180 + 120) + 300)):                     # nothing on record: DEFAULT_LAUNCH_S
            st, sitting = self.plan([row], lengths, hours=1.0)
            self.assertEqual(sitting.start_length(st), takes)
        st, sitting = self.plan([f"litert-lm {Q17} native-benchmark-1024x256 backend=cpu"], {}, hours=1.0)
        self.assertEqual(sitting.start_length(st), 3600)
        st, sitting = self.plan([row], {f"{label}|1": now}, passes=2, rounds=1500, hours=1.0)
        self.assertEqual(sitting.start_length(st), 1500)

    def test_with_the_lines_of_a_newer_release(self):
        """A line beside its pinned row replies as often as that one, and builds a cache of its own."""
        row, label = f"litert-lm {Q17} short-chat backend=cpu", f"litert-lm/cpu {Q17} short-chat"
        rows, now = [row, f"{row} engine-build=v9.9.9 beside=v9.9.9"], 173 + 53 + 120
        for more, whole, caches in (
                (dict(rounds=60 + 3 * 173, runs={f"{label}|1": 3}), 6 * now, 2 * now),      # a log from before the line came
                (dict(rounds=60 + 3 * now, runs={f"{label}|1": 3}, passes=2), 6 * now, 0)):
            st, sitting = self.plan(rows, {f"{label}|1": 173 if "passes" not in more else now}, **more)
            self.assertEqual(sitting.start_length(st) - sitting._builds(st, {}), 60 + whole, more)
            alone = st.with_rows([r for r in st.rows if not r.beside])
            self.assertEqual(sitting.run_lengths(alone)[0] - sitting._builds(alone, {}), 60 + whole / 2, more)
            self.assertEqual(sitting.beside_growth(st), sitting.start_length(st) / sitting.run_lengths(alone)[0], more)
            self.assertEqual(sitting._builds(alone, {}) * 2, caches, more)
        # a log of one reply that had the line already: every launch it had gets its second reply once
        beside = f"{label} beside=v9.9.9"
        st, sitting = self.plan(rows, {f"{label}|1": 173, f"{beside}|1": 173}, rounds=60 + 6 * 173, runs={f"{label}|1": 3, f"{beside}|1": 3})
        self.assertEqual(sitting.start_length(st) - sitting._builds(st, {}), 60 + 6 * now)
        # hours written for the pinned row, no log: the line takes as long as the row does by them
        st, sitting = self.plan(rows, {}, hours=1.0)
        self.assertEqual(sitting.start_length(st) - sitting._builds(st, {}), 2 * (3600 + 3 * (180 + 120)))
        # no run is shorter than its rests, those between two replies among them
        st, sitting = self.plan(rows, {f"{label}|1": 5}, passes=2, rounds=30)
        self.assertEqual(sitting.start_length(st), 6 * (120 + 120))

    def test_an_anchor_row_replies_once_in_a_list(self):
        """Three runs with 120 s after each: 20 s of work a run with one reply, 20 s more and 120 s of rest with two. The anchor sitting
        makes both, a list with other rows the first alone, so each takes the other's length on record as it is there."""
        label, other = "llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat", f"litert-lm {Q17} short-chat backend=gpu"
        newer = "llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat file=Qwen3-0.6B-Q4_K_M.gguf engine-build=b99999 beside=b99999"
        for rows, passes, takes in (([ANCHOR, other], 1, 420), ([ANCHOR, other], 2, 420), ([ANCHOR], 1, 840), ([ANCHOR], 2, 840),
                                    ([ANCHOR, other, newer], 1, 840), ([ANCHOR, other, newer], 2, 840)):      # the two are compared here
            st, sitting = self.plan(rows, {f"{label}|3": 420 * passes}, passes=passes)
            self.assertEqual(sitting.length((label, 3), {}, st), takes, (rows, passes))
        # the same evening: the anchor sitting made both replies minutes before the list
        st, sitting = self.plan([ANCHOR, other], {f"{label}|3": 420})
        before = SimpleNamespace(key=(label, 3), label=label, end=1, before_gate=False, passes=2, seconds=lambda: 900)
        sitting.stages.insert(0, SimpleNamespace(launches=[before], rows=[]))
        own = sitting.own_lengths()
        self.assertEqual((own[label, 3], sitting.length((label, 3), own, st)), ([900], 900 - 90 - 360))

    def test_another_rest_or_another_number_of_replies(self):
        row, label = f"litert-lm {Q17} short-chat backend=cpu", f"litert-lm/cpu {Q17} short-chat"
        for what, value, takes in (("SECOND_PASS_REST", 30, 173 + 53 + 30), ("PASSES", 3, 173 + 2 * (53 + 120)), ("TWO_PASS", False, 173)):
            with mock.patch.object(run_cell, what, value):
                st, sitting = self.plan([row], {f"{label}|1": 173})
                self.assertEqual(sitting.length((label, 1), {}, st), takes, what)

    def test_a_cache_is_built_once(self):
        """The launch that builds an engine's cache counts for nothing and one more is made: once for a file and a context, whichever
        of its rows it is. A short chat names the context of the long prompt, so the one finds the other's."""
        short, named = f"litert-lm {Q17} short-chat backend=cpu", f"litert-lm {Q17} {LONG} backend=cpu context-tokens=2048"
        alone, npu = f"litert-lm {E2B} short-chat backend=cpu", f"litert-lm {Q17} short-chat backend=npu"
        gpu = "llama.cpp unsloth/Qwen3-1.7B-GGUF short-chat file=x.gguf backend=gpu engine-build=b13368-snapdragon"
        cpu = "llama.cpp unsloth/Qwen3-1.7B-GGUF short-chat file=x.gguf"
        chat, long_one, other = f"litert-lm/cpu {Q17} short-chat", f"litert-lm/cpu {Q17} {LONG}", f"litert-lm/cpu {E2B} short-chat"
        all_labels = [chat, long_one, other, f"litert-lm/npu {Q17} short-chat",
                      "llama.cpp/gpu unsloth/Qwen3-1.7B-GGUF short-chat", "llama.cpp unsloth/Qwen3-1.7B-GGUF short-chat"]
        rows = [short, named, alone, npu, gpu, cpu]
        for lengths, passes, caches in (
                ({f"{label}|1": 200 for label in all_labels}, 1, [[alone]]),        # a short chat's has a new name, the long prompt's not
                ({f"{label}|1": 200 for label in all_labels if label != long_one}, 1, [[short, named], [alone]]),
                ({f"{label}|1": 200 for label in all_labels}, 2, []),
                ({f"{chat}|1": 200}, 2, [[alone], [npu], [gpu]]),                   # one of the two built it for both
                ({f"{chat}|3": 700}, 2, [[alone], [npu], [gpu]])):
            st, sitting = self.plan(rows, lengths, passes)
            want = sum(max(sitting.length((hold_eta.launch_row("android", *row.split()[:3], dict(x.split("=") for x in row.split()[3:]))[0], 1), {}, st)
                           for row in group) for group in caches)
            self.assertEqual(sitting._builds(st, {}), want, (lengths, passes))
        # a list that ran last in a log older than those the launches are read from: its own launches of then
        for passes, row, there in ((2, short, True), (1, short, False), (1, named, True)):
            st, sitting = self.plan([row], {}, passes, rounds=2000)
            self.assertEqual(sitting._builds(st, {}) == 0, there, (passes, row))
        # a launch of this sitting has built it as well, once it ended
        st, sitting = self.plan([short], {f"{chat}|1": 200})
        # it is part of the list's time until its first round is through: the runner makes it in that one
        now, caches = datetime.datetime(2026, 12, 28, 2), st.caches
        with_it, st.caches = sitting.stage_split(st, now, {})[0], {}
        without, st.caches = sitting.stage_split(st, now, {})[0], caches
        self.assertEqual(with_it - without, sitting.length((chat, 1), {}, st))
        st.rounds = 1
        self.assertEqual(sitting.stage_split(st, now, {})[0], without)
        st.rounds = 0
        at = datetime.datetime(2026, 12, 28, 2)
        st.start, launch = at, hold_eta.Launch(chat, at, 1, False)
        st.launches.append(launch)
        self.assertGreater(sitting._builds(st, {}), 0)
        launch.end, launch.passes = at, 2
        self.assertEqual(sitting._builds(st, {}), 0)

    def test_the_lines_of_a_newer_release_build_theirs_in_every_run(self):
        """The job deletes a newer release's caches after each run, so no log says that they are there."""
        row, label = f"litert-lm {Q17} short-chat backend=cpu", f"litert-lm/cpu {Q17} short-chat"
        line, lengths = f"{row} engine-build=v9.9.9 beside=v9.9.9", {f"{label}|1": 346}
        st, sitting = self.plan([row, line], lengths, passes=2, rounds=2500)
        self.assertEqual((sitting._builds(st, {}), sitting.start_length(st)), (346, 2500), "a run that had the line built it then")
        st, sitting = self.plan([row, line], lengths, passes=2, rounds=1098, runs={f"{label}|1": 3})
        self.assertEqual(sitting.start_length(st), 1098 + 3 * 346 + 346)
        # and those a release would bring into a list are planned the same way
        st, sitting = self.plan([row], lengths, passes=2, rounds=1050)
        week = hold_eta.PhoneWeek.__new__(hold_eta.PhoneWeek)
        week.anchor, week.lengths = hold_eta.Stage("matrix", "none", "anchor", rows=[]), sitting.hist
        opts = {"backend": "cpu", "engine-build": "v9.9.9", "beside": "v9.9.9"}
        lines = [hold_eta.launch_row("android", "litert-lm", Q17, "short-chat", opts)]
        self.assertEqual(week.need(st, lines) - week.need(st), 3 * 346 + 346)

    def test_a_row_never_measured_is_like_its_kind(self):
        """It takes what the phone's rows with its engine and its task take, each once, and its own rest: the long launches of large
        models, most of whose time is a longer rest, say nothing of a short chat."""
        new, logged = "llama.cpp org/New-GGUF short-chat file=n.gguf", {f"llama.cpp org/{m} short-chat|1": s for m, s in (("A", 131), ("B", 134), ("C", 140))}
        long_ones = {f"llama.cpp org/{m} {LONG}|1": s for m, s in (("A", 330), ("B", 340), ("C", 350), ("D", 360))}
        for lengths, rests, takes in (
                ({**logged, **long_ones}, {}, 134),
                # two of its kind are too few: those with its task, then
                ({**dict([*logged.items()][:2]), "litert-lm/cpu org/E short-chat|1": 128, **long_ones}, {}, 131),
                # no such row: all, without what they rest beyond the usual
                (long_ones, {k: [300] for k in long_ones}, 345 - 180),
                ({}, {}, hold_eta.DEFAULT_LAUNCH_S)):
            st, sitting = self.plan([new], lengths, passes=2)
            sitting.hist["rests"] = rests
            self.assertEqual(sitting.length(("llama.cpp org/New-GGUF short-chat", 1), {}, st), takes, (lengths, rests))
        # a row that ran often counts no more than one that ran once
        st, sitting = self.plan([new], logged, passes=2)
        sitting.hist["launches"]["llama.cpp org/A short-chat|1"] *= hold_eta.HISTORY_KEEP
        self.assertEqual(sitting.length(("llama.cpp org/New-GGUF short-chat", 1), {}, st), 134)

    def test_the_records_say_whether_a_cache_is_there(self):
        """A cache is of one file, one build of the engine and one context: a new pin's first night builds them all again."""
        row, label = f"litert-lm {Q17} long-context-1024-gen256 backend=cpu context-tokens=2048", f"litert-lm/cpu {Q17} long-context-1024-gen256"
        pins = run_cell.load_pins()
        now = pins["litert-lm"][pins["android_pins"]["litert-lm"]]["litert_lm_advanced_main_sha256"]
        name = Q17.split("/")[-1] + ".litertlm"

        def builds(row, *records, device="S1"):
            st, sitting = self.plan([f"{row} file={name}"], {f"{x}|1": 200 for x in (label, f"litert-lm/cpu {Q17} short-chat", f"litert-lm/gpu {Q17} short-chat")})
            said = [dict(zip(("runtime", "model_file", "engine_artifact", "context_tokens", "device"), r)) for r in records]
            sitting.hist["forms"] = hold_eta.built_forms(said, device)
            return sitting._builds(st, {}) > 0
        this = ("litert-lm-cpu", f"{Q17}_{name}".replace("/", "_"), now, "2048", "S1")
        self.assertFalse(builds(row, this))
        for i, other in enumerate(("litert-lm-gpu", "another.litertlm", "0" * 64, "1024", "S2")):
            of = lambda *r: r[:i] + (other,) + r[i + 1:]  # noqa: B023,E731
            beside = ("litert-lm-gpu", "x.litertlm", now, "2048", "S1")     # so that the phone has a record at all
            self.assertTrue(builds(row, of(*this), beside), other)
        self.assertFalse(builds(row, of(*this)), "a phone without a record of one: by the logs, and this row named its context before")
        chat = f"litert-lm {Q17} short-chat backend=cpu"
        self.assertTrue(builds(chat, this[:3] + ("", "S1"), beside), "a short chat's record from before it named its context")
        self.assertFalse(builds(chat, this), "one context, one cache: the long prompt's launch built it")
        a_record = dict(zip(("runtime", "model_file", "engine_artifact", "context_tokens", "device"), this))
        for more, there in (({"task": "short-chat", "source": "litert-lm-cpu_m_short-chat__ctx2048_file0_1.json"}, True),
                            ({"task": "short-chat", "source": "litert-lm-cpu_m_short-chat__ctx2048_file0__besidev9.9.9_1.json"}, False),
                            ({"task": "native-benchmark-1024x256"}, False), ({"task": "endurance-30min"}, False)):
            self.assertEqual(hold_eta.built_forms([{**a_record, **more}], "S1") is not None, there, more)

    def test_a_model_file_that_went_took_its_caches_along(self):
        """By the words of the phone's own logs, its evening step's too: the file or a cache's marker deleted, the file sent."""
        a, b = f"{Q17}_a.litertlm".replace("/", "_"), f"{Q17}_b.litertlm".replace("/", "_")
        at = lambda local: datetime.datetime.fromisoformat(local).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        rows = [dict(device="S1", runtime="litert-lm-cpu", model_file=f, engine_artifact="e", context_tokens="2048", timestamp=at(when))
                for f, when in ((a, "2026-12-20 03:00:00"), (b, "2026-12-20 03:00:00"), (b, "2026-12-22 03:00:00"))]
        both, dev = [f"litert-lm-cpu|{f}|e|2048" for f in (a, b)], "/data/local/tmp/llmbench"
        for name, line, there in (
                ("s26", f"[2026-12-21 16:52:28] android prune: deleted {dev}/models/{a} (614236160 bytes)", both[1:]),
                ("s26", f"[2026-12-21 16:52:28] android prune: deleted {dev}/markers/{a}.cpu.e.ctx2048.cachebuilt (0 bytes)", both[1:]),
                ("s26-evening", f"[2026-12-21 21:02:10] t: sent {a} (0.61 GB in 20s, 30 MB/s)", both[1:]),
                ("s26-evening", f"[2026-12-21 21:02:10] t: sent {b} (0.61 GB in 20s, 30 MB/s)", both),       # it ran since
                ("s26-evening", f"[2026-12-21 21:02:10] t: {a} not sent (no answer)", both),
                ("pixel8a", f"[2026-12-21 16:52:28] android prune: deleted {dev}/models/{a} (614236160 bytes)", both)):
            with tempfile.TemporaryDirectory() as logs:
                with open(os.path.join(logs, f"2026-12-21-{name}.log"), "w") as fh:
                    fh.write(line + "\n")
                self.assertEqual(hold_eta.built_forms(rows, "S1", hold_eta.files_gone(logs, "s26")), there, line)

    def test_a_launch_that_built_a_cache_is_no_longer_owed(self):
        """The runner makes one more launch with it and says "run 1/2": the row has had its launch of the round."""
        row, label = f"litert-lm {Q17} short-chat backend=cpu", f"litert-lm/cpu {Q17} short-chat"
        st, sitting = self.plan([row], {f"{label}|1": 346}, passes=2)
        at = datetime.datetime(2026, 12, 28, 2)
        st.start, st.rounds = at, 1
        st.launches.append(hold_eta.Launch(label, at, 2, False))
        st.launches[-1].end = at + datetime.timedelta(seconds=692)
        self.assertEqual(sitting.stage_split(st, at + datetime.timedelta(seconds=692), {})[0], 2 * 346)

    def test_a_phones_week(self):
        """A run of the week with its anchor phase (what scripts/version_trigger.py asks) is as long as the job takes it."""
        with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")) as fh:
            schedule = json.load(fh)
        week = hold_eta.PhoneWeek(schedule, "s26", {"launches": {"llama.cpp m/A short-chat|1": [200.0]}, "replies": {"llama.cpp m/A short-chat|1": [1]},
                                                    "stages": {}, "rounds": {}, "leads": {}, "made": {}, "passes": {}})
        for run in week.runs:
            run.expected = None         # by its launches alone
            sitting = hold_eta.Sitting([week.anchor, run], week.lengths)
            self.assertEqual(week.need(run), sitting.start_length(week.anchor) + sitting.start_length(run), run.tag)

    def test_the_log_says_how_often_a_launch_replied(self):
        rows = [f"litert-lm {Q17} short-chat backend=cpu", f"litert-lm {Q17} native-benchmark-1024x256 backend=cpu"]
        path = os.path.join(self.dir, "list.cells")
        with open(path, "w") as fh:
            fh.write("".join(f"android {row}\n" for row in rows))

        def log(day, ends):
            """A job log of one run of the list: its two rows, and what the runner prints after each reply."""
            lines = [f"[{day} 02:00:00] $ gtimeout --kill-after=30 3600 ./bench matrix {path} --platform android"]
            for n in range(3):
                for m, (row, end) in enumerate(zip(rows, ends)):
                    runtime, model, task, *_ = row.split()
                    lines += [f"=== {runtime}/cpu {model} {task} (02:{10 * n + 5 * m:02d}:30)", f"run 1/1 OK decode=30.1 thermal=nominal->nominal{end}"]
            lines += ["--- round 3/3 complete (publish every round)", f"[{day} 02:31:00] bench matrix exit 0"]
            with open(os.path.join(self.dir, f"{day}-s26.log"), "w") as fh:
                fh.write("\n".join(lines) + "\n")
        log("2026-12-22", ("", ""))
        log("2026-12-24", (" passes=2", ""))
        hist = hold_eta.history(self.dir, "s26")
        label = f"litert-lm/cpu {Q17} short-chat|1"
        self.assertEqual((hist["launches"][label], hist["replies"][label]), ([300.0] * 6, [2] * 3 + [1] * 3))
        self.assertEqual(hist["passes"][f"matrix|{path}"], [2, 1])
        self.assertEqual(hist["replies"][f"litert-lm/cpu {Q17} native-benchmark-1024x256|1"], [1] * 4)
        st = hold_eta.plan_stages([("matrix", path, "x")], {}, "s26", hist)[0]
        # the newest five: three as they are, two with 180 s of work once more and the rest
        self.assertEqual(hold_eta.Sitting([st], hist)._on_record(label, (label[:-2], 1), st), [300.0] * 3 + [600.0] * 2)
        # a run whose log has no launch in it says nothing about replies: its length stays
        with open(os.path.join(self.dir, "2026-12-26-s26.log"), "w") as fh:
            fh.write(f"[2026-12-26 02:00:00] $ gtimeout --kill-after=30 3600 ./bench matrix {path} --platform android\n"
                     "[2026-12-26 03:00:00] bench matrix exit 0\n")
        hist = hold_eta.history(self.dir, "s26")
        self.assertEqual((hist["passes"][f"matrix|{path}"], hist["rounds"][f"matrix|{path}"][0]), ([0, 2, 1], 3600.0))
        st = hold_eta.plan_stages([("matrix", path, "x")], {}, "s26", hist)[0]
        self.assertEqual(hold_eta.Sitting([st], hist).start_length(st), 3600.0)
        hist["launches"], hist["replies"] = {}, {}          # nor about the cache
        self.assertEqual(hold_eta.Sitting([st], hist).start_length(st), 3600.0)


if __name__ == "__main__":
    unittest.main()

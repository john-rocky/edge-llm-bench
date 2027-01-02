#!/usr/bin/env python3
"""A newer release beside the pinned one that crashes, hangs or is not on the phone never costs the pinned rows a night: the dashboard job's
side (scripts/dashboard_job.py, §18 of the job's document; scripts/beside_guard.py). No phone: the job's own sitting and evening step run on the made-up
phones of dashboard_job_selftest.py, and its runs are the phone runner's own (run_campaign.main) on the made-up run_cell.py of
android/bench/test_beside_guard.py, so what one night writes down is what the next one reads.

  python3 scripts/test_beside_nights.py
"""
import argparse
import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "android", "bench")]
import beside_guard as bg  # noqa: E402
import dashboard_job as dj  # noqa: E402
import dashboard_job_selftest as bench  # noqa: E402
import run_campaign as rc  # noqa: E402
from test_beside_guard import Phone  # noqa: E402

NEW = "v9.9.9"
D = datetime.datetime
MONDAY = D(2099, 1, 5, 2)       # a night's first firing
REAL_MISSING = dj.android_side_builds_missing
LONG = "long-context-1024-gen256"


class Bench(unittest.TestCase):
    """List a has four rows and their four twins, list b one and its twin, list x none of the newer release."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="beside-nights-")
        self.addCleanup(tmp.cleanup)
        self.nb = nb = bench.NightBench(tmp.name, dj, "sick")
        self.a, self.b, self.x = nb.a, nb.b, nb.x
        with open(nb.a, "w") as fh:
            fh.write("".join(self.row(m, t) + self.row(m, t, NEW) for m in ("a1", "a2") for t in ("short-chat", LONG)))
        with open(nb.b, "w") as fh:
            fh.write(self.row("b1") + self.row("b1", beside=NEW))
        self.bins, phones = os.path.join(nb.base, "bin"), os.path.join(nb.base, "phones")
        os.makedirs(phones)
        self.files = {n: f"{NEW} {n}".encode() for n in ("litert_lm_main", "litert_lm_advanced_main", "libdawn.so")}
        sha = {n: bench.hashlib.sha256(b).hexdigest() for n, b in self.files.items()}
        self.pins = {"litert-lm": {NEW: {"litert_lm_main_sha256": sha["litert_lm_main"], "so_files": {"libdawn.so": sha["libdawn.so"]},
                                         "litert_lm_advanced_main_sha256": sha["litert_lm_advanced_main"]}},
                     "llama.cpp": {}, "executorch": {}, "android_pins": {"litert-lm": "v9.9.8"}}
        for name, what in (("load_pins", lambda serial=None: self.pins), ("ANDROID_BIN_DIR", self.bins)):
            patched = mock.patch.object(nb.rc, name, what)
            patched.start()
            self.addCleanup(patched.stop)
        self.phones, self.runs, self.does, self.limits, self.slept, self.cut_after = phones, [], {}, {}, 0, None
        self.new_phone()

    @staticmethod
    def row(model, task="short-chat", beside=None):
        return (f"android litert-lm m/{model} {task} backend=cpu file={model}.litertlm"
                + (f" engine-build={beside} beside={beside}" if beside else "") + "\n")

    def new_phone(self, gb=100.0, build=True, models=True):
        self.nb.phone = phone = bench.BuildPhone(self.phones, gb)
        self.nb.stage(*[self.nb.anchors, *([self.a, self.b, self.x] if models else [])])
        if build:
            self.put(os.path.join(phone.dir, "engines", NEW))
        return phone

    def put(self, folder, **other):
        os.makedirs(folder, exist_ok=True)
        for name, data in {**self.files, **other}.items():
            with open(os.path.join(folder, name), "wb") as fh:
                fh.write(data)

    def matrix(self, cells, platform, camp, env, timeout_s, dry, ddp=None, watch=None, hold=None):
        """dashboard_job.run_matrix: the phone's runner on the made-up run_cell.py; self.runs keeps each run, self.limits the time
        limit of each list's newest one."""
        phone, self.limits[cells] = Phone(self.does), timeout_s

        def launch(*args, **kwargs):
            if cells == self.a and phone.order().count("'") == self.cut_after:
                raise SystemExit(124)       # the job's time limit ends the runner here
            return phone(*args, **kwargs)
        with mock.patch.dict(os.environ, {**env, "BENCH_RAW_ROOT": os.path.join(self.nb.base, "results", "raw"),
                                          "CAMPAIGN": f"{camp}-android", "BENCH_TEST_LOCK_DIR": self.nb.base,
                                          "BENCH_LOCK_DIR": self.nb.base}), mock.patch.multiple(
                rc, SERIAL="FAKESELF", COOLDOWN=0, GATE_COOLDOWN=0, GUARD=None, LAUNCH_WALL={}, wait_nominal=phone.nominal), \
                mock.patch.object(rc.time, "sleep", lambda s: None), mock.patch.object(rc.time, "time", phone.time), \
                mock.patch.object(rc.subprocess, "call", launch), \
                mock.patch.object(sys, "argv", ["run_campaign.py", cells]), contextlib.redirect_stdout(io.StringIO()):
            os.environ.pop("ROUNDS", None)
            try:
                code = rc.main()
            except SystemExit as e:
                code = e.code
        if cells != self.nb.anchors:
            self.runs.append((os.path.basename(cells)[len("night-android-"):-len(".cells")], phone.order(), env.get(bg.ENV)))
        return code

    def night(self, day=0, hour=2, **patches):
        """One sitting of the phone at `hour` of the day `day` nights after MONDAY -> its (exit code, words for the ledger); its records
        stay for the nights after. self.runs: [(list, the launches, the word the runner got)]. As the phone's own firing calls it;
        nobody waits for the phone, so its lists follow each other."""
        now, self.runs = MONDAY + datetime.timedelta(days=day, hours=hour - 2), []
        args = argparse.Namespace(suffix=None, dry_run=False, cells=None, part=None, one_part=True, line=True,
                                  skip_tonight=set(), started_at=now)
        clock = SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        clock.strftime = lambda form, *at: now.strftime(form) if not at else time.strftime(form, *at)
        # nobody waits here: a sleep only moves the clock on
        clock.monotonic = lambda: time.monotonic() + self.slept
        clock.sleep = lambda s: setattr(self, "slept", self.slept + s)

        class Day(datetime.date):
            @classmethod
            def today(cls):
                return now.date()
        with self.nb.on(now, android_side_builds_missing=REAL_MISSING, run_matrix=self.matrix, time=clock, **patches), \
                mock.patch.object(dj.datetime, "date", Day):
            code, reason, *_ = dj.attempt(self.nb.schedule, "nb", self.nb.dev, 1, args)
        return code, reason

    PINNED = {"a": "a1 a1 a2 a2 a2 a2 a1 a1 a1 a1 a2 a2", "b": "b1 b1 b1", "x": "x1 x1 x1"}
    WHOLE = {"a": "a1 a1' a1 a1' a2 a2' a2 a2' a2' a2 a2' a2 a1' a1 a1' a1 a1 a1' a1 a1' a2 a2' a2 a2'", "b": "b1 b1' b1' b1 b1 b1'",
             "x": "x1 x1 x1"}

    def assert_pinned_whole(self):
        """Every list ran, and the pinned rows in it as in a list that never had the newer release."""
        self.assertEqual({name: " ".join(n for n in order.split() if not n.endswith("'")) for name, order, _ in self.runs}, self.PINNED)


class Nights(Bench):
    def test_a_healthy_release_changes_nothing(self):
        self.assertEqual(self.night(), (dj.EXIT_OK, "ok"))
        self.assertEqual({name: order for name, order, _ in self.runs}, self.WHOLE)
        self.assertEqual([word for *_, word in self.runs], [None] * 3)

    def test_what_goes_first_on_a_phone_without_room_for_its_week(self):
        """There a list that owes the release its numbers does not change the night's order, and one that waited does."""
        for turn, order in ((dj.ReleaseTurn([self.b], [NEW]), ["a", "b", "x"]), (dj.ReleaseTurn([self.x], (), (self.x, 20), [self.x]), ["x", "a", "b"])):
            self.new_phone()
            self.night(release_first=lambda *a, turn=turn, **k: turn, beside_space=lambda *a: (False, {}, {}))
            self.assertEqual([name for name, *_ in self.runs], order)

    def test_two_nights_then_not_again_then_a_try_by_hand(self):
        self.does = {f"{m}'": ["crash"] for m in ("a1", "a2", "b1")}
        crashed, earlier = "crashed at three launches in a row (exit 139)", "crashed (exit 139)"
        first = self.night()
        self.assert_pinned_whole()
        self.assertEqual(first, (dj.EXIT_OK, f"ok; beside {NEW}: 0 of 4 lines, {crashed}, left out for the rest of the sitting; "
                                 f"beside {NEW}: 0 of 1 lines, {earlier}, left out since 2099-01-05"))
        self.assertEqual(self.runs[1][1], self.PINNED["b"], "the list after it does not try the build again that night")
        self.assertEqual(self.night(hour=5)[1].count("left out since 2099-01-05"), 2)     # nor does the night's second sitting

        second = self.night(day=1)
        self.assert_pinned_whole()
        self.assertEqual(self.runs[0][1].count("'"), 3)
        said = re.fullmatch(rf"ok; beside {NEW}: 0 of 4 lines, .*, left out from now on; another try by hand: cd (\S+) && "
                            rf"\./bench dashboard-job nb --try-beside {NEW}; beside {NEW}: 0 of 1 lines, .*, left out since 2099-01-06",
                            second[1])
        self.assertTrue(said, second[1])

        for day in (2, 3):
            later = self.night(day=day)
            self.assertEqual([order for _, order, _ in self.runs], list(self.PINNED.values()))
            self.assertNotIn("by hand", later[1])       # said once
            self.assertEqual(later[1].count("left out since 2099-01-06"), 2)

        by_hand = MONDAY + datetime.timedelta(days=3, hours=8)
        with self.nb.on(by_hand):
            self.assertEqual(dj.try_beside("nb", [NEW]), dj.EXIT_OK)
            self.assertIn("runs again from the next sitting on", self.nb.said.getvalue())
        self.does = {}
        self.assertEqual(self.night(day=4), (dj.EXIT_OK, "ok"))
        self.assertEqual({name: order for name, order, _ in self.runs}, self.WHOLE)

    def test_a_try_by_hand_of_nothing_says_so(self):
        with self.nb.on(MONDAY), contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(dj.try_beside("nb", ["v1.2.3"]), dj.EXIT_CONFIG)
        self.assertIn("v1.2.3 is not left out; left out now: nothing", said.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.nb.base, "try-beside-nb.json")))

    def test_records_of_the_nights_nobody_can_read_mean_try(self):
        self.does = {f"{m}'": ["crash"] for m in ("a1", "a2", "b1")}
        self.night()
        self.night(day=1)
        raw = os.path.join(self.nb.base, "results", "raw")
        for name in os.listdir(raw):
            with open(os.path.join(raw, name, "SESSION.json"), "w") as fh:
                fh.write("{")
        with open(os.path.join(self.nb.base, "try-beside-nb.json"), "w") as fh:
            fh.write("[1, {")
        self.does = {}
        code, reason = self.night(day=2)
        self.assertEqual((code, NEW in reason), (dj.EXIT_OK, False), reason)
        self.assertEqual({name: order for name, order, _ in self.runs}, self.WHOLE)
        with mock.patch.object(bg, "left_out_before", side_effect=ValueError("x")):
            code, reason = self.night(day=3)
        self.assertEqual((code, NEW in reason), (dj.EXIT_OK, False), reason)

    def test_a_hang(self):
        self.does = {"a1'": ["ok", "hang"]}
        said = self.night()
        self.assert_pinned_whole()
        self.assertEqual(said, (dj.EXIT_OK, f"ok; beside {NEW}: 0 of 4 lines, hung (limit 1320 s), left out for the rest of the sitting; "
                                f"beside {NEW}: 0 of 1 lines, hung, left out since 2099-01-05"))

    def test_a_well_night_begins_the_count_anew(self):
        hung = {"a1'": ["ok", "hang"]}
        for day, does, words in ((0, hung, "left out for the rest of the sitting"), (1, {}, ""),
                                 (2, hung, "left out for the rest of the sitting"), (3, hung, "left out from now on")):
            self.does = does
            code, reason = self.night(day=day)
            self.assertEqual((code, words in reason, "from now on" in reason), (dj.EXIT_OK, True, day == 3), reason)
            self.assert_pinned_whole()
        raw = os.path.join(self.nb.base, "results", "raw")
        said = [json.load(open(os.path.join(raw, d, "SESSION.json"))) for d in os.listdir(raw)]
        self.assertEqual(sorted((s["started"][:10], ln) for s in said for ln in s.get("beside") or [] if ln.startswith("BESIDE_WHOLE")), [
            ("2099-01-06", f"BESIDE_WHOLE build=litert-lm/{NEW} beside={NEW} rows={n}") for n in (1, 4)])

    def test_a_build_that_is_not_on_the_phone(self):
        words = f"beside {NEW}: 0 of {{}} lines, its build is not on the phone as android/engine-pins.json has it, left out of this run"
        for day in (0, 1, 2):
            self.new_phone(build=False)
            code, reason = self.night(day=day)
            self.assertEqual(code, dj.EXIT_OK, reason)
            self.assertIn(words.format(4), reason)
            self.assertNotIn("skipped, side build not on the phone", reason)
            self.assert_pinned_whole()
            self.assertEqual([order for _, order, _ in self.runs], list(self.PINNED.values()))
            self.assertEqual([json.loads(word) if word else None for *_, word in self.runs],
                             [{f"litert-lm/{NEW}": {"cause": "not-on-the-phone"}}] * 2 + [None])
        self.new_phone()        # the night that finds it there runs it, however many went without
        self.assertEqual(self.night(day=8), (dj.EXIT_OK, "ok"))
        self.assertEqual({name: order for name, order, _ in self.runs}, self.WHOLE)
        self.put(os.path.join(self.nb.phone.dir, "engines", NEW), **{"libdawn.so": b"another library"})
        self.assertIn(words.format(4), self.night(day=9)[1])
        self.assert_pinned_whole()

    def test_a_pinned_rows_build_that_is_missing_takes_its_own_rows_alone(self):
        with open(self.b, "a") as fh:
            fh.write(f"android litert-lm m/b1 {LONG} backend=cpu engine-build={NEW} file=b1.litertlm\n")
        self.new_phone(build=False)
        reason = self.night()[1]
        self.assertEqual([(name, order) for name, order, *_ in self.runs], list(self.PINNED.items()))
        self.assertIn("; rows left out, side build not on the phone: b (litert-lm", reason)
        with open(self.b, "w") as fh:       # and a list that measures nothing but the newer release
            fh.write(self.row("b1", beside=NEW))
        self.assertIn("; skipped, side build not on the phone: night-android-b.cells", self.night(day=1)[1])

    def test_the_preflight_leaves_the_list_in(self):
        missing = {self.a: {f"/data/local/tmp/llmbench/engines/{NEW}/litert_lm_advanced_main": ""}}
        dev = dict(self.nb.dev, hold=None)
        with self.nb.on(MONDAY, missing_id=lambda d: "", require_model=lambda *a: None, android_free_gb=lambda s: 50.0,
                        sh=lambda *a, **k: (0, ""), android_side_builds_missing=lambda *a, **k: missing,
                        ANDROID_LOCK_DIR=self.nb.base):
            info = dj.preflight_android(dev, False, [self.a])
        self.assertEqual((info["side_build_missing"], info["beside_missing"]), ({}, {self.a: {f"litert-lm/{NEW}": ""}}))
        self.assertIn("its beside= rows are left out, the file runs", self.nb.said.getvalue())

    def test_no_room_for_its_weight_caches(self):
        # b: 2 GB of model and as much for its cache are pinned; its twin wants 2 GB more
        self.nb.dev.update(split=[{"cells": self.b, "min_free_gb": 4}], extra_cells=[])
        self.nb.schedule["cells"] = self.b
        took = {}
        for gb in (3.2, 9.0):
            phone = self.new_phone(models=False)
            self.nb.stage(self.b)
            phone.gb = gb + sum(f[0] for f in phone.files.values()) / 1e9
            reason = self.night(day=int(gb))[1]
            took[gb] = (self.runs[0][1], reason)
        self.assertEqual(took[9.0], (self.WHOLE["b"], "ok"))
        self.assertEqual(took[3.2], (self.PINNED["b"], f"ok; beside {NEW}: 0 of 1 lines, no room on the phone for the weight caches "
                                                       "of its lines (0.8 GB too little), left out of this run"))

    def test_a_line_that_comes_back_before_launch_needs_room_for_its_cache(self):
        self.nb.dev.update(split=[{"cells": self.b, "min_free_gb": 4}], extra_cells=[])
        self.nb.schedule["cells"] = self.b
        phone = self.new_phone(models=False)
        self.nb.stage(self.b)
        phone.gb = 3.2 + sum(f[0] for f in phone.files.values()) / 1e9

        def turns(schedule, key, dev, args, info, *a, **k):
            info["beside_rest"] = {} if k.get("ran") is not None else {self.b: {f"litert-lm/{NEW}": bg.NO_WEEK}}
        _, reason = self.night(beside_rotation=turns)
        self.assertEqual(self.runs[0][1], self.PINNED["b"])
        self.assertIn("no room on the phone for the weight caches", reason)

    def test_too_little_room_for_the_pinned_rows_too(self):
        """The run does not start. The reason has the room that the pinned rows need, and nothing of the newer release."""
        self.nb.dev.update(split=[{"cells": self.b, "min_free_gb": 4}], extra_cells=[])
        self.nb.schedule["cells"] = self.b
        phone = self.new_phone(models=False)
        self.nb.stage(self.b)
        phone.gb = 0.5 + sum(f[0] for f in phone.files.values()) / 1e9
        with self.assertRaises(dj.FloorShort) as said:
            self.night()
        self.assertEqual(self.runs, [])
        self.assertIn("b: free 0.6 GB, it needs 2.0 GB (4 GB less 2.0 on the phone", str(said.exception))
        self.assertNotIn(NEW, str(said.exception))

    def test_the_room_that_was_missing(self):
        for gb, said in ((0.9, "0.9"), (0.91, "1.0"), (0.01, "0.1"), (12.0, "12.0"), (0.1 + 0.2, "0.3")):
            self.assertEqual(dj.gb_short(gb), said)
        cell = {"runtime": "litert-lm", "model_id": "m/x", "task": "short-chat", "opts": {"beside": NEW, "engine-build": NEW}}
        lines = []
        guard =bg.Guard([cell], lines.append, lambda c: "litert-lm-cpu", lambda c: "x",
                         json.dumps({f"litert-lm/{NEW}": {"cause": "no-room", "short": "0.9"}}))
        self.assertTrue(guard.out(cell))
        self.assertEqual([bg.read_line(ln)["short"] for ln in lines], ["0.9"])

    def test_no_night_is_long_enough_with_its_lines(self):
        # a: 12 pinned launches of 20 minutes are 4 hours, 24 are 8, a night has less than 5 after its anchors; b has the time for its twin
        self.nb.lengths.update(launches={f"litert-lm/cpu m/{m} {t}|1": [1200.0] for m in ("a1", "a2") for t in ("short-chat", LONG)})
        code, reason = self.night()
        self.assertEqual((code, reason), (dj.EXIT_OK, f"ok; beside {NEW}: 0 of 4 lines, no night is long enough for the list with "
                                                      "its lines, left out of this run"))
        self.assertEqual([(name, order) for name, order, _ in self.runs],
                         [("a", self.PINNED["a"]), ("b", self.WHOLE["b"]), ("x", self.PINNED["x"])])
        self.assertEqual(json.loads(self.runs[0][2]), {f"litert-lm/{NEW}": {"cause": "no-time"}})
        self.assertEqual(self.night(day=1)[1], reason, "the next night asks again, and nothing was held against the release")
        # too long by its pinned rows: its lines are not what keeps it, and the ledger has the length of the list as it is
        self.nb.lengths.update(launches={f"litert-lm/cpu m/{m} {t}|1": [2500.0] for m in ("a1", "a2") for t in ("short-chat", LONG)})
        self.assertIn("a: too long for a night (~19h27m, ", self.night(day=2)[1], "24 launches, and one for each of the twins' caches")
        self.assertEqual([name for name, *_ in self.runs], ["b", "x"])

    def test_a_list_that_was_ended_with_its_lines_runs_without_them(self):
        key, lists = f"matrix|{self.b}", lambda: [(name, order) for name, order, _ in self.runs]
        a, b, x = ("a", self.WHOLE["a"]), ("b", self.PINNED["b"]), ("x", self.PINNED["x"])
        for day, stopped in enumerate((1, 2)):
            self.nb.lengths.update(stopped={key: stopped}, stopped_alone={key: 0})
            code, reason = self.night(day=day)
            self.assertEqual((code, lists()), (dj.EXIT_OK, [a, b, x]))
            self.assertIn(f"beside {NEW}: 0 of 1 lines, no night is long enough for the list with its lines", reason)
        # ended without them too: they stay out, and it starts once more, as the first list of its night
        self.nb.lengths.update(stopped={key: 3}, stopped_alone={key: 1})
        self.assertEqual((self.night(day=2)[0], lists()), (dj.EXIT_OK, [b, a, x]))
        # twice: it waits for a person
        self.nb.lengths.update(stopped={key: 4}, stopped_alone={key: 2})
        for whole, said in (((), "no whole run of it is on record"), ((3600.0,), r"its last whole run took ~\S+")):
            self.nb.lengths["rounds"] = {key: list(whole)} if whole else {}
            reason = self.night(day=3)[1]
            self.assertEqual(lists(), [a, x])
            self.assertRegex(reason, rf"b: too long for a night \(its time limit ended it, {said}\): it waits, the next step is to split the list")

    def test_a_list_that_was_ended_tonight_waits_for_the_next_night(self):
        """The phones fire twice a night, and an end by 07:58 would be a second one for a list that never had a whole night again."""
        key, lists = f"matrix|{self.b}", lambda: [name for name, *_ in self.runs]
        self.nb.lengths.update(stopped={key: 1}, stopped_alone={key: 1}, ended={key: "2099-01-05"})
        code, reason = self.night(hour=5.5)
        self.assertEqual((code, lists()), (dj.EXIT_OK, ["a", "x"]), "a has the time when the newer release's lines give way")
        self.assertIn("b: too long last time (its time limit ended it, no whole run of it is on record): once more as the first list of a night", reason)
        self.assertNotIn("twice running", reason)
        self.assertEqual((self.night(day=1)[0], lists()), (dj.EXIT_OK, ["b", "a", "x"]))

    def test_a_run_has_the_time_its_lines_need(self):
        # a: 12 pinned launches of 10 minutes, 12 of their twins and one for each of the four caches that the twins build in every
        # run (two files, two contexts), so 28 twelfths of its half of the phone's 6 hours; x has none
        self.nb.lengths.update(launches={f"litert-lm/cpu m/{m} {t}|1": [600.0] for m in ("a1", "a2") for t in ("short-chat", LONG)})
        with_lines = self.night()[1]
        limits = {name: self.limits[f] / 3600 for name, f in (("a", self.a), ("x", self.x))}
        self.assertEqual((with_lines, round(limits["a"], 1), limits["x"]), ("ok", 7.0, 1.0))

    def test_a_lists_length_is_its_own(self):
        """Two lists have the same model at other bits, so rows of one name, and the second rests longer: what the first one takes
        does not change with the second in the plan, a new line's launches and those of a newer release included."""
        other = os.path.join(self.nb.base, "matrices", "night-android-bits.cells")
        os.makedirs(os.path.dirname(other), exist_ok=True)
        with open(other, "w") as fh:
            fh.write("".join(self.row(m, t).replace(" file=", " cooldown=900 file=int8-") for m in ("a1", "a2") for t in ("short-chat", LONG)))
        run, row = f"matrix|{self.a}", "litert-lm/cpu m/a1 short-chat|1"
        lengths = dict(self.nb.lengths, launches={row: [200.0]}, rounds={run: [900.0]}, made={run: [{row: 3}]})
        took = []
        for runs in ([("matrix", self.a, "a")], [("matrix", self.a, "a"), ("matrix", other, "bits")]):
            s = dj.hold_eta.Sitting(dj.hold_eta.plan_stages(runs, dict(self.nb.dev, split=[], extra_cells=[]), "nb", lengths), lengths)
            took.append([s.start_length(s.stages[0]), s.stage_split(s.stages[0], MONDAY, s.own_lengths())[0]])
        self.assertEqual(took[0], took[1])

    def test_a_build_that_is_out_costs_the_plan_nothing(self):
        def plan(day):
            args = argparse.Namespace(cells=None, part=None, one_part=True, line=True, rerun_files={}, skip_tonight=set(), profile=False)
            with self.nb.on(MONDAY + datetime.timedelta(days=day), android_side_builds_missing=REAL_MISSING):
                s = dj.planned_sitting(self.nb.schedule, "nb", self.nb.dev, args, {"window_halves": True}, send=False)
                return {st.cells: round(s.start_length(st) / 60) for st in s.stages[1:]}
        self.nb.lengths.update(launches={f"litert-lm/cpu m/{m} {t}|1": [600.0] for m in ("a1", "a2", "b1") for t in ("short-chat", LONG)})
        before = plan(0)
        self.does = {"a1'": ["ok", "hang"]}
        self.night(day=1)
        self.night(day=2)
        after = plan(3)
        # 12 and 3 launches of 10 minutes, and one for each cache
        self.assertEqual([before[f] - after[f] for f in (self.a, self.b, self.x)], [160, 40, 0])

    def test_a_phone_that_runs_the_snapdragon_file(self):
        """Its llama.cpp rows run another file of the release than the list says: every word of the job to the runner has the name of the
        build that runs there (android/phone-settings.json; the phone's line may change from one night to the next)."""
        self.nights_with("snapdragon", "llama.cpp/b9-snapdragon")

    def test_a_phone_that_runs_the_plain_file(self):
        self.nights_with("", "llama.cpp/b9")

    def nights_with(self, file, name):
        """The nights of a phone whose setting for llama.cpp on the CPU is `file`; `name`: the build its rows of the newer release run."""
        row = "android llama.cpp m/{0} {1} backend=cpu file={0}.litertlm{2}\n"
        for path, models in ((self.a, ("a1", "a2")), (self.b, ("b1",))):
            with open(path, "w") as fh:
                fh.write("".join(row.format(m, "short-chat", more) for m in models for more in ("", " engine-build=b9 beside=b9")))
        self.new_phone()
        phone, known = self.nb.dev["identifier"], {}
        settings = dj.phone_runner().phone_settings
        for what in (mock.patch.dict(settings.LLAMA_CPU, {phone: {"file": file, "ubatch": None}}), mock.patch.object(settings, "phone_of", lambda serial: phone),
                     mock.patch.dict(globals(), REAL_MISSING=lambda *a, **k: known)):
            what.start()
            self.addCleanup(what.stop)

        def given():
            return [(order.count("'"), {b: said["cause"] for b, said in json.loads(env or "{}").items()}) for _, order, env in self.runs[:2]]
        # not on the phone: that run goes without its rows
        known.update({self.a: {f"/data/local/tmp/llmbench/engines/{name[10:]}/bin/llama-server": ""}})
        self.night()
        self.assertEqual(given(), [(0, {name: "not-on-the-phone"}), (3, {})])
        known.clear()
        # it hangs: the next list of the night goes without it, and after a second night every list
        self.does = {"a1'": ["hang"]}
        for day, first in ((1, 1), (2, 1), (3, 0)):
            self.night(day=day)
            self.assertEqual(given(), [(first, {} if first else {name: "hung"}), (0, {name: "hung"})], day)
        with self.nb.on(MONDAY + datetime.timedelta(days=3, hours=12)):
            self.assertEqual(dj.try_beside("nb", ["b9"]), 0, "a person names the release, not the file")
        # two words that come from the list itself: what its rows run, and what is out once the night's time for newer releases is used up
        self.assertEqual({dj.beside_guard.build_of(c) for c, _ in dj.part_rows(self.a, self.nb.dev)}, {None, name})
        spent = argparse.Namespace(beside_out={}, beside_used={"another": {"over": dj.beside_guard.SLOW_BUDGET_S + 1}})
        self.assertEqual(dj.beside_out(spent, {}, self.a, self.nb.dev), {name: {"cause": dj.beside_guard.SPENT}})
        # no night is long enough for the list with its lines
        self.does = {}
        self.nb.lengths.update(launches={f"llama.cpp/cpu m/{m} short-chat|1": [2000.0] for m in ("a1", "a2")})
        self.night(day=4)
        self.assertEqual(given()[0], (0, {name: "no-time"}))

    def test_the_plan_reads_which_caches_are_there_from_the_records(self):
        record = {"device": self.nb.dev["identifier"], "runtime": "litert-lm-cpu", "model_file": "m_a1_a1.litertlm", "engine_artifact": "e",
                  "context_tokens": "2048"}
        args = argparse.Namespace(cells=None, part=None, one_part=True, line=True, rerun_files={}, skip_tonight=set(), profile=False)
        for rows, forms in (([record, dict(record, device="another")], ["litert-lm-cpu|m_a1_a1.litertlm|e|2048"]), ([], None)):
            with self.nb.on(MONDAY, load_rows=lambda path=None, _rows=rows: _rows):
                s = dj.planned_sitting(self.nb.schedule, "nb", self.nb.dev, args, {"window_halves": True}, send=False)
            self.assertEqual(s.hist["forms"], forms)

    def test_the_night_has_one_budget_for_all_its_lists(self):
        # its launches take 460 s more: list a uses the night's 30 minutes up with the fourth, list b runs without its line
        self.does = {f"{m}'": ["ok:270"] for m in ("a1", "a2", "b1")}
        code, reason = self.night()
        self.assert_pinned_whole()
        self.assertEqual([order.count("'") for _, order, _ in self.runs], [4, 0, 0])
        self.assertEqual((code, reason), (dj.EXIT_OK, f"ok; beside {NEW}: 0 of 4 lines, too slow (launches at least 2 times as long as "
                                          f"the pinned ones, 30 minutes more in one night), left out for the rest of the sitting; beside {NEW}: 0 of 1 lines, too slow, "
                                          "left out since 2099-01-05"))
        reason = self.night(day=1)[1]       # the second night is its last one, and the third asks for nothing
        self.assertIn("in one night), left out from now on; another try by hand: ", reason)
        self.night(day=2)
        self.assertEqual({name: order for name, order, _ in self.runs}, self.PINNED)

    def test_a_release_that_is_a_quarter_slower_is_measured_every_night(self):
        self.does = {**{m: ["ok:400"] for m in ("a1", "a2", "b1")}, **{f"{m}'": ["ok:500"] for m in ("a1", "a2", "b1")}}
        self.nb.lengths.update(launches={f"litert-lm/cpu m/{m} {t}|1": [600.0] for m in ("a1", "a2", "b1") for t in ("short-chat", LONG)})
        for day in range(4):
            reason = self.night(day=day)[1]
            self.assert_pinned_whole()
            self.assertEqual([order.count("'") for _, order, _ in self.runs], [10, 0, 0], reason)
            for part in (" (33 by this one)", ""):
                self.assertIn(f"the 30 minutes a night has for newer releases were used up{part}, left out for the rest of the night", reason)
            self.assertNotIn("from now on", reason)

    def test_a_list_that_is_cut_has_said_what_it_took(self):
        # list a is cut after three launches of the release, 460 s more each: list b has seven minutes left for its line
        self.does, self.cut_after = {f"{m}'": ["ok:270"] for m in ("a1", "a2", "b1")}, 3
        reason = self.night()[1]
        self.assertEqual([order.count("'") for _, order, _ in self.runs], [3, 1, 0], reason)
        # the same when the phone's hold is lost in the middle: what runs next in that night knows it
        real = self.matrix

        def lost(cells, *a, **k):
            real(cells, *a, **k)
            if cells == self.a:
                raise dj.HoldLost("the hold is gone")
            return 0
        with mock.patch.object(self, "matrix", lost), contextlib.suppress(dj.HoldLost):
            self.night(day=7)
        self.assertEqual([order.count("'") for _, order, _ in self.runs], [3])
        self.cut_after = None
        self.night(day=7, hour=4)
        self.assertEqual([order.count("'") for _, order, _ in self.runs], [1, 0, 0])

    def test_a_sitting_by_day_has_a_time_of_its_own(self):
        self.does = {**{m: ["ok:400"] for m in ("a1", "a2", "b1")}, **{f"{m}'": ["ok:500"] for m in ("a1", "a2", "b1")}}
        self.nb.lengths.update(launches={f"litert-lm/cpu m/{m} {t}|1": [600.0] for m in ("a1", "a2", "b1") for t in ("short-chat", LONG)})
        for hour, launches in ((2, 10), (5, 0), (12, 10), (15, 0), (22, 10), (25, 0)):
            reason = self.night(hour=hour)[1]
            self.assertEqual([order.count("'") for _, order, _ in self.runs], [launches, 0, 0], (hour, reason))
            self.assert_pinned_whole()

    def test_a_try_by_hand_says_when_it_begins(self):
        self.does = {f"{m}'": ["ok:270"] for m in ("a1", "a2", "b1")}
        self.night(), self.night(day=1)
        for hours, words in ((34, "from the next sitting on; "), (26, "from the next night on (newer releases have used up their time of this one); ")):
            with self.nb.on(MONDAY + datetime.timedelta(hours=hours)):
                self.assertEqual(dj.try_beside("nb", [NEW]), dj.EXIT_OK)
                self.assertIn(f"runs again {words}", self.nb.said.getvalue())
                os.unlink(dj.try_beside_path("nb")) if hours == 34 else None
        self.night(day=1, hour=5)
        self.assertEqual([order.count("'") for _, order, _ in self.runs], [0, 0, 0])
        self.night(day=2)
        self.assertEqual([order.count("'") for _, order, _ in self.runs], [4, 0, 0])

    def test_what_one_release_used_up_leaves_the_other_out(self):
        other = "v9.9.8"        # list b has a line of another release, which is well
        files = {n: f"{other} {n}".encode() for n in self.files}
        sha = {n: bench.hashlib.sha256(b).hexdigest() for n, b in files.items()}
        self.pins["litert-lm"][other] = {**{f"{n}_sha256": sha[n] for n in ("litert_lm_main", "litert_lm_advanced_main")},
                                         "so_files": {"libdawn.so": sha["libdawn.so"]}}
        self.put(os.path.join(self.nb.phone.dir, "engines", other), **files)
        with open(self.b, "w") as fh:
            fh.write(self.row("b1") + self.row("b1", beside=other))
        self.does = {f"{m}'": ["ok:270"] for m in ("a1", "a2")}
        reason = self.night()[1]
        self.assertEqual([order.count("'") for _, order, _ in self.runs], [4, 0, 0])
        self.assertTrue(reason.endswith(f"beside {other}: 0 of 1 lines, the 30 minutes a night has for newer releases were used up, "
                                        "left out for the rest of the night"), reason)
        self.assertEqual(json.loads(self.runs[1][2]), {f"litert-lm/{other}": {"cause": "budget-spent"}})
        self.does = {}      # the next night has its own half hour, and nothing is held against the other release
        self.assertEqual((self.night(day=1)[1], [order.count("'") for _, order, _ in self.runs]), ("ok", [12, 3, 0]))

    def test_the_lists_before_count_against_the_next_ones(self):
        # list b first took 26 minutes more; list a has four left for its lines, then the release is slow
        self.does = {"b1'": ["ok:300"], "a1'": ["ok:170"], "a2'": ["ok:170"]}
        order = {"split": [{"cells": self.b, "min_free_gb": 1}, {"cells": self.a, "min_free_gb": 1}], "extra_cells": []}
        self.nb.dev.update(order)
        reason = self.night()[1]
        self.assertEqual([(name, n.count("'")) for name, n, _ in self.runs], [("b", 3), ("a", 1)])
        self.assertEqual({name: " ".join(n for n in o.split() if not n.endswith("'")) for name, o, _ in self.runs},
                         {k: self.PINNED[k] for k in "ab"})
        self.assertIn(f"beside {NEW}: 0 of 4 lines, too slow (launches at least 2 times as long as the pinned ones, 30 minutes more in one night), left out", reason)

    def test_a_phone_that_comes_back_keeps_its_night(self):
        real = self.matrix

        def run(cells, platform, camp, env, *a, **k):
            code = real(cells, platform, camp, env, *a, **k)
            start[0] = self.slept
            return 2 if cells == self.a else code

        def engines(serial):
            asked.append(self.slept - start[0])
            return None if back_s is None or asked[-1] < back_s else {}
        for day, (back_s, lists) in enumerate(((0, "abx"), (40, "abx"), (None, "a"))):
            start, asked = [0], []
            with mock.patch.object(self, "matrix", run):
                code, reason = self.night(day=day, phone_engines=engines)
            self.assertEqual("".join(name for name, *_ in self.runs), lists, (back_s, reason))
            self.assertEqual(asked[-1], 300 if back_s is None else back_s)
            self.assertEqual((code == dj.EXIT_DEVICE, "no run after it" in reason), (back_s is None, back_s is None), reason)

    def test_an_engine_that_cannot_be_ended_ends_the_night(self):
        real = self.matrix

        def run(cells, platform, camp, env, *a, **k):
            code = real(cells, platform, camp, env, *a, **k)
            if cells != self.a:
                return code
            if word:
                with open(os.path.join(self.nb.base, dj.campaign_rel(camp, platform), "DEVICE_LOST.txt"), "w") as fh:
                    fh.write(word + "\n")
            return 2
        stuck = {"4711": "litert_lm_main"}
        for day, (word, left, said) in enumerate((("the engine still runs", {}, "the engine still runs"),
                                                  ("", stuck, "an engine still runs on the phone: litert_lm_main (pid 4711)"),
                                                  ("", None, "the phone's process list could not be read after the run"))):
            with mock.patch.object(self, "matrix", run):
                code, reason = self.night(day=day, phone_engines=lambda serial, left=left: left)
            self.assertEqual((code, [name for name, *_ in self.runs]), (dj.EXIT_DEVICE, ["a"]), reason)
            self.assertIn(f"; a: {said}; no run after it", reason)
            raw = os.path.join(self.nb.base, "results", "raw")
            sessions = [json.load(open(os.path.join(raw, d, "SESSION.json"))) for d in os.listdir(raw)]
            newest = max((s for s in sessions if os.path.basename(s["cells"]) == os.path.basename(self.a)), key=lambda s: s["started"])
            self.assertEqual((newest["verdict"], newest["device_lost"]), ("DEVICE", [said]))
        word = ""
        with mock.patch.object(self, "matrix", run):
            code, reason = self.night(day=5, phone_engines=lambda serial: {})
        self.assertEqual([name for name, *_ in self.runs], ["a", "b", "x"], "a runner's error alone stops nothing after it")
        self.assertNotIn("no run after it", reason)

    def test_its_rows_are_never_due_alone(self):
        want = {c["line"]: c for c in dj.load_cells(self.a)}
        with mock.patch.object(dj, "cells_measured", lambda *a, **k: (want, dict.fromkeys(want, 0))):
            rows = dj.rows_not_run("results/raw/none", self.a, "android", "NB", "nb", open_rows=True)
        self.assertEqual(dj.not_run.due({"not_run": rows}, dj.not_run.ONCE),
                         [self.row(m, t).strip() for m in ("a1", "a2") for t in ("short-chat", LONG)])
        self.assertEqual(dj.not_run.due({"not_run": rows}), [])

    def test_a_list_goes_first_until_the_release_had_its_try(self):
        def session(name, **said):
            os.makedirs(os.path.join(raw, name))
            with open(os.path.join(raw, name, "SESSION.json"), "w") as fh:
                json.dump({"cells": self.a, **said}, fh)
        raw = os.path.join(self.nb.base, "results", "raw")
        line = "CELL_LEFT_OUT litert-lm-cpu m/a1 short-chat beside=v9.9.9 cause={} launches=0 build=v9.9.9"
        for cause in bg.CAUSES:
            session(cause, skipped=[line.format(cause)])
        session("records", releases=["v9.9.8"], skipped=["CELL_SKIP x", line.format("hung")])
        session("nothing", skipped=["CELL_SKIP x"])
        session("partial", releases=[NEW], skipped=[line.format(bg.NO_WEEK).replace("launches=0", "launches=1")])
        with mock.patch.object(dj, "ROOT", self.nb.base):
            got = {os.path.basename(k): v.get("releases") for k, v in dj.load_session_gate().items()}
        self.assertEqual({k: v for k, v in got.items() if v}, {
            **{c: [NEW] for c in bg.CAUSES if c not in (*bg.NO_TRY, "old-settings")}, "records": ["v9.9.8", NEW]})

    def test_a_timeout_names_the_engine_that_ran(self):
        path = os.path.join(self.nb.base, "job.log")

        def cut(cells, platform, camp, *a, **k):
            os.makedirs(os.path.join(self.nb.base, dj.campaign_rel(camp, platform)))
            if cells == self.nb.anchors:
                return 0
            if launches:
                print(f"=== litert-lm/cpu m/a1 short-chat (02:03:04)\n=== litert-lm/cpu m/a1 short-chat beside={NEW} (02:33:44)\nrun 1/1", file=log)
            return 124
        with open(path, "w") as log:
            print("=== an earlier run's launch (01:00:00)", file=log)
            launches = False
            with mock.patch.object(self, "matrix", cut):
                code, reason = self.night(_LOG=log)
                self.assertEqual(code, dj.EXIT_TIMEOUT)
                self.assertRegex(reason, "; a was cut at its time limit(;|$)", "it had no launch: none is named, not an earlier run's")
                launches = True
                code, reason = self.night(day=1, _LOG=log)
        self.assertEqual(code, dj.EXIT_TIMEOUT)
        self.assertIn(f"; a was cut at its time limit while litert-lm/cpu m/a1 short-chat beside={NEW} (02:33:44) ran", reason)
        self.assertEqual(dj.last_launch(None), "")


class Turns(Bench):
    """A week without the hours for every line of the newer release (scripts/beside_turns.py). A launch takes 300 s here: list a
    3,630 s and 4,800 s more with its lines, b 930 s and 1,200 s more, x 930 s."""

    def short(self, seconds):
        """The phone goes back so early that a night has `seconds` for its lists."""
        with self.nb.on(MONDAY):
            args = argparse.Namespace(cells=None, one_part=True, week_left=None, part_entry=None, skip_tonight=set())
            s = dj.planned_sitting(self.nb.schedule, "nb", self.nb.dev, args, {"window_halves": True}, send=False)
            anchor = s.start_length(s.stages[0])
        self.nb.dev["release_by"] = f"{MONDAY + datetime.timedelta(seconds=anchor + seconds):%H:%M}"
        return anchor

    def test_a_launch_estimate_no_longer_than_the_rest(self):
        with self.nb.on(MONDAY), mock.patch.object(rc, "COOLDOWN", 60):
            plan = {rc.launch_label(c): 60 for c, _ in dj.part_rows(self.b, self.nb.dev)}
            env = {bg.END_ENV: json.dumps([MONDAY.timestamp() + 600, plan])}
            self.nb.takes = lambda cells, out: 240
            self.assertEqual(bench.WeekBench.rounds(self.nb, self.b, {}, env, 480), 480)

    def test_a_day_keeps_the_pinned_time_of_b_and_x(self):
        seen, run = {}, self.matrix

        def matrix(cells, platform, camp, env, *a, **k):
            if bg.END_ENV in env:
                seen[cells] = json.loads(env[bg.END_ENV])
            return run(cells, platform, camp, env, *a, **k)
        self.nb.dev["release_by"] = "16:00"
        with mock.patch.object(self, "matrix", matrix):
            self.assertEqual(self.night(day=6, hour=11), (dj.EXIT_OK, "ok"))
        self.assertNotIn("WARN the turns", self.nb.said.getvalue())
        self.assertEqual(self.limits[self.a], 5 * 3600 - 3630)
        end = D(2099, 1, 11, 16).timestamp()
        self.assertEqual({f: end - at for f, (at, _) in seen.items()}, {self.a: 3630, self.b: 1815})
        self.assertEqual(len(seen[self.a][1]), 8)
        self.assertGreater(min(seen[self.a][1].values()), 300)

    def test_once_keeps_time_for_the_extra_list_after_the_whole_set(self):
        with open(self.nb.whole, "a") as fh:
            fh.write(self.row("a1", beside="v9.1.0"))
        sunday = MONDAY + datetime.timedelta(days=6)
        seen = {}

        def record(cells, platform, camp, env, *a, **k):
            seen[cells] = env.get(bg.END_ENV)
            return self.nb.run(cells, platform, camp, env, *a, **k)
        args = argparse.Namespace(suffix=None, dry_run=False, cells=None, part=None, one_part=False, line=False, started_at=sunday, once=True)
        result, ran = self.nb.sit(sunday, own=False, args=args, run_matrix=record,
                                  hold_acquire=lambda schedule, dev, line=None: self.nb.join(schedule, dev, sunday, 0, "once"))
        self.assertEqual(ran, ["anchors", "whole", "x"], result)
        self.assertTrue(seen[self.nb.whole])
        self.assertEqual(json.loads(seen[self.nb.whole])[0], sunday.replace(hour=8).timestamp() - 1815)
        self.assertIsNone(seen[self.x])

    def test_a_run_never_gets_the_end_of_the_run_before_it(self):
        rotate, run, told = dj.rotation_of, self.matrix, []

        def settle(*a, **k):
            if k.get("current") == self.b:
                raise ValueError("no estimate")
            return rotate(*a, **k)

        def matrix(cells, platform, camp, env, *a, **k):
            if bg.END_ENV in env:
                told.append(cells)
            return run(cells, platform, camp, env, *a, **k)
        with mock.patch.object(self, "matrix", matrix):
            self.assertEqual(self.night(rotation_of=settle), (dj.EXIT_OK, "ok"))
        self.assertEqual(told, [self.a])

    def test_the_evening_keeps_the_copies_in_the_order_the_nights_use(self):
        """Only a fits on Monday. When x cannot come first for a release, its copy goes before Tuesday's b."""
        self.short(4200)
        with open(self.x, "a") as fh:
            fh.write(self.row("x1", beside=NEW))
        phone = self.new_phone(gb=10.9, models=False)
        self.nb.stage(self.b, self.x)
        _, sent, _ = self.nb.evening(MONDAY - datetime.timedelta(hours=5), release_first=lambda *a, **k: dj.ReleaseTurn([self.x], [NEW]))
        self.assertEqual([name for name, _ in sent], Evenings.A)
        self.assertEqual(phone.removed, Evenings.X)

    def test_one_build_fits_beside_the_pinned_lists(self):
        """b has two builds of one release. There is time for one of them before x."""
        with open(self.b, "a") as fh:
            for tag in (None, NEW):
                fh.write(self.row("b1", beside=tag).replace("backend=cpu", "backend=gpu").replace(f"engine-build={NEW}", f"engine-build={NEW}-pregpu"))
        anchor = self.short(4700)
        info = {"window_halves": True, "beside_space": (False, {}, {})}
        args = argparse.Namespace(cells=None, one_part=True, week_left=None, part_entry=None, skip_tonight={self.a})
        with self.nb.on(MONDAY):
            dj.planned_sitting(self.nb.schedule, "nb", self.nb.dev, args, info, MONDAY + datetime.timedelta(seconds=anchor + 4700), send=False)
        self.assertEqual(info["beside_rest"], {self.b: {f"litert-lm/{NEW}-pregpu": bg.NO_WEEK}})

    def orders(self):
        return {name: order for name, order, _ in self.runs}

    def test_the_lines_give_way_and_come_first_in_the_next_week(self):
        self.short(9000)
        code, reason = self.night(day=6)        # the week's last night: a, b and x fit with b's lines, not with a's
        self.assertEqual(self.orders(), {"a": self.PINNED["a"], "b": self.WHOLE["b"], "x": self.WHOLE["x"]})
        self.assertEqual((code, reason), (dj.EXIT_OK, f"ok; beside {NEW}: 0 of 4 lines, the nights left of the week hold fewer lists "
                                          "with its lines, left out of this run"))
        # a new week has the hours. a never had its lines, so it goes first; then nobody waits for a turn, and b has them again
        self.assertEqual(self.night(day=7), (dj.EXIT_OK, "ok"))
        self.assertEqual([name for name, *_ in self.runs][0], "a")
        self.assertEqual(self.orders(), self.WHOLE)

    def test_an_unsplit_weekly_list_counts_its_turn(self):
        """A sitting of the whole list counts toward the next turn on a phone without split lists."""
        cells = Path(self.nb.base) / "whole.cells"
        tag = "v9.1.0"
        cells.write_text(self.row("b1", beside=tag))
        known = dict(session_cells={"one": str(cells)}, session_gate={"one": {"releases": [tag]}},
                     rows=[], admitted={}, skip=set())
        with mock.patch.object(dj, "device_sessions", return_value={"nb": [(MONDAY, "one")]}):
            got = dj.beside_turns_had({"cells": str(cells)}, "nb", {"platform": "android"}, known)
        self.assertEqual(got, {str(cells): {tag: 1}})

    def test_the_build_that_waited_gets_the_next_night(self):
        """When a release had only its CPU build, the GPU build gets the next turn."""
        release = "v9.1.0"
        cpu, gpu = f"litert-lm/{release}", f"litert-lm/{release}-pregpu"
        with open(self.b, "w") as fh:
            for tag in (None, release):
                row = self.row("b1", beside=tag)
                fh.write(row)
                fh.write(row.replace("backend=cpu", "backend=gpu")
                         .replace(f"engine-build={release}", f"engine-build={release}-pregpu"))
        anchor = self.short(4700)
        info = {"window_halves": True, "beside_space": (False, {}, {})}
        args = argparse.Namespace(cells=None, one_part=True, week_left=None, part_entry=None, skip_tonight={self.a})
        skipped = f"CELL_LEFT_OUT litert-lm-gpu m/b1 short-chat beside={release} cause={bg.NO_WEEK} build={release}-pregpu launches=0"
        with self.nb.on(MONDAY, load_session_gate=dj.load_session_gate), mock.patch.multiple(
                dj, session_docs=lambda: {"one": {"releases": [release], "skipped": [skipped]}},
                device_sessions=lambda *a: {"nb": [(MONDAY, "one")]}):
            known = dict(session_cells={"one": self.b}, session_gate=dj.load_session_gate(), rows=[], admitted={}, skip=set())
            args.beside_turns = dj.beside_turns_had(self.nb.schedule, "nb", self.nb.dev, known)
            dj.planned_sitting(self.nb.schedule, "nb", self.nb.dev, args, info,
                               MONDAY + datetime.timedelta(seconds=anchor + 4700), send=False)
        self.assertEqual({name: args.beside_turns[self.b].get(name, 0) for name in (cpu, gpu)}, {cpu: 1, gpu: 0})
        self.assertNotIn(gpu, info["beside_rest"][self.b])

    def test_a_line_counts_as_measured_in_whichever_list(self):
        day = os.path.join(self.nb.base, "matrices", "day.cells")
        a = [self.row(m, t, NEW) for m in ("a1", "a2") for t in ("short-chat", LONG)]
        os.makedirs(os.path.dirname(day), exist_ok=True)
        for lines, want in ((a[:1], {self.a: 0, self.b: 0}), ([self.row("b1", beside=NEW)], {self.a: 0, self.b: 1}), (a, {self.a: 1, self.b: 0})):
            with open(day, "w") as fh:
                fh.write("".join(lines))
            for releases, n in (([NEW], 1), ([], 0)):
                with mock.patch.multiple(dj, device_sessions=lambda *a, **k: {"nb": [(MONDAY, "c")]}, load_session_cells=lambda: {"c": day},
                                         load_session_gate=lambda: {"c": {"releases": releases}}, load_rows=lambda: [], load_admission=lambda: {}):
                    self.assertEqual(dj.beside_turns_had(self.nb.schedule, "nb", self.nb.dev),
                                     {f: {NEW: had * n} for f, had in want.items()})

    def test_a_list_passed_over_this_night_keeps_its_turn(self):
        self.new_phone(models=False)
        self.nb.stage(self.nb.anchors, self.b, self.x)
        had, asked, week = {self.a: {NEW: 0}, self.b: {NEW: 1}}, [], dj.beside_turns.week

        def settle(first, usual, length, nights):
            asked.append(({f for f, _ in first}, nights.here, {f: length(f, frozenset()) for f, _ in first}))
            return week(first, usual, length, nights)
        with mock.patch.object(dj, "beside_turns_had", lambda *a: had), mock.patch.object(dj.beside_turns, "week", settle):
            self.night()
        self.assertEqual(self.orders(), {"b": self.PINNED["b"], "x": self.WHOLE["x"]})      # b had its lines, a waits for a night with its files
        lists, here, needs = asked[-1]
        self.assertIn(self.a, lists)
        self.assertNotIn(self.a, here)
        self.assertEqual(needs[self.a], asked[0][2][self.a], "it takes the time that it had before it was passed over")

    def test_an_error_in_the_turns_costs_no_list_its_night(self):
        with mock.patch.object(dj.beside_turns, "week", side_effect=ValueError("a made-up error")):
            self.assertEqual(self.night(), (dj.EXIT_OK, "ok"))
        self.assertEqual(self.orders(), self.WHOLE)
        self.assertIn("WARN the turns of the lines beside were not settled: ValueError: a made-up error", self.nb.said.getvalue())

    def test_the_wait_for_the_phone_counts_the_pinned_rows(self):
        with self.nb.on(MONDAY):
            args = argparse.Namespace(cells=None, one_part=True, week_left=None, part_entry=None, skip_tonight=set())
            deadline, got = MONDAY + datetime.timedelta(hours=6), []
            s = dj.planned_sitting(self.nb.schedule, "nb", self.nb.dev, args, {"window_halves": True}, send=False)
            for gone in ((self.b, self.x), (self.x,)):      # a alone; then until b, the shorter one, still ends in time
                args.skip_tonight = set(gone)
                until, _, _, tag = dj.line_room(self.nb.schedule, "nb", self.nb.dev, args, deadline, MONDAY)
                got.append((tag, round((deadline - until).total_seconds() - s.start_length(s.stages[0]) - dj.hold_eta.GATE_RESERVE_S)))
            pinned = [round(dj.pinned_need(s, f)[1]) for f in (self.a, self.b)]
        self.assertEqual((got, pinned), ([("a", 3630), ("a", 930)], [3630, 930]))

    def test_the_evening_sends_for_every_list_that_fits_without_the_lines(self):
        self.put(os.path.join(self.bins, NEW))
        self.new_phone(models=False)
        # one anchor phase and the lists a, b and x with a's lines; three sittings of their own have room for them only without
        anchor = self.short(9500)
        self.nb.dev["release_by"] = f"{MONDAY + datetime.timedelta(seconds=3 * anchor + 5490 + 3 * dj.hold_eta.GATE_RESERVE_S + 60):%H:%M}"
        _, _, log = Evenings.evening(self, MONDAY - datetime.timedelta(hours=5))
        self.assertIn("expected tonight from 02:00: a, b, x;", log)


class Evenings(Bench):
    """The evening step sends the newer release's build, after its list's own files; without it the list still gets its evening."""
    NOW = MONDAY - datetime.timedelta(hours=5)
    A, B, X = ["m_a1_a1.litertlm", "m_a2_a2.litertlm"], ["m_b1_b1.litertlm"], ["m_x1_x1.litertlm"]
    BUILD = f"engines/{NEW}.part"

    def evening(self, now=None, **patches):
        """-> (what was sent in turn, the reasons of its ledger lines, its log)"""
        self.nb.ledger.clear()
        code, sent, _ = self.nb.evening(now or self.NOW, android_side_builds_missing=REAL_MISSING, **patches)
        order = []
        for name, _ in sent:
            name = "/".join(name.split("/")[:2]) if name.startswith("engines/") else name
            order += [name] if order[-1:] != [name] else []
        self.assertTrue(all(r["verdict"] == "EVENING" and r["exit"] == 0 for r in self.nb.ledger), self.nb.ledger)
        self.code = code
        return order, [r["reason"] for r in self.nb.ledger], self.nb.said.getvalue()

    def test_a_plan_without_one_measured_launch_says_so_first(self):
        words = "nb: no launch of this phone on record: the lengths are guesses, 300 s a launch and more where it rests longer"
        self.new_phone()
        log = self.evening()[2]
        self.assertIn(words, log)
        self.assertLess(log.index(words), log.index("expected tonight from 02:00: "))
        self.assertEqual(log.count("no launch of this phone on record"), 1)
        # an older log gives a list its own length and no launch
        a_list = f"matrix|{os.path.relpath(self.a, self.nb.base)}"
        for table, there in (("launches", {"litert-lm/cpu m/x1 short-chat|1": [200.0]}), ("rounds", {a_list: [900.0]})):
            with self.subTest(table), mock.patch.dict(self.nb.lengths, {table: there}):
                self.assertNotIn("no launch of this phone on record", self.evening()[2])

    def test_it_goes_after_its_lists_own_files(self):
        self.put(os.path.join(self.bins, NEW))
        phone = self.new_phone(build=False, models=False)
        self.assertEqual(self.evening()[:2], ([*self.A, self.BUILD, *self.B, *self.X], []))
        self.assertEqual(phone.has(NEW), self.files)

    def words(self, reasons, why):
        self.assertEqual(len(reasons), 1, reasons)
        self.assertTrue(reasons[0].startswith(f"evening step: beside {NEW} (litert-lm): "), reasons)
        self.assertIn(why, reasons[0])
        self.assertTrue(reasons[0].endswith("; its lines are left out tonight, the lists run without them; the next evening tries again by "
                                            "itself; by hand: android/README.md, 'Side builds'"), reasons)

    def test_one_that_is_not_to_be_had(self):
        self.new_phone(build=False, models=False)
        with mock.patch("side_build_fetch.source", lambda build: None):
            sent, said, log = self.evening()
        self.assertEqual(sent, [*self.A, *self.B, *self.X])
        self.words(said, "not on the phone and not to be had here: ")
        self.assertIn("expected tonight from 02:00: a, b, x;", log)
        self.assertNotIn("not run tonight", log)

    def test_one_whose_send_is_cut_off(self):
        self.put(os.path.join(self.bins, NEW))
        self.new_phone(build=False, models=False)

        def cut(build, serial):
            raise SystemExit("the cable is gone")
        with mock.patch.object(self.nb.rc, "push_side_build", cut):
            sent, said, _ = self.evening()
        self.assertEqual(sent, [*self.A, *self.B, *self.X])
        self.words(said, "not sent (exit 1: the cable is gone")
        self.nb.stage(self.a, self.b, self.x)
        self.night()
        self.assert_pinned_whole()

    def test_one_that_is_there_with_other_files(self):
        self.put(os.path.join(self.bins, NEW))
        phone = self.new_phone(models=False)
        self.put(os.path.join(phone.dir, "engines", NEW), **{"libdawn.so": b"another library"})
        sent, said, _ = self.evening()
        self.assertEqual(sent, [*self.A, *self.B, *self.X])
        self.words(said, "never written over")
        self.assertEqual(phone.has(NEW)["libdawn.so"], b"another library")

    def test_no_time_and_no_room_for_it(self):
        self.put(os.path.join(self.bins, NEW))

        def big(copy, gb):
            return int(gb * 1e9) if isinstance(copy, dj.BuildCopy) else os.path.getsize(copy.local)
        self.new_phone(build=False, models=False, gb=1000.0)
        with mock.patch.object(dj, "send_bytes", lambda c: big(c, 900)):
            sent, said, _ = self.evening()
        self.assertEqual(sent, [*self.A, *self.B, *self.X])
        self.words(said, "no time left for it in ")
        self.nb.dev["free_floor_gib"] = 15      # 16.1 GB; a adds up to 8 without the newer release, which wants 7 more for its caches
        self.new_phone(build=False, models=False, gb=28.0)
        sent, said, _ = self.evening()
        self.assertEqual(sent[:2], self.A)
        self.assertRegex(said[0], r"no room for it and its weight caches \(\d+\.\d GB too little\) in a\b")
        self.words(said, " in b; ")

    def test_its_caches_take_no_room_from_the_next_list(self):
        """They leave the phone when their list ends (drop_beside_caches): the lists after it are sent as if there were none."""
        self.put(os.path.join(self.bins, NEW))
        self.nb.dev["free_floor_gib"] = 15
        got = {}
        for gb in (32.0, 200.0):
            self.new_phone(build=False, models=False, gb=gb)
            got[gb] = [name for name in self.evening()[0] if name != self.BUILD]
        self.assertEqual(got[32.0], got[200.0])
        self.assertEqual(dj.builds_that_go(self.nb.schedule, self.nb.dev, self.a), {f"litert-lm/{NEW}"})

    def test_one_that_follows_another_waits_for_a_list_that_can_run(self):
        """x had no session for weeks, and the release before had its first numbers of a two weeks ago and of b last week: x has this night. Where x
        could not run, for want of room or of its file, the release has it, and the night reads what the evening found."""
        for f in (self.a, self.b):
            with open(f) as fh:
                rows = fh.read()
            with open(f, "w") as fh:
                fh.write(f"# beside twins (2099-01-04): each line with beside={NEW} runs the {NEW} release in the same set of runs as the pinned line\n{rows}")
        camps = {"cx": (D(2098, 12, 10, 3), self.x, {}), "ca": (D(2098, 12, 20, 3), self.a, {"releases": ["v9.9.8"]}),
                 "cb": (D(2098, 12, 29, 3), self.b, {"releases": ["v9.9.8"]})}
        past = {"device_sessions": lambda *a: {"nb": sorted(((t.astimezone(), c) for c, (t, *_) in camps.items()), reverse=True)},
                "load_session_cells": lambda: {c: f for c, (_, f, _) in camps.items()}, "load_session_gate": lambda: {c: g for c, (*_, g) in camps.items()},
                "device_key_of": lambda dev: "nb"}
        hub, words = dict(self.nb.hub), "the new release's first night is tomorrow: x had waited 26 days"
        for way, first, due in (("it can", self.x, []), ("no room", self.a, [NEW]), ("no file", self.a, [NEW])):
            with self.subTest(way):
                self.nb.hub = dict(hub)
                if way == "no room":
                    self.nb.hub["m/x1", "x1.litertlm"] = self.nb.blob("big", 300)
                elif way == "no file":
                    del self.nb.hub["m/x1", "x1.litertlm"]
                self.new_phone(models=False)
                _, sent, _ = self.nb.evening(self.NOW, android_side_builds_missing=REAL_MISSING, **past)
                self.assertEqual(sent[0][0], self.X[0] if way == "it can" else self.A[0])
                log = self.nb.said.getvalue()
                self.assertEqual((words in log, "no newer release waits for x: not to be run tonight" in log), (way == "it can", way != "it can"))
                with self.nb.on(MONDAY, **past):
                    self.assertEqual(dj.night_list("nb").get("cannot"), None if way == "it can" else [self.x])
                    turn = dj.release_turn(self.nb.schedule, "nb", self.nb.dev, MONDAY.astimezone())
                    left = dj.sitting_left(self.nb.schedule, "nb", self.nb.dev, argparse.Namespace(cells=None))
                self.assertEqual((left["first"][0], list(turn.due), dj.moved_words(self.nb.dev, left)), (first, due, words if way == "it can" else ""))

    def with_cache(self):
        phone = self.new_phone(gb=8.6, models=False)
        self.nb.stage(self.a, self.x)
        cache = f"{self.B[0]}_1_2.xnnpack_cache"
        phone.files[f"{rc.ENGINES_DIR}/{NEW}/models/{cache}"] = (1024, 1, "0")
        return phone, cache

    def test_only_a_release_cache_goes_first(self):
        """A gap has no claim on the cache. A weekly list can ask once, unless a weekly row uses the same cache."""
        _, cache = self.with_cache()

        def asks(kind, roomed=()):
            runs = [(dj.Part(self.a, 8.0, "a", kind), 0.0)]
            send = dj.evening_next(self.nb.schedule, "nb", self.nb.dev, runs, (set(), [self.a, self.x]), dj.NightBuilds(False, MONDAY),
                                   dj.PhoneNow(self.nb.dev), MONDAY, MONDAY, roomed=roomed)[0]
            return send.drops if send else []

        with self.nb.on(self.NOW):
            self.assertEqual(asks(dj.GAP), [])
            self.assertEqual(asks(dj.HALF), [f"{cache}@{NEW}"])
            self.assertEqual(asks(dj.HALF, {("a", (f"{cache}@{NEW}",))}), self.X)
            with open(self.b, "a") as fh:
                fh.write(self.row("b1").strip() + f" engine-build={NEW}\n")
            self.assertEqual(asks(dj.HALF), self.X)

    def test_a_cache_alone_cannot_make_room_for_the_list(self):
        """The copies of a are all there. After the cache of b has gone, x must still go for a."""
        phone, cache = self.with_cache()
        self.nb.evening(self.NOW, plan=[dj.Part(self.a, 8.0, "a", dj.HALF)])
        self.assertEqual(phone.removed, [f"{cache}@{NEW}", *self.X])

    def test_a_folder_has_to_be_known_and_readable(self):
        """No hash before the hold. A failed check stands for the evening, and a dry run can only count a folder once."""
        with self.nb.on(self.NOW):
            builds = dj.NightBuilds(False, MONDAY)

            def space(mine=False):
                return builds.release_space(self.nb.schedule, self.nb.dev, [], dj.PhoneNow(self.nb.dev, mine=mine), 1e-6)

            name = f"litert-lm/{NEW}"
            with mock.patch.dict(self.pins["litert-lm"], clear=True), mock.patch.object(dj, "sh", return_value=(0, "")) as shell:
                self.assertIsNone(space())
                shell.assert_not_called()
            with mock.patch.object(dj, "sh", return_value=(0, "1 file")):
                self.assertIsNone(space())
            with mock.patch.object(dj, "sh", return_value=(1, "1 file\n" * len(self.files))):
                self.assertIsNone(space())
            read = self.nb.phone.sh

            def failed(cmd, **kwargs):
                code, text = read(cmd, **kwargs)
                return (1 if "sha256sum" in cmd[-1] else code), text
            with mock.patch.object(dj, "sh", failed):
                self.assertIsNone(space(True))
            builds.kept.clear()
            self.put(os.path.join(self.nb.phone.dir, "engines", NEW), **{"libdawn.so": b"changed"})
            self.assertTrue(space())
            self.assertIsNone(space(True))
            self.assertIsNone(space())
            builds.kept.clear()
            builds.out[name] = "gone"
            self.assertIsNone(space())

    def test_only_a_release_makes_room_for_the_list(self):
        """One KiB short for a. A weight cache goes before the build, and the build before a loses its night."""
        cache = f"{rc.ENGINES_DIR}/{NEW}/models/{self.B[0]}_1_2.xnnpack_cache"
        for what in ("cache", "folder", "dry", "changed", "too little", "pin", "gap", "repeat", "spread", "shared"):
            with self.subTest(what):
                phone = self.new_phone(models=False)
                if what == "cache":
                    phone.files[cache] = (1024, 1, "0")
                if what == "changed":
                    self.put(os.path.join(phone.dir, "engines", NEW), **{"libdawn.so": b"changed"})
                with open(self.x, "w") as fh:
                    fh.write(self.row("x1").strip() + (f" engine-build={NEW}" if what == "shared" else "") + "\n")
                    if what == "spread":
                        fh.write("# only for the spread: one version twice\n" + self.row("x1", beside=NEW))
                plan = [dj.Part(self.a, 8.0, "a", dj.GAP if what == "gap" else dj.HALF)]
                if what == "repeat":
                    plan.append(dj.Part(self.b, 0.0, "b", dj.REPEAT))

                def free(serial):
                    return (7.0 if what == "too little" else 7.999999) + 1e-6 * (not phone.has(NEW) or what == "cache" and cache not in phone.files)

                with mock.patch.object(dj, "android_free_gb", free), mock.patch.dict(self.pins["android_pins"], {"litert-lm": NEW} if what == "pin" else {}):
                    _, sent, _ = self.nb.evening(self.NOW, plan=plan, dry=what == "dry", android_side_builds_missing=REAL_MISSING)
                self.assertEqual([name for name, _ in sent if name in self.A], self.A if what in ("cache", "folder") else [])
                self.assertEqual(bool(phone.has(NEW)), what != "folder")
                if what == "dry":
                    self.assertIn("would send m_a1_a1.litertlm", self.nb.said.getvalue())

    def test_it_gives_up_its_room_for_a_list_after_it(self):
        """a and b have room for the newer release's files and caches, and x behind them has none beside those: x gets its own."""
        self.put(os.path.join(self.bins, NEW))
        self.nb.dev["free_floor_gib"] = 15
        phone = self.new_phone(build=False, models=False, gb=38.0)
        with mock.patch.object(dj, "builds_that_go", lambda *a: set()):     # caches that leave with their run are in no list's way
            sent, said, log = self.evening()
        self.assertEqual(sent, [*self.A, self.BUILD, *self.B, *self.X])
        self.assertEqual(phone.has(NEW), self.files)
        self.words(said, "no room for x beside it and its weight caches in b; ")
        self.assertIn("expected tonight from 02:00: a, b, x;", log)

    def test_a_first_night_and_a_repeat_keep_their_lines_and_take_none(self):
        """x behind a has no room beside the newer release's files and caches. A list of the week gives them up for x. The list of a first
        night is nothing without them: it keeps them, and x waits. A repeat or a first night without room takes them from no list."""
        self.put(os.path.join(self.bins, NEW))
        self.nb.dev["free_floor_gib"] = 15
        real = dj.part_takes

        def takes(schedule, dev, p, *a, **k):
            first, adds, figures = real(schedule, dev, p, *a, **k)
            return first, adds + (4.0 if p.cells == self.x else 0.0), figures
        for first, last, gives in ((dj.HALF, dj.HALF, True), (dj.FIRST, dj.HALF, False), (dj.HALF, dj.REPEAT, False), (dj.HALF, dj.FIRST, False)):
            with self.subTest(first=first, last=last):
                self.new_phone(build=False, models=False, gb=38.0)
                with mock.patch.multiple(dj, builds_that_go=lambda *a: set(), part_takes=takes):     # caches that leave with their run are in no way
                    sent, _, log = self.evening(plan=[dj.Part(self.a, 0.0, "a", first), dj.Part(self.x, 0.0, "x", last)])
                self.assertEqual(sent, [*self.A, self.BUILD, *(self.X if gives else [])])
                self.assertEqual("x: not sent ahead: free " in log, not gives, log)

    def test_it_keeps_its_lines_when_the_list_after_it_has_no_room_without_them_either(self):
        self.put(os.path.join(self.bins, NEW))
        self.nb.dev["free_floor_gib"] = 15
        self.new_phone(build=False, models=False, gb=38.0)
        real = dj.part_takes

        def takes(schedule, dev, p, *a, **k):
            first, adds, figures = real(schedule, dev, p, *a, **k)
            return first, adds + (40.0 if p.cells == self.x else 0.0), figures
        self.nb.ledger.clear()
        with mock.patch.object(dj, "part_takes", takes):
            self.nb.evening(self.NOW, android_side_builds_missing=REAL_MISSING)
        said = [r["reason"] for r in self.nb.ledger]
        self.assertEqual([r.split(":")[1].strip() for r in said], ["no room on the phone for x"], said)     # and nothing of the newer release

    def test_the_line_that_gives_it_no_turn(self):
        self.put(os.path.join(self.bins, NEW))
        self.new_phone(build=False)

        def none(*a):
            raise dj.NoRoom("no turn in the phone's line")
        _, said, _ = self.evening(line_join=none)
        self.assertEqual(self.code, dj.EXIT_BUSY)
        self.words(said, "not sent (no turn in the phone's line)")

    def test_a_sick_one_is_not_sent_and_not_told_again(self):
        self.does = {f"{m}'": ["crash"] for m in ("a1", "a2", "b1")}
        self.night(day=-3)
        self.night(day=-2)
        self.put(os.path.join(self.bins, NEW))
        self.new_phone(build=False, models=False)
        self.assertEqual(self.evening()[:2], ([*self.A, *self.B, *self.X], []))


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(warnings="ignore"))

#!/usr/bin/env python3
"""A newer release beside the pinned one that hangs, crashes or is missing costs minutes, and the pinned rows run as if it
were not there (scripts/beside_guard.py). No phone: run_campaign.main runs on a made-up run_cell.py that writes records.

  python3 android/bench/test_beside_guard.py
"""
import contextlib
import datetime
import functools
import io
import json
import os
import re
import subprocess
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts")]
import beside_guard as bg  # noqa: E402
import run_campaign as rc  # noqa: E402
import run_cell  # noqa: E402
import run_flags  # noqa: E402

NEW, GPU, NEWER = "v9.9.9", "v9.9.9-pregpu", "v9.9.10"
NIGHT = "2026-12-28 02:00:11"


def row(model, beside=None, backend="cpu", task="short-chat", **opts):
    named = {"backend": backend, "file": f"{model}.litertlm", **opts}
    if backend == "gpu":
        named["engine-build"] = "v9.0.0-pregpu"
    if beside:
        named.update({"engine-build": beside, "beside": NEW})
    return f"android litert-lm org/{model} {task} " + " ".join(f"{k}={v}" for k, v in named.items())


def pairs(models, **more):
    """The rows of a list with a newer release: each pinned row, its twin right after it."""
    return [ln for m in models for ln in (row(m, **more), row(m, beside=NEW, **more))]


class Phone:
    """Stands in for run_cell.py: what each launch does, by model and release, in order; the last one goes on for good.
    "ok", "ok:<seconds of each reply>", "ok:<seconds>=<launch>+<launch>" (a llama-bench run), "ok:<seconds>@<tokens a second>",
    "ok:<seconds>@<of the first reply>/<of the second>", "built:<seconds>" (a launch more, which built the caches),
    "crash", "crash:<seconds>", "silent" (no
    record), "garbled" (a bad reply), "files" (the build is not its pins entry's), "hang" (to its limit), "hang:<seconds>"
    (its script gave up by itself), "stays" (its engine cannot be ended), "hot"."""

    def __init__(self, does):
        self.does, self.calls, self.n = {k: list(v) for k, v in does.items()}, [], 0
        self.hung, self.clock = 0.0, time.time      # the seconds the hangs took: the runner's clock has them (time)
        self.before = []        # of each launch: its place in the round, the rest its record names, what the runner waited for
        self.waits = []

    def __call__(self, cmd):
        said = {cmd[i][2:]: cmd[i + 1] for i in range(2, len(cmd) - 1) if cmd[i].startswith("--")}
        model, beside = said["model-id"].split("/")[1], said.get("beside")
        name = model + ('"' if beside == NEWER else "'" if beside else "") + ("g" if said["backend"] == "gpu" else "")
        self.calls.append((name, int(said["timeout"]) if "timeout" in said else None))
        self.before.append([name, *(json.loads(os.environ.get(v, "null")) for v in ("BENCH_ROUND_PLACE", "BENCH_REST_BEFORE")),
                            self.waits])
        self.waits = []
        codes = []
        for i in range(int(said["runs"])):
            todo = self.does.get(name) or ["ok"]
            what, _, seconds = (todo.pop(0) if len(todo) > 1 else todo[0]).partition(":")
            if what in ("hang", "stays"):
                two = run_cell.counts_second_pass(said["runtime"], said["task"])
                rest = run_cell.second_pass_rest(said["runtime"], said["backend"], said.get("engine-build")) if two else 0
                self.hung += float(seconds or run_cell.longest_launch(int(said["timeout"]), two, rest))
                return bg.CUT if what == "hang" else bg.ENGINE_STAYS
            if what == "files":
                return bg.PIN_MISMATCH
            if what == "silent":
                codes.append(1)
                continue
            self.n += 1
            seconds, _, reply = seconds.partition("@")
            seconds, _, launches = seconds.partition("=")
            stamp = (datetime.datetime(2026, 12, 28, 2) + datetime.timedelta(minutes=self.n)).strftime("%Y-%m-%dT%H-%M-%S.%f")
            stem = run_cell.capture_stem(said["runtime"], said["backend"], said["model-id"], said["task"], said["file"],
                                         beside=beside)
            two = run_cell.counts_second_pass(said["runtime"], said["task"])
            rest = run_cell.second_pass_rest(said["runtime"], said["backend"], said.get("engine-build")) if two else 0
            took = 2 * float(seconds or 40) + rest if two else float(seconds or 40)
            for more in (0, 1) if what == "built" else (0,):
                for n in (1, 2) if two else (1,):
                    # a crash comes after the text was finished: the record has its speed
                    record = {"runtime": f"litert-lm-{said['backend']}", "task": said["task"], "timestamp": stamp,
                              "conditions": {"exitCode": 139 if what == "crash" else 0, "elapsedSeconds": took - more,
                                             "protocolFlags": ["text-repetition-loop"] if what == "garbled" else [],
                                             **({"countedPass": 2, "iterationIndex": n, "restBeforeSecondPassSeconds": rest} if two else {})},
                              "metrics": {"decodeTokensPerSecond": float(reply.split("/")[(n - 1) if "/" in reply else 0] or 20),
                                          "coldRun": n == 1, "initialThermalState": "light" if what == "hot" else "nominal"}}
                    if launches:
                        record["conditions"]["launches"] = [{"elapsedSeconds": float(s)} for s in launches.split("+")]
                    name = f"{stem}_{stamp}_run{i + more + 1}{f'_iter{n}' if two else ''}.json"
                    with open(os.path.join(said["out"], name), "w") as fh:
                        json.dump(record, fh)
            codes.append(0 if what in ("ok", "hot", "built") else 1)
        return max(codes)

    def time(self):
        return self.clock() + self.hung

    def order(self):
        return " ".join(name for name, _ in self.calls)

    def waits_append(self, seconds):
        self.waits.append(seconds)

    def nominal(self, _out_dir):
        self.waits.append("cool")
        return "nominal"


class Runner(unittest.TestCase):
    def run_list(self, rows, does=(), before=None, code=0, used=None):
        """One run of the list -> the phone, with the run's notes in .notes {file name: lines} and its log in .log."""
        phone = Phone(dict(does))
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as log:
            cells = os.path.join(tmp, "list.cells")
            with open(cells, "w") as fh:
                fh.write("\n".join(rows) + "\n")
            env = {"BENCH_RAW_ROOT": tmp, "CAMPAIGN": "night", "BENCH_TEST_LOCK_DIR": tmp, "BENCH_LOCK_DIR": tmp}
            env.update({**({bg.ENV: before} if before else {}), **({bg.USED_ENV: json.dumps(used)} if used else {})})
            with mock.patch.dict(os.environ, env), mock.patch.multiple(
                    rc, SERIAL="FAKESELF", COOLDOWN=0, GATE_COOLDOWN=0, GUARD=None, LAUNCH_WALL={},
                    wait_nominal=phone.nominal), mock.patch.object(rc.time, "sleep", phone.waits_append), mock.patch.object(
                    rc.time, "time", phone.time), mock.patch.object(rc.subprocess, "call", phone), mock.patch.object(sys, "argv", ["run_campaign.py", cells]):
                os.environ.pop("ROUNDS", None)
                try:
                    phone.code = rc.main()
                except SystemExit as e:
                    phone.code = e.code
            folder = os.path.join(tmp, "night", "app-path-android")
            phone.notes = {}
            names = os.listdir(folder) if os.path.isdir(folder) else []     # a list that does not start makes none
            for path in [os.path.join(folder, n) for n in names] + [os.path.join(tmp, "night", "DEVICE_LOST.txt")]:
                if path.endswith(".txt") and os.path.exists(path):
                    with open(path) as fh:
                        phone.notes[os.path.relpath(path, folder)] = fh.read().splitlines()
            phone.set_aside = sum(name.endswith(".attempt1") for name in names)
            phone.log = log.getvalue()
        self.assertEqual(phone.code, code, phone.log)
        return phone

    def lines(self, phone):
        return [ln for ln in phone.notes.get("SKIPPED.txt", []) if ln.startswith("CELL_LEFT_OUT")]

    # every second round runs backwards (run_campaign.round_order): there the new release goes first
    ROUND, TURNED = "A A' B B' C C' D D'", "D' D C' C B' B A' A"
    WHOLE = f"{ROUND} {TURNED} {ROUND}"

    def test_a_healthy_release_changes_nothing(self):
        phone = self.run_list(pairs("ABCD"))
        self.assertEqual(phone.order(), self.WHOLE)
        self.assertEqual(sorted(phone.notes), ["BESIDE.txt", "session_provenance.txt"])
        self.assertTrue(all((limit is None) == ("'" not in name) for name, limit in phone.calls), phone.calls)

    def test_the_first_row_loses_its_file_before_the_round(self):
        tag = "v9.1.0"
        label = "litert-lm/cpu org/A short-chat"
        plan = dict.fromkeys((label, label + " beside=" + tag, label.replace("org/A", "org/B")), 10)

        def lost(cell, folder):
            if cell["model_id"] == "org/B" and rc.GUARD is not None:
                cell["left_out"] = "missing"
        with mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([time.time() + 50, plan])}), mock.patch.object(rc, "no_file", lost):
            phone = self.run_list([row("B"), row("A"), row("A", tag).replace(NEW, tag)])
        self.assertEqual(phone.order(), "A A A")
        self.assertIn("cause=no-time-this-week launches=0", self.lines(phone)[0])

    def test_no_time_for_the_first_three_rounds_of_two_releases(self):
        rows = [row("A", runs=4)] + [row("A", tag, runs=4).replace(NEW, tag) for tag in ("v9.1.0", "v99.0.0")]
        label = "litert-lm/cpu org/A short-chat"
        plan = dict.fromkeys((label, label + " beside=v9.1.0", label + " beside=v99.0.0"), 10)
        # Four pinned launches and six beside. Three of the latter from each release are enough.
        for seconds, calls in ((99, 4), (110, 12)):
            with mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([time.time() + seconds, plan])}):
                phone = self.run_list(rows)
            self.assertEqual(len(phone.calls), calls, phone.log)
            if calls == 4:
                self.assertEqual(phone.order(), "A A A A")
                self.assertEqual([bg.read_line(ln)["cause"] for ln in self.lines(phone)], [bg.NO_WEEK] * 2)
                self.assertEqual(phone.log.count("no time this week"), 1)

    def test_a_partial_pair_keeps_its_records_and_all_pinned_launches(self):
        label, tag = "litert-lm/cpu org/A short-chat", "v9.1.0"
        plan = {label: 10, label + " beside=" + tag: 10}
        call = Phone.__call__

        def launch(phone, cmd):
            phone.hung += 20 if "--beside" in cmd else 10
            return call(phone, cmd)
        with mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([time.time() + 65, plan])}), mock.patch.object(Phone, "__call__", launch):
            phone = self.run_list([row("A"), row("A", tag).replace(NEW, tag)])
        self.assertEqual(phone.order(), "A A' A A")
        self.assertIn("cause=no-time-this-week launches=1", self.lines(phone)[0])
        self.assertTrue(any(bg.TIME.match(ln) for ln in phone.notes["BESIDE.txt"]))
        self.assertFalse(any(bg.WHOLE.match(ln) for ln in phone.notes["BESIDE.txt"]))

    def test_the_rest_and_the_pace_of_rows_that_have_not_run(self):
        rows = [dict(runtime="litert-lm", model_id=k, task="short-chat", opts={"cooldown": 60}) for k in "ABCDE"]
        rows[0]["opts"]["beside"] = "v9.1.0"
        tag = lambda r: r["model_id"]  # noqa: E731
        # A has yet to run. The others took 1, 2, 4 and 9 times their estimates. B takes its own 10 s.
        took = {id(r): n for r, n in zip(rows[1:], (10, 20, 40, 90))}
        plan = dict.fromkeys("ABCDE", 70)
        plan["A"] = 80
        for end in (199, 200):
            guard = bg.Guard(rows, lambda ln: None, tag, tag)
            guard.plan(json.dumps([end, plan]), rows, tag, rc.own_rest)
            guard.check(0, [(1, 2, 3, rows[0]), (1, 3, 3, rows[1])], 70, rc.own_rest, took, False)
            self.assertEqual(guard.out(rows[0]), end < 200)
            if end == 200:
                self.assertTrue(guard.late(71))
                self.assertFalse(guard.late(72))

    def test_the_wait_before_a_launch_can_spend_what_was_left(self):
        tag = "v9.1.0"
        label = "litert-lm/cpu org/A short-chat"
        plan = dict.fromkeys((label, label + " beside=" + tag), 10)

        def wait(phone, folder):
            if phone.order() == "A":
                phone.hung += 100
            return "nominal"
        with mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([time.time() + 70, plan])}), mock.patch.object(Phone, "nominal", wait):
            phone = self.run_list([row("A"), row("A", tag).replace(NEW, tag)])
        self.assertEqual(phone.order(), "A A A")
        self.assertIn("cause=no-time-this-week launches=0", self.lines(phone)[0])

    def test_a_long_pinned_launch_changes_the_next_decision_in_the_round(self):
        tag = "v9.1.0"
        label = "litert-lm/cpu org/A short-chat"
        plan = dict.fromkeys((label, label + " beside=" + tag), 10)
        call = Phone.__call__

        def launch(phone, cmd):
            phone.hung += 20
            return call(phone, cmd)
        with mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([time.time() + 65, plan])}), mock.patch.object(Phone, "__call__", launch):
            phone = self.run_list([row("A"), row("A", tag).replace(NEW, tag)])
        self.assertEqual(phone.order(), "A A A")
        self.assertIn("cause=no-time-this-week launches=0", self.lines(phone)[0])

    def test_missing_or_unreadable_end_leaves_the_rounds_alone(self):
        for word in ("", "broken", "[0, {}]", "[0, null]"):
            with mock.patch.dict(os.environ, {bg.END_ENV: word}):
                self.assertEqual(self.run_list(pairs("A")).order(), "A A' A' A A A'")

    def test_bad_launch_lengths_warn_once_and_leave_the_rounds_alone(self):
        label, tag = "litert-lm/cpu org/A short-chat", "v9.1.0"
        rows = [row("A"), row("A", tag).replace(NEW, tag)]
        for lengths in ({}, {"another row": 10}, *({label: n} for n in (0, -1, "10", True, float("inf"), 10**400))):
            with self.subTest(lengths=lengths), mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([1, {label + " beside=" + tag: 10, **lengths}])}):
                phone = self.run_list(rows)
                self.assertEqual(phone.order(), "A A' A' A A A'")
                self.assertEqual(phone.log.count("cannot read " + bg.END_ENV), 1)

    def test_a_clock_set_back_during_a_failed_launch_gives_no_extra_time(self):
        label, tag = "litert-lm/cpu org/A short-chat", "v9.1.0"
        plan = {label: 10, label + " beside=" + tag: 10}
        call, elapsed = Phone.__call__, 0

        def launch(phone, cmd):
            nonlocal elapsed
            elapsed += 20
            phone.hung = elapsed - 3600
            return call(phone, cmd)
        with mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([time.time() + 65, plan])}), mock.patch.object(
                Phone, "__call__", launch), mock.patch.object(time, "monotonic", lambda: elapsed):
            phone = self.run_list([row("A"), row("A", tag).replace(NEW, tag)], {"A": ["crash", "ok"]})
        self.assertEqual(phone.order(), "A A A")
        self.assertIn("cause=no-time-this-week launches=0", self.lines(phone)[0])

    def test_a_retry_cannot_use_the_next_lists_time_after_a_pair_was_dropped(self):
        label, tag = "litert-lm/cpu org/A short-chat", "v9.1.0"
        plan = {label: 10, label + " beside=" + tag: 10}
        with mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([time.time() + 50, plan])}), mock.patch.object(rc, "rerun_block_s", return_value=60):
            phone = self.run_list([row("A"), row("A", tag).replace(NEW, tag)], {"A": ["hot"]})
        self.assertEqual(phone.order(), "A A A")
        self.assertIn("GATE_DEFERRED.txt", phone.notes)

    def test_twenty_minutes_waiting_for_a_cool_phone_when_only_the_anchor_is_pinned(self):
        label, tag = "litert-lm/cpu org/A short-chat", "v9.1.0"

        def wait(phone, folder):
            if phone.calls:
                phone.hung += 1200
            return "nominal"
        with mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([time.time() + 1100, {label + " beside=" + tag: 10}])}), mock.patch.object(Phone, "nominal", wait):
            phone = self.run_list([row("B", anchor=1), row("A", tag).replace(NEW, tag)])
        self.assertEqual(phone.order(), "B")
        self.assertIn("cause=no-time-this-week launches=0", self.lines(phone)[0])

    def test_each_row_keeps_its_own_number_of_launches(self):
        label, tag = "litert-lm/cpu org/A short-chat", "v9.1.0"
        plan = {label: 10, label + " beside=" + tag: 10}
        for pinned, newer in ((2, 4), (4, 2)):
            with mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([time.time() + 70, plan])}):
                phone = self.run_list([row("A", runs=pinned), row("A", tag, runs=newer).replace(NEW, tag)])
            self.assertNotIn("cannot read " + bg.END_ENV, phone.log)
            self.assertEqual(sorted(phone.order().split()), ["A"] * pinned + ["A'"] * newer)

    def test_a_retry_checks_the_clock_again_after_waiting(self):
        tag = "v9.1.0"
        label = "litert-lm/cpu org/A short-chat"
        plan = {label: 10, label + " beside=" + tag: 10}

        def wait(phone, folder):
            if len(phone.calls) == 3:
                phone.hung += 1200
            return "nominal"
        with mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([time.time() + 50, plan])}), mock.patch.object(Phone, "nominal", wait):
            phone = self.run_list([row("A"), row("A", tag).replace(NEW, tag)], {"A": ["hot"]})
        self.assertEqual(phone.order(), "A A A")
        self.assertIn("GATE_DEFERRED.txt", phone.notes)

    def test_no_warning_without_a_plan(self):
        self.assertNotIn(bg.END_ENV, self.run_list([row("A")]).log)

    def test_the_first_hang_leaves_the_build_out(self):
        phone = self.run_list(pairs("ABCD"), {"B'": ["hang"]})
        self.assertEqual(phone.order(), "A A' B B' C D " + "D C B A " + "A B C D")
        self.assertEqual(self.lines(phone), [
            f"CELL_LEFT_OUT litert-lm-cpu org/{m} short-chat beside={NEW} cause=hung limit=1320 launches={n} build={NEW}"
            for m, n in zip("ABCD", (1, 1, 0, 0))])         # ten minutes a reply, and the rest between the two
        self.assertEqual(phone.notes["FAILURES.txt"], [f"litert-lm-cpu org/B short-chat beside={NEW} context-tokens=default file=B.litertlm rc=124"])

    def test_the_other_build_of_the_release_goes_on(self):
        phone = self.run_list([*pairs("AB"), row("A", backend="gpu"), row("A", beside=GPU, backend="gpu")], {"A'": ["hang"]})
        self.assertEqual(phone.order(), "A A' B Ag A'g " + "A'g Ag B A " + "A B Ag A'g")

    def test_two_releases_beside_one_row_are_judged_apart(self):
        """Each by what it did itself, whichever of the two is in between; the pinned rows have all their launches."""
        rows = [ln for m in "ABC" for ln in (row(m), row(m, beside=NEW), row(m, beside=NEW).replace(NEW, NEWER))]
        pinned = lambda phone: " ".join(n for n in phone.order().split() if n[-1] not in "'\"")  # noqa: E731
        out = lambda phone: sorted({ln.split(" beside=")[1].split(" launches=")[0] for ln in self.lines(phone)})  # noqa: E731
        # one answers nonsense, which leaves nothing out, the other one crashes
        phone = self.run_list(rows, {**{f"{m}'": ["garbled"] for m in "ABC"}, **{f'{m}"': ["crash"] for m in "ABC"}})
        self.assertEqual(phone.order(), "A A' A\" B B' B\" C C' C\" " + "C' C B' B A' A " + "A A' B B' C C'")
        self.assertEqual((pinned(phone), out(phone)), ("A B C C B A A B C", [f"{NEWER} cause=crashed exit=139"]))
        # one takes twice as long, which is no more than minutes here, the other one hangs
        phone = self.run_list(rows, {**{m: ["ok:15"] for m in "ABC"}, **{f"{m}'": ["ok:30"] for m in "ABC"}, 'B"': ["hang"]})
        self.assertEqual(phone.order(), "A A' A\" B B' B\" C C' " + "C' C B' B A' A " + "A A' B B' C C'")
        self.assertEqual((pinned(phone), out(phone)), ("A B C C B A A B C", [f"{NEWER} cause=hung limit=1320"]))
        self.assertIn(f"BESIDE_WHOLE build=litert-lm/{NEW} beside={NEW} rows=3", phone.notes["BESIDE.txt"])
        # four times as long: with the 20 minutes of the one that hung, the two have used up the night's half hour
        phone = self.run_list(rows, {**{m: ["ok:15"] for m in "ABC"}, **{f"{m}'": ["ok:62"] for m in "ABC"}, 'B"': ["hang"]})
        self.assertEqual((pinned(phone), out(phone)), ("A B C C B A A B C", [f"{NEWER} cause=hung limit=1320", f"{NEW} cause=slow over=658"]))

    def test_a_hang_ends_in_time_for_all_the_pinned_launches(self):
        """A newer launch that hangs ends within the time left for it."""
        tag = "v9.1.0"
        label = "litert-lm/cpu org/A short-chat"
        plan = {label: 140, f"{label} beside={tag}": 140}
        with mock.patch.object(time, "time", return_value=1000), \
                mock.patch.dict(os.environ, {bg.END_ENV: json.dumps([1900, plan])}):
            phone = self.run_list([row("A"), row("A", tag).replace(NEW, tag)], {"A'": ["hang"]})
        self.assertGreater(phone.hung, 0)
        self.assertLessEqual(phone.hung, 900)
        self.assertEqual(phone.order().split().count("A"), 3)

    def test_a_hang_costs_what_it_took(self):
        """A launch of a long prompt has 42 minutes, but its script gives up sooner: the other release has the rest of the half hour."""
        rows = [f"android llama.cpp org/{m} long-context-1024-gen256 backend=cpu file={m}.gguf{more}"
                for m in "AB" for more in ("", " engine-build=b9 beside=b9", f" engine-build={NEWER} beside={NEWER}")]
        for hang, out in (("hang:1700", ["b9 cause=hung"]), ("hang", ["b9 cause=hung", f"{NEWER} cause=budget-spent"])):
            phone = self.run_list(rows, {**{name: ["ok:100"] for name in ("A", 'A"', "B", 'B"')}, "A'": [hang]})
            self.assertEqual(sorted({" ".join(ln.split(" beside=")[1].split()[:2]) for ln in self.lines(phone)}), out, hang)
            self.assertEqual("".join(n for n in phone.order().split() if n in "AB"), "ABBAAB", hang)

    def test_an_engine_that_cannot_be_ended_ends_the_run(self):
        phone = self.run_list(pairs("ABCD"), {"B'": ["stays"]}, code=2)
        self.assertEqual(phone.order(), "A A' B B'")
        # in the campaign's own folder: there the dashboard job reads that the phone cannot be used
        self.assertEqual([ln.split(" was cut ")[0] for ln in phone.notes[os.path.join("..", "DEVICE_LOST.txt")]],
                         [f"litert-lm/cpu org/B short-chat beside={NEW}"])

    def test_a_crash_that_takes_the_next_launch_along_is_the_last(self):
        # Taken for granted here: a launch that starts right after a crash of the new release dies of that crash, and only it.
        # First round: A' takes B along. A later round, which starts with the new release: C' takes C along.
        phone = self.run_list(pairs("ABCD"), {"A'": ["crash"], "B": ["crash", "ok"]})
        self.assertEqual(phone.order(), "A A' B C D " + "D C B A " + "A B C D")
        self.assertEqual(self.lines(phone), [
            f"CELL_LEFT_OUT litert-lm-cpu org/{m} short-chat beside={NEW} cause=crashed exit=139 next=139 launches={n} build={NEW}"
            for m, n in zip("ABCD", (1, 0, 0, 0))])
        phone = self.run_list(pairs("ABCD"), {"C'": ["ok", "silent"], "C": ["ok", "silent", "ok"]})
        self.assertEqual(phone.order(), f"{self.ROUND} " + "D' D C' C B A " + "A B C D")
        self.assertIn(" cause=crashed next=no-record launches=2 ", self.lines(phone)[2])

    def test_a_crash_next_to_a_pinned_row_that_fails_by_itself_is_not_that(self):
        # B crashes from the start: its later crashes, right after one of B' and right after one of A', say nothing about them
        phone = self.run_list(pairs("ABCD"), {"B": ["crash"], "B'": ["ok", "crash", "ok"], "A'": ["ok", "ok", "crash"]})
        self.assertEqual((phone.order(), self.lines(phone)), (self.WHOLE, []))
        # nor does a crash after one that others came between
        phone = self.run_list(pairs("ABCD"), {"A'": ["crash", "ok"], "D": ["crash", "ok"]})
        self.assertEqual((phone.order(), self.lines(phone)), (self.WHOLE, []))
        # nor one after a launch that never was one: the build's files were not the right ones
        phone = self.run_list(pairs("ABCD"), {"A'": ["files", "ok"], "B": ["crash", "ok"]})
        self.assertEqual((phone.order(), self.lines(phone)), (self.WHOLE, []))

    def test_a_slow_release_has_half_an_hour_more_than_the_pinned_rows(self):
        self.assertEqual(bg.SLOW_BUDGET_S, 1800)
        phone = self.run_list(pairs("ABCD"), {f"{m}'": ["ok:315"] for m in "ABCD"})     # 275 s more for each of the two replies
        self.assertEqual(phone.order(), f"{self.ROUND} " + "D C B A " + "A B C D")
        self.assertEqual(self.lines(phone), [
            f"CELL_LEFT_OUT litert-lm-cpu org/{m} short-chat beside={NEW} cause=slow over=2200 launches=1 build={NEW}" for m in "ABCD"])
        phone = self.run_list(pairs("ABCD", task="native-benchmark-1024x256"), {f"{m}'": ["ok:315"] for m in "ABCD"})  # one reply
        self.assertEqual(phone.order(), f"{self.ROUND} " + "D' D C' C B' B A " + "A B C D")
        # a phone that takes as long for the pinned rows is not the release's: neither from the start nor from round 2 on, which
        # begins with the new release
        for does in (["ok:590"], ["ok:40", "ok:590"]):
            phone = self.run_list(pairs("ABCD"), {m + t: does for m in "ABCD" for t in ("", "'")})
            self.assertEqual((phone.order(), self.lines(phone)), (self.WHOLE, []))

    def causes(self, phone):
        """{build: (the cause, its launches that replied)} of the builds a run left out."""
        made = {m[1]: len(bg.read_slower(m[5])) for m in filter(None, map(bg.TIME.match, phone.notes.get("BESIDE.txt", [])))}
        return {s["build"].split("/")[1]: (s["cause"], made.get(s["build"], 0)) for s in map(bg.read_line, self.lines(phone))}

    def test_the_night_has_one_budget_for_all_builds(self):
        rows = [*pairs("AB"), row("A", backend="gpu"), row("A", beside=GPU, backend="gpu")]
        # each of the CPU build's launches takes 550 s more, the GPU build is well: the fourth launch uses the time up for both
        phone = self.run_list(rows, {f"{m}'": ["ok:315"] for m in "AB"})
        self.assertEqual(phone.order(), "A A' B B' Ag A'g " + "A'g Ag B' B A' A " + "A B Ag")
        self.assertEqual(self.causes(phone), {NEW: ("slow", 4), GPU: ("budget-spent", 2)})
        # three builds share the time and none has half of it: each that is slow is named
        llama = [f"android llama.cpp org/L short-chat backend=cpu file=x.gguf{more}" for more in ("", " engine-build=b9 beside=b9")]
        used = {b: {"over": over, "slower": [[4, False]] * 2} for b, over in (
            (f"litert-lm/{NEW}", 598), (f"litert-lm/{GPU}", 832), ("llama.cpp/b9", 350))}
        phone = self.run_list([*pairs("A"), *llama, row("A", backend="gpu"), row("A", beside=GPU, backend="gpu")],
                              {m: ["ok:45"] for m in ("A'", "L'", "A'g")}, used=used)
        self.assertEqual(self.causes(phone), {NEW: ("slow", 1), "b9": ("slow", 1), GPU: ("slow", 1)})

    def test_a_release_that_is_a_little_slower_is_no_slow_one(self):
        def took(pinned, new, rows=pairs("ABCD"), **more):
            """A run where the pinned launches take `pinned` seconds and those beside them `new`, their rests apart."""
            return self.run_list(rows, {**{m: [f"ok:{pinned / 2}"] for m in "ABCD"}, "Ag": [f"ok:{pinned / 2}"],
                                        **{f"{m}'{g}": [f"ok:{new / 2}"] for m in "ABCD" for g in ("", "g")}, **more})
        # a quarter slower, with a good hour of launches: its time is over at the tenth, and nothing is held against it
        self.assertEqual(self.causes(took(800, 1000)), {NEW: ("budget-spent", 10)})
        self.assertEqual(self.causes(took(300, 590)), {NEW: ("budget-spent", 7)})
        self.assertEqual(self.causes(took(300, 600)), {NEW: ("slow", 7)}, "twice as slow is slow")       # 420 and 720 s with the rest between the replies
        # one row of four that is ten times as slow is no slow release
        self.assertEqual(self.causes(took(100, 100, **{"A'": ["ok:500"], "A": ["ok:145"]})), {NEW: ("budget-spent", 9)})
        # two builds, each 1.3 times as slow: both are cut and none is named
        two = [*pairs("AB"), row("A", backend="gpu"), row("A", beside=GPU, backend="gpu")]
        self.assertEqual(self.causes(took(1000, 1300, two)), {NEW: ("budget-spent", 5), GPU: ("budget-spent", 2)})
        # a llama-bench run is two launches with a rest between them, which is no work: 350 and 700 seconds are twice as long
        bench = self.long_texts(task="native-benchmark-1024x256")
        phone = self.run_list(bench, {**{m: ["ok:650=250+100"] for m in "ABCD"}, **{f"{m}'": ["ok:1000=500+200"] for m in "ABCD"}})
        self.assertEqual(self.causes(phone), {"b9": ("slow", 6)})
        # how slow the night's lists before were counts too
        used = {f"litert-lm/{NEW}": {"over": 1700, "slower": [[1.2, False]] * 9}}
        self.assertEqual(self.causes(self.run_list(pairs("AB"), {"A'": ["ok:110"]}, used=used)), {NEW: ("budget-spent", 1)})

    def test_what_the_lists_before_took_counts(self):
        used = {f"litert-lm/{NEW}": {"over": 1700, "slower": [[4, False]]}, "llama.cpp/b9": {"over": -500}}
        phone = self.run_list(pairs("ABCD"), {"B'": ["ok:110"]}, used=used)
        self.assertEqual((phone.order(), self.causes(phone)), ("A A' B B' C D " + "D C B A " + "A B C D", {NEW: ("slow", 2)}))
        # time another build took: this one is left out and nothing is held against it
        phone = self.run_list(pairs("ABCD"), {"B'": ["ok:110"]}, used={"llama.cpp/b9": {"over": 1700}})
        self.assertEqual(self.causes(phone), {NEW: ("budget-spent", 2)})
        # a build that was faster gives the others no time, and a text that does not read is no time at all
        for text in ({"llama.cpp/b9": {"over": -5000}}, {"llama.cpp/b9": 5}, [1], {"llama.cpp/b9": {"over": 1700, "slower": [5]}}):
            phone = self.run_list(pairs("ABCD"), {f"{m}'": ["ok:315"] for m in "ABCD"}, used=text)
            self.assertEqual(self.causes(phone), {NEW: ("slow", 4)}, text)

    def test_a_launch_without_a_record_counts_with_its_time(self):
        said, rows = [], rc.parse_cells(self.file(pairs("ABCD")))[1]
        guard = bg.Guard(rows, said.append, rc.arm_of, lambda c: rc.cell_id(rc.pinned_row(c), True))
        ok = [{"conditions": {"exitCode": 0, "elapsedSeconds": 40.0}, "metrics": {"decodeTokensPerSecond": 20.0}}]
        for n in range(4):      # every second launch dies without a record after 700 s
            pinned, new = rows[2 * n], rows[2 * n + 1]
            guard.launched(pinned, 0, ok)
            guard.launched(new, *((1, [], 1200, 700.0) if n % 2 == 0 else (0, ok, 1200, 100.0)))
        self.assertEqual((said, list(guard.times()), list(guard.times())), ([], [
            f"BESIDE_TIME build=litert-lm/{NEW} beside={NEW} run={guard.run} over=1320 slower=1.00,1.00"], []))
        guard.launched(rows[1], 1, [], 1200, 700.0)
        self.assertEqual({bg.read_line(ln)["cause"] for ln in said}, {"budget-spent"}, "over, and no launch with a reply was slow")

    def test_a_launch_without_a_record_is_timed_without_its_rests(self):
        now, took = [0.0], []

        def silent(*_, **__):
            now[0] += 700
            return 1
        rows = [row("A", beside=NEW), row("A", beside=GPU, backend="gpu"), row("A", beside=NEW, task="native-benchmark-1024x256"),
                "android llama.cpp org/A native-benchmark-1024x256 backend=cpu file=x.gguf engine-build=b9 beside=b9 cooldown=300"]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.multiple(rc, GUARD=mock.Mock(times=list), SERIAL="FAKESELF"), mock.patch.object(
                rc.subprocess, "call", silent), mock.patch.object(rc.time, "time", lambda: now[0]), contextlib.redirect_stdout(io.StringIO()):
            for cell in rc.parse_cells(self.file(rows))[1]:
                rc.run_cell_once(cell, tmp, 1)
                took.append(rc.GUARD.launched.call_args[0][4])
        # two replies on the CPU, two on the GPU, one, and the two launches of a llama-bench run
        self.assertEqual(took, [580, 700, 700, 400])

    def file(self, rows):
        folder = tempfile.mkdtemp(prefix="beside-guard-")
        self.addCleanup(shutil.rmtree, folder)
        path = os.path.join(folder, "list.cells")
        with open(path, "w") as fh:
            fh.write("\n".join(rows) + "\n")
        return path

    def test_a_long_text_may_take_llama_cpp_twenty_minutes(self):
        twins = [ln for task in ("short-chat", "long-context-1024-gen256", "native-benchmark-1024x256") for ln in (
            f"android llama.cpp org/{task[0].upper()} {task} backend=cpu file=x.gguf",
            f"android llama.cpp org/{task[0].upper()} {task} backend=cpu file=x.gguf engine-build=b9 beside=b9")]
        phone = self.run_list(twins, {"L'": ["ok:900", "ok"]})        # 1,920 s with its rest
        self.assertEqual({call for call in phone.calls if call[1]}, {("S'", 600), ("L'", 1200), ("N'", 1200)})
        self.assertEqual((phone.order(), self.lines(phone)), ("S S' L L' N N' " + "N' N L' L S' S " + "S S' L L' N N'", []))
        self.assertEqual({limit for name, limit in self.run_list(pairs("A", task="long-context-1024-gen256")).calls if limit}, {600})

    def long_texts(self, runtime="llama.cpp", task="long-context-1024-gen256"):
        """Four models with a long text, each with a newer release beside it."""
        llama = [f"android llama.cpp org/{m} {task} backend=cpu file=x.gguf{more}"
                 for m in "ABCD" for more in ("", " engine-build=b9 beside=b9")]
        return llama if runtime == "llama.cpp" else pairs("ABCD", task=task)

    def test_a_reply_that_fell_is_not_held_against_the_release(self):
        # B', C' and D' take 550 s more each time and A' is well: slow by the launches that did not fall, which here is one
        for runtime, reply, cause in (("llama.cpp", 0.5, "budget-spent"), ("llama.cpp", 9, "slow"), ("litert-lm", 0.5, "slow")):
            phone = self.run_list(self.long_texts(runtime), {**{f"{m}'": [f"ok:315@{reply}"] for m in "BCD"}})
            self.assertEqual(phone.order(), f"{self.ROUND} " + "D' D C B A " + "A B C D")
            self.assertEqual({bg.read_line(ln)["cause"] for ln in self.lines(phone)}, {cause}, (runtime, reply))
        # a short text falls as well
        for reply, cause in ((0.5, "budget-spent"), (9, "slow")):
            phone = self.run_list(self.long_texts(task="short-chat"), {f"{m}'": ["ok", f"ok:315@{reply}", "ok"] for m in "ABCD"})
            self.assertEqual(phone.order(), f"{self.ROUND} {self.TURNED} " + "A B C D")
            self.assertEqual({bg.read_line(ln)["cause"] for ln in self.lines(phone)}, {cause})
        # one of them alone takes no launch from the build
        phone = self.run_list(self.long_texts(), {"D'": ["ok", "ok:520@0.5", "ok"]})
        self.assertEqual((phone.order(), self.lines(phone)), (self.WHOLE, []))

    def test_either_of_the_two_replies_may_fall(self):
        # a first reply is measured by first ones, a second by second ones: 9 tok/s is a slow reply here, 0.3 a fallen one. B', C'
        # and D' take 550 s more each time: slow by them, or, when they fell, by A' alone, which is well
        for reply, cause in (("0.3/20", "budget-spent"), ("20/0.3", "budget-spent"), ("9/20", "slow"), ("20/9", "slow")):
            phone = self.run_list(self.long_texts(), {f"{m}'": [f"ok:315@{reply}"] for m in "BCD"})
            self.assertEqual({bg.read_line(ln)["cause"] for ln in self.lines(phone)}, {cause}, reply)
        # a first reply that is always a tenth of the second is no fall
        does = {**{m: ["ok:40@2/20"] for m in "ABCD"}, **{f"{m}'": ["ok:315@2/20"] for m in "BCD"}}
        self.assertEqual({bg.read_line(ln)["cause"] for ln in self.lines(self.run_list(self.long_texts(), does))}, {"slow"})

    def test_the_replies_are_those_of_the_launch_whose_seconds_count(self):
        # a call that also built the caches made two launches; the first one fell and took the time
        def record(took, n, reply):
            return {"conditions": {"exitCode": 0, "elapsedSeconds": took, "countedPass": 2, "iterationIndex": n},
                    "metrics": {"decodeTokensPerSecond": reply}}
        cell = rc.parse_cells(self.file(self.long_texts()))[1][1]
        guard = bg.Guard([cell], None, None, lambda c: "A")
        guard.launched(cell, 0, [record(900, 1, 0.3), record(900, 2, 0.4), record(200, 1, 20), record(200, 2, 21)])
        self.assertEqual([launch[1:] for launch in guard.timed], [(900, {1: 0.3, 2: 0.4})])

    def test_a_launch_with_a_library_of_another_build_is_no_measure(self):
        """Such a launch keeps its number and is compared with nothing: it makes no release slow, and its time is used all the same."""
        def times(new=(), old=(), flag="engine-part-of-another-build-b11469"):
            said, rows = [], rc.parse_cells(self.file(pairs("ABCD")))[1]
            guard = bg.Guard(rows, said.append, rc.arm_of, lambda c: rc.cell_id(rc.pinned_row(c), True))
            for n in range(4):
                for row, took, marked in ((rows[2 * n], 100.0, n in old), (rows[2 * n + 1], 700.0, n in new)):
                    guard.launched(row, 0, [{"conditions": {"exitCode": 0, "elapsedSeconds": took, "protocolFlags": [flag] if marked else []},
                                             "metrics": {"decodeTokensPerSecond": 20.0}}])
            return list(guard.times())[-1].split("over=")[1], {bg.read_line(ln)["cause"] for ln in said}
        self.assertEqual(times(), ("2400 slower=7.00,7.00,7.00,7.00", {"slow"}))
        self.assertEqual(times(new=(0, 1)), ("2400 slower=7.00,7.00", {"budget-spent"}))
        self.assertEqual(times(new=(0, 1, 2, 3), flag="engine-part-not-said"), ("2400 slower=", {"budget-spent"}))
        self.assertEqual(times(old=(0, 1, 2, 3)), ("2400 slower=", {"budget-spent"}), "the pinned launch beside it was the one")
        self.assertEqual(times(new=(0, 1, 2, 3), flag="engine-part-unread")[1], {"slow"}, "only a remark")

    def test_a_release_that_always_falls_is_slow(self):
        def slower(times, **more):
            """A run where every launch of the release takes that many times as long as the pinned row's 75 s a reply."""
            return self.run_list(self.long_texts(), {**{m: ["ok:75@20"] for m in "ABCD"},
                                                     **{f"{m}'": [f"ok:{75 * times}@{20 / times}"] for m in "ABCD"}, **more})
        self.assertEqual(self.causes(slower(4)), {"b9": ("slow", 5)})
        self.assertEqual(self.causes(slower(4, **{"B'": ["ok:75@20"]})), {"b9": ("budget-spent", 6)}, "one launch did not fall")
        # eight times as slow: two launches use the time up, and only with those of its other nights it is known
        first = slower(8)
        self.assertEqual(self.causes(first), {"b9": ("budget-spent", 2)})
        self.assertEqual([re.sub(" run=[0-9a-f]+", "", ln) for ln in first.notes["BESIDE.txt"]],
                         [f"BESIDE_TIME build=llama.cpp/b9 beside=b9 {said}" for said in ("over=1050 slower=8.00f", "over=2100 slower=8.00f,8.00f")])
        for reply, before, cause in ((2.5, [[8, True]], "slow"), (2.5, [[8, True], [1, False]], "budget-spent"), (2.5, [[1, False], [8, True]], "slow"),
                                     (20, [[8, False]], "slow"), (20, [[8, True]], "budget-spent"), (20, [[8, False], [1, True]], "slow")):
            does = {f"{m}{t}": [f"ok:{s}@{r}"] for m in "ABCD" for t, s, r in (("", 75, 20), ("'", 600, reply))}
            again = self.run_list(self.long_texts(), does, used={"llama.cpp/b9": {"before": before}})
            self.assertEqual(self.causes(again), {"b9": (cause, 2)}, (reply, before))

    def test_a_pinned_reply_that_fell_gives_the_release_no_time(self):
        # each launch of the release takes 250 s more than a well pinned one: over the budget at the eighth
        does = {m: ["ok", "ok:1029@0.5", "ok"] for m in "ABCD"}
        phone = self.run_list(self.long_texts(), {**does, **{f"{m}'": ["ok:165"] for m in "ABCD"}})
        # the pinned rows' own spread check then re-runs them, as in a list that never had the release
        self.assertEqual(phone.order(), f"{self.ROUND} {self.TURNED} " + "A B C D " + "A B C D")
        self.assertEqual({bg.read_line(ln)["cause"] for ln in self.lines(phone)}, {"slow"})

    def test_a_build_that_ran_whole_is_named(self):
        gpu = [row("A", backend="gpu"), row("A", beside=GPU, backend="gpu")]

        def named(does):
            return [ln for ln in self.run_list([*pairs("AB"), *gpu], does).notes["BESIDE.txt"] if ln.startswith("BESIDE_WHOLE")]
        both = [f"BESIDE_WHOLE build=litert-lm/{NEW} beside={NEW} rows=2", f"BESIDE_WHOLE build=litert-lm/{GPU} beside={NEW} rows=1"]
        self.assertEqual(named({"B'": ["garbled"], "A": ["crash"]}), both)
        for does in ({"A'": ["crash", "ok"]}, {"A'": ["ok", "ok", "crash"]}, {"B'": ["ok", "ok", "hang"]}):
            self.assertEqual(named(does), both[1:], does)
        self.assertNotIn("BESIDE.txt", self.run_list([ln for ln in pairs("AB") if "beside" not in ln]).notes)

    def test_three_crashes_in_a_row_on_three_rows(self):
        phone = self.run_list(pairs("ABCD"), {f"{m}'": ["crash"] for m in "ABCD"})
        self.assertEqual(phone.order(), "A A' B B' C C' D " + "D C B A " + "A B C D")
        self.assertEqual(self.lines(phone), [
            f"CELL_LEFT_OUT litert-lm-cpu org/{m} short-chat beside={NEW} cause=crashed exit=139 launches={n} build={NEW}"
            for m, n in zip("ABCD", (1, 1, 1, 0))])
        self.assertEqual(len(phone.notes["FAILURES.txt"]), 3)

    def test_launches_without_a_record_count_too(self):
        phone = self.run_list(pairs("ABCD"), {f"{m}'": ["silent"] for m in "ABCD"})
        self.assertEqual(phone.order(), "A A' B B' C C' D " + "D C B A " + "A B C D")
        self.assertNotIn("exit=", self.lines(phone)[0])

    def test_files_that_are_not_the_builds_are_named_so(self):
        phone = self.run_list(pairs("ABCD"), {f"{m}'": ["files"] for m in "ABCD"})
        self.assertIn("cause=not-on-the-phone", self.lines(phone)[0])

    def test_one_model_that_fails_alone_stops_no_other(self):
        for does in ({"B'": ["crash"]}, {"B'": ["crash"], "C'": ["crash"]}):
            phone = self.run_list(pairs("ABCD"), does)
            self.assertEqual(phone.order(), self.WHOLE)
            self.assertEqual(self.lines(phone), [])

    def test_three_crashes_in_a_row_on_two_rows_of_many(self):
        phone = self.run_list(pairs("ABCD"), {"D'": ["crash", "crash", "ok"], "C'": ["ok", "crash", "ok"]})
        self.assertEqual((phone.order(), self.lines(phone)), (self.WHOLE, []))

    def test_a_list_with_fewer_than_three_rows_of_the_build(self):
        phone = self.run_list(pairs("AB"), {"A'": ["crash"], "B'": ["crash"]})
        self.assertEqual(phone.order(), "A A' B B' " + "B' B A " + "A B")
        self.assertEqual([ln.split()[2] for ln in self.lines(phone)], ["org/A", "org/B"])
        self.assertEqual(self.run_list(pairs("AB"), {"A'": ["crash"]}).order(), "A A' B B' " + "B' B A' A " + "A A' B B'")
        phone = self.run_list(pairs("A"), {"A'": ["crash"]})        # and no re-run of it by the spread check
        self.assertEqual((phone.order(), len(self.lines(phone))), ("A A' " + "A' A " + "A A'", 1))

    def test_a_launch_that_ran_to_its_end_breaks_the_row(self):
        for between in ("ok", "garbled"):
            phone = self.run_list(pairs("ABCD"), {"A'": ["crash", "ok"], "B'": ["crash", "ok"], "C'": [between], "D'": ["crash", "ok"]})
            self.assertEqual(phone.order(), self.WHOLE, between)

    def test_a_crash_of_the_pinned_row_too_is_not_the_releases(self):
        both = {m + t: ["crash"] for m in "ABC" for t in ("", "'")}
        phone = self.run_list(pairs("ABCD"), both)
        self.assertEqual(phone.order(), self.WHOLE)

    def test_a_release_whose_replies_are_bad_runs_its_rounds(self):
        phone = self.run_list(pairs("ABCD"), {f"{m}'": ["garbled"] for m in "ABCD"})
        self.assertEqual(phone.order(), self.WHOLE)
        self.assertEqual(len(phone.notes["FAILURES.txt"]), 12)

    def test_the_limit_follows_the_pinned_rows_newest_good_launch(self):
        phone = self.run_list(pairs("ABC"), {"A": ["ok:200", "ok:160", "crash:1700"], "B": ["ok:900"], "C": ["crash:200", "ok:88"]})
        limits = {}
        for name, limit in phone.calls:
            limits.setdefault(name, []).append(limit)
        self.assertEqual(limits["A'"], [800, 800, 640])         # four times; a crash of the pinned row is no measure
        self.assertEqual(limits["B'"], [1800] * 3)              # today's limit is the most
        self.assertEqual(limits["C'"], [1800, 1800, 600])       # none yet: today's limit; ten minutes are the least

    def test_a_run_of_two_launches_counts_its_longer_one_and_not_the_rest_between_them(self):
        phone = self.run_list(pairs("AB", task="native-benchmark-1024x256"), {"A": ["ok:494=126+30"], "B": ["ok:900=200+320"]})
        self.assertEqual({call for call in phone.calls if call[1]}, {("A'", 600), ("B'", 1280)})

    def test_the_limit_is_one_of_a_reply_and_its_line_says_how_long_the_launch_had(self):
        # a launch of two replies of 200 s has 520 s with its rest: four times 200 for each reply of the release, not four times 520
        gpu = [row("A", backend="gpu"), row("A", beside=GPU, backend="gpu")]        # no rest between the replies on the GPU
        phone = self.run_list([*pairs("A"), *gpu], {"A": ["ok:200"], "Ag": ["ok:200"], "A'": ["hang"], "A'g": ["hang"]})
        self.assertEqual([call for call in phone.calls if call[1]], [("A'", 800), ("A'g", 800)])
        self.assertEqual([bg.read_line(ln)["limit"] for ln in self.lines(phone)], ["1720", "1600"])
        phone = self.run_list(pairs("A", task="native-benchmark-1024x256"), {"A'": ["hang"]})       # one reply
        self.assertEqual([bg.read_line(ln)["limit"] for ln in self.lines(phone)], ["600"])

    def test_the_launch_that_builds_the_caches_is_no_measure_of_its_own(self):
        phone = self.run_list(pairs("AB"), {"A'": ["built:300", "ok"], "A": ["built:200", "ok"]})
        self.assertEqual((phone.order(), self.lines(phone)), ("A A' B B' B' B A' A A A' B B'", []))
        self.assertEqual([limit for name, limit in phone.calls if name == "A'"], [798, 798, 600])   # of the launch after it, 199.5 s a reply

    def test_a_round_may_start_with_the_new_release(self):
        turned = [ln for m in "AB" for ln in (row(m, beside=NEW), row(m))]
        phone = self.run_list(turned, {"A": ["ok:200"], "B": ["ok:200"]})
        self.assertEqual([limit for name, limit in phone.calls if name == "A'"], [1800, 800, 800])

    def test_a_turned_round_whose_first_launch_hangs_or_crashes_the_most(self):
        # C' goes before C there. C runs all the same, after the rest C' asked for and the wait for a cool phone
        rows = [ln for m in "ABCD" for ln in (row(m, cooldown=60), row(m, beside=NEW, cooldown=300 if m == "C" else 60))]
        phone = self.run_list(rows, {"C'": ["ok", "hang"]})
        self.assertEqual(phone.order(), f"{self.ROUND} " + "D' D C' C B A " + "A B C D")
        at = [name for name, *_ in phone.before].index("C", 8)
        self.assertEqual(phone.before[at], ["C", {"round": 2, "place": 4, "of": 6, "leftOut": 2},
                                            {"seconds": 300, "from": "neighbour"}, [300, "cool"]])
        self.assertEqual(phone.before[at + 1][2:], [{"seconds": 60, "from": "own"}, [60, "cool"]])   # B: C ran before it, not C'
        phone = self.run_list(rows, {"D'": ["ok", "crash"], "C'": ["ok", "crash"], "B'": ["ok", "crash"]})
        self.assertEqual(phone.order(), f"{self.ROUND} " + "D' D C' C B' B A " + "A B C D")

    def test_after_a_launch_that_failed_the_rest_of_the_one_before_it_still_counts(self):
        rows = [row("A", cooldown=300), row("A", beside=NEW, cooldown=60), row("B", cooldown=60), row("B", beside=NEW, cooldown=60)]
        for does, rest in (({}, {"seconds": 60, "from": "own"}), ({"A'": ["crash", "ok"]}, {"seconds": 300, "from": "neighbour"})):
            name, _, said, _ = self.run_list(rows, does).before[2]
            self.assertEqual((name, said), ("B", rest))

    def test_each_launch_says_its_place_among_those_that_are_made(self):
        phone = self.run_list(pairs("ABCD"), {"C'": ["hang"]})
        self.assertEqual(phone.order(), "A A' B B' C C' D " + "D C B A " + "A B C D")
        self.assertEqual([where for _, where, *_ in phone.before],
                         [{"round": 1, "place": n, "of": 8} for n in range(1, 7)] + [{"round": 1, "place": 7, "of": 7, "leftOut": 1}]
                         + [{"round": rnd, "place": n, "of": 4, "leftOut": 4} for rnd in (2, 3) for n in range(1, 5)])
        # the hold's estimate reads this line (scripts/hold_eta.py); the last row of round 1 is one that is left out
        self.assertEqual([ln for ln in phone.log.splitlines() if ln.startswith("--- round")],
                         [f"--- round {n}/3 complete (publish every round)" for n in (1, 2, 3)])
        whole = self.run_list(pairs("ABCD"))
        self.assertEqual([where for _, where, *_ in whole.before],
                         [{"round": rnd, "place": n, "of": 8} for rnd in (1, 2, 3) for n in range(1, 9)])

    def test_a_phone_that_has_cut_its_clock_is_no_hang(self):
        self.assertGreater(bg.launch_limit(90), 6 * 90)

    def test_a_pinned_row_that_crashes_after_the_new_one_takes_its_crash_out_of_the_count(self):
        turned = [ln for m in "ABCD" for ln in (row(m, beside=NEW), row(m))]
        phone = self.run_list(turned, {m + t: ["crash"] for m in "ABCD" for t in ("", "'")})
        self.assertEqual(phone.order(), "A' A B' B C' C D' D " + "D D' C C' B B' A A' " + "A' A B' B C' C D' D")

    def test_a_pinned_row_with_a_bad_reply_excuses_no_crash(self):
        does = {**{m: ["garbled"] for m in "ABCD"}, **{f"{m}'": ["crash"] for m in "ABCD"}}
        phone = self.run_list(pairs("ABCD"), does)
        self.assertEqual(phone.order(), "A A' B B' C C' D " + "D C B A " + "A B C D")

    def test_left_out_from_the_first_round_on(self):
        before = json.dumps({f"litert-lm/{NEW}": {"cause": "crashed", "exit": "139", "since": "2026-12-27"}})
        phone = self.run_list(pairs("ABCD"), before=before)
        self.assertEqual(phone.order(), "A B C D D C B A A B C D")
        self.assertEqual(self.lines(phone)[0], f"CELL_LEFT_OUT litert-lm-cpu org/A short-chat beside={NEW} cause=crashed "
                                               f"exit=139 since=2026-12-27 launches=0 build={NEW}")
        self.assertEqual(self.run_list([ln for ln in pairs("ABCD") if "beside" not in ln]).order(), phone.order())

    def test_a_row_whose_pinned_row_has_no_tool_goes_with_it(self):
        gone = {"BENCH_TOOLS_NOT_THERE": "/data/local/tmp/llmbench/engines/v9.0.0-pregpu/litert_lm_advanced_main"}
        rows = [*pairs("AB"), row("A", backend="gpu"), row("A", beside=GPU, backend="gpu")]
        with mock.patch.dict(os.environ, gone):
            phone = self.run_list(rows)
            self.assertEqual(phone.order(), "A A' B B' B' B A' A A A' B B'")
            self.assertEqual(self.lines(phone), [
                f"CELL_LEFT_OUT litert-lm-gpu org/A short-chat beside={NEW} cause=no-pinned-row launches=0 build={GPU}"])
            self.assertEqual([ln for ln in phone.notes["BESIDE.txt"] if GPU in ln or ln.startswith("BESIDE_WHOLE")],
                             [f"BESIDE_WHOLE build=litert-lm/{NEW} beside={NEW} rows=2"])
            words = f"{GPU} the pinned lines beside them did not run, their program is not on the phone, left out of this run"
            self.assertEqual(bg.said_of([NEW] * 3, phone.notes["SKIPPED.txt"], []), f"beside {NEW}: 2 of 3 lines, {words}")
            # a row that goes alone does not hide that its build, which had another row, was slow at its last launch
            slow = {f"litert-lm/{GPU}": {"cause": "slow", "tag": NEW, "over": 2000, "since": "2026-12-28"}}
            self.assertEqual(bg.said_of([NEW] * 3, phone.notes["SKIPPED.txt"], [], slow),
                             f"beside {NEW}: 2 of 3 lines, {words}, {GPU} too slow (launches at least 2 times as long as the pinned ones, "
                             "33 minutes more in one night), left out from now on")
            self.assertIn(bg.NO_PINNED, bg.NO_TRY)
            # what became of the other build is said too
            hung = self.run_list(rows, {"A'": ["hang"]})
            self.assertEqual(bg.said_of([NEW] * 3, hung.notes["SKIPPED.txt"], []),
                             f"beside {NEW}: 0 of 3 lines, {words}, hung (limit 1320 s), left out for the rest of the sitting")
        # the release's own tool missing is another matter: the pinned row runs, and so does another release beside it
        with mock.patch.dict(os.environ, {"BENCH_TOOLS_NOT_THERE": gone["BENCH_TOOLS_NOT_THERE"].replace("v9.0.0-pregpu", GPU)}):
            self.assertEqual(self.run_list(rows).order(), "A A' B B' Ag " + "Ag B' B A' A " + "A A' B B' Ag")
            other = self.run_list([*rows[-2:], rows[-1].replace("v9.9.9", "v9.9.8")])
            self.assertEqual((other.order(), self.lines(other)), ("Ag A'g " + "A'g Ag " + "Ag A'g", []))

    def test_a_word_from_the_job_that_does_not_read_means_try(self):
        for text in ("{", "[]", '"x"', '{"litert-lm/v9.9.9": 1}', '{"litert-lm/v9.9.9": {"cause": "mood"}}'):
            self.assertEqual(self.run_list(pairs("AB"), before=text).order(), "A A' B B' B' B A' A A A' B B'", text)

    def test_the_spread_check_leaves_a_build_alone_that_is_out(self):
        # A' waits for its re-run (hot), then the last round's B' hangs: no re-run of the build after it
        phone = self.run_list(pairs("ABC"), {"A": ["hot", "hot", "hot", "ok"], "A'": ["hot"], "B'": ["ok", "ok", "hang"]})
        self.assertEqual(phone.order(), "A A' B B' C C' " + "C' C B' B A' A " + "A A' B B' C " + "A")
        self.assertNotIn(f"beside={NEW}", " ".join(phone.notes["session_provenance.txt"]))
        # nor does the log announce one (scripts/hold_eta.py counts the re-runs from these lines)
        self.assertEqual([ln[:40] for ln in phone.log.splitlines() if ln.startswith("gate plan: ")], ["gate plan: re-run 1 of 3 payload cells ("])
        last = ["ok", "ok", "crash"]
        phone = self.run_list(pairs("ABC"), {"A'": last, "B'": last, "C'": ["hot", "hot", "crash"]})
        self.assertEqual(len(self.lines(phone)), 3)
        self.assertEqual([ln for ln in phone.log.splitlines() if ln.startswith("gate ahead: ")], [])

    def test_the_spread_check_re_runs_no_row_that_is_launched_in_turns(self):
        # a block of three launches of A or of A' would leave no two that stood side by side; C has no newer release beside it
        phone = self.run_list([*pairs("AB"), row("C")], {m: ["hot"] for m in ("A", "B'", "C")})
        self.assertEqual(phone.order(), "A A' B B' C " + "C B' B A' A " + "A A' B B' C " + "C")
        self.assertEqual(phone.set_aside, 6)        # two records a launch
        self.assertEqual([ln.split(" verdict=")[0] for ln in phone.notes["session_provenance.txt"] if "gate retry" in ln],
                         ["no gate retry litert-lm-cpu org/A short-chat", f"no gate retry litert-lm-cpu org/B short-chat beside={NEW}",
                          "gate retry litert-lm-cpu org/C short-chat"])
        # and the log announces C's alone (scripts/hold_eta.py counts the re-runs from these lines)
        self.assertEqual([ln.split(" (")[0] for ln in phone.log.splitlines() if ln.startswith(("gate plan: ", "gate ahead: "))],
                         ["gate ahead: litert-lm/cpu org/C short-chat", "gate plan: re-run 1 of 5 payload cells"])

    def test_the_anchor_row_keeps_its_re_run(self):
        # it runs first, as one block, also where the list has a newer release of the same row
        phone = self.run_list([row("A", anchor="1"), row("A", beside=NEW)], {"A": ["hot", "hot", "hot", "ok"]})
        self.assertEqual(phone.order(), "A A " + "A' A' A'")
        self.assertEqual(phone.set_aside, 6)        # two records a launch

    def test_a_row_that_has_all_its_launches_is_not_left_out(self):
        phone = self.run_list(pairs("ABC"), {"B'": ["ok", "ok", "hang"]})
        self.assertEqual([ln.split()[2] for ln in self.lines(phone)], ["org/B", "org/C"])


class AfterTheText(unittest.TestCase):
    def test_a_crash_after_the_text_reaches_no_number(self):
        record = {"task": "short-chat", "conditions": {"exitCode": 139}, "metrics": {"decodeTokensPerSecond": 20.0}}
        flags = run_flags.flags_of(record)
        self.assertEqual(flags, ["engine-exit-139"])
        self.assertTrue(run_flags.left_out({"run_flags": ",".join(flags)}))


class EndOfTheEngine(unittest.TestCase):
    """The phone's own process list says when the next launch may start."""
    HEAD = "USER PID PPID VSZ RSS WCHAN ADDR S NAME\nroot 1 0 0 0 0 0 S init\n"

    def end(self, *lists):
        """lists: what `ps -A` answers at each look, the last one for good; an exception is raised."""
        lists, sent, now = list(lists), [], [0.0]

        def shell(command):
            if command != "ps -A":
                sent.append(command)
                return ""
            what = lists.pop(0) if len(lists) > 1 else lists[0]
            if isinstance(what, Exception):
                raise what
            return self.HEAD + what
        with contextlib.redirect_stdout(io.StringIO()):
            code = bg.end_engine(shell, clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
        return code, sent, now[0]

    LEFT = "shell 4711 1 0 0 0 0 D litert_lm_advanced_main\n"

    def test_it_waits_until_the_list_is_empty(self):
        self.assertEqual(self.end(self.LEFT, self.LEFT, ""), (bg.CUT, [], 1.0))

    def test_it_kills_again_what_is_still_there(self):
        code, sent, took = self.end(*[self.LEFT] * 30, "")
        self.assertEqual((code, sent), (bg.CUT, ["kill -9 4711"]))

    def test_it_never_calls_a_phone_free_that_is_not(self):
        code, sent, took = self.end(self.LEFT)
        self.assertEqual((code, len(sent)), (bg.ENGINE_STAYS, 2))
        self.assertGreaterEqual(took, 300)

    def test_it_gives_the_last_kill_five_minutes(self):
        code, sent, took = self.end(*[self.LEFT] * 560, "")
        self.assertEqual((code, len(sent)), (bg.CUT, 2))
        self.assertGreater(took, 240)

    def test_a_list_that_cannot_be_read_is_not_an_empty_one(self):
        lost = subprocess.CalledProcessError(1, "adb")
        self.assertEqual(self.end(lost)[0], bg.ENGINE_STAYS)
        self.assertEqual(self.end(lost, lost, "")[0], bg.CUT)


class CutLaunch(unittest.TestCase):
    """run_cell.py itself: a beside= launch that reaches its limit writes no record and looks at the process list."""

    def run_cell(self, *more, listed="", runtime="litert-lm", launch=subprocess.TimeoutExpired("adb", 300)):
        """`launch`: what the engine's launch does, the console it leaves or the exception it ends with."""
        asked = []

        def adb(args, serial=None, **_):
            asked.append(args[-1])
            return EndOfTheEngine.HEAD + listed if args[-1] == "ps -A" else "present"
        pins = {runtime: {NEW: {"engine_version": NEW}}}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.multiple(
                run_cell, adb=adb, push_two_pass=lambda *a: {}, load_pins=lambda serial=None: pins, ensure_model=lambda *a: ("/data/m.litertlm", "m"),
                sha256_file=lambda p: "0" * 64, push_prompt=lambda *a: ("/data/p.txt", 64), prompt_version=lambda t: 1,
                observed_engine=lambda *a: (NEW, "1" * 64), device_info=lambda s: {"modelIdentifier": "a phone"}, battery=lambda s: {"batteryLevel": 1.0, "batteryState": "full"},
                screen_conditions=lambda s: {}, thermal_status=lambda s: (0, "nominal"), wait_cpu_uncapped=lambda *a: False,
                run_once=mock.Mock(side_effect=[launch if isinstance(launch, Exception) else (launch, 1, None)])), mock.patch.object(sys, "argv", [
                    "run_cell.py", "--runtime", runtime, *(["--backend", "cpu"] if runtime == "litert-lm" else []), "--model-id", "org/A", "--file", "A.litertlm",
                    "--task", "short-chat", "--runs", "1", "--out", tmp, "--engine-build", NEW, "--timeout", "300", *more]):
            clock = iter(range(10 ** 6))
            quick = functools.partial(bg.end_engine, clock=lambda: next(clock), sleep=lambda s: None)
            with mock.patch.object(bg, "end_engine", quick), contextlib.redirect_stdout(io.StringIO()) as said:
                code = run_cell.main()
            return code, os.listdir(tmp), asked, said.getvalue()

    def test_it_says_so_and_leaves_no_record(self):
        code, files, asked, said = self.run_cell("--beside", NEW)
        self.assertEqual((code, files), (bg.CUT, []))
        self.assertIn("ps -A", asked)
        self.assertIn("did not end within 720 s", said)     # 300 s for each reply and the rest between them

    def test_a_two_pass_script_that_gave_up_by_itself(self):
        """It waits 5 minutes for the server's start and 30 for each reply; a launch of a long prompt may take 42."""
        with open(os.path.join(HERE, "llama_two_pass.sh"), encoding="utf-8") as fh:
            words = re.findall(r'fail "([^"]* (?:after \$LIMIT|within \$START) s)"', fh.read())
        self.assertEqual(len(words), 2)
        ends = [w.replace("$LIMIT", "1800").replace("$START", "300").replace("$n", "2") for w in words]
        ends.append("the server was not ready after 1800 s")     # earlier two-pass scripts waited the full limit
        for why, hung in [(w, True) for w in ends] + [("the server ended in pass 1", False)]:
            with self.subTest(why):
                code, files, asked, said = self.run_cell("--beside", NEW, runtime="llama.cpp",
                                                         launch=f"===TWO_PASS launch 1.0===\n===TWO_PASS stopped 143 {why}===\n")
                self.assertEqual((code == bg.CUT, "ps -A" in asked, f"beside={NEW}: {why}" in said), (hung, hung, hung), said)
                self.assertEqual(files == [], hung)
        with self.subTest("a pinned row"):      # nobody leaves it out: it has its record, with the flag that says why
            code, files, asked, said = self.run_cell(runtime="llama.cpp", launch=f"===TWO_PASS launch 1.0===\n===TWO_PASS stopped 143 {ends[0]}===\n")
            self.assertEqual((code == bg.CUT, "ps -A" in asked, "CUT " in said, files == []), (False, False, False, False), said)

    def test_near_the_nights_end(self):
        """The night ends in ten minutes, a launch may take twelve: one that was cut says nothing of the release, but a script that
        gave up before had all its time."""
        gave_up = "===TWO_PASS launch 1.0===\n===TWO_PASS stopped 143 pass 1 was not complete after 1800 s===\n"
        with mock.patch.dict(os.environ, BENCH_SESSION_DEADLINE=str(time.time() + 600)):
            self.assertEqual(self.run_cell("--beside", NEW)[0], 1)
            self.assertEqual(self.run_cell("--beside", NEW, runtime="llama.cpp", launch=gave_up)[0], bg.CUT)

    def test_an_engine_that_stays(self):
        self.assertEqual(self.run_cell("--beside", NEW, listed=EndOfTheEngine.LEFT)[0], bg.ENGINE_STAYS)

    def test_any_other_row_goes_on_as_before(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            self.run_cell()


class TheLine(unittest.TestCase):
    def test_it_reads_back(self):
        cell = {"runtime": "litert-lm", "model_id": "org/A", "task": "short-chat",
                "opts": {"backend": "gpu", "engine-build": GPU, "beside": NEW, "regime": "warm"}}
        line = bg.line_of("litert-lm-gpu", cell, bg.HUNG, launches=2, exit=None, limit=412)
        self.assertEqual(line, f"CELL_LEFT_OUT litert-lm-gpu org/A short-chat beside={NEW} cause=hung launches=2 limit=412 "
                               f"build={GPU} regime=warm")
        said = bg.read_line(line)
        self.assertEqual((said["build"], said["beside"], said["cause"], said["limit"]), (f"litert-lm/{GPU}", NEW, "hung", "412"))
        self.assertEqual(said["build"], bg.build_of(cell))
        llama = dict(cell, runtime="llama.cpp", opts={"engine-build": "b13500", "beside": "b13500"})
        self.assertEqual(bg.read_line(bg.line_of("llama.cpp", llama, bg.CRASHED))["build"], bg.build_of(llama))

    def test_other_lines_are_not_it(self):
        for line in ("", "CELL_SKIP litert-lm org/A short-chat beside=v9.9.9 reason=manual", "CELL_LEFT_OUT a b c",
                     "CELL_LEFT_OUT a b c beside=v1.0 cause=mood"):
            self.assertIsNone(bg.read_line(line), line)


class TheLedgersWords(unittest.TestCase):
    """What the ledger says of a run (beside_guard.said_of), from the notes the runner itself wrote."""

    def said(self, phone, n, **more):
        return bg.said_of([NEW] * n, phone.notes.get("SKIPPED.txt", []), phone.notes.get("FAILURES.txt", []), **more)

    def test_each_cause(self):
        run = Runner().run_list
        self.assertEqual(self.said(run(pairs("ABCD")), 4), "")
        crash = run(pairs("ABCD"), {f"{m}'": ["crash"] for m in "ABCD"})
        self.assertEqual(self.said(crash, 4), f"beside {NEW}: 0 of 4 lines, crashed at three launches in a row (exit 139), "
                                              "left out for the rest of the sitting")
        self.assertEqual(self.said(crash, 4, from_now_on={f"litert-lm/{NEW}": {"tag": NEW}}).split(", ")[-1], "left out from now on")
        # its last launch used the time up: no row was left to leave out
        self.assertEqual(self.said(run(pairs("ABCD")), 4, from_now_on={
            f"litert-lm/{NEW}": {"cause": "slow", "tag": NEW, "over": 2000, "since": "2026-12-29"}}),
            f"beside {NEW}: 4 of 4 lines, too slow (launches at least 2 times as long as the pinned ones, 33 minutes more in one night), left out from now on")
        self.assertIn("in a row (no record), ", self.said(run(pairs("ABCD"), {f"{m}'": ["silent"] for m in "ABCD"}), 4))
        self.assertEqual(self.said(run(pairs("ABCD"), {"B'": ["hang"]}), 4),
                         f"beside {NEW}: 0 of 4 lines, hung (limit 1320 s), left out for the rest of the sitting")
        self.assertEqual(self.said(run(pairs("ABCD"), {"B'": ["crash"], "D'": ["garbled"]}), 4),
                         f"beside {NEW}: 2 of 4 lines, 2 lines with launches that failed (FAILURES.txt)")
        fell = run(Runner().long_texts(), {f"{m}'": ["ok", "ok:520@0.5"] for m in "CD"})
        self.assertEqual(bg.said_of(["b9"] * 4, fell.notes["SKIPPED.txt"], []),
                         "beside b9: 0 of 4 lines, the 30 minutes a night has for newer releases were used up (32 by this one), "
                         "left out for the rest of the night")
        gpu = [*pairs("AB"), row("A", backend="gpu"), row("A", beside=GPU, backend="gpu")]
        self.assertEqual(self.said(run(gpu, {"A'g": ["hang"]}), 3),
                         f"beside {NEW}: 2 of 3 lines, {GPU} hung (limit 1200 s), left out for the rest of the sitting")
        for cause, words in ((bg.NOT_THERE, "its build is not on the phone as android/engine-pins.json has it, left out of this run"),
                             (bg.NO_ROOM, "no room on the phone for the weight caches of its lines, left out of this run"),
                             (bg.SPENT, "the 30 minutes a night has for newer releases were used up, left out for the rest of the night"),
                             (bg.NO_TIME, "no night is long enough for the list with its lines, left out of this run")):
            phone = run(pairs("AB"), before=json.dumps({f"litert-lm/{NEW}": {"cause": cause}}))
            self.assertEqual((phone.order(), self.said(phone, 2)), ("A B B A A B", f"beside {NEW}: 0 of 2 lines, {words}"))
        phone = run(pairs("AB"), before=json.dumps({f"litert-lm/{NEW}": {"cause": "hung", "since": "2026-12-27"}}))
        self.assertEqual(self.said(phone, 2), f"beside {NEW}: 0 of 2 lines, hung, left out since 2026-12-27")
        phone = run(pairs("AB"), before=json.dumps({f"litert-lm/{NEW}": {"cause": "crashed", "exit": 139, "since": "2026-12-27"}}))
        self.assertEqual(self.said(phone, 2), f"beside {NEW}: 0 of 2 lines, crashed (exit 139), left out since 2026-12-27")
        self.assertEqual(self.said(run(pairs("ABCD"), {"A'": ["crash"], "B": ["crash", "ok"]}), 4),
                         f"beside {NEW}: 0 of 4 lines, crashed, and the pinned launch right after it crashed too (exit 139), "
                         "left out for the rest of the sitting")
        self.assertEqual(self.said(run(pairs("ABCD"), {f"{m}'": ["ok:315"] for m in "ABCD"}), 4),
                         f"beside {NEW}: 0 of 4 lines, too slow (launches at least 2 times as long as the pinned ones, "
                         "36 minutes more in one night), left out for the rest of the sitting")
        phone = run(pairs("AB"), before=json.dumps({f"litert-lm/{NEW}": {"cause": "slow", "since": "2026-12-27"}}))
        self.assertEqual(self.said(phone, 2), f"beside {NEW}: 0 of 2 lines, too slow, left out since 2026-12-27")

    def test_the_words_say_the_count_the_rule_has(self):
        self.assertEqual(bg.CRASHES, 3)     # cause_words says "three"

    def test_two_releases_are_told_apart(self):
        other = "CELL_LEFT_OUT llama.cpp org/A short-chat beside=b13500 cause=hung limit=600 launches=1 build=b13500"
        failed = [f"litert-lm-cpu org/B short-chat beside={NEW} rc=1"] * 3
        self.assertEqual(bg.said_of([NEW, NEW, "b13500"], [other], failed),
                         f"beside {NEW}: 1 of 2 lines, 1 line with launches that failed (FAILURES.txt); "
                         "beside b13500: 0 of 1 lines, hung (limit 600 s), left out for the rest of the sitting")


class TheNightsBefore(unittest.TestCase):
    NOW = datetime.datetime(2026, 12, 30, 2, 0)

    def sitting(self, started, *causes, build=NEW, models="ABC", launches=1, **more):
        cells = [{"runtime": "litert-lm", "model_id": f"org/{m}", "task": "short-chat", "opts": {"engine-build": build, "beside": NEW}}
                 for m in models]
        if "slow" in causes:
            more["beside"] = [f"BESIDE_TIME build=litert-lm/{build} beside={NEW} run=1 over=2100 slower=4.00,4.00,4.00"]
        return {"started": started, **more,
                "skipped": [bg.line_of("litert-lm-cpu", cell, c, launches=launches, exit=139) for c in causes for cell in cells]}

    def out(self, *sessions, now=NOW):
        return bg.left_out_before(sessions, now)

    def test_one_night_is_tried_again(self):
        self.assertEqual(self.out(self.sitting("2026-12-28 02:00:11", "crashed")), {})

    def test_two_nights_for_the_same_cause_are_the_last(self):
        out = self.out(self.sitting("2026-12-28 02:00:11", "crashed"), self.sitting("2026-12-29 02:00:11", "crashed"))
        self.assertEqual(out, {f"litert-lm/{NEW}": {"cause": "crashed", "exit": "139", "since": "2026-12-29", "for_good": True, "tag": NEW}})
        self.assertEqual(self.out(self.sitting("2026-12-28 02:00:11", "crashed"), self.sitting("2026-12-29 02:00:11", "hung")), {})

    def test_crashes_last_when_three_rows_of_the_night_had_them(self):
        at = datetime.datetime(2026, 12, 28, 6, 0)
        lists = [self.sitting(f"2026-12-28 0{h}:00:11", "crashed", models=m) for h, m in ((2, "A"), (3, "AB"), (4, "C"))]
        self.assertEqual(self.out(*lists[:2], now=at), {})      # A twice and B: a model or two of their own
        self.assertEqual(list(self.out(*lists, now=at)), [f"litert-lm/{NEW}"])
        never = self.sitting("2026-12-28 04:00:11", "crashed", models="CDE", launches=0)
        self.assertEqual(self.out(*lists[:2], never, now=at), {}, "a row that was not launched did not crash")
        one = [self.sitting(f"2026-12-{d} 02:00:11", "crashed", models="A") for d in (27, 28, 29)]
        self.assertEqual(self.out(*one), {}, "one model that fails every night takes nothing from the others")
        self.assertTrue(self.out(self.sitting("2026-12-28 02:00:11", "hung", models="A"), now=at), "one hang is enough")

    def test_a_night_that_went_well_begins_the_count_anew(self):
        good = {"beside": [f"BESIDE_WHOLE build=litert-lm/{NEW} beside={NEW} rows=3"]}
        for cause in ("crashed", "hung", "slow"):
            bad = [self.sitting(f"2026-12-{d} 02:00:11", cause) for d in (25, 27, 29)]
            well = self.sitting("2026-12-26 02:00:11", **good)
            self.assertEqual(self.out(bad[0], well, bad[1]), {}, cause)
            self.assertEqual(self.out(bad[0], well, bad[1], bad[2])[f"litert-lm/{NEW}"]["since"], "2026-12-29", cause)
            # not one before the first or after the second, nor one that says nothing, or speaks of the other build
            for other in (self.sitting("2026-12-24 02:00:11", **good), self.sitting("2026-12-28 02:00:11", **good),
                          self.sitting("2026-12-26 02:00:11"), self.sitting("2026-12-26 02:00:11", beside=[5, "BESIDE_WHOLE"]),
                          self.sitting("2026-12-26 02:00:11", beside=5),
                          self.sitting("2026-12-26 02:00:11", beside=[good["beside"][0].replace(f"/{NEW}", f"/{GPU}")])):
                self.assertTrue(self.out(bad[0], other, bad[1])[f"litert-lm/{NEW}"]["for_good"], (cause, other))
        # well in one list and left out in the next one of the same night: no good night
        hung = [self.sitting(f"2026-12-{d} 02:00:11", "hung") for d in (25, 27)]
        mixed = [self.sitting("2026-12-26 02:00:11", **good), self.sitting("2026-12-26 04:00:11", "crashed", models="A")]
        self.assertTrue(self.out(hung[0], *mixed, hung[1])[f"litert-lm/{NEW}"]["for_good"])

    def test_one_crash_that_took_the_next_launch_along_is_enough_for_the_night(self):
        def night(started):
            cell = {"runtime": "litert-lm", "model_id": "org/A", "task": "short-chat", "opts": {"engine-build": NEW, "beside": NEW}}
            return {"started": started, "skipped": [bg.line_of("litert-lm-cpu", cell, "crashed", exit=139, next=137, launches=1)]}
        out = self.out(night("2026-12-28 02:00:11"), now=datetime.datetime(2026, 12, 28, 4, 0))
        self.assertEqual(out[f"litert-lm/{NEW}"]["for_good"], False)
        self.assertTrue(self.out(night("2026-12-28 02:00:11"), night("2026-12-29 02:00:11"))[f"litert-lm/{NEW}"]["for_good"])

    def test_two_sittings_of_one_night_are_one(self):
        self.assertEqual(self.out(self.sitting("2026-12-28 22:00:00", "crashed"), self.sitting("2026-12-29 05:30:00", "crashed")), {})
        # a run by hand after lunch, 11 hours after the night's first sitting, is no second night; the next night is
        after = [self.sitting("2026-12-28 02:00:11", "crashed"), self.sitting("2026-12-28 13:00:00", "crashed")]
        self.assertEqual(self.out(*after), {})
        self.assertTrue(self.out(*after, self.sitting("2026-12-29 02:00:11", "crashed")))

    def test_what_is_not_the_releases_own_never_lasts(self):
        # the evening sends the build again: the night that finds it on the phone runs it
        for cause in ("budget-spent", "not-on-the-phone", "no-room", "no-time", "no-pinned-row"):
            self.assertEqual(self.out(*[self.sitting(f"2026-12-{d} 02:00:11", cause) for d in (27, 28, 29)]), {})

    def times(self, started, launches, fell=0, over=2100, build="b9", times=4, **more):
        """A sitting with one llama.cpp release: `launches` of them, each `times` as long as its pinned one; `fell` of them fell."""
        slower = ",".join([f"{times:.2f}f"] * fell + [f"{times:.2f}"] * (launches - fell))
        return {"started": started, "beside": [f"BESIDE_TIME build=llama.cpp/{build} beside={build} run=1 over={over} slower={slower}"], **more}

    def test_a_release_that_always_falls_is_slow_over_the_nights(self):
        for fell in (2, 0):     # the same where two launches that did not fall used the time up
            two, one = self.times("2026-12-28 02:00:11", 2, fell), self.times("2026-12-29 02:00:11", 2, fell)
            self.assertEqual(self.out(two), {})
            self.assertEqual(self.out(two, one)["llama.cpp/b9"], {"cause": "slow", "exit": None, "since": "2026-12-29", "for_good": True,
                                                                  "tag": "b9", "over": 2100})
        two, one = self.times("2026-12-28 02:00:11", 2, 2), self.times("2026-12-29 02:00:11", 2, 2)
        # one launch that did not fall, in between or in the last night, takes it back
        passes = [self.times(f"2026-12-{d} 05:00:00", 3, 2, over=0) for d in (28, 29)]
        for sittings in ((two, passes[0], one), (two, one, passes[1]), (two, passes[0], one, passes[1])):
            self.assertEqual(self.out(*sittings), {})
        # one before both of them does not
        self.assertTrue(self.out(self.times("2026-12-27 02:00:11", 3, 2, over=0), two, one)["llama.cpp/b9"]["for_good"])
        # five in one night: slow for its rest
        at = datetime.datetime(2026, 12, 28, 5, 30)
        self.assertEqual(self.out(self.times("2026-12-28 02:00:11", 5, 5), now=at)["llama.cpp/b9"]["cause"], "slow")
        self.assertEqual(self.out(two, now=at), {})
        # a night in which it ran whole, as slow, is no good night; one in which it was as fast as the pinned rows is
        for times, stands in ((4, True), (1, False)):
            whole = self.times("2026-12-28 02:00:11", 3, 0, over=900, times=times)
            whole["beside"].append("BESIDE_WHOLE build=llama.cpp/b9 beside=b9 rows=1")
            nights = [self.times(f"2026-12-{d} 02:00:11", 4) for d in (27, 29)]
            self.assertEqual(self.out(nights[0], whole, nights[1]).get("llama.cpp/b9", {}).get("for_good", False), stands)
        # another try by hand begins that count anew too
        tried = {"started": "2026-12-29 13:00:00", "try_beside": ["b9"]}
        self.assertEqual((self.out(two, one, tried), bg.used_before([two, one, tried], self.NOW)), ({}, {}))
        # ... and gives back none of the time
        at = datetime.datetime(2026, 12, 29, 5, 0)
        used = bg.used_before([two, one, {"started": "2026-12-29 04:00:00", "try_beside": ["b9"]}], at)
        self.assertEqual(used, {"llama.cpp/b9": {"over": 2100, "slower": [], "before": []}})

    def test_a_release_that_is_a_little_slower_is_never_out(self):
        for times, out in ((1.25, False), (1.99, False), (2, True), (4, True)):
            nights = [self.times(f"2026-12-{d} 02:00:11", 10, times=times) for d in (26, 27, 28, 29)]
            self.assertEqual(bool(self.out(*nights)), out, times)
        # three nights in which each launch fell and took no longer than half as much again: a short text, mostly loading
        self.assertEqual(self.out(*[self.times(f"2026-12-{d} 02:00:11", 4, 4, times=1.5) for d in (27, 28, 29)]), {})
        # the median of the whole night: one list of two with slow rows
        self.assertEqual(self.out(*[self.times(f"2026-12-{d} 0{h}:00:11", n, over=1000, times=t)
                                    for d in (28, 29) for h, n, t in ((2, 3, 8), (3, 5, 1.1))]), {})

    def test_the_times_alone_tell_a_slow_release(self):
        # the last launch of its last row used the time up: no row was left to leave out
        slow = [self.times(f"2026-12-{d} 02:00:11", 12, over=1900) for d in (28, 29)]
        self.assertTrue(self.out(*slow)["llama.cpp/b9"]["for_good"])
        # two lists of one night, and other builds in it: each that is slow is named, whatever its share was
        lists = [self.times(f"2026-12-28 0{h}:00:11", 6, over=950) for h in (2, 4)]
        at = datetime.datetime(2026, 12, 28, 6, 0)
        self.assertEqual((self.out(lists[0], now=at), list(self.out(*lists, now=at))), ({}, ["llama.cpp/b9"]))
        for launches, times, named in ((3, 4, ["llama.cpp/b9", "llama.cpp/b10"]), (3, 1.3, ["llama.cpp/b9"]), (2, 4, ["llama.cpp/b9"])):
            other = self.times("2026-12-28 05:00:11", launches, over=100, build="b10", times=times)
            self.assertEqual(list(self.out(*lists, other, now=at)), named)

    def test_what_a_night_used_is_added_up(self):
        lists = [self.times(f"2026-12-{d} 0{h}:00:11", 2, 2, over=over) for d, h, over in ((28, 2, 2100), (29, 2, 700), (29, 4, -100))]
        at, fell = datetime.datetime(2026, 12, 29, 6, 0), (4.0, True)
        self.assertEqual(bg.used_before(lists, at), {"llama.cpp/b9": {"over": 600, "slower": [fell] * 4, "before": [fell] * 2}})
        self.assertEqual(bg.used_before(lists, self.NOW), {"llama.cpp/b9": {"over": 0, "slower": [], "before": [fell] * 6}}, "a new night, the same release")
        self.assertEqual(bg.used_before([{}, None, {"started": NIGHT, "beside": ["BESIDE_TIME build=x", 5]}, {"started": NIGHT, "beside": 5}], at), {})
        self.assertEqual(bg.total({"a": {"over": -900}, "b": {"over": 700}}), 700)

    def test_the_newest_line_of_a_run_holds(self):
        def line(run, over, build="b9"):
            return f"BESIDE_TIME build=llama.cpp/{build} beside={build} run={run} over={over} slower=4.00"
        whole = "BESIDE_WHOLE build=llama.cpp/b9 beside=b9 rows=1"
        lines = [line(1, 440), line(1, 5, "b10"), line(1, 880), whole, line(2, 100)]
        self.assertEqual(bg.newest(lines), lines[1:])
        used = bg.used_before([{"started": NIGHT, "beside": lines}], datetime.datetime(2026, 12, 28, 5, 0))
        self.assertEqual(used["llama.cpp/b9"], {"over": 980, "slower": [(4.0, False)] * 2, "before": []})

    def test_a_day_has_a_time_of_its_own(self):
        def at(text):
            return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M")
        self.assertEqual([bg.period_of(at(f"2026-12-26 {t}")) for t in ("00:30", "08:59", "09:00", "19:59", "20:00")],
                         [(datetime.date(2026, 12, d), night) for d, night in ((25, True), (25, True), (26, False), (26, False), (26, True))])
        # a night used its time up; the sitting by day has its own, the evening after it too, and neither sees the other's
        sittings = [self.times(f"2026-12-{when}:00", 9, over=over, times=1.25) for when, over in (("26 02:00", 1900), ("26 12:30", 900), ("26 22:00", 300))]
        for when, over in (("26 05:00", 1900), ("26 13:30", 900), ("26 23:00", 300), ("27 03:00", 300), ("27 09:30", 0)):
            self.assertEqual(bg.used_before([s for s in sittings if s["started"] < f"2026-12-{when}:00"], at(f"2026-12-{when}"))["llama.cpp/b9"]["over"], over, when)
        # one that was slow stays out until a sitting is another session
        slow = self.times("2026-12-26 02:00:00", 4)
        self.assertEqual([bool(self.out(slow, now=at(f"2026-12-26 {t}"))) for t in ("12:30", "14:30")], [True, False])
        # a sitting by day before it does not cut a night in two
        self.assertEqual(bg.nights([at(f"2026-12-{t}") for t in ("26 12:30", "26 22:00", "27 01:00", "27 09:00", "28 01:00")]), [0, 0, 0, 1, 2])

    def test_two_nights_a_few_hours_apart_are_not_for_good(self):
        """After a sitting on a Saturday afternoon the one on Sunday at 09:00 begins a night, seven hours after the night's."""
        def at(day, clock):
            return f"2026-12-{day} {clock}:00"
        before = [self.sitting(at(26, clock)) for clock in ("02:00", "14:30")]
        for cause in ("hung", "slow"):
            def bad(when):
                return self.times(when, 4, build="v9.9.9", times=4) if cause == "slow" else self.sitting(when, cause)
            first, second = bad(at(27, "02:00")), bad(at(27, "09:00"))
            self.assertEqual(bg.nights([bg.moment(s["started"]) for s in (*before, first, second)]), [0, 1, 1, 2])
            out = self.out(*before, first, second, now=datetime.datetime(2026, 12, 27, 12, 0))
            self.assertEqual([(v["cause"], v["for_good"]) for v in out.values()], [(cause, False)])     # for the rest of that day's
            self.assertEqual(self.out(*before, first, second, now=datetime.datetime(2026, 12, 28, 2, 0)), {})
            # the same again the next night: that is twelve hours and more after the one by day
            out = self.out(*before, first, second, bad(at(28, "02:00")), now=datetime.datetime(2026, 12, 29, 2, 0))
            self.assertEqual([(v["cause"], v["for_good"], v["since"]) for v in out.values()], [(cause, True, "2026-12-28")])
            # a night with a second bad sitting late enough decides it by that one
            out = self.out(*before, first, second, bad(at(27, "19:00")), now=datetime.datetime(2026, 12, 29, 2, 0))
            self.assertEqual([v["for_good"] for v in out.values()], [True], cause)

    def test_the_rest_of_the_same_night(self):
        for cause, rest in (("crashed", True), ("hung", True), ("slow", True), ("budget-spent", False), ("not-on-the-phone", False),
                            ("no-room", False), ("no-time", False)):
            out = self.out(self.sitting("2026-12-30 02:00:11", cause), now=datetime.datetime(2026, 12, 30, 5, 30))
            self.assertEqual(bool(out), rest, cause)
            if rest:
                self.assertFalse(out[f"litert-lm/{NEW}"]["for_good"])

    def test_what_a_sitting_left_out_for_an_earlier_one_says_nothing_new(self):
        again = self.sitting("2026-12-29 02:00:11", "crashed")
        again["skipped"] = [ln + " since=2026-12-27" for ln in again["skipped"]]
        self.assertEqual(self.out(self.sitting("2026-12-28 02:00:11", "crashed"), again), {})

    def test_another_try_by_hand(self):
        two = [self.sitting("2026-12-27 02:00:11", "hung"), self.sitting("2026-12-28 02:00:11", "hung")]
        for words, stands in (([NEW], False), ([f"litert-lm/{NEW}"], False), (["v8.0.0"], True)):
            self.assertEqual(bool(self.out(*two, self.sitting("2026-12-28 13:00:00", try_beside=words))), stands, words)
        # the try's own lines count: with one night more it is out again
        tried = self.sitting("2026-12-28 13:00:00", "hung", try_beside=[NEW])
        self.assertEqual(self.out(*two, tried), {})
        self.assertTrue(self.out(*two, tried, self.sitting("2026-12-30 01:00:00", "hung"))[f"litert-lm/{NEW}"]["for_good"])

    def test_a_sitting_nobody_can_read_means_try(self):
        good = self.sitting("2026-12-28 02:00:11", "crashed")
        for broken in ({}, None, [], {"started": "x", "skipped": good["skipped"]}, {"started": 5}, {"started": NIGHT, "skipped": "CELL"},
                       {"started": NIGHT, "skipped": [None, 5]}):
            self.assertEqual(self.out(good, broken), {}, broken)

    def test_the_builds_of_one_release_are_two(self):
        out = self.out(*[self.sitting(f"2026-12-{d} 02:00:11", "crashed", build=GPU) for d in (27, 28)])
        self.assertEqual(list(out), [f"litert-lm/{GPU}"])


if __name__ == "__main__":
    unittest.main(warnings="ignore")     # run_campaign.main keeps its lock file open until the process ends

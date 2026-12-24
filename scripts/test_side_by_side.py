#!/usr/bin/env python3
"""A row that is measured again takes along what it is compared with (scripts/side_by_side.py): in the rerun run of a week, in the second
run for a drop in speed, and in the words of both; it runs alone when the other cannot run, and waits one night at most when there is no room. No phone: the job's own firing on the made-up one of dashboard_job_selftest.py.

  python3 scripts/test_side_by_side.py
"""
import argparse
import datetime
import functools
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import dashboard_job as dj  # noqa: E402
import dashboard_job_selftest as bench  # noqa: E402
import regression_watch as watch  # noqa: E402
import side_by_side as sbs  # noqa: E402

MONDAY = datetime.datetime(2099, 1, 5, 2)       # a night's first firing
TUESDAY, WEDNESDAY = (MONDAY + datetime.timedelta(days=d) for d in (1, 2))
TASK, LONG = "short-chat", "long-context-1024-gen256"
QWEN, GEMMA = ("litert-community/Qwen3-0.6B", "unsloth/Qwen3-0.6B-GGUF"), ("litert-community/gemma-4-E2B-it-litert-lm", "unsloth/gemma-4-E2B-it-GGUF")
FILES = {QWEN[0]: "Qwen3-0.6B_dynamic_wi4b32_afp32.litertlm", QWEN[1]: "Qwen3-0.6B-Q4_K_M.gguf",
         GEMMA[0]: "gemma-4-E2B-it.litertlm", GEMMA[1]: "gemma-4-E2B-it-Q4_K_M.gguf"}


def row(model, task=TASK, more="", file=None):
    engine = "litert-lm" if model.startswith("litert-community/") else "llama.cpp"
    place = "" if "backend=" in more else " backend=cpu" * (engine == "litert-lm")
    return f"android {engine} {model} {task}{place} file={file or FILES[model]}{' ' * bool(more)}{more}"


class Sets(unittest.TestCase):
    def sets(self, *rows, key="nb", name="home.cells"):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, name)
            with open(path, "w") as fh:
                fh.write("# a list\n\n" + "".join(f"{r}\n" for r in rows))
            return [[x.text for x in s] for s in sbs.sets(path, key)]

    def test_the_two_engines_of_a_model_task_and_processor(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        self.assertEqual(self.sets(lit, lla), [[lit, lla]])
        self.assertEqual(self.sets(lla, row(GEMMA[0]), lit), [[lla, lit]], "in the order of the list, wherever they stand in it")
        self.assertEqual(self.sets(lit, row(GEMMA[1])), [], "two models")
        self.assertEqual(self.sets(lit, row(QWEN[1], LONG)), [], "two tasks")
        gpu = "backend=gpu engine-build=b1-gpu"
        self.assertEqual(self.sets(lit, row(QWEN[1], more=gpu)), [], "the processor of one, the graphics unit of the other")
        both = [row(QWEN[0], more="backend=gpu engine-build=v1-gpu"), row(QWEN[1], more=gpu)]
        self.assertEqual(self.sets(lit, *both, lla), [[lit, lla], both])

    def test_a_list_with_one_engine_has_none(self):
        self.assertEqual(self.sets(row(QWEN[0]), row(GEMMA[0]), row(QWEN[0], LONG)), [])
        self.assertEqual(self.sets(row(QWEN[1]), row(QWEN[1], file="Qwen3-0.6B-Q4_0.gguf")), [], "two files of one engine")

    def test_all_files_that_are_compared_stay_together(self):
        rows = [row(QWEN[0]), row(QWEN[1]), row(QWEN[1], file="Qwen3-0.6B-Q4_0.gguf")]
        self.assertEqual(self.sets(*rows), [rows])
        third = f"android onnxruntime-genai onnx-community/Qwen3-0.6B-ONNX {TASK} backend=cpu file=cpu-int4"
        self.assertEqual(self.sets(*rows[:2], third), [[*rows[:2], third]], "three engines")

    def test_each_width_is_a_set_of_its_own_where_the_list_has_it(self):
        four, eight = [row(QWEN[0]), row(QWEN[1])], [row(QWEN[0], file="Qwen3-0.6B_dynamic_int8.litertlm"), row(QWEN[1], file="Qwen3-0.6B-Q8_0.gguf")]
        self.assertEqual(self.sets(*four, *eight), [four, eight])
        self.assertEqual(self.sets(eight[0], four[1]), [[eight[0], four[1]]], "no other engine at its bits: the one there is")
        self.assertEqual(self.sets(*four, eight[0]), [[*four, eight[0]]])
        wide = [r + " context-tokens=4096" for r in four]
        self.assertEqual(self.sets(*[r + " context-tokens=2048" for r in four], *wide)[1], wide)

    def test_rows_that_do_not_run_or_run_apart(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        for word in ("anchor=1", "exclude=too-big", "exclude-on=nb:no-room"):
            self.assertEqual(self.sets(lit, f"{lla} {word}"), [], word)
        self.assertEqual(self.sets(lit, f"{lla} exclude-on=another:no-room"), [[lit, f"{lla} exclude-on=another:no-room"]])
        new = f"{lla} engine-build=b9 beside=b9"
        self.assertEqual(self.sets(lit, lla, new), [[lit, lla]], "the newer release stands beside the pinned row, not beside the other engine")
        self.assertEqual(self.sets(f"{lla} anchor=1", lit, new), [[lit, new]], "the pinned row is the anchor, which runs in no turns")

    def test_a_list_with_rows_of_several_platforms(self):
        phone = [row(QWEN[0], more="backend=gpu engine-build=v1-gpu"), row(QWEN[1], more="backend=gpu engine-build=b1-gpu")]
        mac = [r.replace("android ", "mac ", 1).replace(" engine-build=v1-gpu", "").replace(" engine-build=b1-gpu", "") for r in phone]
        self.assertEqual(self.sets(phone[0], mac[0], phone[1], mac[1]), [phone, mac], "each platform its own")
        self.assertEqual(self.sets(phone[0], mac[1]), [], "an engine on another machine stands beside nobody")
        whole = os.path.join(ROOT, "matrices", "dashboard-text-v1.cells")
        got = [{x.text.split(" ", 1)[0] for x in s} for s in sbs.sets(whole)]
        self.assertGreater(len(set(map(tuple, got))), 1, "that list has several")
        self.assertEqual([s for s in got if len(s) > 1], [])

    def test_a_newer_release_takes_nobody_along(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        new = f"{lla} engine-build=b9 beside=b9"
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "home.cells")
            with open(path, "w") as fh:
                fh.write(f"{lla} anchor=1\n{new}\n{lit}\n")
            words = "Qwen 3 0.6B short-chat on the CPU (llama.cpp b9 and LiteRT-LM)"
            for rows, want in (([new], [([new], [new], "")]), ([lit], [([new, lit], [lit], words)]),
                               ([new, lit], [([new, lit], [new, lit], words)]), ([lit, new], [([new, lit], [lit, new], words)])):
                self.assertEqual(sbs.whole_sets(rows, lambda _: [path]), want)

    def test_the_lists_of_the_week(self):
        """Every list of every phone: a row is in one set at most, and one that has another engine at its model, task and processor is in one."""
        with open(os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json"), encoding="utf-8") as fh:
            schedule = json.load(fh)
        lists = {(k, e["cells"]) for s in (schedule, dj.schedule_at(schedule, datetime.datetime.min)) for k, d in s["devices"].items()
                 if d.get("platform") in dj.FIRING_PLATFORMS for f in dj.LIST_FIELDS for e in d.get(f) or []}
        self.assertGreater(len(lists), 20)
        found = 0
        for key, path in sorted(lists):
            got = sbs.sets(os.path.join(ROOT, path), key)
            texts = [x.text for s in got for x in s]
            self.assertEqual(len(texts), len(set(texts)), path)
            for s in got:
                self.assertGreater(len({x.engine for x in s}), 1, path)
                self.assertEqual(len({(x.text.split(" ", 1)[0], x.place) for x in s}), 1, path)
            found += len(got)
        self.assertGreater(found, 50)

    def test_a_home_that_is_gone_or_does_not_hold_the_row(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        with tempfile.TemporaryDirectory() as tmp:
            one, two = os.path.join(tmp, "one.cells"), os.path.join(tmp, "two.cells")
            with open(one, "w") as fh:
                fh.write(f"{lit}\n")
            with open(two, "w") as fh:
                fh.write(f"{lla}   # with a comment\n{lit}\n")
            whole = lambda *homes: sbs.whole_sets([lit], lambda _: homes)     # noqa: E731
            words = "Qwen 3 0.6B short-chat on the CPU (llama.cpp and LiteRT-LM)"
            self.assertEqual(whole(os.path.join(tmp, "gone.cells"), two), [([lla, lit], [lit], words)])
            self.assertEqual(whole(one, two), [([lit], [lit], "")], "the first that holds the row is its home, and there it is alone")
            self.assertEqual(whole(), [([lit], [lit], "")])
            self.assertEqual(sbs.whole_sets([lit, lla], lambda _: [two]), [([lla, lit], [lit, lla], words)], "both are due: once")
            said = []
            with mock.patch.object(sbs, "_names", side_effect=ImportError("no names")):
                self.assertEqual(sbs.whole_sets([lit], lambda _: [two], None, said.append), [([lit], [lit], "")])
            self.assertIn("measured again alone, what it is compared with is not known (ImportError: no names)", said[0])


class Frame(unittest.TestCase):
    """A phone whose list a has the rows of `home`, on a night after Monday's."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="side-by-side-")
        self.addCleanup(tmp.cleanup)
        self.nb = nb = bench.NightBench(tmp.name, dj, "pairs")
        for model, file in FILES.items():
            nb.hub[model, file] = nb.blob(file, 0.5)
        self.home(row(QWEN[0]), row(QWEN[1]), row(GEMMA[0]), row(GEMMA[1], LONG))
        with open(nb.anchors) as fh, open(nb.whole, "a") as whole:      # the whole set has the anchor row too, as the real one
            whole.write(fh.read())
        self.gone = set()       # the tools that are not on the phone

    def home(self, *rows):
        with open(self.nb.a, "w") as fh:
            fh.write("".join(f"{r}\n" for r in rows))
        self.nb.stage(self.nb.anchors, self.nb.a)

    def fire(self, now=TUESDAY, ran=("a", "b", "x"), line=True, **gate):
        """The own firing at `now` after list a left these rows on Monday, with the lists `ran` measured -> {"rerun" or "once" (due
        once more): (its rows, whether its re-runs are off, SESSION.json, the lines of its list)}. Without `line`: a sitting that does not
        wait in the phone's line, as one by hand."""
        nb, at, seen, sessions = self.nb, MONDAY.astimezone(), {}, {}
        cells = {f"results/raw/{MONDAY:%F}-dashboard-v1-nb-{tag}-android": f for tag, f in (("a", nb.a), ("b", nb.b), ("x", nb.x)) if tag in ran}
        rows = [{"campaign": c, "platform": "android", "device": "NB", "engine_version": "v1", "timestamp": (
            at + datetime.timedelta(hours=1)).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")} for c in cells]

        def run(cells_file, platform, camp, env, *a, **k):
            with open(os.path.join(nb.base, cells_file)) as fh:
                text = fh.read().splitlines()
            seen[os.path.basename(cells_file)] = [ln for ln in text if not ln.startswith("#") and "anchor=1" not in ln], env.get("GATE_RETRY") == "0", camp, text
            return nb.run(cells_file, platform, camp, env, *a, **k)
        stages = functools.partial(dj.hold_eta.plan_stages, root=nb.base)       # it counts the rows of the made-up checkout
        with mock.patch.object(dj.hold_eta, "plan_stages", stages):
            self.code, self.made, self.words = (nb.fire if line else lambda *a, **k: (*nb.sit(*a, own=False, **k), []))(
                now, load_rows=lambda path=None: rows, load_session_cells=lambda: cells, load_session_gate=lambda: {next(iter(cells)): gate},
                load_admission=lambda: dict.fromkeys(cells, True),
                android_side_builds_missing=lambda serial, files, mine=False, dev=None: {
                    f: found for f in files if (found := {t: "" for t in dj.side_build_tools(f, dev) if t in self.gone})},
                week_reruns=lambda s, k, d, left, date, _made=dj.week_reruns: _made(s, k, d, left, f"{now:%F}"),     # the job asks the real day
                **({} if line else {"hold_acquire": lambda schedule, dev, line=None: None}),
                run_matrix=run, write_session=lambda rel, d: sessions.update({os.path.basename(rel): d}))
        self.said = nb.said.getvalue()
        return {"once" if "-once" in name else "rerun": (mine, off, next((d for n, d in sessions.items() if n.startswith(camp)), {}), text)
                for name, (mine, off, camp, text) in seen.items() if name.startswith("rerun-")}


class Night(Frame):
    """The week's lists have run; some rows of list a are due again."""

    def test_the_other_engine_comes_along(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        for due, other in ((lit, lla), (lla, lit)):
            with self.subTest(due):
                got = self.fire(deferred=[due])
                self.assertEqual(list(got), ["rerun"])
                mine, off, session, text = got["rerun"]
                self.assertEqual((mine, off), ([lit, lla], True), "both, in the order of the home list, and no block re-run of one of them")
                self.assertEqual((session["carries"], session["along"]), ([due], [other]))
                self.assertIn("# measured together again: Qwen 3 0.6B short-chat on the CPU (LiteRT-LM and llama.cpp)", text)
                self.assertIn("anchor=1", next(ln for ln in text if not ln.startswith("#")), "the anchor row first, as ever")
                self.assertIn("the week's plan: 1 cell left open earlier this week (a gate re-run release_by deferred, a row without a number)", self.said)
                self.assertIn("; 1 more, because they are compared with one of these", self.said)

    def test_a_row_that_stands_alone_at_home_stays_alone(self):
        lone = row(GEMMA[0])
        mine, off, session, text = self.fire(deferred=[lone])["rerun"]
        self.assertEqual((mine, off, session["carries"], "along" in session), ([lone], False, [lone], False))
        self.assertFalse([ln for ln in text if "together" in ln])

    def test_two_rows_of_a_set_are_measured_once(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        got = self.fire(deferred=[lla], missing=[lit, row(GEMMA[0])])
        self.assertEqual({n: (g[0], g[2]["carries"], g[2].get("along")) for n, g in got.items()},
                         {"rerun": ([lit, lla], [lla, lit], None), "once": ([row(GEMMA[0])], [row(GEMMA[0])], None)},
                         "a row that is due once more goes with the one that is due until it has a number")
        got = self.fire(missing=[lla])
        self.assertEqual({n: g[0] for n, g in got.items()}, {"once": [lit, lla]})

    def last_start(self, day, *rows, **gate):
        """The last of a night's minutes, by fives, at which a rerun list over these home rows still starts."""
        self.home(*rows)
        return max(m for m in range(300, 360, 5) if self.fire(day + datetime.timedelta(minutes=m), **gate))

    def test_no_room_for_both_waits_one_night_and_no_longer(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        alone = datetime.timedelta(minutes=self.last_start(TUESDAY, lit, deferred=[lit]))
        self.home(lit, lla)
        self.assertEqual((self.fire(TUESDAY + alone, deferred=[lit]), self.made), ({}, []), "the first night: neither runs")
        self.assertIn("would end", " ".join(self.words) + self.said)
        self.assertEqual(self.fire(WEDNESDAY, deferred=[lit])["rerun"][0], [lit, lla], "the next night has room: both")
        mine, off, session, text = self.fire(WEDNESDAY + alone, deferred=[lit])["rerun"]
        self.assertEqual((mine, off, session["carries"], "along" in session), ([lit], False, [lit], False), "no room again: the due row runs alone")
        self.assertIn(f"# no room for it tonight, and the row that is due has waited a night: that one runs alone: {lla}", text)
        self.assertIn("rerun: no room tonight for the whole list: Qwen 3 0.6B short-chat on the CPU (LiteRT-LM and llama.cpp) has waited "
                      "a night: what is due runs alone", self.said)

    def test_a_set_without_room_does_not_hold_up_the_others(self):
        """The set that waits goes out of the list whole and stays due; what is alone at home runs, as it would without the set."""
        lit, lla, lone = row(QWEN[0]), row(QWEN[1]), row(GEMMA[0])
        late = datetime.timedelta(minutes=self.last_start(TUESDAY, lone, deferred=[lone]))
        self.home(lit, lla, lone)
        mine, off, session, text = self.fire(TUESDAY + late, deferred=[lit, lone])["rerun"]
        self.assertEqual((mine, off, session["carries"], "along" in session), ([lone], False, [lone], False))
        for r in (lit, lla):
            self.assertIn(f"# no room tonight for all of its set, it waits for the next night: {r}", text)
        mine, _, session, _ = self.fire(TUESDAY, deferred=[lit, lone])["rerun"]
        self.assertEqual((mine, session["carries"], session["along"]), ([lit, lla, lone], [lit, lone], [lla]), "with room all of them")

    def test_of_two_sets_the_first_one_has_the_room(self):
        one, two = [row(QWEN[0]), row(QWEN[1])], [row(GEMMA[0]), row(GEMMA[1])]
        late = datetime.timedelta(minutes=self.last_start(TUESDAY, *one, deferred=one))
        self.home(*one, *two)
        # the second night: two rows of two sets take as long as the two of one
        for day, mine, carries in ((TUESDAY, one, [one[0]]), (WEDNESDAY, [one[0], two[0]], [one[0], two[0]])):
            with self.subTest(day):
                got, _, session, text = self.fire(day + late, deferred=[one[0], two[0]])["rerun"]
                self.assertEqual((got, session["carries"]), (mine, carries))
        self.assertEqual(self.fire(TUESDAY, deferred=[one[0], two[0]])["rerun"][0], one + two)

    def test_no_night_is_long_enough_for_both(self):
        lit, lla = row(QWEN[0], more="runs=50"), row(QWEN[1], more="runs=50")
        self.home(lit, lla)
        for line in (True, False):
            self.assertEqual(self.fire(TUESDAY, deferred=[lit], line=line), {})
            self.assertEqual(self.fire(WEDNESDAY, deferred=[lit], line=line)["rerun"][0], [lit])

    def test_no_room_at_the_end_of_a_night(self):
        """The rows that are due once more come after the week's lists, so whether there is room is only known when it is their turn."""
        lit, lla = row(QWEN[0]), row(QWEN[1])
        self.home(lit, lla)
        self.nb.stage(self.nb.b, self.nb.x)

        def an_hour():
            self.nb.clock.at += datetime.timedelta(hours=1)
            return 0
        self.nb.runs, seen = {"b": an_hour, "x": an_hour}, {}
        for day in (TUESDAY, WEDNESDAY):
            for m in (0, *range(180, 270, 5)):
                got = self.fire(day + datetime.timedelta(minutes=m), ran=("a",), missing=[lit])
                if {"b", "x"} <= set(self.made):
                    seen.setdefault(day, []).append(len(got["once"][0]) if got else 0)
        self.assertEqual({day: list(dict.fromkeys(x)) for day, x in seen.items()}, {TUESDAY: [2, 0], WEDNESDAY: [2, 1, 0]})

    def test_without_the_other_engine_the_row_runs_alone_the_same_night(self):
        gpu = [row(QWEN[0], more="backend=gpu engine-build=v1-gpu"), row(QWEN[1], more="backend=gpu engine-build=b1-gpu")]
        cpu = [row(GEMMA[0]), row(GEMMA[1])]
        self.home(*gpu, *cpu)
        self.gone = {t for c, t in dj.phone_tools(self.nb.a) if c["opts"].get("engine-build") == "b1-gpu"}
        self.assertEqual(len(self.gone), 1)
        mine, off, session, text = self.fire(deferred=[gpu[0], cpu[0]])["rerun"]
        self.assertEqual((mine, off, session["carries"], session["along"]), ([gpu[0], *cpu], True, [gpu[0], cpu[0]], [cpu[1]]))
        self.assertIn(f"# it cannot run now, the row that is due runs without it: {gpu[1]}", text)
        self.assertIn(f"it cannot run now, the row that is due runs without it: {gpu[1]}", self.said)
        mine, off, session, _ = self.fire(deferred=[gpu[0]])["rerun"]
        self.assertEqual((mine, off, "along" in session), ([gpu[0]], False, False), "alone, with its block re-run")
        mine, _, session, text = self.fire(deferred=[gpu[1], cpu[0]])["rerun"]
        self.assertEqual((mine, session["along"]), ([gpu[1], *cpu], [cpu[1]]), "the due row itself is left to the runner, which says why")
        self.assertIn(f"# the row that is due cannot run now: {gpu[0]}", text)
        self.assertEqual(self.fire(deferred=[gpu[1]]), {}, "nothing that is due can run: the list does not start")
        self.gone = set()
        self.assertEqual(self.fire(deferred=[gpu[1]])["rerun"][0], gpu)

    def test_nobody_waits_for_a_newer_release(self):
        """The pinned row of the other engine is the anchor's, so the newer release beside it is what the row is in turns with."""
        lit, new = row(QWEN[0]), row(QWEN[1], more="engine-build=b9 beside=b9")
        self.home(f"{row(QWEN[1])} anchor=1", lit, new, row(GEMMA[0]), row(GEMMA[1]))
        mine, off, session, _ = self.fire(deferred=[lit])["rerun"]
        self.assertEqual((mine, off, session["along"]), ([lit, new], True, [new]))
        self.gone = {t for c, t in dj.phone_tools(self.nb.a) if c["opts"].get("beside")}
        self.assertEqual(len(self.gone), 1)
        mine, off, session, _ = self.fire(deferred=[lit])["rerun"]
        self.assertEqual((mine, off, session["carries"]), ([lit, new], False, [lit]),
                         "without its build the row runs all the same; the runner leaves the other out, so nothing is in turns with it")
        self.assertIn("the rows of llama.cpp/b9 are left out of ", self.said)
        mine, off, _, _ = self.fire(deferred=[lit, row(GEMMA[0])])["rerun"]
        self.assertEqual((mine, off), ([lit, new, row(GEMMA[0]), row(GEMMA[1])], True), "another set of the list still is")
        self.assertEqual(self.fire(deferred=[new]), {}, "it is due alone and cannot run: the list does not start, as before")
        self.gone = set()
        self.assertEqual(self.fire(deferred=[new])["rerun"][0], [new])

    def test_nobody_waits_for_the_file_of_a_newer_release(self):
        lit, new = row(QWEN[0]), row(QWEN[1], more="engine-build=b9 beside=b9", file="Qwen3-0.6B-Q4_0.gguf")
        self.nb.hub[QWEN[1], "Qwen3-0.6B-Q4_0.gguf"] = self.nb.blob("Qwen3-0.6B-Q4_0.gguf", 0.5)
        self.home(f"{row(QWEN[1])} anchor=1", lit, new)
        del self.nb.hub[QWEN[1], "Qwen3-0.6B-Q4_0.gguf"]        # the host has no such file any more
        mine, off, session, text = self.fire(deferred=[lit])["rerun"]
        self.assertEqual((mine, off, session["carries"], "along" in session), ([lit], False, [lit], False), "the row runs, alone")
        self.assertIn(f"# it cannot run now, the row that is due runs without it: {new}", text)
        path = os.path.join(self.nb.base, "rerun-2099-01-08-nb.cells")
        with open(path, "w") as fh:
            fh.write(f"{row(QWEN[1])} anchor=1\n{lit}\n{new}\n")
        with self.nb.on(MONDAY):
            build = {t: "" for c, t in dj.phone_tools(path, self.nb.dev) if c["opts"].get("beside")}
            self.assertEqual((len(build), dj.nothing_left(path, self.nb.dev, build)), (1, False))

    def test_without_the_others_model_file_the_row_runs_alone_the_same_night(self):
        lit, lla, cpu = row(QWEN[0]), row(QWEN[1]), [row(GEMMA[0]), row(GEMMA[1])]
        self.home(lit, lla, *cpu)
        kept = self.nb.hub.pop((QWEN[1], FILES[QWEN[1]]))
        mine, off, session, _ = self.fire(deferred=[lit, cpu[1]])["rerun"]
        self.assertEqual((mine, off, session["carries"], session["along"]), ([lit, *cpu], True, [lit, cpu[1]], [cpu[0]]))
        self.assertEqual(self.fire(deferred=[lit])["rerun"][0], [lit])
        self.assertEqual(self.fire(deferred=[lla]), {}, "the due row lacks its file: nothing starts for the other one's sake")
        self.nb.hub[QWEN[1], FILES[QWEN[1]]] = kept
        self.assertEqual(self.fire(deferred=[lit])["rerun"][0], [lit, lla])

    def test_a_copy_that_nothing_may_send_now_is_not_waited_for(self):
        """At night no model goes to the phone: a list whose files are not all there does not start, for want of the other's too."""
        lit, lla = row(QWEN[0]), row(QWEN[1])
        self.home(lit, lla)
        phone, copy = self.nb.phone, next(f for f in self.nb.phone.files if f.endswith(FILES[QWEN[1]]))
        there = phone.files.pop(copy), phone.marks.pop(copy)
        mine, off, session, text = self.fire(deferred=[lit])["rerun"]
        self.assertEqual((mine, off, session["carries"], "along" in session), ([lit], False, [lit], False))
        self.assertIn(f"# its copy cannot get onto the phone now, the row that is due runs without it: {lla}", text)
        self.assertEqual(self.fire(deferred=[lla]), {}, "the due row's own copy: the list waits, as ever")
        phone.files[copy], phone.marks[copy] = there
        self.assertEqual(self.fire(deferred=[lit])["rerun"][0], [lit, lla])

    def test_the_home_is_the_list_that_left_the_row_open(self):
        """Not the first list that holds the row; and a rerun run that left it open again is no home."""
        lit, lla = row(QWEN[0]), row(QWEN[1])
        with open(self.nb.b, "w") as fh:
            fh.write(f"{lit}\n")
        now = MONDAY.astimezone()
        at = [now + datetime.timedelta(hours=h) for h in (1, 25)]
        for cells, want in (([self.nb.b], ([lit], "")), ([self.nb.a], ([lit, lla], "Qwen 3 0.6B short-chat on the CPU (LiteRT-LM and llama.cpp)")),
                            ([self.nb.a, "logs/rerun-2099-01-05-nb.cells"], ([lit, lla], "Qwen 3 0.6B short-chat on the CPU (LiteRT-LM and llama.cpp)"))):
            with self.subTest(cells), self.nb.on(MONDAY):
                sessions, names = [(at[i], f"c{i}") for i in range(len(cells))], {f"c{i}": f for i, f in enumerate(cells)}
                gate = {f"c{i}": {"deferred": [lit], "carries": [lit] * bool(i)} for i in range(len(cells))}
                left = dj.plan_left(self.nb.schedule, self.nb.dev, sessions, names, now, gate, now=at[-1])
                self.assertEqual([(texts, words) for _, _, texts, _, words, _ in dj.rerun_sets("nb", self.nb.dev, left)], [want])
                day = f"{at[len(cells) - 1]:%F}"
                self.assertEqual(left["rerun_home"], {lit: (cells[0], day)}, "the first list, the last day")
                self.assertEqual([[s[5] for s in dj.rerun_sets("nb", self.nb.dev, left, date=f"{at[len(cells) - 1] + datetime.timedelta(days=d):%F}")]
                                  for d in (0, 1, 2)], [[True], [True], [False]], "it may wait on the night after, not on the one after that")


class SecondRun(unittest.TestCase):
    """The second run for a drop in speed (regression_watch.py)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        self.write("anchors.cells", row(QWEN[1], more="anchor=1 runs=3"))

    def write(self, name, *rows):
        with open(os.path.join(self.root, name), "w") as fh:
            fh.write("".join(f"{r}\n" for r in rows))

    def entries(self, rows, token):
        return [{"id": f"r{i}", "slug": f"r{i}", "device": "nb", "identifier": "NB", "platform": token, "model": "Qwen 3 0.6B", "backend": "CPU",
                    "task": r.split()[3], "cells_file": "home.cells", "line": 1, "row": r, "red_campaign": "c", "metrics": [],
                 "created": "2099-01-05 07:10:00"} for i, r in enumerate(rows)]

    def text(self, *rows, token="android"):
        entries = self.entries(rows, token)
        text, written = watch.retake_cells_text(self.root, "anchors.cells", token, entries)
        return written[1:], [ln for ln in text.splitlines() if "together" in ln]

    def test_the_other_engine_comes_along(self):
        lit, lla = row(QWEN[0], LONG), row(QWEN[1], LONG)
        self.write("home.cells", lla, lit)
        words = "# measured together again: Qwen 3 0.6B long-context-1024-gen256 on the CPU (llama.cpp and LiteRT-LM)"
        self.assertEqual(self.text(lit), ([lla, lit], [words]))
        self.assertEqual(self.text(lit, row(GEMMA[0])), ([lla, lit, row(GEMMA[0])], [words]), "each with its own set")
        self.assertEqual(self.text(lit, lla)[0], [lla, lit], "no row twice")
        path = os.path.join(self.root, "retake-2099-01-06-nb.cells")
        for rows, came in (((lit,), [lla]), ((lla,), [lit]), ((lit, lla), []), ((lla, lit), [])):
            with open(path, "w") as fh:
                fh.write(watch.retake_cells_text(self.root, "anchors.cells", "android", self.entries(rows, "android"))[0])
            self.assertEqual(list(sbs.along(path).values()), came, "a row that is a second run itself did not only come along")
        self.write("home.cells", lit)
        self.assertEqual(self.text(lit), ([lit], []))

    def test_a_pair_stays_together_when_another_engine_comes_along(self):
        lit, lla = row(QWEN[0], LONG), row(QWEN[1], LONG) + "  # also due"
        self.write("home.cells", lit, lla)
        old = lit + " engine-build=v0.16.0 beside=v0.16.0"
        for rows in ([lit], [lit, lla], [lla, lit]):
            entries = self.entries(rows, "android")
            next(e for e in entries if e["row"] == lit)["pair"] = {"row": old, "older": "v0.16.0"}
            written = watch.retake_cells_text(self.root, "anchors.cells", "android", entries)[1]
            self.assertEqual(written[1:], [lit, old, lla if lla in rows else sbs.plain(lla)])
        self.assertEqual(self.text(lit, lla)[0], [lit, lla])

    def test_an_anchor_row_is_not_measured_twice(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        self.write("home.cells", lit, lla)
        self.assertEqual(self.text(lit), ([lit], []), "llama.cpp's row is the anchor of this sitting already")
        new = f"{lla} engine-build=b9 beside=b9"
        self.write("home.cells", f"{lla} anchor=1", lit, new)
        self.assertEqual(self.text(lit)[0], [lit, new], "the newer release in turns with it is another row")

    def test_a_computer_measures_its_row_alone(self):
        rows = [r.replace("android ", "mac ", 1) for r in (row(QWEN[0], LONG, "backend=gpu"), row(QWEN[1], LONG))]
        self.write("home.cells", *rows)
        self.assertEqual([[x.text for x in s] for s in sbs.sets(os.path.join(self.root, "home.cells"))], [rows], "there it has one beside it")
        self.write("anchors.cells", row(QWEN[1], more="anchor=1 runs=3").replace("android ", "mac ", 1))
        self.assertEqual(self.text(rows[0], token="mac"), ([rows[0]], []))

    def test_the_list_runs_without_a_block_re_run(self):
        self.write("retake-2099-01-05-nb.cells", row(QWEN[1], more="anchor=1"), row(QWEN[0], LONG), row(QWEN[1], LONG))
        self.write("retake-2099-01-06-nb.cells", row(QWEN[1], more="anchor=1"), row(QWEN[0], LONG))
        self.assertEqual([sbs.in_turns(os.path.join(self.root, f), "nb") for f in (
            "retake-2099-01-05-nb.cells", "retake-2099-01-06-nb.cells")], [True, False])


class DuePartner(Frame):
    """Both engines of a set are due. Neither waits longer for the other than for one night's room."""

    def lose(self, model):
        """Its copy is not on the phone any more."""
        phone = self.nb.phone
        for f in [f for f in phone.files if f.endswith(FILES[model])]:
            del phone.files[f], phone.marks[f]

    def test_the_one_whose_copy_is_there_runs(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        for gone, runs, other in ((QWEN[1], lit, lla), (QWEN[0], lla, lit)):
            for gate in ({"deferred": [lit, lla]}, {"deferred": [lit], "missing": [lla]}, {"deferred": [lla], "missing": [lit]}):
                with self.subTest(gone=gone, gate=gate):
                    self.home(lit, lla)
                    self.lose(gone)
                    for day in (TUESDAY, WEDNESDAY):
                        got = self.fire(day, **gate)
                        self.assertEqual([(g[0], g[2]["carries"], "along" in g[2]) for g in got.values()], [([runs], [runs], False)], "the other one stays due")
                        self.assertIn(f"# its copy cannot get onto the phone now, it stays due: {other}", next(iter(got.values()))[3])

    def test_of_several_sets_all_that_can_run_do(self):
        rows = [row(m, k) for k in (TASK, LONG) for m in (*QWEN, *GEMMA)]
        self.home(*rows)
        self.lose(QWEN[1])
        self.lose(GEMMA[0])
        mine, off, session, _ = self.fire(deferred=[rows[0], rows[1], rows[2]], missing=[rows[7]])["rerun"]
        self.assertEqual((mine, session["carries"], "along" in session), ([rows[0]], [rows[0]], False))
        self.assertEqual(self.fire(deferred=[rows[2]]), {}, "nothing that is due has its copy there")

    def test_a_row_without_a_file_on_this_host_stays_in_the_list(self):
        """The runner leaves it out and names the file, for the morning sheet; the row whose copy is only not on the phone goes out."""
        lone, lit, lla = row(GEMMA[0]), row(QWEN[0]), row(QWEN[1])
        self.home(lone, lit, lla)
        self.lose(QWEN[1])
        self.lose(GEMMA[0])
        del self.nb.hub[GEMMA[0], FILES[GEMMA[0]]]
        mine, _, session, _ = self.fire(deferred=[lone, lit, lla])["rerun"]
        self.assertEqual((mine, session["carries"]), ([lone, lit], [lone, lit]))
        copy = GEMMA[0].replace("/", "_") + "_" + FILES[GEMMA[0]]
        self.assertIn(f"rerun: not on this host, and nothing is downloaded now: {copy}: its rows stay out, the rest of the run goes on", self.said)

    def test_the_end_of_a_night(self):
        """No room for both: they wait one night together, then the first engine of the list runs, and the other stays due."""
        lit, lla = row(QWEN[0]), row(QWEN[1])
        self.home(lit)
        self.nb.stage(self.nb.a)
        late = datetime.timedelta(minutes=max(m for m in range(300, 360, 5) if self.fire(TUESDAY + datetime.timedelta(minutes=m), deferred=[lit])))
        self.home(lit, lla)
        gate = {"deferred": [lit], "missing": [lla]}
        self.assertEqual(self.fire(TUESDAY + late, **gate), {})
        mine, off, session, text = self.fire(WEDNESDAY + late, **gate)["rerun"]
        self.assertEqual((mine, off, session["carries"]), ([lit], False, [lit]))
        self.assertIn(f"# no room for it tonight, it stays due: {lla}", text)
        self.assertIn("Qwen 3 0.6B short-chat on the CPU (LiteRT-LM and llama.cpp) has waited a night: LiteRT-LM runs alone, the rest stays due", self.said)

    def test_what_cannot_run_takes_no_room(self):
        """A due row whose model file is nowhere stands first, and the night has room for one set: the other set runs. (Before 07:00:
        after it a missing file is fetched.)"""
        rows = [row(m) for m in (*QWEN, *GEMMA)]
        self.home(*rows[2:])
        self.nb.stage(self.nb.a)
        late = datetime.timedelta(minutes=max(m for m in range(240, 300, 5) if len(
            self.fire(TUESDAY + datetime.timedelta(minutes=m), deferred=[rows[2]]).get("rerun", [[]])[0]) == 2))
        self.home(*rows)
        self.lose(QWEN[1])
        del self.nb.hub[QWEN[1], FILES[QWEN[1]]]
        for due in ({"missing": [rows[1], rows[2]]}, {"deferred": [rows[1], rows[2]]}):
            for day in (TUESDAY, WEDNESDAY):
                with self.subTest(due=due, day=day):
                    ran = [r for g in self.fire(day + late, **due).values() for r in g[0]]
                    self.assertIn(rows[2], ran)
                    self.assertNotIn(rows[0], ran, "no due row of its set can run")

    def test_nobody_waits_for_a_partner_that_cannot_run(self):
        """There is room for the due row alone, and the other engine's model file is nowhere: it runs the same night, and the log says why alone."""
        lit, lla = row(GEMMA[0], more="runs=10"), row(GEMMA[1], more="runs=10")
        self.home(lit)
        self.nb.stage(self.nb.a)
        late = datetime.timedelta(minutes=max(m for m in range(240, 300, 5) if self.fire(TUESDAY + datetime.timedelta(minutes=m), deferred=[lit])))
        self.home(lit, lla)
        self.assertEqual(self.fire(TUESDAY + late, deferred=[lit]), {}, "with its file there they wait together")
        self.lose(GEMMA[1])
        del self.nb.hub[GEMMA[1], FILES[GEMMA[1]]]
        for due in ({"deferred": [lit]}, {"missing": [lit]}):
            with self.subTest(due=due):
                (mine, _, session, text), = self.fire(TUESDAY + late, **due).values()
                self.assertEqual((mine, session["carries"]), ([lit], [lit]))
                self.assertIn(f"# it cannot run now, the row that is due runs without it: {lla}", text)
                self.assertIn(f"it cannot run now, the row that is due runs without it: {lla}", self.said)
                self.assertNotIn("no room tonight for the whole list: \n", self.said + "\n")

    def test_a_list_too_long_for_a_night(self):
        """As many due rows as a night holds, then what they are compared with, and what stays out stays due."""
        rows = [row(m, k, more="runs=25") for k in (TASK, LONG) for m in (*QWEN, *GEMMA)]
        self.home(*rows)
        length = {}
        for n in range(1, len(rows) + 1):
            self.home(*[r for r in rows])
            got = self.fire(WEDNESDAY, deferred=rows[:n])
            length[n] = len(got["rerun"][0]) if got else 0
            if got:
                self.assertEqual(got["rerun"][2]["carries"], [r for r in rows[:n] if r in got["rerun"][0]])
        most = max(length.values())
        self.assertGreater(most, 1)
        self.assertLess(most, len(rows))
        self.assertEqual([length[n] for n in range(most, len(rows) + 1)], [most] * (len(rows) + 1 - most), "never fewer than fit, however many are due")
        got = self.fire(WEDNESDAY, deferred=[rows[0], *rows[4:6]])["rerun"]
        self.assertEqual([r in got[0] for r in (rows[0], rows[4], rows[5])].count(True), min(3, most), "the due rows before what came along")


class Evening(Frame):
    """What the evening step sends for a list of rows that are due again: what only comes along keeps no due row from its copy."""

    def send(self, free, home, there=(), fail=(), night=TUESDAY, before=datetime.timedelta(hours=5), ran=("a", "b", "x"), others=True, **gate):
        """([the files sent `before` the night], the rows that run in it). `others`: the copies of the lists that ran are still there."""
        nb = self.nb
        with open(nb.a, "w") as fh:
            fh.write("".join(f"{r}\n" for r in home))
        nb.phone = bench.FakePhone(200.0)
        nb.stage(nb.anchors, *(f for t, f in (("b", nb.b), ("x", nb.x)) if t in ran and others))
        with mock.patch.object(nb.rc, "host_copy", nb.cached):
            for c in dj.part_copies(nb.a, nb.dev):
                if any(FILES[m] in c.path for m in there):
                    nb.phone.put(c.path[len(bench.FakePhone.MODELS):], c.local)
        nb.phone.gb = free + sum(f[0] for f in nb.phone.files.values()) / 1024 / 1e6
        cells = {f"results/raw/{MONDAY:%F}-dashboard-v1-nb-{tag}-android": f for tag, f in (("a", nb.a), ("b", nb.b), ("x", nb.x)) if tag in ran}
        ended = (MONDAY.astimezone() + datetime.timedelta(hours=1)).astimezone(datetime.timezone.utc)
        rows = [{"campaign": c, "platform": "android", "device": "NB", "engine_version": "v1", "timestamp": f"{ended:%Y-%m-%dT%H:%M:%SZ}"} for c in cells]
        real = nb.rc.push_verified

        def push(local, path, *a, **k):
            if any(FILES[m] in path for m in fail):
                raise SystemExit("broke")
            return real(local, path, *a, **k)
        with mock.patch.object(dj.hold_eta, "plan_stages", functools.partial(dj.hold_eta.plan_stages, root=nb.base)), mock.patch.object(nb.rc, "push_verified", push):
            _, sent, _ = nb.evening(night - before, load_rows=lambda path=None: rows, load_session_cells=lambda: cells, load_session_gate=lambda: {next(iter(cells)): gate},
                                    load_admission=lambda: dict.fromkeys(cells, True),
                                    week_reruns=lambda s, k, d, left, date, _made=dj.week_reruns: _made(s, k, d, left, f"{night:%F}"))
        self.evening = nb.said.getvalue()
        got = self.fire(night, ran=ran, **gate)
        return [next((m for m in FILES if n.endswith(FILES[m])), n) for n, _ in sent], [r for g in got.values() for r in g[0]]

    def setUp(self):
        super().setUp()
        for model, gb in zip(FILES, (0.5, 0.4, 2.6, 3.1)):
            self.nb.hub[model, FILES[model]] = self.nb.blob(FILES[model], gb)

    def test_the_evening_uses_the_plan_after_the_list_was_shortened(self):
        nb, builds = self.nb, dj.NightBuilds(True, None)
        args = argparse.Namespace(no_retake=True, dry_run=True)
        plans = []

        def plan(schedule, key, dev, args, info, *a, **k):
            s = original(schedule, key, dev, args, info, *a, **k)
            plans.append(s)
            info["beside_rest"] = {nb.a: {"llama.cpp/b99999": dj.beside_guard.NO_WEEK}} if len(plans) == 1 else {}
            s.unmeasured = lambda n=len(plans): f"estimate of plan {n}"
            return s
        original = dj.planned_sitting
        with nb.on(MONDAY, planned_sitting=plan, make_room=lambda *a, **k: True):
            dj.night_runs(nb.schedule, "nb", nb.dev, args, MONDAY, builds)
        self.assertIn("estimate of plan 2", nb.said.getvalue())
        self.assertEqual(builds.rest[nb.a], set())

    def test_a_night_can_run_the_due_row_without_its_partners_copy(self):
        nb, due = self.nb, row(QWEN[0])
        copy = next(f for f in nb.phone.files if f.endswith(FILES[QWEN[1]]))
        del nb.phone.files[copy], nb.phone.marks[copy]
        with nb.on(TUESDAY, flat_server_missing=lambda *a: None):
            files = dj.week_reruns(nb.schedule, "nb", nb.dev, {"rerun": [due]}, f"{TUESDAY:%F}")
            part = dj.Part(next(iter(files)), 0.0, "rerun", dj.RERUN)
            self.assertEqual(dj.came_along(part.cells), [row(QWEN[1])])
            self.assertIsNone(dj.nothing_tonight(nb.schedule, "nb", nb.dev, argparse.Namespace(), [(part, 0.0)], TUESDAY, dj.NightBuilds(True, None)))

    def test_no_room_for_both(self):
        lit, lla = row(GEMMA[0]), row(GEMMA[1])
        for due, model in ((lla, GEMMA[1]), (lit, GEMMA[0])):
            with self.subTest(due):
                self.assertEqual(self.send(4.5, [lit, lla], deferred=[due]), ([model], [due]))
        self.assertEqual(self.send(4.5, [lit, lla], (GEMMA[0],), deferred=[lla]), ([GEMMA[1]], [lit, lla]), "one is there already")
        self.assertEqual(self.send(60, [lit, lla], deferred=[lla]), ([GEMMA[1], GEMMA[0]], [lit, lla]), "with room both, the due one's first")

    def test_the_others_send_fails(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        self.assertEqual(self.send(60, [lit, lla], fail=[QWEN[0]], deferred=[lla]), ([QWEN[1]], [lla]))
        self.assertEqual(self.send(60, [lit, lla], fail=[QWEN[0]], deferred=[lit, lla]), ([QWEN[1]], [lla]), "a due one too: the other runs")
        self.assertEqual(self.send(60, [lit, lla], fail=[QWEN[1]], deferred=[lla]), ([], []), "the due row's own")
        del self.nb.hub[QWEN[1], FILES[QWEN[1]]]
        self.assertEqual(self.send(60, [lit, lla], fail=[QWEN[0]], deferred=[lit, lla]), ([], []))
        self.assertIn("rerun: not sent ahead any more this evening: ", self.evening, "the send that failed is told, not only the file that is not here")

    def test_no_time_for_both(self):
        lit, lla = row(GEMMA[0]), row(GEMMA[1])
        with mock.patch.object(dj, "send_pace", lambda key: 1e6):       # 3.1 GB in 52 minutes, 2.6 GB in 44
            self.assertEqual(self.send(60, [lit, lla], before=datetime.timedelta(minutes=80), deferred=[lla]), ([GEMMA[1]], [lla]))
            self.assertIn("rerun: no time left to send it before 01:50: android litert-lm", self.evening)

    def test_a_night_too_short_for_both(self):
        """Nothing is sent for what the night will leave out: on the first evening the set waits, on the second the due row's file goes."""
        lit, lla = row(GEMMA[0], more="runs=50"), row(GEMMA[1], more="runs=50")
        self.assertEqual(self.send(60, [lit, lla], deferred=[lla]), ([], []))
        self.assertEqual(self.send(60, [lit, lla], night=WEDNESDAY, deferred=[lla]), ([GEMMA[1]], [lla]))

    def test_it_goes_after_the_files_of_the_other_lists_and_takes_no_room_from_them(self):
        """Two lists, two sets: the second list's due row gets its copy before anything that only comes along."""
        rows = [row(GEMMA[0]), row(GEMMA[1]), row(QWEN[0]), row(QWEN[1])]
        gate = {"deferred": [rows[0]], "missing": [rows[3]]}
        self.assertEqual(self.send(60, rows, **gate)[0], [GEMMA[0], QWEN[1], GEMMA[1], QWEN[0]])
        sent, ran = self.send(5.2, rows, **gate)
        self.assertEqual(sent[:2], [GEMMA[0], QWEN[1]])
        self.assertNotIn(GEMMA[1], sent)
        self.assertLessEqual({rows[0], rows[3]}, set(ran))
        self.assertIn("rerun: no room on the phone for it beside rerun-once: android llama.cpp unsloth/gemma-4-E2B-it-GGUF", self.evening)

    def test_a_copy_there_for_what_comes_along_makes_way(self):
        """The rows of the first list are all there; the due row of the second one needs the room that one of them has for nothing but company."""
        rows = [row(GEMMA[0]), row(GEMMA[1]), row(QWEN[1])]
        gate = {"deferred": [rows[0]], "missing": [rows[2]]}
        sent, ran = self.send(3, rows, there=GEMMA, others=False, **gate)
        self.assertEqual((sent, ran), ([QWEN[1]], [rows[0], rows[2]]))
        self.assertIn("rerun: no room on the phone for it beside rerun-once: android llama.cpp unsloth/gemma-4-E2B-it-GGUF", self.evening)
        # the same with the due row in the first list and the copy in the second
        rows = [row(GEMMA[1]), row(QWEN[0]), row(QWEN[1])]
        self.assertEqual(self.send(3.8, rows, there=QWEN[1:], others=False, deferred=[rows[0]], missing=[rows[1]]), ([GEMMA[1]], [rows[0]]))
        self.assertIn("rerun-once: no room on the phone for it beside rerun: android llama.cpp unsloth/Qwen3-0.6B-GGUF", self.evening)
        # where it does not help, the list stays as it was: 3.1 GB with no more than 2.5 that can go
        rows = [row(GEMMA[0]), row(QWEN[0]), row(QWEN[1]), row(GEMMA[1])]
        self.nb.hub[QWEN[0], FILES[QWEN[0]]] = self.nb.blob(FILES[QWEN[0]], 0.1)
        with mock.patch.object(dj, "evening_spare", lambda *a: []):
            sent, ran = self.send(3, rows, there=QWEN, others=False, deferred=[rows[1]], missing=[rows[3]])
        self.assertEqual((sent, ran), ([], [rows[1], rows[2]]))
        self.assertNotIn("beside rerun-once", self.evening)

    def test_what_only_comes_along_makes_way_before_a_newer_release_does(self):
        """Both could give a list its room: a newer release keeps its rows where the copy that nobody waits for is enough."""
        rows, asked = [row(GEMMA[0]), row(GEMMA[1]), row(QWEN[0]), row(QWEN[1])], []

        def leave(builds, cells_file, dev, why):
            asked.append(why)
            return False

        def aside(cells_file, dev, phone, why, bad=(), _real=dj.step_aside):
            asked.append(why)
            return _real(cells_file, dev, phone, why, bad)
        with mock.patch.object(dj.NightBuilds, "leave", leave), mock.patch.object(dj, "step_aside", aside):
            self.send(5.2, rows, deferred=[rows[0]], missing=[rows[3]])
        self.assertIn("no room on the phone for it beside rerun-once", asked)
        self.assertNotIn("no room for rerun-once beside it and its weight caches", asked)

    def test_a_list_keeps_its_own_newer_release_before_an_optional_copy(self):
        nb, due = self.nb, row(GEMMA[0])
        self.home(due, row(GEMMA[1]))
        copy = next(f for f in nb.phone.files if f.endswith(FILES[GEMMA[1]]))
        del nb.phone.files[copy], nb.phone.marks[copy]
        with open(nb.x, "a") as fh:
            fh.write("android litert-lm m/x1 short-chat backend=cpu file=x1.litertlm engine-build=v9.1.0 beside=v9.1.0\n")
        nb.stage(nb.x)
        now = TUESDAY - datetime.timedelta(hours=4)
        with nb.on(now):
            files = dj.week_reruns(nb.schedule, "nb", nb.dev, {"rerun": [due]}, f"{TUESDAY:%F}")
            again, extra = dj.Part(next(iter(files)), 0.0, "rerun", dj.RERUN), dj.Part(nb.x, 2.0, "x", dj.EXTRA)
            builds, phone = dj.NightBuilds(True, None), dj.PhoneNow(nb.dev)

            def plan(free, *parts):
                runs = [(p, 0.0) for p in (again, *parts)]
                return dj.evening_next(nb.schedule, "nb", nb.dev, runs, None, builds, dj.PhoneNow(nb.dev, free=free),
                                       TUESDAY, TUESDAY, now=now)[2]

            # When neither is enough for a list, both stay, even if the newer release was in that list itself.
            for before, file in (([extra], nb.b), ([], nb.x)):
                self.assertEqual(plan(10.0, *before, dj.Part(file, 20.0, "large", dj.WHOLE)), [again, *before])
                self.assertFalse(builds.without(nb.x))
                self.assertEqual(dj.came_along(again.cells), [row(GEMMA[1])])
            # Either the second engine's copy or the new release's cache fits, but not both.
            free = sum(dj.part_takes(nb.schedule, nb.dev, p, phone)[1] for p in (again, extra)) - 0.5
            self.assertEqual(plan(free, extra), [again, extra])
            self.assertFalse(builds.without(nb.x))
            self.assertEqual(dj.came_along(again.cells), [])

    def test_nothing_makes_way_for_a_repeat(self):
        """A repeat is an extra run: it waits, and the row that is due keeps the one it is compared with."""
        rows, real = [row(GEMMA[0]), row(GEMMA[1])], dj.night_runs
        path = os.path.join(self.nb.base, "repeat-2099-01-06-nb.cells")
        with open(path, "w") as fh:
            fh.write(f"{row(QWEN[0])}\n")
        self.assertEqual(self.send(8.5, rows, deferred=rows[:1])[1], rows, "both run without a repeat")
        with (mock.patch.object(dj, "night_runs", lambda *a, **k: [*real(*a, **k), (dj.Part(path, 0.0, "extra", dj.REPEAT), 1200.0, 900.0)]),
              mock.patch.object(dj.NightBuilds, "pairs_lost", lambda *a, **k: "")):
            sent, ran = self.send(8.5, rows, deferred=rows[:1])
        self.assertEqual(ran, rows)
        self.assertNotIn(QWEN[0], sent)
        self.assertIn("extra: not sent ahead", self.evening)

    def test_a_due_row_without_a_file_on_this_host_takes_no_room(self):
        lit, lla = row(GEMMA[0]), row(GEMMA[1])
        del self.nb.hub[GEMMA[1], FILES[GEMMA[1]]]
        self.assertEqual(self.send(4.5, [lit, lla], deferred=[lit, lla]), ([GEMMA[0]], [lit]))


class SecondRunAtNight(Frame):
    """The same through the job: the sitting of a phone's pending second run."""

    def second(self, now, more=(), first=None):
        """The own firing at `now` with a second run of `first` (default: LiteRT-LM's row) pending since Monday morning, and with one of each of `more` ([(when, row)])
        -> (the rows of its list, whether it is still pending)."""
        nb, lit, seen, state = self.nb, first or row(QWEN[0]), [], {"retakes": []}
        path = os.path.join(nb.base, "retakes.json")
        for i, (at, r) in enumerate([(MONDAY + datetime.timedelta(hours=5), lit), *more]):
            nb.retake(at, r)
            with open(path) as fh:
                entry = json.load(fh)["retakes"][0]
            state["retakes"].append(dict(entry, cells_file=os.path.basename(nb.a), id=f"r{i}", slug=f"r{i}", task=r.split()[3], arm=r.split()[1]))
        with open(path, "w") as fh:
            json.dump(state, fh)

        def run(cells_file, *a, **k):
            if os.path.basename(cells_file).startswith("retake-"):
                with open(os.path.join(nb.base, cells_file)) as fh:
                    seen[:] = [ln for ln in fh.read().splitlines() if not ln.startswith("#") and "anchor=1" not in ln]
            return nb.run(cells_file, *a, **k)
        with mock.patch.object(dj.hold_eta, "plan_stages", functools.partial(dj.hold_eta.plan_stages, root=nb.base)):
            nb.fire(now, no_retake=False, run_matrix=run)
        return list(seen), "pending" in nb.retakes()

    def test_it_waits_one_night_for_room(self):
        self.home(row(QWEN[0]), row(QWEN[1]))
        ends = {}
        for day in (TUESDAY, WEDNESDAY):
            for m in (0, *range(300, 360, 5)):
                rows, pending = self.second(day + datetime.timedelta(minutes=m))
                ends.setdefault(day, []).append(len(rows) if rows else "pending" if pending else "gone")
        self.assertEqual({day: list(dict.fromkeys(x)) for day, x in ends.items()}, {TUESDAY: [2, "pending"], WEDNESDAY: [2, 1, "pending"]},
                         "with room both; without it, it stays pending on the first night and runs alone on the second")

    def test_a_new_one_holds_up_none_that_has_waited(self):
        """One sitting for all: when one of its sets has waited a night, none waits any more."""
        rows = [row(QWEN[0]), row(QWEN[1]), row(GEMMA[0]), row(GEMMA[1])]
        self.home(*rows)
        new = [(TUESDAY + datetime.timedelta(hours=5), rows[2])]
        got = [self.second(WEDNESDAY + datetime.timedelta(minutes=m), new)[0] for m in (0, *range(260, 360, 5))]
        self.assertEqual(list(dict.fromkeys(map(tuple, got))), [tuple(rows), tuple(rows[:3]), (rows[0], rows[2]), ()])

    def test_without_the_others_model_file_it_runs_alone_the_same_night(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        self.home(lit, lla)
        self.assertEqual(self.second(TUESDAY)[0], [lit, lla])
        del self.nb.hub[QWEN[1], FILES[QWEN[1]]]
        self.assertEqual(self.second(TUESDAY)[0], [lit])

    def test_it_waits_for_no_partner_that_cannot_run(self):
        """In a night that has room for one of them, before 07:00 (after it a missing file is fetched)."""
        lit, lla = row(QWEN[0], more="runs=10"), row(QWEN[1], more="runs=10")
        self.home(lit, lla)
        with_both = {m: self.second(TUESDAY + datetime.timedelta(minutes=m), first=lit)[0] for m in range(240, 300, 5)}
        short = [m for m, rows in with_both.items() if not rows]
        self.assertTrue(short, "there it waits for the next night")
        del self.nb.hub[QWEN[1], FILES[QWEN[1]]]
        self.assertEqual(self.second(TUESDAY + datetime.timedelta(minutes=short[0]), first=lit), ([lit], False))


class Judged(unittest.TestCase):
    """What came along says nothing about the row that was due."""

    def test_a_second_run_is_judged_by_its_own_rows(self):
        lit, lla = row(QWEN[0]), row(QWEN[1])
        made = {"phase": "payload", "campaign": "c", "cells_expected": 3, "cells_with_records": 2}
        judged = lambda **more: dj.retake_result(dj.EXIT_OK, "ok", [{**made, **more}])[0]       # noqa: E731
        self.assertEqual(judged(), dj.EXIT_ABORTED)
        self.assertEqual(judged(along=[lla], along_lost=[lla]), dj.EXIT_OK)
        self.assertEqual(judged(along=[lla]), dj.EXIT_ABORTED, "the row that is missing is its own")
        for r, want in ((lla, dj.EXIT_OK), (lit, dj.EXIT_BUSY)):
            entry = dj.not_run.entry(r, r, dj.not_run.NO_TOOL, "not there")
            self.assertEqual(judged(along=[lla], along_lost=[lla], not_run=[entry]), want)


if __name__ == "__main__":
    unittest.main()

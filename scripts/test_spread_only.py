#!/usr/bin/env python3
"""A list that says of itself "# only for the spread: <why>" (scripts/list_copy.py): it runs, its records are published, and no table takes a
number from them. No phone: the job's own night on the made-up phone of test_beside_nights.py, whose runs are the phone runner's own; the
tables are made from made-up records.

  python3 scripts/test_spread_only.py
"""
import contextlib
import csv
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "android", "bench"), os.path.join(ROOT, "scripts", "history_page")]
import build_summary  # noqa: E402
import dashboard_job as dj  # noqa: E402
import dashboard_post  # noqa: E402
import held_rows  # noqa: E402
import held_rows_selftest as posts  # noqa: E402
import list_copy  # noqa: E402
import night_report  # noqa: E402
import records  # noqa: E402
import repeat_moved  # noqa: E402
import session_check  # noqa: E402
import test_beside_nights as nights  # noqa: E402

REAL = {name: getattr(dj, name) for name in ("load_session_cells", "load_session_gate")}
WHY = "one version beside itself"
MARK = f"# only for the spread: {WHY}\n"
SAID = f"only for the spread by chance: {WHY}"
DAY, NEXT = "2026-12-01", "2026-12-02"


def a_folder(case):
    tmp = tempfile.TemporaryDirectory(prefix="spread-only-")
    case.addCleanup(tmp.cleanup)
    return tmp.name


class Words(unittest.TestCase):
    def setUp(self):
        self.root = a_folder(self)
        self.folder = os.path.join(self.root, "results", "raw", "a")
        os.makedirs(self.folder)

    def lay(self, *lines, name="matrices/a.cells"):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        list_copy.lay(path, self.folder, self.root, more=True)
        path = os.path.join(self.folder, list_copy.SPREAD)
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_the_words_go_beside_the_records_whatever_the_lists_name_and_place(self):
        row = "android litert-lm m/A short-chat"
        for name in ("matrices/a.cells", "somewhere/b.cells"):
            for lines, want in (((row,), None), (("# a list only for the spread", row), None), ((f"{row}   # only for the spread: no", ), None),
                                (("# only for the spread:", row), None), (("# rows", MARK.strip(), row), WHY + "\n"),
                                (("#only for the spread:   two  words  ", row), "two  words\n")):
                with self.subTest(name=name, lines=lines):
                    if os.path.exists(os.path.join(self.folder, list_copy.SPREAD)):
                        os.remove(os.path.join(self.folder, list_copy.SPREAD))
                    self.assertEqual(self.lay(*lines, name=name), want)

    def test_a_run_whose_words_cannot_be_kept_does_not_start(self):
        os.mkdir(os.path.join(self.folder, list_copy.SPREAD))
        with self.assertRaises(OSError):
            self.lay(MARK.strip(), "android litert-lm m/A short-chat")

    def test_a_second_run_into_the_same_folder_does_not_take_them_away(self):
        self.lay(MARK.strip(), "android litert-lm m/A short-chat")
        self.assertEqual(self.lay("android litert-lm m/B short-chat"), WHY + "\n")

    def test_the_lists_of_one_version_beside_itself_say_so(self):
        folder = os.path.join(ROOT, "matrices")
        self.assertEqual([n for n in sorted(os.listdir(folder)) if "selfpairs" in n and not list_copy.spread_words(os.path.join(folder, n))], [])


class Night(nights.Bench):
    """List b is the marked one."""

    def setUp(self):
        super().setUp()
        with open(self.b) as fh:
            rows = fh.read()
        with open(self.b, "w") as fh:
            fh.write("# two lines\n" + MARK + rows)
        self.raw = os.path.join(self.nb.base, "results", "raw")

    def sessions(self):
        """{the list: its payload run's SESSION.json}"""
        out = {}
        for name in sorted(os.listdir(self.raw)):
            s = dj.read_session_json(f"results/raw/{name}")
            if s.get("phase") == "payload":
                out[os.path.basename(s["cells"])[len("night-android-"):-len(".cells")]] = {**s, "folder": os.path.join(self.raw, name)}
        return out

    def left(self, at):        # `at`: a local time without a zone, as the made-up nights have it
        """The lists of the week that are still due, and the rows that are due again."""
        with self.nb.on(at, **REAL):
            seen = [{"campaign": s["campaign"], "platform": "android", "device": "NB", "timestamp": "2099-01-05T03:00:00Z"} for s in self.sessions().values()]
            admitted = {s["campaign"]: s["admitted"] for s in self.sessions().values()}
            sessions = dj.device_sessions(self.nb.schedule, seen, admitted)["nb"]
            gate = dj.load_session_gate()
            left = dj.plan_left(self.nb.schedule, self.nb.dev, sessions, dj.load_session_cells(), dj.week_start(at.astimezone()), gate)
        lists, halves = {self.a: "a", self.b: "b", self.x: "x"}, [self.a, self.b] if left["set"] == "whole" else left["set"] or []
        return sorted(lists[f] for f in [*halves, *left["extras"]]), left.get("rerun")

    def test_the_run_is_done_for_the_week_and_is_in_no_table(self):
        self.assertEqual(self.night(), (dj.EXIT_OK, "ok"))
        with mock.patch.object(dj, "ROOT", self.nb.base):
            got = self.sessions()
            self.assertEqual([dj.came_whole(s["campaign"]) for s in got.values()], [True] * 3)
        self.assertEqual({k: (s["admitted"], s["reason"], s.get("spread_only")) for k, s in got.items()},
                         {"a": (True, "nominal", None), "b": (False, SAID, WHY), "x": (True, "nominal", None)})
        self.assertEqual([k for k, s in got.items() if os.path.exists(os.path.join(s["folder"], list_copy.SPREAD))], ["b"])
        self.assertEqual(self.left(nights.MONDAY + datetime.timedelta(days=1)), ([], None))

    def test_a_row_of_it_is_due_with_its_list_alone(self):
        """Measured again in a list of its own, without the mark, it would be in the tables."""
        asked = {}

        def lacking(rel, cells, *rest):
            asked[cells] = rest[4]
            return [dj.not_run.entry(f"a row of {os.path.basename(cells)}", "a row", "no-number", "no number")] if rest[4] or cells == self.b else []
        self.night(rows_not_run=lacking)
        self.assertEqual({k: asked[k] for k in (self.a, self.b, self.x)}, {self.a: True, self.b: False, self.x: True})
        lists, rerun = self.left(nights.MONDAY + datetime.timedelta(days=1))
        self.assertEqual(lists, [])
        self.assertEqual([k for k in "abx" if f"night-android-{k}.cells" in json.dumps(rerun)], ["a", "x"], rerun)

    def test_it_keeps_both_lines_or_does_not_run(self):
        """The second line is what the night is for: it gives way to no list, and for no room."""
        with mock.patch.object(dj, "ROOT", self.nb.base):
            builds = dj.NightBuilds(True, None)
            self.assertEqual([builds.leave(f, self.nb.dev, "no room") for f in (self.a, self.b)], [True, False])
            state = lambda *a: dj.PartState(dj.RUNS if a[-1] else dj.NO_SPACE, "", [])      # room without the lines beside alone
            with mock.patch.object(dj, "part_state_without", state):
                self.assertEqual([dj.part_state(None, "nb", self.nb.dev, None, {}, dj.Part(f, 0.0, "x", dj.EXTRA)).word for f in (self.a, self.b)], [dj.RUNS, dj.NO_SPACE])
            for has in (lambda f: dj.beside_tags(f, "nb"), lambda f: dj.owes_release(self.nb.schedule, "nb", self.nb.dev, f, (), None)):
                self.assertEqual([has(f) for f in (self.a, self.b)], [{nights.NEW}, set()], "its second line is no newer release")
            lines = lambda: {os.path.basename(f) for f, *_ in repeat_moved.lines_of(dj, self.nb.schedule, self.nb.dev)}
            self.assertEqual({os.path.basename(f) for f in (self.a, self.b)} & lines(), {os.path.basename(self.a)})

    def test_the_time_of_both_lines_is_needed_even_when_the_night_is_short(self):
        nb = self.nb
        runs = [("matrix", nb.anchors, "anchor"), ("matrix", self.b, "b")]
        with nb.on(nights.MONDAY):
            stages = dj.hold_eta.plan_stages(runs, nb.dev, "nb", nb.lengths, root=nb.base)
            s = dj.hold_eta.Sitting(stages, nb.lengths)
            both = dj.first_need(s, self.b)
            self.assertEqual(dj.pinned_need(s, self.b), both)
            info = {}
            dj.beside_too_long(s, both[1] - 1, info)
            self.assertNotIn(self.b, info.get("beside_no_time", {}))
            self.assertEqual(dj.first_need(s, self.b), both)

    def test_no_file_is_sent_ahead_for_it_when_its_second_line_cannot_run(self):
        """The night does not start it then (part_state): what is sent takes room and time from the lists that run."""
        now, said = nights.MONDAY.replace(hour=1), {}
        with self.nb.on(now):
            self.nb.phone.gb = 200.0
            for f in (self.a, self.b):
                builds = dj.NightBuilds(True, now, {f"litert-lm/{nights.NEW}": {}})
                _, words, plan, _ = dj.evening_next(self.nb.schedule, "nb", self.nb.dev, [(dj.Part(f, 0.0, "x", dj.EXTRA), 0.0)], None, builds,
                                                    dj.PhoneNow(self.nb.dev), now.replace(hour=2), now.replace(hour=5), now=now)
                said[f] = "left out for what it did before" in words.get("x", ""), bool(plan)
        self.assertEqual([said[f] for f in (self.a, self.b)], [(False, True), (True, False)])

    def test_its_session_names_no_newer_release(self):
        """The morning check would tell of the version that is pinned as of a new one."""
        rows = [{"campaign": "c", "device": "NB", "runtime": "x", "model_id": "m", "task": "t", "source": "s"}]
        with mock.patch.object(dj, "ROOT", self.nb.base), mock.patch.object(dj, "sitting_rows", lambda _, *, first_launches: [] if first_launches else rows), \
                mock.patch.object(dj, "beside_cell_of", lambda cells, *_: next(c for c in cells if c["opts"].get("beside"))):
            got = [dj.measured_releases("c", f, "NB") for f in (self.a, self.b)]
        self.assertEqual(got, [[nights.NEW], []])

    def test_without_a_good_anchor_it_is_refused_like_any_other(self):
        admit = lambda schedule, dev, rel, *a, **k: (not rel.endswith("-b-android"), "anchor-collapse", {"anchors": []})
        with mock.patch.object(self.nb, "on", lambda now, _on=self.nb.on, **p: _on(now, **{**p, "admit": admit})):
            self.night()
        with mock.patch.object(dj, "ROOT", self.nb.base):
            got = self.sessions()
        self.assertEqual({k: (s["admitted"], s["reason"], s.get("spread_only")) for k, s in got.items() if k == "b"},
                         {"b": (False, "anchor-collapse", None)})
        self.assertEqual(self.left(nights.MONDAY + datetime.timedelta(days=1))[0], ["b"])


class Tables(unittest.TestCase):
    """Two nights of one phone, the second one of a marked list and 20 % faster."""

    def setUp(self):
        self.top = os.path.join(a_folder(self), "bench")
        self.first = posts.sitting(self.top, DAY)

    def second(self, marked=True, **over):
        dirs = posts.sitting(self.top, NEXT, {**{r: 120.0 for r in posts.ALL}, **{(r, posts.NEW): 120.0 for r in posts.ALL}}, **over)
        if marked:
            posts.write(os.path.join(self.top, dirs[1], list_copy.SPREAD), WHY + "\n")
            posts.session(self.top, os.path.basename(dirs[1]), NEXT, "payload", **dj.spread_session(True, "ok", WHY))
        return dirs

    def tables(self):
        """The bytes of the summary and the dashboard, and what the page reads of the records, without the anchor phase's."""
        out = os.path.join(self.top, "results", "summary")
        raw = os.path.join(self.top, "results", "raw")
        with mock.patch.object(build_summary, "ROOT", self.top):
            build_summary.build_device(raw_dirs=[raw], out_dir=out)
        with open(os.path.join(out, "device-runs.csv")) as fh:
            rows = [r for r in csv.DictReader(fh) if "-anchor-" not in r["campaign"]]
        folder = records.read(os.path.join(self.top, "results"))
        return rows, [r for r in folder.rows if "-anchor-" not in r["campaign"]], \
            {k: v for k, v in folder.sessions.items() if "-anchor-" not in k}, folder.rejected, folder.broken, folder.unusable

    def test_the_tables_are_the_same_with_and_without_such_a_night(self):
        before = self.tables()
        self.assertTrue(before[0] and before[1])
        dirs = self.second()
        self.assertEqual(self.tables(), before)
        os.remove(os.path.join(self.top, dirs[1], list_copy.SPREAD))      # the records themselves would be in them
        rows, page, *_ = self.tables()
        self.assertEqual((len(rows) > len(before[0]), len(page) > len(before[1])), (True, True))

    def test_the_check_says_it_and_finds_no_fault_in_it(self):
        with open(os.path.join(self.top, self.second()[1], "SESSION.json")) as fh:
            session = json.load(fh)
        for s, want in ((session, ([], [f"in no table: {SAID}"])), ({**session, "spread_only": None}, (["not-admitted"], []))):
            rules, notes = [], []
            check = mock.MagicMock(spec=session_check.Check, kind="phone", add=lambda rule, *a: rules.append(rule), note=notes.append)
            check.left_out.return_value = 0
            session_check.Check.check_session(check, s, [])
            self.assertEqual(([r for r in rules if r == "not-admitted"], [n for n in notes if "table" in n]), want)

    def test_the_morning_report_reads_a_list_that_ran(self):
        self.second()
        got = night_report.load_sessions(datetime.datetime(2026, 11, 30), self.top)
        self.assertEqual({n: s["admitted"] for n, s in got.items()}, dict.fromkeys(got, True))
        self.assertEqual(len(got), 4)


class Post(unittest.TestCase):
    """The post step of such a night, with its real check and the real summary builder."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="spread-only-post-")
        cls.addClassCleanup(folder.cleanup)
        cls.b = b = posts.Bench(folder.name, "bench")
        with contextlib.redirect_stdout(io.StringIO()):
            code, out = b.post(posts.sitting(b.top, DAY))
        assert code == 0, out

    def night(self, day, **over):
        b, side = self.b, {(r, posts.NEW): 120.0 for r in posts.ALL}
        dirs = posts.sitting(b.top, day, {**{r: 120.0 for r in posts.ALL}, **side}, **over)
        posts.write(os.path.join(b.top, dirs[1], list_copy.SPREAD), WHY + "\n")
        with open(os.path.join(b.top, dirs[1], "SESSION.json")) as fh:
            session = json.load(fh)
        posts.write(os.path.join(b.top, dirs[1], "SESSION.json"), json.dumps({**session, **dj.spread_session(True, "ok", WHY)}, indent=1))
        return dirs, b.post(dirs)

    def test_it_is_published_and_the_summary_has_no_row_of_it(self):
        before = self.b.numbers(posts.A)
        dirs, (code, out) = self.night(NEXT)
        self.assertEqual(code, 0, out)
        tree = self.b.tree()
        self.assertEqual({f"{dirs[1]}/{list_copy.SPREAD}", f"{dirs[1]}/SESSION.json"} - tree, set())
        self.assertEqual(len([f for f in tree if f.startswith(dirs[1]) and "__beside" in f and f.endswith(".json")]), 21)
        self.assertEqual((self.b.numbers(posts.A), self.b.numbers(posts.A, posts.NEW)), (before, []))
        self.assertIn(f"; in no table: `{posts.CELLS}` ({SAID})", self.b.message())
        waits = {"dirs": [f"{DAY}-dashboard-v1-s26-again-android"], "device": "s26", "cells_file": posts.CELLS, "started": f"{DAY} 04:00:00"}
        self.assertEqual(dashboard_post.measured_since(self.b.top, waits), os.path.basename(dirs[1]))

    def test_a_row_that_stays_back_is_not_measured_again_by_itself(self):
        dirs, (code, out) = self.night("2026-12-03", text=(posts.B,))
        self.assertEqual(code, 0, out)
        held = [e for e in self.b.held() if dirs[1].endswith(e["sittings"][0]["dir"])]
        self.assertEqual([(e["status"], e["ended_why"]) for e in held], [("back", held_rows.SPREAD_WHY)], held)
        self.assertEqual(held_rows.again_rows(self.b.top), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""The name of a sitting's list in its public record and the copy of its rows (scripts/list_copy.py), and the readers that
open it. Made-up lists and records; no device, no network."""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import dashboard_job  # noqa: E402
import list_copy  # noqa: E402
import regression_watch  # noqa: E402
import session_check  # noqa: E402

ONE = "mac litert-lm example/one-1b short-chat backend=gpu file=one.litertlm"
TWO = "mac litert-lm example/two-2b short-chat backend=gpu file=two.litertlm"
PHONE = "android litert-lm example/one-1b short-chat backend=gpu file=one.litertlm"
CAMPAIGN = "results/raw/2030-01-02-dashboard-v1-example-mac"


class Tree(unittest.TestCase):
    def setUp(self):
        self.home = pathlib.Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root, self.other = self.home / "bench", self.home / "elsewhere"
        self.enterContext(mock.patch.dict(os.environ, HOME=str(self.home)))
        self.put(self.root / "matrices/week.cells", "# the week", ONE, TWO)
        self.folder = self.root / CAMPAIGN
        self.folder.mkdir(parents=True)

    def put(self, path, *lines):
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(line + "\n" for line in lines))
        return str(path)

    def lay(self, cells, **more):
        return list_copy.lay(cells, CAMPAIGN, str(self.root), **more)

    def copy(self):
        path = self.folder / "list.cells"
        return path.read_text().splitlines() if path.exists() else None


class Lay(Tree):
    def test_a_list_of_the_repository_keeps_its_path_and_has_no_copy(self):
        for cells in ("matrices/week.cells", "./matrices/week.cells", str(self.root / "matrices/week.cells"), "~/bench/matrices/week.cells"):
            self.assertEqual((self.lay(cells), self.copy()), ("matrices/week.cells", None), cells)
        self.put(self.root / "matrices/nights/one.cells", ONE)
        self.assertEqual((self.lay("matrices/nights/one.cells"), self.copy()), ("matrices/nights/one.cells", None))

    def test_another_checkouts_file_is_the_repositorys_list_while_its_rows_are_the_same(self):
        there = self.put(self.other / "matrices/week.cells", "# other words", ONE + "   # why", "", TWO)
        self.assertEqual((self.lay(there), self.copy()), ("matrices/week.cells", None))
        self.put(there, ONE)
        self.assertEqual((self.lay(there), self.copy()), (f"{CAMPAIGN}/list.cells", [ONE]))

    def test_a_list_from_outside_is_named_by_its_copy_which_has_the_rows_alone(self):
        there = self.put(self.other / "tonight.cells", "# made for one evening", ONE + "  # look again", "", TWO)
        for cells in (there, "~/elsewhere/tonight.cells"):
            self.assertEqual((self.lay(cells), self.copy()), (f"{CAMPAIGN}/list.cells", [ONE, TWO]))
        self.assertTrue((self.root / self.lay(there)).is_file())

    def test_a_list_the_job_made_keeps_its_name_and_its_rows_are_copied(self):
        self.put(self.root / "logs/dashboard-job/retake-2030-01-02-example.cells", "# generated", ONE)
        self.assertEqual(self.lay("logs/dashboard-job/retake-2030-01-02-example.cells"), "logs/dashboard-job/retake-2030-01-02-example.cells")
        self.assertEqual(self.copy(), [ONE])

    def test_the_copy_is_of_the_moment_the_sitting_began(self):
        there = self.put(self.other / "tonight.cells", ONE)
        self.lay(there, more=True)
        self.put(there, TWO)
        self.assertEqual((self.lay(there), self.copy()), (f"{CAMPAIGN}/list.cells", [ONE]))

    def test_a_second_run_into_the_same_campaign_adds_its_rows(self):
        self.lay(self.put(self.other / "first.cells", ONE), more=True)
        self.lay(self.put(self.other / "second.cells", ONE, TWO), more=True)
        self.assertEqual(self.copy(), [ONE, TWO])

    def test_a_list_that_cannot_be_copied_never_stops_a_sitting_and_shows_no_folder(self):
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            self.assertEqual(self.lay(str(self.other / "gone.cells")), "gone.cells")
            self.assertEqual(self.lay("logs/gone.cells"), "logs/gone.cells")
            there = self.put(self.other / "tonight.cells", ONE)
            self.assertEqual(list_copy.lay(there, "results/raw/none", str(self.root)), "tonight.cells")
        self.assertFalse((self.root / "results/raw/none").exists())
        self.assertNotIn(str(self.home), said.getvalue())

    def test_a_campaign_outside_the_checkout(self):
        folder = self.home / "private/run"
        folder.mkdir(parents=True)
        there = self.put(self.other / "tonight.cells", ONE)
        self.assertEqual(list_copy.lay(there, str(folder), str(self.root)), "list.cells")
        self.assertEqual((folder / "list.cells").read_text(), ONE + "\n")

    def test_the_command_reads_the_list_from_where_it_is_called(self):
        self.put(self.other / "tonight.cells", ONE)
        for cells, name in (("tonight.cells", f"{CAMPAIGN}/list.cells"), ("../bench/matrices/week.cells", "matrices/week.cells")):
            run = subprocess.run([sys.executable, str(HERE / "list_copy.py"), "--root", str(self.root), "lay", cells, str(self.folder)],
                                 cwd=self.other, capture_output=True, text=True)
            self.assertEqual((run.returncode, run.stdout, run.stderr), (0, name + "\n", ""))


class Readers(Tree):
    def record(self, cells, **more):
        (self.folder / "SESSION.json").write_text(json.dumps({"campaign": CAMPAIGN, "cells": cells, **more}))
        return json.loads((self.folder / "SESSION.json").read_text())

    def rows(self, cells):
        checker = types.SimpleNamespace(session=self.record(cells, device_key="example"), path=str(self.folder), repo=types.SimpleNamespace(top=str(self.root)))
        return session_check.Check.asked_rows(checker, [])

    def test_the_check_reads_the_copy_and_without_one_the_named_list(self):
        self.put(self.root / "logs/made.cells", ONE + " beside=v9.9.8")
        self.assertEqual([c["opts"]["beside"] for c in self.rows("logs/made.cells")[0]], ["v9.9.8"])
        self.put(self.folder / "list.cells", ONE + " beside=v9.9.9")
        self.assertEqual([c["opts"]["beside"] for c in self.rows("logs/made.cells")[0]], ["v9.9.9"])
        self.assertEqual([c["opts"]["beside"] for c in self.rows("logs/gone.cells")[0]], ["v9.9.9"])

    def test_a_retake_takes_its_row_from_the_copy_and_without_one_from_the_named_list(self):
        series = dict(platform="mac", arm="litert-lm-gpu", model_id="example/two-2b", task="short-chat", ctx=None, artifact_file="two.litertlm", source="matrices/week.cells")
        cell = next(c for c in regression_watch.load_cells(str(self.root / "matrices/week.cells")) if c["model_id"] == "example/two-2b")
        series.update(arm=cell["arm"], ctx=cell["context_tokens"])
        self.assertEqual(regression_watch.row_for(str(self.root), series, self.record("matrices/week.cells")), ("matrices/week.cells", 3, TWO))
        self.put(self.folder / "list.cells", TWO + " runs=5")
        self.assertEqual(regression_watch.row_for(str(self.root), series, self.record("logs/gone.cells")), (f"{CAMPAIGN}/list.cells", 1, TWO + " runs=5"))
        self.assertEqual(regression_watch.row_for(str(self.root), series, {}), ("matrices/week.cells", 3, TWO))


class Week(Tree):
    """scripts/dashboard_job.py: a schedule may name a list by a folder of this computer. The record does not, and the week still
    counts the sitting."""

    def session(self, cells, campaign=CAMPAIGN, **more):
        (self.root / campaign).mkdir(exist_ok=True)
        name = dashboard_job.list_name(cells, campaign, **more)
        dashboard_job.write_session(campaign, {"cells": name})
        return name

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.multiple(dashboard_job, ROOT=str(self.root), LOG_DIR=str(self.root / "logs/dashboard-job"), log=lambda *a: None))

    def test_a_list_is_known_again_by_the_schedules_own_name(self):
        there, inside = self.put(self.other / "tonight.cells", ONE), self.put(self.root / "plans/own.cells", TWO)
        self.put(self.other / "matrices/week.cells", ONE, TWO)
        lists = {"a-mac": there, "b-mac": inside, "c-mac": str(self.other / "matrices/week.cells"), "d-mac": "matrices/week.cells"}
        names = {n: self.session(cells, f"results/raw/{n}") for n, cells in lists.items()}
        self.assertEqual(names, {"a-mac": "results/raw/a-mac/list.cells", "b-mac": "plans/own.cells", "c-mac": "matrices/week.cells", "d-mac": "matrices/week.cells"})
        self.assertEqual(dashboard_job.load_session_cells(), {f"results/raw/{n}": cells for n, cells in lists.items()})
        for n in lists:
            self.assertNotIn(str(self.home), (self.root / f"results/raw/{n}/SESSION.json").read_text())

    def test_a_comparison_counts_for_no_week_and_a_lost_note_changes_nothing_in_the_record(self):
        there = self.put(self.other / "tonight.cells", ONE)
        self.assertEqual(self.session(there, week=False), f"{CAMPAIGN}/list.cells")
        self.assertEqual(dashboard_job.load_session_cells(), {CAMPAIGN: f"{CAMPAIGN}/list.cells"})
        self.assertFalse((self.root / "logs").exists())

    def test_two_sittings_of_one_list_from_outside(self):
        there = self.put(self.other / "tonight.cells", "# one evening", ONE)
        one, two = (self.session(there, f"results/raw/{n}") for n in ("a-mac", "b-mac"))
        self.put(there, TWO)
        three = self.session(there, "results/raw/c-mac")
        same = lambda a, b: list_copy.same(a, b, str(self.root))  # noqa: E731
        self.assertEqual([same(one, two), same(one, three), same(one, "matrices/week.cells"), same(None, None), same(one, None),
                          same(one, "results/raw/gone/list.cells"), same("matrices/week.cells", "matrices/week.cells")],
                         [True, False, False, True, False, False, True])


class Old(Tree):
    summary = ["campaign,runtime,model_id,task"]

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.multiple(dashboard_job, ROOT=str(self.root), SUMMARY_CSV=str(self.root / "results/summary/device-runs.csv")))

    def before(self, name, cells, platform="mac", expected=2, line="cells: {}", where="", ran=("one-1b",), **more):
        folder = self.root / "results/raw" / name
        (folder / where).mkdir(parents=True)
        (folder / "SESSION.json").write_text(json.dumps({"campaign": f"results/raw/{name}", "cells": cells, "platform": platform,
                                                         "cells_expected": expected, "note": "é", **more}, indent=1))
        (folder / where / "session_provenance.txt").write_text(f"OS 1\n{line.format(cells)}\nmodel /Users/USER/.cache/x\n")
        self.ran(name, "litert-lm-gpu" if platform == "android" else "litert-lm", *ran)
        return folder

    def ran(self, name, runtime, *models):
        """The summary's rows of a campaign: one record of each model."""
        with open(self.put(self.root / "results/summary/device-runs.csv", *self.summary, *(f"results/raw/{name},{runtime},example/{m},short-chat" for m in models))) as fh:
            self.summary = fh.read().splitlines()

    def run_old(self, *args):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = list_copy.main(["--root", str(self.root), "old", *args])
        return code, said.getvalue()

    def files(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in (self.root / "results").rglob("*") if p.is_file()}

    def test_records_of_before_name_the_copy_and_nothing_else_in_them_changes(self):
        self.put(self.other / "tonight.cells", "# for one evening", ONE, TWO)
        self.put(self.other / "phone.cells", PHONE, ONE, TWO)
        mac = self.before("a-mac", "/Users/USER/elsewhere/tonight.cells")
        phone = self.before("b-android", "~/elsewhere/phone.cells", "android", 1, "session start 2030-01-02 03:04:05 cells={} cooldown=120s", "app-path-android")
        week = self.before("c-mac", "matrices/week.cells")
        with (mac / "session_provenance.txt").open("a") as fh:      # a second run into the campaign, of a list of the repository
            fh.write("cells: matrices/week.cells\n")
        before = self.files()
        code, said = self.run_old()
        self.assertEqual((code, self.files()), (0, before))
        self.assertIn("2 to change, 0 left", said)
        code, said = self.run_old("--write")
        self.assertEqual(code, 0)
        after = self.files()
        for folder, old, rows, where in ((mac, "/Users/USER/elsewhere/tonight.cells", [ONE, TWO], ""), (phone, "~/elsewhere/phone.cells", [PHONE, ONE, TWO], "app-path-android/")):
            rel = str(folder.relative_to(self.root))
            self.assertEqual(after.pop(f"{rel}/list.cells").decode().splitlines(), rows)
            for name in ("SESSION.json", where + "session_provenance.txt"):
                self.assertEqual(after.pop(f"{rel}/{name}"), before.pop(f"{rel}/{name}").replace(old.encode(), f"{rel}/list.cells".encode()))
        self.assertEqual(after, before)
        self.assertEqual(json.loads((week / "SESSION.json").read_text())["cells"], "matrices/week.cells")
        self.assertEqual(self.run_old("--write"), (0, "0 changed, 0 left as they are\n"))

    def test_the_same_list_in_another_checkout_becomes_the_repositorys(self):
        self.put(self.other / "matrices/week.cells", ONE, TWO)
        folder = self.before("a-mac", "/Users/USER/elsewhere/matrices/week.cells")
        self.run_old("--write")
        self.assertEqual(json.loads((folder / "SESSION.json").read_text())["cells"], "matrices/week.cells")
        self.assertIn("\ncells: matrices/week.cells\n", (folder / "session_provenance.txt").read_text())
        self.assertFalse((folder / "list.cells").exists())

    def test_a_list_the_job_made_is_copied_and_keeps_its_name(self):
        self.put(self.root / "logs/dashboard-job/retake-1.cells", ONE, TWO)
        folder = self.before("a-mac", "logs/dashboard-job/retake-1.cells")
        before = self.files()
        self.assertEqual(self.run_old("--write")[0], 0)
        after = self.files()
        self.assertEqual(after.pop("results/raw/a-mac/list.cells").decode().splitlines(), [ONE, TWO])
        self.assertEqual(after, before)
        self.assertTrue(folder.is_dir())

    def test_a_record_whose_list_is_gone_or_has_other_rows_stays_as_it_is(self):
        self.put(self.other / "grown.cells", ONE, TWO)
        self.before("a-mac", "/Users/USER/elsewhere/gone.cells")
        self.put(self.other / "odd.cells", "mac litert-lm example/one-1b short-chat backend=gpu =")
        self.before("c-mac", "/Users/USER/elsewhere/odd.cells")
        grown = self.before("b-mac", "/Users/USER/elsewhere/grown.cells", expected=1)
        before = self.files()
        code, said = self.run_old("--write")
        self.assertEqual((code, self.files()), (1, before))
        self.assertIn("LEFT     a-mac: its list is not on this computer", said)
        self.assertIn("LEFT     b-mac: its list has 2 rows for this device now and the sitting had 1", said)
        self.assertIn("LEFT     c-mac: its list cannot be read", said)
        self.assertIn("0 changed, 3 left", said)
        code, said = self.run_old("--write", "--list", self.put(self.home / "found.cells", ONE), str(grown))
        self.assertEqual((code, (grown / "list.cells").read_text()), (0, ONE + "\n"))

    def test_a_list_that_was_changed_since_is_not_the_record_of_what_ran(self):
        """As many rows as then, and other ones: the record names the file and has no copy."""
        here = "/Users/USER/elsewhere/tonight.cells"
        self.put(self.other / "tonight.cells", ONE, TWO)
        same, other = self.before("a-mac", here, ran=("one-1b", "two-2b")), self.before("b-mac", here, ran=("one-1b", "three-3b"))
        none = self.before("c-mac", here, ran=())
        self.put(self.root / "logs/dashboard-job/retake-1.cells", ONE, TWO)
        made = self.before("d-mac", "logs/dashboard-job/retake-1.cells", ran=("three-3b",))
        code, said = self.run_old("--write")
        self.assertEqual(code, 0)
        self.assertEqual([(json.loads((f / "SESSION.json").read_text())["cells"], (f / "list.cells").exists()) for f in (same, other, none, made)],
                         [("results/raw/a-mac/list.cells", True), ("tonight.cells", False), ("tonight.cells", False), ("logs/dashboard-job/retake-1.cells", False)])
        self.assertIn("\ncells: tonight.cells\n", (other / "session_provenance.txt").read_text())
        self.assertIn("b-mac: the list has no row for 1 of its records (litert-lm example/three-3b short-chat), so no copy of it: ", said)
        self.assertIn("c-mac: no records to compare the list with, so no copy of it: ", said)
        self.assertIn("NO COPY  d-mac: the list has no row for 1 of its records", said)

    def test_a_list_that_a_person_names_has_to_fit_too(self):
        folder = self.before("a-mac", "/Users/USER/elsewhere/gone.cells", ran=("two-2b",))
        before = self.files()
        code, said = self.run_old("--write", "--list", self.put(self.home / "found.cells", ONE), str(folder))
        self.assertEqual((code, self.files()), (1, before))
        self.assertIn("LEFT     a-mac: the list has no row for 1 of its records", said)

    def test_a_list_that_is_gone_leaves_its_file_name_when_a_person_says_so(self):
        folder = self.before("a-mac", "/Users/USER/elsewhere/gone.cells")
        there = self.before("b-mac", self.put(self.other / "tonight.cells", ONE, TWO).replace(str(self.home), "/Users/USER"))
        self.assertEqual(self.run_old("--write", "--gone", str(folder), str(there))[0], 0)
        self.assertEqual(json.loads((folder / "SESSION.json").read_text())["cells"], "gone.cells")
        self.assertIn("\ncells: gone.cells\n", (folder / "session_provenance.txt").read_text())
        self.assertEqual([(f / "list.cells").exists() for f in (folder, there)], [False, True])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_old("--write", "--gone")

    def test_a_record_that_names_no_folder_and_has_no_list_any_more_is_said_and_is_no_error(self):
        self.before("a-mac", "logs/dashboard-job/retake-1.cells")
        before = self.files()
        code, said = self.run_old("--write")
        self.assertEqual((code, self.files()), (0, before))
        self.assertIn("NO COPY  a-mac: its list is not on this computer: logs/dashboard-job/retake-1.cells", said)

    def test_rows_a_device_leaves_out_are_not_counted(self):
        self.put(self.other / "tonight.cells", PHONE, PHONE.replace("one", "two") + " exclude-on=example:made-up")
        self.before("a-android", "/Users/USER/elsewhere/tonight.cells", "android", 1, device_key="example")
        self.assertEqual(self.run_old("--write")[0], 0)

    def test_the_rows_of_an_iphone_are_those_the_list_calls_ios(self):
        self.put(self.other / "tonight.cells", PHONE.replace("android", "ios"), ONE, TWO)
        self.before("a-ios", "/Users/USER/elsewhere/tonight.cells", "iphone", 1)
        self.assertEqual(self.run_old("--write")[0], 0)

    def test_the_two_records_of_a_campaign_may_spell_the_home_folder_differently(self):
        self.put(self.other / "tonight.cells", ONE, TWO)
        folder = self.before("a-mac", "/Users/USER/elsewhere/tonight.cells", line="cells: ~/elsewhere/tonight.cells")
        self.assertEqual(self.run_old("--write")[0], 0)
        self.assertIn("\ncells: results/raw/a-mac/list.cells\n", (folder / "session_provenance.txt").read_text())

    def test_a_campaign_of_two_lists_from_outside_stays_as_it_is(self):
        self.put(self.other / "tonight.cells", ONE, TWO)
        folder = self.before("a-mac", "/Users/USER/elsewhere/tonight.cells")
        with (folder / "session_provenance.txt").open("a") as fh:
            fh.write("cells: ~/elsewhere/tonight.cells\ncells: ~/elsewhere/second.cells\n")
        before = self.files()
        code, said = self.run_old("--write")
        self.assertEqual((code, self.files()), (1, before))
        self.assertIn("LEFT     a-mac: session_provenance.txt names a second list", said)

    def test_only_the_named_records_change(self):
        self.put(self.other / "tonight.cells", ONE, TWO)
        first, second = (self.before(name, "/Users/USER/elsewhere/tonight.cells") for name in ("a-mac", "b-mac"))
        self.assertEqual(self.run_old("--write", str(first))[0], 0)
        self.assertEqual([(f / "list.cells").exists() for f in (first, second)], [True, False])


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""A phone does not start a row whose model file is above the size limit this bench sets for it (models/tracked-models.json), whatever list the
row is in: the phone can go down with it. The rest of the list runs. Made-up lists and phones, no network, no results/raw touched.

  python3 scripts/test_rows_too_large.py
"""
import contextlib
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "android", "bench")]
import dashboard_job as dj  # noqa: E402
import not_run  # noqa: E402
import phone_settings  # noqa: E402
import run_campaign  # noqa: E402
import run_cell  # noqa: E402
import validate_cells  # noqa: E402

WORDS = "{} has {:,} bytes, above the size limit this bench sets for s26 (100, models/tracked-models.json)"


def cell(row):
    """A row as run_campaign.parse_cells has it."""
    words = row.split()
    return {"runtime": words[1], "model_id": words[2], "task": words[3], "opts": dict(w.split("=", 1) for w in words[4:]), "row": row}


class Rows(unittest.TestCase):
    def setUp(self):
        self.dir = self.enterContext(tempfile.TemporaryDirectory(prefix="too-large-"))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(mock.patch.object(validate_cells, "phone_limits", lambda path=None: {"s26": 100}))
        self.enterContext(mock.patch.object(run_cell.measured_files, "recorded", lambda repo, name: None))
        self.enterContext(mock.patch.multiple(run_campaign, NO_FILE={}, TOO_LARGE={}))
        self.enterContext(mock.patch.dict(os.environ, {"BENCH_PHONE_LARGE_FILES": os.path.join(self.dir, "none.json")}))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def file(self, size, name=None):
        path = os.path.join(self.dir, name or f"m{size}.gguf")
        with open(path, "wb") as fh:
            fh.truncate(size)
        return path

    def out(self, row, key="s26", copies=None, sizes=None):
        """(whether the row is taken out, the lines about it)."""
        c, path = cell(row), os.path.join(self.dir, "SKIPPED.txt")
        if os.path.exists(path):
            os.remove(path)
        with mock.patch.object(run_cell, "cell_copies", copies or run_cell.cell_copies), \
                mock.patch.object(validate_cells, "phone_sizes", lambda: sizes or {}):
            run_campaign.too_large(c, self.dir, key)
            run_campaign.too_large(c, self.dir, key)
        lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
        return run_campaign.left_out(c), lines

    def test_the_size_of_the_file_here_decides(self):
        big, fits = (f"android llama.cpp m/x short-chat file={self.file(n)}" for n in (101, 100))
        self.assertEqual(self.out(big), (True, [f"CELL_TOO_LARGE {big} | {WORDS.format(big.split('file=')[1], 101)}"]), "once, with the row itself")
        self.assertEqual(self.out(fits), (False, []))
        for key in ("other-phone", None):
            self.assertEqual(self.out(big, key=key), (False, []), "a phone without a limit, or one the schedule does not know")

    def test_the_files_of_a_folder_count_together(self):
        here = [run_cell.Copy(p, p, p, None) for p in (self.file(60, "a"), self.file(41, "b"))]
        row = "android onnxruntime-genai m/x short-chat file=sub/dir"
        self.assertEqual(self.out(row, copies=lambda *a: here), (True, [f"CELL_TOO_LARGE {row} | {WORDS.format('sub/dir', 101)}"]))
        self.assertEqual(self.out(row, copies=lambda *a: here[:1]), (False, []))

    def test_a_file_that_is_not_here_yet(self):
        row = "android llama.cpp m/x short-chat file=x.gguf"
        self.assertEqual(self.out(row, sizes={"m_x_x.gguf": 101}), (True, [f"CELL_TOO_LARGE {row} | {WORDS.format('x.gguf', 101)}"]), "its size on record")
        self.assertEqual(self.out(row, sizes={"m_x_x.gguf": 100}), (False, []))
        self.assertEqual(self.out(row), (False, []), "no size anywhere: asked again when the file is here (run_cell.main)")

    def test_a_file_that_this_host_names_goes_on(self):
        here = [run_cell.Copy("/data/m_x_x.gguf", "p", self.file(101), "a" * 64)]
        row = "android llama.cpp m/x short-chat backend=gpu file=x.gguf"
        line = {"phone": "s26", "engine": "llama.cpp", "place": "gpu", "name": "m_x_x.gguf", "bytes": 101, "sha256": "a" * 64, "day_only": False}
        table = os.path.join(self.dir, "large.json")

        def out(lines, hour=3, row=row):
            with open(table, "w") as fh:
                json.dump({"files": lines}, fh)
            clock = mock.Mock(**{"datetime.now.return_value": datetime.datetime(2099, 1, 1, hour)})
            with mock.patch.dict(os.environ, {"BENCH_PHONE_LARGE_FILES": table}), mock.patch.object(phone_settings, "datetime", clock):
                return self.out(row, copies=lambda *a: here)[0]
        self.assertFalse(out([line]))
        self.assertTrue(out([]))
        for key, other in (("phone", "pixel8a"), ("engine", "litert-lm"), ("place", "cpu"), ("name", "y.gguf"), ("bytes", 102), ("sha256", "b" * 64)):
            self.assertTrue(out([{**line, key: other}]), f"another {key}")
        self.assertTrue(out([line, {k: v for k, v in line.items() if k != "sha256"}]), "a line that is not whole: nobody goes through")
        self.assertTrue(out([line], row=row.replace(" backend=gpu", "")), "the CPU is the processor of a llama.cpp row without backend=")
        by_day = [{**line, "day_only": True}]
        self.assertEqual([out(by_day, hour) for hour in (7, 8, 19, 20)], [True, False, False, True])
        with mock.patch.dict(os.environ, {"BENCH_PHONE_LARGE_FILES": table}), mock.patch.object(run_cell, "cell_copies", lambda *a: here), \
                mock.patch.object(phone_settings, "datetime", mock.Mock(**{"datetime.now.return_value": datetime.datetime(2099, 1, 1, 12)})):
            asked = [run_cell.over_limit("m/x", "llama.cpp", "x.gguf", None, "s26", "gpu", night=night) for night in (False, True)]
        self.assertEqual(asked, ["", WORDS.format("x.gguf", 101) + "; it is let through by day only, from 8:00 to 20:00"], "a plan of the night, made by day")

    def test_a_file_the_week_lets_through_reaches_the_launch(self):
        row = "android llama.cpp m/x short-chat file=x.gguf"
        line = {"phone": "s26", "engine": "llama.cpp", "place": "cpu", "file": "m/x/x.gguf", "bytes": 101, "sha256": "a" * 64}
        copy = run_cell.Copy("/data/m_x_x.gguf", "p", self.file(101), line["sha256"])
        with mock.patch.object(run_cell, "size_exceptions", lambda: [line]):
            self.assertEqual(self.out(row, copies=lambda *a: [copy]), (False, []))
            self.assertTrue(self.out(row, copies=lambda *a: [copy._replace(sha="b" * 64)])[0])
            self.assertTrue(self.out(row + " backend=gpu", copies=lambda *a: [copy])[0])
            self.assertEqual(self.out(row, sizes={"m_x_x.gguf": 101}), (False, []))     # checked again when it is here
            local = dict(line, name="m_x_x.gguf", day_only=True)
            with mock.patch.object(phone_settings, "large_files", lambda: [local]), mock.patch.object(run_cell, "cell_copies", lambda *a: [copy]):
                self.assertIn("by day only", run_cell.over_limit("m/x", "llama.cpp", "x.gguf", None, "s26", night=True))

            # The host may know only the size. The copy on the phone has a hash even if a later stat fails.
            with mock.patch.multiple(run_cell, ensure_model=lambda *a: (copy.path, copy.local), load_pins=lambda s: {},
                                     cell_copies=lambda *a: [copy._replace(sha=None)], device_bytes=lambda *a: None,
                                     push_prompt=mock.Mock(side_effect=AssertionError("started with another file"))), \
                    mock.patch.dict(run_cell.DEVICE_SHA, {copy.path: "b" * 64}), \
                    mock.patch.multiple(phone_settings, key_of=lambda s: "s26", phone_of=lambda s: "Phone"), \
                    mock.patch.object(sys, "argv", ["run_cell.py", "--runtime", "llama.cpp", "--model-id", "m/x", "--task", "short-chat",
                                                    "--file", "x.gguf", "--out", self.dir]):
                with self.assertRaisesRegex(SystemExit, "size limit"):
                    run_cell.main()

    def test_where_the_table_is_named(self):
        paths, table = os.path.join(self.dir, "local-paths.json"), os.path.join(self.dir, "t.json")
        line = {k: 1 for k in phone_settings.LARGE_KEYS}
        with open(paths, "w") as fh:
            json.dump({"phone_large_files": table}, fh)
        with mock.patch.dict(os.environ, {"BENCH_PHONE_LARGE_FILES": ""}), mock.patch.object(phone_settings, "LOCAL_PATHS", paths):
            self.assertEqual(phone_settings.large_files(), [], "named and not there")
            with open(table, "w") as fh:
                json.dump({"files": [line]}, fh)
            self.assertEqual(phone_settings.large_files(), [line])
        with mock.patch.dict(os.environ, {"BENCH_PHONE_LARGE_FILES": ""}), mock.patch.object(phone_settings, "LOCAL_PATHS", paths + "-gone"):
            self.assertEqual(phone_settings.large_files(), [])

    def test_the_launch_asks_again_when_the_file_has_come(self):
        """run_cell.main with a file that nobody knew the size of: it stops before anything is started on the phone."""
        class Started(Exception):
            pass

        def started(*a, **k):
            raise Started
        for size, want in ((101, SystemExit), (100, Started)):
            path = self.file(size)
            with mock.patch.object(run_cell, "ensure_model", lambda *a, **k: ("/data/x", path)), mock.patch.object(run_cell, "load_pins", lambda s: {}), \
                    mock.patch.multiple(phone_settings, key_of=lambda serial: "s26", phone_of=lambda serial: "SM-1"), \
                    mock.patch.object(run_cell, "push_prompt", started), \
                    mock.patch.object(run_cell, "sha256_file", lambda p: "0" * 64), mock.patch.object(run_cell, "device_bytes", lambda *a: size), \
                    mock.patch.object(sys, "argv", ["run_cell.py", "--runtime", "llama.cpp", "--model-id", "m/x", "--task", "short-chat", "--file", path,
                                                    "--serial", "FAKESELF", "--out", self.dir]):
                with self.assertRaises(want) as got:
                    run_cell.main()
            if want is SystemExit:
                self.assertEqual(str(got.exception), WORDS.format(path, 101))

    def test_a_run_launches_the_other_rows_and_reports_no_failure(self):
        fits, big, cells = self.file(100), self.file(101), os.path.join(self.dir, "x.cells")
        rows = [f"android llama.cpp m/a short-chat file={fits} runs=1 anchor=1", f"android llama.cpp m/one short-chat file={fits} runs=1",
                f"android llama.cpp m/big short-chat file={big} runs=1", f"android llama.cpp m/two short-chat file={fits} runs=1"]
        with open(cells, "w") as fh:
            fh.write("\n".join(rows) + "\n")
        launched, raw = [], tempfile.mkdtemp(dir=self.dir)
        with mock.patch.multiple(run_campaign, SERIAL="FAKESELF", COOLDOWN=0, wait_nominal=lambda out: "nominal", NO_FILE={}, TOO_LARGE={},
                                 apply_gate=lambda *a, **k: None, gate_ahead=lambda *a: None, gate_plan=lambda *a: None,
                                 keep_ortgenai_folders=lambda *a: [], rest_before=lambda c, b: (0, None),
                                 run_cell_once=lambda c, *a: launched.append(c["model_id"]) or 0), \
                mock.patch.object(phone_settings, "key_of", lambda serial: "s26" if serial == "FAKESELF" else None), \
                mock.patch.dict(os.environ, {"BENCH_RAW_ROOT": raw, "CAMPAIGN": "c", "BENCH_LOCK_DIR": self.dir}), \
                mock.patch.object(sys, "argv", ["run_campaign.py", cells]):
            self.assertEqual(run_campaign.main(), 0)
        out = os.path.join(raw, "c", "app-path-android")
        self.assertEqual(sorted(set(launched)), ["m/a", "m/one", "m/two"])
        with open(os.path.join(out, "SKIPPED.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().splitlines(), [f"CELL_TOO_LARGE {rows[2]} | {WORDS.format(big, 101)}"])
        self.assertFalse(os.path.exists(os.path.join(out, "FAILURES.txt")))

    def test_the_phones_of_the_schedule_have_their_names(self):
        devices = {"s26": {"platform": "android", "serial": "S1", "identifier": "SM-1"}, "mac": {"platform": "mac"}}
        with mock.patch.object(phone_settings, "devices_here", lambda: devices):
            self.assertEqual([phone_settings.key_of(s) for s in ("S1", "S2", None, "")], ["s26", None, None, None])
            self.assertEqual([phone_settings.phone_of(s) for s in ("S1", "S2", None)], ["SM-1", None, None])


class Kept(unittest.TestCase):
    """scripts/not_run.py and the week: the row is on the run's list with its reason, holds nothing back and is not asked for again."""
    ROW = "android llama.cpp m/x short-chat file=x.gguf"

    def test_its_entry(self):
        got, = not_run.file_lines([f"CELL_TOO_LARGE {self.ROW} | x.gguf has 101 bytes"])
        self.assertEqual(got, {"row": self.ROW, "cell": "llama.cpp m/x short-chat", "why": "file-too-large", "said": "x.gguf has 101 bytes", "again": "no"})
        session = {"not_run": [got], "cells_expected": 3, "cells_with_records": 2}
        self.assertEqual((not_run.unsaid(session), len(not_run.excused(session)), not_run.due(session), not_run.due(session, "once")), (0, 1, [], []))
        self.assertIn("1 left out, the model file is above the size limit this bench sets for the phone", not_run.text([got]))

    def test_a_repeat_of_it_is_over(self):
        """The row was left for later by its first run; the run that has it again does not start it, and the week does not ask a third time."""
        large = not_run.file_lines([f"CELL_TOO_LARGE {self.ROW} | too large"])[0]
        later = not_run.entry(self.ROW, "c", not_run.DEFERRED, "verdict SPREAD")
        with tempfile.TemporaryDirectory(prefix="too-large-") as tmp:
            for name, d in {"c1": {"not_run": [later]}, "c2": {"carries": [self.ROW], "not_run": [large]}}.items():
                os.makedirs(os.path.join(tmp, "results", "raw", name))
                with open(os.path.join(tmp, "results", "raw", name, "SESSION.json"), "w") as fh:
                    json.dump(d, fh)
            with mock.patch.object(dj, "ROOT", tmp):
                gate = dj.load_session_gate()
        t = [datetime.datetime(2099, 1, 5, h).astimezone() for h in (0, 3, 4)]
        names = {f"results/raw/{n}": f"{n}.cells" for n in ("c1", "c2")}
        due = [dj.week_rerun([(t[i + 1], f"results/raw/{x}") for i, x in enumerate(n)], names, t[0], gate, dev={"split": []}) for n in (("c1",), ("c1", "c2"))]
        self.assertEqual(due, [[self.ROW], []])


if __name__ == "__main__":
    unittest.main()

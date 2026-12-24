#!/usr/bin/env python3
"""A row whose model file is not on this host is not started and is no failure: the rest of its list is measured and posted, the
row stays due, and the morning check names the file once. Made-up lists, a stand-in phone, no network, no results/raw touched.

  python3 scripts/test_rows_without_file.py
"""
import contextlib
import datetime
import glob
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "scripts"), os.path.join(ROOT, "android", "bench")]
import dashboard_job as dj  # noqa: E402
import dashboard_job_selftest as bench  # noqa: E402
import night_report  # noqa: E402
import not_run  # noqa: E402
import run_campaign  # noqa: E402
import run_cell  # noqa: E402

NIGHT = datetime.datetime(2099, 1, 1, 3)
WINDOW = "02:00-07:00"
GONE = "m/gone gone.litertlm"
ROWS_NOT_RUN = dj.rows_not_run      # the real one: the bench has a stand-in


def lines_of(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read().splitlines()


def cell(row):
    """A row as run_campaign.parse_cells has it."""
    words = row.split()
    return {"runtime": words[1], "model_id": words[2], "task": words[3], "opts": dict(w.split("=", 1) for w in words[4:]), "row": row}


class Runner(unittest.TestCase):
    """android/bench/run_campaign.py"""

    def setUp(self):
        self.dir = self.enterContext(tempfile.TemporaryDirectory(prefix="no-file-"))
        self.enterContext(mock.patch.object(run_campaign, "NO_FILE", {}))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(mock.patch.object(run_cell.measured_files, "recorded", lambda repo, name: None))

    def out(self, row, window=WINDOW, copies=None):
        """(whether the row is taken out, the lines about it)."""
        c = cell(row)
        path = os.path.join(self.dir, "SKIPPED.txt")
        if os.path.exists(path):
            os.remove(path)
        with mock.patch.object(run_cell, "no_send_window", lambda now=None: window), \
                mock.patch.object(run_cell, "cell_copies", copies or run_cell.cell_copies):
            run_campaign.no_file(c, self.dir)
            run_campaign.no_file(c, self.dir)       # asked again at its first turn: one line
        lines = lines_of(path) if os.path.exists(path) else []
        return run_campaign.left_out(c), lines

    def test_only_a_row_whose_launch_would_find_no_file_is_taken_out(self):
        row = "android llama.cpp m/gone short-chat file=gone.gguf"
        self.assertEqual(self.out(row), (True, [f"CELL_NO_FILE {row} | m/gone gone.gguf"]))
        self.assertEqual(self.out(row, window=None), (False, []), "outside the window the launch downloads it")
        self.assertEqual(self.out("android llama.cpp m/any short-chat"), (False, []), "no file= named: the launch asks the Hub")
        here = os.path.join(self.dir, "own.litertlm")
        open(here, "w").close()
        self.assertEqual(self.out(f"android litert-lm m/own short-chat file={here}"), (False, []))
        cut = [run_cell.Copy("p", "p", None, None, "cut short: 1 of 5 GB")]
        self.assertEqual(self.out(row + " revision=abc", copies=lambda *a: cut)[1],
                         [f"CELL_NO_FILE {row} revision=abc | m/gone gone.gguf@abc (cut short: 1 of 5 GB)"])

    def test_the_line_names_no_disk_of_this_computer(self):
        row, mf = "android llama.cpp m/gone short-chat file=gone.gguf", run_cell.measured_files
        for disk in ("My Disk, a new one", "X"):
            with mock.patch.object(mf, "VOLUMES", os.path.join(self.dir, "Volumes")), mock.patch.dict(os.environ, {"HF_HUB_CACHE": os.path.join(self.dir, disk)}):
                blobs = os.path.join(self.dir, disk, "models--m--gone", "snapshots", "a" * 40)
                os.makedirs(blobs)
                os.symlink(os.path.join(mf.VOLUMES, disk, "gone.gguf"), os.path.join(blobs, "gone.gguf"))
                self.assertIn(disk, mf.find("m/gone", "gone.gguf", "a" * 40).why, "the log's reason says which")
                self.assertEqual(self.out(f"{row} revision={'a' * 40}")[1],
                                 [f"CELL_NO_FILE {row} revision={'a' * 40} | m/gone gone.gguf@{'a' * 40} (on a disk that is not mounted)"])

    def test_an_executorch_export_is_never_downloaded(self):
        with mock.patch.object(run_cell, "EXECUTORCH_MODEL_DIR", self.dir):
            row = "android executorch m/et short-chat backend=xnnpack file=Q.pte"
            self.assertEqual(self.out(row, window=None), (True, [f"CELL_NO_FILE {row} | m/et Q.pte"]))
            open(os.path.join(self.dir, "Q.pte"), "w").close()
            self.assertEqual(self.out(row), (False, []), "there without its recipe: a fault to be seen, not a missing file")

    def test_a_run_launches_the_other_rows_and_reports_no_failure(self):
        here = os.path.join(self.dir, "own.litertlm")
        open(here, "w").close()
        cells = os.path.join(self.dir, "x.cells")
        with open(cells, "w") as fh:
            fh.write(f"android litert-lm m/a short-chat file={here} runs=2 anchor=1\nandroid litert-lm m/one short-chat file={here} runs=2\n"
                     f"android llama.cpp m/gone short-chat file=gone.gguf runs=2\nandroid litert-lm m/two short-chat file={here} runs=2\n")
        launched, places, clock = [], [], iter([None] * 3 + [WINDOW] * 99)
        for windows, lines in ((lambda now=None: WINDOW, 1), (lambda now=None: next(clock), 1)):   # open from the start; opens in the run
            launched.clear()
            places.clear()
            raw = tempfile.mkdtemp(dir=self.dir)
            with mock.patch.multiple(run_campaign, SERIAL="FAKESELF", COOLDOWN=0, wait_nominal=lambda out: "nominal", NO_FILE={},
                                     apply_gate=lambda *a, **k: None, gate_ahead=lambda *a: None, gate_plan=lambda *a: None,
                                     keep_ortgenai_folders=lambda *a: [], rest_before=lambda c, b: (0, None),
                                     run_cell_once=lambda c, out, runs, *a: launched.append(c["model_id"]) or places.append(
                                         json.loads(os.environ.get("BENCH_ROUND_PLACE", "{}"))) or 0), \
                    mock.patch.object(run_cell, "no_send_window", windows), \
                    mock.patch.dict(os.environ, {"BENCH_RAW_ROOT": raw, "CAMPAIGN": "c", "BENCH_LOCK_DIR": self.dir}), \
                    mock.patch.object(sys, "argv", ["run_campaign.py", cells]):
                self.assertEqual(run_campaign.main(), 0)
            self.assertEqual(launched, ["m/a", "m/one", "m/two", "m/two", "m/one"])
            self.assertEqual([(d["place"], d["of"]) for d in places[2:]], [(2, 2), (1, 2), (2, 2)], "counted over the rows that are launched")
            out = os.path.join(raw, "c", "app-path-android")
            self.assertEqual(sum(ln.startswith("CELL_NO_FILE") for ln in lines_of(os.path.join(out, "SKIPPED.txt"))), lines)
            self.assertFalse(os.path.exists(os.path.join(out, "FAILURES.txt")))


class Sitting(unittest.TestCase):
    """scripts/dashboard_job.py: the night whose list b names a file that is not here."""

    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory(prefix="no-file-"))
        self.nb = bench.NightBench(self.tmp, dj, "nofile")
        self.nb.b = self.nb.dev["split"][1]["cells"]
        self.nb.stage(self.nb.anchors, self.nb.a, self.nb.b, self.nb.x)
        self.row = "android litert-lm m/gone short-chat backend=cpu file=gone.litertlm"
        with open(self.nb.b, "a") as fh:
            fh.write(self.row + "\n")
        self.nb.records = {self.nb.b: (2, 1)}

    def runner(self, rel_name):
        """What the phone's runner does with the rows of list b: its own rule, on the job's clock."""
        def run():
            out = next(os.path.join(d, "app-path-android") for d, _, _ in os.walk(os.path.join(self.nb.base, "results", "raw"))
                       if d.endswith(rel_name))
            os.makedirs(out)
            with mock.patch.dict(os.environ, {"BENCH_NO_SEND_WINDOW": WINDOW}), mock.patch.object(run_campaign, "NO_FILE", {}):
                for ln in lines_of(self.nb.b):
                    run_campaign.no_file(cell(ln), out)
            return 0
        return run

    def night(self):
        sessions = {}
        self.nb.runs = {"b": self.runner("-b-android")}
        with mock.patch.object(run_cell.measured_files, "recorded", lambda repo, name: None):
            got, made = self.nb.sit(NIGHT, write_session=lambda rel, d: sessions.__setitem__(os.path.basename(rel), d), rows_not_run=ROWS_NOT_RUN)
        return got, made, sessions

    def test_the_list_runs_without_it_and_the_row_stays_due(self):
        got, made, sessions = self.night()
        self.assertIsInstance(got, tuple, got)
        code, reason = got[:2]
        self.assertEqual(code, dj.EXIT_OK, reason)
        self.assertIn("b", made)
        s = next(d for d in sessions.values() if d.get("cells") == os.path.relpath(self.nb.b, self.nb.base))
        self.assertEqual([d for d in s["not_run"] if d["row"] == self.row],
                         [not_run.entry(self.row, "litert-lm m/gone short-chat", not_run.NO_FILE, GONE)], "once, and not also as a row without a number")
        self.assertTrue(s["cells_with_records"] + len(not_run.excused(s)) >= s["cells_expected"], "session_check.py: a note, no HOLD")
        self.assertIn(self.row, not_run.due(s))
        self.assertIn(f"; left out, model file not here: {GONE} (1 row of {self.nb.b})", reason)

    def test_a_list_that_stops_as_a_whole_names_its_file(self):
        """No row of list b has its file: the list does not start, and the ledger has the same words for the file as for a row left out."""
        with open(self.nb.b, "w") as fh:
            fh.write(f"{self.row}\n{self.row.replace('short-chat', 'long-chat')}\n")
        with mock.patch.object(dj, "part_state", self.states(dj.part_state)):
            got, made, sessions = self.night()
        self.assertIsInstance(got, tuple, got)
        self.assertEqual((got[0], "b" in made, "a" in made), (dj.EXIT_OK, False, True), got)
        self.assertIn(f"; left out, model file not here: {GONE} (2 rows of {self.nb.b})", got[1])

    def states(self, real):
        """part_state, but list b is held back for its files."""
        return lambda s, key, dev, args, info, p, *a: (dj.PartState(dj.HELD_BACK, "its files", []) if p.cells == self.nb.b
                                                       else real(s, key, dev, args, info, p, *a))

    def test_nothing_starts_and_the_line_says_which_file(self):
        """The night's own anchor, or every list, without its file: the words the firing ends with."""
        lacks = [(run_cell.Copy("models/m_gone.litertlm", "p", None, None, "not here"), "not there")]
        anchor = f"{self.row} anchor=1\n"
        with open(self.nb.anchors, "w") as fh:
            fh.write(anchor)
        with mock.patch.object(dj, "NO_SEND", True), mock.patch.object(dj, "no_send_until", lambda now=None: NIGHT), \
                mock.patch.object(run_cell.measured_files, "recorded", lambda repo, name: None):
            phone = mock.Mock(dev=self.nb.dev, mine=True, lacks=lambda f: lacks)
            said = dj.send_block("nb", phone, self.nb.anchors, NIGHT)
            self.assertIn(f"; left out, model file not here: {GONE} (1 row of {self.nb.anchors})", said)
            for names, rest in (([], True), (["one.gguf"], True)):
                with mock.patch.object(dj, "host_lacks", lambda *a: (names, rest)):
                    self.assertNotIn("left out", dj.send_block("nb", mock.Mock(dev=self.nb.dev, mine=True, lacks=lambda f: [
                        (run_cell.Copy("p", "p", "/here", None), "not there")]), self.nb.a, NIGHT), "it only is not on the phone, or the runner says it")
        t = NIGHT.replace(hour=3)
        row = {"device": "nb", "started": t, "ended": t, "verdict": "DEVICE", "words": f"the anchors: {said}: nothing started"}
        self.assertEqual([f.id for f in night_report.files_wanted([row], NIGHT, {"devices": {}})], ["file:m/gone gone.litertlm"])

    def test_a_row_that_was_not_started_was_not_tried(self):
        raw = os.path.join(self.tmp, "due", "results", "raw")
        gone = not_run.entry("r1", "c", not_run.NO_FILE, GONE)
        for name, d in {"c1": {"not_run": [gone]}, "c2": {"carries": ["r1", "r2"], "not_run": [gone]}, "c3": {"carries": ["r1"]},
                        "old": {"rows_out": [{"cell": "c", "why": "no room"}]}}.items():
            os.makedirs(os.path.join(raw, name))
            with open(os.path.join(raw, name, "SESSION.json"), "w") as fh:
                json.dump(d, fh)
        with mock.patch.object(dj, "ROOT", os.path.join(self.tmp, "due")):
            gate = dj.load_session_gate()
        t = [datetime.datetime(2099, 1, 5, h).astimezone() for h in (0, 3, 4, 5)]
        names = {f"results/raw/{n}": f"{n}.cells" for n in ("c1", "c2", "c3", "old")}
        due = lambda *n: dj.week_rerun([(t[i + 1], f"results/raw/{x}") for i, x in enumerate(n)], names, t[0], gate, dev={"split": []})  # noqa: E731
        self.assertEqual((due("c1"), due("c1", "c2"), due("c1", "c2", "c3"), due("old")), (["r1"], ["r1"], [], []))

    def test_the_nights_after(self):
        """While the file is away the row costs no night: the phone is not even taken for it. Once it is there it runs alone, once."""
        nb, taken, readers = self.nb, [], {n: getattr(dj, n) for n in ("load_session_cells", "load_session_gate")}
        anchor = lines_of(nb.a)[0]
        with open(nb.whole, "w") as fh:
            fh.write(f"{anchor} anchor=1\n")
        ended = {}

        def week():
            out = []
            for f in glob.glob(os.path.join(nb.base, "results", "raw", "*", "SESSION.json")):
                with open(f) as fh:
                    s = json.load(fh)
                if s["phase"] == "payload":
                    t = time.mktime(ended[os.path.basename(os.path.dirname(f))].timetuple())
                    out.append({"campaign": os.path.relpath(os.path.dirname(f), nb.base), "platform": "android", "device": "NB",
                                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))})
            return out

        def run(cells, platform, camp, *a, **k):
            if "rerun-" in cells:
                taken.append([ln for ln in lines_of(os.path.join(nb.base, cells)) if ln.startswith("android")])
            ended[os.path.basename(dj.campaign_rel(camp, platform))] = nb.clock.at
            return nb.run(cells, platform, camp, *a, **k)

        def choose(*a, **k):
            sessions = dj.device_sessions({"devices": {"nb": nb.dev}}, week(), {})["nb"]
            done = dj.week_state(nb.schedule, nb.dev, sessions, readers["load_session_cells"](), dj.week_start(nb.clock.at.astimezone()),
                                 readers["load_session_gate"]())[0]
            return (None, None, [{"key": "nb", "state": "done", "detail": "x"}]) if done else (
                "nb", nb.dev, [{"key": "nb", "state": "candidate", "detail": "x"}])

        def fire(day, hour=2):
            with mock.patch.object(shutil, "rmtree", lambda *a, **k: None), \
                    mock.patch.object(run_cell.measured_files, "recorded", lambda repo, name: None):
                code, made, said = nb.fire(datetime.datetime(2099, 1, day, hour, 30), run_matrix=run, load_rows=lambda path=None: week(),
                                           resolve_device=choose, **readers)
            return made, len(nb.turns), said
        nb.runs = {"b": self.runner("-b-android")}
        first = fire(5)
        self.assertEqual([m for m in first[0] if m != "anchors"], ["a", "b", "x"], first)
        self.assertTrue(any(GONE in words for words in first[2]), first)
        for day, hour in ((5, 5), (6, 2), (7, 2)):
            made, turns, said = fire(day, hour)
            self.assertEqual((made, turns, taken), ([], 0, []), (day, hour, said))
            said = [words for words in said if "NOT PUBLIC" not in words]      # the stand-in post never ends
            self.assertTrue(len(said) == 1 and "gone.litertlm" in said[0], said)
        nb.hub[("m/gone", "gone.litertlm")] = nb.blob("gone.litertlm", 1)
        nb.stage(nb.b)
        nb.runs = {}
        self.assertEqual(fire(8)[0], ["anchors", "rerun"])
        self.assertEqual(taken, [[f"{anchor} anchor=1", self.row]])
        self.assertEqual(fire(9)[0], [])

    def test_a_mac_row_is_named_and_not_put_into_the_phones_rerun(self):
        got = not_run.file_lines(["SKIPPED uzu m/x short-chat reason=y", "CELL_NO_FILE mac llama.cpp m/big short-chat backend=gpu | m/big b.gguf (8.1 GB)"])
        self.assertEqual([(d["cell"], d["why"], d["said"], d["again"]) for d in got], [("llama.cpp m/big short-chat", not_run.NO_FILE, "m/big b.gguf (8.1 GB)", not_run.NO)])
        self.assertEqual(dj.no_file_words([("a.cells", got)]), "m/big b.gguf (8.1 GB, 1 row of a.cells)")


class Morning(unittest.TestCase):
    """scripts/night_report.py"""

    def test_a_file_is_named_once_with_the_command_that_fetches_it(self):
        def row(device, hour, *lists):
            t = NIGHT.replace(hour=hour)
            return {"device": device, "started": t, "ended": t, "verdict": "OK", "words": f"ok; left out, model file not here: {dj.no_file_words(lists)}; more"}
        gguf, folder = "m/big b.gguf@abc (cut short; 1 (of) 5 GB)", "m/ort cpu/int4/*@def"
        rows = [row("p1", 3, ("a.cells", [{"said": gguf}, {"said": gguf}]), ("b.cells", [{"said": gguf}, {"said": folder}])),
                row("p2", 4, ("a.cells", [{"said": gguf}])), row("p1", 1, ("a.cells", [{"said": "m/old o.gguf"}])),
                row("p2", 4, ("e.cells", [{"said": "m/et Q.pte"}]))]
        plan = {"devices": {"p1": {"platform": "android"}, "mac": {"platform": "mac", "env": {"BENCH_EXTRA_CATALOG": "x.json"}, "parts": [
            {"cells": "k.cells", "rungs": ["k 1.cells", "k2.cells"], "extra_catalog": "y.json"}, {"cells": "t.cells"}]}}}
        wanted = lambda rows: night_report.files_wanted(rows, NIGHT.replace(hour=2), plan)  # noqa: E731
        got = wanted(rows)
        self.assertEqual([f.id for f in got], ["file:m/big b.gguf", "file:m/ort cpu/int4/*", "file:m/et Q.pte"])
        self.assertTrue(all(f.person for f in got))
        self.assertIn("p1: cut short  1  of  5 GB, 2 rows of a.cells, 1 row of b.cells; p2: ", got[0].what)
        self.assertTrue(got[0].step.endswith("&& hf download m/big b.gguf --revision abc --force-download"), got[0].step)
        self.assertTrue(got[1].step.endswith("&& hf download m/ort --include 'cpu/int4/*' --revision def"), got[1].step)
        self.assertTrue(got[2].step.startswith(night_report.NO_COMMAND), got[2].step)
        # files on a disk that is away: one call, and the command that says which disk
        away = [{"said": f"m/{n} {n}.gguf@abc (on a disk that is not mounted)"} for n in ("d1", "d2")]
        got = wanted([row("p1", 3, ("a.cells", away))])
        self.assertEqual([f.id for f in got], ["file:disk"])
        self.assertIn("2 model files are on a disk that is not mounted, so the rows were left out: m/d1 d1.gguf@abc, m/d2 d2.gguf@abc", got[0].what)
        self.assertTrue(got[0].step.endswith("&& python3 scripts/measured_files.py find m/d1 d1.gguf --revision abc"), got[0].step)
        # a Mac's list: the program that fetches what it lacks, with its own catalog
        two = [{"said": "m/two * (2 files, 9.0 GB, the download broke off)"}]
        for cells, catalog in (("t.cells", "x.json"), ("k2.cells", "y.json")):
            got = wanted([row("mac", 3, (cells, two))])
            self.assertEqual([f.id for f in got], ["file:m/two *"])
            self.assertTrue(got[0].step.endswith(f"&& python3 scripts/prefetch_models.py {cells} --extra-catalog {catalog}"), got[0].step)
            self.assertIn(f"mac: 2 files, 9.0 GB, the download broke off, 1 row of {cells}", got[0].what)
            self.assertTrue(not got[0].person and "tried again by itself" in got[0].what, "a line: a later day tries again, and says so when that fails too")
        for said in ("m/two * (2 files, 9.0 GB, over the limit of this run)", "m/two * (2 files, 9.0 GB, no room for it on the disk)", "m/two * (not on the Hub as our list has it)"):
            got = wanted([row("mac", 3, ("t.cells", [{"said": said}]))])
            self.assertTrue(got[0].person and "by itself" not in got[0].what, said)
        got = wanted([row("mac", 2, ("t.cells", two)), row("mac", 3, ("k2.cells", [{"said": "m/two * (2 files, 9.0 GB, over the limit of this run)"}]))])
        self.assertTrue(got[0].person, "one of its lists needs a person")
        got = wanted([row("mac", 3, ("t.cells", [{"said": "m/f f.gguf (1.0 GB, x)"}])), row("p1", 3, ("a.cells", [{"said": "m/f f.gguf"}]))])
        self.assertTrue(got[0].step.endswith("&& hf download m/f f.gguf"), "a phone lacks it too: the file itself")


class Mac(unittest.TestCase):
    """scripts/bench_matrix_mac.sh"""

    def test_the_runner_lists_every_row_but_those_left_out(self):
        text = "\n".join(lines_of(os.path.join(ROOT, "scripts", "bench_matrix_mac.sh")))
        body = re.search(r"^mac_cells\(\)\{.*?^\}", text, re.M | re.S)[0]
        with tempfile.TemporaryDirectory(prefix="no-file-") as tmp:
            cells, out = os.path.join(tmp, "x.cells"), os.path.join(tmp, "out")
            with open(cells, "w") as fh:
                fh.write("mac  litert-lm m/a short-chat anchor=1  # first\nmac llama.cpp  m/big  short-chat backend=gpu   # a remark\n"
                         "mac llama.cpp m/big short-chat\nmac litert-lm m/npu short-chat backend=npu\n")
            with open(out, "w") as fh:
                fh.write("llama.cpp m/big short-chat backend=gpu\tm/big b.gguf (8.1 GB)\nlitert-lm m/npu short-chat backend=npu\tm/npu n (6.0 GB)\n")

            def listed(**env):
                r = subprocess.run(["bash", "-c", f'source "{ROOT}/scripts/lib/matrix_common.sh"\n{body}\nmac_cells "{cells}"'],
                                   capture_output=True, text=True, env={**os.environ, "BENCH_CELLS_LEFT_OUT": "", **env}, check=True)
                return r.stdout.splitlines(), r.stderr.splitlines()
            whole = ["litert-lm m/a short-chat anchor=1", "llama.cpp m/big short-chat backend=gpu", "llama.cpp m/big short-chat",
                     "litert-lm-npu m/npu short-chat backend=npu"]
            self.assertEqual(listed(), (whole, []))
            self.assertEqual(listed(BENCH_CELLS_LEFT_OUT=out), ([whole[0], whole[2]], [
                "CELL_NO_FILE mac llama.cpp m/big short-chat backend=gpu | m/big b.gguf (8.1 GB)",
                "CELL_NO_FILE mac litert-lm m/npu short-chat backend=npu | m/npu n (6.0 GB)"]))


if __name__ == "__main__":
    unittest.main()

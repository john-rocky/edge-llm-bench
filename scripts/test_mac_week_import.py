#!/usr/bin/env python3
"""Offline tests of mac_week_import.py: made-up weekly folders of a made-up Mac, taken into an empty results/raw."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import mac_week_import as week
import record_conditions
import session_check

MODEL, CHIP, SHOWN = "Mac99,1", "Apple M9 Ultra", "Mac Test (M9 Ultra)"
LISTED = "2099-01-02-cloud-week-this-mac-mac"
HERE = "results/raw/2099-01-02-cloud-week-m9-ultra-mac"
FIRST_ROW = "mac mlx-swift maker/First-4bit short-chat anchor=1 runs=3"
ROWS = ["mac litert-lm maker/Small/small_int4 short-chat runs=4 context-tokens=2048",
        "mac llama.cpp maker/Small-GGUF/small-Q4_0 short-chat runs=4 context-tokens=2048",
        "mac mlx-swift maker/Small-4bit short-chat runs=4 context-tokens=2048"]
BESIDE = ROWS[0] + " beside=v1.3.0"
PYTHON = "mac mlx-lm maker/Small-4bit short-chat runs=4 context-tokens=2048"
LARGE = "mac litert-lm maker/Large/large_int4 short-chat runs=4 context-tokens=2048"
ENGINES = {"litert-lm": ["v1.2.3"], "llama.cpp": ["b99999"], "mlx-swift": ["9.8.7"]}
MADE_BY = {**ENGINES, "mlx-lm": ["0.1.2"]}


def options(row):
    return dict(word.split("=") for word in row.split()[4:])


def capture(row):
    """The name that the runner gives a row's file."""
    name = "_".join(row.split()[1:4]).replace("/", "_").replace(".", "_")
    if "drafter" in options(row):
        name += "_drafter-" + options(row)["drafter"]
    if "context-tokens" in options(row):
        name += f"_ctx{options(row)['context-tokens']}"
    if "beside" in options(row):
        name += "_beside" + options(row)["beside"].replace(".", "_")
    return name + ".jsonl"


def record(row, number, run, hour=3):
    _, runtime, model, task, *_ = row.split()
    arm = runtime + ("-drafter-" + options(row)["drafter"] if "drafter" in options(row) else "")
    return {"schemaVersion": 1, "id": f"{number}-{runtime}-{run}", "runtime": arm, "task": task, "model": {"id": model},
            "engineVersion": options(row).get("beside", MADE_BY[runtime][0]), "timestamp": f"2099-01-02T{hour:02}:{number % 60:02}:{run:02}Z",
            "device": {"modelIdentifier": MODEL, "systemName": "macOS", "processorCount": 32},
            "metrics": {"decodeTokensPerSecond": 10.0 + run, "coldRun": run == 0}, "conditions": {}}


def written(row, number, hour=3):
    runs = int(options(row)["runs"]) + (row.split()[1] == "mlx-lm")     # that driver writes its first pass too
    return "".join(json.dumps(record(row, number, run, hour)) + "\n" for run in range(runs))


class MacWeekImport(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name).resolve()
        self.root = self.base / "checkout"
        (self.root / "results/raw").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        self.commit("--allow-empty")
        self.posted, self.ends = [], 0
        run = subprocess.run

        def post(command, **options):
            if "dashboard_post.py" not in " ".join(map(str, command)):
                return run(command, **options)
            self.posted.append(command[2:])
            return SimpleNamespace(returncode=self.ends)

        for patched in (mock.patch.object(week, "ROOT", str(self.root)), mock.patch.dict(week.DEVICE_DISPLAY, {MODEL: SHOWN}),
                        mock.patch.object(week.subprocess, "run", post)):
            patched.start()
            self.addCleanup(patched.stop)

    def commit(self, *options):
        who = ["-c", "user.name=test", "-c", "user.email=test@example.com"]
        subprocess.run(["git", "-C", str(self.root), *who, "commit", "-qm", "test", *options], check=True)

    def folder(self, results="week", name=LISTED, number=0, hour=3, rows=ROWS, first=FIRST_ROW, **changes):
        """One weekly folder as a Mac writes it: the first row, a model with these rows, and one that was left out."""
        folder = self.base / results / "raw" / name
        folder.mkdir(parents=True)
        for n, row in enumerate([first, *rows]):
            with (folder / capture(row)).open("a") as stream:
                stream.write(written(row, number + n, hour=hour))
        session = {
            "schema": "cloud-week-session.v1", "run": "0001", "device": "this-mac", "device_name": f"{MODEL} ({CHIP}, 64 GB)", "platform": "mac",
            "campaign": name, "started": f"2099-01-02T{hour:02}:00:00+00:00", "ended": f"2099-01-02T{hour + 1:02}:00:00+00:00", "state": "complete",
            "engines": ENGINES, "list": {"file": "small.cells", "sha256": "0" * 64}, "rows_planned": len(rows) + 1, "rows_with_records": len(rows),
            "jobs": [{"name": "Small", "base": "maker/Small", "state": "complete", "reason": "", "rows": rows, "captures": sorted({capture(r) for r in rows}),
                      "launches": [{"row": r, "state": "measured"} for r in rows]},
                     {"name": "Large", "base": "maker/Large", "state": "skipped", "reason": "too large", "rows": [LARGE], "captures": [],
                      "launches": [{"row": LARGE, "state": "left out", "reason": "too large"}]}],
            "rows_without_number": [{"row": LARGE, "reason": "too large"}], "rows_with_note": [], "problem": "",
            "mac": {"model": MODEL, "chip": CHIP, "macos": "99.1", "memory_gb": 64, "anchor": capture(first)}}
        (folder / "SESSION.json").write_text(json.dumps({**session, **changes}))
        (folder / "list.cells").write_text("\n".join([*rows, LARGE]) + "\n")
        (folder / "SKIPPED.txt").write_text("SKIPPED large: too large\n")
        (folder / "runner.log").write_text("what else was open here\n")
        (folder / ("._" + capture(rows[0]))).write_bytes(b"\0\5\26\7")
        return folder

    def change(self, folder, edit):
        path = folder / "SESSION.json"
        session = json.loads(path.read_text())
        edit(session)
        path.write_text(json.dumps(session))

    def call(self, *arguments, code=0):
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(week.main([*map(str, arguments), "--user", "somebody"]), code, said.getvalue())
        return said.getvalue()

    def refused(self, folder, why):
        self.assertIn(why, self.call(folder, code=1))
        self.assertEqual(list((self.root / "results/raw").iterdir()), [])
        self.assertEqual(self.posted, [])

    def session(self, name=HERE):
        return json.loads((self.root / name / "SESSION.json").read_text())

    def test_a_folder_comes_in_under_the_name_of_its_chip(self):
        folder = self.folder()
        self.assertIn("nothing written (--check)", self.call(folder, "--check"))
        self.assertEqual(list((self.root / "results/raw").iterdir()), [])
        said = self.call(folder)
        there = self.root / HERE
        self.assertEqual({p.name for p in there.iterdir()},
                         {"SESSION.json", "list.cells", "SKIPPED.txt", *(p.name for p in folder.glob("*.jsonl") if not p.name.startswith("."))})
        for path in there.glob("*.jsonl"):
            self.assertEqual(path.read_bytes(), (folder / path.name).read_bytes())
        self.assertIn("left behind: runner.log\n", said)
        self.assertEqual(self.posted, [[HERE, "--user", "somebody"]])
        session = self.session()
        self.assertEqual((session["device_display"], session["device_identifier"], session["device_key"]), (SHOWN, MODEL, "cloud-week-m9-ultra"))
        self.assertEqual((session["cells_expected"], session["cells_with_records"], session["records"]), (4, 3, 15))
        self.assertEqual(session["cloud_week"]["rows_without_number"][0]["reason"], "too large")
        self.assertEqual(session_check.kind_of(there.name, str(there), session_check.read_session(str(there)), [], None), session_check.JOB_HOST)

    def test_the_weekly_jobs_own_mac_is_read_as_before(self):
        own = {"schema": session_check.SESSION_SCHEMA, "job": session_check.JOB, "platform": "mac", "phase": "payload"}
        self.assertEqual(session_check.kind_of("2099-01-02-dashboard-v1-m4max-mac", str(self.base), own, [], None), "job payload")

    def test_the_same_folder_twice_goes_to_the_post_again_until_it_is_committed(self):
        folder = self.folder()
        self.ends = 1
        self.assertIn("HELD", self.call(folder, code=3))
        self.ends = 0
        self.assertIn("done: 1 folder", self.call(folder))
        self.assertEqual(len(self.posted), 2)
        subprocess.run(["git", "-C", str(self.root), "add", "results"], check=True)
        self.commit()
        self.assertIn("here and committed already", self.call(folder))
        self.assertEqual(len(self.posted), 2)
        self.ends = week.UNSEEN
        self.assertIn(week.NO_DROPS, self.call(self.folder("later", number=8, hour=9), code=week.UNSEEN))

    def test_lists_of_one_night_have_the_same_name_there_and_not_here(self):
        late, early = self.folder("list-b", number=20, hour=5), self.folder("list-a", number=10, hour=3)
        self.call(late, early)
        names = [HERE, HERE.replace("-mac", "-r2-mac")]
        self.assertEqual(self.posted, [[*names, "--user", "somebody"]])
        self.assertIn('"10-mlx-swift-0"', (self.root / names[0] / capture(FIRST_ROW)).read_text())
        self.call(late)
        self.assertEqual(self.posted[1][0], names[1])

    def test_a_folder_that_the_post_holds_back_can_stay_out_of_the_next_call(self):
        held, good = self.folder("a", number=10, hour=3), self.folder("b", number=20, hour=5)
        self.ends = 1
        self.assertIn("call again without it", self.call(held, good, code=3))
        self.ends = 0
        self.assertIn("done: 1 folder", self.call(good))
        self.assertEqual(self.posted[1], [HERE.replace("-mac", "-r2-mac"), "--user", "somebody"])

    def test_a_list_that_repeats_its_rows_comes_in(self):
        folder = self.folder(name="2099-01-02-cloud-list-a-this-mac-mac", rows=[*ROWS, *ROWS[::-1]])
        self.call(folder)
        there = "results/raw/2099-01-02-cloud-list-a-m9-ultra-mac"
        self.assertEqual((self.session(there)["cells_with_records"], self.session(there)["records"]), (6, 27))
        self.assertEqual(session_check.own_mac(os.path.basename(there)), "m9-ultra")
        cut = self.folder("cut", number=20, hour=9, rows=[*ROWS, *ROWS[::-1]])
        path = cut / capture(ROWS[0])
        path.write_text("".join(path.read_text().splitlines(keepends=True)[:4]))
        self.assertIn("1 captures have fewer runs than their row asks for", self.call(cut, code=1))

    def test_a_mac_that_nobody_has_named_is_refused(self):
        folder = self.folder()
        with mock.patch.dict(week.DEVICE_DISPLAY):
            del week.DEVICE_DISPLAY[MODEL]
            self.refused(folder, f"unknown Mac: {MODEL} ({CHIP})")
        for name in ("Mac Test (M9)", "Mac Test (M9 Max)", "Mac Test"):
            with self.subTest(name=name), mock.patch.dict(week.DEVICE_DISPLAY, {MODEL: name}):
                self.refused(folder, f"{MODEL} is {name} here, and SESSION.json says {CHIP}")
        with mock.patch.object(week, "another_chip", lambda record: True):
            self.refused(folder, "with another number of processor cores")

    def test_a_release_beside_the_pinned_one_and_the_python_package_of_mlx_come_in(self):
        rows = [ROWS[0], BESIDE, *ROWS[1:], PYTHON]
        self.call(self.folder(rows=rows, engines={**ENGINES, "litert-lm": ["v1.2.3", "v1.3.0"]}))
        self.assertEqual((self.session()["cells_with_records"], self.session()["records"]), (5, 24))
        self.call(self.folder("first", number=30, hour=9, first="mac mlx-lm maker/First-4bit short-chat anchor=1 runs=3"))

    def test_the_checked_model_files_come_along_and_the_logs_stay_there(self):
        line = {"runtime": "mlx-swift", "model_id": "maker/Small-4bit", "repo": "maker/Small-4bit", "revision": "a" * 40, "file": "", "sha256": "b" * 64, "bytes": 5}
        folder = self.folder(rows=[*ROWS, PYTHON])
        self.change(folder, lambda session: session["jobs"][0].update(model_files=[line]))
        self.call(folder)
        there = self.root / HERE
        path = there / capture(ROWS[2])
        self.assertEqual(record_conditions.model_sha256(json.loads(path.read_text().splitlines()[0]), str(path)), "b" * 64)
        path, named = there / capture(PYTHON), {"provenance": {"rawLog": f"~/week/raw/{LISTED}/{Path(capture(PYTHON)).stem}.log"}}
        self.assertFalse(session_check.log_is_lost(str(path), named, str(there), str(self.root)))
        for elsewhere in ("2099-01-02-dashboard-v1-m4max-mac", "2099-01-02-cloud-week-s26"):
            self.assertTrue(session_check.log_is_lost(str(path), named, str(there.with_name(elsewhere)), str(self.root)))

    def test_a_night_that_lost_its_power_comes_in(self):
        folder = self.folder()
        (folder / capture(ROWS[2])).write_text(written(ROWS[2], 3, hour=7))
        self.refused(folder, "measured outside the hours")
        self.change(folder, lambda s: s.update(ended=s["started"], state="partial"))       # so the next start closes it
        self.call(folder)
        self.assertEqual((self.session()["ended"], self.session()["cloud_week"]["interrupted"]), ("2099-01-02T07:03:03+00:00", True))
        far = self.folder("far", number=20, hour=9)
        (far / capture(ROWS[2])).write_text(written(ROWS[2], 23, hour=9).replace("2099-01-02", "2099-01-05"))
        self.change(far, lambda s: s.update(ended=s["started"], state="partial"))
        self.assertIn("measured outside the hours", self.call(far, code=1))

    def test_a_folder_that_is_not_whole_is_refused(self):
        def row_without_word(session):
            session["jobs"][1]["launches"][0]["reason"] = ""

        def fewer_rows(session):
            session["jobs"][0]["launches"].pop()

        def other_program(session):
            session["engines"] = {**ENGINES, "llama.cpp": ["b1"]}

        def other_day(session):
            session.update(started="2099-01-03T03:00:00+00:00", ended="2099-01-03T04:00:00+00:00")

        for number, (edit, why) in enumerate((
                (row_without_word, "Large: a row without a number or a reason"), (fewer_rows, "Small: a row without a number or a reason"),
                (other_program, "llama.cpp b99999 is not among SESSION.json's engines"), (other_day, "measured outside the hours"),
                (lambda s: s.update(rows_with_records=4), "counts 4 rows with a number of 4, its jobs 3 of 4"),
                (lambda s: s.update(state="running"), "state 'running'"), (lambda s: s.update(platform="ios"), "not a weekly run on a Mac"),
                (lambda s: s.update(ended=None), "ended None"), (lambda s: s["jobs"].pop(), "list.cells does not hold the rows"),
                (lambda s: s["mac"].update(model="Mac98,1"), "not of the Mac in SESSION.json"),
                (lambda s: s["mac"].update(anchor="none"), "1 captures are of no job"),
                (lambda s: s["jobs"][1]["captures"].append(capture(ROWS[0])), "two jobs name the same capture"),
                (lambda s: s["jobs"][0]["captures"].append("gone.jsonl"), "1 captures are not in the folder (gone.jsonl)"))):
            with self.subTest(why=why):
                folder = self.folder(f"broken-{number}")
                self.change(folder, edit)
                self.refused(folder, why)
        folder = self.folder("cut")
        path = folder / capture(ROWS[1])
        whole = path.read_text()
        path.write_text(whole[:-20])
        self.refused(folder, "does not parse: a cut folder")
        path.write_text("".join(whole.splitlines(keepends=True)[:3]))
        self.refused(folder, "1 captures have fewer runs than their row asks for")
        path.write_text(whole + whole.splitlines()[0] + "\n")
        self.refused(folder, "1 records repeat an id of the same folder")
        path.write_text("")
        self.refused(folder, "does not parse: a cut folder")
        path.unlink()
        self.refused(folder, "1 captures are not in the folder")
        (folder / "SESSION.json").write_text("{")
        self.refused(folder, "SESSION.json does not parse")
        (folder / "SESSION.json").unlink()
        self.refused(folder, "the run never closed this folder")

    def test_the_program_can_supply_the_metal_build(self):
        rows = [ROWS[0] + " drafter=" + mode for mode in ("off", "on")]
        folder = self.folder(rows=rows)
        names = [capture(row).replace(".jsonl", "_v1_2_3-metal.jsonl") for row in rows]
        for row, name in zip(rows, names):
            (folder / capture(row)).rename(folder / name)
        self.change(folder, lambda s: s["jobs"][0].update(captures=names))
        self.refused(folder, "missing capture")
        for name in names:
            path = folder / name
            records = [dict(json.loads(line), engineArtifact="gpu_accelerator=metal") for line in path.read_text().splitlines()]
            path.write_text("".join(json.dumps(r) + "\n" for r in records))
        self.assertIn("OK ", self.call(folder, "--check"))
        path.write_text(path.read_text().splitlines()[0])
        self.refused(folder, "fewer runs")

    def test_an_extra_helper_capture_has_no_measured_row(self):
        rows = [ROWS[0] + " drafter=" + mode for mode in ("off", "on")]
        folder = self.folder(rows=rows)
        extra = rows[1].replace("2048", "4096")
        (folder / capture(extra)).write_text(written(extra, 40).splitlines()[0])
        self.change(folder, lambda s: s["jobs"][0]["captures"].append(capture(extra)))
        self.refused(folder, "no measured row")

    def test_each_half_needs_its_own_runs_and_stamp(self):
        off, on = (ROWS[0] + " drafter=" + mode for mode in ("off", "on"))
        rows = [ROWS[0].replace("runs=4", "runs=1"), off, on]
        folder = self.folder(rows=rows)
        self.assertIn("OK ", self.call(folder, "--check"))
        path = folder / capture(on)
        whole = path.read_text()
        with self.subTest("short"):
            path.write_text(whole.splitlines()[0])
            self.assertIn("fewer runs", self.call(folder, "--check", code=1))
        for suffix in ("", "-drafter-off"):
            with self.subTest(stamp=suffix):
                path.write_text(whole.replace("-drafter-on", suffix, 1))
                self.assertIn("does not match its capture name", self.call(folder, "--check", code=1))
        path.write_text(whole)
        first = folder / (path.name + week.FIRST)
        first.write_text(written(on, 50).splitlines()[0])
        self.assertIn("fewer runs", self.call(folder, "--check", code=1))
        first.unlink()
        other = capture(on.replace("2048", "4096"))
        path.rename(folder / other)
        self.change(folder, lambda s: s["jobs"][0].update(captures=[capture(rows[0]), capture(off), other]))
        self.assertIn("missing capture", self.call(folder, "--check", code=1))

    def test_each_record_matches_its_capture(self):
        folder = self.folder()
        path = folder / capture(ROWS[0])
        records = [json.loads(line) for line in path.read_text().splitlines()]
        records[0]["runtime"] = "litert-lm-cpu"

        def write(changed):
            path.write_text("".join(json.dumps(rec) + "\n" for rec in [changed, *records[1:]]))

        write(records[0])
        self.assertIn("OK ", self.call(folder, "--check"))
        for change in (dict(model={"id": records[0]["model"]["id"] + "-other"}),
                       dict(task="long-chat"), dict(runtime="llama.cpp", engineVersion="b99999")):
            with self.subTest(change=change):
                write(dict(records[0], **change))
                self.assertIn("does not match its capture name", self.call(folder, "--check", code=1))

    def test_a_capture_symlink_counts_as_missing(self):
        folder = self.folder()
        path = folder / capture(ROWS[0])
        source = self.base / "capture"
        path.rename(source)
        path.symlink_to(source)
        self.refused(folder, "1 captures are not in the folder")

    def test_each_published_program_needs_an_engine_version(self):
        for runtime in ENGINES:
            with self.subTest(runtime=runtime):
                folder = self.folder(runtime, engines={name: versions for name, versions in ENGINES.items() if name != runtime})
                self.assertIn(f"{runtime} {ENGINES[runtime][0]} is not among SESSION.json's engines",
                              self.call(folder, "--check", code=1))

    def test_a_post_failure_counts_even_if_another_folder_was_refused(self):
        refused, good = self.folder("bad"), self.folder("good", number=10)
        (refused / "SESSION.json").unlink()
        self.ends = 1
        self.assertIn("HELD: dashboard_post.py ended with 1", self.call(refused, good, code=3))

    def test_a_night_without_a_number_is_refused(self):
        folder = self.folder()
        for row in ROWS:
            (folder / capture(row)).unlink()
        reason = "the run had to stop"
        self.change(folder, lambda s: s["jobs"][0].update(state="left", reason=reason, captures=[], launches=[]))
        self.change(folder, lambda s: s.update(state="partial", rows_with_records=0))
        self.refused(folder, "no row has a number")

    def test_the_first_try_of_a_row_comes_along_and_is_checked_too(self):
        folder = self.folder()
        first, model_left, given_up = (folder / (capture(row) + ".attempt1") for row in (ROWS[1], LARGE, ROWS[0]))
        first.write_text(written(ROWS[1], 50))
        model_left.write_text(written(LARGE, 51))
        given_up.write_text(written(BESIDE, 52))        # a new release that the session left for the pinned one
        self.change(folder, lambda s: s["jobs"][0]["captures"].append(capture(ROWS[1])))      # a row made again: its file is named twice
        self.assertIn(f"left behind: {model_left.name}, {given_up.name}, runner.log", self.call(folder))
        self.assertEqual((self.root / HERE / first.name).read_bytes(), first.read_bytes())
        self.assertEqual(self.session()["records"], 19)
        self.assertIn("here already", self.call(folder, "--check"))
        other = self.folder("other", number=60, hour=9)
        (other / first.name).write_text("".join(written(ROWS[1], 80, hour=9).splitlines(keepends=True)[:2]))
        self.assertIn("1 captures have fewer runs than their row asks for", self.call(other, code=1))
        (other / first.name).write_text(written(ROWS[1], 70, hour=9).replace(MODEL, "Mac98,1"))
        self.assertIn("not of the Mac in SESSION.json", self.call(other, code=1))
        (other / first.name).write_text(first.read_text().replace("2099-01-02T03", "2099-01-02T09"))
        self.assertIn("measurements that are here already: 4 in", self.call(other, code=1))

    def test_only_the_named_half_has_the_flag(self):
        line = "GATE_FAIL " + " ".join(ROWS[0].split()[1:4])
        old = line + " first='HOT' retry='HOT'\n"
        off = line + " drafter=off first='HOT' retry='HOT'\n"
        records = [("capture", n, dict(record(ROWS[0], n, 0), runtime="litert-lm" + suffix))
                   for n, suffix in enumerate(("", "-drafter-on", "-drafter-off"))]
        recs = [(path, rec) for path, _, rec in records]
        with self.subTest("session"):
            self.assertEqual(session_check.Check.row_records(old, recs), recs[:1])
            self.assertEqual(session_check.Check.row_records(off, recs), recs[-1:])
        with self.subTest("import"):
            data = (old + off).encode()
            self.assertEqual(week.flags_that_stand(data, records), data)
            self.assertEqual(week.flags_that_stand(data, records[:-1]), old.encode())

    def test_a_flag_on_a_row_without_a_number_stays_behind(self):
        folder = self.folder()
        # lines as scripts/bench_matrix_mac.sh writes them into FLAGGED.txt (the words: docs/OPERATIONS.md)
        kept = "GATE_FAIL llama.cpp maker/Small-GGUF/small-Q4_0 short-chat first='SPREAD 9.9' retry='SPREAD 8.8' (retry kept)\n"
        gone = "GATE_FAIL litert-lm maker/Large/large_int4 short-chat verdict='DEGENERATE' (the reply repeats itself)\n"
        kept += "GATE_FAIL mlx-swift maker/First-4bit short-chat first='HOT' retry='HOT' (retry kept)\n"       # the first row is of no job
        gone += "GATE_FAIL mlx-lm maker/First-4bit short-chat verdict='DEGENERATE' (the reply repeats itself)\n"       # MLX's package, the same file
        (folder / "FLAGGED.txt").write_text(gone + kept)
        self.call(folder)
        self.assertEqual((self.root / HERE / "FLAGGED.txt").read_text(), kept)
        other = self.folder("other", number=20, hour=9)
        (other / "FLAGGED.txt").write_text(gone)
        self.call(other)
        self.assertFalse((self.root / HERE.replace("-mac", "-r2-mac") / "FLAGGED.txt").exists())

    def test_a_record_that_is_here_already_is_refused(self):
        self.call(self.folder())
        again = self.folder("copy", number=0)
        path = again / capture(ROWS[0])
        path.write_text(path.read_text().replace('"1-litert-lm-3"', '"another"'))
        self.assertIn("measurements that are here already: 14 in 2099-01-02-cloud-week-m9-ultra-mac", self.call(again, code=1))
        self.assertEqual(len(self.posted), 1)

    def test_no_name_of_a_person_comes_along(self):
        folder = self.folder()
        (folder / "SKIPPED.txt").write_text("cells: /Users/somebody/list.cells\n")
        self.call(folder)
        self.assertEqual((self.root / HERE / "SKIPPED.txt").read_text(), "cells: /Users/USER/list.cells\n")
        other = self.folder("other", number=30, hour=9)
        (other / "SKIPPED.txt").write_text("cells: /Users/another/list.cells\n")
        self.assertIn("a path of a person's or a host's own folder (SKIPPED.txt)", self.call(other, code=1))
        own = self.folder("own", number=40, hour=11)
        path = own / capture(ROWS[2])
        path.write_text(path.read_text().replace('"conditions": {}', '"conditions": {"command": "/Users/somebody/run"}'))
        self.assertIn("a record would be changed by the privacy check", self.call(own, code=1))

    def test_what_is_no_folder_of_a_mac_is_refused(self):
        phone = self.folder("phone", name="2099-01-02-cloud-week-m1q-36-android")
        self.refused(phone, "the folder's name is not <date>-cloud-<name>-this-mac-mac")
        self.assertIn("no such folder", self.call(self.base / "nothing", code=2))
        folder = self.folder()
        subprocess.run(["git", "-C", str(self.root), "checkout", "-q", "-b", "other"], check=True)
        self.assertIn("the page is made from main", self.call(folder, code=2))
        self.call(folder, "--no-post")
        self.assertEqual(self.posted, [])
        self.assertIn("in results/raw already", self.call(self.root / HERE, code=2))


if __name__ == "__main__":
    unittest.main()

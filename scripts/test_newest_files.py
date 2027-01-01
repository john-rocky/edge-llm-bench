#!/usr/bin/env python3
"""scripts/newest_files.py from a new file on the Hub to its rows, against a made-up Hub, queue and answers. No network, no model.

    python3 scripts/test_newest_files.py [-k name]
"""
import copy
import csv
import hashlib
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
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import answer_check
import build_summary
import mac_times       # it finds the next one's folder
import front_files
import long_inputs
import measured_files
import model_bits
import model_list as ml
from cloud_week import mac_list, this_mac
import newer_files
import newest_files as nf
import test_newer_files
import validate_cells

RIGHT = ["42", "Paris", "Tuesday", "H2O"]


def record(ref, sha, texts=None, runtime="litert-lm", date="2026-12-24"):
    """A record as scripts/answer_check.py writes it; `texts`: the answers, by default the right ones."""
    texts = texts or [next(t for t in (want, *RIGHT, "4", "18") if answer_check.judge(t, want)) if not want.isdigit() else want
                      for _, want in answer_check.QUESTIONS]
    return {"ref": ref, "runtime": runtime, "sha256": sha, "on": "Linux x86_64", "backend": "cpu", "date": date, "time": "101010.000001",
            "engine": "litert-lm 0.21.0", "answers": [{"question": q, "expects": want, "text": t, "hit_the_limit": False}
                                                      for (q, want), t in zip(answer_check.QUESTIONS, texts)]}


class TestContexts:
    # TestCase.enterContext was added in Python 3.11.
    if not hasattr(unittest.TestCase, "enterContext"):
        def enterContext(self, manager):
            value = manager.__enter__()
            self.addCleanup(manager.__exit__, None, None, None)
            return value


class MacSummary(TestContexts):
    def mac_summary(self):
        self.summary_rows = []
        self.enterContext(mock.patch.object(mac_times.table, "SUMMARY", str(self.top)))
        self.addCleanup(mac_times._runs.cache_clear)

    def run_file(self, file, seconds, day=20, task=ml.WEEK_TEXT, **change):
        # One second to write. The prompt makes the difference.
        row = dict.fromkeys(build_summary.DEVICE_FIELDS, "")
        row.update(campaign=f"day-{day}", timestamp=f"2026-12-{day}T01:00:00Z", platform="mac", device="Mac16,9",
                   model_id=file["repo"], model_file=file["file"], model_sha256=file["sha256"], runtime=file["runtime"],
                   task=task, engine_version="v0.21.0", cold_run="False", prompt_tokens="1024", gen_tokens="256",
                   ttft_ms="", prefill_tps=str(1024 / (seconds - 1)), decode_tps="256")
        row.update(change)
        self.summary_rows.append(row)
        with (self.top / "device-runs.csv").open("w") as stream:
            writer = csv.DictWriter(stream, row.keys())
            writer.writeheader()
            writer.writerows(self.summary_rows)
        mac_times._runs.cache_clear()


class MacFiles(MacSummary, unittest.TestCase):
    """A short list for the Mac, with the public table reader and a temporary summary."""

    def setUp(self):
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        sample = Path(__file__).parent / "testdata/mac-files"
        self.enterContext(mock.patch.object(ml.model_files, "BITS_FILE", sample / "bits.json"))
        self.samples = json.loads((sample / "models.json").read_text())
        answers = {}
        for m in self.samples["models"]:
            for f in m["files"]:
                f["answers"] = {"cpu": dict(test_newer_files.PASS)}
                answers[ml.ref_of(f), f["sha256"], f["runtime"]] = copy.deepcopy(f["answers"])
        self.enterContext(mock.patch.object(ml, "records", return_value=answers))
        self.m = ml.find(self.samples, "lfm3-1.7b")
        self.m["sets"] = ml.model_files.sets_of(ml.shared_files(self.m)["files"], json.loads(ml.model_files.BITS_FILE.read_text()))
        self.d = dict(self.samples, models=[self.m])
        # The page asks for its own copy of the week, before any changes to it.
        listing = self.top / "tracked-models.json"
        listing.write_text(json.dumps(self.d))
        self.enterContext(mock.patch.object(ml, "LIST", listing))
        self.old = ml.week_files(self.d, self.m, "mac")[1]["litert-lm", "gpu"]
        self.new = next(f for f in self.m["files"] if f["file"].endswith("_int4_gpu_ekv2048.litertlm"))
        self.new["answers"] = {"gpu": test_newer_files.PASS}
        self.mac_summary()

    def job(self):
        return ml.week("mac", self.d)["jobs"][0]

    def a_week(self, f, seconds, day, **change):
        """One set of runs of a Mac's own week."""
        self.run_file(f, seconds, day, **{"campaign": f"results/raw/2026-12-{day}-cloud-week-this-mac-mac", **change})

    def with_folders(self):
        """The summary stands beside results/raw, as in a checkout."""
        self.top /= "summary"
        self.top.mkdir()
        self.enterContext(mock.patch.object(mac_times.table, "SUMMARY", str(self.top)))

    def a_night(self, f, day, run, state, reason="the program stopped", job="complete", mac="Mac16,9", at="T01:00:00+00:00", base=None, name="week-this-mac", tasks=(ml.WEEK_TEXT,),
                options="", beside=(), **more):
        """The folder of one night of a Mac's own week. state: of the row with this file, or one for each task; none where the night ended before it.
        beside: (file, state, reason) of the rows of other models in that night."""
        folder = self.top.parent / "raw" / f"{day}-cloud-{name}-mac"
        folder.mkdir(parents=True, exist_ok=True)

        def a_job(base, state, file, rows, options=""):
            ref = ml.catalog_id(file, ml.compiled_ids())
            launches = [dict(row=f"mac {file['runtime']} {ref} {task} runs=4{options}", state=one, **({} if one == "measured" else {"reason": why})) for task, one, why in rows if one]
            if state == "skipped":
                for launch in launches:
                    launch["planned_sha256"] = file["sha256"]
            # what is too large, or too much for the week, is left out before any file is looked at
            files = [] if state == "skipped" else [{"runtime": file["runtime"], "model_id": ref, "sha256": file["sha256"]}]
            return {"base": base, "state": state, "launches": launches, "model_files": files}
        states = [state] * len(tasks) if isinstance(state, str) else state
        (folder / "SESSION.json").write_text(json.dumps({"run": run, "started": day + at, "mac": {"model": mac}, "jobs": [
            a_job(base or self.m["base"], job, f, [(task, one, reason) for task, one in zip(tasks, states)], options),
            *(a_job(f"org/Other-{i}", "complete", file, [(ml.WEEK_TEXT, one, why)]) for i, (file, one, why) in enumerate(beside))], **more}))
        mac_times._runs.cache_clear()

    def front(self, runtime, task=ml.WEEK_TEXT, device="Mac16,9"):
        """(row, file, sha256) that the page has in front."""
        lines, last, _ = mac_times.runs()
        page = mac_times.standings
        page.mark_newest(lines, last)
        row, = page.build_rows(lines, last)["mac", device, "GPU", task]
        line = next(line for line in row["cells"].values() if line["arm"] == runtime)
        return row, line["file"], (line["stands"] or line)["current"]["sha256"]

    def test_unlisted_mac_front_needs_its_own_answer(self):
        front = next(f for f in self.m["files"] if f["file"] == "LFM3-1.7B-Q4_K_M.gguf")
        self.m["files"].remove(front)
        self.run_file(front, 2, model_sha256="", model_bytes=str(front["bytes"]))
        waiting = []
        with mock.patch.object(ml, "records", return_value={}):
            self.assertTrue(ml.fastest(self.d, waiting=waiting))
            new = self.m["files"][-1]
            self.assertEqual(waiting, [(self.m, new)])
            self.assertEqual((new["sha256"], new["bytes"], new["set"], new["answers"]),
                             (front["sha256"], front["bytes"], None, {}))
            self.assertNotIn(new["sha256"], [f["sha256"] for f in self.job()["files"]])
            self.assertFalse(ml.fastest(self.d))
        self.assertEqual(ml.merge_files([new], []), [dict(new, answers=front["answers"])])
        a, b, c = ({"runtime": "mlx-swift", "repo": f"mlx-community/{x}", "file": "", "sha256": x, "set": "w8"} for x in "abc")
        self.assertEqual([f["repo"][-1] for f in ml.merge_files([a, b], [c, b, a])], ["a", "b", "c"], "the Hub's order of today does not swap two equal files")
        ml.read_answers(self.d)
        self.assertEqual(new["answers"], front["answers"])
        self.assertTrue(ml.fastest(self.d))
        self.assertIn(new["sha256"], [f["sha256"] for f in self.job()["files"]])

    def test_bits_by_content_then_stored_answers(self):
        f = self.new
        self.m["files"].remove(f)
        self.run_file(f, 2)
        self.run_file(f, 3, task=ml.WEEK_FORCED)
        known = json.loads(ml.model_files.BITS_FILE.read_text())
        sha = f["sha256"]
        info = {"sha256": "0"*64, "size": f["bytes"]}
        reading = dict(known.pop(sha), files={f["file"]: info})
        with mock.patch.object(model_bits, "read_model", return_value=reading) as read, redirect_stdout(io.StringIO()):
            errors = []
            nf.front_bits(self.d, known, errors.append)
            self.assertTrue(errors)
            self.assertNotIn(sha, known)
            info["sha256"] = sha
            nf.front_bits(self.d, known, self.fail)
            nf.front_bits(self.d, known, self.fail)
            self.assertEqual((read.call_count, known[sha]["bytes"]), (2, f["bytes"]))
        with mock.patch.object(ml, "records", return_value={("other/name", sha, "litert-lm"): f["answers"]}):
            self.assertTrue(ml.fastest(self.d, known=known))
        self.assertEqual(self.m["fastest"]["litert-lm"]["ref"], ml.ref_of(f))

    def test_public_pin_must_be_complete_and_of_this_model(self):
        known = json.loads(ml.model_files.BITS_FILE.read_text())
        f = self.new
        a = dict(model_id=f["repo"], model_file=f["file"], model_sha256=f["sha256"], date="2026-12-25")
        line = dict(arm=f["runtime"], current=dict(a=a, arm=f["runtime"], rows=[dict(model_bytes="100")]))
        pin = dict(repository=f["repo"], file=f["file"], sha256="d" * 64, revision="a" * 40, grade="1")
        known[pin["sha256"]] = known[f["sha256"]]
        for field, value, why in [("grade", "test", "test"), ("grade", "3", "public"), ("repository", "-", "repository"),
                                  ("repository", "local/LFM3-1.7B", "public"), ("repository", "org/Another", "base model"),
                                  ("file", "-", "name"), ("sha256", "-", "sha256"), ("revision", "-", "revision"),
                                  ("sha256", "e" * 64, "bits")]:
            with self.subTest(field=field, value=value), mock.patch.object(ml.public_files, "find", return_value={**pin, field: value}):
                with self.assertRaisesRegex(ValueError, why):
                    mac_times.public_front(self.d, self.m, line, known)
        with mock.patch.object(ml.public_files, "find", return_value=pin):
            with mock.patch.object(mac_times.measured_files, "content_at", return_value={"sha256": "b" * 64}):
                with self.assertRaisesRegex(ValueError, "d{64}.*a{40}.*b{64}"):
                    mac_times.public_front(self.d, self.m, line, known)
            self.d["licence_readings"] = {f["repo"].lower(): [{"tag": "different"}]}
            with self.assertRaisesRegex(ValueError, "licence"):
                mac_times.public_front(self.d, self.m, line, known)
            line["current"]["rows"] = [{"model_bytes": "50000000000"}]
            with self.assertRaisesRegex(ValueError, "limit"):
                mac_times.public_front(self.d, self.m, line, known)
            line["current"]["rows"] = [{}]
            with self.assertRaisesRegex(ValueError, "size"):
                mac_times.public_front(self.d, self.m, line, known)

    def test_split_front_needs_all_the_shards(self):
        f = next(f for f in self.m["files"] if f["file"] == "LFM3-1.7B-Q4_K_M.gguf")
        names = {f"LFM3-1.7B-Q4_K_M-{i:05d}-of-00002.gguf": {"sha256": str(i) * 64, "bytes": 200} for i in (1, 2)}
        key = ml.model_bits.content_key({k: x["sha256"] for k, x in names.items()})
        known = json.loads(ml.model_files.BITS_FILE.read_text())
        known[key] = known[f["sha256"]]
        pin = dict(repository=f["repo"], file=next(iter(names)), sha256=key, revision="c" * 40, grade="1")
        a = dict(model_id=f["repo"], model_file=pin["file"], model_sha256=key, date="2026-12-25")
        line = dict(arm=f["runtime"], current=dict(a=a))
        with mock.patch.object(ml.public_files, "find", return_value=pin), mock.patch.object(mac_times.measured_files, "names_at", return_value=names):
            new = mac_times.public_front(self.d, self.m, line, known)
            self.assertEqual((new["sha256"], new["shards"], new["bytes"]), (key, 2, 400))
            names.popitem()
            with self.assertRaisesRegex(ValueError, "shards missing"):
                mac_times.public_front(self.d, self.m, line, known)

    def test_mlx_front_pins_the_folder(self):
        f = next(f for f in self.m["files"] if f["runtime"] == "mlx-swift")
        names = {"model.safetensors": {"sha256": "a" * 64, "bytes": 200}, "config.json": {"sha256": "b" * 64, "bytes": 100}}
        key = ml.model_bits.content_key({k: x["sha256"] for k, x in names.items()})
        known = json.loads(ml.model_files.BITS_FILE.read_text())
        known[key] = known[f["sha256"]]
        a = dict(model_id=f["repo"], model_file="", model_sha256="a" * 64, date="2026-12-25")
        line = dict(arm=f["runtime"], current=dict(a=a))
        pin = dict(repository=f["repo"], file="model.safetensors", sha256="a" * 64, revision="c" * 40, grade="1")
        with mock.patch.object(ml.public_files, "find", return_value=pin), mock.patch.object(mac_times.measured_files, "names_at", return_value=names):
            new = mac_times.public_front(self.d, self.m, line, known)
            self.assertEqual((new["sha256"], new["file"], new["model_type"], new["bytes"]), (key, "", f["model_type"], 200))
            line.update(repo=f["repo"], file="", current=dict(a=a, sha256=pin["sha256"]))
            self.assertTrue(mac_times.matches(line, new))
            del names["config.json"]
            with self.assertRaisesRegex(ValueError, "config"):
                mac_times.public_front(self.d, self.m, line, known)

    def test_one_mac_chooses_the_files_of_every_mac(self):
        x = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        y = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != x)
        speed = {("Mac16,9", x["sha256"]): 10, ("Mac16,9", y["sha256"]): 9, ("Mac14,2", x["sha256"]): 18, ("Mac14,2", y["sha256"]): 20}
        for day, (mac, f) in enumerate(((mac, f) for mac in ("Mac16,9", "Mac14,2") for f in (x, y)), 10):
            self.run_file(f, speed[mac, f["sha256"]], day, device=mac)
        for day in range(20, 24):       # each Mac runs a week, one after the other
            ml.fastest(self.d, f"2026-12-{day}")
            f = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
            self.assertIs(f, y)
            mac = ("Mac16,9", "Mac14,2")[day % 2]
            self.a_week(f, speed[mac, f["sha256"]], day, device=mac)
        self.assertEqual({mac: self.front("llama.cpp", device=mac)[1] for mac in ("Mac16,9", "Mac14,2")}, dict.fromkeys(("Mac16,9", "Mac14,2"), y["file"]))
        # another Mac is read only where the first one has no number of the runtime at all
        self.summary_rows[:] = [r for r in self.summary_rows if r["device"] != "Mac16,9"]
        self.run_file(x, 18, 25, device="Mac14,2")
        self.assertIn("(18.000 s vs 20.000 s, Mac14,2,", ml.fastest(self.d)[0])

    def test_each_file_has_one_time_its_newest(self):
        old = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        a, b = [f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != old][:2]
        for f, seconds, day in [(old, 10, 20), (a, 11, 20), (old, 10, 21), (b, 7, 21), (a, 2, 22), (b, 1.5, 19)]:
            self.run_file(f, seconds, day)
        self.assertIn(f"-> {ml.ref_of(a)} (2.000 s vs 10.000 s", ml.fastest(self.d)[0])     # in no set of runs with the other two

    def test_a_new_content_waits_while_the_week_keeps_the_checked_one(self):
        known = json.loads(ml.model_files.BITS_FILE.read_text())
        real, sha = ml.public_files.find, "d" * 64
        for runtime, name in (("llama.cpp", "LFM3-1.7B-Q4_K_M.gguf"), ("mlx-swift", ""), ("litert-lm", self.new["file"])):
            with self.subTest(runtime=runtime):
                self.setUp()
                base = ml.week_files(self.d, self.m, "mac")[1][runtime, "gpu" if runtime == "litert-lm" else ""]
                f = next(f for f in self.m["files"] if f["runtime"] == runtime and f["file"] == name and f is not base)
                f["mac_front"] = True
                self.run_file(base, 10)
                self.run_file(f, 5)
                self.assertTrue(ml.fastest(self.d, "2026-12-26"))
                chosen = copy.deepcopy(self.m["fastest"])
                wrong = [x for x in ml.validate(self.d, known) if "answer-check" not in x]      # the made-up answers have no record
                known[sha] = dict(known[f["sha256"]], bytes=f["bytes"])

                def find(mid, mf, s, date):
                    return dict(repository=f["repo"], file=f["file"] or "-", sha256=sha, revision="a" * 40, grade="1") if s == sha else real(mid, mf, s, date)

                self.run_file(f, 3, day=25, model_sha256=sha, model_bytes=str(f["bytes"]))
                with mock.patch.object(ml.public_files, "find", find):
                    for day in ("2026-12-27", "2027-01-20"):
                        notes, waiting = [], []
                        ml.fastest(self.d, day, notices=notes, waiting=waiting, known=known)
                        entry = next(x for x in self.m["files"] if ml.ref_of(x) == ml.ref_of(f))
                        self.assertEqual((entry["sha256"], entry["revision"], entry["earlier"]["sha256"]), (sha, "a" * 40, f["sha256"]))
                        self.assertIn(sha, [x["sha256"] for _, x in waiting])
                        self.assertTrue(any("answer check (3.000 s vs 5.000 s" in x and " at aaaaaaaaaaaa — waiting for" in x for x in notes), notes)
                        self.assertEqual(self.m["fastest"], chosen)
                        self.assertEqual([x for x in ml.validate(self.d, known) if "answer-check" not in x], wrong)
                        self.assertIn((f["sha256"], f["revision"]), [(x["sha256"], x["revision"]) for x in self.job()["files"]])
                    # the program on the Mac takes that revision from the same list
                    cells = self.top / "week.cells"
                    cells.write_text(mac_list.text(self.d, known))
                    with mock.patch.object(ml, "load", return_value=self.d):
                        item = next(x for x in this_mac.read_list(cells)[1] if x.base == self.m["base"])
                    self.assertIn((f["sha256"], f["revision"]), [(x["sha256"], x["revision"]) for x in item.files])
                    self.a_week(f, 5, 26)
                    self.assertEqual(self.front(runtime)[2], f["sha256"])       # the newer number of the other content is not the week's
                    entry["answers"] = {"gpu": test_newer_files.PASS}
                    # Without a time of its own the week runs it all the same, and the number of the earlier one stands for it.
                    self.summary_rows[:] = [r for r in self.summary_rows if r["model_sha256"] != sha]
                    self.a_week(f, 5, 26)
                    self.assertIn("passed its answers, and the week runs it from now on", " ".join(ml.fastest(self.d, "2027-01-21", known=known)))
                    self.assertFalse(ml.fastest(self.d, "2027-02-03", known=known))     # 13 days later
                    self.assertEqual([x for x in ml.validate(self.d, known) if "answer-check" not in x], wrong)
                    self.assertIn((sha, "a" * 40), [(x["sha256"], x["revision"]) for x in self.job()["files"]])
                    with mock.patch.object(ml, "load", return_value=self.d):
                        self.assertEqual(self.front(runtime)[2], f["sha256"])
                        self.a_week(f, 6, 27, model_sha256=sha, model_bytes=str(f["bytes"]))
                        self.assertEqual(self.front(runtime)[2], sha)           # its first week
                    self.assertIn("it takes the place of the earlier content", " ".join(ml.fastest(self.d, "2027-01-21", known=known)))
                    self.assertEqual([self.m["fastest"][runtime][k] for k in ("seconds", "previous_seconds", "previous")], [6, 5, ml.ref_of(f)])
                    self.assertEqual((self.m["fastest"][runtime]["sha256"], entry.get("earlier"), entry["was"]), (sha, None, [f["sha256"]]))
                    self.assertIn("a" * 40, [x["revision"] for x in self.job()["files"]])
                    # the old number leads on another task of the page: it does not bring the old content back
                    self.run_file(f, 2, day=20, task=ml.WEEK_FORCED)
                    self.assertFalse(ml.fastest(self.d, "2027-01-22", known=known))
                    self.assertEqual(entry["sha256"], sha)

    def test_an_old_front_does_not_replace_the_newer_content(self):
        f = next(f for f in self.m["files"] if f["file"] == "LFM3-1.7B-Q4_K_M.gguf")
        old = dict(f, sha256="d" * 64, revision="a" * 40)
        self.run_file(f, 5, day=22)
        self.run_file(old, 4, day=21, task=ml.WEEK_FORCED)      # the only number there, and so the page's front
        columns = list(mac_times.columns(self.m))
        self.assertEqual(len(columns), 2)
        self.assertTrue(mac_times.outdated(old, f, columns))
        self.assertFalse(mac_times.outdated(f, old, columns))
        lines = [dict(x, revision=x["revision"], since=day, sha256=x["sha256"]) for x, day in ((old, "2026-12-24"), (f, "2026-12-01"))]
        with mock.patch.object(ml.public_files, "load", return_value=({}, {f["repo"].lower(): lines}, {})):
            self.assertFalse(mac_times.outdated(old, f, []))        # the days of the table go before the days of the runs

    def test_the_hubs_new_content_of_a_gpu_file_keeps_the_checked_one(self):
        old = self.new
        new = dict(old, sha256="d" * 64, revision="a" * 40)
        with mock.patch.object(ml, "records_by_content", return_value={(old["sha256"], "litert-lm"): [old["answers"]]}):
            first, = ml.merge_files([old], [new])
            self.assertEqual((first["sha256"], first["answers"], first["earlier"]), (new["sha256"], {}, old))
            again, = ml.merge_files([first], [dict(new)])
            self.assertEqual(again, first)
            third, = ml.merge_files([first], [dict(new, sha256="e" * 64)])
            self.assertEqual(third["earlier"], old)             # the second one was never checked
            back, = ml.merge_files([first], [dict(old)])
            self.assertEqual(back, old)
            phone = dict(self.old, answers=old["answers"])
            self.assertNotIn("earlier", ml.merge_files([phone], [dict(phone, sha256="d" * 64)])[0])     # the phones keep their pairs in `beside`

    def test_a_faster_file_that_waits_is_named_with_what_it_waits_for(self):
        old = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        light = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != old)
        self.run_file(self.old, 10)
        self.run_file(self.new, 5)
        self.run_file(old, 10)
        self.run_file(light, 6)
        self.new["answers"] = {}
        for words, said in (("a lighter file of this model than MLX's, whose right answers are not counted yet", "waiting for its count of right answers"),
                            ("a lighter file of this model with fewer right answers than MLX's",) * 2, (mac_times.table.TOO_FEW,) * 2, (mac_times.table.NOT_ASKED,) * 2):
            notes = []
            with mock.patch.object(mac_times.table, "_lighter_file", side_effect=lambda arm, a, size: words * (a["model_sha256"] == light["sha256"])):
                self.assertFalse(ml.fastest(self.d, notices=notes))
            self.assertTrue(any(f"{ml.ref_of(self.new)} — waiting for GPU answer check (5.000 s vs 10.000 s" in n for n in notes), notes)
            self.assertTrue(any(f"{ml.ref_of(light)} — {said} (6.000 s vs 10.000 s, Mac16,9, {ml.WEEK_TEXT})" in n for n in notes), notes)

    def test_the_largest_saving_wins(self):
        old = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        a, b = [f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != old][:2]
        for small, large in ((a, b), (b, a)):       # whatever the order of the names
            self.m.pop("fastest", None)
            self.summary_rows.clear()
            self.a_week(old, 10, 20)
            for f, seconds in ((small, 9), (large, 5)):
                self.run_file(f, seconds)
            self.assertEqual(self.front("llama.cpp")[2], large["sha256"])       # the page's front row, before the list has changed
            notes = []
            said, = ml.fastest(self.d, notices=notes)
            self.assertIn(f"{ml.ref_of(old)} -> {ml.ref_of(large)} ", said)
            self.assertTrue(any(f"{ml.ref_of(small)} — gain below 5% against {ml.ref_of(large)} (9.000 s vs 5.000 s, Mac16,9" in n for n in notes), notes)

    def test_a_changed_content_ends_the_choice(self):
        old = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        f = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != old)
        self.run_file(old, 10)
        self.run_file(f, 5)
        self.assertTrue(ml.fastest(self.d))
        self.assertIs(ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""], f)
        with mock.patch.dict(f, sha256="d" * 64):       # its answers pass too: the content alone ends it
            self.assertEqual(ml.mac_choices(self.d, self.m), {})
            self.assertIs(ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""], old)

    def test_no_ring_of_files(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        b, c = [f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first][:2]
        two_tasks = [(first, 10, 10, ml.WEEK_TEXT), (b, 9.3, 10, ml.WEEK_TEXT), (first, 8, 10, ml.WEEK_FORCED),
                     (b, 9.5, 10, ml.WEEK_FORCED), (c, 8.8, 10, ml.WEEK_FORCED)]
        three_sets = [(first, 10, 10, ml.WEEK_TEXT), (b, 9.4, 10, ml.WEEK_TEXT), (b, 10, 11, ml.WEEK_TEXT),
                      (c, 9.4, 11, ml.WEEK_TEXT), (c, 10, 12, ml.WEEK_TEXT), (first, 9.4, 12, ml.WEEK_TEXT)]
        steady = {first["sha256"]: (9.7, 8), b["sha256"]: (9.7, 9.5), c["sha256"]: (9.7, 8.8)}
        for ring in (two_tasks, three_sets):
            self.m.pop("fastest", None)
            self.summary_rows.clear()
            for f, seconds, day, task in ring:
                self.run_file(f, seconds, day, task=task)
            with self.subTest(ring=len(ring)):
                ran = []
                for day in range(20, 25):       # five weeks, two starts of the program before each
                    ml.fastest(self.d)
                    self.assertFalse(ml.fastest(self.d))
                    ran.append(ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""])
                    for task, seconds in zip(ml.TASKS["mac"], steady[ran[-1]["sha256"]]):
                        self.a_week(ran[-1], seconds, day, task=task)
                    self.assertEqual(self.front("llama.cpp")[2], ran[-1]["sha256"])     # page and list name one file
                self.assertEqual(len({f["sha256"] for f in ran}), 1)

    def test_a_file_without_a_text_number_needs_the_best_native_one(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        b, c = [f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first][:2]
        self.run_file(first, 10)
        self.run_file(first, 10, task=ml.WEEK_FORCED)
        self.run_file(c, 9, task=ml.WEEK_FORCED)
        with mock.patch.dict(self.m):
            self.assertIn(f"-> {ml.ref_of(c)} (9.000 s vs 10.000 s, Mac16,9, {ml.WEEK_FORCED}", ml.fastest(self.d)[0])
        self.m.pop("fastest", None)
        self.run_file(b, 10)
        self.run_file(b, 8, task=ml.WEEK_FORCED)        # not taken itself: on the text it is no shorter than today's file
        notes = []
        self.assertFalse(ml.fastest(self.d, notices=notes))
        self.assertTrue(any(f"{ml.ref_of(c)} — no number on {ml.WEEK_TEXT}, and another file is shorter on {ml.WEEK_FORCED}" in n for n in notes), notes)

    def test_the_page_asks_what_the_week_asks(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        c = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first)
        self.a_week(first, 10, 20)
        self.run_file(c, 5, 19)
        failed = {"cpu": dict(test_newer_files.PASS, usable=False)}
        for answers, usable, why in (({}, False, "not checked yet"), (failed, False, "cannot be used"), (c["answers"], True, "")):
            with self.subTest(why=why), mock.patch.dict(c, answers=answers), mock.patch.object(ml, "load", return_value=self.d):
                row, _, sha = self.front("llama.cpp")
                self.assertEqual(sha, (c if usable else first)["sha256"])
                self.assertIn((first if usable else c)["file"], [x["file"] for x in row["older"]])      # in the fold, with its number
                self.assertEqual([(why in x[3], x[0]["file"]) for x in row["waiting"].get("llama.cpp", ())], [] if usable else [(True, c["file"])])
                self.m.pop("fastest", None)
                self.assertEqual(bool(ml.fastest(self.d)), usable)

    def renew(self, f, sha, revision, passes=True):
        """The Hub has another content under the name of a file in the list: its new entry."""
        self.known[sha] = dict(self.known[f["sha256"]], bytes=f["bytes"])
        i = next(i for i, x in enumerate(self.m["files"]) if ml.ref_of(x) == ml.ref_of(f))
        old = self.m["files"][i]
        new = dict({k: v for k, v in old.items() if k not in ("earlier", "was")}, sha256=sha, revision=revision, answers={"gpu": test_newer_files.PASS} if passes else {})
        self.m["files"][i] = ml.renewed_content(old, new)
        return self.m["files"][i]

    def chosen(self, seconds=5):
        """(the listed llama.cpp file, another one that takes its place by its time)"""
        self.known = json.loads(ml.model_files.BITS_FILE.read_text())
        base = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        f = next(f for f in self.m["files"] if f["file"] == "LFM3-1.7B-Q4_K_M.gguf")
        self.run_file(base, 10, 20)
        self.run_file(f, seconds, 20)
        self.assertTrue(ml.fastest(self.d, "2026-12-21", known=self.known))
        return base, f

    def runs_next(self, runtime="llama.cpp"):
        return next(f["sha256"] for (r, _), f in ml.week_files(self.d, self.m, "mac")[1].items() if r == runtime)

    def test_a_new_content_that_gets_no_number_gives_the_place_back_after_two_weekly_runs(self):
        self.with_folders()
        _, f = self.chosen()
        new = self.renew(f, "d" * 64, "a" * 40)
        self.assertIn("the week runs it from now on", ml.fastest(self.d, "2026-12-23", known=self.known)[0])
        self.assertFalse(ml.fastest(self.d, "2027-02-23", known=self.known))        # the Mac was off for two months
        for day in ("23", "24", "25"):      # a run of the day itself may have had the list before; the two nights are one weekly run
            self.a_week(new, 5, day, text_check="FAIL:repeat")
            self.a_night(new, f"2026-12-{day}", "0007", "measured")
            self.assertFalse(ml.fastest(self.d, "2027-02-23", known=self.known))
        self.assertEqual(self.runs_next(), new["sha256"])
        self.a_night(new, "2026-12-29", "0008", "failed", job="failed")
        said, = ml.fastest(self.d, "2027-02-23", known=self.known)
        self.assertIn("at aaaaaaaaaaaa got no number in 2 weekly runs: the week runs the earlier content again", said)
        notes = []
        for day in ("2027-02-23", "2027-03-01"):        # it is never counted again
            self.assertFalse(ml.fastest(self.d, day, notices=notes, known=self.known))
            self.assertEqual((self.runs_next(), new["earlier"]["ran_until"]), (f["sha256"], None))
        self.assertTrue(any("got no number in 2 weekly runs, and the week runs the earlier content" in n for n in notes), notes)
        with mock.patch.object(ml, "load", return_value=self.d):
            self.assertEqual(self.front("llama.cpp")[2], f["sha256"])
        self.run_file(new, 4, 30)       # a time from outside the week still counts
        self.assertIn("it takes the place of the earlier content", ml.fastest(self.d, "2027-03-02", known=self.known)[0])
        self.assertEqual((self.runs_next(), "earlier" in new, self.m["fastest"]["llama.cpp"]["seconds"]), (new["sha256"], False, 4))

    def test_a_week_counts_once_and_only_by_the_files_own_doing(self):
        self.with_folders()
        _, f = self.chosen()
        other = next(x for x in self.m["files"] if x["runtime"] == "llama.cpp" and ml.passed(x) and x is not f)
        new = self.renew(f, "d" * 64, "a" * 40)
        ml.fastest(self.d, "2026-12-23", known=self.known)

        def count(*nights):
            """How many weeks count against it after these nights (day, run, state, the rest)."""
            shutil.rmtree(self.top.parent / "raw", ignore_errors=True)
            for i, (day, run, state, *more) in enumerate(nights):
                self.a_night(**{**dict(f=new, day=day, run=run, state=state, name=f"week-this-mac-r{i}"), **(more[0] if more else {})})
            return mac_times.runs_without_number(self.m, new, "2026-12-23")
        two, busy = ("2026-12-29", "0007", "failed"), "other programs used 3.1 processor cores"
        both, large = {"tasks": ml.TASKS["mac"]}, "too large for this Mac: 9.0 GB file, 8 GB memory"
        trial = "the file (9.0 GB) is larger than this Mac's memory, partly read from disk, and its trial run failed: "
        for want, *nights in (
                (1, two),
                (1, two, ("2026-12-29", "0008", "failed", {"at": "T08:00:00+00:00"}), ("2026-12-29", "0009", "failed", {"at": "T15:00:00+00:00"})),     # started again
                (1, two, ("2026-12-31", "0008", "failed")),                                                         # another run in the same week
                (1, ("2027-01-03", "0007", "failed", {"at": "T20:00:00+00:00"}), ("2027-01-04", "0008", "failed")),     # started again after midnight, on a Monday
                (1, ("2027-01-03", "0007", "left"), ("2027-01-04", "0007", "failed"), ("2027-01-03", "0006", "failed")),
                (1, ("2027-01-01", "0007", "failed"), ("2027-01-05", "0007", "failed")),        # one run that goes on in the next week
                (2, ("2027-01-01", "0007", "failed"), ("2027-01-05", "0007", "failed"), ("2027-01-08", "0008", "failed")),      # ... in which the next run begins
                (2, two, ("2027-01-05", "0008", "failed")),
                (2, ("2027-01-03", "0007", "failed"), ("2027-01-10", "0008", "failed")),
                (0, ("2026-12-23", "0007", "failed"), ("2026-12-23", "0007", "failed")),                    # the day on which the list changed
                (0, ("2026-12-29", "0007", "disturbed", {"reason": busy}), ("2027-01-05", "0008", "disturbed", {"reason": busy})),
                (1, ("2026-12-29", "0007", "disturbed", {"reason": busy}), ("2026-12-30", "0007", "failed")),       # its second night
                (0, ("2026-12-29", "0007", ("failed", "disturbed"), both)),         # the other task might have given its number
                (1, ("2026-12-29", "0007", ("failed", "failed"), both)),
                (1, ("2026-12-29", "0007", ("failed", "left out"), dict(both, reason="excluded"))),
                (0, ("2026-12-29", "0007", "failed", {"tasks": (ml.WEEK_SHORT,)})),     # no task that gives a file its time
                (0, ("2026-12-29", "0007", "left out", {"reason": "left out: 30 GB of files do not fit into what is left of the 200 GB of a week (disk_gb)", "job": "skipped"})),
                (1, ("2026-12-29", "0007", "left out", {"reason": large, "job": "skipped"})),
                (1, ("2026-12-29", "0007", "left out", {"reason": trial + "the runner ended with code 1"})),
                (0, ("2026-12-29", "0007", "left out", {"reason": trial + "macOS moved 300 MB of memory to the disk"})),
                (0, ("2026-12-29", "0007", "", {"job": "left"})),                   # the night ended before this model
                (0, ("2026-12-29", "0007", "failed", {"job": "left"})),             # ... or in the middle of it: the next night starts it again
                (0, ("2026-12-29", "0007", "failed", {"f": other})),                # its list had another file
                (0, ("2026-12-29", "0007", "failed", {"base": "org/Another"})),
                (0, ("2026-12-29", "0007", "measured")),                            # its numbers are not in the summary yet
                (0, ("2026-12-29", "0007", "failed", {"mac": "Mac14,2"})),          # another Mac than the one that chooses the files
                (0, ("2026-12-29", "0007", "failed", {"look": True}))):             # no weekly run
            self.assertEqual(count(*nights), want, nights)
        self.a_week(new, 5, 28, text_check="FAIL:repeat", campaign="results/raw/2026-12-28-cloud-week-this-mac-r0-mac")
        self.assertEqual(count(("2026-12-28", "0007", "measured")), 1)              # a reply that cannot be used
        count()
        self.a_week(new, 5, 30, text_check="FAIL:repeat")
        self.assertEqual(mac_times.runs_without_number(self.m, new, "2026-12-23"), 0)     # without the folder nobody knows why
        folder = self.top.parent / "raw/2026-12-29-cloud-week-this-mac-mac"
        folder.mkdir(parents=True)
        (folder / "SESSION.json").write_text("{")
        self.assertEqual(mac_times.runs_without_number(self.m, new, "2026-12-23"), 0)

        for nights, words in (((("2026-12-29", "0007", "disturbed", {"reason": busy}), ("2027-01-05", "0008", "disturbed", {"reason": busy})),
                               f"it has no number yet, for the Mac was in use when its turn came ({busy}), and the one of the earlier content stands for it"),
                              ((("2026-12-29", "0007", "disturbed", {"reason": "the Mac slept for 40 s"}),), "it has no number yet, for its launches were set aside (the Mac slept for 40 s), and"),
                              ((("2026-12-29", "0007", "disturbed", {"reason": busy}), ("2027-01-05", "0008", "failed")), "it has no number yet, and the one of")):
            count(*nights)
            notes = []
            self.assertFalse(ml.fastest(self.d, "2027-01-06", notices=notes, known=self.known))
            self.assertEqual(self.runs_next(), new["sha256"])
            self.assertTrue(any(words in n for n in notes), (words, notes))

    def test_a_skip_counts_only_for_its_planned_content(self):
        self.with_folders()
        _, old = self.chosen()
        new = self.renew(old, "d" * 64, "a" * 40)
        self.assertEqual(ml.catalog_id(old, ml.compiled_ids()), ml.catalog_id(new, ml.compiled_ids()))
        day = "2026-12-29"
        self.a_night(old, day, "0007", "left out", reason="too large for this Mac: 9.0 GB file, 8 GB memory", job="skipped")
        path = self.top.parent / "raw" / f"{day}-cloud-week-this-mac-mac" / "SESSION.json"
        session = json.loads(path.read_text())
        launch = session["jobs"][0]["launches"][0]
        sha = launch.pop("planned_sha256")
        for planned, expected in ((False, (0, 0)), (True, (1, 0))):
            with self.subTest(planned=planned):
                if planned:
                    launch["planned_sha256"] = sha
                path.write_text(json.dumps(session))
                counted = tuple(mac_times.runs_without_number(self.m, f, "2026-12-23") for f in (old, new))
                self.assertEqual(counted, expected)

    def test_a_program_that_cannot_start_does_not_count_against_its_only_file(self):
        self.with_folders()
        _, f = self.chosen()
        file_errors = ("the file could not be opened", "/models/model.gguf: Permission denied", "/models/mlx-folder: Permission denied", f"{Path(f['file']).stem}: Permission denied",
                       "hub/models--org--name/snapshots/1a2b/weights: Permission denied", "[Errno 13] Permission denied: '/Volumes/Work Disk/models/weights'",
                       "/Volumes/Work Disk/models/weights: Permission denied", "zsh: permission denied: /Volumes/Work Disk/models/weights",
                       "/Volumes/Work Disk/Q4_K_M-copy/config.py: Permission denied", "yardstick: permission denied: /Volumes/Work Disk/models/weights",
                       "llama-server: error: /Volumes/Work Disk/weights: Permission denied")
        for reason in ("Library not loaded: libggml.dylib", "dyld[142]: missing symbol", "No module named mlx_lm", "llama-cli: command not found",
                       "llama-cli: cannot execute", "/tmp/new/yardstick: Permission denied", "./llama-cli: Permission denied", "zsh: permission denied: ./llama-cli", "/opt/models-tools/llama-cli: Permission denied",
                       f"/opt/{ml.catalog_id(f, ml.compiled_ids()).split('/')[-1]}-tools/llama-cli: Permission denied",
                       "/Volumes/Work Disk/bin/llama-cli: Permission denied", "[Errno 13] Permission denied: '/Volumes/Work Disk/bin/llama-cli'", *file_errors):
            with self.subTest(reason=reason):
                self.a_night(f, "2026-12-29", "0007", "failed", reason=reason)
                count = mac_times.runs_without_number(self.m, f, "2026-12-23")
                why = mac_times.set_aside(self.m, f, "2026-12-23")
                if reason in file_errors:
                    self.assertEqual((count, why), (1, ""))
                else:
                    self.assertEqual(count, 0)
                    self.assertIn("program", why)
                    self.assertIn(reason, why)

    def test_a_measured_row_needs_its_own_task_in_the_summary(self):
        self.with_folders()
        _, f = self.chosen()
        self.a_night(f, "2026-12-29", "0007", "measured")
        self.a_week(f, 5, 29, task=ml.WEEK_SHORT)
        self.assertEqual(mac_times.runs_without_number(self.m, f, "2026-12-23"), 0)
        self.a_week(f, 5, 29, task=ml.WEEK_TEXT, text_check="FAIL:repeat")
        self.assertEqual(mac_times.runs_without_number(self.m, f, "2026-12-23"), 1)

    def test_a_night_counts_for_nothing_where_something_else_kept_the_number_away(self):
        self.with_folders()
        _, f = self.chosen()
        one = dict(f, repo="org/Other-1", sha256="1" * 64)
        two = dict(f, repo="LiquidAI/Other-2", sha256="2" * 64)
        mlx = next(x for x in self.m["files"] if x["runtime"] == "mlx-swift")
        old = copy.deepcopy(f)
        new = self.renew(f, "d" * 64, "a" * 40)
        ml.fastest(self.d, "2026-12-23", known=self.known)

        # the words as the week writes them
        with mock.patch.object(this_mac.measured_files, "missing_volume", return_value="/Volumes/Models"), mock.patch.object(this_mac.compare, "snapshot", return_value=Path("/x")):
            gone = this_mac.away([dict(new, ref=ml.ref_of(new))], lambda words: None)

        def trial(memory, why="the program ended with code 137"):
            """A file of 9 GB on a Mac with so much memory, 3 GB of it free."""
            with mock.patch.object(this_mac.compare, "memory_bytes", return_value=memory * 1e9):
                live = mock.Mock(mac=mock.Mock(read=lambda: mock.Mock(available=3e9)))
                return f"{this_mac.Session.larger_than_free(live, mock.Mock(files=[dict(new, bytes=9e9)]), 'llama.cpp')}, and its trial run failed: {why}"
        stop, start, both = "the program ended with code 134", "Library not loaded", dict(tasks=ml.TASKS["mac"])
        all_stopped, one_runs = [(one, "failed", stop), (two, "failed", stop)], [(one, "failed", stop), (two, "measured", "")]
        disk = "the disk with the file was not connected when its turn came"
        held = "other programs held the memory when its turn came (the file (9.0 GB) is larger than this Mac's free memory (3.0 GB))"
        broken = f"every file of this runtime stopped in that night ({stop})"
        for weeks, why, state, night, *before in (
                (2, "", "failed", {}),
                (0, disk, "failed", dict(reason=gone)),
                (0, disk, "left out", dict(reason=trial(8, gone))),
                (0, held, "left out", dict(reason=trial(16))),
                (0, held, "left out", dict(reason=trial(16, "macOS moved 300 MB of memory to the disk"))),
                (2, "", "left out", dict(reason=trial(8))),
                (2, "", "left out", dict(reason="too large for this Mac: 9.0 GB file, 8 GB memory", job="skipped", beside=all_stopped)),
                (0, broken, "failed", dict(reason=stop, beside=[*all_stopped, (mlx, "measured", "")])),
                (0, broken, "failed", dict(both, reason=stop, beside=all_stopped)),
                (0, f"every file of this runtime stopped in that night ({trial(8, stop)})", "left out", dict(reason=trial(8, stop), beside=all_stopped)),
                (2, "", "failed", dict(reason=stop, beside=one_runs)),
                *((0, f"the program could not start in that night ({start})", "failed", dict(reason=start, beside=[beside])) for beside in (
                    (mlx, "failed", start), (one, "failed", start), (one, "left out", "too large for this Mac: 9.0 GB file, 8 GB memory"), (one, "left out", trial(16)))),
                (2, "", "failed", dict(reason=start, beside=one_runs)),     # the program did start in that night, with another file
                (0, f"the program could not start in that night ({start})", "failed", dict(reason=start), one_runs),     # it did in the night before
                (2, "", "failed", dict(reason="the runner ended with code 1", beside=[(mlx, "failed", stop)])),
                (2, "", "failed", dict(reason=stop, beside=[(one, "failed", gone), (two, "disturbed", "other programs used 3.1 processor cores")])),     # they say nothing of the program
                (2, "", "failed", dict(reason=stop, beside=[(one, "left out", trial(16)), (two, "left out", trial(8, "macOS moved 300 MB of memory to the disk"))])),
                (2, "", ("failed", "failed", "measured"), dict(tasks=(*ml.TASKS["mac"], ml.WEEK_SHORT), reason=stop, beside=all_stopped)),      # the program runs with this file, on a short text
                (0, broken, "failed", dict(reason=stop), all_stopped),      # alone in its night: the other nights of the same run know it
                (2, "", "failed", dict(reason=stop), one_runs),
                (2, "", "failed", dict(reason=stop, beside=[(one, "measured", "")]), all_stopped),      # its own night goes first
                (0, broken, "failed", dict(reason=stop, beside=all_stopped), one_runs),     # as after an update of macOS between the two nights
                (0, "", "left out", dict(reason="left out: 30 GB of files do not fit into what is left of the 200 GB of a week (disk_gb)", job="skipped")),
                (0, "its newest night ran another content of the file", "failed", dict(f=old)),
                (0, "", "failed", dict(f=next(x for x in self.m["files"] if x["runtime"] == "llama.cpp" and ml.passed(x) and x is not new))),       # another file of the model
                (0, "", "failed", dict(options=" beside=b13642"))):     # the row of a release beside the pinned one says nothing of the pinned one
            with self.subTest(weeks=weeks, why=why, state=state, night=night, before=before):
                shutil.rmtree(self.top.parent / "raw", ignore_errors=True)
                for monday, tuesday, run in (("2026-12-28", "2026-12-29", "0007"), ("2027-01-04", "2027-01-05", "0008")):
                    if before:
                        self.a_night(new, monday, run, "", job="left", beside=before[0])
                    self.a_night(**{**dict(f=new, day=tuesday, run=run, state=state), **night})
                self.assertEqual(mac_times.runs_without_number(self.m, new, "2026-12-23"), weeks)
                self.assertEqual(mac_times.set_aside(self.m, new, "2026-12-23"), why)
        # one week of the new content and one of the content before it are one. And it stays in the week, with the reason in its line
        shutil.rmtree(self.top.parent / "raw")
        self.a_night(new, "2026-12-29", "0007", "failed")
        self.a_night(old, "2027-01-05", "0008", "failed")
        self.assertEqual(mac_times.runs_without_number(self.m, new, "2026-12-23"), 1)
        self.a_night(new, "2027-01-05", "0008", "failed", reason=stop, beside=all_stopped)
        notes = []
        self.assertFalse(ml.fastest(self.d, "2027-01-06", notices=notes, known=self.known))
        self.assertTrue(any(f"it has no number yet, for {broken}, and the one of the earlier content stands for it" in n for n in notes), notes)
        self.assertEqual(self.runs_next(), new["sha256"])

    def test_the_next_best_file_runs_where_the_earlier_content_is_not_the_best(self):
        self.with_folders()
        base, f = self.chosen()
        new = self.renew(f, "d" * 64, "a" * 40)
        ml.fastest(self.d, "2026-12-23", known=self.known)
        for day, run in (("25", "0007"), ("29", "0008")):
            self.a_night(new, f"2026-12-{day}", run, "failed")
        self.run_file(base, 4, 24)
        self.assertIn(f"-> {ml.ref_of(base)} (4.000 s vs 5.000 s", ml.fastest(self.d, "2027-01-06", known=self.known)[-1])
        self.assertEqual((self.runs_next(), new["earlier"]["ran_until"]), (base["sha256"], None))
        # the choice of that very day is of the content that runs again
        new["earlier"]["ran_until"] = "2026-12-23"
        self.run_file(base, 9, 26)
        self.assertIn(f"-> {ml.ref_of(f)} (5.000 s vs 9.000 s", ml.fastest(self.d, "2027-01-06", known=self.known)[-1])
        self.assertEqual((self.runs_next(), self.m["fastest"]["llama.cpp"]["sha256"]), (f["sha256"], f["sha256"]))

    def test_a_new_content_too_short_for_both_tasks_never_gets_the_place(self):
        self.known = json.loads(ml.model_files.BITS_FILE.read_text())
        self.run_file(self.old, 10)
        self.run_file(self.new, 5)
        ml.fastest(self.d, "2026-12-21", known=self.known)
        short = next(sha for sha, x in ml.litertlm_context.listed().items() if x["fixed"] and x["tokens"] <= 1024)
        self.renew(self.new, short, "a" * 40)
        notes = []
        self.assertFalse(ml.fastest(self.d, "2026-12-23", notices=notes, known=self.known))
        self.assertEqual(self.runs_next("litert-lm"), self.new["sha256"])
        self.assertTrue(any("it is too short for both tasks, and the week runs the earlier content" in n for n in notes), notes)

    def test_two_new_contents_keep_the_one_with_the_number(self):
        _, f = self.chosen()
        self.renew(f, "d" * 64, "a" * 40)
        ml.fastest(self.d, "2026-12-23", known=self.known)
        third = self.renew(f, "e" * 64, "b" * 40, passes=False)
        self.assertEqual(third["earlier"], f)       # with no clock: the one of the content between them ended with it
        self.assertFalse(ml.fastest(self.d, "2026-12-25", known=self.known))
        self.assertEqual(self.runs_next(), f["sha256"])
        third["answers"] = {"gpu": test_newer_files.PASS}
        self.assertIn("at bbbbbbbbbbbb passed its answers", ml.fastest(self.d, "2027-01-20", known=self.known)[0])
        self.assertEqual((self.runs_next(), third["earlier"]["ran_until"]), ("e" * 64, "2027-01-20"))
        self.assertNotIn("earlier", self.renew(f, f["sha256"], f["revision"]))      # the Hub goes back to it

    def test_beside_a_failed_file_of_the_week_only_a_checked_one_leads(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        c, third = [f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first][:2]
        self.a_week(first, 10, 20, text_check="FAIL:repeat")
        self.a_week(next(f for (r, _), f in ml.week_files(self.d, self.m, "mac")[1].items() if r == "mlx-swift"), 10, 20)
        self.run_file(c, 5, 19)
        failed = {"cpu": dict(test_newer_files.PASS, usable=False)}
        for slower in (False, True):
            if slower:
                self.run_file(third, 8, 19)
            for answers, why in (({}, "not checked yet"), (failed, "cannot be used"), (c["answers"], "")):
                with self.subTest(slower=slower, why=why), mock.patch.dict(c, answers=answers), mock.patch.object(ml, "load", return_value=self.d):
                    row, _, sha = self.front("llama.cpp")
                    cell = row["cells"]["llama.cpp"]
                    if why and not slower:      # the place is empty, and the week's own file says why
                        self.assertEqual((sha, cell["current"]["decode_tps"], "llama.cpp" in row["eligible"]), (first["sha256"], None, False))
                        self.assertIn("failed the text check", mac_times.standings.why_empty(cell["current"], "decode_tps"))
                        self.assertNotIn("llama.cpp", mac_times.standings.marks(row, "decode_tps").marks)
                    else:
                        self.assertEqual(sha, (third if why else c)["sha256"])
                        self.assertEqual([x[3] for x in row["waiting"].get("llama.cpp", ())], [f"a file whose answers {'are ' * (why[:3] == 'not')}{why}"] * bool(why))
        # where the week ran nothing of this runtime on the task, the reason is another one
        self.summary_rows.clear()
        self.a_week(first, 10, 20, task=ml.WEEK_FORCED)
        self.run_file(c, 5, 19)
        with mock.patch.dict(c, answers={}), mock.patch.object(ml, "load", return_value=self.d):
            row = self.front("llama.cpp")[0]
        cell = row["cells"]["llama.cpp"]
        self.assertEqual(mac_times.standings.why_empty(cell["current"], "decode_tps"), "No file with checked answers has a number here. See Other files of these models.")
        self.assertEqual([x["file"] for x in row["older"]], [c["file"]])
        self.assertEqual(front_files.beside_the_week({("mac", "Mac16,9", "GPU", ml.WEEK_TEXT): [row]}), (1, []))     # an empty place shows no other file

    def test_the_week_keeps_a_number_that_may_not_lead_with_its_note(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        c = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first)
        rivals = [f for (r, _), f in ml.week_files(self.d, self.m, "mac")[1].items() if r != "llama.cpp"]
        loops, bad = {"run_flags": "reply-repeats-itself"}, {"cpu": dict(test_newer_files.PASS, usable=False)}

        def cell(*runs, **answers):
            self.summary_rows.clear()
            for add, file, seconds, change in ((self.run_file, x, s, {}) for x, s in zip(rivals, (20, 11))):
                add(file, seconds, 19, **change)
            for week, file, seconds, change in runs:
                (self.a_week if week else self.run_file)(file, seconds, 20 if week else 19, **change)
            with mock.patch.dict(first, answers=answers.get("first", first["answers"])), mock.patch.dict(c, answers=answers.get("c", c["answers"])), \
                    mock.patch.object(ml, "load", return_value=self.d):
                row, _, sha = self.front("llama.cpp")
                kept = mac_times.shown(row["cells"]["llama.cpp"])["current"]
                marks = {row["cells"][rt]["arm"]: x for rt, x in mac_times.standings.marks(row, "decode_tps").marks.items()}
            return ({first["sha256"]: "first", c["sha256"]: "c"}[sha], kept["decode_tps"], "llama.cpp" in row["eligible"]), marks, mac_times.standings.why_empty(kept, "decode_tps")
        before, after = cell((False, first, 8, loops)), cell((True, first, 8, loops))
        self.assertEqual(after[0], ("first", 256, False))
        self.assertEqual(after[1], before[1])       # the other runtimes look as they did before the week
        self.assertEqual(cell((True, first, 8, loops), (False, c, 5, loops))[0], ("first", 256, False))
        self.assertEqual(cell((True, first, 8, loops), (False, c, 5, {}))[0], ("c", 256, True))
        self.assertEqual(cell((True, first, 8, {"text_check": "FAIL:repeat"}), (False, c, 5, loops))[0], ("c", 256, False))
        self.assertEqual(cell((True, first, 8, loops), (False, c, 5, loops), first=bad)[0], ("c", 256, False))
        # the week's number also stays after the Hub has another content of its file, or the list does not have the file any more
        i = next(i for i, x in enumerate(self.m["files"]) if x is first)
        for passes in (True, False):
            self.m["files"][i] = dict(first, sha256="d" * 64, revision="a" * 40, answers=first["answers"] if passes else {})
            for note, seen in ((loops, False), ({}, True)):
                self.assertEqual(cell((True, first, 8, note), (False, c, 9, loops))[0], ("first", 256, seen), (passes, note))
        del self.m["files"][i]
        for note, seen in ((loops, False), ({}, True)):
            self.assertEqual(cell((True, first, 8, note), (False, c, 9, loops))[0], ("first", 256, seen), note)
        with mock.patch.object(ml, "broken_records", return_value={first["sha256"]}):       # but not one that is known to answer wrongly
            self.assertEqual(cell((True, first, 8, loops), (False, c, 9, loops))[0], ("c", 256, False))
        self.m["files"].insert(i, first)
        # no checked file has a number: the place is empty
        got = cell((True, first, 8, loops), (False, c, 5, {}), first=bad, c=bad)
        self.assertEqual((got[0][1:], got[2]), ((None, False), "No file with checked answers has a number here. See Other files of these models."))

    def test_a_file_whose_answers_failed_never_leads_whatever_the_list_says_by_now(self):
        for runtime in ("llama.cpp", "litert-lm", "mlx-swift"):
            first = next(f for (r, _), f in ml.week_files(self.d, self.m, "mac")[1].items() if r == runtime)
            c = next(f for f in self.m["files"] if f["runtime"] == runtime and ml.passed(f) and f != first)
            i = next(i for i, x in enumerate(self.m["files"]) if x is first)
            renewed = dict(first, sha256="d" * 64, revision="a" * 40)
            for now in ([first], [renewed], [dict(renewed, answers={})], []):
                self.m["files"][i:i + 1] = now
                for failed in (False, True):
                    with self.subTest(runtime=runtime, now=now and now[0]["sha256"][:4], failed=failed), mock.patch.object(ml, "load", return_value=self.d), \
                            mock.patch.object(ml, "broken_records", return_value={first["sha256"]} if failed else set()):
                        self.summary_rows.clear()
                        self.a_week(first, 8, 20)
                        row = self.front(runtime)[0]
                        number, = (mac_times.shown(x)["current"]["decode_tps"] for x in row["cells"].values() if x["arm"] == runtime)
                        self.assertEqual(number, None if failed else 256)
                        self.run_file(c, 9, 19)     # a slower one with checked answers has the place then
                        row, _, sha = self.front(runtime)
                        self.assertEqual(sha, (c if failed else first)["sha256"])
                        waits = [x[3] for found in row["waiting"].values() for x in found]
                        self.assertEqual(waits, ["a file whose answers cannot be used"] * failed)
                self.m["files"][i:i + len(now)] = [first]

    def test_an_unlisted_weekly_file_is_checked_by_its_dated_content(self):
        f = next(f for f in self.m["files"] if f["file"] == "LFM3-1.7B-Q4_K_M.gguf")
        self.m["files"].remove(f)
        self.a_week(f, 5, 20, model_sha256="")
        self.enterContext(mock.patch.object(ml, "load", return_value=self.d))
        line, = mac_times.runs()[0]
        self.assertEqual((line["current"]["sha256"], mac_times.asked.identity(line)), ("", f["sha256"]))
        with mock.patch.object(ml, "broken_records", return_value={f["sha256"]}):
            row, _, _ = self.front("llama.cpp")
            self.assertIsNone(mac_times.shown(row["cells"]["llama.cpp"])["current"]["decode_tps"])

    def test_an_mlx_answer_failure_applies_to_the_folder_and_its_weights(self):
        folder, weights, rev = "a" * 64, "b" * 64, "c" * 40
        repo = "org/model"
        pins = {(repo, sha): {rev} for sha in (folder, weights)}
        self.enterContext(mock.patch.object(ml, "mlx_pins", return_value=(pins, {(repo, rev)})))
        for measured, checked in ((folder, weights), (weights, folder)):
            with self.subTest(measured=measured), mock.patch.object(ml, "broken_records", return_value={checked}):
                line = dict(arm="mlx-swift", repo=repo, file="", current=dict(sha256=measured))
                self.assertTrue(mac_times._failed(line))

    def test_a_release_tried_beside_the_pinned_one_is_not_the_newest_release(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        c = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first)
        self.enterContext(mock.patch.object(mac_times.table, "newer_than_pin", lambda r: r["engine_version"] == "b13642"))
        self.enterContext(mock.patch.object(ml, "load", return_value=self.d))

        def night(run, file, seconds, engine, **change):
            run(file, seconds, 20, engine_version=engine, timestamp=f"2026-12-20T0{len(self.summary_rows)}:00:00Z", **change)
        for run in (self.run_file, self.a_week):
            with self.subTest(week=run == self.a_week):
                self.summary_rows.clear()
                night(run, c, 5, "b13368")
                night(run, c, 5, "b13642")
                night(run, first, 10, "b13368", decode_tps="", prefill_tps="")
                night(run, first, 10, "b13642")
                row, _, sha = self.front("llama.cpp")
                self.assertEqual((sha, row["waiting"]), (c["sha256"], {}))
                read = mac_times.shown(row["cells"]["llama.cpp"])["current"]
                self.assertEqual((read["engine"], read["a"].get("other_file")), ("b13368", None))
                # one that is faster and ran only with the release on trial waits for a run with the one in use
                self.summary_rows.clear()
                night(run, first, 10, "b13368")
                night(run, first, 10, "b13642")
                night(run, c, 5, "b13642")
                row, _, sha = self.front("llama.cpp")
                self.assertEqual((sha, [(x[0]["file"], x[3]) for x in row["waiting"]["llama.cpp"]]), (first["sha256"], [(c["file"], "ran only with b13642")]))
        self.summary_rows.clear()       # it leads where the runtime has no other number
        night(self.run_file, c, 5, "b13642")
        night(self.run_file, first, 10, "b13642")
        self.assertEqual(self.front("llama.cpp")[2], c["sha256"])

    def test_a_file_that_gave_no_number_with_the_newer_release_waits_for_no_run(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        c = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first)
        self.enterContext(mock.patch.object(ml, "load", return_value=self.d))
        for week in (False, True):
            for failed in ({"text_check": "FAIL:repeat"}, {"decode_tps": "", "prefill_tps": ""}):
                for engine, why in (("b13368", "ran with b13368 and gave no number there"), ("b12986", "ran only with b10903 and b12986")):
                    with self.subTest(week=week, failed=failed, engine=engine):
                        self.summary_rows.clear()
                        self.run_file(c, 5, 18, engine_version="b10903")
                        self.run_file(c, 5, 19, engine_version=engine, **failed)
                        (self.a_week if week else self.run_file)(first, 10, 20, engine_version="b13368")
                        row, _, sha = self.front("llama.cpp")
                        self.assertEqual((sha, [(x[0]["file"], x[3]) for x in row["waiting"]["llama.cpp"]]), (first["sha256"], [(c["file"], why)]))
                        data = {"tables": {("mac", "Mac16,9", "GPU", ml.WEEK_TEXT): [row]}, "pairs": {}}
                        self.assertEqual(len(list(front_files.for_a_run(data))), int("only" in why))        # --cells and --week read this
        self.summary_rows.clear()       # another content under its name failed there: this one did not run
        self.run_file(c, 5, 18, engine_version="b10903")
        self.run_file(c, 5, 19, engine_version="b13368", model_sha256="d" * 64, text_check="FAIL:repeat")
        self.run_file(first, 10, 20, engine_version="b13368")
        self.assertEqual([x[3] for x in self.front("llama.cpp")[0]["waiting"]["llama.cpp"]], ["ran only with b10903"])

    def test_a_file_of_the_week_whose_answers_fail_later_leaves_the_front(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        c = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first)
        self.a_week(first, 10, 20)
        self.run_file(c, 12, 19)
        with mock.patch.dict(first, answers={"cpu": dict(test_newer_files.PASS, usable=False)}), mock.patch.object(ml, "load", return_value=self.d):
            row, _, sha = self.front("llama.cpp")
        self.assertEqual((sha, [x[3] for x in row["waiting"]["llama.cpp"]]), (c["sha256"], ["a file whose answers cannot be used"]))

    def test_a_file_that_lost_its_place_is_not_said_to_run_next_week(self):
        m = ml.find(self.samples, "minicpm5-1b")
        for key in ("fastest", "lighter_since"):
            m.pop(key, None)
        self.d["models"] = [m]
        files = {f["repo"]: f for f in m["files"] if f["runtime"] == "mlx-swift"}
        today = ml.week_files(self.d, m, "mac")[1]["mlx-swift", ""]
        self.assertEqual(today["repo"], "publisher/MiniCPM5-1B-MLX-w4h8")
        self.run_file(files["mlx-community/MiniCPM5-1B-8bit"], 9)
        notes = []
        self.assertFalse(ml.fastest(copy.deepcopy(self.d), "2026-12-25", notices=notes))
        self.assertTrue(any("runs next week for its first number" in n for n in notes), notes)
        self.run_file(files["openbmb/MiniCPM5-1B-MLX"], 10)
        notes = []
        self.assertIn("-> mlx-community/MiniCPM5-1B-8bit (9.000 s vs no time", ml.fastest(self.d, "2026-12-25", notices=notes)[0])
        self.assertFalse(any("next week" in n for n in notes), notes)
        self.assertNotIn(today["sha256"], m.get("lighter_since", {}))

    def test_the_page_says_not_checked_only_of_a_file_that_is_not(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        c = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first)
        self.a_week(first, 10, 20)
        self.run_file(c, 5, 19)
        checked, unchecked = [], ["a file whose answers are not checked yet"]
        self.m["retired"] = "2026-12-25"
        gone = dict(self.d, models=[dict(self.m, files=[f for f in self.m["files"] if f is not c])])
        for d, answers, records, said in ((self.d, c["answers"], {}, checked), (self.d, {}, {}, unchecked), (gone, {}, {}, unchecked),
                                          (gone, {}, {(ml.ref_of(c), c["sha256"], "llama.cpp"): {}}, checked)):
            with self.subTest(said=said, gone=d is gone), mock.patch.dict(c, answers=answers), mock.patch.object(ml, "load", return_value=d), \
                    mock.patch.object(ml, "records", return_value=records):
                row, _, sha = self.front("llama.cpp")
                self.assertEqual((sha, [x[3] for x in row["waiting"].get("llama.cpp", ())]), (first["sha256"], said))

    def test_a_shorter_new_content_of_the_front_file_says_what_it_waits_for(self):
        _, f = self.chosen()
        self.a_week(f, 5, 21)
        new = self.renew(f, "d" * 64, "a" * 40)
        said = ["a newer content of this file that no week has run yet"]
        with mock.patch.object(ml, "load", return_value=self.d):
            for seconds, day, why in ((6, 22, []), (3, 23, said)):
                self.run_file(new, seconds, day)
                row, _, sha = self.front("llama.cpp")
                self.assertEqual((sha, [x[3] for x in row["waiting"].get("llama.cpp", ())]), (f["sha256"], why))
                self.assertEqual({(x["stands"] or x)["current"]["sha256"] for x in row["older"] if x["runtime"] == "llama.cpp"} & {new["sha256"]}, {new["sha256"]})
            self.a_week(new, 3, 24)
            row, _, sha = self.front("llama.cpp")
            self.assertEqual((sha, row["waiting"]), (new["sha256"], {}))

    def test_the_newest_number_of_an_earlier_content_counts(self):
        _, f = self.chosen()
        self.run_file(f, 7, 21)
        self.run_file(f, 6, 22, model_sha256="d" * 64)
        self.renew(f, "d" * 64, "a" * 40, passes=False)
        columns = list(mac_times.columns(self.m))
        numbers = mac_times.numbers(columns, ml.mac_contents(self.m))
        self.assertAlmostEqual(mac_times.seconds(numbers, ml.WEEK_TEXT, [ml.ref_of(f)])[ml.ref_of(f)], 7)

    def test_beside_a_week_a_lighter_file_says_that_it_waits_for_its_count(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        light = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first)
        self.a_week(first, 10, 20)
        self.run_file(light, 6, 19)
        why = "a lighter file of this model than MLX's, whose right answers are not counted yet"
        with mock.patch.object(mac_times.table, "_lighter_file", side_effect=lambda arm, a, size: why * (a["model_sha256"] == light["sha256"])), \
                mock.patch.object(ml, "load", return_value=self.d):
            row, _, sha = self.front("llama.cpp")
        self.assertEqual((sha, [(x[0]["file"], x[3]) for x in row["waiting"]["llama.cpp"]]), (first["sha256"], [(light["file"], why)]))

    def test_a_file_that_waits_for_a_newer_release_is_in_the_next_list(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        other = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first)
        for week in (True, False):      # on a Mac with a week of its own, and by hand
            for seconds, waits in ((9.4, True), (9.7, False)):
                with self.subTest(week=week, seconds=seconds), mock.patch.object(ml, "load", return_value=self.d):
                    self.summary_rows.clear()
                    self.m.pop("fastest", None)
                    self.run_file(other, seconds, 19, engine_version="b13368")
                    (self.a_week if week else self.run_file)(first, 10, 20, engine_version="b13500")
                    row, _, sha = self.front("llama.cpp")
                    self.assertEqual(sha, first["sha256"])
                    self.assertEqual([(x[0]["file"], x[3]) for x in row["waiting"].get("llama.cpp", ())], [(other["file"], "ran only with b13368")] * waits)
                    self.assertEqual(bool(ml.fastest(self.d)), waits)
                    self.assertEqual(ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]["file"], (other if waits else first)["file"])
                    self.assertIn(other["file"] if waits else first["file"], json.dumps(self.job()))

    def test_a_file_that_the_week_missed_on_a_task_waits_behind_one_it_ran(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        other = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first)
        self.a_week(first, 9.9, 20, engine_version="b13368")
        self.a_week(other, 10, 27, engine_version="b13500")
        for missed in (True, False):
            with self.subTest(missed=missed), mock.patch.object(ml, "load", return_value=self.d):
                self.a_week(first, 10, 27, engine_version="b13500", task=ml.TASKS["mac"][1])
                row, _, sha = self.front("llama.cpp")
                self.assertEqual(sha, (other if missed else first)["sha256"])
                self.assertEqual([(x[0]["file"], x[3]) for x in row["waiting"].get("llama.cpp", ())], [(first["file"], "ran only with b13368")] * missed)
            self.a_week(first, 10.1, 27, engine_version="b13500")       # the listed file stays in front of a second one of its week

    def test_no_order_before_a_week_has_run_the_file(self):
        first = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        other = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != first and f["set"] == "w8")      # the bits of its rivals
        rest = [next(f for f in self.m["files"] if f["runtime"] == r and ml.passed(f) and f["set"] == "w8") for r in ("litert-lm", "mlx-swift")]
        alike = dict(os_version="Version 27.0 (Build 26A428)", context_tokens="2048")
        for hour in range(1, 4):
            self.run_file(other, 5, 20, decode_tps="400", timestamp=f"2026-12-20T0{hour}:00:00Z", **alike)
            for f in (first, *rest):
                self.a_week(f, 10, 24, timestamp=f"2026-12-24T0{hour}:00:00Z", **alike)
        for says in ("numbers", "order"):
            row, _, sha = self.front("llama.cpp")
            self.assertEqual(sha, other["sha256"])
            pairs = mac_times.standings.marks(row, "decode_tps").pairs
            self.assertEqual({pairs["llama.cpp", rt] for rt in row["cells"] if rt != "llama.cpp"}, {says})
            for hour in range(1, 4):
                self.a_week(other, 5, 27, decode_tps="400", timestamp=f"2026-12-27T0{hour}:00:00Z", **alike)
                for f in rest:
                    self.a_week(f, 10, 27, timestamp=f"2026-12-27T0{hour}:00:00Z", **alike)

    def test_without_a_time_of_todays_file_the_shortest_leads(self):
        old = ml.week_files(self.d, self.m, "mac")[1]["llama.cpp", ""]
        a, b = [f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and f != old][:2]
        for day, device, f, seconds in [(20, "Mac14,2", a, 20), (20, "Mac14,2", b, 12), (22, "Mac17,6", a, 5)]:
            self.run_file(f, seconds, day, device=device)
        notes = []
        self.assertEqual(len(ml.fastest(self.d, notices=notes)), 1)     # the Mac that timed most of the files
        self.assertEqual(self.m["fastest"]["llama.cpp"]["ref"], ml.ref_of(b))
        self.assertTrue(any(f"{ml.ref_of(a)} — gain below 5% against {ml.ref_of(b)} (20.000 s vs 12.000 s, Mac14,2" in n for n in notes), notes)
        self.m.pop("fastest")
        self.run_file(a, 6, 19, device="Mac16,9")       # one number of the Mac that chooses goes before all of the others
        self.assertIn("6.000 s vs no time, Mac16,9", ml.fastest(self.d)[0])

    def test_times_and_runs(self):
        self.run_file(self.old, 10)
        self.run_file(self.new, 9.51)
        self.run_file(self.old, 10, task=ml.WEEK_FORCED)
        self.run_file(self.new, 3, task=ml.WEEK_FORCED)
        self.assertFalse(ml.fastest(self.d))      # text before forced
        self.run_file(self.old, 10, day=22)
        self.run_file(self.new, 9.5, day=22)
        self.assertEqual(len(ml.fastest(self.d)), 1)
        got = self.m["fastest"]["litert-lm"]
        self.assertEqual((got["seconds"], got["previous_seconds"], got["runs"]), (9.5, 10, ["day-22"]))
        self.assertFalse(ml.fastest(self.d))
        self.assertEqual((self.job()["set"], self.job()["compare"]), (None, True))
        self.m["files"] = [f for f in self.m["files"] if f["runtime"] != "mlx-swift"]
        self.assertTrue(self.job()["compare"])
        self.assertIn("mlx-swift", self.job()["missing"])
        self.m["files"] = [f for f in self.m["files"] if f["runtime"] == "litert-lm"]
        self.assertFalse(self.job()["compare"])

    def test_what_can_take_a_place(self):
        self.run_file(self.new, 3, runtime="litert-lm-cpu")
        self.run_file(self.new, 3, platform="ios")
        self.run_file(self.new, 3, model_sha256="0" * 64)
        self.assertFalse(ml.fastest(self.d))
        self.run_file(self.new, 3, day=21)
        for obj, change in [(self.new, {"answers": {}}), (self.new, {"bytes": 50_000_000_000}),
                            (self.m["licence"], {"read": None}), (self.m, {"week": {"set": {"mac": "w8"}}}),
                            (self.m, {"week": {"files": {"mac": [ml.ref_of(self.old)]}, "note": "by hand"}})]:
            with self.subTest(change=change), mock.patch.dict(obj, change):
                self.assertFalse(ml.fastest(self.d))
        for module, key, value in [(ml.public_files, "test_file", True), (ml, "broken_contents", {self.new["sha256"]}),
                                   (mac_times.table, "_lighter_file", "waiting for answers")]:
            with self.subTest(key=key), mock.patch.object(module, key, return_value=value):
                self.assertFalse(ml.fastest(self.d))
        self.assertTrue(ml.fastest(self.d))     # one number beats none
        self.assertIsNone(self.m["fastest"]["litert-lm"]["previous_seconds"])
        with mock.patch.dict(self.m, choose=[dict(on="mac", set="w8", ref=ml.ref_of(self.old), why="by hand")]):
            self.assertIn(ml.ref_of(self.new), map(ml.ref_of, self.job()["files"]))

    def test_a_forced_reply_does_not_clear_a_failed_text(self):
        self.run_file(self.new, 3, text_check="FAIL:repeat")
        self.run_file(self.new, 2, task=ml.WEEK_FORCED)
        self.assertFalse(ml.fastest(self.d))

    def test_update_alone_moves_the_list(self):
        self.run_file(self.old, 6, day=21, task=ml.WEEK_FORCED)
        self.run_file(self.new, 3, day=22, task=ml.WEEK_FORCED)
        listing = self.top / "models.json"
        listing.write_text(json.dumps(self.d))
        with mock.patch.object(ml, "LIST", listing), mock.patch.object(ml, "read_answers"), redirect_stdout(io.StringIO()), \
                mock.patch.object(ml, "store", side_effect=lambda d, *a, **kw: ml.save(d)) as store:
            for args in (["--dry-run"], [], []):
                with mock.patch.object(sys, "argv", ["model_list.py", "fastest", *args]):
                    self.assertEqual(ml.main(), 0)
                self.assertEqual(store.call_count, 0 if args else 1)
            got = ml.load()["models"][0]["fastest"]["litert-lm"]
            self.assertEqual((got["runs"], got["previous_seconds"]), (["day-22", "day-21"], 6))

    def test_fewer_reply_bits_get_fourteen_days(self):
        m = ml.find(self.samples, "qwen3-0.6b")
        m.pop("lighter_since", None)
        m.pop("fastest", None)
        self.d["models"] = [m]
        old = ml.week_files(self.d, m, "mac")[1]["mlx-swift", ""]
        new = next(f for f in m["files"] if f["repo"] == "mlx-community/Qwen3-0.6B-4bit")
        self.run_file(new, 2)
        notes = []
        with mock.patch.dict(new, answers={}):  # the clock starts even while the rival waits for answers
            self.assertFalse(ml.fastest(self.d, "2026-12-20", notices=notes))
        self.assertIn("runs next week for its first number", notes[0])
        (self.top / "device-runs.csv").unlink()
        ml.fastest(self.d, "2026-12-28")
        self.assertEqual(m["lighter_since"], {old["sha256"]: "2026-12-20"})
        self.run_file(new, 2, day=29)
        ml.first_runs(self.d, lambda *_: True, "2027-01-02")
        self.assertFalse(ml.first_rows(self.d))
        other = dict(old, repo="other/export", sha256="d" * 64)
        m["files"].insert(0, other)
        with mock.patch.object(mac_times, "bits", side_effect=[4, 8]):
            self.assertFalse(ml.fastest(self.d, "2027-01-02"))
        m["files"].remove(other)
        self.assertEqual(m["lighter_since"][other["sha256"]], "2027-01-02")
        self.assertTrue(ml.fastest(self.d, "2027-01-03"))
        self.assertIsNone(m["lighter_since"][old["sha256"]])
        self.assertEqual(m["fastest"]["mlx-swift"]["ref"], ml.ref_of(new))
        m.pop("fastest")
        self.assertTrue(ml.fastest(self.d, known={}))  # no guess from a file name

    def test_a_file_too_short_for_both_tasks_holds_no_place(self):
        m = ml.find(self.samples, "minicpm5-1b")
        m.pop("fastest", None)
        self.d["models"] = [m]
        long = next(f for f in m["files"] if f["file"] == "MiniCPM5-1B_dynamic_wi8_afp32.litertlm")
        short = next(f for f in m["files"] if f["file"] == "minicpm_wi4b32_wi8_afp32.litertlm")
        self.assertIs(ml.week_files(self.d, m, "mac")[1]["litert-lm", "gpu"], long)
        m["lighter_since"] = {short["sha256"]: "2026-12-25"}
        self.run_file(long, 5)
        notes = []
        self.assertFalse(ml.fastest(self.d, "2026-12-26", notices=notes))
        self.assertNotIn(short["sha256"], m.get("lighter_since", {}))
        self.assertNotIn(short["file"], " ".join(notes))
        # Without another file in the shared sets it stays, and any file with a time takes its place at once.
        long.update(set=None, mac_front=True)
        self.assertIs(ml.week_files(self.d, m, "mac")[1]["litert-lm", "gpu"], short)
        self.assertIn(f"{ml.ref_of(short)} -> {ml.ref_of(long)}", ml.fastest(self.d, "2026-12-26")[0])

    def test_a_cpu_pass_or_failure_cannot_promote_a_gpu_file(self):
        self.run_file(self.old, 6)
        self.run_file(self.new, 2)
        for usable in (False, True):
            self.new["answers"] = {"cpu": dict(test_newer_files.PASS, usable=usable)}
            notes, waiting = [], []
            self.assertFalse(ml.fastest(self.d, notices=notes, waiting=waiting))
            self.assertEqual(waiting, [(self.m, self.new)])
            self.assertIn("waiting for GPU answer check", notes[0])
        self.new["answers"]["gpu"] = test_newer_files.PASS
        self.assertTrue(ml.fastest(self.d))

    def test_the_first_token_and_prompt_both_count(self):
        self.run_file(self.old, 5, ttft_ms="1000")
        self.run_file(self.new, 3, ttft_ms="3000")
        notes = []
        self.assertFalse(ml.fastest(self.d, notices=notes))
        self.assertIn("(6.000 s vs 6.000 s,", notes[0])
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.object(sys, "argv", ["model_list.py", "fastest", "--help"]), self.assertRaises(SystemExit):
            ml.main()
        self.assertIn("that wait counts twice", " ".join(out.getvalue().split()))


class NewestFiles(MacSummary, test_newer_files.MadeUpHub):
    def setUp(self):
        super().setUp()
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # Give the made-up Hub its own Mac timings and no saved choice from the real page.
        self.mac_summary()
        self.m.pop("fastest", None)
        self.records, self.queued, self.stored = self.top / "answers", [], 0
        self.there = self.top / "there"     # where the other machine leaves its records
        self.there.mkdir()
        made_up = self.answers

        def records():
            out = dict(made_up)
            for p in sorted(self.records.glob("*/*.json")):
                r = json.loads(p.read_text())
                out[r["ref"], r["sha256"], r["runtime"]] = {r["backend"]: {
                    "result": answer_check.verdict(r), "right": answer_check.right(r), "usable": answer_check.usable(r), "on": r["on"],
                    "date": r["date"], **ml.not_judged(r), "record": f"results/answer-check/{p.parent.name}/{p.name}"}}
            return out
        records.cache_clear = lambda: None
        queue = self.top / "queue.py"
        queue.write_text("import json, sys\nopen(sys.argv[1], 'a').write(json.dumps(sys.argv[2:]) + '\\n')\n")
        self.settings = {"answer_queue": f"{sys.executable} {queue} {self.top / 'queue.txt'} {{name}} {{memory_gb}} 'cd clone && {{command}}'",
                         "answer_collect": f"cp -R {self.there}/. {{folder}}"}
        self.refuse, self.speeds = [], (set(), {})
        self.leaves = self.enterContext(mock.patch.object(nf, "tell_left_out", return_value=[]))
        self.lengths = self.top / "context-lengths.json"
        self.enterContext(mock.patch.object(long_inputs, "FILES", dict(long_inputs.FILES)))
        self.enterContext(mock.patch.object(long_inputs, "FILES_FILE", self.lengths))
        self.context = self.enterContext(mock.patch.object(nf, "context_of", return_value=(32770, 24576, (128, 1024))))
        for m in self.d["models"]:      # the files of these tests begin with a speed from a Mac
            m.pop("first_run", None)
            self.speeds[0].update(f["sha256"] for f in m["files"])
        self.enterContext(mock.patch.object(ml, "mac_speeds", lambda: self.speeds))
        # the model of these tests has no MLX file, and an attached phone's rows wait for every runtime
        members, mlx = ml.members, {"runtime": "mlx-swift", "repo": "made/up", "file": "", "revision": "f" * 40, "set": None, "sha256": "f" * 64, "bytes": 1, "answers": {"cpu": test_newer_files.PASS}}
        self.enterContext(mock.patch.object(ml, "members", lambda m, s, r: members(m, s, r) or ([mlx] if r == "mlx-swift" else [])))
        for target, name, by in ((ml, "records", records), (ml, "load", lambda: copy.deepcopy(self.d)), (ml, "store", self.store),
                                 (nf, "ANSWERS", self.records), (nf, "setting", lambda key: self.settings.get(key, ""))):
            self.enterContext(mock.patch.object(target, name, by))

    def store(self, d, known):
        if not self.refuse:
            self.d, self.stored = d, self.stored + 1
            self.m = d["models"][0]
        return self.refuse

    def start(self, today="2026-12-24", code=0, dry=False):
        a = mock.Mock(state=self.top / "state.json", news=self.top / "news.txt", raw=self.raw, dry_run=dry, llama_server="llama-server")
        before = a.news.read_text() if a.news.exists() else ""
        with redirect_stdout(io.StringIO()) as out:
            got = nf.day(a, today)
        self.assertEqual(got, code, out.getvalue())
        self.said = out.getvalue()
        news = a.news.read_text()[len(before):].splitlines() if a.news.exists() else []
        return [x.removeprefix(today + " ") for x in news]

    def queue(self):
        p = self.top / "queue.txt"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def answer(self, sha, name=None, **change):
        r = record(f"{self.repo}/{name or self.name}", sha, **change)
        (self.there / f"{sha[:8]}-{len(list(self.there.iterdir()))}.json").write_text(json.dumps(r))

    def phone_rows(self, task="native-benchmark-1024x256"):
        return [x for x in ml.platform_rows(self.d, "android")[0] if x.startswith("android litert-lm ") and f" {task} " in x]

    def test_a_model_that_is_read_again_gets_its_number_of_experts(self):
        self.m.pop("experts")
        self.publish(self.name, "a", "b")
        self.hub[self.m["base"]] = ["c" * 40, {"config.json": [9, None]}]
        with mock.patch.object(model_bits, "open_hub", lambda url: io.BytesIO(b'{"n_routed_experts": 64}')):
            self.start()
        self.assertEqual(self.m["experts"], 64)

    # ------------------------------------------------------------ nothing, and no Hub
    def test_schedule_and_help(self):
        import plistlib
        from cloud_week import schedule
        with mock.patch.object(schedule, "run", return_value=(0, "")), mock.patch.object(Path, "home", return_value=self.top), \
                mock.patch.object(sys, "platform", "darwin"), redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            plist = self.top / "Library/LaunchAgents/com.edge-llm-bench.newest-files.plist"
            for args, hour, minute in (([], 2, 0), (["23:45"], 23, 45)):
                self.assertEqual(nf.main(["--install-schedule", *args]), 0)
                job = plistlib.loads(plist.read_bytes())
                self.assertEqual(job["StartCalendarInterval"], dict(Hour=hour, Minute=minute))
                self.assertEqual(job["ProgramArguments"], [sys.executable, str(Path(nf.__file__).resolve()), "--commit"])
                self.assertTrue(job["StandardOutPath"].endswith("/newest-files.log"))
            with self.assertRaises(SystemExit):
                nf.main(["--install-schedule", "24:00"])
            self.assertEqual(nf.main(["--remove-schedule"]), 0)
            self.assertFalse(plist.exists())
            with self.assertRaises(SystemExit):
                nf.main(["--help"])
            guide = (nf.ROOT / "docs/model-list.md").read_text().split("### Every day, without a person")[1]
            for option in ("--install-schedule", "--remove-schedule", "--commit"):
                self.assertIn(option, out.getvalue())
                self.assertIn(option, guide)

    def test_commit_just_this_search(self):
        self.commit_search()

    def test_commit_private_record(self):
        self.commit_search(private=True)

    def test_commit_private_message(self):
        self.commit_search(prepared=True)

    def test_commit_guard_error(self):
        with mock.patch.object(nf.other_repository, "guard", side_effect=ValueError("cannot read the list")):
            self.commit_search(error="the commit was not made: cannot read the list")

    def commit_search(self, private=False, prepared=False, error=None):
        listing, old = self.top / "tracked.json", self.top / "old.cells"
        self.records = self.top / "results/answer-check"
        for target, key, value in ((nf, "ROOT", self.top), (nf, "ANSWERS", self.records), (ml, "LIST", listing),
                                   (nf.model_files, "BITS_FILE", self.top / "bits.json")):
            self.enterContext(mock.patch.object(target, key, value))
        nf.model_files.BITS_FILE.write_text(json.dumps(self.known))
        nf.git("init", "-q")
        nf.git("config", "user.name", "Test")
        nf.git("config", "user.email", "test@localhost")
        for path in (listing, old, self.top / "notes"):
            path.write_text("before")
        nf.git("add", ".")
        nf.git("commit", "-qm", "before")
        (self.top / "notes").write_text("staged")
        nf.git("add", "notes")
        (self.top / "notes").write_text("more")
        sha = self.publish(self.name, "b", "c")
        self.settings = {}

        def ask(runtime, ref, *args, **kwargs):
            path = self.records / "day/result.json"
            path.parent.mkdir(parents=True)
            answer = record(ref, sha)
            if private:
                answer["on"] = "Mote 6a"
            path.write_text(json.dumps(answer))
            return path

        def store(d, known, before_write):
            before_write({listing, old})
            listing.write_text(json.dumps(d))
            old.unlink(missing_ok=True)
            return self.store(d, known)

        self.leaves.side_effect = [["left out: another file"], []]
        (self.top / "devices").mkdir()
        (self.top / "devices/unpublished.tsv").write_text("Device\nMote 6a\telm\tm6a\nMote\n")
        if prepared:
            hook = self.top / ".git/hooks/prepare-commit-msg"
            hook.write_text('#!/bin/sh\necho Mote 6a >> "$1"\n')
            hook.chmod(0o755)
        with mock.patch.object(ml, "store", store), mock.patch.object(nf, "ask", ask), redirect_stdout(io.StringIO()):
            if private or prepared or error:
                head, index = nf.git("rev-parse", "HEAD"), nf.git("write-tree")
                with redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(nf.main(["--commit"]), 1)
                self.assertIn(error or ("message:4" if prepared else "results/answer-check/day/result.json:1"), err.getvalue())
                self.assertNotIn("Mote", err.getvalue())
                self.assertEqual(nf.git("rev-parse", "HEAD"), head)
                self.assertEqual(nf.git("write-tree"), index)
                self.assertEqual((self.top / "notes").read_text(), "more")
                return
            self.assertEqual(nf.main(["--commit"]), 0)
            self.assertEqual(set(nf.git("diff", "--name-only", "HEAD^", "HEAD").splitlines()),
                             {"tracked.json", "old.cells", "context-lengths.json", "results/answer-check/day/result.json"})
            lines = (self.top / "newest-files-news.txt").read_text().splitlines()
            self.assertEqual(nf.git("log", "-1", "--format=%B").strip().splitlines(), [x.split(" ", 1)[1] for x in lines])
            self.assertEqual(len(lines), 3)
            self.assertEqual(nf.git("show", ":notes"), "staged")
            self.assertEqual((self.top / "notes").read_text(), "more")
            self.assertEqual(nf.main(["--commit"]), 0)
            self.assertEqual(nf.git("rev-list", "--count", "HEAD").strip(), "2")
            listing.write_text("mine")
            with redirect_stderr(io.StringIO()) as err:
                self.assertEqual(nf.main(["--commit"]), 1)
            self.assertIn("tracked.json", err.getvalue())
            self.assertEqual(listing.read_text(), "mine")

    def test_saved_choice_survives_discovery(self):
        self.m.pop("choose", None)
        self.m["fastest"] = {"litert-lm": dict(ref=ml.ref_of(self.old), sha256=self.old["sha256"], task=ml.WEEK_TEXT,
                                                seconds=1, previous=None, previous_seconds=None, device="Mac16,9", runs=["day"],
                                                made_from=dict(runs="day", time="2026-12-20T01:00:00Z", files=[self.old["sha256"]]))}
        saved = copy.deepcopy(self.m["fastest"])
        ml.add(self.d, self.m["base"], [], None, "2026-12-24", quiet=True, known=self.known)
        self.assertEqual(self.m["fastest"], saved)
        self.publish("Qwen3.5-0.8B_int8_new.litertlm", "b", "c")
        self.assertTrue(self.newer())
        self.assertEqual(self.m["fastest"], saved)

    def test_timed_gpu_file_advances_after_a_queued_pass(self):
        self.m.pop("choose", None)
        gpu = next(f for f in self.m["files"] if ml.made_for_gpu(f) and not f["answers"])
        current = ml.week_files(self.d, self.m, "mac")[1]["litert-lm", "gpu"]
        self.assertNotEqual(ml.ref_of(gpu), ml.ref_of(current))
        self.run_file(current, 6)
        self.run_file(gpu, 2)
        self.start()
        self.assertIn("--backend gpu", self.queue()[0][-1])
        self.answer(gpu["sha256"], gpu["file"])
        self.start()
        self.assertNotIn("fastest", self.m)
        path = self.there / "gpu.json"
        path.write_text(json.dumps(dict(record(ml.ref_of(gpu), gpu["sha256"]), backend="gpu")))
        self.assertIn(ml.ref_of(gpu), " ".join(self.start()))
        self.assertEqual(self.m["fastest"]["litert-lm"]["ref"], ml.ref_of(gpu))
        self.assertEqual(len(self.queue()), 1)

    def test_timed_files_share_the_limit_and_keep_their_backend(self):
        self.hub[self.repo][0] = "a" * 40
        gpu = next(f for f in self.m["files"] if ml.made_for_gpu(f) and ml.passed(f))
        mlx = dict(gpu, repo="test/folder", file="", runtime="mlx-swift", answers={}, sha256="d" * 64, shards=2)
        few = [gpu, mlx, mlx, dict(mlx, repo="test/later", sha256="e" * 64)]

        def waiting(d, today, waiting=None, **kw):
            if waiting is not None:
                waiting.extend((d["models"][0], f) for f in few)
            return []

        with mock.patch.object(ml, "fastest", waiting), mock.patch.object(ml, "FIRST_RUNS", 2):
            self.start()
            self.assertEqual(len(self.queue()), 2)
            self.assertIn("--backend gpu", self.queue()[0][-1])
            self.assertIn("ask mlx-swift test/folder ", self.queue()[1][-1])
            self.start()
            self.start()
            self.assertEqual(len(self.queue()), 3)
            self.assertIn("test/later", self.queue()[-1][-1])

    def test_nothing_new(self):
        self.hub[self.repo][0] = "a" * 40       # a commit that leaves the file as it is
        before = copy.deepcopy(self.d)
        self.assertEqual(self.start(), [])
        self.assertEqual((self.queue(), self.d), ([], before))
        self.assertIn("no newer file", self.said)

    def test_a_hub_that_does_not_answer(self):
        before = copy.deepcopy(self.d)
        with mock.patch.object(model_bits, "hub_json", side_effect=urllib.error.URLError("no route")):
            self.assertEqual(self.start(code=1), [])
        self.assertIn("Hugging Face did not answer", self.said)
        self.assertEqual((self.d, self.stored, self.queue()), (before, 0, []))

    def test_a_hub_that_answers_for_some_models_only(self):
        self.publish(self.name, "b", "c")
        with mock.patch.object(ml, "add", side_effect=urllib.error.HTTPError("u", 503, "busy", {}, None)):
            self.assertEqual(self.start(code=1), [])
        self.assertIn("Hugging Face did not give every model", self.said)
        self.assertEqual(len(self.start()), 1, "the next start finds it")

    # ------------------------------------------------------------ found, asked, passed
    def test_the_same_name_with_other_content_from_the_hub_to_its_rows(self):
        sha = self.publish(self.name, "b", "c")
        news = self.start()
        self.assertEqual(len(news), 1)
        self.assertRegex(news[0], rf"^found: Qwen3.5 0.8B: {re.escape(self.repo)}/{re.escape(self.name)} \(commit c{{12}}, sha256 b{{12}}, 1.00 GB\) is newer than ")
        (name, memory, command), = self.queue()
        self.assertEqual((name, memory), ("answer-check-" + "b" * 12, "6"))
        self.assertEqual(command, f"cd clone && python3 scripts/newest_files.py ask litert-lm {self.repo}/{self.name} --revision {'c' * 40} --sha256 {sha}")
        self.assertTrue(all(f"revision={self.old['revision']}" in x for x in self.phone_rows()), "the older file, whatever the Hub has under its name")

        self.assertEqual(self.start(), [], "a second start on the day")
        self.assertEqual(len(self.queue()), 1)
        self.answer(sha)
        news = self.start("2026-12-25")
        self.assertEqual(len(news), 1)
        self.assertRegex(news[0], r"^passed: .*: 4 of 4 answers right; it runs beside the older file in the next week of the cloud phones and in the next night of the attached phones$")
        self.assertEqual(self.start("2026-12-25"), [])
        self.assertEqual((len(self.queue()), len(list(self.records.glob("2026-12-24/*.json")))), (1, 1))
        aside = f"{self.name.removesuffix('.litertlm')}_at-{self.old['revision'][:7]}.litertlm"
        self.assertEqual(self.rows(), [(self.name, "cpu"), (aside, "cpu"), (self.name, "gpu"), (aside, "gpu")], "the cloud phones' week")
        files = [re.search(r"backend=(\w+).* file=(\S+) revision=(\w+)", x).groups() for x in self.phone_rows()]
        self.assertEqual(files, [("cpu", self.name, "c" * 40), ("cpu", aside, self.old["revision"]), ("gpu", self.name, "c" * 40), ("gpu", aside, self.old["revision"])],
                         "the attached phones' table")
        self.assertEqual({re.search(r" file=(\S+)", x)[1] for x in self.phone_rows("long-context-1024-gen256")}, {self.name}, "the other task: the newer file alone")

    def test_the_length_of_a_newer_file_of_the_long_inputs(self):
        """Read once the file passed, for its rows in the long-input lists; a file whose length cannot be read says so."""
        self.assertIn(self.m["id"], dict(long_inputs.MODELS))
        with mock.patch.object(ml, "ANCHORS", {k: "" for k in ml.ANCHORS}):
            self.start("2026-12-23")    # the made-up files that the lists run now
            before = dict(long_inputs.FILES)
            sha = self.publish(self.name, "b", "c")
            self.start()
            self.answer(sha)
            self.context.side_effect = ValueError("no decode signature")
            self.assertEqual([x[:7] for x in self.start("2026-12-25", code=1)], ["passed:"])
            self.assertRegex(self.said, "not done: the context length of .* was not read .*no decode signature")
            self.assertNotIn(sha, long_inputs.FILES)
            self.context.side_effect = None
            self.assertEqual(self.start("2026-12-26"), [])
            self.assertEqual(json.loads(self.lengths.read_text())[sha], [32770, 24576, [128, 1024]])
            reads = self.context.call_count
            self.start("2026-12-27")
            self.assertEqual(self.context.call_count, reads)
            self.assertLessEqual(before.keys(), long_inputs.FILES.keys())

    def test_a_new_name_with_the_same_bits(self):
        new = "z_" + self.name
        sha = self.publish(new, "b", "c")
        self.assertRegex(self.start()[0], f"^found: .*/{re.escape(new)} ")
        self.answer(sha, new)
        self.assertRegex(self.start("2026-12-25")[0], "^passed: ")
        self.assertEqual([re.search(r" file=(\S+)", x)[1] for x in self.phone_rows()], [new, self.name] * 2)

    def test_on_the_spot(self):
        """No setting: the check runs in the same start, and so do the rows."""
        self.settings = {}
        sha = self.publish(self.name, "b", "c")

        def ask(runtime, ref, revision, got, server, minutes):
            self.assertEqual((runtime, ref, revision, got, minutes), ("litert-lm", f"{self.repo}/{self.name}", "c" * 40, sha, nf.CHECK_MINUTES))
            (self.records / "2026-12-24").mkdir(parents=True)
            (self.records / "2026-12-24" / "x.json").write_text(json.dumps(record(ref, sha)))
        with mock.patch.object(nf, "ask", side_effect=ask) as asked:
            self.assertEqual([x.split(":")[0] for x in self.start()], ["found", "passed"])
            self.assertEqual(self.start(), [])
        self.assertEqual(asked.call_count, 1)
        self.assertEqual(len(self.phone_rows()), 4)

    # ------------------------------------------------------------ what goes wrong
    def test_a_file_that_does_not_pass(self):
        sha = self.publish(self.name, "b", "c")
        self.start()
        self.answer(sha, texts=["no", "no", "no", "no"])
        news = self.start("2026-12-25")
        self.assertEqual(len(news), 1)
        self.assertRegex(news[0], r"^did not pass: .*: 0 of 4 answers right; the older file runs on. A person looks at results/answer-check/2026-12-24/\S+\.json$")
        self.assertEqual([re.search(r"revision=(\S+)", x)[1] for x in self.phone_rows()], [self.old["revision"]] * 2)
        self.assertEqual(self.start("2026-12-26"), [], "told once")
        self.assertEqual(len(self.queue()), 1)

    def test_a_check_that_never_answers(self):
        self.publish(self.name, "b", "c")
        self.start()
        self.assertEqual(self.start("2026-12-26"), [])
        self.assertRegex(self.start("2026-12-27")[0], "^no answer: .* queued on 2026-12-24 ")
        self.assertEqual((self.start("2026-12-28"), len(self.queue())), ([], 1))

    def test_a_queue_that_refuses(self):
        good, self.settings["answer_queue"] = self.settings["answer_queue"], "false {command}"
        self.publish(self.name, "b", "c")
        self.assertRegex(self.start(code=1)[0], "^found: ")
        self.assertIn("answer_queue ended with 1", self.said)
        self.settings["answer_queue"] = good
        self.assertEqual((self.start(), len(self.queue())), ([], 1), "the next start queues it, and tells nothing twice")

    def test_a_list_that_cannot_be_written(self):
        """What was queued is remembered, and the news waits for the list."""
        self.publish(self.name, "b", "c")
        self.refuse = ["week: something is wrong"]
        self.assertEqual(self.start(code=1), [])
        self.assertIn("week: something is wrong", self.said)
        self.refuse = []
        self.assertEqual(([x[:6] for x in self.start()], len(self.queue())), (["found:"], 1))

    def test_a_list_that_nobody_committed(self):
        """The job's checkout is set back to the public list, records too: the same answer comes in again, and no news."""
        public = copy.deepcopy(self.d)
        sha = self.publish(self.name, "b", "c")
        self.start()
        self.answer(sha)
        self.start("2026-12-25")
        self.d = public
        for p in self.records.glob("*/*.json"):
            p.unlink()
        self.assertEqual((self.start("2026-12-26"), len(self.queue())), ([], 1))
        self.assertEqual(len(self.phone_rows()), 4)

    def test_records_that_are_not_asked_for(self):
        sha = self.publish(self.name, "b", "c")
        self.start()
        self.answer("d" * 64)
        self.answer(sha, runtime="llama.cpp")
        self.answer(sha, name="another.litertlm")
        (self.there / "x.json").write_text("[1]")
        self.assertEqual((self.start("2026-12-25"), list(self.records.glob("*/*"))), ([], []))

    def test_what_no_list_takes_is_told_at_the_end(self):
        self.leaves.return_value = ["left out: a file: a reason"]
        self.assertEqual(self.start(), ["left out: a file: a reason"])
        self.leaves.reset_mock()
        self.start(dry=True)
        self.leaves.assert_not_called()

    def test_a_name_that_no_command_takes(self):
        for name in ("a;b.litertlm", "$(x).litertlm", "a b.litertlm", "-x.litertlm"):
            self.assertIsNone(nf.REF.fullmatch(f"{self.repo}/{name}") if name[0] != "-" else None)
        with self.assertRaisesRegex(nf.Failed, "goes into no command"):
            nf.start_check({"repo": self.repo, "file": "a;b.litertlm", "revision": "c" * 40, "sha256": "b" * 64, "bytes": 1, "runtime": "litert-lm"}, {}, "2026-12-24", "")

    def test_a_dry_run(self):
        self.publish(self.name, "b", "c")
        before = copy.deepcopy(self.d)
        self.assertEqual(self.start(dry=True), [])
        self.assertIn("found: ", self.said)
        self.assertEqual((self.queue(), self.d, (self.top / "state.json").exists()), ([], before, False))

    # ------------------------------------------------------------ a file for a Mac's GPU
    def mac_rows(self):
        return [x.split()[2:4] for x in ml.table(self.d, "mac", True).splitlines() if x.startswith("mac litert-lm")]

    def gpu_file(self):
        """A build for the GPU at bits that no other runtime has: no same-bits row will ever run it."""
        self.m["files"] = [f for f in self.m["files"] if not (f["runtime"] == "litert-lm" and ml.mac_form(f["file"]) is not None)]
        for name in list(self.hub[self.repo][1]):
            if ml.mac_form(name) is not None:
                del self.hub[self.repo][1][name]
        name = "x_int4_gpu_composite_v0200.litertlm"
        like = next(f for m in ml.json.loads(ml.LIST.read_text())["models"] for f in m["files"] if f["runtime"] == "litert-lm" and f["set"] == "w4e8")
        return name, self.publish(name, "b", "c", like=like)

    def test_a_file_for_another_kind_of_chip_is_not_new(self):
        name, _ = self.gpu_file()
        del self.hub[self.repo][1][name]
        self.publish("x_vl_int8_gpu_composite_v0200.litertlm", "b", "c")
        self.assertEqual(self.start(), [])
        self.assertIn("no newer file", self.said)

    def test_a_new_file_for_a_mac_gpu(self):
        name, sha = self.gpu_file()

        def phones():
            return [x for x in ml.platform_rows(self.d, "android")[0] if x.startswith("android ")], [j["rows"] for j in ml.week("android", self.d)["jobs"]]
        before = phones()
        news = self.start()
        self.assertEqual(len(news), 1)
        self.assertRegex(news[0], rf"^found: .*/{name} \(commit c{{12}}, .* is new and has no speed from a Mac's GPU, .*; it gets rows for a Mac's GPU alone$")
        self.assertEqual(([x for x in self.mac_rows() if "composite" in x[0]], len(self.queue())), ([], 1))
        self.answer(sha, name)
        self.assertRegex(self.start("2026-12-25")[0], "^passed: .*; it runs in the next week of the Mac$")
        self.assertEqual([x for x in self.mac_rows() if "composite" in x[0]],
                         [[f"{self.repo}/{name.removesuffix('.litertlm')}", task] for task in ml.TASKS["mac"]])
        self.assertEqual(phones(), before)
        with mock.patch.object(ml, "platform_rows", return_value=([], [])), mock.patch.object(ml, "week", return_value={"jobs": []}):
            self.assertEqual([x["primaryFile"] for x in json.loads(ml.catalog(self.d))["litert-lm"]], [name], "the Mac's program knows its id")
        self.assertEqual(ml.first_errors(self.m), [])
        self.assertEqual(self.start("2026-12-25"), [])
        self.speeds[0].add(sha)
        self.start("2026-12-30")
        self.assertEqual(([x for x in self.mac_rows() if "composite" in x[0]], "first_run" in self.m), ([], False), "it has its first speed")

    def ran_on_a_mac(self, name, day):
        """A run without the file's sha256 on record: only its name is known."""
        self.speeds[1][f"{self.repo}/{name.removesuffix('.litertlm')}"] = day

    def composite(self):
        return sorted({x[0].rsplit("/", 1)[1] for x in self.mac_rows() if "composite" in x[0]})

    def w4e8(self):
        return next(f for m in json.loads(ml.LIST.read_text())["models"] for f in m["files"] if f["runtime"] == "litert-lm" and f["set"] == "w4e8")

    def test_a_mac_gpu_file_rebuilt_under_its_name(self):
        """After its first speed, which a run told by the name alone: the new content is found, asked and run anew."""
        name, sha = self.gpu_file()
        self.start()
        self.answer(sha, name)
        self.start("2026-12-25")
        self.ran_on_a_mac(name, "2026-12-26")
        self.assertEqual((self.start("2026-12-27"), self.composite()), ([], []))
        new = self.publish(name, "d", "e", like=self.w4e8())
        news = self.start("2027-01-05")
        self.assertRegex(news[0], rf"^found: .*/{name} \(commit e{{12}}, sha256 d{{12}}, .*\) has new content under its old name")
        self.assertEqual((len(news), len(self.queue()), self.composite()), (1, 2, []), "asked, and no row before the answer")
        self.answer(new, name)
        self.assertRegex(self.start("2027-01-06")[0], "^passed: .*; it runs in the next week of the Mac$")
        self.assertEqual(self.composite(), [name.removesuffix(".litertlm")])
        self.ran_on_a_mac(name, "2027-01-05")
        self.start("2027-01-07")
        self.assertEqual(len(self.composite()), 1, "a run of the day it was found can hold the older content")
        self.assertEqual(ml.first_errors(self.m), [])
        self.ran_on_a_mac(name, "2027-01-08")
        self.assertEqual((self.start("2027-01-09"), self.composite(), "first_run" in self.m), ([], [], False))
        self.assertEqual((self.start("2027-01-10"), len(self.queue())), ([], 2))

    def test_a_mac_gpu_file_rebuilt_while_it_waits_for_the_mac(self):
        name, sha = self.gpu_file()
        self.start()
        self.answer(sha, name)
        self.start("2026-12-25")
        self.assertEqual(len(self.composite()), 1)
        self.publish(name, "d", "e", like=self.w4e8())
        self.assertEqual([x[:6] for x in self.start("2026-12-26")], ["found:"])
        self.assertEqual((self.composite(), len(self.queue())), ([], 2), "the row would run content that nobody asked")

    def test_a_rebuilt_file_that_the_macs_week_follows(self):
        """Its rows run what the Hub has under the name: the news say so, and its answers are checked like any other's."""
        name, sha = self.gpu_file()
        self.start()
        self.answer(sha, name)
        self.start("2026-12-25")
        self.ran_on_a_mac(name, "2026-12-26")
        self.m.update(follow=[{"ref": f"{self.repo}/{name}", "on": ["mac"]}])
        self.assertEqual(self.start("2026-12-27"), [])
        rows = self.composite()
        new = self.publish(name, "d", "e", like=self.w4e8())
        news = self.start("2026-12-28")
        self.assertEqual(len(news), 1)
        self.assertRegex(news[0], rf"^found: .*/{name} \(commit e{{12}}, sha256 d{{12}}, .* has new content under its old name; the Mac's week follows this file and runs")
        self.assertEqual((len(self.queue()), self.composite(), "first_run" in self.m), (2, rows, False))
        self.assertEqual((self.start("2026-12-28"), len(self.queue())), ([], 2))
        self.answer(new, name, texts=["7", "Rome", "Monday", "gold"])
        news = self.start("2026-12-29")
        self.assertRegex(news[0], "^not judged: .*; the Mac's week follows this file and runs it all the same. To ask it on a computer with that GPU: python3 ")
        self.assertEqual((len(news), self.start("2026-12-30")), (1, []))

    def test_three_right_of_four_on_a_cpu_is_a_verdict(self):
        """The list takes such a file, so nothing beside its result says that it still waits."""
        right = [x["text"] for x in record("a/b/c.litertlm", "a" * 64)["answers"]]
        for texts, noted in (([*right[:3], "gold"], False), (["7", "Rome", "Monday", "gold"], True)):
            r = record("a/b/c_int4_gpu_composite_v0200.litertlm", "a" * 64, texts)
            self.assertEqual((answer_check.usable(r), bool(ml.not_judged(r))), (not noted, noted), texts)

    def test_a_rebuilt_file_of_the_usual_rows(self):
        """The Mac's usual rows run it: they stop until the new content passed, and then its answer is told, and no second row is made."""
        name, sha = self.gpu_file()
        self.start()
        self.answer(sha, name)
        self.start("2026-12-25")
        i = f"{self.repo}/{name.removesuffix('.litertlm')}"
        self.ran_on_a_mac(name, "2026-12-26")
        self.start("2026-12-27")
        rows = ml.platform_rows

        def usual(d, platform, *a, **kw):
            lines, used = rows(d, platform, *a, **kw)
            m = d["models"][0]
            if platform == "mac" and m["id"] == self.m["id"] and any(ml.ref_of(f) == f"{i}.litertlm" and ml.passed(f) for f in m["files"]):
                lines = [*lines, f"mac litert-lm {i} short-chat runs=4"]
            return lines, used
        with mock.patch.object(ml, "platform_rows", usual):
            self.assertEqual(self.start("2026-12-28"), [])
            new = self.publish(name, "d", "e", like=self.w4e8())
            self.assertEqual([x[:6] for x in self.start("2026-12-29")], ["found:"])
            self.assertEqual(self.composite(), [])
            self.answer(new, name)
            news = self.start("2026-12-30")
            self.assertEqual(len(news), 1)
            self.assertRegex(news[0], "^passed: .*; the Mac's week runs it$")
            self.assertEqual(([x for x in self.mac_rows() if x[0] == i], "first_run" in self.m), ([[i, "short-chat"]], False))
            self.assertEqual(self.start("2026-12-31"), [])

    def test_a_second_gpu_file_of_a_set(self):
        """The best form of a set goes first; the second one is found too, asked, and runs, whatever its name."""
        name, sha = self.gpu_file()
        self.start()
        self.answer(sha, name)
        self.start("2026-12-25")
        self.ran_on_a_mac(name, "2026-12-26")
        shas = {n: self.publish(n, digit, "e", like=self.w4e8()) for n, digit in (("y_int4_fast_gpu_composite_v0200.litertlm", "d"),
                                                                                 ("z_int4_gpu.litertlm", "1"))}
        news = self.start("2027-01-05")
        self.assertEqual(sorted(x.split(" (")[0].rsplit("/", 1)[1] for x in news), sorted(shas))
        self.assertEqual(len(self.queue()), 3)
        for n, s in shas.items():
            self.answer(s, n)
        self.start("2027-01-06")
        self.assertEqual(ml.first_rows(self.d), {self.m["id"]: [f"{self.repo}/{n}" for n in shas]})

    def test_a_file_without_a_speed_gives_its_place_back(self):
        name, sha = self.gpu_file()
        self.start()
        self.answer(sha, name)
        self.start("2026-12-25")
        self.assertEqual((self.start("2027-01-07"), len(self.composite())), ([], 1))
        news = self.start("2027-01-08")
        self.assertEqual(len(news), 1)
        self.assertRegex(news[0], rf"^no speed: .*/{name}: it has rows in the Mac's week since 2026-12-25, .*: a person looks at the Mac's runs")
        self.assertEqual((self.composite(), ml.first_errors(self.m), self.start("2027-01-09")), ([], [], []))
        self.ran_on_a_mac(name, "2027-01-10")
        self.assertEqual((self.start("2027-01-11"), "first_run" in self.m), ([], False))

    def test_the_hub_goes_back_to_the_older_content(self):
        before = copy.deepcopy(self.hub[self.repo])
        sha = self.publish(self.name, "b", "c")
        self.start()
        self.answer(sha)
        self.start("2026-12-25")
        self.assertEqual(len(self.m["beside"]), 1)
        self.hub[self.repo] = before
        self.start("2026-12-26")
        self.assertIn("has the content of the older file again", self.said)
        self.assertNotIn("beside", self.m)
        now = next(f for f in self.m["files"] if ml.ref_of(f) == f"{self.repo}/{self.name}")
        self.assertEqual(now["sha256"], self.old["sha256"])
        self.assertEqual(self.start("2026-12-27"), [])

    def test_a_file_that_was_in_the_list_and_never_ran(self):
        """Its record says all four answers are right and one holds a loop until the limit: no row, and a person is told, once."""
        name, sha = self.gpu_file()
        self.start()
        self.queue_before = len(self.queue())
        (self.top / "state.json").unlink()
        r = record(f"{self.repo}/{name}", sha)
        r["answers"][0].update(hit_the_limit=True, text="Paris " * 40)
        (self.there / "x.json").write_text(json.dumps(r))
        (self.records / "2026-12-24").mkdir(parents=True)
        (self.records / "2026-12-24" / "x.json").write_text(json.dumps(r))
        with mock.patch.object(nf, "ROOT", self.top), mock.patch.object(nf, "unended", side_effect=nf.unended):
            (self.top / "results").mkdir()
            (self.top / "results/answer-check").symlink_to(self.records)
            news = self.start("2026-12-25")
        self.assertEqual([x.split(":")[0] for x in news], ["found", "not judged"])
        self.assertIn("is in the list and has no speed", news[0].replace("is new and", "is in the list and"))
        self.assertIn("it is made for a GPU and was asked on a CPU, where 4 of 4 answers were right, one answer was cut at the limit of 1024 tokens: that says nothing about the file; it gets no row until", news[1])
        self.assertRegex(news[1], r" ask litert-lm \S+ --revision c{40} --sha256 b{64} --backend gpu$")
        self.assertEqual(len(self.queue()), self.queue_before, "it was asked already")
        self.assertEqual(self.start("2026-12-26"), [])

    def test_a_changed_file_of_another_program_keeps_its_answers(self):
        """A file no phone runs changed as well: without a check of the new content its set would lose its rows."""
        self.gpu_file()
        ran = {ml.ref_of(f) for f in ml.phones_ran(self.d, self.m)}
        f = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp" and ml.passed(f) and ml.ref_of(f) not in ran)
        kept, self.bits["d" * 64] = copy.deepcopy(f), self.known[f["sha256"]]
        self.hub[f["repo"]] = ["d" * 40, {**self.hub[f["repo"]][1], f["file"]: [f["bytes"], "d" * 64]}]
        self.start()
        now = next(f for f in self.m["files"] if ml.ref_of(f) == ml.ref_of(kept))
        self.assertEqual((now["sha256"], now["answers"]), (kept["sha256"], kept["answers"]))
        self.assertIn(f"{ml.ref_of(kept)} has other content at dddddddddddd and no answer check of it", self.said)

    def test_three_checks_a_start_and_the_small_ones_first(self):
        self.gpu_file()
        self.start()
        like = next(f for f in self.m["files"] if ml.ref_of(f) == self.m["first_run"][0]["ref"])
        before = len(self.queue())
        for n in range(4):
            other = {**copy.deepcopy(self.m), "id": f"o{n}", "name": f"O{n}", "base": f"other/o{n}", "beside": []}
            f = {**like, "repo": f"litert-community/o{n}", "sha256": str(n) * 64, "bytes": 9 - n}
            other.update(files=[f], first_run=[{"ref": ml.ref_of(f), "since": "2026-12-24", "new": False}])
            self.d["models"].append(other)
        with mock.patch.object(ml, "newer", lambda d, *a: (d, [], True)), mock.patch.object(ml, "first_runs"):
            self.start()
            self.assertEqual([x[0][-12:] for x in self.queue()[before:]], ["3" * 12, "2" * 12, "1" * 12])
            self.start("2026-12-25")
        self.assertEqual([x[0][-12:] for x in self.queue()[before + 3:]], ["0" * 12])

    def test_three_at_once_and_the_new_ones_first(self):
        name, sha = self.gpu_file()
        self.start()
        self.answer(sha, name)
        self.start("2026-12-25")
        self.m["first_run"][0].update(new=False)
        for n in range(4):
            other = copy.deepcopy(self.m)
            other.update(id=f"o{n}", name=f"O{n}")
            other["first_run"][0].update(new=n == 3)
            self.d["models"].append(other)
        self.assertEqual(sorted(ml.first_rows(self.d)), sorted(["o3", self.m["id"], "o0"]))

    # ------------------------------------------------------------ the attached phones
    def both(self):
        sha = self.publish(self.name, "b", "c")
        self.start()
        self.answer(sha)
        self.start("2026-12-25")
        return sha

    def night(self, folder, sides, **change):
        self.runs(folder, sides, **change)
        for p in (self.raw / folder / "app-path-android").glob("*.json"):
            r = json.loads(p.read_text())
            del r["conditions"]["ddp"]
            r["device"].update(modelIdentifier="SM-S942Q", serialSha256="e" * 64)
            p.write_text(json.dumps(r))

    def test_the_older_file_leaves_after_both_kinds_of_phone(self):
        sha = self.both()
        sides = [(s, b, 4) for s in (sha, self.old["sha256"]) for b in ("cpu", "gpu")]
        self.night("2026-12-26-dashboard-v1-s26-android", sides)
        self.start("2026-12-26")
        self.assertEqual(self.m["beside"][0]["night"], "2026-12-26")
        self.assertIn("until both have 3 counted runs from one job of the cloud phones", self.said)
        self.assertIn("2026-12-26-dashboard-v1-s26-android: CPU prompt speed", self.said)
        self.runs("2026-12-28-cloud-week-m1q-36-android", sides)
        self.start("2026-12-29")
        self.assertIn("leaves: both were measured", self.said)
        self.assertEqual((len(self.phone_rows()), "beside" in self.m), (2, False))

    def test_one_kind_of_phone_is_enough_after_two_weeks(self):
        sha = self.both()
        self.night("2026-12-26-dashboard-v1-s26-android", [(s, b, 4) for s in (sha, self.old["sha256"]) for b in ("cpu", "gpu")])
        self.start("2027-01-06")
        self.assertIn("beside", self.m)
        self.start("2027-01-07")
        self.assertNotIn("beside", self.m)

    def test_a_slower_file_on_an_attached_phone_stays_beside(self):
        sha = self.both()
        sides = [(s, b, 4) for s in (sha, self.old["sha256"]) for b in ("cpu", "gpu")]
        self.night("2026-12-26-dashboard-v1-s26-android", sides, speeds={sha: (50.0, 5.0)})
        self.runs("2026-12-28-cloud-week-m1q-36-android", sides)
        self.start("2026-12-29")
        self.assertIn("reads lower than the older one in the newest job on SM-S942Q", self.said)
        self.assertEqual(len(self.phone_rows()), 4)

    def test_a_phone_without_room(self):
        self.both()
        self.d["devices"]["pixel8a"]["part_gb"] = 0.5
        rows = self.phone_rows()
        self.assertEqual(["exclude-on=pixel8a:no-room" in x for x in rows], [False, True] * 2)
        for x in self.d["devices"].values():
            if x["platform"] == "android":
                x["part_gb"] = 0.5
        self.assertEqual(len(self.phone_rows()), 2)

    def test_the_parts_of_the_table_stay_as_they_are(self):
        """schedule.json names the parts by hand, so a pair must not bring a new one."""
        def parts():
            return [[x for x in text.splitlines() if x.startswith("android litert-lm")] for text in ml.android_cuts(self.d).values()]
        self.m["weekly_round"] = True
        before = len(parts())
        self.both()
        beside = [x for part in parts() for x in part if "_at-" in x]
        self.assertEqual((len(parts()), len(beside), any("exclude-on" in x for x in beside)), (before, 2, False))
        need = ml.row_gb([x for part in parts() for x in part], ml.row_sizes(self.d), "-") + ml.ANCHOR_BYTES / 1e9
        self.d["devices"]["pixel8a"]["part_gb"] = need - 0.5
        beside = [x for part in parts() for x in part if "_at-" in x]
        self.assertEqual((len(parts()), [x.split("exclude-on=")[-1].split(":")[0] for x in beside]), (before, ["pixel8a"] * 2))
        self.assertIn(f"{self.repo}/{self.name}", ml.night_pairs(self.d, self.m), "the other phones still compare")

    def test_a_part_with_another_model_in_it(self):
        """The two files of the model alone would fit on the phone, with the other model of the same part they do not."""
        self.m["weekly_round"] = True
        self.both()
        other = {k: v for k, v in copy.deepcopy(self.m).items() if k != "beside"}
        other.update(id="other", name="Other", base="made/other")
        for f in other["files"]:
            f["repo"] = "made/" + f["repo"].split("/")[1]
        self.d["models"].append(other)
        rows = [x for x in ml.platform_rows(self.d, "android", True)[0] if x.startswith("android ") and "_at-" not in x]
        self.d["devices"]["pixel8a"]["part_gb"] = ml.row_gb(rows, ml.row_sizes(self.d), "-") + ml.ANCHOR_BYTES / 1e9 + 0.1
        self.d["devices"]["s26"]["part_gb"] = 100
        self.assertEqual(len(ml.android_cuts(self.d)), 1)
        for text in (*ml.android_cuts(self.d).values(), ml.table(self.d, "android", True)):
            beside = [x for x in text.splitlines() if x.startswith("android ") and "_at-" in x]
            self.assertEqual([x.split("exclude-on=")[-1].split(":")[0] for x in beside], ["pixel8a"] * 2)

    def test_one_pair_at_a_time_at_night(self):
        self.both()
        self.m["weekly_round"] = True
        other = copy.deepcopy(self.m)
        other.update(id="other", name="Other", base="made/other")
        for f in [*other["files"], other["beside"][0]["old"]]:
            f["repo"] = f["repo"].replace("Qwen3.5-0.8B", "Other")
        other["beside"][0]["new"] = other["beside"][0]["new"].replace("Qwen3.5-0.8B/", "Other/", 1)
        self.d["models"].append(other)

        def older():
            return {x.split()[2] for x in ml.table(self.d, "android", True).splitlines() if x.startswith("android ") and "_at-" in x}
        self.assertEqual(older(), {self.repo})
        self.assertEqual((len(ml.night_pairs(self.d, self.m)), len(ml.night_pairs(self.d, other))), (1, 0))
        self.m["beside"][0]["night"] = "2026-12-26"
        self.assertEqual(older(), {self.repo.replace("Qwen3.5-0.8B", "Other")}, "the pair that no night has compared goes first")
        parts = [x for text in ml.android_cuts(self.d).values() for x in text.splitlines() if x.startswith("android litert-lm")]
        self.assertEqual(parts, [x for x in ml.table(self.d, "android", True).splitlines() if x.startswith("android litert-lm")])

    def test_the_rows_are_valid_and_the_phone_finds_each_file(self):
        self.both()
        table = self.top / "x.cells"
        table.write_text(ml.table(self.d, "android", self.m["weekly_round"]))
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(out):
            code = self.validated(table)
        self.assertFalse(code, out.getvalue())
        aside = next(re.search(r" file=(\S+)", x)[1] for x in self.phone_rows() if "_at-" in x)
        self.assertEqual(measured_files.hub_name(aside, self.old["revision"]), self.name)
        self.assertEqual(measured_files.hub_name(aside, "f" * 40), aside, "a file that really is called so")
        self.assertEqual(measured_files.hub_name(aside), aside)
        hub, repo = self.top / "hub", Path(measured_files.repo_dir(self.repo, str(self.top / "hub")))
        for commit, data in ((self.old["revision"], b"old"), ("c" * 40, b"new")):
            sha = hashlib.sha256(data).hexdigest()
            (repo / "blobs").mkdir(parents=True, exist_ok=True)
            (repo / "blobs" / sha).write_bytes(data)
            (repo / "snapshots" / commit).mkdir(parents=True)
            (repo / "snapshots" / commit / self.name).symlink_to(repo / "blobs" / sha)
        with mock.patch.object(measured_files, "content_at", return_value=None):
            for name, commit, data in ((aside, self.old["revision"], b"old"), (self.name, "c" * 40, b"new")):
                self.assertEqual(Path(measured_files.find(self.repo, name, commit, hub=str(hub)).path).read_bytes(), data)

    def validated(self, table):
        with mock.patch.object(sys, "argv", ["validate_cells.py", str(table)]):
            try:
                return validate_cells.main()
            except SystemExit as e:
                return e.code

    def test_a_followed_file_is_followed_to_its_new_name(self):
        """A model outside the weekly round: the weekly table has its followed file alone."""
        self.m.update(follow=[{"ref": f"{self.repo}/{self.name}", "on": ["android"]}], weekly_round=False, native_rows=[])

        def followed():
            return [re.search(r" file=(\S+)", x)[1] for x in ml.platform_rows(self.d, "android", True)[0] if x.startswith("android ")]
        new = "z_" + self.name
        sha = self.publish(new, "b", "c")
        self.start()
        self.assertEqual(followed(), [self.name])
        self.answer(sha, new)
        self.start("2026-12-25")
        self.assertEqual(followed(), [new, self.name])


class Ask(TestContexts, unittest.TestCase):
    """The check of one file, with a made-up download and engine."""

    def setUp(self):
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data, self.ref = b"a model file", "org/repo/x.litertlm"
        self.sha = hashlib.sha256(self.data).hexdigest()
        self.enterContext(mock.patch.object(nf, "ANSWERS", self.top))
        self.enterContext(mock.patch.object(nf, "engine_missing", lambda *a: ""))
        self.enterContext(mock.patch.object(model_bits, "open_hub", self.open_hub))

    def open_hub(self, url, headers=None):
        self.url = url
        out = io.BytesIO(self.data)
        out.headers = {"Content-Length": str(len(self.data))}
        return out

    def check(self, writes=True, runtime="litert-lm", command=False, **options):
        def run(argv, minutes):
            self.argv = argv
            self.file = Path(argv[3])
            if runtime == "mlx-swift":
                self.assertEqual({p.name: p.read_bytes() for p in self.file.iterdir()}, dict.fromkeys(self.parts, self.data))
            else:
                self.assertEqual(self.file.read_bytes(), self.data)
            if writes:
                out = Path(argv[argv.index("--out") + 1])
                out.mkdir(parents=True, exist_ok=True)
                (out / f"r-{len(list(out.glob('*.json')))}.json").write_text(
                    json.dumps({**record(self.ref, self.sha, runtime=runtime), "result": "pass"}))
            return (0 if writes else -9), "Killed"
        with mock.patch.object(nf, "answers", side_effect=run):
            if command:
                args = ["ask", runtime, self.ref, "--revision", "c" * 40, "--sha256", self.sha]
                if "backend" in options:
                    args += ["--backend", options["backend"]]
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(nf.main(args), 0)
                return
            return nf.ask(runtime, self.ref, "c" * 40, self.sha, "llama-server", **options)

    def test_ask_leaves_the_backend_to_the_child_unless_named(self):
        self.parts = ("model.safetensors", "config.json", "tokenizer.json")
        self.ref = "org/repo"
        self.sha = model_bits.content_key(dict.fromkeys(self.parts, self.sha))
        available = {name: {"size": len(self.data)} for name in self.parts}
        with mock.patch.object(model_bits, "hub_files", return_value=("c" * 40, available)):
            for command in (False, True):
                for backend in (None, "cpu", "gpu"):
                    with self.subTest(command=command, backend=backend):
                        self.check(runtime="mlx-swift", command=command, **({"backend": backend} if backend else {}))
                        if backend:
                            self.assertEqual(self.argv[self.argv.index("--backend") + 1], backend)
                        else:
                            self.assertNotIn("--backend", self.argv)

    def test_timed_mlx_folder_is_checked_as_one_content(self):
        names = ("model.safetensors", "config.json", "tokenizer.json")
        sha = model_bits.content_key(dict.fromkeys(names, self.sha))
        available = {name: {"size": len(self.data)} for name in (*names, "README.md")}
        with mock.patch.object(model_bits, "hub_files", return_value=("c" * 40, available)):
            path = nf.download("org/repo", "c" * 40, sha, self.top)
            self.assertEqual({p.name for p in path.iterdir()}, set(names))
            with self.assertRaisesRegex(nf.Failed, "does not match"):
                nf.download("org/repo", "c" * 40, "0" * 64, self.top)

    def test_the_file_at_its_commit_and_then_gone(self):
        self.assertEqual(json.loads(self.check().read_text())["sha256"], self.sha)
        self.assertTrue(self.url.endswith(f"/org/repo/resolve/{'c' * 40}/x.litertlm"))
        self.assertFalse(self.file.parent.exists())

    def test_other_bytes_are_not_asked(self):
        self.data = b"cut"
        with self.assertRaisesRegex(nf.Failed, "the download has sha256"):
            self.check()

    def test_an_engine_that_was_killed_says_nothing_about_the_file(self):
        with self.assertRaisesRegex(nf.Failed, "left no record: Killed"):
            self.check(writes=False)

    def test_a_check_without_an_end_is_stopped_with_its_server(self):
        """The check starts a server; both are gone when the time is over. A check that ends keeps its text and code."""
        self.assertEqual(nf.answers([sys.executable, "-c", "print('said'); raise SystemExit(3)"], None), (3, "said\n"))
        pid = self.top / "pid"
        server = "import os, sys, time; open(sys.argv[1] + '.new', 'w').write(str(os.getpid())); os.rename(sys.argv[1] + '.new', sys.argv[1]); time.sleep(90)"
        check = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {server!r}, sys.argv[1]])"
        real = subprocess.Popen.communicate

        def communicate(p, input=None, timeout=None):
            end = time.monotonic() + 60
            while timeout and not pid.exists() and time.monotonic() < end:     # the time starts when the server is there
                time.sleep(0.02)
            return real(p, input, timeout)
        with mock.patch.object(subprocess.Popen, "communicate", communicate), self.assertRaisesRegex(nf.Failed, "no end after 0.001 minutes"):
            nf.answers([sys.executable, "-c", check, str(pid)], 0.001)
        self.assertLess(time.time() - pid.stat().st_mtime, 60, "it waited for the server to end by itself")
        server_pid = int(pid.read_text())
        stat = Path(f"/proc/{server_pid}/stat") if sys.platform == "linux" else None
        for _ in range(500):
            try:
                os.kill(server_pid, 0)
                if stat and stat.read_text().rsplit(") ", 1)[1].startswith("Z "):
                    return      # a container without an init still lists the ended server
            except (FileNotFoundError, ProcessLookupError):
                return
            time.sleep(0.02)
        self.fail("the server still runs")

    def test_no_engine_no_download(self):
        with mock.patch.object(nf, "engine_missing", lambda *a: "litert-lm-api is not installed"), \
                mock.patch.object(model_bits, "open_hub", side_effect=AssertionError("downloaded")):
            with self.assertRaisesRegex(nf.Failed, "not installed"):
                nf.ask("litert-lm", self.ref, "c" * 40, self.sha, "llama-server")


class Speeds(unittest.TestCase):
    def test_the_newest_day_of_a_name(self):
        head = "platform,runtime,decode_tps,model_sha256,model_id,timestamp\n"
        lines = ["mac,litert-lm,9,,org/repo/x,2026-12-20T01:00:00Z", "mac,litert-lm,9,,org/repo/x,2026-12-22T23:00:00Z", "mac,litert-lm,9,,org/repo/x,2026-12-21T01:00:00Z",
                 "mac,litert-lm,,,org/repo/no-speed,2026-12-21T01:00:00Z", f"mac,litert-lm,9,{'a' * 64},org/repo/y,2026-12-21T01:00:00Z",
                 "android,litert-lm,9,,org/repo/phone,2026-12-21T01:00:00Z"]
        with tempfile.TemporaryDirectory() as t, mock.patch.object(ml, "ROOT", Path(t)):
            (Path(t) / "results/summary").mkdir(parents=True)
            (Path(t) / "results/summary/device-runs.csv").write_text(head + "\n".join(lines) + "\n")
            self.assertEqual(ml.mac_speeds(), ({"a" * 64}, {"org/repo/x": "2026-12-22"}))


class Engine(unittest.TestCase):
    def test_the_version_of_the_lock(self):
        lock = json.loads((nf.ROOT / "environment.lock.json").read_text())["arms"]
        want = lock["litert-lm"]["android"]["tag"].removeprefix("v")
        with mock.patch.object(nf.importlib.metadata, "version", return_value=want):
            self.assertEqual(nf.engine_missing("litert-lm", ""), "")
        with mock.patch.object(nf.importlib.metadata, "version", return_value="0.1.0"):
            self.assertIn(f"pip install litert-lm-api=={want}", nf.engine_missing("litert-lm", ""))
        self.assertIn("llama-server is not here", nf.engine_missing("llama.cpp", "/no/such/llama-server"))
        build = lock["llama.cpp"]["tag"].removeprefix("b")
        for said, there in ((f"version: 1.2.0-dev (build {build}, commit 7b923e60a)", True), ("version: 1.0.0 (build 1, commit 7b923e60a)", False)):
            with mock.patch.object(nf.subprocess, "run", return_value=mock.Mock(stdout=said)):
                self.assertEqual(nf.engine_missing("llama.cpp", "llama-server") == "", there)


if __name__ == "__main__":
    unittest.main()

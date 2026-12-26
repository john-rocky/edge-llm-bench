#!/usr/bin/env python3
"""scripts/newest_files.py from a new file on the Hub to its rows, against a made-up Hub, queue and answers. No network, no model.

    python3 scripts/test_newest_files.py [-k name]
"""
import copy
import hashlib
import io
import json
import os
import re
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
import long_inputs
import measured_files
import model_bits
import model_list as ml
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


class NewestFiles(test_newer_files.MadeUpHub):
    def setUp(self):
        super().setUp()
        self.top = Path(self.enterContext(tempfile.TemporaryDirectory()))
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
            path.write_text(json.dumps(record(ref, sha)))
            return path

        def store(d, known, before_write):
            before_write({listing, old})
            listing.write_text(json.dumps(d))
            old.unlink(missing_ok=True)
            return self.store(d, known)

        self.leaves.side_effect = [["left out: another file"], []]
        with mock.patch.object(ml, "store", store), mock.patch.object(nf, "ask", ask), redirect_stdout(io.StringIO()):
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


class Ask(unittest.TestCase):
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

    def check(self, writes=True):
        def run(argv, minutes):
            self.file = Path(argv[3])
            self.assertEqual(self.file.read_bytes(), self.data)
            if writes:
                out = Path(argv[argv.index("--out") + 1])
                out.mkdir(parents=True, exist_ok=True)
                (out / "r.json").write_text(json.dumps({**record(self.ref, self.sha), "result": "pass"}))
            return (0 if writes else -9), "Killed"
        with mock.patch.object(nf, "answers", side_effect=run):
            return nf.ask("litert-lm", self.ref, "c" * 40, self.sha, "llama-server")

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

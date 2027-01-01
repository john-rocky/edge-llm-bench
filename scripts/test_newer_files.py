#!/usr/bin/env python3
"""A newer file of a model in the weekly run, from the Hub to the list and out of it again, against a made-up Hub answer.
No network, no model.

    python3 scripts/test_newer_files.py [-k name]
"""
import copy
import io
import json
import re
import sys
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_bits
import model_files
import model_list as ml
import newer_files

FORCED = "native-benchmark-1024x256"
PASS = {"result": "pass", "right": 4, "usable": True, "on": "m4max", "date": "2026-12-24", "record": "made up"}


class MadeUpHub(unittest.TestCase):
    """One model of the list, and a Hub, answers and stored runs that a test makes up."""
    maxDiff = None

    def setUp(self):
        full = ml.load()
        self.known = json.loads(model_files.BITS_FILE.read_text())
        self.m = newer_files.before(next(m for m in full["models"] if m["id"] == "qwen3.5-0.8b"))
        self.m.pop("retired", None)     # a stopped one does as well
        self.m["files"] = [f for f in self.m["files"] if f["runtime"] in ("litert-lm", "llama.cpp")]
        self.m["week"] = {k: v for k, v in ml.week_plan(self.m).items() if k not in ("own", "pair")}   # the first job alone
        self.d = {**full, "models": [self.m]}
        self.old = ml.week_ran(self.d, self.m)[0]
        self.repo, self.name = self.old["repo"], self.old["file"]
        self.hub = {}       # {repo: [commit, {file: [bytes, sha256]}]}
        for f in self.m["files"]:
            self.hub.setdefault(f["repo"], [f["revision"], {}])[1][f["file"]] = [f["bytes"], f["sha256"]]
        self.bits = {}      # {sha256 of a new content: what its headers say}
        self.answers = dict(ml.records())
        self.raw = Path(self.enterContext(tempfile.TemporaryDirectory()))
        licence = {k: v for k, v in self.m["licence"].items() if k != "history"}
        for target, name, by in ((model_bits, "hub_json", self.hub_json), (model_bits, "hub_pages", self.hub_pages),
                                 (model_bits, "read_model", lambda ref, commit=None: self.bits[self.content(ref)]),
                                 (ml, "read_licence", lambda *a: dict(licence)), (ml, "records", lambda: dict(self.answers))):
            self.enterContext(mock.patch.object(target, name, by))
        model_files.repos_of.cache_clear()
        self.addCleanup(model_files.repos_of.cache_clear)

    # ------------------------------------------------------------ the Hub
    def content(self, ref):
        repo, _, name = ref.rpartition("/")
        return self.hub[repo][1][name][1]

    def hub_json(self, path):
        if path.startswith("models?"):
            author = urllib.parse.parse_qs(path[7:]).get("author", [""])[0]
            return [{"id": r, "tags": []} for r in self.hub if r.startswith(author + "/")]
        repo = path.removeprefix("models/").partition("/revision/")[0].partition("?")[0]
        commit, files = self.hub.get(repo, ["0" * 40, {}])
        return {"id": repo, "sha": commit, "createdAt": "2026-03-01T00:00:00Z",
                "siblings": [{"rfilename": n, "size": size, "lfs": {"sha256": sha}} for n, (size, sha) in files.items()]}

    def hub_pages(self, path):
        author = re.search(r"author=([^&]+)", path)[1]
        return [{"id": r} for r in self.hub if r.startswith(author + "/")]

    def publish(self, name, digit, commit, size=1_000_000_000, like=None):
        """A commit that brings `name` with the content `digit` repeated, at the bits of the file `like` (default: the old one)."""
        sha = digit * 64
        self.hub[self.repo][0] = commit * 40
        self.hub[self.repo][1][name] = [size, sha]
        self.bits[sha] = self.known[(like or self.old)["sha256"]]
        return sha

    def answered(self, sha, name, **change):
        self.answers[f"{self.repo}/{name}", sha, "litert-lm"] = {b: {**PASS, **change} for b in ("cpu", "gpu")}

    # ------------------------------------------------------------ the list
    def newer(self, well=True):
        self.d, said, got = ml.newer(self.d, "2026-12-24", self.known, self.raw)
        self.m = self.d["models"][0]
        self.assertEqual(got, well, said)
        self.assertEqual(newer_files.errors(self.m, self.known), [])
        return " | ".join(said)

    def job(self):
        return ml.week("android", self.d)["jobs"][0]

    def rows(self, task=FORCED):
        """[(file, processor)] of LiteRT-LM's rows of a task"""
        rows = [x.split() for x in self.job()["rows"] if x.split()[1] == "litert-lm" and x.split()[3] == task]
        return [tuple(next(w for w in r if w.startswith(k)).split("=")[1] for k in ("file=", "backend=")) for r in rows]

    def table(self):
        return json.loads(ml.week_file_table(self.d, "android"))[self.repo]

    def runs(self, folder, sides, job="1", speeds={}, phone="m1q-36", **change):
        """Stored runs of one job: sides = [(sha, processor, how many)], the first of each the one that writes the caches."""
        out = self.raw / folder / "app-path-android"
        out.mkdir(parents=True, exist_ok=True)
        for sha, backend, count in sides:
            for n in range(count):
                r = {"runtime": f"litert-lm-{backend}", "engineVersion": "v0.21.0", "task": FORCED, "model": {"sha256": sha},
                     "metrics": {"promptTokensPerSecond": speeds.get(sha, (100.0, 10.0))[0] + n, "firstEver": n == 0,
                                 "decodeTokensPerSecond": speeds.get(sha, (100.0, 10.0))[1]},
                     "device": {"systemName": "Android"}, "provenance": {},
                     "conditions": {"launchFirstEver": False, "exitCode": 0, "protocolFlags": [], "ddp": {"deviceId": phone, "sessionId": "s", "jobId": job, "executionId": "e", "turns": "x"}}}
                for k, v in change.items():
                    (r["conditions"] if k in r["conditions"] else r["metrics"] if k in r["metrics"] else r)[k] = v
                if log := r["provenance"].get("rawLog"):
                    (out / log).write_text("XNNPack weight cache: written to /data/local/tmp/x\n")
                (out / f"{sha[:6]}-{backend}-{job}-{n}.json").write_text(json.dumps(r))


class NewerFiles(MadeUpHub):
    # ------------------------------------------------------------ the way of a file
    def test_nothing_new(self):
        before = copy.deepcopy(self.d)
        self.assertEqual(self.newer(), "")
        self.hub[self.repo][0] = "a" * 40        # a commit that changes no file of the list, such as a README
        self.assertEqual((self.newer(), self.d), ("", before))

    def test_the_same_name_with_other_content(self):
        was = self.rows()
        sha = self.publish(self.name, "b", "c")
        self.assertIn("its answer check has not run yet: the older one runs alone", self.newer())
        self.assertEqual((self.rows(), self.table()[self.name]["sha256"], self.table()[self.name]["revision"]),
                         (was, self.old["sha256"], self.old["revision"]), "no answer check yet: the week goes on as before")
        self.answered(sha, self.name)
        self.m["files"] = [{**f, "answers": ml.stored_answers(f)} for f in self.m["files"]]
        self.assertIn("runs beside the older one until both have 3 counted runs", self.newer())
        aside = f"{self.name.removesuffix('.litertlm')}_at-{self.old['revision'][:7]}.litertlm"
        self.assertEqual(self.rows(), [(self.name, "cpu"), (aside, "cpu"), (self.name, "gpu"), (aside, "gpu")])
        self.assertEqual({w for x in self.job()["rows"] for w in x.split() if w.startswith("turns=")}, {f"turns={self.job()['label']}"},
                         "one job in turns")
        self.assertEqual({f for f, _ in self.rows("long-context-1024-gen256")}, {self.name}, "the other tasks run the newer file alone")
        self.assertEqual({n: (x["bytes"], x["sha256"], x["revision"], x.get("name")) for n, x in self.table().items()},
                         {self.name: (1_000_000_000, sha, "c" * 40, None),
                          aside: (self.old["bytes"], self.old["sha256"], self.old["revision"], self.name)})
        text = ml.week_table(self.d, "android")
        for words in (f"A newer file: {self.name}, commit {'c' * 12}, 1,000,000,000 bytes",
                      f"beside the older one: {aside}, commit {self.old['revision'][:12]}, {self.old['bytes']:,} bytes"):
            self.assertIn(words, text)
        self.runs("2026-12-28-cloud-week-m1q-36-android", [(s, b, 4) for s in (sha, self.old["sha256"]) for b in ("cpu", "gpu")])
        self.assertIn("leaves: both were measured", self.newer())
        self.assertEqual((self.rows(), self.table()[self.name]["sha256"], "beside" in self.m, "replaced" in self.m), (was, sha, False, False))
        self.assertEqual(self.newer(), "")

    def test_a_new_name_with_the_same_bits(self):
        """The name stands last in the alphabet: the file takes the place of the older one all the same, before others of its set."""
        new = "z_" + self.name
        sha = self.publish(new, "b", "c")
        self.newer()
        self.assertEqual({f for f, _ in self.rows()}, {self.name})
        self.answered(sha, new)
        self.m["files"] = [{**f, "answers": ml.stored_answers(f)} for f in self.m["files"]]
        self.newer()
        self.assertEqual(self.rows(), [(new, "cpu"), (self.name, "cpu"), (new, "gpu"), (self.name, "gpu")])
        self.assertEqual(set(self.table()), {new, self.name})
        self.assertEqual(ml.pick(self.m, self.old["set"], "litert-lm", "cpu", "android")["file"], self.name, "the other tables wait")
        self.runs("2026-12-28-cloud-week-m1q-36-android", [(s, "cpu", 4) for s in (sha, self.old["sha256"])])
        self.newer()
        self.assertEqual({f for f, _ in self.rows()}, {new}, "the older one is still on the Hub, and has no row")
        self.assertEqual(self.m["replaced"], {f"{self.repo}/{self.name}": f"{self.repo}/{new}"})
        self.assertEqual(ml.pick(self.m, self.old["set"], "litert-lm", "cpu", "android")["file"], new)
        self.assertEqual(self.newer(), "")
        third = "zz_" + self.name       # and one more, months later
        sha = self.publish(third, "d", "e")
        self.answered(sha, third)
        self.newer()
        self.assertEqual(self.rows(), [(third, "cpu"), (new, "cpu"), (third, "gpu"), (new, "gpu")])

    def test_another_kind_of_file_replaces_nothing(self):
        other = next(f for f in ml.load()["models"] for f in f["files"] if f["runtime"] == "litert-lm" and f["set"] == "w4")
        for name, like in (("gpu_composite_v0300", None), ("ekv8192", None), ("four", other)):
            self.publish(self.name.replace(".litertlm", f"_{name}.litertlm"), name[0].replace("g", "9").replace("e", "8").replace("f", "7"), "c", like=like)
        self.newer()
        self.assertNotIn("beside", self.m)
        self.assertEqual({f for f, _ in self.rows()}, {self.name})

    def test_a_third_file_before_the_second_was_measured(self):
        self.publish(self.name, "b", "c")
        self.newer()
        sha = self.publish(self.name, "d", "e")
        self.newer()
        self.answered(sha, self.name)
        self.m["files"] = [{**f, "answers": ml.stored_answers(f)} for f in self.m["files"]]
        self.newer()
        self.assertEqual(sorted(x["sha256"] for x in self.table().values()), sorted([sha, self.old["sha256"]]), "the newest beside the measured one")
        for n, digit in ((2, "1"), (10, "2")):
            self.publish(self.name.replace(".litertlm", f"_v{n}.litertlm"), digit, digit)
        self.newer()
        self.assertEqual([p["new"].rpartition("_")[2] for p in self.m["beside"]], ["v10.litertlm"])
        self.assertEqual(self.m["beside"][0]["old"]["sha256"], self.old["sha256"])

    def test_a_file_that_fails_the_answer_check(self):
        sha = self.publish(self.name, "b", "c")
        self.answered(sha, self.name, result="fail", usable=False, right=0)
        self.assertIn("it did not pass the answer check: the older one runs alone", self.newer())
        self.assertEqual(self.table()[self.name]["sha256"], self.old["sha256"])

    def test_no_room_for_both(self):
        sha = self.publish(self.name, "b", "c", size=4_000_000_000)
        self.answered(sha, self.name)
        told = ml.add(self.d, self.m["base"], [], None, "2026-12-24", quiet=True, known=self.known)
        self.assertEqual(({f for f, _ in self.rows()}, set(self.table())), ({self.name}, {self.name}), "the newer one alone")
        self.assertIn("a phone has no room for both", ml.week_table(self.d, "android"))
        self.assertTrue(told["beside"])
        self.assertIn("leaves: a phone has no room for both", self.newer())
        self.assertNotIn("beside", self.m)

    def test_which_runs_are_enough(self):
        sha = self.publish(self.name, "b", "c")
        self.answered(sha, self.name)
        self.newer()
        both, day = (sha, self.old["sha256"]), "2026-12-28-cloud-week-m1q-36-android"
        self.runs("2026-12-20-cloud-week-m1q-36-android", [(s, "cpu", 4) for s in both])             # before the file was seen
        self.runs("2026-12-25-cloud-week-m1q-36-android", [(s, "cpu", 3) for s in both])             # two of them count
        self.runs("2026-12-26-cloud-week-m1q-36-android", [(s, "cpu", 4) for s in both], exitCode=1)
        self.runs("2026-12-26-cloud-week-akita-35-android", [(s, "cpu", 4) for s in both], protocolFlags=["invalid-decode"])
        self.runs("2026-12-27-cloud-week-m1q-36-android", [(s, "cpu", 4) for s in both], launchFirstEver=True)
        self.runs("2026-12-27-cloud-week-akita-35-android", [(s, "cpu", 4) for s in both], provenance={"rawLog": "run.log"})
        self.runs(day, [(sha, "cpu", 4)], job="1")                                                   # two jobs are two phones
        self.runs(day, [(self.old["sha256"], "cpu", 4)], job="2")
        self.runs("2026-12-29-cloud-week-m1q-36-android", [(sha, "cpu", 4), (self.old["sha256"], "cpu", 4), (sha, "gpu", 4)])
        self.newer()
        self.assertIn("beside", self.m, "none of these compares the two on every processor")
        self.runs("2026-12-30-cloud-week-m1q-36-android", [(s, b, 4) for s in both for b in ("cpu", "gpu")])
        self.newer()
        self.assertNotIn("beside", self.m)

    def both(self):
        sha = self.publish(self.name, "b", "c")
        self.answered(sha, self.name)
        self.newer()
        return sha, self.old["sha256"]

    def test_a_slower_file_stays_beside_the_older_one(self):
        new, old = self.both()
        cpu = [(new, "cpu", 4), (old, "cpu", 4)]
        slow = {new: (100.0, 6.3), old: (100.0, 10.0)}      # the prompt speed is the same: one loss is enough
        self.runs("2026-12-28-cloud-week-m1q-36-android", cpu, speeds=slow)
        self.runs("2026-12-28-cloud-week-akita-35-android", cpu, phone="akita-35")
        text = self.newer()
        self.assertIn("CPU prompt speed 102.0 tokens/s with the newer file, 102.0 with the older one (+0.0 %); "
                      "CPU decode 6.3 tokens/s with the newer file, 10.0 with the older one (-37.0 %)", text)
        self.assertIn(f"reads lower than the older one in the newest job on m1q-36: both stay in the list. To take it all the same: newer --take {self.repo}/{self.name}", text)
        self.assertEqual(len(self.rows()), 4)
        with self.subTest("the other phone does not outvote it, a week later either"):
            self.runs("2027-01-04-cloud-week-akita-35-android", cpu, phone="akita-35")
            self.newer()
            self.assertIn("beside", self.m)
        with self.subTest("a person takes it"):
            d, said, _ = ml.newer(copy.deepcopy(self.d), "2027-01-05", self.known, self.raw, [f"{self.repo}/{self.name}"])
            self.assertNotIn("beside", d["models"][0])
            self.assertIn("-37.0 %", " ".join(said))
        self.runs("2027-01-04-cloud-week-m1q-36-android", cpu)
        self.assertIn("leaves: both were measured", self.newer(), "the newest job of that phone shows no loss")

    def test_the_limit_of_a_loss(self):
        """More than 5 % lower, and no run of the newer file as fast as one of the older."""
        for runs, stays in (([9.5, 9.5, 9.5], False), ([9.4, 9.4, 9.4], True), ([20, 20, 20], False), ([8, 8, 9.7], True),
                            ([8, 8, 9.8], False), ([8, 8, 11], False), ([9.6, 9.7, 9.75], False)):
            with self.subTest(runs=runs):
                sides = map(newer_files.spread, ([9.8, 10.0, 10.2], runs))
                self.assertEqual(newer_files.lower({"speeds": [("CPU", "decode", *sides)]}), stays)

    def test_what_a_pair_still_lacks(self):
        new, old = self.both()
        self.runs("2026-12-28-cloud-week-m1q-36-android", [(new, "cpu", 4), (old, "cpu", 4), (old, "gpu", 4)])
        self.runs("2026-12-28-cloud-week-m1q-36-android", [(new, "gpu", 4)], exitCode=1)
        self.assertIn("until both have 3 counted runs from one job of the cloud phones; 2026-12-28-cloud-week-m1q-36-android, counted runs on the GPU: "
                      "0 of the newer file, 3 of the older one", self.newer())

    def test_a_processor_on_which_neither_file_runs(self):
        new, old = self.both()
        day = "2026-12-28-cloud-week-m1q-36-android"
        self.runs(day, [(new, "gpu", 4), (old, "gpu", 4)], exitCode=1)
        self.newer()
        self.assertIn("beside", self.m, "no run that counts at all compares nothing")
        self.runs(day, [(new, "cpu", 4), (old, "cpu", 4)])
        self.assertIn("leaves: both were measured", self.newer())

    def test_a_ref_that_is_no_newer_file_is_refused(self):
        with mock.patch.object(ml, "load", lambda: self.d), mock.patch.object(ml, "write") as write, redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(sys, "argv", ["model_list.py", "newer", "--take", "a/b/c.litertlm"]):
            self.assertRaises(SystemExit, ml.main)
            write.assert_not_called()
        self.assertIn("--take a/b/c.litertlm: no newer file of this name", err.getvalue())

    def test_the_hub_does_not_answer(self):
        before = copy.deepcopy(self.d)
        with mock.patch.object(model_bits, "hub_files", side_effect=OSError("no route")):
            self.assertIn("not read (OSError: no route): it stays as it is", self.newer(well=False))
        self.publish(self.name, "b", "c")
        with mock.patch.object(model_bits, "read_model", side_effect=ValueError("a form nobody knows")):
            self.assertIn("could not be read", self.newer(well=False))
        self.assertEqual(self.d, before)

    def test_a_file_named_by_hand_keeps_its_place(self):
        gguf = next(f for f in self.m["files"] if f["runtime"] == "llama.cpp")
        self.m["week"] = {"order": 1, "files": {"android": [ml.ref_of(self.old), ml.ref_of(gguf)]}, "note": "made up"}
        self.publish(self.name.replace(".litertlm", "_v2.litertlm"), "b", "c")
        self.newer()
        self.assertNotIn("beside", self.m)
        self.publish(self.name, "d", "e")
        self.newer()
        self.assertEqual(self.m["beside"][0]["new"], ml.ref_of(self.old))

    def test_two_new_models_first_and_the_rows_of_one_job(self):
        """The longest job there is: a model with all tasks, and the older file beside it."""
        sha = self.publish(self.name, "b", "c")
        self.answered(sha, self.name)
        self.newer()
        self.assertEqual(len(self.job()["rows"]), 14)
        with mock.patch.object(ml, "WEEK_ROWS", 13):
            self.assertEqual({f for f, _ in self.rows()}, {self.name}, "a job that would be too long goes without the older one")
        import turns
        self.assertEqual(ml.WEEK_ROWS, len(turns.LETTERS))

    def test_a_job_that_also_has_an_executorch_file(self):
        d = ml.load()
        m = next(m for m in d["models"] if ml.week_plan(m).get("also", {}).get("android"))
        m.pop("retired", None)
        old = ml.week_ran(d, m)[0]
        self.assertEqual({f["runtime"] for f in ml.week_ran(d, m)}, {"litert-lm", "llama.cpp"})
        new = next(f for f in m["files"] if ml.ref_of(f) == ml.ref_of(old))
        m["beside"] = [{"old": dict(old, revision="1" * 40, sha256="b" * 64), "new": ml.ref_of(old), "since": "2026-12-24"}]
        job = next(j for j in ml.week("android", d)["jobs"] if j["model"] == m["id"])
        aside = newer_files.aside(m["beside"][0]["old"], ml.ref_of(new))["file"]
        self.assertTrue(job["newer"][0]["room"])
        self.assertEqual((sum(f"file={aside} " in x for x in job["rows"]), sum(x.split()[1] == "executorch" for x in job["rows"])), (2, 1))

    # ------------------------------------------------------------ the command
    def test_a_dry_run_prints_the_rows_and_writes_nothing(self):
        sha = self.publish(self.name, "b", "c")
        self.answered(sha, self.name)
        out = io.StringIO()
        with mock.patch.object(ml, "load", lambda: self.d), mock.patch.object(ml, "write") as write, redirect_stdout(out), \
                redirect_stderr(io.StringIO()), mock.patch.object(sys, "argv", ["model_list.py", "newer", "--dry-run", "--raw", str(self.raw)]):
            self.assertEqual(ml.main(), 0)
            write.assert_not_called()
        self.assertIn(f"has other content at {'c' * 12}", out.getvalue())
        self.assertRegex(out.getvalue(), rf"would write for Qwen3\.5 0\.8B:\n(  .*\n)*  android litert-lm .*_at-{self.old['revision'][:7]}\.litertlm ")


if __name__ == "__main__":
    sys.path.insert(0, str(ml.ROOT / "android" / "ddp"))
    unittest.main()

"""Counts of right answers that a Linux computer starts by itself. No program, model or page is fetched."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from next.tools import counts_make as make


def file(letter, *systems, runtime="litert-lm"):
    return dict(sha256=letter * 64, ref=f"org/{letter}", file=letter, runtime=runtime, bytes=1e9, systems=list(systems), source_directory="/models")


class Made(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup); self.box = Path(folder.name).resolve()
        self.results, self.work = self.box / "results", self.box / "work"; self.results.mkdir(); self.work.mkdir(); self.asked, self.ends, self.guarded, self.backend = [], {}, [], "cpu"
        self.engines = {"llama.cpp": dict(tag="b1"), "litert-lm": dict(tag="v1")}; self.lacks, self.fetched, self.offline = set(), [], False
        self.files = [file("a", "linux-cpu", "windows"), file("b", "windows"), file("c", "linux-cpu", runtime="llama.cpp"), file("d"), file("e", "linux-cpu", "wsl", runtime="mlx-swift")]
        for where, what, value in ((make.to_count, "inventory", self.inventory), (make.answers, "plan", lambda files, args: files), (make.answers, "run", self.answers), (make.linux_engines, "releases", lambda: self.engines), (make.linux_engines, "missing", lambda assets: [a for a in assets if a["tag"] in self.lacks]), (make.linux_engines, "fetch", self.fetch), (make.linux_answers, "guard", lambda *a: self.guarded.append(a))):
            p = patch.object(where, what, value); p.start(); self.addCleanup(p.stop)

    def fetch(self, runtimes, again, say):
        self.fetched += runtimes
        if self.offline: raise self.offline
        self.lacks -= {self.engines[r]["tag"] for r in runtimes}

    def inventory(self, devices, view):
        self.assertEqual(devices, {"linux-cpu": {"answers": {"max_gb": 4}}}); return self.files

    def answers(self, files, args, deadline, directory, history):
        """A stand-in for the run of scripts/answers.py: what it does with each file is in self.ends."""
        self.assertEqual((args.missing, args.together, args.backend, args.out, args.results), (True, True, self.backend, self.work, self.results)); self.deadline = deadline; self.assertEqual(list(directory.iterdir()), []); failed = False
        for f in files:
            if history.blocked(f, "engine 1"): continue
            self.asked.append(f["ref"]); end = self.ends.get(f["sha256"][0])
            if end == "count": self.counted(f["sha256"]); history.completed(f)
            elif end: failed = True; history.failed(f, "engine 1", end)
        return int(failed)

    def counted(self, sha):
        path = self.results / "2027-01-02" / f"{sha[:3]}.jsonl"; path.parent.mkdir(exist_ok=True); path.write_text(json.dumps({"sha256": sha}) + "\n")

    def run_it(self, *more):
        with patch.object(sys, "argv", ["counts_make.py", "--results", str(self.results), "--work", str(self.work), "--view", str(self.box / "view.json"), "--hours", "2", *more]), contextlib.redirect_stdout(io.StringIO()) as out:
            code = make.main()
        return code, out.getvalue()

    def test_which_files(self):
        """Those of the two programs that Linux can ask, in the order of the list, and none whose count lies here. A broken file in the results stops nothing."""
        refs = lambda: [f["ref"] for f in make.due(None, self.results, 4)]
        self.assertEqual(refs(), ["org/a", "org/c"]); self.counted("a" * 64); (self.results / "2027-01-02" / "half.jsonl").write_text("{")
        with contextlib.redirect_stdout(io.StringIO()) as out: self.assertEqual(refs(), ["org/c"])
        self.assertIn("half.jsonl: no count", out.getvalue())
        code, said = self.run_it("--list"); self.assertEqual((code, self.asked, self.guarded), (0, [], [])); self.assertIn("org/c", said); self.assertTrue(said.endswith("1 files wait for a count here.\n"), said)

    def test_programs(self):
        """A program that the lock file has pinned anew, or that a new computer never had, comes by itself. One that does not come makes the run fail, and the other files are still counted."""
        self.lacks = {"b1"}; code, _ = self.run_it(); self.assertEqual((code, self.fetched, self.lacks, self.asked), (0, ["llama.cpp"], set(), ["org/a", "org/c"]))
        self.fetched = []; self.run_it(); self.assertEqual(self.fetched, [])
        for why in (ValueError("no network"), subprocess.TimeoutExpired("llama-server", 30)):
            self.fetched, self.lacks, self.offline, self.asked = [], {"b1", "v1"}, why, []; code, said = self.run_it(); self.assertEqual((code, self.fetched, self.asked), (1, ["llama.cpp", "litert-lm"], ["org/a", "org/c"]))
            self.assertIn(f"llama.cpp: {why}", said)
        self.fetched, self.files = [], [f for f in self.files if f["runtime"] != "llama.cpp"]; self.run_it(); self.assertEqual(self.fetched, ["litert-lm"])     # only what the waiting files need
        self.fetched = []; self.run_it("--list"); self.assertEqual(self.fetched, [])
        self.backend = "gpu"; self.files = [file("e", "linux-cpu", runtime="mlx-swift")]; self.run_it("--gpu"); self.assertEqual((self.fetched, self.asked[-1]), ([], "org/e"))     # MLX is no published file

    def test_the_card(self):
        """MLX files go to the card, and only there."""
        self.files.append(file("f", "windows", runtime="mlx-swift")); self.backend = "gpu"; self.ends = {"e": "count"}
        self.assertEqual(self.run_it("--gpu"), (0, "1 files wait for a count here.\n1 counted, 0 left.\n")); self.assertEqual(self.asked, ["org/e"])

    def test_the_folder_of_mlx_goes_too(self):
        """An MLX folder is written down as its turn comes, for the run that is killed too. What lay in it before stays."""
        class Killed(BaseException): pass
        hub = self.box / "hub"; place = hub / "snapshots/1"; place.mkdir(parents=True); (place / "config.json").write_text("mine"); self.backend = "gpu"; e = self.files[-1]; e.update(file="", repo="org/e", revision="1"); del e["source_directory"]
        there = dict.fromkeys(("config.json", "model-00001-of-00002.safetensors", "model-00002-of-00002.safetensors", "tokenizer.json", "README.md")); real = self.answers; left = lambda: sorted(p.name for p in place.iterdir())
        def run(files, args, deadline, directory, history):
            def fetched(f, engine):
                code = make.History.blocked(history, f, engine)
                for name in ("model-00001-of-00002.safetensors", "tokenizer.json"): (place / name).write_text("fetched")
                if self.ends["e"] == "kill": raise Killed
                return code
            history.blocked = fetched; return real(files, args, deadline, directory, history)
        with patch.object(make.linux_answers.compare, "snapshot", lambda f: place), patch.object(make.linux_answers.compare, "hub_repo", lambda f: hub), patch.object(make.model_bits, "hub_files", lambda repo, revision: (revision, there)), patch.object(make.answers, "run", run):
            self.ends = {"e": "kill"}
            with self.assertRaises(Killed): self.run_it("--gpu")
            self.assertEqual(left(), ["config.json", "model-00001-of-00002.safetensors", "tokenizer.json"]); self.ends = {"e": "count"}; self.run_it("--gpu"); self.assertEqual(left(), ["config.json"])
        self.assertEqual(json.loads((self.work / "fetched.json").read_text()), {})

    def test_the_card_has_a_work_folder_of_its_own(self):
        """A run on the processor and one on the card, at the same time, with the same --results."""
        seen = []
        for more in ((), ("--gpu",)):
            with patch.object(sys, "argv", ["counts_make.py", "--results", str(self.results), "--hours", "2", "--list", "--view", "v", *more]), contextlib.redirect_stdout(io.StringIO()), patch.object(make.fcntl, "flock", lambda lock, how: seen.append(Path(lock.name).parent.name)): make.main()
        self.assertEqual(seen, ["counts-work", "counts-work-gpu"])

    def test_one_after_the_other(self):
        """A file that fails costs the others nothing. After the third time in the same way it is left out."""
        self.ends = {"a": ValueError("no right answer at all"), "c": "count"}; code, said = self.run_it()
        self.assertEqual((code, self.asked), (1, ["org/a", "org/c"])); self.assertIn("org/a failed (ValueError)", said); self.assertTrue(said.endswith("1 counted, 1 left.\n"), said)
        self.assertEqual(self.run_it()[0], 1); self.assertIn("three times for the same cause", self.run_it()[1]); self.asked.clear()
        self.assertEqual(self.run_it(), (0, "1 files wait for a count here.\n0 counted, 1 left.\n")); self.assertEqual(self.asked, [])
        self.counted("a" * 64); self.assertEqual(self.run_it(), (0, "0 files wait for a count here.\n0 counted, 0 left.\n"))

    def test_replies_are_progress(self):
        """A file that gets further each time is not given up, asked one question at a time or several."""
        self.ends = {"a": ValueError("a slow reply"), "c": ValueError("a slow reply")}; paths = [make.linux_answers.maths.progress_path(f, self.work, n) for f, n in ((self.files[0], 1), (self.files[2], make.linux_answers.maths.TOGETHER))]
        for i in range(5):
            for path in paths: path.write_text("reply\n" * (i + 1))
            self.asked.clear(); self.run_it(); self.assertEqual(self.asked, ["org/a", "org/c"])

    def test_after_a_kill(self):
        """Files at which runs were killed come after the others, however many there are. The programs of a killed run go."""
        class Killed(BaseException): pass
        def hang(files, args, deadline, directory, history):
            (directory / "engine").touch()
            for f in files:
                history.blocked(f, "engine 1"); self.asked.append(f["ref"])
                if f["sha256"][0] in "ac": raise Killed
                self.counted(f["sha256"]); history.completed(f)
        self.files.append(file("f", "linux-cpu"))
        with patch.object(make.answers, "run", hang):
            for asked in (["org/a"], ["org/c"], ["org/f", "org/a"], ["org/c"]):
                self.asked.clear()
                with self.assertRaises(Killed): self.run_it()
                self.assertEqual(self.asked, asked); self.assertTrue((self.work / "programs/engine").exists())
        self.asked.clear(); self.run_it(); self.assertEqual(self.asked, ["org/a", "org/c"]); self.assertEqual(json.loads((self.work / "killed.json").read_text()), {}); self.assertFalse((self.work / "programs").exists())

    def test_a_list_is_broken(self):
        """A list that cannot be read stops no run, and is a good one after it."""
        for name in ("failures.json", "fetched.json"):
            for text in ("", "{\"litert-lm/", "null"):
                (self.work / name).write_text(text); self.asked.clear(); code, said = self.run_it(); self.assertEqual((code, self.asked), (0, ["org/a", "org/c"]), (name, text)); self.assertIn("unreadable", said)
        for text in ("", '{"litert-lm/', "[]", "null", json.dumps({"litert-lm/" + "a" * 64: None})):
            (self.work / "killed.json").write_text(text); self.asked.clear(); code, said = self.run_it()
            self.assertEqual((code, self.asked, json.loads((self.work / "killed.json").read_text())), (0, ["org/a", "org/c"], {}), text); self.assertIn("unreadable", said)

    def test_downloads(self):
        """What a count downloaded goes with the end of the count. A file that lay here before stays, and so does one that its owner puts there later."""
        hub = self.box / "hub"; hub.mkdir(); (hub / "c").write_text("mine"); self.ends = {"a": "count", "c": "count"}
        for f in self.files: del f["source_directory"]
        with patch.object(make.linux_answers.compare, "snapshot", lambda f: hub), patch.object(make.linux_answers.compare, "hub_repo", lambda f: hub), patch.object(make.linux_answers.compare.model_list, "shards", lambda f: [f["file"]]):
            real = self.answers
            def run(files, *rest): (hub / "a").write_text("fetched"); return real(files, *rest)
            with patch.object(make.answers, "run", run): self.run_it()
            self.assertEqual([p.name for p in hub.iterdir()], ["c"]); self.files.append(file("f", "linux-cpu")); del self.files[-1]["source_directory"]; self.run_it()
            self.assertEqual(json.loads((self.work / "fetched.json").read_text()), {})
            (hub / "a").write_text("fetched"); (self.work / "fetched.json").write_text(json.dumps({"litert-lm/" + "a" * 64: {"repository": str(hub), "files": [str(hub / "a")]}})); self.files.clear(); self.run_it()
            self.assertEqual([p.name for p in hub.iterdir()], ["c"])     # the last download of a run that was killed

    def test_when_it_ends(self):
        """The guard ends everything at the hour that was given. Some minutes earlier no more question is asked."""
        before = time.monotonic(); self.run_it(); (work, end), = self.guarded
        self.assertEqual(work, self.work); self.assertTrue(7190 < end - before <= 7210, end - before); self.assertAlmostEqual(end - self.deadline, 900)
        for more in (("--hours", "0"), ("--hours", "-1"), ()): self.asked.clear(); self.guarded.clear(); self.assertEqual(self.run_it(*more)[0], 0); self.assertEqual((self.asked, self.guarded), ([], [])); (self.work / "stop").touch()

    def test_two_at_once(self):
        with open(self.work / "lock", "w") as other:
            fcntl.flock(other, fcntl.LOCK_SH); self.assertEqual(self.run_it(), (1, "Another run is at work in this folder.\n")); self.assertEqual(self.asked, [])
        self.run_it(); self.assertEqual(self.asked, ["org/a", "org/c"])

    def test_the_page(self):
        """What is no whole page is not kept, and the last good copy serves for eight days."""
        good = self.box / "good.json"; good.write_text(json.dumps({"rows": [{"id": "r", "model": "m", "cells": {}}], "views": [{"id": "day"}], "numbers": {}})); none = (self.box / "none").as_uri(); wrong = []
        for i, text in enumerate(("<html>", "{}", json.dumps({"rows": [{"id": "r"}], "views": [{"id": "day"}], "numbers": {}}), json.dumps({"rows": [], "views": [{"id": "day"}], "numbers": {}}), "\ufeff" + good.read_text())): (self.box / f"bad{i}").write_text(text, encoding="utf-8"); wrong.append((self.box / f"bad{i}").as_uri())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaisesRegex(ValueError, "no usable view.json"): make.page(self.work, none)
            path = make.page(self.work, good.as_uri()); self.assertEqual(path.read_bytes(), good.read_bytes()); self.assertEqual(out.getvalue(), "")
            for url in (none, *wrong): self.assertEqual(make.page(self.work, url), path); self.assertEqual(path.read_bytes(), good.read_bytes())
            self.assertEqual(out.getvalue().count("The last copy is used."), 6); os.utime(path, (time.time() - 9 * 86400,) * 2)
            with self.assertRaisesRegex(ValueError, "no usable view.json"): make.page(self.work, none)


if __name__ == "__main__":
    unittest.main()

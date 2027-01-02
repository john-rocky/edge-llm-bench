"""Counts of right answers that machines hand over, carried to a stand-in of the public repository."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from next.tools import counts_home
import school_maths as maths

WHO = {f"GIT_{a}_{b}": v for a in ("AUTHOR", "COMMITTER") for b, v in (("NAME", "test"), ("EMAIL", "test@example.com"))}


def git(repo, *words):
    return subprocess.run(["git", "-C", str(repo), *words], capture_output=True, text=True, check=True, env={**os.environ, **WHO}).stdout.strip()


class Carried(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """A stand-in with the files of this checkout and a history of its own. It lacks one count, which a machine offers."""
        folder = tempfile.TemporaryDirectory(); cls.addClassCleanup(folder.cleanup); cls.top = Path(folder.name).resolve()
        ours = Path(git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir")); tree = git(ROOT, "rev-parse", "HEAD^{tree}")
        cls.public, cls.clone = cls.top / "public.git", cls.top / "clone"
        for repo, words in ((cls.public, ["--bare"]), (cls.clone, [])):
            subprocess.run(["git", "init", "-q", "-b", "main", *words, str(repo)], check=True)
            own = repo if words else repo / ".git"; (own / "objects/info/alternates").write_text(f"{ours / 'objects'}\n"); git(repo, "config", "maintenance.auto", "false"); git(repo, "config", "gc.auto", "0")
        git(cls.public, "update-ref", "refs/heads/main", git(cls.public, "commit-tree", tree, "-m", "the files of today")); git(cls.clone, "remote", "add", "origin", str(cls.public))
        git(cls.clone, "sparse-checkout", "set", "--no-cone", "/*", "!/results/raw/*", "!/docs")
        counts_home.newest(cls.clone)
        live = [json.loads(l) for l in (cls.clone / "next/lists/answers.jsonl").read_text(encoding="utf-8").splitlines()]
        cls.path = next(Path(x["count"]) for x in live if x.get("count") and x["ok"] and "llama.cpp__" in x["count"] and "Qwen3-0.6B" in x["count"])
        cls.data = (cls.clone / cls.path).read_bytes(); cls.name = "/".join(cls.path.parts[-2:])
        cls.renewed(); cls.now = cls.lines(); cls.drop(cls.path)

    @classmethod
    def renewed(cls):
        """The list made anew from the counts that are there, as a commit on the stand-in's main."""
        subprocess.run([sys.executable, "-B", "next/answers_list.py"], cwd=cls.clone, check=True, capture_output=True)
        git(cls.clone, "add", "-A", "--", "results/school-maths", "next/lists/answers.jsonl"); git(cls.clone, "commit", "-q", "--allow-empty", "-m", "start"); git(cls.clone, "push", "-q", "origin", "HEAD:refs/heads/main")

    @classmethod
    def drop(cls, path):
        """The stand-in as if this count had never come: main without it and the lines that rest on it, and without a history."""
        listing = cls.clone / "next/lists/answers.jsonl"; kept = [l for l in listing.read_text(encoding="utf-8").splitlines(True) if str(path) not in (json.loads(l).get("count"), json.loads(l).get("against"))]
        (cls.clone / path).unlink(); listing.write_text("".join(kept), encoding="utf-8"); cls.renewed()      # the list takes no line away by itself
        git(cls.public, "update-ref", "refs/heads/main", git(cls.public, "commit-tree", "main^{tree}", "-m", "the files of today")); counts_home.newest(cls.clone)

    @classmethod
    def lines(cls):
        return sorted(git(cls.public, "show", "main:next/lists/answers.jsonl").splitlines())

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=self.top); self.addCleanup(folder.cleanup); self.box = Path(folder.name)
        self.start = git(self.public, "rev-parse", "main"); self.addCleanup(git, self.public, "update-ref", "refs/heads/main", self.start)

    def offer(self, data, name=None):
        path = self.box / (name or self.name); path.parent.mkdir(parents=True, exist_ok=True); path.write_bytes(data)

    def carry(self, held=(), dry=False):
        return counts_home.carry(self.clone, str(self.box), list(held), dry)

    def changed(self, **values):
        return (json.dumps({**json.loads(self.data), **values}, ensure_ascii=False) + "\n").encode()

    def scored(self, said):
        """The count with these answers, and the score that they give."""
        cut = json.loads(self.data)["cut_replies"]
        return self.changed(said=said, no_number=said.count(""), right="".join("01"[v == a and i not in cut] for i, (v, a) in enumerate(zip(said, maths.numbers(300)))))

    def test_a_finished_count_goes_once(self):
        """It brings the list that the page reads with it, in one commit, and the next look sends nothing. A second count of the file stays where it is."""
        second, name = self.changed(days={json.loads(self.data)["date"]: 300}), self.name.replace(".jsonl", "__000001.000000.jsonl")
        self.offer(self.data); self.offer(second, name); good, words = self.carry(); self.assertTrue(good)
        self.assertIn(f"sent 1 as {git(self.public, 'rev-parse', '--short=9', 'main')}: {self.name}; 1 of a file that the same build has counted", words)
        self.assertEqual(self.lines(), self.now); self.assertEqual(git(self.public, "log", "-1", "--format=%s", "main"), counts_home.SUBJECT)
        self.assertEqual(git(self.public, "rev-parse", "main^"), self.start); self.assertEqual(git(self.public, "diff", "--name-only", "main^", "main").splitlines(), ["next/lists/answers.jsonl", str(self.path)])
        self.assertEqual(self.carry(), (True, "sent 0; 1 published already; 1 of a file that the same build has counted"))
        (self.clone / "results/school-maths/2026-12-25/torn.jsonl").write_text('{"x": 1}'); git(self.clone, "add", "results/school-maths"); git(self.clone, "commit", "-q", "-m", "no count")
        (self.clone / "results/school-maths/2026-12-25/torn.jsonl").write_text('{"x": '); git(self.clone, "commit", "-q", "-a", "-m", "torn"); git(self.clone, "rm", "-q", "--sparse", "results/school-maths/2026-12-25/torn.jsonl")
        side = git(self.public, "commit-tree", f"{self.start}^{{tree}}", "-p", self.start, "-m", "begun before the count came"); git(self.clone, "rm", "-q", "--sparse", "--", str(self.path)); git(self.clone, "commit", "-q", "-m", "wrong"); git(self.clone, "push", "-q", "origin", "HEAD:refs/heads/main")
        git(self.public, "update-ref", "refs/heads/main", git(self.public, "commit-tree", "main^{tree}", "-p", side, "-p", "main", "-m", "merge"))
        words = self.carry()[1]; self.assertIn("sent 0; 1 taken off main since they were published; waits: ", words); self.assertIn(f"{name} (another count of this file by this build was taken off main. To let it go: go {name} ", words)

    def test_what_looks_broken(self):
        """The same file by another build counts as a witness, for the count as much as against it."""
        checks = counts_home.Checks(self.clone, []); count = json.loads(self.data); near, far = ("1" * n + "0" * (300 - n) for n in (62, 250)); count["right"] = "1" * 60 + "0" * 240; content = checks.content
        for model in ({"model": "one"}, {}):
            checks.file = {"sha256:" + "0" * 64: model, "sha256:" + count["sha256"]: model}; other = lambda right, **more: {**count, "engine": "another", "right": right, **more}
            checks.public = [other(far)]; self.assertIn("60 right is far below each of the 1 other counts", checks.odd(count)); checks.public = [other(near), other(far, sha256="0" * 64)]; self.assertEqual(checks.odd(count), "")
            checks.public = [other(far, sha256="0" * 64)]; self.assertEqual(bool(checks.odd(count)), bool(model))       # without a model nothing says that the two belong together

    def test_what_waits_for_a_person(self):
        """Each says why, and main stays as it is."""
        count = json.loads(self.data); said, far = count["said"], [str(100000 + i) for i in range(290)]; machine = count["machine"]; escaped = self.data.replace(json.dumps(machine).encode(), b'"\\u%04x%s"' % (ord(machine[0]), machine[1:].encode()))
        short = min((w for l in (ROOT / "devices/unpublished.tsv").read_text().splitlines()[1:] for w in l.split("\t") if w), key=len); self.assertNotEqual(escaped, self.data)
        self.offer(b"", "2027-01-02/empty.jsonl"); self.assertEqual(self.carry(), (True, "sent 0; refused: 2027-01-02/empty.jsonl (it has no end of line: it may not be whole)"))
        for words, data, name, held in (("do not give this score", self.changed(right="1" * 300), None, ()), ("and its folder", self.data.replace(b'"date": "2', b'"date": "1'), None, ()), ("its path is not", self.data, "2027-01-02/a b.jsonl", ()),
                                        ("no end of line", self.data[:-1], None, ()), ("has not come yet", self.data.replace(json.dumps(count["date"]).encode(), b'"2999-01-01"'), "2999-01-01/" + self.path.name, ()), ("not public", self.data, None, ["qwen3-0.6b-gguf"]), ("not public", escaped, None, [machine[:-1]]), ("not public", self.changed(machine=short.upper()), None, ()), ("not public", self.changed(machine="B7"), None, ["b7"]),
                                        ("20 questions in a row", self.scored([*said[:270], *[""] * 20, *["5", "6"] * 5]), None, ()), ("of 300 questions have no answer", self.scored([v if i % 2 else "" for i, v in enumerate(said)]), None, ()),
                                        ("far below each", self.scored(far + said[290:]), None, ())):
            with self.subTest(words):
                shutil.rmtree(self.box); self.offer(data, name); good, line = self.carry(held)
                self.assertTrue(good); self.assertIn("sent 0; waits: " if "questions" in words or "far" in words else "sent 0; refused: ", line); self.assertIn(words, line); self.assertEqual(git(self.public, "rev-parse", "main"), self.start)
        go = line.split("To let it go: ")[1].rstrip(")"); self.offer(self.scored(["7", *far[1:], *said[290:]])); self.assertIn("sent 0; waits: ", self.carry([go])[1])      # other bytes than those that were read
        self.offer(data); self.assertIn("sent 1 as", self.carry([go])[1])

    def test_a_count_that_others_are_held_against(self):
        """The log says how many files have another verdict with it."""
        path = next(Path(x["against"]) for x in map(json.loads, self.now) if "granite-4.2-3b-MLX-w4e8" in str(x.get("against"))); data = (self.clone / path).read_bytes()
        counts_home.newest(self.clone); self.drop(path); before = counts_home.verdicts(self.clone)
        self.offer(data, "/".join(path.parts[-2:])); good, words = self.carry(); counts_home.newest(self.clone); after = counts_home.verdicts(self.clone); self.assertTrue(good)
        turned = sum(after[mark] != old for mark, old in before.items()); self.assertGreater(turned, 1); self.assertIn(f"; {turned} other files have another verdict now", words)

    def test_main_moves_meanwhile(self):
        """Another commit that came first stays, and the count goes on top of it."""
        self.offer(self.data); real, moved = counts_home.commit, []
        def late(repo, files):
            if not moved: moved.append(git(self.public, "commit-tree", "main^{tree}", "-p", "main", "-m", "other")); git(self.public, "update-ref", "refs/heads/main", moved[0])
            return real(repo, files)
        with patch.object(counts_home, "commit", late): self.assertTrue(self.carry()[0])
        self.assertEqual(git(self.public, "rev-parse", "main^"), moved[0]); self.assertEqual(self.lines(), self.now)

    def test_only_what_stands_on_main_is_called_sent(self):
        """A push that broke off may have arrived. One that went elsewhere has not. Without an answer from main nobody knows."""
        self.offer(self.data); real = counts_home.git
        for code in (None, 1):
            def broke_off(repo, *words, check=True): return subprocess.CompletedProcess(words, code, "", "the line broke") if words[0] == "push" and not real(repo, *words) else real(repo, *words, check=check)
            with patch.object(counts_home, "git", broke_off): good, words = self.carry()
            self.assertTrue(good); self.assertIn("sent 1 as", words); self.assertEqual(self.lines(), self.now); git(self.public, "update-ref", "refs/heads/main", self.start)
        with patch.object(counts_home, "git", lambda repo, *words, check=True: subprocess.CompletedProcess(words, None, "", "no end") if words[0] == "push" else real(repo, *words, check=check)): good, words = self.carry()
        self.assertFalse(good); self.assertIn("not known whether", words); self.assertIn("will arrive (no end)", words)
        other = self.box / "other.git"; subprocess.run(["git", "clone", "-q", "--bare", "--shared", str(self.public), str(other)], check=True); git(self.clone, "remote", "set-url", "--push", "origin", str(other)); self.addCleanup(git, self.clone, "config", "--unset", "remote.origin.pushurl")
        good, words = self.carry(); self.assertFalse(good); self.assertIn("main did not take the commit: ", words); self.assertEqual(git(self.public, "rev-parse", "main"), self.start)
        def gone(repo, *words, check=True):
            if words[0] == "push": gone.pushed = True; return subprocess.CompletedProcess(words, 1, "", "")
            if words[0] == "fetch" and getattr(gone, "pushed", False): raise RuntimeError("git fetch: no route")
            return real(repo, *words, check=check)
        with patch.object(counts_home, "git", gone): good, words = self.carry()
        self.assertFalse(good); self.assertIn("not known whether", words); self.assertIn("git fetch: no route", words)

    def test_a_refused_push_is_not_through(self):
        hook = self.public / "hooks/pre-receive"; hook.parent.mkdir(exist_ok=True); hook.write_text("#!/bin/sh\necho the gate says no, fetch first >&2\nexit 1\n"); hook.chmod(0o755); self.addCleanup(hook.unlink)
        self.offer(self.data); good, words = self.carry(); self.assertFalse(good); self.assertIn("main did not take the commit: ", words); self.assertIn("the gate says no", words); self.assertEqual(git(self.public, "rev-parse", "main"), self.start)

    def test_folders(self):
        """A star finds each folder of a machine. What cannot be read whole is not read at all."""
        for day in ("a-answers", "b-answers"): (self.box / day / "2027-01-02").mkdir(parents=True); (self.box / day / "2027-01-02" / f"{day}.jsonl").write_text("{}"); (self.box / day / f"{day}.jsonl").write_text("{}")
        offered = lambda where: counts_home.offered(where, self.clone); every = f"{self.box}/*-answers"
        self.assertEqual(offered(every), {f"2027-01-02/{d}-answers.jsonl": b"{}" for d in "ab"}); (self.box / "c-answers").mkdir(); self.assertEqual(offered(f"{self.box}/c-answers"), {})
        for words, where in (("unusual characters", f"{self.box}; touch {self.box}/x"), ("its folder is not there", f"{self.box}/none"), ("its whole path", "a-answers"), ("outside the clone", f"{self.clone}/results/school-maths")):
            with self.subTest(words), self.assertRaisesRegex(RuntimeError, words): offered(where)
        self.assertFalse((self.box / "x").exists()); (self.box / "b-answers/2027-01-02/a-answers.jsonl").write_text("{1}")
        self.assertEqual(offered(every), {"2027-01-02/a-answers.jsonl": None, "2027-01-02/b-answers.jsonl": b"{}"})
        self.assertRegex(counts_home.carry(self.clone, every, [])[1], r"^sent 0; refused: 2027-01-02/a-answers.jsonl \(two folders of this machine .*; refused: 2027-01-02/b-answers.jsonl \(it has no end of line")
        find = self.box / "find"; find.write_text(f"#!/bin/sh\n[ \"$1\" != {self.box}/b-answers ] || {{ echo the disk went away >&2; exit 1; }}\nexec {shutil.which('find')} \"$@\"\n"); find.chmod(0o755)
        with patch.dict(os.environ, PATH=f"{self.box}{os.pathsep}{os.environ['PATH']}"), self.assertRaisesRegex(RuntimeError, "the disk went away"): offered(every)

    def test_a_lock_that_a_stopped_git_left(self):
        for name in ("index.lock", "HEAD.lock"):
            lock = self.clone / ".git" / name; lock.touch(); self.addCleanup(lambda lock=lock: lock.exists() and lock.unlink())
            with self.assertRaisesRegex(RuntimeError, name): counts_home.newest(self.clone)
            os.utime(lock, (time.time() - 3700,) * 2); self.assertEqual(counts_home.newest(self.clone), self.start); self.assertFalse(lock.exists())

    def test_the_command(self):
        """Each machine of the table has its turn and its line, also after one that does not answer. A dry run sends nothing."""
        self.offer(self.data, "from/" + self.name); (self.box / "empty").mkdir(); ssh = self.box / "ssh"; ssh.write_text('#!/bin/sh\nfor last; do :; done\ncase "$*" in *away*) echo "no route to away" >&2; exit 255;; esac\nexec sh -c "$last"\n'); ssh.chmod(0o755)
        table = self.box / "table"; table.write_text(f"# name\tfolder\nfar\taway:/x\nempty\t{self.box}/empty\nnear\tbox:{self.box}/from\n"); (self.box / "hold").write_text("# nothing\nzeus   # my box\n"); self.assertEqual(counts_home.lines(self.box / "hold"), ["zeus"])
        def run(*more): return subprocess.run([sys.executable, "-B", str(ROOT / "next/tools/counts_home.py"), "--repo", str(self.clone), "--machines", str(table), "--hold", str(self.box / "hold"), "--log", str(self.box / "log"), *more],
                                              capture_output=True, text=True, env={**os.environ, "PATH": f"{self.box}{os.pathsep}{os.environ['PATH']}"})
        self.assertEqual(run("--dry-run", "near").returncode, 0); self.assertIn(f"near: would send 1 {self.name}", (self.box / "log").read_text()); self.assertEqual(git(self.public, "rev-parse", "main"), self.start)
        self.assertEqual(run().returncode, 1); far, empty, near = (self.box / "log").read_text().splitlines()[1:]; self.assertIn("far: stopped: no route to away", far); self.assertIn("empty: no finished count is there", empty); self.assertIn("near: sent 1 as", near)
        self.assertEqual(self.lines(), self.now); self.assertEqual(run("empty").returncode, 0); before = (self.box / "log").read_text()
        for words, file, text in (("not in the table: nobody", table, table.read_text()), ("one line", table, f"a\t{self.box}/empty\na\t{self.box}/from\n"), ("one line", table, "no tab here\n"), ("it is empty", table, "# only this\n"), ('no "go', self.box / "hold", "go what.jsonl\n")):
            with self.subTest(words): old = file.read_text(); file.write_text(text); done = run(*["nobody"][:"nobody" in words]); self.assertEqual(done.returncode, 2); self.assertIn(words, done.stderr); file.write_text(old)
        (self.box / "latin").write_bytes(b"caf\xe9\n"); subprocess.run(["git", "clone", "-q", "--depth", "1", "--no-checkout", f"file://{self.public}", str(self.box / "shallow")], check=True)
        for words, *more in (("not the top of a clone", "--repo", str(self.clone / "next")), ("No such file", "--hold", str(self.box / "none")), ("cannot be read", "--hold", str(self.box / "latin")), ("lacks the history", "--repo", str(self.box / "shallow"))): done = run(*more); self.assertEqual(done.returncode, 2); self.assertIn(words, done.stderr)
        self.assertEqual((self.box / "log").read_text(), before)


if __name__ == "__main__": unittest.main()

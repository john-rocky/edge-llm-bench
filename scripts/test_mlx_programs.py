#!/usr/bin/env python3
"""The look and publish jobs of mlx-swift-programs.yml with a made-up archive. No network, no Mac."""
import contextlib
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mlx_programs as m


class Programs(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.book, entry, self.spec, self.repo, self.tag = m.listed()
        self.name = sorted(m.releases.settled(entry, self.book), key=m.engines.release_number)[-1]
        self.commits = self.book["packages"][m.RUNTIME, self.name]["commits"]
        self.folder = self.root / "made"
        self.folder.mkdir()
        self.archive = self.folder / m.releases.hosted_name(self.spec, self.name)
        self.texts = self.folder / m.sidecar(self.archive.name)
        self.there, self.done = None, []
        stack.enter_context(patch.object(m, "assets", lambda *a: self.there))
        stack.enter_context(patch.object(m, "run", self.run_))
        stack.enter_context(patch.dict(os.environ, GITHUB_SHA="a"*40, TAG="", GITHUB_OUTPUT=str(self.root / "out")))
        self.pack()

    def run_(self, *command, **kw):
        self.done.append([str(c) for c in command])
        if command[:3] == ("gh", "release", "create"): self.there = {}
        if command[:3] == ("gh", "release", "upload"):
            path = command[4]
            self.there = dict(self.there, **{path.name: dict(name=path.name, digest="sha256:" + hashlib.sha256(path.read_bytes()).hexdigest())})

    def pack(self, link=None, **edit):
        pins = [dict(identity=k, location="https://github.com/o/" + k, state=dict(revision=v)) for k, v in {**self.commits, "yams": "b"*40}.items()]
        files = {".said": self.name, ".code": m.releases.source_prefix(self.spec) + "{}", "replies": "x", "a.bundle/default.metallib": "x",
                 "Package.resolved": json.dumps(dict(pins=pins)), **edit}
        with tarfile.open(self.archive, "w:gz") as tar:
            for name, text in files.items():
                if text is None: continue
                item = tarfile.TarInfo(name)
                item.size = len(text.encode())
                tar.addfile(item, io.BytesIO(text.encode()))
            if link:
                item = tarfile.TarInfo("link")
                item.type, item.linkname = tarfile.SYMTYPE, link
                tar.addfile(item)
        self.texts.write_text("".join(f"==== {p['identity']} {p['state']['revision']} LICENSE\n\nMIT\n" for p in pins))

    def publish(self, error=None):
        with contextlib.redirect_stdout(io.StringIO()):
            if not error: return m.publish(self.name, self.folder)
            with self.assertRaisesRegex(SystemExit, error): m.publish(self.name, self.folder)

    def look(self):
        with contextlib.redirect_stdout(io.StringIO()): m.look()
        return json.loads((self.root / "out").read_text().splitlines()[-1].removeprefix("tags="))

    def test_look(self):
        both = self.look()
        self.assertEqual((m.NEWEST, self.name), (len(both), both[-1]))
        self.there = {self.archive.name: {}}
        self.assertEqual(both[:1], self.look())
        with patch.dict(os.environ, TAG=self.name): self.assertEqual([], self.look())
        for tag in ("9.9.9", "$(id)", "0.33"):
            with patch.dict(os.environ, TAG=tag), self.assertRaises(SystemExit): self.look()

    def test_publish(self):
        self.publish()
        self.assertEqual(["create", "upload", "upload"], [c[2] for c in self.done])
        self.assertIn("--latest=false", self.done[0])
        self.assertEqual([self.texts.name, self.archive.name], list(self.there))
        self.assertFalse(any("--clobber" in c for c in self.done))
        self.done.clear()
        self.publish("there already")
        self.assertFalse(self.done)

    def test_after_a_half_upload(self):
        self.publish()
        del self.there[self.archive.name]
        self.done.clear()
        self.publish()
        self.assertEqual([str(self.archive)], [c[4] for c in self.done])
        del self.there[self.archive.name]
        self.there[self.texts.name]["digest"] = "sha256:other"
        self.publish("other bytes")

    def test_an_upload_that_broke_off_is_sent_again(self):
        self.publish(); self.done.clear()
        self.there[self.archive.name]["state"] = "starter"
        self.assertIn(self.name, self.look())
        self.publish()
        self.assertEqual([("delete-asset", self.archive.name), ("upload", str(self.archive))], [(c[2], c[4]) for c in self.done])

    def test_what_is_refused(self):
        other = m.releases.source_prefix(self.spec).replace(" ", "0 ", 1) + "{}"
        pins = json.dumps(dict(pins=[dict(identity=k, location="", state=dict(revision="c"*40)) for k in self.commits]))
        for why, edit in (("holds 0.0.1", {".said": "0.0.1"}), ("other sources", {".code": other}), ("no shaders", {"a.bundle/default.metallib": None}),
                          ("no program", {"replies": None}), ("other commits", {"Package.resolved": pins}), ("Unexpected paths", {"../x": "x"})):
            with self.subTest(why):
                self.pack(**edit)
                self.publish(why)
        self.pack(link="/etc")
        self.publish("Unexpected paths")
        self.pack()
        self.texts.write_text(self.texts.read_text().replace("yams", "other"))
        self.publish("No licence of yams")
        self.pack()
        (self.folder / "more").touch()
        self.publish("other files")
        self.assertFalse(self.done)

    def test_the_jobs(self):
        """Only the publishing job can write, it starts nothing it received, and both switches hold it."""
        text = (m.TOP / ".github/workflows/mlx-swift-programs.yml").read_text()
        build, publish = text.split("\n  build:\n")[1].split("\n  publish:\n")
        self.assertEqual(1, text.count("contents: write"))
        self.assertEqual(["{}", "{contents: read}", "{contents: read}", "{contents: write, actions: read}"], re.findall(r"^ *permissions: (.*)$", text, re.M))
        self.assertIn("contents: write", publish)
        self.assertIn("vars.BUILD_RUNNERS == 'yes'", text.split("\n  build:\n")[0].split("\njobs:\n")[1])
        self.assertNotIn("token", build)
        for switch in ("BUILD_RUNNERS", "PUBLISH_RUNNERS"): self.assertIn(f"vars.{switch} == 'yes'", publish)
        self.assertIn("refs/heads/main", publish)


if __name__ == "__main__":
    unittest.main()

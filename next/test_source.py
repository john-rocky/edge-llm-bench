"""Swift release discovery, a local build and weekly measurements with saved publication times."""
import contextlib
from datetime import datetime
from email.utils import formatdate
from hashlib import sha1, sha256
import io
import json
import os
from pathlib import Path
import runpy
import shlex
import shutil
import sys
import subprocess
import tarfile
import threading
import tempfile
import time
import unittest
from unittest.mock import patch

import engines
import fetch
import places
import read_lists
import releases as r
import run
import week
REQUEST = r.request      # most tests have a stand-in there

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from next.tests.clock_inputs import setUpModule

SWIFT, LM, MAC = "mlx-swift", "mlx-swift-lm", "mac-arm64"
CHAT, NATIVE = "short-chat", "native-benchmark-1024x256"
MAKE = '''import json, sys
from pathlib import Path
here = Path(__file__).parent
if sys.argv[1] == "--check":
    sys.exit((here / "lacking").read_text() if (here / "lacking").exists() else 0)
print("a line of the compiler")
if (here / "broken").exists(): sys.exit((here / "broken").read_text() or "error: no such function")
if (here / "later").exists():
    print("error: " + (here / "later").read_text())
    sys.exit(75)
out, target, pair = Path(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3])
pins = out / "Package.resolved"
if not pins.exists():
    commits = dict(pair["commits"], other="a"*40)
    pins.write_text(json.dumps({"pins": [{"identity": k, "state": {"revision": v}} for k,v in commits.items()]}))
program = out / "replies"
program.write_text("#!/bin/sh\\necho mlx-swift " + pair["packages"]["mlx-swift"] + "\\n")
program.chmod(0o755)
(out / "library").touch()
'''


def data(name):
    return [s.split("\t") for s in (HERE / "testdata" / name).read_text().splitlines()]


def manifest(rule):
    return f'.package(url: "https://github.com/ml-explore/mlx-swift.git", {rule})'


def commit(name, tag):
    if (name,tag) == (LM,"3.33.0"): return "ca661dc6885f8603e911746838b60d312439a368"
    return sha1((name + tag).encode()).hexdigest()


class Source(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.book = read_lists.read(HERE / "lists")
        self.file_list = self.root / "packages.jsonl"
        self.read = read_lists.read
        self.book["packages"] = {}
        self.stack.enter_context(patch.object(read_lists, "read", lambda *a, **k: self.book))
        self.stack.enter_context(patch.object(r, "macos_target", return_value="27.0"))
        self.entry = self.book["runtimes"][SWIFT]
        self.spec = self.entry["programs"][MAC]
        self.code = self.root / "programs/mlx_swift"
        self.code.mkdir(parents=True)
        (self.code / "make.py").write_text(MAKE)
        self.table = data("swift-sets.tsv")
        self.pages = {SWIFT: {v:t for v,t,*_ in self.table}, LM: {v:t for v,t,_ in data("swift-lm.tsv")}}
        self.rules = {v:s for v,_,s in data("swift-lm.tsv")}
        self.calls, self.extra = [], []
        self.now = "2026-12-31T12:00:00Z"
        self.stack.enter_context(patch.dict(os.environ, BENCH_CACHE=str(self.root / "cache"), BENCH_MINE=str(self.root), BENCH_SWIFT_RESOLVE="1"))
        for module, name, value in (
                (r, "request", self.request), (r, "time", lambda: self.clock().timestamp()),
                (r, "platform_here", lambda: MAC), (r.platform, "mac_ver", lambda: ("27.0.1", (), "")),
                (engines, "HERE", self.root)):
            self.stack.enter_context(patch.object(module, name, value))

    def clock(self):
        return datetime.fromisoformat(self.now.replace("Z", "+00:00"))

    def request(self, url, *, text=False, fresh=False):
        if "/mlx-swift-programs" in url: return None       # nobody built one for other Macs
        self.calls.append(url)
        if "pypi.org" in url:
            name = url.split("/")[-2]
            versions = {"mlx": {"0.32.4": "10-14", "0.32.5": "11-25", "0.33.0": "12-18"}, "mlx-lm": {"0.32.2": "10-16"}}[name]
            return dict(releases={v:[dict(filename="a.whl", url="", upload_time_iso_8601="2026-"+t+"T12:00:00Z")]
                                  for v,t in versions.items() if "2026-"+t <= self.now})
        name, rest = url.split("ml-explore/")[1].split("/", 1)
        if text:
            self.assertTrue(rest.endswith("/Package.swift"))
            rule = self.rules[next(tag for tag in self.rules if commit(name, tag) == rest.split('/')[0])]
            if rule is None: raise ValueError("Check the network")
            return rule
        if rest.startswith("commits/"):
            tag = rest.split("/")[1]
            return dict(sha=commit(name, tag))
        self.assertIn("releases?", rest)
        items = [dict(tag_name=v, published_at=t) for v,t in self.pages[name].items() if t <= self.now] + self.extra
        return items[100:] if "&page=2" in rest else items[:100]

    def known(self):
        return {x.name:x for x in r.known(self.entry, None, MAC)}

    def fetch(self, tag="0.33.1", again=False):
        r.NOT_BUILT.clear()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            try: return r.fetch(self.entry, tag, MAC, again)
            finally: self.said = err.getvalue()


class Releases(Source):
    def settle(self):
        with patch.object(sys, "argv", ["releases.py", "packages", SWIFT, "--into", str(self.file_list)]):
            self.assertEqual(0, r.main())
        return {x["release"]:x for x in map(json.loads, self.file_list.read_text().splitlines())}

    def test_list(self):
        self.now = "2026-10-30T00:00:00Z"
        lines = self.settle()
        self.assertEqual("waiting", lines["0.33.0"]["state"])
        self.assertEqual("passed", lines["0.32.2"]["state"])
        self.now = "2026-12-31T12:00:00Z"
        lines = self.settle()
        self.assertEqual(14, len(lines))
        for tag, _, other, _ in self.table:
            self.assertEqual(other, lines[tag].get("packages", {}).get(LM, "-"))
        old = self.file_list.read_bytes()
        self.pages[LM]["3.32.2"] = "2026-10-01T00:00:00Z"
        self.rules["3.32.2"] = manifest('exact: "0.32.2"')
        del self.pages[LM]["3.33.0"]
        self.calls.clear()
        self.assertEqual(lines, self.settle())
        self.assertEqual(old, self.file_list.read_bytes())
        self.assertFalse(any("/mlx-swift/commits/" in u for u in self.calls))

    def test_partial_list(self):
        self.rules["3.33.0"] = "#if false\n" + self.rules["3.33.0"] + "\n#endif"
        with patch.object(sys, "argv", ["releases.py", "packages", SWIFT, "--into", str(self.file_list)]), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(1, r.main())
        self.assertIn("Package.swift", err.getvalue())
        lines = {x["release"]:x for x in map(json.loads, self.file_list.read_text().splitlines())}
        self.assertNotIn("0.33.1", lines)
        self.assertIn("0.32.3", lines)
        self.rules["3.33.0"] = manifest('from: "0.33.0"')
        self.assertEqual("settled", self.settle()["0.33.1"]["state"])

    def test_slow_line(self):
        """The companions are asked about side by side: one waits for the next to be asked too."""
        together, usual, first = threading.Barrier(5), self.request, list(range(5))
        def slow(url, **kw):
            if f"/{LM}/commits/" in url and first:
                first.pop()
                together.wait(20)
            return usual(url, **kw)
        plain = self.known()
        self.calls.clear()
        with patch.object(r, "request", slow): self.assertEqual(plain, self.known())
        self.assertFalse(together.broken)

    def test_manifest_at_commit(self):
        pair = self.known()["0.33.1"].pair
        self.assertEqual(1, sum(u.endswith("/mlx-swift-lm/commits/3.33.0") for u in self.calls))
        self.assertIn("https://raw.githubusercontent.com/ml-explore/mlx-swift-lm/" +
                      pair["commits"][LM] + "/Package.swift", self.calls)
        self.rules["3.33.0"] += ", " + manifest('exact: "0.33.1"')
        self.assertEqual("unknown", self.known()["0.33.1"].state)

    def test_github_clock(self):
        end = r.end_of("2026-12-07").timestamp()
        def answer(url, **kw):
            data = self.request(url, **kw)
            if "/mlx-swift-lm/releases?" in url:
                data = r.Releases(data)
                data.date = formatdate(end - 1, usegmt=True)
            return data
        with patch.object(r, "request", answer), contextlib.redirect_stderr(io.StringIO()) as err:
            lines = self.settle()
        self.assertNotIn("0.33.1", lines)
        self.assertIn("0.33.0", lines)
        self.assertIn("clock", err.getvalue())
        self.assertIn("0.33.1", self.settle())

    def test_future_line(self):
        pair = self.known()["0.33.0"].pair
        self.file_list.write_text(json.dumps(pair) + "\n")
        self.book["packages"][SWIFT,"0.33.0"] = pair
        self.now = "2026-10-30T12:00:00Z"
        waiting = r.available(self.entry, MAC, self.book, dry=False)[0]
        self.assertEqual("waiting", waiting.state)
        self.assertFalse(waiting.there)
        self.assertEqual(pair, json.loads(self.file_list.read_text().splitlines()[0]))

    def test_table(self):
        found = self.known()
        self.assertEqual(len(found), 14)
        for tag, published, other, when in self.table:
            with self.subTest(tag):
                release = found[tag]
                self.assertEqual(release.there, other != "-")
                if other == "-":
                    self.assertEqual("passed", release.state)
                    continue
                pair = release.pair
                self.assertEqual({SWIFT:tag, LM:other}, pair["packages"])
                self.assertEqual({SWIFT:published, LM:self.pages[LM][other]}, pair["published_at"])
                self.assertEqual({k:commit(k,v) for k,v in pair["packages"].items()}, pair["commits"])
                self.assertEqual(when, pair["settled_at"][:16].replace("T", " "))
                self.assertIn(self.rules[other].split('"')[-2], pair["range"])

    def test_publication(self):
        self.extra = [dict(tag_name="9.9.9", published_at="2026-01-01T00:00:00Z", draft=True),
                      dict(tag_name="9.9.8", published_at="2026-01-01T00:00:00Z", prerelease=True),
                      dict(tag_name="9.9.7", created_at="2026-01-01T00:00:00Z")] * 34
        self.assertEqual("0.33.1", next(iter(self.known())))
        self.assertTrue(any("&page=2" in url for url in self.calls))
        self.extra.append(dict(tag_name="3.33.4", published_at="2026-12-09T12:00:00Z"))
        self.rules["3.33.4"] = self.rules["3.33.0"]
        self.assertEqual("3.33.4", self.known()["0.33.1"].pair["packages"][LM])
        self.extra.pop()
        self.pages[LM].update({"3.33.1":"2026-12-10T00:00:00Z", "3.33.2":"2026-12-10T00:00:01Z"})
        self.rules.update(dict.fromkeys(["3.33.1","3.33.2"], self.rules["3.33.0"]))
        self.assertEqual("3.33.1", self.known()["0.33.1"].pair["packages"][LM])

    def test_first_second(self):
        self.now = "2026-11-17T22:43:11Z"
        self.assertFalse(self.known()["0.33.0"].there)
        with self.assertRaisesRegex(ValueError, "waits"): r.needed(self.entry, "0.33.0", MAC)
        self.assertEqual("0.32.3", r.check({SWIFT:self.entry}, MAC)[SWIFT][0])
        self.pages[LM]["3.33.2"] = "2026-11-17T22:43:13Z"
        self.rules["3.33.2"] = self.rules["3.33.0"]
        self.now = "2026-11-17T22:43:14Z"
        pair = self.known()["0.33.0"].pair
        self.assertEqual("2026-11-17T22:43:12Z", pair["settled_at"])
        self.assertEqual("3.33.0", pair["packages"][LM])

    def test_two_waiting(self):
        self.pages[LM]["3.32.3"] = "2026-10-04T00:00:17Z"
        self.rules["3.32.3"] = manifest('from: "0.32.2"')
        for tag in ("0.32.2","0.32.3"):
            self.assertEqual(self.pages[LM]["3.32.3"], self.known()[tag].pair["settled_at"])

    def test_too_late_even_on_first_visit(self):
        self.pages[LM]["3.32.2"] = "2026-10-03T00:00:01Z"
        self.rules["3.32.2"] = manifest('exact: "0.32.2"')
        self.assertEqual("passed", self.known()["0.32.2"].state)
        with self.assertRaisesRegex(ValueError, "passed"): self.fetch("0.32.2")

    def test_ranges(self):
        old = self.rules["3.33.0"]
        for rule, fits in (('"0.33.0"..<"0.33.2"', True), ('"0.32.0"..."0.33.1"', True),
                           ('.exact("0.33.1")', True), ('exact: "0.33.0"', False), ('from: "0.33.2"', False),
                           ('.upToNextMajor(from: "0.32.1")', True), ('.upToNextMinor(from: "0.32.1")', False)):
            self.rules["3.33.0"] = "/*" + old + "*/\n" + manifest(rule)
            with self.subTest(rule): self.assertEqual(fits, self.known()["0.33.1"].there)
        self.rules["3.33.0"] = "// " + old + '\nPackage(name: "mlx-swift-lm")\n.package(url: "https://example.org/other", from: "0.1.0")'
        self.assertEqual("waiting", self.known()["0.33.1"].state)

    def test_retry_manifest(self):
        for bad in (None, manifest('.upToNextMinor("0.33.0")'), manifest('revision: "unknown"'), manifest('requirement(from: "0.33.0")')):
            self.rules["3.33.0"] = bad
            found = self.known()
            self.assertEqual("unknown", found["0.33.0"].state)
            self.assertFalse(found["0.33.1"].there)
            self.assertTrue(found["0.32.3"].there)
            self.rules["3.33.0"] = manifest('from: "0.33.0"')
            self.assertTrue(self.known()["0.33.1"].there)


class Transfer(Source):
    def setUp(self):
        super().setUp()
        self.tag = "0.33.1"
        self.archive = self.root / "swift.tar.gz"
        self.args = ("pack", SWIFT, self.tag, "--into", self.archive)
        with patch.object(r, "tools", return_value="Xcode A SDK 1"):
            self.folder = self.fetch(self.tag)
        self.stack.enter_context(patch.object(r, "request", side_effect=AssertionError("unexpected network")))
        self.tools = self.stack.enter_context(patch.object(r, "tools", return_value="Xcode A SDK 1"))

    def cli(self, *args, error=False, digest_only=False):
        with patch.object(sys, "argv", ["releases.py", *map(str, args)]), contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(int(error or digest_only), r.main(), err.getvalue())
        if error: self.assertEqual(1, len(err.getvalue().splitlines()))
        return err.getvalue() if error else out.getvalue().strip()

    def test_pack(self):
        digest = self.cli(*self.args)
        self.assertEqual(sha256(self.archive.read_bytes()).hexdigest(), digest)
        with tarfile.open(self.archive) as packed:
            self.assertCountEqual([".code", ".said", ".files", "Package.resolved", "replies", "library"], packed.getnames())
        self.cli(*self.args, error=True)
        self.assertEqual(digest, sha256(self.archive.read_bytes()).hexdigest())

    def test_pack_only_a_finished_build(self):
        self.cli("pack", "mlx", self.tag, "--into", self.archive, error=True)
        self.cli("pack", SWIFT, "0.33.0", "--into", self.archive, error=True)
        for note in (".ready", ".code", ".files", ".said", "Package.resolved", "library"):
            with self.subTest(note):
                path = self.folder / note
                original = path.read_bytes()
                path.write_bytes(b"changed")
                self.cli(*self.args, error=True)
                self.assertFalse(self.archive.exists())
                path.write_bytes(original)

    def send(self):
        digest = self.cli(*self.args)
        self.stack.enter_context(patch.dict(os.environ, BENCH_CACHE=str(self.root / "other")))
        self.tools.side_effect = ValueError("Install Xcode.")
        self.stack.enter_context(patch.object(r, "macos_target", side_effect=AssertionError("no xcrun")))
        self.here = r.slot(self.entry, self.tag, MAC) / "program"
        return digest

    def take(self, digest=None, error=False):
        digest = digest or sha256(self.archive.read_bytes()).hexdigest()
        return self.cli("take", self.archive, "--sha256", digest, error=error)

    def test_transfer(self):
        digest = self.send()
        with patch.object(r, "checked_version", wraps=r.checked_version) as check:
            self.take(digest)
            check.assert_called_once()
        self.assertTrue(r.marked(self.here, ".ready"))
        for path in self.folder.iterdir():
            if path.name != ".ready": self.assertEqual(path.read_bytes(), (self.here / path.name).read_bytes())
        self.assertTrue(r.is_here(self.entry, self.tag, MAC))
        self.assertEqual({}, r.needed(self.entry, self.tag, MAC))
        self.assertEqual(self.here, r.fetch(self.entry, self.tag, MAC))
        inode = self.here.stat().st_ino
        self.assertIn("already", self.take())
        self.assertEqual(inode, self.here.stat().st_ino)
        tries = self.here.parent / "tries"
        tries.write_bytes(b"mine")
        self.assertIn("not a retry count", self.take(error=True))
        self.assertEqual(b"mine", tries.read_bytes())

    def test_with_tools(self):
        self.send()
        self.take()
        self.tools.side_effect = None
        self.tools.return_value = "Xcode B SDK 1"
        with patch.object(r, "macos_target", return_value="27.0"):
            self.assertFalse(r.holds(self.entry, self.spec, self.here, self.tag))
            self.assertIn("tools", self.take(error=True))
            self.tools.return_value = "Xcode A SDK 1"
            self.assertTrue(r.holds(self.entry, self.spec, self.here, self.tag))

    def test_digest_before_unpacking(self):
        digest = self.send()
        with patch.object(r, "unpack", side_effect=AssertionError("unpacked")):
            self.assertEqual(digest, self.cli("take", self.archive, digest_only=True))
            self.assertIn("SHA-256", self.take("0"*64, error=True))
        self.assertFalse(self.here.parent.exists())

    def test_other_sources(self):
        self.send()
        (self.code / "main.swift").write_text("different")
        self.assertIn("sources", self.take(error=True))
        self.assertFalse(self.here.exists())

    def test_target_and_version(self):
        self.send()
        with patch.object(r.platform, "mac_ver", return_value=("26.0", (), "")):
            self.assertIn("macOS 27.0", self.take(error=True))
        with patch.dict(self.spec["built_from"], macos="26.0"):
            self.assertIn("target", self.take(error=True))
        with patch.object(r, "word", return_value="0.33.0"):
            self.assertIn("expected 0.33.1", self.take(error=True))
        self.assertFalse(self.here.exists())

    def change(self, name, data=b"", link=None):
        before = self.archive.read_bytes()
        with tarfile.open(fileobj=io.BytesIO(before)) as old, tarfile.open(self.archive, "w:gz") as new:
            for item in old:
                if item.name != name: new.addfile(item, old.extractfile(item))
            item = tarfile.TarInfo(name)
            item.size = len(data)
            if link: item.type, item.linkname = tarfile.SYMTYPE, link
            new.addfile(item, io.BytesIO(data))

    def test_other_release(self):
        self.send()
        pins = json.loads((self.folder / "Package.resolved").read_bytes())
        pin = next(p for p in pins["pins"] if p["identity"] == SWIFT)
        pin["state"] = dict(version="0.33.0", revision=commit(SWIFT, "0.33.0"))
        self.change("Package.resolved", json.dumps(pins).encode())
        self.assertIn("Package.resolved", self.take(error=True))
        self.assertFalse(self.here.exists())

    def test_changed_file(self):
        self.send()
        self.change("library", b"changed")
        self.assertIn(".files", self.take(error=True))
        self.assertFalse(self.here.exists())

    def test_paths_and_links(self):
        self.send()
        original = self.archive.read_bytes()
        for path, link in (("../outside", None), ("link", "../archive")):
            with self.subTest(path):
                self.archive.write_bytes(original)
                self.change(path, link=link)
                self.assertIn("Unsafe archive", self.take(error=True))
                self.assertFalse(self.here.exists())

    def test_interrupted_take(self):
        self.send()
        with patch.object(r, "checked_version", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.take()
        self.assertFalse(self.here.exists())
        self.take()
        self.assertTrue(r.marked(self.here, ".ready"))

    def test_take_after_rename(self):
        digest = self.send()
        home = self.here.parent
        home.mkdir(parents=True)
        (home / "tries").write_bytes(b"...")
        (home / "told").touch()
        r.NOT_BUILT[home] = r.BadRelease("Could not build")
        rename = Path.rename
        def stop(path, target):
            moved = rename(path, target)
            if target == self.here: raise KeyboardInterrupt
            return moved
        with patch.object(Path, "rename", stop), self.assertRaises(KeyboardInterrupt):
            self.take(digest)
        self.assertTrue(r.marked(self.here, ".ready"))
        self.assertEqual(b"...", (home / "tries").read_bytes())
        self.assertIn("already here", self.take(digest))
        self.assertEqual(b"", (home / "tries").read_bytes())
        self.assertFalse((home / "told").exists())
        self.assertNotIn(home, r.NOT_BUILT)
        self.assertEqual(self.here, r.fetch(self.entry, self.tag, MAC))

    def test_occupied(self):
        self.send()
        self.here.mkdir(parents=True)
        (self.here / "mine").write_text("mine")
        (self.here / ".ready").write_text("other")
        self.assertIn("left in place", self.take(error=True))
        self.assertEqual("mine", (self.here / "mine").read_text())
        (self.here / ".ready").unlink()
        (self.here / ".installing").write_text(str(self.here.stat().st_ino))
        self.take()
        old, = self.here.parent.glob("old-*/program/mine")
        self.assertEqual("mine", old.read_text())

    def offer(self, **edit):
        """This Mac has no Xcode, and the release of this repository holds the program that another one built."""
        digest, self.asked = self.send(), []
        asset = dict(dict(name=r.hosted_name(self.spec, self.tag), browser_download_url="https://github.com/swift.tar.gz",
                          digest="sha256:" + digest, state="uploaded"), **edit)
        def request(url, target=None, **kw):
            self.asked.append(url)
            if target is None: return dict(assets=[dict(asset)])
            target.write_bytes(self.archive.read_bytes())
            return sha256(self.archive.read_bytes()).hexdigest()
        self.stack.enter_context(patch.object(r, "request", request))

    def choice(self):
        return next(x for x in r.available(self.entry, MAC, self.book, names=[self.tag]) if x.name == self.tag)

    def test_hosted(self):
        self.offer()
        one = self.choice()
        self.assertEqual((True, None, "settled"), (one.there, one.why, one.state))
        with contextlib.redirect_stdout(io.StringIO()) as out: self.assertEqual(self.here, self.fetch(self.tag))
        self.assertEqual("", out.getvalue())
        self.assertIn("built on a Mac of GitHub", self.said)
        self.assertTrue(r.is_here(self.entry, self.tag, MAC))
        self.assertEqual((self.folder / ".code").read_text(), (self.here / ".code").read_text())
        count = len(self.asked)
        self.assertEqual(self.here, self.fetch(self.tag))
        self.assertEqual(count, len(self.asked))

    def test_hosted_bytes(self):
        """GitHub's SHA-256, the download and the archive have to agree before anything is unpacked."""
        self.offer()
        offered = r.request
        for digest in ("sha256:" + "0"*64, "", None):
            def request(url, target=None, **kw):
                answer = offered(url, target, **kw)
                if target is None: answer["assets"][0]["digest"] = digest
                return answer
            with self.subTest(digest), patch.object(r, "request", request), \
                    patch.object(r, "unpack", side_effect=AssertionError("unpacked")), self.assertRaisesRegex(ValueError, "SHA-256"):
                self.fetch(self.tag)
            self.assertFalse(self.here.exists())

    def test_hosted_for_others(self):
        """Another release, other sources or a half-sent file is no program for this copy."""
        self.offer(name=r.hosted_name(self.spec, "0.33.0"))
        with self.assertRaisesRegex(ValueError, "pack mlx-swift 0.33.1"): self.fetch(self.tag)
        self.assertEqual("unbuilt", self.choice().state)
        self.assertEqual(0, sum("swift.tar.gz" in url for url in self.asked))

    def test_hosted_sources(self):
        self.offer()
        (self.code / "main.swift").write_text("different")
        with self.assertRaisesRegex(ValueError, "pack mlx-swift 0.33.1"): self.fetch(self.tag)
        self.assertFalse(self.here.exists())

    def test_hosted_name_lies(self):
        self.offer(name=r.hosted_name(self.spec, "0.33.0"))
        with patch.object(r, "hosted_name", return_value=r.hosted_name(self.spec, "0.33.0")), \
                self.assertRaisesRegex(ValueError, "holds 0.33.1, not 0.33.0"):
            self.fetch("0.33.0")
        self.assertFalse(r.slot(self.entry, "0.33.0", MAC).joinpath("program").exists())

    def test_hosted_not_reached(self):
        self.offer()
        with patch.object(r, "request", side_effect=ValueError("Cannot read GitHub")):
            self.assertEqual("unbuilt", self.choice().state)
            self.assertIn("Cannot read GitHub", self.choice().why)


class Built(Source):
    def test_entry(self):
        self.assertEqual([], engines.faults_of(self.entry, "here"))
        for change in (dict(archive="also.zip"), dict(python="also"), dict(program="/bin/other"), dict(program="../other"),
                       *(dict(built_from=dict(self.spec["built_from"], **edit)) for edit in
                         (dict(folder="../programs/mlx_swift"), dict(folder="nothing"), dict(macos=27.0), dict(packages={}),
                          dict(packages={LM:"github:org/lm", SWIFT:"github:org/swift"}), dict(extra=1)))):
            with self.subTest(change):
                entry = dict(self.entry, programs={MAC:dict(self.spec, **change)})
                self.assertTrue(engines.faults_of(entry, "here"))
        for value in (None, {}, {"packages": []}, {"packages": {}}):
            with self.assertRaises(ValueError): engines.packages(dict(built_from=value))

    def test_first_mac(self):
        with patch.dict(os.environ, BENCH_SWIFT_RESOLVE=""):
            with self.assertRaisesRegex(ValueError, "Package.resolved"): self.fetch()
        self.assertFalse(any(f.read_bytes() for f in self.root.rglob("tries")))
        self.assertFalse(list(self.root.rglob("build.log")))

    def test_build_and_keep(self):
        self.assertEqual({SWIFT,LM}, {p.name for p in r.needed(self.entry, "0.33.1", MAC)})
        folder = self.fetch()
        self.assertIn("a line of the compiler", (folder.parent / "build.log").read_text())
        self.assertEqual({SWIFT:"0.33.1", LM:"3.33.0"}, r.installed(self.spec, folder))
        self.assertEqual({}, r.needed(self.entry, "0.33.1", MAC))
        self.assertEqual((folder, ""), (self.fetch(), self.said))
        before = r.mark(folder / "replies", folder)
        (self.code / "main.swift").write_text("two")
        self.assertTrue(r.needed(self.entry, "0.33.1", MAC))
        self.fetch()
        self.assertNotEqual(before, r.mark(folder / "replies", folder))
        for file in ("library", ".code", ".ready", "Package.resolved"):
            with self.subTest(file):
                (folder / file).write_bytes(b"bad")
                self.assertTrue(r.needed(self.entry, "0.33.1", MAC))
                if file == ".ready":
                    with self.assertRaisesRegex(ValueError, "left in place"): self.fetch()
                    self.assertEqual(b"bad", (folder / file).read_bytes())
                    folder.rename(self.root / "unmarked")
                self.fetch()
                self.assertIn("Building", self.said)

    def test_no_incomplete_installation(self):
        for last in ('pins.write_text("{}")', 'pins.write_text(\'{"pins":[null]}\')', 'pins.unlink()', 'program.unlink()',
                     'pins.write_text(pins.read_text().replace(pair["commits"]["mlx-swift"], "b"*40))'):
            (self.code / "make.py").write_text(MAKE + last)
            with self.subTest(last):
                with self.assertRaisesRegex(r.BadRelease, "Package.resolved|replies"):
                    self.fetch(again=True)
                home = r.slot(self.entry, "0.33.1", MAC)
                self.assertFalse((home / "program/.ready").exists())
                self.assertFalse((home / "Package.resolved").exists())

    def test_start_interrupted(self):
        for ends, tries in (("kill -9 $$", b""), ("exit 1", b".")):
            script = "#!/bin/sh\n" + ends + "\n"
            (self.code / "make.py").write_text(MAKE + f"program.write_text({script!r})")
            with self.assertRaises(ValueError) as caught: self.fetch()
            self.assertEqual(r.BadRelease if tries else ValueError, type(caught.exception))
            self.assertEqual(tries, (r.slot(self.entry, "0.33.1", MAC) / "tries").read_bytes())

    def test_bad_program(self):
        for last in ('program.write_text("#!/bin/sh\\necho mlx-swift 0.1.0\\n")', 'program.chmod(0o644)'):
            (self.code / "make.py").write_text(MAKE + last)
            folder = r.slot(self.entry, "0.33.1", MAC) / "program"
            with self.assertRaises(r.BadRelease): self.fetch()
            self.assertFalse((folder / ".ready").exists())
        (self.code / "make.py").write_text(MAKE + 'program.write_text("invalid executable")')
        with self.assertRaisesRegex(r.BadRelease, "Cannot start"): self.fetch()
        self.assertEqual(b"...", (folder.parent / "tries").read_bytes())

    def test_rebuild_from_saved_commits(self):
        folder = self.fetch()
        saved = self.file_list.read_bytes()
        del self.pages[LM]["3.33.0"]
        # Only the list travels to the second Mac.
        second = self.root / "second"
        second.mkdir()
        (second / "packages.jsonl").write_bytes(saved)
        (second / "runtimes.jsonl").write_text("\n".join(json.dumps(self.book["runtimes"][k]) for k in ("mlx",SWIFT)))
        book = self.read(second)
        self.assertEqual([], book.faults)
        line = book["packages"][SWIFT,"0.33.1"]
        self.assertEqual((folder / "Package.resolved").read_bytes(), line["Package.resolved"].encode())
        self.now = "2027-01-03T00:00:00Z"
        with patch.dict(os.environ, BENCH_MINE=str(second), BENCH_CACHE=str(second / "cache"), BENCH_SWIFT_RESOLVE=""), \
                patch.object(read_lists, "read", return_value=book):
            with patch.object(r, "request", side_effect=AssertionError("asked for a tag again")):
                self.assertTrue(r.needed(self.entry,"0.33.1",MAC))
                new = self.fetch()
            self.assertEqual((folder / "Package.resolved").read_bytes(), (new / "Package.resolved").read_bytes())
            self.assertEqual(r.installed(self.spec, folder), r.installed(self.spec, new))
            self.assertEqual(saved, (second / "packages.jsonl").read_bytes())
        for edit in (dict(range="another rule"), dict(commits={SWIFT:"a"*40, LM:"b"*40}),
                     {"Package.resolved":line["Package.resolved"]+" "}):
            messages = []
            winner = read_lists.append_packages(self.file_list, [dict(line, **edit)], book["runtimes"], messages.append)
            self.assertEqual(line, winner[SWIFT,"0.33.1"])
            if "commits" in edit: self.assertIn("differ", str(messages))
        self.assertEqual(saved, self.file_list.read_bytes())

    def test_origin_hash(self):
        folder = self.fetch()
        original = self.file_list.read_bytes()
        pin = folder / "Package.resolved"
        data = json.loads(pin.read_bytes())
        data["originHash"] = "changed"
        data["pins"].reverse()
        pin.write_text(json.dumps(data, indent=2))
        self.assertTrue(r.holds(self.entry, self.spec, folder, "0.33.1"))
        (self.code / "make.py").write_text(MAKE + 'pins.write_text(json.dumps(dict(json.loads(pins.read_text()),originHash="another")))')
        self.assertEqual(folder, self.fetch())
        self.assertEqual(original, self.file_list.read_bytes())
        for field in ("version", "location"):
            changed = json.loads(pin.read_bytes())
            part = changed["pins"][-1]
            (part["state"] if field=="version" else part)[field] = "changed"
            pin.write_text(json.dumps(changed))
            self.assertFalse(r.holds(self.entry, self.spec, folder, "0.33.1"))
            self.fetch()

    def test_private_build(self):
        home = r.slot(self.entry, "0.33.1", MAC)
        reserve = r.reserve
        def full(path):
            self.assertNotEqual(path, home / "program")
            path.mkdir()
            (path / ".installing").touch()
            raise OSError("No space left on device")
        with patch.object(r, "reserve", full), self.assertRaises(OSError): self.fetch()
        self.assertFalse((home / "program").exists())
        self.assertEqual(b"", (home / "tries").read_bytes())
        with patch.object(r, "reserve", wraps=reserve) as called: folder = self.fetch()
        self.assertNotEqual(called.call_args.args[0], folder)
        self.assertTrue(r.holds(self.entry, self.spec, folder, "0.33.1"))

    def test_compiler_and_permissions(self):
        with patch.object(r, "tools", return_value="Xcode A SDK 1"): folder = self.fetch()
        for version in ("Xcode B SDK 1", "Xcode B SDK 2"):
            with patch.object(r, "tools", return_value=version):
                self.fetch()
                self.assertIn(version, (folder / ".code").read_text())
                (folder / "replies").chmod(0o644)
                self.fetch()
                self.assertTrue(os.access(folder / "replies", os.X_OK))

    @unittest.skipUnless(hasattr(os, "killpg"), "needs process groups")
    def test_timeout(self):
        (self.code / "make.py").write_text(MAKE + "\nimport time\ntime.sleep(60)")
        with patch.object(r, "BUILD_TIME", 3), patch.object(os, "killpg", wraps=os.killpg) as stop:
            with self.assertRaisesRegex(r.BadRelease, "45 minutes"): self.fetch()
        stop.assert_called_once()
        home = r.slot(self.entry, "0.33.1", MAC)
        self.assertFalse((home / "program").exists())
        self.assertEqual(b".", (home / "tries").read_bytes())
        (self.code / "make.py").write_text(MAKE)
        self.assertTrue(self.fetch().is_dir())

    def test_keep_every_pin(self):
        folder = self.fetch()
        pin = folder / "Package.resolved"
        saved = pin.read_bytes()
        listed = self.file_list.read_bytes()
        del self.pages[LM]["3.33.0"]
        self.now = "2027-01-05T00:00:00Z"
        (self.code / "main.swift").write_text("changed")
        self.fetch()
        self.assertEqual(saved, (folder / pin.name).read_bytes())
        (self.code / "make.py").write_text(MAKE + 'pins.write_text(pins.read_text().replace("a"*40,"c"*40))')
        with self.assertRaisesRegex(r.BadRelease, "Package.resolved"): self.fetch()
        self.assertEqual(listed, self.file_list.read_bytes())

    def test_target(self):
        with patch.object(r, "macos_target", return_value="26.0"):
            with self.assertRaisesRegex(r.BadRelease, "27.0"): self.fetch()
        folder = self.fetch()
        with patch.object(r, "macos_target", side_effect=["14.0", "27.0"]):
            self.fetch()
        self.assertIn("Building", self.said)
        self.assertTrue(list(folder.parent.glob("old-*/program/replies")))

    def test_three_tries(self):
        home = r.slot(self.entry, "0.33.1", MAC)
        (self.code / "later").write_text("GitHub cannot be reached (timed out). Check the network.")
        for _ in range(4):
            with self.assertRaisesRegex(ValueError, "GitHub cannot be reached .* The next run tries again") as caught: self.fetch()
            self.assertIs(ValueError, type(caught.exception))
            self.assertEqual(b"", (home / "tries").read_bytes())
        (self.code / "later").unlink()
        (self.code / "broken").write_text("error: xcodebuild build ended with 65")
        for i in range(3):
            with self.assertRaisesRegex(r.BadRelease, "Stopped after three" if i == 2 else "build.log"): self.fetch()
        (self.code / "broken").unlink()
        with self.assertRaisesRegex(ValueError, "Stopped after three"): self.fetch()
        self.assertTrue(self.fetch(again=True).is_dir())

    def test_one_try_a_start(self):
        """Every row of a start that asks for the same release gets the same answer. The release loses one of its tries, not one a row."""
        home = r.slot(self.entry, "0.33.1", MAC)
        (self.code / "broken").write_text("error: xcodebuild build ended with 65")
        with self.assertRaises(r.BadRelease) as first: self.fetch()
        for _ in range(4):
            with self.assertRaises(r.BadRelease) as again: r.fetch(self.entry, "0.33.1", MAC)
            self.assertIs(first.exception, again.exception)
        self.assertEqual(b".", (home / "tries").read_bytes())
        (self.code / "broken").unlink()
        self.assertTrue(self.fetch().is_dir())

    @unittest.skipUnless(hasattr(os, "killpg"), "needs process groups")
    def test_ended_from_outside(self):
        """Somebody ends make.py alone. What it had started ends with it, and the release is not to blame."""
        beat = self.root / "beat"
        (self.code / "make.py").write_text(MAKE + f"""
import os, signal, subprocess, time
subprocess.Popen([sys.executable, "-c", "import time, pathlib\\nwhile True: pathlib.Path({str(beat)!r}).write_text(str(time.time())); time.sleep(.05)"])
while not Path({str(beat)!r}).exists(): time.sleep(.02)
os.kill(os.getpid(), signal.SIGTERM)
""")
        with self.assertRaisesRegex(ValueError, "Signal 15 ended the build. The next run tries again") as caught: self.fetch()
        self.assertIs(ValueError, type(caught.exception))
        time.sleep(.3)
        last = beat.read_text()
        time.sleep(.3)
        self.assertEqual(last, beat.read_text())

    def test_tools(self):
        maker = runpy.run_path(str(HERE / "programs/mlx_swift/make.py"))
        denied = subprocess.CalledProcessError(1, "xcodebuild", output="Xcode license not accepted")
        with patch("subprocess.run", side_effect=denied):
            message = maker["lacking"]()
            self.assertIn("xcodebuild -license", message)
            self.assertIn(denied.output, message)
        for answers, advice in (([FileNotFoundError()], "Xcode"), ([None, FileNotFoundError()], "MetalToolchain")):
            with patch("subprocess.run", side_effect=answers): self.assertIn(advice, maker["lacking"]())

    def test_make(self):
        maker = runpy.run_path(str(HERE / "programs/mlx_swift/make.py"))
        pair = self.known()["0.33.1"].pair
        for shaders in (True, False):
            out = self.root / str(shaders)
            out.mkdir()
            (out / "Package.resolved").write_text("kept")
            steps = []
            def build(command, cwd, **_):
                steps.append(command[-1])
                self.assertEqual("xcodebuild", command[0])
                self.assertIn("-onlyUsePackageVersionsFromResolvedFile", command)
                self.assertIn("MACOSX_DEPLOYMENT_TARGET=27.0", command)
                self.assertEqual("kept", (cwd / "Package.resolved").read_text())
                text = (cwd / "Package.swift").read_text()
                for k,v in pair["commits"].items(): self.assertIn(f'/{k}", revision: "{v}"', text)
                made = Path(command[command.index("-derivedDataPath") + 1]) / "Build/Products/Release"
                (made / "a.bundle/Contents").mkdir(parents=True, exist_ok=True)
                (made / "replies").touch()
                if shaders: (made / "a.bundle/Contents/default.metallib").touch()
                return subprocess.CompletedProcess(command, 0)
            with patch("subprocess.run", build), contextlib.nullcontext() if shaders else self.assertRaisesRegex(ValueError, "no shaders"):
                maker["make"](out, "27.0", pair)
            self.assertTrue((out / "replies").is_file() and (out / "a.bundle").is_dir())
            self.assertEqual(["-resolvePackageDependencies", "build"], steps)

    def test_whose_fault(self):
        """One failure at each step, with what this computer shows right after it."""
        full, room = (shutil.disk_usage(self.root)._replace(free=free) for free in (10**8, 10**11))
        pair, far = self.known()["0.33.1"].pair, subprocess.CalledProcessError(128, "git", stderr=b"fatal: unable to access 'https://github.com/':\n  The requested URL returned error: 503")
        for step, code, disk, github, blame, says in (
                ("-resolvePackageDependencies", 74, room, far, 75, "GitHub cannot be reached (fatal: unable to access 'https://github.com/': The requested URL returned error: 503)"),
                ("-resolvePackageDependencies", 74, room, None, 1, "xcodebuild -resolvePackageDependencies ended with 74"),
                ("-resolvePackageDependencies", 74, room, subprocess.TimeoutExpired("git", 60, stderr=b"warning: \xff slow"), 75, "GitHub cannot be reached (warning: \ufffd slow)"),
                ("build", 65, room, far, 1, "xcodebuild build ended with 65"), ("build", 65, full, None, 75, "The disk is full."),
                ("build", -9, room, None, 75, "Signal 9 ended xcodebuild.")):
            def ended(command, **_):
                if command[0] == "git" and github: raise github
                return subprocess.CompletedProcess(command, code if command[-1] == step else 0)
            out = Path(tempfile.mkdtemp(dir=self.root))
            with self.subTest(says), patch("subprocess.run", ended), patch("shutil.disk_usage", return_value=disk), \
                    patch.object(sys, "argv", ["make.py", str(out), "27.0", json.dumps(pair)]), \
                    contextlib.redirect_stdout(io.StringIO()) as said, self.assertRaises(SystemExit) as end:
                runpy.run_path(str(HERE / "programs/mlx_swift/make.py"), run_name="__main__")
            self.assertEqual(blame, end.exception.code)
            self.assertIn(says, said.getvalue())


class Listed(unittest.TestCase):
    def test_load_command(self):
        with patch("subprocess.check_output", return_value="cmd LC_BUILD_VERSION\n platform MACOS\n minos 14.0\n sdk 27.0") as inspect:
            self.assertEqual("14.0", r.macos_target("replies"))
            self.assertIn("replies", inspect.call_args.args[0])

    def test_column(self):
        book = read_lists.read(HERE / "lists")
        self.assertIn(SWIFT, book["runtimes"])
        entry = book["runtimes"][SWIFT]
        unknown = "60bd0d7880c82980f9481f8be78862e9b63c58a3"
        old = dict(runtime="mlx", program=SWIFT, release=unknown, engine_artifact=LM+" "+unknown)
        self.assertEqual({}, read_lists.package_set(book, old))
        self.assertEqual("mlx", entry["runtime"])
        self.assertEqual([], engines.faults_of(entry, "here"))
        self.assertEqual(read_lists.column_of(book, dict(context=2048), "mlx", "Mac16,9"),
                         read_lists.column_of(book, dict(context=2048), SWIFT, "Mac16,9"))
        machine = dict(defaults=[dict(when=dict(runtime="mlx"), set=dict(environment=dict(MLX_TEST="1")))])
        self.assertEqual("1", engines.defaults(entry, machine, "gpu", None, "test", "0.33.1").get("MLX_TEST"))
        with patch.dict(book["runtimes"]["mlx"], release_texts=[dict(names=r"v(.*)-gpu", build="gpu")]):
            self.assertEqual(("0.33.1", "gpu"), read_lists.release_of(book, SWIFT, "v0.33.1-gpu"))

    def test_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("mlxx","mlx",1):
                parent = dict(id="mlx", label="MLX", kinds=["mlx"], runner="matrix")
                child = dict(parent, id=SWIFT, runtime=name)
                (Path(folder) / "runtimes.jsonl").write_text("\n".join(map(json.dumps, [parent, child])))
                book = read_lists.read(folder)
                self.assertNotIn(SWIFT, book["runtimes"])
                self.assertEqual(1, len(book.faults))
                self.assertIn("counted_apart", book.faults[0])

    def test_swift_output(self):
        entry = read_lists.read(HERE / "lists")["runtimes"]["mlx-swift"]
        reply = '<think>One</think>\n{"prompt_tokens": 2}\nThe phone can answer offline.'
        facts = dict(prompt_tokens=20, reply_tokens=1, prefill_tps=100, decode_tps=None, ttft_ms=230)
        for line in (json.dumps(facts, sort_keys=True, separators=(",", ":")), json.dumps(facts)):
            raw = (reply + "\n" + line + "\n").encode()
            values, fields, text, notes = engines.reads(entry, raw, b"")
            self.assertEqual(reply, text)
            self.assertEqual((0, len(reply.encode())), engines.where(entry, raw, b""))
            self.assertEqual((1, 230, []), (fields["reply_tokens"], values["ttft_ms"], notes))
            self.assertNotIn("decode_tps", values)
        self.assertFalse(engines.ran_on(entry, "gpu", b"device: Device(gpu, 0)\n", b""))


    def test_native_clock(self):
        entry = read_lists.read(HERE / "lists")["runtimes"][SWIFT]
        facts = dict(prompt_tokens=100, reply_tokens=40, prefill_tps=100, decode_tps=100, ttft_ms=1000)
        done = places.Done(0, json.dumps(facts).encode(), b"device: Device(gpu, 0)\n", 1, [], 3, False, None)
        result = run.measure(entry, "gpu", done, 40, [], False, answer=False, prompt_tokens=100)
        self.assertIn("call time", result["broken"] or "")


class Weeks(Source):
    def setUp(self):
        super().setUp()
        self.book["runtimes"] = {k:self.book["runtimes"][k] for k in ("mlx",SWIFT)}
        self.model = self.root / "model"
        self.model.write_bytes(b"a model")
        self.file = self.book["files"]["qwen3-0.6b/mlx/Qwen3-0.6B-MLX-4bit"]
        self.file.update(mark=fetch.mark_of(self.model), bytes=self.model.stat().st_size)
        self.book["files"] = {self.file["id"]:self.file}
        self.book._marks[self.file["mark"]] = self.file
        self.host, self.commands = MAC, []
        self.facts = dict(machine="Mac16,9", cores=8, chip="Apple M4 Max", unit="0123456789")
        for module, name, value in (
                (week, "call", self.call), (week.signal, "signal", lambda *args: None),
                (week.socket, "setdefaulttimeout", lambda t: None), (sys, "platform", "linux"),
                (week.platform, "system", lambda: self.host.split("-")[0]),
                (week.platform, "machine", lambda: self.host.split("-")[1]),
                (week, "now", self.clock), (run, "now", lambda: week.now().isoformat()),
                (places, "LOCKS", self.root / "locks"), (places, "cores", lambda: range(8)),
                (r, "packaged", self.packaged),
                (places.Here, "facts", lambda place: self.facts),
                (fetch, "fetch", lambda *a, **kw: dict(file=self.model)), (fetch, "needed", lambda *a: {}),
                (fetch, "available", lambda *a: self.model), (run, "wait_for", lambda *a: ({}, [])),
                (places.Here, "start", self.launch), (places.Here, "state", lambda place: {})):
            self.stack.enter_context(patch.object(module, name, value))

    def packaged(self, wanted, folder, home, end, pip, extras):
        r.reserve(folder)
        python = r.script(folder, "python")
        python.parent.mkdir()
        python.touch(mode=0o755)
        for key,v in wanted.items():
            data = folder / "lib/python3/site-packages" / (key + ".dist-info")
            data.mkdir(parents=True)
            (data / "METADATA").write_text(f"Name: {key}\nVersion: {v}\n")

    def launch(self, command, env, folder, limit):
        self.commands.append(command)
        number = lambda key: int(command[command.index(key) + 1])
        native = "--prompt-tokens" in command
        prompt, answer = (number("--prompt-tokens"), number("--tokens")) if native else (20, 40)
        facts = dict(prompt_tokens=prompt, reply_tokens=answer, prefill_tps=1000, decode_tps=100,
                     ttft_ms=prompt, outside=dict(end_ms=prompt + (answer - 1) * 10 + 1))
        reply = "" if native else "<think>First</think>\nThe phone can answer offline."
        if reply: facts["outside"].update(texts=answer, first_text_ms=prompt, last_text_ms=facts["outside"]["end_ms"] - 1)
        line = json.dumps(facts, sort_keys=True, separators=(",", ":")) if Path(command[0]).name == "replies" else json.dumps(facts)
        count = number("--replies") if "--replies" in command else 1
        out = "".join(f"<<< reply {n+1} >>>\n{reply}\n{line}\n" for n in range(count)).encode()
        return places.Done(0, out, b"device: Device(gpu, 0)\n", 1, [(len(out), 2)], 30, False, None)

    def call(self, file, *args, said=None, **kw):
        if file.name == "run.py":
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                code = run.main(list(map(str, args)))
            if said is not None: said[:] = err.getvalue().splitlines()
            if code: raise ValueError(err.getvalue())
            return out.getvalue(), code
        from next import choose, for_page, read, watch
        page = self.root / "page"
        page.mkdir(exist_ok=True)
        launches, _ = read.read(self.root / "results", self.book)
        self.view, pairs, _ = choose.choose(launches, self.book)
        self.watch = watch.watch(self.view, self.book)
        for path, obj in (("view.json", self.view), ("watch.json", self.watch)):
            (page / path).write_text(json.dumps(obj))
        self.placed = for_page.place(self.view, self.book, pairs)
        return "", 0

    def week(self, day, *names, host=MAC, dry=False, tasks=(CHAT,), until=None):
        self.now = "2026-" + day + ("" if "T" in day else "T12:00:00Z")
        r.NOT_BUILT.clear()
        self.host = host
        root = self.root / "results"
        argv = ["week.py", "--results", str(root), "--page", str(self.root / "page"), "--runtime",
                *(names or [SWIFT]), "--model", "qwen3-0.6b", "--task", *tasks]
        if dry: argv.append("--dry-run")
        if until: argv += ["--until", until]
        with patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            self.status = week.main()
        self.said = out.getvalue()
        self.answer = json.loads(self.said.splitlines()[-1])
        self.assertEqual([], self.answer["errors"], self.said)
        self.orders = [o["cause"] for o in map(week.read, (root / "orders").glob("*.json")) if o["made"] == self.clock().isoformat()]

    def test_lost_push_reply(self):
        from tools import night
        self.week("12-04")
        self.stack.callback(os.chdir, Path.cwd())
        os.chdir(self.root)
        plan, = Path("results").glob("*/plan.json")
        order, = Path("results/orders").glob("*.json")
        ready = [(plan.parent, week.read(order))]
        book = Path("mine/sent.txt")
        book.parent.mkdir()
        git, pushed = night.git, []
        def lose(*args, **kw):
            if args[0] == "push":
                pushed.append(args[-1].partition(":")[0])
                raise ValueError("No reply")
            return git(*args, **kw)
        with patch.dict(os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file"), \
                patch.object(night, "ROOT", self.root), patch.object(night, "git", lose), \
                patch.object(night, "fetch", lambda *args: pushed[-1]):
            git("init", "-q")
            git("config", "user.name", "Bench")
            git("config", "user.email", "bench@example.invalid")
            git("remote", "add", "local", self.root / "remote.git")
            git("commit", "-qm", "Start", "--allow-empty")
            start = git("rev-parse", "HEAD")
            def send(tip): return night.publish(ready, ("local", "main", "track"), tip, self.fail)
            sent = send(start)
            self.assertTrue(book.is_file())
            self.assertEqual([night.RAW + name for name in sent],
                             git("ls-tree", "--name-only", pushed[0], "--", night.RAW).splitlines())
            self.assertEqual([], send(pushed[0]))
            self.assertEqual([], send(start))   # withdrawn
            self.assertEqual(1, len(pushed))
            self.assertEqual([plan.parent.name], book.read_text().splitlines())
            # The reply was lost for the whole night, and somebody took the folder off before the next one.
            book.unlink()
            self.assertEqual([], send(git("commit-tree", start + "^{tree}", "-p", pushed[0], "-m", "Withdraw")))
            self.assertEqual(1, len(pushed))
            self.assertEqual([plan.parent.name], book.read_text().splitlines())

    def test_night_guides(self):
        from tools import night
        self.stack.callback(os.chdir, Path.cwd())
        os.chdir(self.root)
        self.book["nights"] = {"mac-trial": self.book["nights"]["mac-trial"]}
        for guide, start, end in (("README.md", "04 23:30", "05 07:00"), ("lists/README.md", "05 02:30", "05 06:00")):
            with self.subTest(guide), patch.object(night, "datetime", wraps=datetime) as clock, \
                    patch.object(night, "busy", return_value=None), patch.object(night, "upstream", side_effect=ValueError("offline")), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                now = datetime.fromisoformat("2026-12-" + start)
                self.now = now.astimezone().isoformat()
                clock.now.return_value = now
                example, = (s for s in (HERE / guide).read_text(encoding="utf-8").split("`") if "next/tools/night.py --" in s)
                command = shlex.split(example)
                self.assertEqual(["python3", "next/tools/night.py"], command[:2])
                self.assertEqual(0, night.main([*command[2:], "--dry-run"]), out.getvalue())
                log = Path(f"mine/logs/{now.date()}.log").read_text(encoding="utf-8")
                self.assertIn("until 2026-12-" + end, log)
                self.assertIn("First: qwen3-0.6b", log)
                self.assertFalse(self.commands)

    def test_time_left(self):
        self.week("12-24", until="11:59")
        self.assertIn("too late today", self.said)
        self.assertFalse(self.orders or list(self.root.rglob("build.log")))

    def test_infrastructure(self):
        for message in ("The disk is full.", "GitHub cannot be reached (timed out). Check the network."):
            (self.code / "later").write_text(message)
            self.week("12-24")
            self.assertIn(message, self.said)
            self.assertTrue(self.answer["waiting"])
            self.assertFalse(self.orders)
            tries, = self.root.rglob("tries")
            self.assertEqual(b"", tries.read_bytes())
        (self.code / "later").unlink()
        self.week("12-25")
        self.assertEqual("0.33.1", self.orders[0]["new"])

    def test_locked_choice(self):
        self.fetch("0.33.0")
        with patch.dict(os.environ, BENCH_SWIFT_RESOLVE=""):
            self.week("12-24", dry=True)
            self.assertIn("0.33.1 of 2026-12-07 waits for Package.resolved", self.said)
            self.assertIn("0.33.0", self.said)
            self.assertFalse(self.orders)
            self.assertIn("0.33.0", self.hand("--runtime", SWIFT, "--plan-only"))
            self.assertIn("Package.resolved", self.hand("--runtime", SWIFT, "--release", "0.33.1", "--dry-run", expected=2))
            self.assertEqual("0.33.0", r.check({SWIFT:self.entry}, MAC)[SWIFT][0])
            self.week("12-25")
            self.assertEqual("0.33.0", self.orders[0]["new"])
            self.assertIn("0.33.1 of 2026-12-07 waits for Package.resolved", self.said)
            self.assertFalse(list(self.root.rglob("tag-0.33.1")))

    def test_first_decision(self):
        self.book["packages"] = self.read(HERE / "lists")["packages"]
        self.week("10-30")
        self.assertIn("0.33.0 of 2026-10-27 waits", self.said)
        self.assertNotIn("0.33.0", self.file_list.read_text())
        later = self.root / "later"
        later.mkdir()
        line = self.book["packages"][SWIFT,"0.33.0"]
        old = dict(runtime=SWIFT, release="0.33.0", state="waiting", published_at={SWIFT:line["published_at"][SWIFT]})
        (later / "packages.jsonl").write_text(json.dumps(old))
        self.assertEqual(line, self.read(HERE / "lists", later)["packages"][SWIFT,"0.33.0"])
        # Two Macs that resolved the same release a week apart have other versions of a smaller package.
        pins = json.loads(line["Package.resolved"])
        next(p for p in pins["pins"] if p["identity"] == "swift-crypto")["state"].update(version="4.9.9", revision="1"*40)
        (later / "packages.jsonl").write_text(json.dumps(dict(line, **{"Package.resolved": json.dumps(pins)})))
        self.assertEqual(line, self.read(HERE / "lists", later)["packages"][SWIFT,"0.33.0"])

    def test_before_midnight(self):
        self.week("10-29T23:00:00Z")
        self.assertIn("0.33.0", self.said)
        self.assertIn("2026-10-30 00:00 UTC", self.said)
        self.assertNotIn("0.32.2", self.said)
        self.assertNotIn((SWIFT, "0.33.0"), self.book["packages"])
        self.assertEqual("passed", self.book["packages"][SWIFT,"0.32.2"]["state"])

    def test_passed_between_visits(self):
        self.week("09-29")
        self.week("10-04")
        self.assertEqual(1, self.said.count("0.32.2 of 2026-09-28 was passed over"))
        self.week("10-05")
        self.assertNotIn("passed over", self.said)

    def test_wait_then_compare(self):
        self.week("10-01")
        self.assertIn("0.32.2 of 2026-09-28 waits", self.said)
        self.week("10-03")
        self.assertRegex(self.said, r"0.32.2.*passed over")
        self.week("10-30T00:00:00Z")
        self.assertNotIn("0.32.2", self.said)
        self.assertIn("0.33.0 of 2026-10-27 waits", self.said)
        self.assertEqual("0.32.3",next(x["release"] for x in self.view["numbers"].values() if x["order"]==[0,32,3]))
        self.assertIn(LM, self.said)
        self.assertFalse(self.orders)
        self.assertEqual(0, self.answer["orders"]["open"])
        self.assertEqual("waiting", self.book["packages"][SWIFT,"0.33.0"]["state"])
        self.assertFalse(any("pypi.org" in url for url in self.calls))
        self.week("11-17T22:43:11Z")
        self.assertIn("0.33.0 of 2026-10-27 waits", self.said)
        self.assertEqual("0.32.3", self.orders[0]["new"])
        self.week("11-17T22:43:12Z")
        self.assertEqual(("0.32.3", "0.33.0"), (self.orders[0]["old"], self.orders[0]["new"]))
        self.assertEqual("3.33.0", self.book["packages"][SWIFT,"0.33.0"]["packages"][LM])
        self.assertEqual(1, self.answer["orders"]["done"], self.said)
        self.week("11-18")
        self.assertFalse(self.answer["measured"])

    def test_gone_and_late(self):
        self.book["packages"] = self.read(HERE / "lists")["packages"]
        self.week("12-14")
        self.assertNotIn("passed over", self.said)
        self.pages[LM].update({"3.33.1":"2026-12-15T00:00:00Z", "4.0.0":"2026-12-15T01:00:00Z"})
        self.rules.update({"3.33.1":self.rules["3.33.0"], "4.0.0":manifest('from: "0.34.0"')})
        self.week("12-16")
        self.assertIn("3.33.1", self.said)
        self.assertNotIn("4.0.0", self.said)
        del self.pages[LM]["3.33.0"], self.pages[SWIFT]["0.33.1"]
        self.week("12-17")
        self.assertRegex(self.said, "0.33.1.*gone")
        self.assertRegex(self.said, "3.33.0.*gone")

    def test_missing_manifest(self):
        self.rules["3.33.0"] = None
        self.week("12-10")
        self.assertEqual(1, self.said.count("Package.swift"))
        self.assertEqual("0.32.3", self.orders[0]["new"])
        self.rules["3.33.0"] = manifest('from: "0.33.0"')
        self.week("12-11")
        self.assertEqual("0.33.1", self.orders[0]["new"])

    def test_open_orders(self):
        with patch.object(week, "call", lambda file, *a, **kw: ("",0) if "--plan" in a else self.call(file, *a, **kw)):
            self.week("12-04", "mlx", SWIFT)
            self.assertEqual(2, self.answer["orders"]["open"], self.said)
            self.assertEqual({"mlx", SWIFT}, {o["runtime"] for o in self.orders})
        self.week("12-05", "mlx", SWIFT)
        self.assertEqual(2, self.answer["orders"]["done"], self.said)

    def test_both_in_turns(self):
        for day in ("12-04","12-24"):
            self.week(day, "mlx", SWIFT, tasks=(CHAT,NATIVE))
            self.assertEqual(2, self.answer["orders"]["done"], self.said)
        self.assertEqual({("mlx","0.32.5","0.33.0"), (SWIFT,"0.33.0","0.33.1")},
                         {(c["runtime"],c["old"],c["new"]) for c in self.orders})
        numbers = self.placed["numbers"]
        self.assertEqual(["mlx"], [e["id"] for e in self.view["runtimes"]])
        self.assertEqual({"mlx"}, {n["runtime"] for n in numbers.values()})
        self.assertTrue(any(n["release"] == "0.33.1" and n["program"] == SWIFT for n in numbers.values()))
        for row in self.view["rows"]:
            ids = row["cells"]["mlx"].get("history", [])
            self.assertLessEqual(len({numbers[str(i)]["program"] for i in ids}), 1)
        self.assertNotIn(SWIFT, self.watch["meta"]["changes"])
        self.assertEqual({"mlx-lm",SWIFT}, {numbers[str(p["new"])]["program"] for p in self.watch["pairs"]})
        for pair in self.watch["pairs"]:
            self.assertEqual(*[numbers[str(pair[k])]["program"] for k in ("old","new")])
        self.assertFalse([b for b in self.watch["breaks"] if any(t.startswith("program:") for t in b["what"])])
        for n in numbers.values():
            if n["program"] == SWIFT:
                self.assertIn("with mlx-swift-lm 3.33.0", n["words"])
                self.assertIn("--runtime mlx-swift", n["command"])
                if n["release"] == "0.33.1": self.assertEqual("0.33.1", n.get("label", n["release"]))
                else: self.assertEqual([0,33,0,3], n["watch"]["order"])
        for command in {n["command"] for n in numbers.values() if n["program"] == SWIFT}:
            msg, _ = self.call(HERE / "run.py", *shlex.split(command)[2:], "--plan-only")
            self.assertEqual({SWIFT}, {row["asked"]["runtime"] for row in json.loads(msg)["rows"]})
        pair = next(p for p in self.watch["pairs"] if numbers[str(p["new"])]["program"] == SWIFT
                    and numbers[str(p["new"])]["release"] == "0.33.1")
        again = dict(row=pair["row"], runtime="mlx", new=pair["new"], olds={pair["measure"]:pair["old"]})
        (self.root / "page/watch.json").write_text(json.dumps(dict(again=[again])))
        self.week("12-25", "mlx", SWIFT, tasks=(CHAT,NATIVE))
        self.assertEqual([SWIFT], [o["runtime"] for o in self.orders], self.said)
        self.assertTrue(self.orders[0]["again"])
        self.assertEqual(2, self.answer["orders"]["done"])

    def test_python_speed_belongs_to_order(self):
        self.week("12-04", "mlx")
        self.week("12-24", "mlx")
        order = dict(cause=self.orders[0], wanted=dict(machine="Mac16,9"))
        def speed(sittings):
            return week.speed("mlx", order, True, self.watch, self.view, self.book, sittings)
        self.assertIn("100 -> 100", speed(self.answer["measured"]))
        self.assertIn("no usable comparison", speed(["another"]))

    def test_speeds_belong_to_order(self):
        from next import watch
        self.week("12-04")
        self.assertEqual([0,33,0,3], self.orders[0]["rank"])
        self.pages[LM]["3.33.1"] = "2026-12-05T00:00:00Z"
        self.rules["3.33.1"] = manifest('exact: "0.33.0"')
        self.week("12-24")
        self.assertIn("3.33.1 of 2026-12-05 came after 0.33.0", self.said)
        self.assertIn("0.33.0 -> 0.33.1: 100 -> 100", self.said)
        order = dict(cause=self.orders[0], wanted=dict(machine="Mac16,9"))
        def speed(sittings):
            return week.speed(SWIFT, order, True, self.watch, self.view, self.book, sittings)
        seats = self.answer["measured"]
        self.assertIn("no usable comparison", speed([]))
        self.assertIn("100 -> 100", speed(seats))
        for key,n in self.view["numbers"].items():
            if n["release"] == commit(LM, "3.33.0"):
                self.assertEqual("0.33.0", watch.Number(key,n).label)
                self.assertEqual("2026-10-27", n["release_day"])
            n["watch"]["way"]["runner"] = "app"
            n.pop("command",None)
        self.assertIn("no usable comparison", speed(seats))

    def test_slow_github(self):
        """The pair of a release that the shared list has settled needs no answer of GitHub."""
        self.now = "2026-12-24T12:00:00Z"
        pairs = {x.name: x.pair for x in r.known(self.entry, None, MAC) if x.name in ("0.33.0", "0.33.1")}
        self.assertEqual({"settled"}, {p["state"] for p in pairs.values()})
        usual, asked, back = self.request, [], []
        def slow(url, **kw):
            asked.append(url)
            if f"/{LM}/commits/" not in url: return usual(url, **kw)
            late = getattr(threading.current_thread(), "late", None)
            if late: late.wait(60)      # the answer comes when nobody waits for it any more
            try: return usual(url, **kw)
            finally: back.append(url)
        with patch.object(r, "request", slow):
            self.book["packages"] = {}
            for seconds in (.3, 3, 30):     # a busy computer begins to ask late
                asked.clear(); back.clear()
                with patch.object(week, "NET", seconds):
                    self.assertRaisesRegex(AssertionError, "discovery timed out", self.week, "12-24")
                self.assertFalse(list(self.root.rglob("build.log")))
                while len(back) < sum(f"/{LM}/commits/" in url for url in asked): time.sleep(.01)
                if len(back) == 5: break
            time.sleep(.5)      # the five have their answers, and nobody asks or decides any more
            self.assertEqual([5, 0], [sum(part in url for url in asked) for part in ("/commits/", "/Package.swift")])
            self.assertFalse(list(self.root.rglob("packages.jsonl")))
            self.book["packages"] = {(SWIFT, k): v for k, v in pairs.items()}
            with patch.object(week, "NET", .3): self.week("12-24")
        self.assertIn("GitHub answers slowly", self.said)
        self.assertEqual("0.33.1", self.orders[0]["new"])

    def test_nobody_waits_any_more(self):
        """A thread that comes back late asks no second time, and writes no line that it had ready."""
        late, asked = threading.Event(), []
        def lost(req, timeout):
            asked.append(req.full_url)
            late.set()
            raise TimeoutError("timed out")
        def run(what):
            threading.current_thread().late = late
            try: what()
            except OSError as error: said.append(str(error))
        said, path = [], self.root / "packages.jsonl"
        for what in (lambda: REQUEST("https://example.org/a.json"),
                     lambda: read_lists.append_packages(path, [], {}, print, r.still_wanted)):
            thread = threading.Thread(target=run, args=[what])
            with patch.object(r, "urlopen", lost): thread.start(); thread.join()
        self.assertEqual((1, ["The answers came too late"] * 2, False), (len(asked), said, path.exists()))

    def test_given_up_in_a_comparison(self):
        """Three failed builds of the older release end the comparison. It is said once, with the way back, and the newer one is measured."""
        flag = self.root / "the compiler changed"
        (self.code / "make.py").write_text(MAKE.replace('print("a line', f'if Path({str(flag)!r}).exists() and "0.33.0" in sys.argv[3]: sys.exit("error: no such function")\nprint("a line', 1))
        self.week("12-04")
        self.assertEqual("0.33.0", self.orders[0]["new"])
        self.now = "2026-12-24T12:00:00Z"
        self.fetch("0.33.1")
        shutil.rmtree(r.slot(self.entry, "0.33.0", MAC) / "program")
        flag.touch()
        told = []
        for attempt in range(4):
            self.week(f"12-{24 + attempt}")
            told.append([g["what"] for g in self.answer["given_up"] if "--again" in g["why"]])
        self.assertEqual([[], [], ["mlx-swift 0.33.0"], []], told, self.said)

    def test_given_up_before_a_comparison(self):
        """Three failed builds of the newest release are said once too, while the one before it is measured."""
        (self.code / "make.py").write_text(MAKE.replace('print("a line', 'if "0.33.1" in sys.argv[3]: sys.exit("error: no such function")\nprint("a line', 1))
        told = []
        self.now = "2026-12-24T12:00:00Z"
        for attempt in range(4):
            self.week(f"12-{24 + attempt}")
            told.append(([g["what"] for g in self.answer["given_up"]], [o["new"] for o in self.orders]))
        self.assertEqual([([], ["0.33.0"]), ([], []), (["mlx-swift 0.33.1"], []), ([], [])], told, self.said)
        # --again forgets what was told too: the next three failures are said again.
        for attempt in range(3):
            self.assertRaises(ValueError, self.fetch, "0.33.1", again=not attempt)
        self.week("12-29")
        self.assertEqual(["mlx-swift 0.33.1"], [g["what"] for g in self.answer["given_up"]])
        # Nobody asked for MLX Swift: what it has given up is no business of this start.
        (r.slot(self.entry, "0.33.1", MAC) / "told").unlink()
        self.week("12-30", "mlx")
        self.assertEqual([], self.answer["given_up"])

    def test_three_bad_builds(self):
        self.pages[SWIFT] = {"0.31.6": self.pages[SWIFT]["0.31.6"]}
        (self.code / "broken").touch()
        for attempt in range(4):
            self.week("07-09")
            self.assertFalse(self.orders)
            self.assertEqual(1, self.status)
            if attempt >= 2: self.assertIn("Stopped after three attempts", self.said)
        self.assertEqual(b"...", next(self.root.rglob("tries")).read_bytes())

    def test_native(self):
        from next import read
        self.hand("--runtime", SWIFT, "--release", "0.33.0", task=NATIVE)
        path, = (self.root / "hand").glob("*/0001.json")
        raw = week.read(path)
        self.assertIn("--prompt-tokens", raw["command"])
        self.assertNotIn("--thinking", raw["command"])
        self.assertEqual([0,33,0,3], raw["order"])
        raw["passes"][0].pop("outside")
        path.write_text(json.dumps(raw))
        launches,_ = read.read(self.root / "hand",self.book)
        self.assertFalse(any(x["id"].endswith("#first") for x in launches))
        for p in raw["passes"]: p.pop("outside",None)
        path.write_text(json.dumps(raw))
        launches,_ = read.read(self.root / "hand",self.book)
        self.assertTrue(launches)
        for x in launches:
            self.assertIn("call time",x["broken"])
            self.assertEqual("27.0", x["MACOSX_DEPLOYMENT_TARGET"])
            self.assertNotIn("MACOSX_DEPLOYMENT_TARGET", x["way"])

    def test_no_model(self):
        self.book["files"] = {}
        self.week("12-24")
        self.assertFalse(self.calls or self.orders)

    def test_no_xcode(self):
        (self.code / "lacking").write_text("Install Xcode.")
        self.week("12-24")
        self.assertIn("Install Xcode", self.answer["waiting"][0]["why"])
        self.assertFalse(self.orders or list(self.root.rglob("tries")))
        self.assertIn("Install Xcode", self.hand("--runtime", SWIFT, expected=2))

    def test_newest_here(self):
        folder = self.fetch("0.33.0")
        with patch.object(r, "tools", side_effect=ValueError("Install Xcode.")):
            self.week("12-24", dry=True)
            self.assertIn("would measure", self.said)
            self.assertIn("pack mlx-swift 0.33.1", self.said)
            self.assertIn("take FILE.tar.gz --sha256", self.said)
            self.assertFalse(self.orders)
            self.week("12-24")
            self.assertEqual(["0.33.0"], [o["new"] for o in self.orders])
            self.assertEqual(1, self.answer["orders"]["done"])
            self.assertEqual(folder, r.fetch(self.entry, None, MAC))
            self.assertEqual({}, r.needed(self.entry, None, MAC))
            with self.assertRaisesRegex(ValueError, "pack mlx-swift 0.33.1"):
                r.needed(self.entry, "0.33.1", MAC)
            self.assertFalse(r.slot(self.entry, "0.33.1", MAC).exists())

    def test_record_without_tools(self):
        name, archive = "0.33.1", self.root / "build.tar.gz"
        with patch.object(r, "tools", return_value="Xcode A SDK 1"):
            folder = self.fetch(name)
            mark = r.mark(folder / "replies", folder)
            digest = r.pack(self.entry, name, MAC, archive)
        with patch.dict(os.environ, BENCH_CACHE=str(self.root / "second")), \
                patch.object(r, "tools", side_effect=ValueError("Install Xcode.")), \
                patch.object(r, "macos_target", side_effect=AssertionError("no xcrun")):
            with contextlib.redirect_stdout(io.StringIO()):
                r.take(self.entry, MAC, archive, digest, self.book)
            self.hand("--runtime", SWIFT, "--release", name, task=NATIVE)
        path, = (self.root / "hand").glob("*/0001.json")
        record = week.read(path)
        self.assertEqual(mark, record["program_mark"])
        self.assertEqual("27.0", record["MACOSX_DEPLOYMENT_TARGET"])
        for key in ("packages", "commits"):
            self.assertEqual(self.book["packages"][SWIFT,name][key], record[key])
        self.assertNotIn(str(folder), path.read_text())
        self.assertNotIn("Xcode A", path.read_text())

    def test_older_mac(self):
        with patch.object(r.platform, "mac_ver", return_value=("26.5", (), "")):
            self.week("12-24")
            self.assertIn("macOS 27.0", self.said)
            self.assertFalse(self.orders)
            self.assertIn("macOS 27.0", self.hand("--runtime", SWIFT, expected=2))
            self.assertFalse(self.commands or list(self.root.rglob("tries")))
        with patch.object(r.platform, "mac_ver", return_value=("27.0", (), "")):
            self.hand("--runtime", SWIFT)
        self.assertTrue(self.commands)

    def test_elsewhere_and_preview(self):
        self.week("12-24", host="linux-x64")
        self.assertFalse(self.calls or self.orders)
        self.assertIn("no program for linux-x64", self.hand("--runtime", SWIFT, expected=2))
        self.week("12-24", dry=True)
        self.assertIn("would measure", self.said)
        self.hand("--runtime", SWIFT, "--dry-run")
        self.assertFalse(self.commands or list(self.root.rglob("tries")))

    def hand(self, *args, expected=0, task=CHAT):
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            code = run.main(["--file", self.file["id"], "--task", task, "--launches", "1", "--into", str(self.root / "hand"), *args])
        self.assertEqual(expected, code, err.getvalue() + out.getvalue())
        return err.getvalue() + out.getvalue()

    def test_by_hand(self):
        self.assertIn("--runtime mlx-swift", self.hand())
        self.assertFalse(list(self.root.rglob("build.log")))
        self.hand("--runtime", SWIFT, "--fact", "MLX_SDPA_D512_MIN_KL=123", "thinking=false")
        self.assertTrue(list(self.root.rglob("build.log")))
        record = next(n for n in map(week.read, (self.root / "hand").glob("*/0001.json")) if n["program"] == SWIFT)
        self.assertEqual(("mlx", SWIFT, "0.33.1"), (record["runtime"], record["program"], record["release"]))
        self.assertEqual({"mlx-swift": "0.33.1", "mlx-swift-lm": "3.33.0"}, record["packages"])
        self.assertEqual("27.0", record["MACOSX_DEPLOYMENT_TARGET"])
        for key in ("way", "conditions", "settings"):
            self.assertNotIn("MACOSX_DEPLOYMENT_TARGET", record[key])
        self.assertIn("--thinking", record["command"])
        self.assertIn("MLX_SDPA_D512_MIN_KL=123", record["repeat"])
        self.assertIn("thinking=false", record["repeat"])
        self.assertEqual(self.book["packages"][SWIFT,"0.33.1"]["commits"], record["commits"])
        self.assertIn("<think>First</think>", record["reply"])
        self.assertEqual([True] * 4 + [False], [p["counts"] for p in record["passes"]])

    def test_try_names_the_engine(self):
        self.hand("--try", SWIFT)
        self.assertTrue(list(self.root.rglob("build.log")))

    def test_thinking_in_the_lists(self):
        model = self.book["models"][self.file["model"]]
        model["thinking"] = dict(itself=True, say={"mlx": False})
        self.hand("--runtime", SWIFT)
        self.assertEqual("false", self.commands[0][self.commands[0].index("--thinking") + 1])

    def test_wrong_program_does_not_finish_a_plan(self):
        for engine, wrong in (("mlx", SWIFT), (SWIFT, "mlx-lm")):
            self.hand("--runtime", engine)
            path = next(p for p in (self.root / "hand").glob("*/0001.json") if week.read(p)["program"] != wrong)
            record = week.read(path)
            path.write_text(json.dumps(dict(record, program=wrong)))
            row, = week.plan.state(path.parent)["rows"].values()
            self.assertEqual(0, row["good"])
            path.write_text(json.dumps(record))

    def test_an_old_copy_is_no_reason_to_build(self):
        self.now = "2026-11-18"
        with contextlib.redirect_stderr(io.StringIO()):
            r.fetch(self.entry, "0.33.0", MAC)
        self.now = "2026-12-24"
        self.assertIn("--runtime mlx-swift", self.hand())
        self.assertEqual(1, len(list(self.root.rglob("build.log"))))
        self.now = "2026-11-18"
        (self.code / "main.swift").write_text("changed")
        self.assertIn("--runtime mlx-swift", self.hand())
        self.assertEqual(1, len(list(self.root.rglob("build.log"))))


if __name__ == "__main__":
    unittest.main()

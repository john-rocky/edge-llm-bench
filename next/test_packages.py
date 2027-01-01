"""Offline release and installation checks for packages that run together."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr
from email.utils import formatdate
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import engines
import nights
import read_lists
import releases
import run
import week

HERE = Path(__file__).resolve().parent
MAC = "mac-arm64"


def uploads():
    """Package, version, first upload and expected companion or withdrawal."""
    pages, expected = {"mlx": {}, "mlx-lm": {}}, {}
    for line in (HERE / "testdata/mlx.txt").read_text().splitlines():
        p, v, t, other = line.split()
        pages[p][v] = [dict(filename="a.whl", url="", upload_time=t, yanked=other == "withdrawn")]
        if p == "mlx":
            expected[v] = other
    return pages, expected


class Packages(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.mine, self.file = root / "mine", root / "mine/packages.jsonl"
        self.entry = json.loads((HERE / "lists/runtimes/mlx.json").read_bytes())
        self.entry["programs"][releases.platform_here()] = self.entry["programs"][MAC]
        self.pages, self.expected = uploads()
        self.args = SimpleNamespace(on=None, dry_run=False, results=root / "results")
        self.args.results.mkdir()
        (root / "lists").mkdir()
        (root / "lists/runtimes.jsonl").write_text(json.dumps(self.entry))
        stack.enter_context(patch.object(read_lists, "_HERE", root))
        stack.enter_context(patch.dict(os.environ, BENCH_MINE=str(self.mine), BENCH_CACHE=str(root / "cache")))
        self.request = releases.request
        def page(url, fresh=False):
            if isinstance(self.entry["programs"][MAC]["python"], list):
                self.assertTrue(fresh)
            return dict(releases=self.pages[url.split("/")[-2]])
        stack.enter_context(patch.object(releases, "request", page))
        stack.enter_context(patch.object(releases, "time", lambda: self.now))
        self.now = releases.end_of("2026-12-28").timestamp()

    def generate(self, code=0, *args):
        with patch.object(sys, "argv", ["releases.py", "packages", "mlx", *args, "--into", str(self.file)]):
            self.assertEqual(code, releases.main())

    def listed(self):
        return {v: x["packages"]["mlx-lm"] for (_, v), x in read_lists.read().get("packages", {}).items()}

    def test_bad_neighbour(self):
        self.mine.mkdir()
        bad = dict(runtime="onnxruntime-genai-android", release="0.21.0", state="android", sha256="bad")
        original = json.dumps(bad) + "\n{\n"
        self.file.write_text(original)
        book = read_lists.read()
        self.assertIn("packages.jsonl:1", " ".join(book.faults))
        self.assertIn("packages.jsonl:2", " ".join(book.faults))
        releases.available(self.entry, MAC, book, dry=False)
        self.assertEqual(self.expected, self.listed())
        self.assertTrue(self.file.read_text().startswith(original))
        with self.assertRaisesRegex(read_lists.BrokenList, "packages.jsonl:1"):
            read_lists.append_packages(self.file, [bad], {})

        self.file.write_text(json.dumps(dict(runtime="mlx", release="1", pip="bad")))
        waiting = []
        self.assertEqual({}, nights.versions(read_lists.read(), MAC, "mlx", {None}, None, [], None, False, [], waiting, {}))
        self.assertIn("packages.jsonl:1", waiting[0]["why"])

    def test_nine_sets(self):
        self.generate()
        self.assertEqual(self.listed(), self.expected)
        for (_, v), x in read_lists.read()["packages"].items():
            self.assertEqual((v, releases.PIP.split("==")[1]), (x["packages"]["mlx"], x["pip"]))
        old = self.file.read_bytes()
        self.pages["mlx-lm"]["1.0"] = self.pages["mlx-lm"]["0.31.0"]
        self.generate()
        self.assertEqual(old, self.file.read_bytes())

    def test_the_page_settles_every_program_of_several_packages(self):
        """A record of a new release stays off the page until its packages are settled there."""
        step = (Path(__file__).resolve().parents[1]/".github/workflows/page.yml").read_text(encoding="utf-8")
        said = set(re.search(r"for runtime in (.*?); do", step)[1].split())
        programs = {key: entry["programs"] for key, entry in read_lists.read(HERE / "lists")["runtimes"].items() if "programs" in entry}
        self.assertEqual({key for key, specs in programs.items() if any(len(engines.packages(spec)) > 1 and
                          not spec.get("built_from", {}).get("pinned") for spec in specs.values())}, said)

    def test_shipped_lists(self):
        self.assertIn("python3 -B next/releases.py packages mlx --into next/lists/packages.jsonl",
                      (HERE / "lists/README.md").read_text(encoding="utf-8"))
        target = self.mine.parent / "lists/packages.jsonl"
        seed = (HERE / "lists/packages.jsonl").read_bytes()
        with patch.object(read_lists, "_HERE", HERE), patch.object(self, "file", target):
            target.write_bytes(seed)
            self.generate()
            data = target.read_bytes()
            self.assertTrue(data.startswith(seed))
            self.assertEqual(self.expected, {r["release"]:r["packages"]["mlx-lm"] for r in map(json.loads, data.splitlines()) if r["runtime"] == "mlx"})
            target.write_bytes(seed)
            self.generate()
            self.assertEqual(data, target.read_bytes())

    def test_ten_newest(self):
        for tag in ("0.31.0", "0.30.0"):
            self.pages["mlx"][tag] = self.pages["mlx"]["0.31.1"]
        self.generate()
        self.assertEqual(set(self.listed()), {*self.expected, "0.31.0"})

    def test_only_destination_sets(self):
        self.mine.mkdir()
        line = dict(runtime="mlx", release="0.33.0", packages={"mlx":"0.33.0", "mlx-lm":"0.32.1"}, pip="25.0")
        self.file.write_text(json.dumps(line))
        with patch.object(self, "file", self.mine.parent / "other.jsonl"):
            self.generate()
            last = json.loads(self.file.read_bytes().splitlines()[-1])
            self.assertEqual((last["packages"]["mlx-lm"], "pip==" + last["pip"]), ("0.32.2", releases.PIP))

    def test_named_set(self):
        for tag in ("0.34.0", "0.35.0"):
            self.pages["mlx"][tag] = self.pages["mlx"]["0.33.0"]
        self.generate(0, "--release", "0.31.1")
        self.assertEqual(self.listed(), {"0.31.1":"0.31.1"})

    def test_previews(self):
        for i in range(10):
            self.pages["mlx"][f"0.34.0rc{i}"] = self.pages["mlx"]["0.33.0"]
        self.generate()
        self.assertEqual(self.listed(), self.expected)

    def reply(self, dates, bad=None):
        def answer(req, **kw):
            name = req.full_url.split("/")[-2]
            data = dict(releases=self.pages[name])
            if bad is not None and name == "mlx-lm": data = bad
            if isinstance(data, Exception): raise data
            response = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
            response.headers = {"Date": formatdate(dates[name], usegmt=True)} if name in dates else {}
            return response
        stack = ExitStack()
        stack.enter_context(patch.object(releases, "request", self.request))
        stack.enter_context(patch.object(releases, "urlopen", answer))
        return stack

    def test_failed_answer(self):
        self.mine.mkdir()
        seed = b"".join(row for row in (HERE / "lists/packages.jsonl").read_bytes().splitlines(True)
                        if json.loads(row)["runtime"] == "mlx")
        for bad, field in [(OSError("offline"), "network"), (b'{"releases":', "read"), ({}, "releases"),
                           (dict(releases={"1":[{}]}), "upload_time"),
                           (dict(releases={"1":[dict(upload_time_iso_8601="2026-12-21", upload_time="2026-12-21T00:30:00")]}), "upload_time")]:
            self.file.write_bytes(seed)
            with self.subTest(field=field), self.reply({}, bad), redirect_stderr(io.StringIO()) as err:
                self.generate(1)
                self.assertEqual(seed, self.file.read_bytes())
                for word in ("mlx-lm", field, "try"):
                    self.assertIn(word, err.getvalue().lower())

    def test_server_time(self):
        end = releases.end_of("2026-12-18").timestamp()
        for name in self.pages:
            with self.subTest(name=name), self.reply({name:end - 1}), patch.object(releases, "fetch"), \
                    patch.object(week, "planned", return_value=(dict(rows=[]), [], [])):
                self.look()
                self.assertNotIn("0.33.0", self.listed())
                self.assertIn("0.32.5", self.listed())
                self.assertIn("clock", str(self.say).lower())
                self.assertIn("2026-12-21 00:00 UTC", str(self.say))
        with self.reply({"mlx":end, "mlx-lm":end}):
            self.generate()
            self.assertEqual(self.expected, self.listed())

    def test_first_writer(self):
        host = releases.platform_here()
        line = dict(runtime="mlx", release="0.33.0", packages={"mlx":"0.33.0", "mlx-lm":"0.32.1"}, pip="26.2")
        append = read_lists.append_packages
        def race(path, lines, runtimes, *args, **kw):
            append(path, [line], runtimes)
            return append(path, lines, runtimes, *args, **kw)
        def installing(wanted, folder, home, end, pip, extras):
            self.assertEqual(line["packages"], wanted)
            self.assertEqual("pip==26.2", pip)
            self.assertEqual("0.32.1", self.listed()["0.33.0"])
            raise OSError("stop before pip")
        with patch.object(read_lists, "append_packages", race), patch.object(releases, "packaged", installing), \
                redirect_stderr(io.StringIO()) as err, self.assertRaisesRegex(OSError, "before pip"):
            releases.fetch(self.entry, "0.33.0", host)
        for word in ("mlx 0.33.0", "mlx-lm 0.32.1", "mlx-lm 0.32.2", "pip 26.2", "pip 26.3.1"):
            self.assertIn(word, err.getvalue())

    def stop(self, tag):
        home = releases.slot(self.entry, tag, MAC)
        home.mkdir(parents=True, exist_ok=True)
        (home / "tries").write_bytes(b"...")

    def test_choices(self):
        self.pages["mlx-lm"]["1"] = [dict(upload_time="2026-12-25T00:00:00")]
        self.pages["mlx"]["0.34.0"] = [dict(filename="a", url="", upload_time="2026-12-29T00:00:00")]
        self.pages["mlx"]["0.34.1"] = [dict(filename="b", url="", upload_time="2026-12-30T00:00:00")]
        self.stop("0.33.0")
        self.args.release, self.args.plan_only, self.args.dry_run = None, True, True
        with patch.object(releases, "platform_here", return_value=MAC), patch.object(week, "planned", return_value=(dict(rows=[]), [], [])), \
                patch.object(releases, "install"), redirect_stderr(io.StringIO()) as err:
            self.look()
            self.assertFalse(self.file.exists())
            self.args.dry_run = False
            with patch.object(run, "say") as said:
                plan = run.versions(self.entry, self.args, "", MAC, [None])
            checked = releases.check({"mlx":self.entry}, MAC)["mlx"]
            elsewhere = releases.check({"mlx":self.entry}, "other")["mlx"]
            fetched = releases.fetch(self.entry, None, MAC)
        for name, message in [("week", str(self.say)), ("plan", str(said.call_args_list)),
                              ("check", str(checked)), ("elsewhere", str(elsewhere)), ("fetch", err.getvalue())]:
            with self.subTest(name=name):
                for part in ("0.34.1", "2027-01-02 00:00 UTC", "0.34.0", "2027-01-01 00:00 UTC",
                             "0.33.0", "--again", "0.32.5"):
                    self.assertIn(part, message)
        self.assertIn("0.32.5", plan)
        self.assertEqual("0.32.5", checked[0])
        self.assertIn("mlx-lm 0.32.2", str(checked))
        self.assertIn("no program for other", str(elsewhere))
        self.assertEqual("tag-0.32.5", fetched.parent.name)

    def test_only_late(self):
        self.pages["mlx-lm"] = {"1":[dict(upload_time="2026-12-25T00:00:00")]}
        self.args.release, self.args.plan_only = None, True
        host = releases.platform_here()
        for ask in (lambda: releases.check({"mlx":self.entry},host)["mlx"],
                    lambda: run.versions(self.entry,self.args,"",host,[None]),
                    lambda: releases.needed(self.entry,"0.33.0",host),
                    lambda: releases.fetch(self.entry,"0.33.0",host)):
            with self.subTest(ask=ask), self.assertRaisesRegex(ValueError, "mlx-lm.*0.33.0"):
                result = ask()
                if isinstance(result, Exception): raise result
        tries = releases.slot(self.entry, "0.33.0", host) / "tries"
        self.assertFalse(tries.exists() and tries.read_bytes())

    def test_old_side(self):
        last = dict(made="2026-12-10T00:00:00Z", cause=dict(new="0.32.5", old=None, rank=[0,32,5]))
        self.pages["mlx-lm"]["0.32.2"][0]["yanked"] = True
        def plan(cmd, *args):
            return dict(rows=[dict(id="r",asked=dict(release=cmd[-1]))],base=[]),[],[]
        with patch.object(releases, "fetch"), patch.object(week, "planned", plan):
            self.assertEqual("0.32.5", self.look(last)["cause"]["old"])
            for tag in ("0.32.5", "0.33.0"):
                with self.subTest(tag=tag):
                    self.assertIn("measured with "+tag+", was withdrawn", str(self.say))
            self.stop("0.32.5")
            with self.subTest(old="stopped"):
                self.assertIsNone(self.look(last)["cause"]["old"])
            earlier = dict(last, cause=dict(new="0.32.4", old=None, rank=[0,32,4]))
            with self.subTest(old="earlier"):
                self.assertEqual("0.32.4", self.look(last, [earlier])["cause"]["old"])
            (releases.slot(self.entry, "0.32.5", MAC) / "tries").write_bytes(b"")
            self.pages["mlx"]["0.32.5"][0]["yanked"] = True
            with self.subTest(old="withdrawn"):
                self.assertIsNone(self.look(last)["cause"]["old"])
                self.assertIn("0.32.5", str(self.say))

    def look(self, last=None, previous=()):
        self.say, self.waiting = [], []
        with patch.object(week, "machine"), patch.object(week, "validate"):
            return week.discover("mlx", self.entry, last, previous, 0, [], read_lists.read(), [], self.args,
                                 MAC, self.waiting, [None], lambda o: "done", self.say)

    def test_last_hour(self):
        self.pages["mlx"] = {"0.32.4": self.pages["mlx"]["0.32.4"]}
        end = releases.end_of("2026-10-14").timestamp()
        self.now = end - 3600
        with patch.object(releases, "fetch") as fetch:
            self.look()
            fetch.assert_not_called()
        self.assertFalse(self.listed())
        self.assertIn("2026-10-17 00:00 UTC", str(self.waiting))
        self.now = end
        self.pages["mlx-lm"]["0.32.3"] = [dict(upload_time="2026-10-16T23:45:00Z")]
        self.pages["mlx-lm"]["0.32.4"] = [dict(upload_time="2026-10-17T00:30:00Z")]
        self.generate()
        self.assertEqual(self.listed(), {"0.32.4":"0.32.3"})

    def test_lookup_crosses_midnight(self):
        end = releases.end_of("2026-12-18").timestamp()
        self.now = end - 1
        def page(url, fresh):
            self.now = end
            return dict(releases=self.pages[url.split("/")[-2]])
        with patch.object(releases, "request", page):
            self.generate()
        self.assertNotIn("0.33.0", self.listed())
        self.assertIn("0.32.5", self.listed())

    def test_one_run(self):
        end = releases.end_of("2026-12-18").timestamp()
        self.now = end - 1
        with releases.one_run():
            self.assertFalse(releases.known(self.entry, platform=MAC)[0].there)
            self.now = end + 1
            with patch.object(releases, "request", side_effect=AssertionError):
                self.assertFalse(releases.known(self.entry, platform=MAC)[0].there)
        self.assertTrue(releases.known(self.entry, platform=MAC)[0].there)

    def test_midnight(self):
        self.pages["mlx-lm"]["0.32.3"] = [dict(upload_time="2026-10-17T00:00:00Z")]
        self.generate()
        self.assertEqual("0.32.3", self.listed()["0.32.4"])

    def test_no_final(self):
        self.pages["mlx-lm"] = {"1rc1": [dict(upload_time="2026-02-01T00:00:00")], "1": [dict(upload_time="2026-12-23T00:00:00")]}
        with patch.object(releases, "fetch") as fetch, patch.object(week, "planned", return_value=(dict(rows=[]), [], [])) as plan:
            self.look()
            self.assertIn("mlx-lm had no final version in time for mlx 0.33.0", str(self.say + self.waiting))
            self.assertFalse(self.listed())
            fetch.assert_not_called()
            plan.assert_not_called()

    def test_late_wrapper(self):
        self.pages["mlx-lm"]["0.33.1"] = [dict(upload_time="2026-12-21T07:27:14Z")]
        last = dict(made="2026-12-22T00:00:00Z", cause=dict(new="0.33.0", rank=[0,33,0]))
        with patch.object(releases, "fetch"), patch.object(week, "planned") as plan:
            self.assertIsNone(self.look(last))
            self.assertIn("mlx-lm 0.33.1 of 2026-12-21 came after 0.33.0", str(self.say))
            self.assertEqual("0.32.2", self.listed()["0.33.0"])
            plan.assert_not_called()

    def test_wrong_folder(self):
        host = releases.platform_here()
        home = releases.slot(self.entry, "0.33.0", host)
        folder = home / "program"
        folder.mkdir(parents=True)
        (folder / ".ready").write_text(str(folder.stat().st_ino))
        (folder / ".packages").write_text(json.dumps({"mlx":"0.33.0", "mlx-lm":"0.32.1"}))
        self.python(folder)
        old = "mlx==0.33.0\nmlx-lm==0.32.1\n"
        (home / "requirements.txt").write_text(old)
        with patch.object(releases, "versions", return_value=old), patch.object(releases, "install") as install:
            releases.fetch(self.entry, "0.33.0", host)
            install.assert_called_once()
            self.assertTrue(list(home.glob("old-*/program/.packages")))

    def python(self, folder):
        path = releases.script(folder, "python")
        path.parent.mkdir()
        path.touch(mode=0o755)

    def test_offline(self):
        tag, host = "0.31.1", releases.platform_here()
        self.generate()
        folder = releases.slot(self.entry, tag, host) / "program"
        folder.mkdir(parents=True)
        (folder / ".ready").touch()
        (folder / ".packages").write_text(json.dumps({"mlx":tag, "mlx-lm":tag}))
        self.python(folder)
        pin = folder.parent / "requirements.txt"
        pin.write_text(f"mlx=={tag}\nmlx-lm=={tag}\n")
        self.args.plan_only, self.args.download = False, 1
        with self.reply({}, OSError("offline")), patch.object(releases, "versions", return_value=pin.read_text()), \
                patch.object(releases, "install") as install, redirect_stderr(io.StringIO()):
            for name in (tag, None):
                self.args.release = [name] if name else []
                self.assertEqual([tag], list(run.versions(self.entry, self.args, "", host, [None])))
                self.assertEqual({}, releases.needed(self.entry, name, host))
                self.assertEqual(folder, releases.fetch(self.entry, name, host))
            tries = folder.parent / "tries"
            tries.write_bytes(b"...")
            with self.assertRaisesRegex(ValueError, "Stopped"):
                releases.fetch(self.entry, tag, host)
            tries.write_bytes(b"")
            pin.write_text("mlx==0.31.1\n")
            with self.assertRaises(ValueError):
                releases.fetch(self.entry, tag, host)
            install.assert_not_called()
        self.assertEqual(self.listed(), self.expected)

    def yanked(self):
        tag, host = "0.33.0", releases.platform_here()
        self.generate()
        self.pages["mlx"][tag][0]["yanked"] = True
        folder = releases.slot(self.entry, tag, host) / "program"
        folder.mkdir(parents=True)
        (folder / ".ready").touch()
        (folder / ".packages").write_text(json.dumps({"mlx":tag, "mlx-lm":"0.32.2"}))
        pin = folder.parent / "requirements.txt"
        pin.write_text(f"mlx=={tag}\nmlx-lm==0.32.2\n")
        return tag, host, folder, pin

    @unittest.skipIf(os.name == "nt", "Windows uses the executable name")
    def test_python_needs_execute_permission(self):
        tag, host, folder, pin = self.yanked()
        self.python(folder)
        path = releases.script(folder, "python")
        with patch.object(releases, "versions", return_value=pin.read_text()):
            path.chmod(0o644)
            self.assertFalse(releases.is_here(self.entry, tag, host))
            path.chmod(0o755)
            self.assertTrue(releases.is_here(self.entry, tag, host))

    def test_private_ready_note(self):
        tag, host, folder, pin = self.yanked()
        self.pages["mlx"][tag][0]["yanked"] = False
        (folder / ".ready").write_text("mine")
        (folder / "journal").write_text("keep")
        with patch.object(releases, "install") as install, self.assertRaisesRegex(ValueError, "program.*Move"):
            releases.fetch(self.entry, tag, host)
        install.assert_not_called()
        self.assertEqual("mine", (folder / ".ready").read_text())
        self.assertEqual("keep", (folder / "journal").read_text())

    def test_yanked_without_python(self):
        tag, host, folder, pin = self.yanked()
        with patch.object(releases, "versions", return_value=pin.read_text()):
            for ask in (releases.needed, releases.fetch):
                with self.subTest(ask=ask), self.assertRaisesRegex(ValueError, "No release named 0.33.0 has live files"):
                    ask(self.entry, tag, host)
        self.assertTrue((folder / ".ready").is_file())

    def test_first_night_with_only_yanked_wheels(self):
        import nights
        tag, host, folder, pin = self.yanked()
        self.pages["mlx"] = {tag:self.pages["mlx"][tag]}
        def offered(): return nights.versions(read_lists.read(), host, "mlx", {None}, None, [], None, True, [], [], {})
        with patch.object(releases, "versions", return_value=pin.read_text()):
            self.assertFalse(offered())
            self.python(folder)
            self.assertEqual({tag:None}, offered())

    def test_first_night_while_new_release_settles(self):
        import nights
        tag, host, folder, pin = self.yanked()
        self.python(folder)
        late = dict(self.pages["mlx"][tag][0], upload_time="2026-12-30T12:00:00", yanked=False)
        self.pages["mlx"] = {tag:self.pages["mlx"][tag], "0.34.0":[late]}
        with patch.object(releases, "versions", return_value=pin.read_text()):
            offered = nights.versions(read_lists.read(), host, "mlx", {None}, None, [], None, True, [], [], {})
            self.assertEqual({tag:None}, offered)

    def test_installed_yanked_wheel(self):
        tag, host, folder, pin = self.yanked()
        self.python(folder)
        with patch.object(releases, "versions", return_value=pin.read_text()):
            for ask, expected in ((releases.needed, {}), (releases.fetch, folder)):
                with self.subTest(ask=ask), patch.object(releases, "request", side_effect=AssertionError("asked PyPI")):
                    self.assertEqual(expected, ask(self.entry, tag, host))
            pin.write_text(f"mlx=={tag}\n")
            for ask in (releases.needed, releases.fetch):
                with self.subTest(ask=ask), self.assertRaisesRegex(ValueError, "No release named 0.33.0 has live files"):
                    ask(self.entry, tag, host)

    def test_installed_beside_a_broken_decision(self):
        """One wrong line of the owner's file is told. What is installed still runs."""
        tag, host, folder, pin = self.yanked()
        self.python(folder)
        self.pages["mlx"][tag][0]["yanked"] = False
        with self.file.open("a") as out: print(json.dumps(dict(runtime="mlx", release="0.29.1", pip="bad")), file=out)
        waiting = []
        with patch.object(releases, "versions", return_value=pin.read_text()):
            found = nights.versions(read_lists.read(), host, "mlx", {None}, tag, [], None, False, [], waiting, {})
        self.assertEqual({tag:None}, found)
        self.assertIn(self.file.name, waiting[0]["why"])

    def test_withdrawn(self):
        self.pages["mlx-lm"]["0.32.2"][0]["yanked"] = True
        self.generate()
        self.pages["mlx-lm"]["0.32.3"] = [dict(upload_time="2026-12-19T00:00:00")]
        with patch.object(releases, "platform_here", return_value=MAC), patch.object(releases, "packaged") as install, \
                patch.object(releases, "versions", return_value="mlx==0.33.0\nmlx-lm==0.32.2\n"), \
                patch.object(week, "planned", return_value=(dict(rows=[]), [], [])):
            def make(wanted, folder, *args):
                releases.reserve(folder)
                tool = releases.script(folder, "python")
                tool.parent.mkdir()
                tool.touch(mode=0o755)
            install.side_effect = make
            self.look()
            self.assertEqual("0.32.2", install.call_args.args[0]["mlx-lm"])
            self.assertIn("mlx-lm 0.32.2, measured with 0.33.0, was withdrawn", str(self.say))
            self.assertEqual("0.32.2", self.listed()["0.33.0"])

    def test_what_a_person_is_told(self):
        """The words of the Python that came furthest, and a newer Python only where none came as far as the packages."""
        too_old = "ERROR: Ignored the following versions that require a different python version: 26.3.1 Requires-Python >=3.10\n" \
            "ERROR: No matching distribution found for pip==26.3.1\n"
        lacks = "ERROR: No matching distribution found for tokenizers==0.31.0\n"
        lost = "WARNING: Retrying (Retry(total=1)) after connection broken\nERROR: No matching distribution found for mlx==0.33.0\n"
        def pip(args, stdout, **kw):
            at = "pip" if args[-1] == releases.PIP else "mlx"
            if args[1:3] == ["-m", "venv"]:
                began.append(args[0])
                at = "venv"
            step, said = says[began[-1]]
            if step == at:
                stdout.write(said)
                raise subprocess.CalledProcessError(1, args)
        bare = "ensurepip is not available\n"
        for says, told, why in ((dict(old=("pip", too_old)), too_old, r"needs Python 3\.99, this is .* such as python3\.13\. See"),
                                (dict(old=("venv", bare)), bare, r"mlx-lm==0\.32\.2\. See"),      # no pip was asked there
                                (dict(old=("pip", too_old), new=("mlx", lacks)), lacks, r"mlx-lm==0\.32\.2\. See"),
                                (dict(new=("mlx", lacks), old=("pip", too_old)), lacks, r"mlx-lm==0\.32\.2\. See"),
                                (dict(old=("pip", too_old), new=("mlx", lost)), lost, r"Check the network\. See"),
                                (dict(new=("mlx", lacks), old=("pip", lost)), lost, r"Check the network\. See")):
            began, home = [], Path(tempfile.mkdtemp())
            self.addCleanup(shutil.rmtree, home)
            with self.subTest(says=says), patch.object(releases, "pythons", return_value=[[name] for name in says]), \
                    patch.object(releases, "PIP_PYTHON", (3, 99)), patch.object(subprocess, "run", pip), redirect_stderr(io.StringIO()) as err:
                with self.assertRaisesRegex(ValueError, why):
                    releases.packaged({"mlx": "0.33.0", "mlx-lm": "0.32.2"}, home / "program", home, releases.end_of("2026-12-01"))
                self.assertEqual(told, err.getvalue())

    def test_pip_and_network(self):
        self.pages["mlx"] = {v:self.pages["mlx"][v] for v in ("0.32.5", "0.33.0")}
        def pip(args, stdout, **kw):
            if "mlx==0.33.0" in args:
                stdout.write(message)
                raise subprocess.CalledProcessError(1, args)
            if "mlx==0.32.5" in args:
                tool = Path(args[0])
                tool.parent.mkdir()
                tool.touch(mode=0o755)
        with patch.object(releases, "platform_here", return_value=MAC), patch.object(subprocess, "run", pip), \
                patch.object(releases, "versions", return_value="mlx==0.32.5\nmlx-lm==0.32.2\n"), \
                patch.object(week, "planned", return_value=(dict(rows=[dict(id="r", asked=dict(release="0.32.5"))], base=[]), [], [])):
            home = releases.slot(self.entry, "0.33.0", MAC)
            for message in ("Retrying connection. No matching distribution", "Could not fetch URL: 403 Forbidden. No matching distribution",
                            "HTTP error 503. ResolutionImpossible", "403 Forbidden. ResolutionImpossible",
                            "ERROR: 503: Service Unavailable at https://pypi.org/simple/mlx/\nERROR: ResolutionImpossible",
                            "WARNING: 401 Error, Credentials not correct for https://pypi.org/simple/mlx/\nERROR: ResolutionImpossible",
                            "ERROR: 503: Backend fetch failed\nERROR: ResolutionImpossible",
                            "No matching distribution", "requires a different Python"):
                with self.subTest(message=message):
                    with self.assertRaisesRegex(ValueError, "Cannot install"):
                        self.look()
                    self.assertEqual(b"", (home / "tries").read_bytes())
            message = "ERROR: Ignored the following versions that require a different python version: 0.33.0 Requires-Python >=3.11\n" \
                "ERROR: Could not find a version that satisfies the requirement mlx==0.33.0 (from versions: 0.29.3)\nERROR: No matching distribution found for mlx==0.33.0"
            with self.assertRaisesRegex(ValueError, r"Cannot install mlx==0.33.0 mlx-lm==0.32.2\. See"), redirect_stderr(io.StringIO()) as err: self.look()
            self.assertIn("0.33.0 Requires-Python >=3.11", err.getvalue())
            message = "Downloading mlx-0.503.0.whl (503 kB) 450 packages\nERROR: ResolutionImpossible"
            for n in range(1,5):
                self.assertEqual("0.32.5", self.look()["cause"]["new"])
                self.assertEqual(b"." * min(n,3), (home / "tries").read_bytes())
                if n <= 3:
                    self.assertIn("mlx 0.33.0 and mlx-lm 0.32.2", str(self.say))
            self.assertIn("Stopped after three attempts", str(self.say))
            self.assertFalse((home / "program").exists())
            self.assertEqual("0.32.2", self.listed()["0.33.0"])
            with self.assertRaisesRegex(releases.BadRelease, "cannot be installed together"):
                releases.fetch(self.entry, "0.33.0", MAC, again=True)
            self.assertEqual(b".", (home / "tries").read_bytes())

    def test_stopped_order(self):
        host = releases.platform_here()
        home = releases.slot(self.entry, "0.33.0", host)
        home.mkdir(parents=True)
        (home / "tries").write_bytes(b"...")
        args = self.args
        args.model = args.task = args.processor = args.runtime = args.fact = args.end = None
        args.page = args.results / "page"
        store = args.results / "orders"
        store.mkdir()
        wanted = dict(lines=dict(runtimes=dict(mlx=self.entry)), rows=[dict(id="r", group="g",
                      asked=dict(runtime="mlx", file="f", settings={}, release="0.33.0"))], base=[])
        order = dict(id="o", form=1, cause=dict(runtime="mlx", new="0.33.0", rank=[0,33,0], old=None),
                     made=week.now().isoformat(), why="new release", wanted=wanted)
        (store / "one.json").write_text(json.dumps(order))
        result = dict(orders=dict(open=0, given_up=0), errors=[], waiting=[], given_up=[])
        with ExitStack() as stack, patch.object(week, "validate"), patch.object(week, "machine"), \
                patch.object(week.plan, "owed", return_value={"g":dict(state="owed", why="missing")}), \
                patch.object(week.plan, "again", return_value={}), patch.object(week, "planned", return_value=(dict(rows=[]), [], [])), \
                patch("run.find_again", return_value={}), patch.object(week, "call", return_value=("done",0)), patch.object(releases, "fetch", side_effect=releases.BadRelease("stopped")):
            week.tick(args, result, [], [], [], stack)
            self.assertEqual([], result["errors"])
            self.assertEqual(0, result["orders"]["open"])
        # An order of a person comes back after --again.
        self.assertEqual(order, json.loads((store / "one.json").read_text()))

    def test_display_day(self):
        import run
        first, = self.pages["mlx"]["0.33.0"]
        self.pages["mlx"]["0.33.0"] += [dict(first, upload_time="2026-12-20T00:00:00")]
        first["yanked"] = True
        self.args.release = ["0.33.0"]
        self.now = releases.end_of("2026-12-18").timestamp()
        days = run.versions(self.entry, self.args, "", MAC, [None])
        self.assertEqual("2026-12-20", days["0.33.0"])
        self.generate()
        self.assertIn("0.33.0", self.listed())

    def test_requirements_write(self):
        host = releases.platform_here()
        home = releases.slot(self.entry, "0.33.0", host)
        home.mkdir(parents=True)
        pin = home / "requirements.txt"
        original = "mlx==0.33.0\nmlx-lm==0.32.2\n"
        pin.write_text(original)
        def make(wanted, folder, *args):
            releases.reserve(folder)
            tool = releases.script(folder, "python")
            tool.parent.mkdir()
            tool.touch(mode=0o755)
        replace = os.replace
        def full(src, dest):
            if dest == pin: raise OSError("disk full")
            replace(src, dest)
        with patch.object(releases, "packaged", make), patch.object(os, "replace", full), \
                patch.object(releases, "versions", return_value=original+"other==2\n"), self.assertRaisesRegex(OSError, "disk full"):
            releases.fetch(self.entry, "0.33.0", host)
        self.assertEqual(original, pin.read_text())
        self.assertFalse((home / "program").exists())

    def test_incomplete_install(self):
        host = releases.platform_here()
        home = releases.slot(self.entry, "0.33.0", host)
        with patch.object(releases, "packaged"), self.assertRaisesRegex(ValueError, "lacks python"):
            releases.fetch(self.entry, "0.33.0", host)
        self.assertEqual(b"", (home / "tries").read_bytes())

    def test_conflicting_versions(self):
        host = releases.platform_here()
        home = releases.slot(self.entry, "0.33.0", host)
        folder, pin = home / "program", home / "requirements.txt"
        right = "mlx==0.33.0\nmlx-lm==0.32.2\n"
        both = "MLX_LM==0.32.1\n" + right
        folder.mkdir(parents=True)
        (folder / ".ready").write_text(str(folder.stat().st_ino))
        (folder / ".packages").write_text(json.dumps({"mlx":"0.33.0", "mlx-lm":"0.32.2"}))
        self.python(folder)
        pin.write_text(both)
        with patch.object(releases, "versions", return_value=both), patch.object(releases, "pythons", return_value=[[sys.executable]]), \
                patch.object(subprocess, "run", side_effect=OSError("stop before pip")), self.assertRaises(ValueError):
            releases.fetch(self.entry, "0.33.0", host)
        self.assertTrue(list(home.glob("old-*/program/.ready")))
        self.assertTrue(list(home.glob("old-*/requirements.txt")))

    def test_one_package(self):
        self.entry["programs"][MAC]["python"] = "mlx"
        self.now = releases.end_of("2026-12-16").timestamp()
        with patch.object(read_lists, "read", side_effect=AssertionError):
            self.assertTrue(releases.known(self.entry, platform=MAC)[0].there)
            self.assertTrue(releases.needed(self.entry, "0.33.0", MAC))
            with patch.object(releases, "packaged"), self.assertRaisesRegex(releases.BadRelease, "mlx==0.33.0 lacks python"):
                releases.fetch(self.entry, "0.33.0", releases.platform_here())
        self.assertFalse(self.file.exists())


if __name__ == "__main__":
    unittest.main()

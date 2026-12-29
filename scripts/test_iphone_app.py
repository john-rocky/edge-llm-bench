#!/usr/bin/env python3
"""iphone_app.py with a stand-in phone: which app is there, the way out, and above all the way back."""
import contextlib
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import iphone_app as a
import iphone_store
import mac_build

SCRIPTS = Path(__file__).resolve().parent
# `xcrun devicectl device ...` against one file: the phone. It holds the app that is installed, what is broken, and every call.
# broken: "cable" = no call gets through; "cut" = the cable goes in the middle of the next install: it fails, and nobody can ask
# until the test puts the cable back; "refused" = installs fail and change nothing; "gone" = the install fails and the app is away.
# llama.cpp can cut a character in half when it shortens a list of tokens.
METADATA = (b'llama_model_loader: - kv  34:                      tokenizer.ggml.tokens arr[str,128000]  = ["\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a", "\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4...\r\n'
            b'llama_model_loader: - kv  36:                      tokenizer.ggml.merges arr[str,293320]  = ["\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a \xc4\x8a", "\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a\xc4\x8a...\r\n')
PHONE = r'''#!%s
import json, os, pathlib, plistlib, sys, time, uuid
args = sys.argv[1:]
path = pathlib.Path(os.environ["FAKE_PHONE"])
phone = json.loads(path.read_text())
assert args[:2] == ["devicectl", "device"], args
args = args[2:]
def save():
    path.with_suffix(".new").write_text(json.dumps(phone)); path.with_suffix(".new").replace(path)
def no(text):
    save(); print("ERROR: " + text); sys.exit(1)
def launched(args):
    pass
phone["calls"].append(args[1] if args[0] != "process" else " ".join(["launch", *args[args.index("--") + 1:]]))
if phone["broken"] == "once":
    phone["broken"] = ""; no("The device is not connected. (CoreDeviceError error 4000)")
if phone["broken"] in ("cable", "cut-now"):
    no("The device is not connected. (CoreDeviceError error 4000)")
if args[:2] == ["info", "apps"]:
    apps = [{"bundleIdentifier": args[args.index("--bundle-id") + 1], "bundleVersion": phone["number"], "version": "0.2.0",
             "url": f"file:///private/var/containers/Bundle/Application/{phone['place']}/BenchmarkApp.app/"}] if phone["number"] else []
    pathlib.Path(args[args.index("--json-output") + 1]).write_text(json.dumps({"result": {"apps": apps}}))
elif args[:2] == ["install", "app"]:
    if phone["broken"] == "cut":
        phone["broken"] = "cut-now"; no("The connection was interrupted.")
    if phone["broken"] == "refused":
        no("Unable to install")
    if phone["broken"] == "gone":
        phone["number"] = phone["place"] = None; phone["broken"] = ""; no("Unable to install")
    if phone["broken"] == "slow":
        save(); time.sleep(20)
    phone["number"] = plistlib.loads((pathlib.Path(args[-1]) / "Info.plist").read_bytes())["CFBundleVersion"]
    phone["place"] = str(uuid.uuid4()).upper()
    print("App installed:\n• installationURL: file:///private/var/containers/Bundle/Application/" + phone.get("prints", phone["place"]) + "/BenchmarkApp.app/")
    if phone["broken"] == "cut-after":
        phone["broken"] = "cut-now"
elif args[:2] == ["info", "files"]:
    entries = [{"relativePath": p, "metadata": {"size": n}, "resources": {"isDirectory": False}} for p, n in phone["files"].items()]
    pathlib.Path(args[args.index("-j") + 1]).write_text(json.dumps({"result": {"files": entries}}))
elif args[:2] == ["process", "launch"]:
    if not phone["number"]:
        no("The application is not installed.")
    sys.stdout.buffer.write(%r)
    launched(args)
    print("YARDSTICK_RUN_OK run=1")
save()
''' % (sys.executable, METADATA)
THIS = "UDID-1"


def make_app(folder, number, engine="v1"):
    folder.mkdir(parents=True)
    (folder / "Info.plist").write_bytes(plistlib.dumps({"CFBundleVersion": number}))
    (folder / "BenchmarkApp").write_text(f"program {number} {engine}")
    return folder


def inside(script, cmd):
    """(exit code, output) of the stand-in without a process of its own: a sitting asks the phone some thirty times."""
    out, code = io.StringIO(), 0
    with contextlib.redirect_stdout(out), mock.patch.object(sys, "argv", list(map(str, cmd))):
        try:
            exec(compile(script, "xcrun", "exec"), {"__name__": "phone"})
        except SystemExit as end:
            code = end.code or 0
    return code, out.getvalue()


class Base(unittest.TestCase):
    PHONE = PHONE

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.file = self.tmp / "phone.json"
        (self.tmp / "bin").mkdir()
        (self.tmp / "bin/xcrun").write_text(self.PHONE)
        real = a.devicectl

        def ask(*args, timeout=a.ASK_S):
            # Every launch goes through the same decoder as the phone's console.
            if args[:2] == ("process", "launch"):
                with mock.patch.dict(os.environ, self.env):     # another fixture's xcrun may stand first on the PATH
                    return real(*args, timeout=timeout)
            return inside(self.PHONE, ["xcrun", "devicectl", "device", *args])

        for where, name, stand_in in ((a, "devicectl", ask),
                                      (iphone_store, "call", lambda cmd, timeout=0: inside(self.PHONE, cmd))):
            patch = mock.patch.object(where, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)
        (self.tmp / "bin/xcrun").chmod(0o755)
        self.env = {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "FAKE_PHONE": str(self.file), "BENCH_IOS_APPS": str(self.tmp / "apps")}
        patch = mock.patch.dict(os.environ, self.env)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("BENCH_PHONE_WAIT_TOOL", None)
        self.now = lambda: json.loads(self.file.read_text())
        patch = mock.patch.object(a, "AGAIN_S", 0)
        patch.start()
        self.addCleanup(patch.stop)
        self.shelf = a.Shelf("p", self.tmp)
        self.plain = make_app(self.tmp / "plain/BenchmarkApp.app", "1")
        for number in ("20261224.1", "20261224.2"):
            self.numbered(number)
        self.phone(number="1", place="AAAAAAAA-0000-0000-0000-000000000001")
        err = contextlib.redirect_stderr(io.StringIO())
        self.err = err.__enter__()
        self.addCleanup(err.__exit__, None, None, None)

    def numbered(self, number, **more):
        folder = self.tmp / "apps" / number
        make_app(folder / "BenchmarkApp.app", number)
        (folder / "APP.json").write_text(json.dumps({"number": number, "engines": {"litert-lm": "v1"}, "litert_caches": f"litert-v1-{number}", **more}))
        (folder / mac_build.FILES).write_text("".join(f"{mac_build.sha256(p)}  {p.relative_to(folder)}\n" for p in sorted(folder.rglob("*")) if p.is_file() and p.name != mac_build.FILES))

    def phone(self, **more):
        was = self.now() if self.file.exists() else {"number": None, "place": None, "broken": "", "calls": [], "files": {}}
        self.file.write_text(json.dumps({**was, **more}))

    def back(self, **more):
        return a.back(self.shelf, THIS, sleep=lambda s: None, **more)


class Swap(Base):
    def test_out_and_back_with_a_week_app_that_has_a_number(self):
        self.phone(number="20261224.1")
        a.name_weekly(self.shelf, THIS, number="20261224.1")
        there = a.put(self.shelf, THIS, "20261224.2")
        self.assertEqual((there["number"], self.now()["number"]), ("20261224.2",) * 2)
        self.assertEqual(self.shelf.open()["number"], "20261224.2")
        self.back()
        self.assertEqual(self.now()["number"], "20261224.1")
        self.assertIsNone(self.shelf.open())
        # each install is followed by a launch that counts for nothing
        said = [c.split()[0] for c in self.now()["calls"] if not c.startswith("apps")]
        self.assertEqual(said, ["app", "launch", "app", "launch"])

    def test_out_and_back_with_a_week_app_without_a_number(self):
        a.name_weekly(self.shelf, THIS, app=self.plain)
        first = self.shelf.weekly()["place"]
        a.put(self.shelf, THIS, "20261224.1")
        self.back()
        self.assertEqual(self.now()["number"], "1")
        self.assertEqual(self.shelf.weekly()["place"], self.now()["place"])      # the new place is the one that counts now
        self.assertNotEqual(self.shelf.weekly()["place"], first)
        self.assertIsNone(self.shelf.open())
        a.put(self.shelf, THIS, "20261224.1")                                   # and the next way out knows it

    def test_somebody_elses_app_is_left_alone(self):
        a.name_weekly(self.shelf, THIS, app=self.plain)
        self.phone(place="BBBBBBBB-0000-0000-0000-000000000002")                 # installed by somebody else: the same number 1
        with self.assertRaisesRegex(a.Phone, "somebody else installed it, nothing is changed"):
            a.put(self.shelf, THIS, "20261224.1")
        self.assertNotIn("app", self.now()["calls"])
        self.assertIsNone(self.shelf.open())
        self.assertEqual(a.settle(self.shelf, THIS), "")                         # the day's list runs as before
        self.assertNotIn("app", self.now()["calls"])

    def test_no_way_out_without_a_way_back(self):
        with self.assertRaisesRegex(a.Phone, "no way back"):
            a.put(self.shelf, THIS, "20261224.1")
        a.name_weekly(self.shelf, THIS, app=self.plain)
        (self.plain / "BenchmarkApp").write_text("another build in the same folder")
        with self.assertRaisesRegex(a.Phone, "is not the week's app any more"):
            a.put(self.shelf, THIS, "20261224.1")
        self.assertNotIn("app", self.now()["calls"])

    def test_an_app_that_is_not_whole_is_not_installed(self):
        a.name_weekly(self.shelf, THIS, app=self.plain)
        (self.tmp / "apps/20261224.1/BenchmarkApp.app/BenchmarkApp").write_text("x")
        with self.assertRaisesRegex(a.Phone, "not as it was built"):
            a.put(self.shelf, THIS, "20261224.1")
        self.assertNotIn("app", self.now()["calls"])

    def test_the_note_is_there_before_the_install(self):
        a.name_weekly(self.shelf, THIS, app=self.plain)
        seen = []
        with mock.patch.object(a, "install", side_effect=lambda *args: seen.append(self.shelf.open()) or (a.installed(THIS), "")):
            with self.assertRaises(a.Phone):
                a.put(self.shelf, THIS, "20261224.1")
        self.assertEqual(seen[0]["number"], "20261224.1")
        self.assertIsNotNone(self.shelf.open())                                  # and it stays: nobody has seen the week's app since


    def test_how_long_each_way_waits_for_a_measurement_of_this_computer(self):
        a.name_weekly(self.shelf, THIS, app=self.plain)
        waits = []
        real = a.host_stage

        def stage(step, size, env):
            waits.append(round(float(env[a.RELEASE_BY]) - time.time()))
            return real(step, size, env=env)
        with mock.patch.object(a, "host_stage", stage):
            a.put(self.shelf, THIS, "20261224.1")
            self.back()
        self.assertEqual(waits, [a.SWAP_WAIT_S, 0])

    def test_the_week_gets_another_app_while_the_note_is_open(self):
        a.name_weekly(self.shelf, THIS, app=self.plain)
        a.put(self.shelf, THIS, "20261224.1")
        a.name_weekly(self.shelf, THIS, number="20261224.2")
        self.assertIsNotNone(self.shelf.open())                                  # it is not on the phone yet
        self.back()
        self.assertEqual((self.now()["number"], self.shelf.open()), ("20261224.2", None))
        a.put(self.shelf, THIS, "20261224.1")
        a.name_weekly(self.shelf, THIS, number="20261224.1")                     # and this one is
        self.assertIsNone(self.shelf.open())

    def test_the_caches_of_other_apps(self):
        files = {"Documents/results/r.json": 1, "tmp/m_1_2_mldrift_program_cache.bin": 10, "tmp/m.xnnpack_cache": 5, "tmp/other.bin": 7,
                 "tmp/litert-v1-20261224.1/m_1_2_mldrift_weight_cache.bin": 20, "tmp/litert-v1-20261224.1/m.xnnpack_cache": 1,
                 "tmp/litert-v2-20261224.2/m.xnnpack_cache": 30}
        names = lambda weekly: {d.path: d.size for d in a.old_caches(files, weekly)}
        self.assertEqual(names({"litert_caches": ""}), {"tmp/litert-v1-20261224.1": 21, "tmp/litert-v2-20261224.2": 30})
        self.assertEqual(names({"litert_caches": "litert-v1-20261224.1"}),
                         {"tmp/m_1_2_mldrift_program_cache.bin": 10, "tmp/m.xnnpack_cache": 5, "tmp/litert-v2-20261224.2": 30})
        self.phone(files=files)
        a.name_weekly(self.shelf, THIS, app=self.plain)
        gone = []
        with mock.patch.object(a.iphone_store, "remove", side_effect=lambda dev, drop, timeout: gone.append((dev, drop.path)) or ""):
            a.drop_old_caches(self.shelf, THIS)
            self.assertEqual(gone, [({"udid": THIS, "app": a.APP}, f"tmp/litert-{n}") for n in ("v1-20261224.1", "v2-20261224.2")])
            gone.clear()
            a.put(self.shelf, THIS, "20261224.1")
            a.drop_old_caches(self.shelf, THIS)                                  # not while another app is on the phone
            self.assertEqual(gone, [])


class Tell(Base):
    """The file from which other programs know the place of the week's app."""

    def setUp(self):
        super().setUp()
        self.told = self.tmp / "out/app/place.txt"
        a.name_weekly(self.shelf, THIS, app=self.plain, tell=self.told)

    def test_only_after_the_week_app(self):
        self.assertFalse(self.told.exists())
        a.put(self.shelf, THIS, "20261224.1")
        a.put(self.shelf, THIS, "20261224.2")
        self.assertFalse(self.told.exists())                                     # never the output of another app
        self.back()
        self.assertIn(f"/Application/{self.now()['place']}/BenchmarkApp.app/", self.told.read_text())
        first = self.told.read_text()
        a.put(self.shelf, THIS, "20261224.1")
        self.assertEqual(self.told.read_text(), first)
        self.back()
        self.assertIn(self.now()["place"], self.told.read_text())                # the newest place, in the same file
        self.assertEqual([p.name for p in self.told.parent.iterdir()], ["place.txt"])

    def test_not_while_the_way_back_fails(self):
        a.put(self.shelf, THIS, "20261224.1")
        self.phone(broken="refused")
        with self.assertRaises(a.Phone):
            self.back()
        self.assertFalse(self.told.exists())

    def test_the_cable_goes_right_after_the_install(self):
        a.put(self.shelf, THIS, "20261224.1")
        self.phone(broken="cut-after")                                           # it is installed, and nobody can ask any more
        with self.assertRaises(a.Phone):
            self.back()
        self.assertFalse(self.told.exists())
        self.phone(broken="")
        self.back()
        self.assertIn(self.now()["place"], self.told.read_text())

    def test_stopped_before_the_file_was_written(self):
        a.put(self.shelf, THIS, "20261224.1")
        with mock.patch.object(a, "tell", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.back()
        self.assertIsNotNone(self.shelf.open())
        n = self.now()["calls"].count("app")
        self.back()                                                              # nothing to install, and the file is written now
        self.assertEqual(self.now()["calls"].count("app"), n)
        self.assertIn(self.now()["place"], self.told.read_text())

    def test_an_output_that_does_not_name_the_place(self):
        a.put(self.shelf, THIS, "20261224.1")
        self.phone(prints="0-0")
        there = self.back()
        self.assertIn("is not written", there["untold"])
        self.assertFalse(self.told.exists())
        self.assertIsNone(self.shelf.open())                                     # the app itself is back

    def test_a_file_that_cannot_be_written_or_holds_something_else(self):
        for name, make in (("its folder is a file", lambda: self.told.parent.parent.mkdir() or self.told.parent.write_text("x")),
                           ("it is a folder", lambda: self.told.parent.unlink() or self.told.mkdir(parents=True))):
            with self.subTest(name):
                make()
                a.put(self.shelf, THIS, "20261224.1")
                self.assertIn("is not written", self.back()["untold"])
                self.assertEqual((self.now()["number"], self.shelf.open()), ("1", None))     # the app is back all the same
        self.told.rmdir()
        self.told.write_bytes(b"\xff\xfe")
        a.put(self.shelf, THIS, "20261224.1")
        self.assertNotIn("untold", self.back())
        self.assertIn(self.now()["place"], self.told.read_text())

    def test_an_app_nobody_installed_since(self):
        self.shelf.write(self.shelf.note, {"began": "x"})
        self.assertNotIn("untold", self.back())
        self.assertFalse(self.told.exists())


class WayBack(Base):
    """Every way the way out can end, and what the next run finds."""

    def setUp(self):
        super().setUp()
        a.name_weekly(self.shelf, THIS, app=self.plain)

    def settled(self):
        said = a.settle(self.shelf, THIS, sleep=lambda s: None)
        return said, self.now()["number"], self.shelf.open()

    def test_the_cable_goes_in_the_middle_of_the_install(self):
        self.phone(broken="cut")
        with self.assertRaises(a.Phone):
            with a.away(self.shelf, THIS, sleep=lambda s: None):
                a.put(self.shelf, THIS, "20261224.1")
        self.assertIsNotNone(self.shelf.open())
        said, _, note = self.settled()                                           # still no cable: no run, and a reason
        self.assertIn("the week's app is not back", said)
        self.assertIsNotNone(note)
        self.phone(broken="", number="20261224.1", place="CCCCCCCC-0000-0000-0000-000000000003")   # the install got through after all
        self.assertEqual(self.settled(), ("", "1", None))

    def test_the_install_took_the_app_away(self):
        self.phone(broken="gone")
        with self.assertRaises(a.Phone):
            a.put(self.shelf, THIS, "20261224.1")
        self.assertEqual(self.settled(), ("", "1", None))

    def test_the_way_back_is_refused(self):
        a.put(self.shelf, THIS, "20261224.1")
        self.phone(broken="refused")
        with self.assertRaisesRegex(a.Phone, "after the install the phone has the app 20261224.1"):
            self.back()
        self.assertEqual(self.now()["calls"].count("app"), 1 + a.TRIES)
        said, number, note = self.settled()
        self.assertIn("is not back", said)
        self.assertEqual(number, "20261224.1")
        self.assertIsNotNone(note)

    def test_the_way_back_works_at_its_third_try(self):
        a.put(self.shelf, THIS, "20261224.1")
        self.phone(broken="refused")
        waits = []
        a.back(self.shelf, THIS, sleep=lambda s: waits.append(s) or (self.phone(broken="") if len(waits) == 2 else None))
        self.assertEqual((waits, self.now()["number"], self.shelf.open()), ([a.PAUSE_S] * 2, "1", None))

    def test_an_error_in_between_brings_it_back(self):
        with self.assertRaises(ZeroDivisionError):
            with a.away(self.shelf, THIS, sleep=lambda s: None):
                a.put(self.shelf, THIS, "20261224.1")
                1 / 0
        self.assertEqual((self.now()["number"], self.shelf.open()), ("1", None))

    def test_cut_between_the_note_and_the_install(self):
        self.shelf.write(self.shelf.note, {"began": "x", "number": "20261224.1"})
        self.assertEqual(self.settled(), ("", "1", None))
        self.assertNotIn("app", self.now()["calls"])                             # it was there all the time: no install

    def test_a_note_that_cannot_be_read_is_an_open_note(self):
        a.put(self.shelf, THIS, "20261224.1")
        self.shelf.note.write_text("{")
        self.assertEqual(self.settled(), ("", "1", None))

    def test_a_process_that_is_killed_leaves_the_note(self):
        self.phone(broken="slow")
        run = subprocess.Popen([sys.executable, "-B", str(SCRIPTS / "iphone_app.py"), "put", "20261224.1", "--device", THIS, "--phone", "p",
                                "--root", str(self.tmp)], env={**os.environ}, stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        for _ in range(200):
            if self.shelf.open() and "app" in self.now()["calls"]:
                break
            time.sleep(0.1)
        run.send_signal(signal.SIGKILL)
        run.wait()
        self.assertEqual(self.shelf.open()["number"], "20261224.1")
        self.phone(broken="")
        self.assertEqual(self.settled(), ("", "1", None))


class Tool(unittest.TestCase):
    """devicectl() itself, with a program of that name."""

    def test_cut_metadata_before_the_run(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"PATH": folder, "FAKE_PHONE": folder + "/phone"}):
            tool = Path(folder) / "xcrun"
            tool.write_text(PHONE)
            tool.chmod(0o755)
            (Path(folder) / "phone").write_text(json.dumps(dict(number="7", calls=[], broken="")))
            code, said = a.devicectl("process", "launch", "--console", "--")
            self.assertEqual(code, 0)
            self.assertEqual(said.splitlines(), METADATA.decode("utf-8", "replace").splitlines() + ["YARDSTICK_RUN_OK run=1"])

    def test_what_comes_back(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"PATH": f"{folder}:/usr/bin:/bin"}):
            self.assertEqual(a.devicectl("x")[0], 127)
            tool = Path(folder) / "xcrun"
            tool.write_text('#!/bin/bash\n[ "$3" != wait ] || exec sleep 5\necho "$@"; echo wrong >&2; exit 7\n')
            tool.chmod(0o755)
            self.assertEqual(a.devicectl("info", 5), (7, "devicectl device info 5\nwrong\n"))
            self.assertEqual(a.devicectl("wait", timeout=0.2)[0], 124)


class Nightly(Base):
    """settle(): what every run asks before its first row."""

    def test_a_computer_that_swaps_no_apps_asks_nothing(self):
        self.assertEqual(a.settle(self.shelf, THIS), "")
        self.assertEqual(self.now()["calls"], [])

    def test_the_week_app_is_there(self):
        self.phone(number="20261224.1")
        a.name_weekly(self.shelf, THIS, number="20261224.1")
        self.assertEqual(a.settle(self.shelf, THIS), "")
        self.assertEqual(self.now()["calls"], ["apps"])

    def test_a_numbered_week_app_goes_back_over_whatever_is_there(self):
        a.name_weekly(self.shelf, THIS, number="20261224.1")
        for number in ("1", "20261224.2", None):
            with self.subTest(number):
                self.phone(number=number, place="DDDDDDDD-0000-0000-0000-000000000004")
                self.assertEqual(a.settle(self.shelf, THIS, sleep=lambda s: None), "")
                self.assertEqual((self.now()["number"], self.shelf.open()), ("20261224.1", None))

    def test_a_numbered_app_without_a_note_is_not_the_week_app_without_a_number(self):
        a.name_weekly(self.shelf, THIS, app=self.plain)
        self.phone(number="20261224.2", place="DDDDDDDD-0000-0000-0000-000000000004")
        self.assertEqual(a.settle(self.shelf, THIS, sleep=lambda s: None), "")
        self.assertEqual((self.now()["number"], self.shelf.open()), ("1", None))

    def test_a_phone_that_does_not_answer_the_first_time(self):
        a.name_weekly(self.shelf, THIS, app=self.plain)
        self.phone(broken="once")
        self.assertEqual(a.settle(self.shelf, THIS), "")
        self.assertEqual(self.now()["calls"].count("app"), 0)

    def test_a_shelf_that_holds_something_else(self):
        self.shelf.write(self.shelf.path, [1])
        self.assertIn("nobody has named the week's app", a.settle(self.shelf, THIS, sleep=lambda s: None))

    def test_a_phone_that_does_not_answer_starts_no_run(self):
        a.name_weekly(self.shelf, THIS, number="20261224.1")
        self.phone(broken="cable")
        self.assertIn("does not say which app it has", a.settle(self.shelf, THIS))

    def test_commands(self):
        def main(*args):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                return a.main([*args, "--device", THIS, "--phone", "p", "--root", str(self.tmp)]), out.getvalue()
        self.assertEqual(main("weekly", "--app", str(self.plain))[0], 0)
        self.assertTrue(json.loads(main("state")[1])["is_weekly"])
        self.assertEqual(main("put", "20261224.1")[0], 0)
        self.assertFalse(json.loads(main("state")[1])["is_weekly"])
        self.assertEqual(main("settle")[0], 0)
        self.phone(files={"Documents/results/r.json": 1, "tmp/litert-v2-20261224.2/m.xnnpack_cache": 30})
        with mock.patch.object(a.iphone_store, "remove", side_effect=lambda dev, drop, timeout: gone.append(drop.path) or ""):
            gone = []
            self.assertEqual((main("tidy")[0], gone), (0, ["tmp/litert-v2-20261224.2"]))
        self.assertEqual(self.now()["number"], "1")
        self.assertEqual(main("put", "20261224.9")[0], 1)
        self.phone(broken="cable")
        with mock.patch.object(a, "PAUSE_S", 0):
            self.assertEqual(main("back")[0], 1)

    def test_a_person_need_not_know_the_udid(self):
        self.phone(number="20261224.1")
        a.name_weekly(self.shelf, THIS, number="20261224.1")
        asked = []
        with mock.patch.object(a.device_ids, "load", lambda: {"p": {"udid": THIS}}), contextlib.redirect_stdout(io.StringIO()):
            with mock.patch.object(a, "installed", side_effect=lambda device, app: asked.append(device) or {"number": "20261224.1", "place": "x"}):
                self.assertEqual(a.main(["back", "--phone", "p", "--root", str(self.tmp)]), 0)
            self.assertEqual(set(asked), {THIS})
            with self.assertRaises(SystemExit):
                a.main(["back", "--phone", "q", "--root", str(self.tmp)])


if __name__ == "__main__":
    unittest.main()

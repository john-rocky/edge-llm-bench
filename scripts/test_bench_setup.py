"""./bench setup, the choice of the Mac program, the gtimeout stand-in and the small clone.

No network, no Mac program and no phone: a stand-in release index with archives made here, a stand-in yardstick (a shell
script), a stand-in adb (a folder is the phone) and local git repositories.
"""
import argparse
import contextlib
import csv
import email.message
import fcntl
import hashlib
import http.client
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import bench_common
import bench_setup
import build_summary
import compare
import compare_screen
import doctor
import linux_engines
import mac_program
import pin_bump
import render_dashboard
import run_linux_cpu

REPO = Path(__file__).resolve().parents[1]
MLX = "a" * 40
YARDSTICK = '#!/bin/sh\necho "yardstick flavor=mac-release harness=stand-in"\n'
ADB = '''#!/usr/bin/env python3
"""adb for the tests: $FAKE_PHONES/<serial>/ is a phone, its state in <serial>/state, its files below <serial>/root."""
import os, re, shutil, subprocess, sys
phones, args = os.environ["FAKE_PHONES"], sys.argv[1:]
if args == ["devices"]:
    print("List of devices attached")
    for name in sorted(os.listdir(phones)):
        print(name + "\\t" + open(os.path.join(phones, name, "state")).read())
    sys.exit(0)
assert args[0] == "-s", args
phone, args = os.path.join(phones, args[1]), args[2:]
root = os.path.join(phone, "root")
real = lambda text: text.replace("/data/local/tmp", root)
if args[0] == "shell":
    command = " ".join(args[1:])
    if command.startswith("getprop "):
        print(open(os.path.join(phone, command.split()[1])).read())
        sys.exit(0)
    sys.exit(subprocess.call(["bash", "-c", real(command)]))
assert args[0] == "push", args
for source in args[1:-1]:
    target = os.path.join(real(args[-1]), os.path.basename(source)) if args[-1].endswith("/") else real(args[-1])
    if os.environ.get("FAKE_CUT") == os.path.basename(source):
        open(target, "wb").write(open(source, "rb").read()[:3])
    else:
        shutil.copyfile(source, target)
    with open(os.path.join(phone, "pushed"), "a") as log:
        log.write(os.path.basename(source) + "\\n")
'''


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def packed(top, files, modes=()):
    """A .tar.gz with the files below the folder `top`."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        folder = tarfile.TarInfo(top)
        folder.type, folder.mode = tarfile.DIRTYPE, 0o755
        tar.addfile(folder)
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size, info.mode = len(data), 0o755 if name in modes else 0o644
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


class Response(io.BytesIO):
    """A server's answer; `cut` ends it early the way a lost connection does, or raises."""

    def __init__(self, body, cut=None):
        super().__init__(body if cut is None else body[:len(body) // 2])
        self.headers = email.message.Message()
        self.headers["Content-Length"] = str(len(body))
        self.error = cut if isinstance(cut, Exception) else None

    def read(self, size=-1):
        data = super().read(size)
        if not data and self.error:
            raise self.error
        return data


class SetupCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name).resolve()
        self.root = self.work / "checkout"
        for folder in ("releases", "android/scripts", "ops/dashboard-v1"):
            (self.root / folder).mkdir(parents=True)
        self.server, self.asked = {}, []
        self.index = {"schema": 1, "latest": {"macos-arm64": {}, "android-arm64": {}}, "releases": []}
        self.lock = {"arms": {"litert-lm": {"mac": {"tag": "v2.1.0"}}, "llama.cpp": {"tag": "b200"},
                              "mlx-swift-lm": {"mac": {"revision": MLX}}}}
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.work / "home"), "BENCH_LOCK_DIR": str(self.work),
                    "EDGE_LLM_BENCH_DEVICE_IDS": str(self.work / "config/device_ids.json")}
        for patched in (patch.dict(os.environ, self.env, clear=True), patch.object(pin_bump, "urlopen", self.urlopen)):
            patched.start()
            self.addCleanup(patched.stop)

    def urlopen(self, url, timeout=None):
        self.asked.append(url)
        answer = self.server[url]
        if isinstance(answer, Exception):
            raise answer
        return Response(answer) if isinstance(answer, bytes) else answer

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def publish(self, platform, version, variant, tag, name, body, engines, digest=None):
        self.index["latest"].setdefault(platform, {}).setdefault(version, {})[variant] = {"tag": tag, "archives": [name]}
        self.index["releases"].append({
            "tag": tag, "platform": platform, "prerelease": False, "engines": engines,
            "archives": [{"name": name, "bytes": len(body), "sha256": digest or sha256(body), "default": True}]})
        self.server[pin_bump.release_url(tag, name)] = body

    def run_setup(self, call, *args, **options):
        """(exit code, stdout, stderr) of bench_setup.main with the fixture checkout as its root."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                patch.object(bench_setup, call, lambda **given: self.real[call](root=self.root, **given)):
            code = bench_setup.main(list(args))
        return code, out.getvalue(), err.getvalue()

    real = {"setup_mac": bench_setup.setup_mac, "setup_android": bench_setup.setup_android}

    def assert_stops(self, result, *words):
        """One line that says what to do, exit code 2."""
        code, _, err = result
        self.assertEqual(code, 2, result)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertTrue(err.startswith("setup: "), err)
        for word in words:
            self.assertIn(word, err)


class MacTest(SetupCase):
    def setUp(self):
        super().setUp()
        self.publish_program("v2.1.0", "one", llama="b100")
        real_check = patch.object(bench_setup, "check_mac")
        real_check.start()
        self.addCleanup(real_check.stop)

    def publish_program(self, version, name, llama="b200", yardstick=YARDSTICK, damage=False, digest=None):
        pins = {"litert-lm": {"version": version}, "llama.cpp": {"version": llama}, "mlx-swift": {"version": MLX}}
        files = {"yardstick": yardstick.encode(), "engine-pins.json": json.dumps(pins).encode(),
                 "Frameworks/llama": b"engine"}
        listed = {**files, "Frameworks/llama": b"other"} if damage else files
        files["BUNDLE.sha256"] = "".join(f"{sha256(data)}  ./{file}\n" for file, data in listed.items()).encode()
        body = packed(name, files, modes=("yardstick",))
        self.publish("macos-arm64", version, "standard", f"macos-{name}", f"{name}.tar.gz", body,
                     {"litert-lm": {"version": version}, "llama.cpp": {"version": llama},
                      "mlx-swift": {"version": "0.33.0"}, "coreai-models": {"commit": "c"}}, digest)
        self.write("releases/index.json", self.index)
        self.write("environment.lock.json", self.lock)
        self.folder = self.root / ".build/downloaded" / name
        self.url = pin_bump.release_url(f"macos-{name}", f"{name}.tar.gz")

    def setup_mac(self):
        return self.run_setup("setup_mac", "mac")

    def nothing_there(self):
        self.assertFalse(self.folder.exists())
        self.assertEqual(sorted(p.name for p in self.folder.parent.glob("*")), [".setup.lock"])

    def test_first_and_second_call(self):
        code, out, err = self.setup_mac()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("It has LiteRT-LM v2.1.0, llama.cpp b100, MLX Swift 0.33.0, Core AI. Folder: "
                      ".build/downloaded/one", out)
        self.assertIn("flavor=mac-release", out)
        self.assertIn("This checkout expects llama.cpp b200. The records name the versions that ran.", out)
        self.assertIn("./bench compare Qwen/Qwen3-0.6B --set w4 --fetch", out)
        self.assertTrue(os.access(self.folder / "yardstick", os.X_OK))
        self.assertEqual(sorted(p.name for p in self.folder.parent.iterdir()), [".setup.lock", "one"])
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.folder.rglob("*") if p.is_file()}
        code, out, err = self.setup_mac()
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Already here, nothing downloaded.", out)
        self.assertEqual(self.asked, [self.url])
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.folder.rglob("*") if p.is_file()})

    def test_same_versions_say_nothing(self):
        self.publish_program("v2.1.0", "same")
        code, out, _ = self.setup_mac()
        self.assertEqual(code, 0)
        self.assertNotIn("This checkout expects", out)

    def test_wrong_hash(self):
        self.publish_program("v2.1.0", "changed", digest="0" * 64)
        self.assert_stops(self.setup_mac(), "SHA-256 differs", "./bench setup mac again", "git pull")
        self.nothing_there()

    def test_half_a_download(self):
        body = self.server[self.url]
        self.server[self.url] = Response(body, cut=True)
        self.assert_stops(self.setup_mac(), f"stopped after {len(body) // 2} of {len(body)} bytes",
                          "./bench setup mac again")
        self.nothing_there()
        self.server[self.url] = Response(body, cut=ConnectionResetError(54, "Connection reset by peer"))
        self.assert_stops(self.setup_mac(), "Connection reset by peer", "check the network")
        self.nothing_there()
        # what a killed setup leaves is removed by the next one
        left = self.folder.parent / ".setup-killed"
        left.mkdir()
        (left / "one.tar.gz").write_bytes(body[:10])
        self.assertIsNone(mac_program.find(self.root, {}))
        self.server[self.url] = body
        self.assertEqual(self.setup_mac()[0], 0)
        self.assertFalse(left.exists())

    def test_no_network(self):
        for error, words in (
                (URLError(OSError(8, "nodename nor servname provided")), ("nodename", "check the network")),
                (URLError(ssl.SSLCertVerificationError(1, "certificate verify failed")),
                 ("/usr/bin/python3 ./bench setup mac",)),
                (HTTPError(self.url, 404, "Not Found", None, None), ("404", "git pull")),
                (HTTPError(self.url, 503, "Unavailable", None, None), ("503", "in a few minutes")),
                (TimeoutError("timed out"), ("timed out", "check the network"))):
            with self.subTest(error=error):
                self.server[self.url] = error
                with patch.object(sys, "platform", "darwin"):
                    self.assert_stops(self.setup_mac(), *words)
                self.nothing_there()
        error = URLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))
        with patch.object(sys, "platform", "linux"):
            self.assertIn("sudo apt install ca-certificates), then run ./bench setup again.", bench_setup.network_reason(error, "a.whl", "./bench setup"))

    def test_no_disk(self):
        with patch.object(shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10, 10, 0)):
            self.assert_stops(self.setup_mac(), "free some space", "./bench setup mac again")
        self.assertEqual(self.asked, [])
        self.nothing_there()
        with patch.object(shutil, "copyfileobj", side_effect=OSError(28, "No space left on device")):
            self.assert_stops(self.setup_mac(), "The disk is full", "./bench setup mac again")
        self.nothing_there()

    def test_two_at_once(self):
        self.folder.parent.mkdir(parents=True)
        with (self.folder.parent / ".setup.lock").open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assert_stops(self.setup_mac(), "Another ./bench setup is running")

    def test_a_setup_that_ended_a_moment_ago(self):
        """The folder appears between the first look and the lock: it is taken, not written over."""
        real, elsewhere = bench_setup.staging, self.work / "first"
        self.setup_mac()
        self.folder.rename(elsewhere)
        asked = len(self.asked)

        @contextlib.contextmanager
        def staging(parent):
            elsewhere.rename(self.folder)
            with real(parent) as stage:
                yield stage
        with patch.object(bench_setup, "staging", staging):
            code, out, err = self.setup_mac()
        self.assertEqual((code, err, len(self.asked)), (0, "", asked))
        self.assertIn("Already here, nothing downloaded.", out)
        self.assertEqual(sorted(p.name for p in self.folder.parent.glob("*")), [".setup.lock", "one"])

    def test_archive_members_that_are_refused(self):
        """A path outside the folder, a link, a device: nothing is written, whatever the archive's checksum says."""
        def member(name, kind=tarfile.REGTYPE, link=""):
            out = io.BytesIO()
            with tarfile.open(fileobj=out, mode="w:gz") as tar:
                info = tarfile.TarInfo(name)
                info.type, info.linkname, info.size = kind, link, 4 if kind == tarfile.REGTYPE else 0
                tar.addfile(info, io.BytesIO(b"evil"))
            return out.getvalue()
        outside = self.work / "evil"
        bodies = {"a path that leaves the folder": member("bad/../../../../../evil"),
                  "an absolute path": member(str(outside)),
                  "a symbolic link": member("bad/yardstick", tarfile.SYMTYPE, "/bin/sh"),
                  "a hard link": member("bad/yardstick", tarfile.LNKTYPE, "/bin/sh"),
                  "a named pipe": member("bad/yardstick", tarfile.FIFOTYPE)}
        for number, (what, body) in enumerate(bodies.items()):
            with self.subTest(what):
                name = f"bad{number}"
                self.index["releases"].clear()
                self.publish("macos-arm64", "v2.1.0", "standard", f"macos-{name}", f"{name}.tar.gz", body, {})
                self.write("releases/index.json", self.index)
                self.folder = self.root / ".build/downloaded" / name
                self.assert_stops(self.setup_mac(), "unexpected member")
                self.nothing_there()
                self.assertFalse(outside.exists())

    def test_ctrl_c_ends_in_one_line(self):
        """`bench` and bench_setup.py both get the terminal's Ctrl-C; one of them speaks."""
        started = self.work / "started"
        shutil.copy2(REPO / "bench", self.root / "bench")
        (self.root / "scripts").mkdir(exist_ok=True)
        # the real program from its start to its end, with a download that never ends
        (self.root / "scripts/bench_setup.py").write_text(f"""import pathlib, sys, time
sys.path.insert(0, {str(REPO / "scripts")!r})
import bench_setup
def setup_mac():
    with bench_setup.staging(pathlib.Path({str(self.work / "downloaded")!r})):
        pathlib.Path({str(started)!r}).touch()
        time.sleep(300)
bench_setup.setup_mac = setup_mac
sys.exit(bench_setup.main())
""")
        # default_int_handler: under a test runner in the background the signal would be ignored from the start
        run = subprocess.Popen([sys.executable, str(self.root / "bench"), "setup", "mac"], stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, start_new_session=True,
                               preexec_fn=lambda: signal.signal(signal.SIGINT, signal.default_int_handler))
        deadline = time.monotonic() + 120
        while not started.exists() and run.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        os.killpg(run.pid, signal.SIGINT)
        out = run.communicate(timeout=120)[0]
        self.assertEqual((run.returncode, out),
                         (130, "\nsetup: stopped. Run ./bench setup mac again to start over.\n"))
        self.assertEqual([p.name for p in (self.work / "downloaded").iterdir()], [".setup.lock"])

    def test_damaged_folder_is_not_written_over(self):
        self.setup_mac()
        (self.folder / "Frameworks/llama").write_bytes(b"half")
        self.assert_stops(self.setup_mac(), ".build/downloaded/one is damaged (./Frameworks/llama)", "delete that folder")
        self.assertEqual((self.folder / "Frameworks/llama").read_bytes(), b"half")

    def test_archive_that_differs_from_its_own_list(self):
        self.publish_program("v2.1.0", "odd", damage=True)
        self.assert_stops(self.setup_mac(), "does not match its own list", "issues")
        self.nothing_there()

    def test_program_that_does_not_start(self):
        self.publish_program("v2.1.0", "dead", yardstick="#!/bin/sh\necho 'dyld: missing library' >&2\nexit 6\n")
        self.assert_stops(self.setup_mac(), "does not start", "dyld: missing library", "issues")

    def test_pin_without_a_published_program(self):
        self.lock["arms"]["litert-lm"]["mac"]["tag"] = "v2.2.0"
        self.publish_program("v2.0.0", "older")
        self.publish_program("v3.0.0", "newer")
        code, out, _ = self.setup_mac()
        self.assertEqual(code, 0)
        self.assertIn("No Mac program for LiteRT-LM v2.2.0 is published yet: taking v2.1.0", out)
        self.assertIn("This checkout expects LiteRT-LM v2.2.0, llama.cpp b200.", out)
        self.lock["arms"]["litert-lm"]["mac"]["tag"] = "v1.0.0"
        self.write("environment.lock.json", self.lock)
        self.assert_stops(self.setup_mac(), "names no Mac program for LiteRT-LM v1.0.0")

    def test_default_archive_of_several(self):
        rows = self.index["releases"][0]["archives"]
        rows.insert(0, {**rows[0], "name": "other.tar.gz", "default": False})
        self.index["latest"]["macos-arm64"]["v2.1.0"]["standard"]["archives"].insert(0, "other.tar.gz")
        self.write("releases/index.json", self.index)
        self.assertEqual(mac_program.released_archive(self.root)[2]["name"], "one.tar.gz")

    def test_an_earlier_program_stays_and_is_named(self):
        self.setup_mac()
        first = self.folder
        self.publish_program("v2.1.0", "two")
        self.assertEqual(mac_program.find(self.root, {}).path.parent, first)  # until the new one is set up
        code, out, _ = self.setup_mac()
        self.assertEqual(code, 0)
        self.assertIn("An earlier program is still in .build/downloaded/one", out)
        self.assertEqual(mac_program.find(self.root, {}).path.parent, self.folder)

    def own_build(self, base=None):
        path = (base or self.root / ".build/dd-mac") / "Build/Products/Release/yardstick"
        path.parent.mkdir(parents=True)
        path.write_text(YARDSTICK)
        path.chmod(0o755)
        return path

    def vendored(self, checkout, version):
        """The versions a checkout's bootstrap.sh stamped last -> their file."""
        pins = checkout / "ios/BenchmarkApp/Vendored/engine-pins.json"
        pins.parent.mkdir(parents=True, exist_ok=True)
        pins.write_text(json.dumps({"litert-lm": {"version": version}}))
        (checkout / "environment.lock.json").touch()
        return pins

    def test_another_checkouts_build_keeps_its_versions(self):
        self.vendored(self.root, "v-ours")
        self.own_build()
        other = self.work / "other"
        theirs = self.own_build(other / ".build/dd-mac")
        pins = self.vendored(other, "v-theirs")
        for env in ({"YS_BIN": str(theirs)}, {"DD_MAC": str(other / ".build/dd-mac")}):
            with self.subTest(env=list(env)):
                found = mac_program.find(self.root, env)
                self.assertEqual((found.path, found.pins), (theirs, pins))
                self.assertEqual(mac_program.versions(found.pins), {"litert-lm": "v-theirs"})
        # a link to the other checkout's build is that build
        (self.root / ".build/dd-linked").symlink_to(other / ".build/dd-mac")
        self.assertEqual(mac_program.find(self.root, {"DD_MAC": str(self.root / ".build/dd-linked")}).pins, pins)

    def test_a_build_without_versions_names_none(self):
        self.vendored(self.root, "v-ours")
        alone = self.own_build(self.work / "dd")
        for env in ({"YS_BIN": str(alone)}, {"DD_MAC": str(self.work / "dd")}):
            found = mac_program.find(self.root, env)
            self.assertEqual((found.path, found.pins, mac_program.versions(found.pins)), (alone, None, {}))
        self.assertEqual(mac_program.runner_env(mac_program.find(self.root, {"YS_BIN": str(alone)})), [f"YS_BIN={alone}"])
        self.assertEqual(self.doctor(YS_BIN=str(alone))["engine versions"],
                         ("WARN", f"no engine-pins.json belongs to {alone} — the records will name no engine version"))

    def test_new_engines_without_a_new_build(self):
        """build_yardstick_mac.sh with a stand-in Xcode: the program keeps the versions it was built with."""
        script = self.root / "scripts/build_yardstick_mac.sh"
        script.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / "scripts/build_yardstick_mac.sh", script)
        app = self.root / "ios/BenchmarkApp"
        for name in ("llama.xcframework", "LiteRT-LM"):
            (app / "Vendored" / name).mkdir(parents=True)
        (app / "project.yml").write_text("targets:\n  yardstick:\n    type: tool\n")
        tools = self.work / "xcode"
        tools.mkdir()
        (tools / "xcodegen").write_text("#!/bin/sh\n")
        (tools / "xcodebuild").write_text(
            '#!/bin/bash\n[ -z "$FAKE_FAIL" ] || { echo "BUILD FAILED"; exit 65; }\n'
            'while [ $# -gt 0 ]; do [ "$1" = -derivedDataPath ] && dd="$2"; shift; done\n'
            'mkdir -p "$dd/Build/Products/Release"; cp "$FAKE_PROGRAM" "$dd/Build/Products/Release/yardstick"\n'
            'chmod 755 "$dd/Build/Products/Release/yardstick"; echo "** BUILD SUCCEEDED **"\n')
        for tool in tools.iterdir():
            tool.chmod(0o755)
        program = self.work / "program"
        program.write_text(YARDSTICK)

        def build(**env):
            return subprocess.run(["bash", str(script)], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env={**os.environ, "PATH": f"{tools}:{os.environ['PATH']}",
                                       "FAKE_PROGRAM": str(program), **env})

        def versions():
            return mac_program.versions(mac_program.find(self.root, {}).pins)
        self.vendored(self.root, "v-old")
        engine = app / "Vendored/LiteRT-LM/swift/Engine.swift"      # a method that one of our patches makes public
        for text in (None, "  func initializeForBenchmark(prefillTokens: Int"):
            if text:
                engine.parent.mkdir()
                engine.write_text(text)
            built = build()
            self.assertEqual((built.returncode, built.stdout), (1, ""))
            self.assertEqual(built.stderr, "Vendored/LiteRT-LM is without patches/litert-lm-swift-engine-benchmark-public.patch"
                                           " — run ios/BenchmarkApp/scripts/bootstrap.sh first\n")
        engine.write_text("  public func initializeForBenchmark(prefillTokens: Int")
        resolved = app / "BenchmarkApp.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
        resolved.parent.mkdir(parents=True)
        resolved.write_text('{"pins": []}')
        built = build()
        self.assertEqual(built.returncode, 0, built.stderr)
        self.assertEqual(built.stdout.splitlines()[-1], str(self.root / ".build/dd-mac/Build/Products/Release/yardstick"))
        self.assertEqual(versions(), {"litert-lm": "v-old"})
        beside = self.root / ".build/dd-mac/Build/Products/Release/Package.resolved"  # which mlx-swift it was built with
        self.assertEqual(beside.read_text(), '{"pins": []}')
        self.vendored(self.root, "v-new")
        self.assertEqual(versions(), {"litert-lm": "v-old"})
        self.assertEqual(build(FAKE_FAIL="1").returncode, 1)
        self.assertEqual(versions(), {"litert-lm": "v-old"})  # the program there is still the old one
        self.assertEqual(build().returncode, 0)
        self.assertEqual(versions(), {"litert-lm": "v-new"})

    def test_order_and_versions(self):
        own_pins = self.vendored(self.root, "v2.1.0")
        self.assertIsNone(mac_program.find(self.root, {}))
        self.assertEqual(mac_program.runner_env(None), [])
        self.setup_mac()
        released = self.folder / "yardstick"
        found = mac_program.find(self.root, {})
        self.assertEqual(found, (released, self.folder / "engine-pins.json", "release"))
        self.assertEqual(mac_program.runner_env(found), [f"YS_BIN={released}",
                                                         f"BENCH_ENGINE_PINS_FILE={self.folder / 'engine-pins.json'}"])
        own = self.own_build()
        self.assertEqual(mac_program.find(self.root, {}), (own, own_pins, "own build"))
        self.assertEqual(mac_program.runner_env(mac_program.find(self.root, {})), [])
        self.assertIn(f"The build of this checkout goes before it: {own}", self.setup_mac()[1])
        # $YS_BIN goes first, and a released program keeps its own versions there too
        self.assertEqual(mac_program.find(self.root, {"YS_BIN": str(released)}),
                         (released, self.folder / "engine-pins.json", "YS_BIN"))
        self.assertEqual(mac_program.find(self.root, {"YS_BIN": str(own)}), (own, own_pins, "YS_BIN"))
        self.assertEqual(mac_program.find(self.root, {"YS_BIN": str(own), "BENCH_ENGINE_PINS_FILE": "/given"}).pins,
                         Path("/given"))
        other = self.own_build(self.work / "dd")
        self.assertEqual(mac_program.find(self.root, {"DD_MAC": str(self.work / "dd")}).path, other)
        with self.assertRaisesRegex(ValueError, "YS_BIN names no file: /not/there"):
            mac_program.find(self.root, {"YS_BIN": "/not/there"})

    def test_versions_line(self):
        self.assertEqual(mac_program.engines_line({"litert-lm": "v2.1.0", "llama.cpp": "b200", "mlx-swift": MLX}, self.root),
                         "LiteRT-LM v2.1.0, llama.cpp b200, mlx-swift-lm aaaaaaaaa.")
        self.assertEqual(mac_program.engines_line({"litert-lm": "v2.1.0", "llama.cpp": "b100", "mlx-swift": None}, self.root),
                         "LiteRT-LM v2.1.0, llama.cpp b100. This checkout expects llama.cpp b200.")
        self.assertEqual(mac_program.engines_line({}, self.root), "not named.")

    def test_compare_runs_the_same_program(self):
        paths = [self.work / name for name in ("plan", "raw", "summary")]
        with patch.object(compare, "ROOT", self.root):
            with self.assertRaisesRegex(ValueError, "run ./bench setup mac, then this command again"):
                compare.yardstick()
            self.assertFalse([word for word in compare.run_command("c", *paths) if word.startswith("YS_BIN=")])
            self.setup_mac()
            self.assertEqual(compare.yardstick().path, self.folder / "yardstick")
            command = compare.run_command("c", *paths)
            self.assertEqual(command[:3], ["env", f"YS_BIN={self.folder / 'yardstick'}",
                                           f"BENCH_ENGINE_PINS_FILE={self.folder / 'engine-pins.json'}"])
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                compare.print_mac_engines([({"runtime": "llama.cpp", "engine_version": "b100"}, {}),
                                           ({"runtime": "mlx-swift", "engine_version": ""}, {})])
                compare.print_mac_engines([({"runtime": "mlx-swift", "engine_version": ""}, {})])
                compare.print_mac_engines([])
        self.assertEqual(out.getvalue(), "Engines: llama.cpp b100. This checkout expects llama.cpp b200.\n"
                                         "Engines: not named.\n")

    def test_a_model_download_that_stops(self):
        file = {"ref": "org/model/m.gguf", "repo": "org/model", "file": "m.gguf", "bytes": 5_000_000}
        args = argparse.Namespace(model="org/model", set="w4", device=compare.this_computer(), private=False, now=False, quick=False, file=[])
        again = r"\./bench compare org/model --set w4 --fetch again"
        for error, words in ((URLError(OSError(8, "nodename nor servname provided")), "nodename.*check the network"),
                             (http.client.IncompleteRead(b""), "IncompleteRead.*check the network"),
                             (HTTPError("u", 503, "Unavailable", None, io.BytesIO()), "answered 503"),
                             (OSError(28, "No space left on device"), "The disk is full")):
            with self.subTest(error=error), patch.object(compare, "missing_models", return_value=[file]), \
                    patch.object(compare, "anchor_file"), patch.object(compare, "fetch_published", side_effect=error), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaisesRegex(ValueError, f"{words}.*{again}"):
                    compare.fetch_missing([file], args, compare_screen.Screen())

    def test_the_shell_runner_takes_the_same_program_and_its_versions(self):
        for name in ("lib/matrix_common.sh", "lib/stand-in/gtimeout", "mac_program.py"):
            (self.root / "scripts" / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / "scripts" / name, self.root / "scripts" / name)
        # the runner up to its command line, then what it found
        definitions, command = (REPO / "scripts/bench_matrix_mac.sh").read_text().split('\ncase "${1:-}" in\n')
        self.assertIn("cmd_run", command)
        probe = self.root / "scripts/probe.sh"
        probe.write_text(definitions + '\nprintf "%s\\n" "$YS" "$BENCH_ENGINE_PINS_FILE" "$(command -v gtimeout)"\n'
                         '[ -z "${CHECK:-}" ] || check_binary\n')
        self.setup_mac()

        def runner(**env):
            return subprocess.run(["bash", str(probe)], env={**os.environ, **env}, text=True, stdout=subprocess.PIPE,
                                  check=True).stdout.splitlines()
        released, pins = self.folder / "yardstick", self.folder / "engine-pins.json"
        got = runner()
        self.assertEqual(got[:2], [str(released), str(pins)])
        self.assertTrue(got[2].endswith("gtimeout"), got)
        self.assertEqual(runner(BENCH_ENGINE_PINS_FILE="/given")[:2], [str(released), "/given"])
        own = self.own_build()
        own_pins = self.vendored(self.root, "v2.1.0")
        self.assertEqual(runner()[:2], [str(own), str(own_pins)])
        # another checkout's build brings its own versions, and one that lies in no checkout brings none
        other, says_so = self.work / "other", "No engine-pins.json belongs to this program"
        theirs, their_pins = self.own_build(other / ".build/dd-mac"), self.vendored(other, "v-theirs")
        alone = self.own_build(self.work / "dd")
        for env in ({"YS_BIN": str(theirs)}, {"DD_MAC": str(other / ".build/dd-mac")}):
            got = runner(CHECK="1", **env)
            self.assertEqual(got[:2], [str(theirs), str(their_pins)])
            self.assertNotIn(says_so, "\n".join(got))
        for env in ({"YS_BIN": str(alone)}, {"DD_MAC": str(self.work / "dd")}):
            got = runner(CHECK="1", **env)
            self.assertEqual(got[:2], [str(alone), ""])
            self.assertIn(says_so, got[-1])
        self.assertEqual(runner(YS_BIN=str(released))[:2], [str(released), str(pins)])
        self.assertEqual(runner(YS_BIN="/not/there")[0], "/not/there")  # check_binary then names it

    def doctor(self, **env):
        found = []
        with patch.object(doctor, "_RESULTS", found), patch.object(doctor, "ROOT", str(self.root)), \
                patch.dict(os.environ, env):
            doctor.check_mac(True)
        return {name: (status, detail) for status, name, detail in found}

    def test_doctor(self):
        found = self.doctor()
        self.assertEqual(found["mac yardstick"], ("FAIL", "no benchmark program here yet — run ./bench setup mac"))
        self.assertEqual(found["build tools"][0], "SKIP")
        self.setup_mac()
        found = self.doctor()
        self.assertEqual(found["mac yardstick"], ("OK", ".build/downloaded/one/yardstick (release)"))
        self.assertEqual(found["engine versions"][0], "WARN")
        self.assertIn("llama.cpp b100", found["engine versions"][1])
        self.assertIn("This checkout expects llama.cpp b200.", found["engine versions"][1])
        self.assertNotIn("FAIL", [status for status, _ in found.values()])
        self.publish_program("v2.1.0", "two")
        self.assertIn("./bench setup mac", self.doctor()["newer program"][1])
        self.assertEqual(self.doctor(YS_BIN="/not/there")["mac yardstick"][0], "FAIL")


class CtrlCTest(unittest.TestCase):
    """How ./bench ends when a program it waits for is stopped, or has nothing to run."""
    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader("bench_front", str(REPO / "bench"))
        cls.bench = importlib.util.module_from_spec(importlib.util.spec_from_loader("bench_front", loader))
        loader.exec_module(cls.bench)

    def setUp(self):
        # a test run that was started in the background ignores SIGINT: these tests are about a terminal
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))

    def stop(self, program):
        """(the exit code bench ends with, its own lines) when a program runs under call()."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as end:
            self.bench.call([sys.executable, "-c", "import os, signal, sys, time\n" + program])
        return end.exception.code, err.getvalue()

    def test_a_cells_file_that_is_not_there_is_one_line(self):
        for words in (["matrix", "matrices/no-such.cells"],
                      ["regress", "matrices/no-such.cells", "--engine", "litert-lm", "--baseline", "engine:v0.1"]):
            done = subprocess.run([sys.executable, str(REPO / "bench"), *words], capture_output=True, text=True)
            self.assertEqual((done.returncode, done.stdout, done.stderr),
                             (2, "", "error: there is no file matrices/no-such.cells; nothing was run\n"))

    @unittest.skipIf(sys.platform == "darwin", "a Mac runs this list")
    def test_a_list_for_an_iphone_on_another_computer_than_a_mac(self):
        cells = str(REPO / "matrices/apple-warm-matrix.cells")
        done = subprocess.run([sys.executable, str(REPO / "bench"), "matrix", cells], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr),
                         (2, f"error: {cells} has rows for an iPhone only, and an iPhone is measured from a Mac; nothing was run\n"))

    def test_a_shell_runner_ends_after_the_row_it_measures(self):
        """The engine runs under gtimeout, in a process group of its own, so the terminal's Ctrl-C does not reach it."""
        with tempfile.TemporaryDirectory() as folder:
            scripts = Path(folder) / "scripts"
            for name in ("lib/matrix_common.sh", "lib/stand-in/gtimeout", "mac_program.py"):
                (scripts / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(REPO / "scripts" / name, scripts / name)
            # the real runner's definitions and command line, with three rows of one second in place of its cmd_run
            definitions, command = (REPO / "scripts/bench_matrix_mac.sh").read_text().split('\ncase "${1:-}" in\n')
            rows, probe = Path(folder) / "rows", scripts / "probe.sh"
            # the engine writes its row once it runs, so that the stop comes while it runs
            engine = """gtimeout 30 sh -c 'echo "$0" >> "$1"; sleep 1' "$row" "$1\""""
            probe.write_text(definitions + '\ncmd_run(){ for row in 1 2 3; do ' + engine + '; done; }'
                             '\ncase "${1:-}" in\n' + command)
            probe.chmod(0o755)
            front = ("import importlib.machinery as m, sys; "
                     f"bench = m.SourceFileLoader('front', {str(REPO / 'bench')!r}).load_module(); "
                     f"sys.exit(bench.call([{str(probe)!r}, 'run', {str(rows)!r}]))")
            run = subprocess.Popen([sys.executable, "-c", front], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, start_new_session=True,
                                   preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
            end = time.monotonic() + 60
            while not rows.exists() and run.poll() is None and time.monotonic() < end:
                time.sleep(0.05)
            os.killpg(run.pid, signal.SIGINT)  # what a terminal does at Ctrl-C
            _, err = run.communicate(timeout=60)
            self.assertEqual((run.returncode, rows.read_text()), (130, "1\n"), err)
            self.assertEqual(err.splitlines()[-1], self.bench.STOPPED)

    def test_a_start_that_ignores_it_hands_that_on(self):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        program = [sys.executable, "-c", "import signal, sys; sys.exit(signal.getsignal(signal.SIGINT) != signal.SIG_IGN)"]
        self.assertEqual(self.bench.call(program), 0)

    def test_a_program_that_dies_of_it(self):
        program = "signal.signal(signal.SIGINT, signal.SIG_DFL)\nos.kill(os.getpid(), signal.SIGINT)\ntime.sleep(5)"
        self.assertEqual(self.stop(program), (130, self.bench.STOPPED + "\n"))

    def test_a_program_that_puts_things_back_is_waited_for(self):
        with tempfile.TemporaryDirectory() as folder:
            done = Path(folder) / "done"
            program = f"os.kill(os.getppid(), signal.SIGINT)\ntime.sleep(1)\nopen({str(done)!r}, 'w').close()"
            self.assertEqual(self.stop(program), (130, ""))  # its own last line stays the last
            self.assertTrue(done.exists())
        self.assertIs(signal.getsignal(signal.SIGINT), signal.default_int_handler)


class ThisMacTest(unittest.TestCase):
    def check(self, platform="darwin", arm="1", version="27.0"):
        answers = {"sysctl": arm, "sw_vers": version}
        with patch.object(sys, "platform", platform), \
                patch.object(bench_setup, "output", side_effect=lambda command: answers[command[0]]):
            bench_setup.check_mac("./bench setup mac")

    def test_each_condition(self):
        for version in (bench_setup.MIN_MACOS, "27.0.1", "28.1"):
            self.check(version=version)
        for options, words in (({"platform": "linux"}, "not a Mac"), ({"arm": "0"}, "Intel"), ({"arm": None}, "Intel"),
                               ({"version": "26.3"}, "macOS 26.3 and the program needs 27.0 or newer"),
                               ({"version": None}, "macOS unknown")):
            with self.subTest(options=options), self.assertRaisesRegex(bench_setup.Stop, words):
                self.check(**options)

    def test_minimum_is_the_program_targets_own(self):
        project = (REPO / "ios/BenchmarkApp/project.yml").read_text()
        targets = re.findall(r'platform: macOS\n(?: *#.*\n)* *deploymentTarget: "([\d.]+)"', project)
        self.assertEqual(set(targets), {bench_setup.MIN_MACOS})

    def test_this_checkouts_own_index_has_a_program(self):
        version, release, archive = mac_program.released_archive(REPO)
        self.assertEqual(release["platform"], "macos-arm64")
        self.assertTrue(archive["name"].endswith(".tar.gz") and archive["bytes"] > 0 and archive["sha256"])
        self.assertLessEqual(mac_program.version_key(version), mac_program.version_key(mac_program.pinned_tag(REPO)))
        self.assertEqual(set(mac_program.checkout_versions(REPO)), set(mac_program.NAMES))


class FirstScreenTest(unittest.TestCase):
    def test_every_machine_has_its_command(self):
        """The README's first section: lines that are the same on a Mac and on Linux, and a table with all four machines."""
        section = (REPO / "README.md").read_text(encoding="utf-8").split("\n## ")[1]
        code = section.split("```")[1]
        self.assertEqual([line for line in code.splitlines() if line.startswith("./bench")], [
            "./bench setup", f"./bench compare {bench_setup.FIRST_MODEL} --set w4 --fetch",
            f"./bench compare {bench_setup.FIRST_MODEL} --set w4"])
        rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in section.splitlines() if line.startswith("|")]
        self.assertEqual(rows[0][:2], ["Your machine", "The command"])
        commands = {row[0].split()[0]: row[1] for row in rows[2:]}
        needs = {row[0].split()[0]: row[2] for row in rows[2:]}
        for package in linux_engines.LIBRARIES.values():
            self.assertIn(f"sudo apt install {package}", needs["Linux"])
        self.assertEqual(list(commands), ["Mac", "Linux", "Windows", "Android"])
        self.assertIn("six lines", commands["Mac"])
        self.assertIn("six lines", commands["Linux"])
        self.assertIn("docs/compare.md#on-a-windows-pc", commands["Windows"])
        self.assertIn("./bench setup android", commands["Android"])
        self.assertNotIn("<measured>", (REPO / "README.md").read_text(encoding="utf-8"))


class ThisLinuxTest(unittest.TestCase):
    NEXT = f"./bench compare {bench_setup.FIRST_MODEL} --set w4 --fetch"

    def setUp(self):
        host = (dict(modelIdentifier="Example CPU", sockets=1, physicalCores=8), dict(cpuThreads=8))
        for p in (patch.object(sys, "platform", "linux"), patch.object(bench_setup.platform, "machine", return_value="x86_64"),
                  patch.object(run_linux_cpu, "machine", return_value=host), patch.object(linux_engines, "LITERT_PYTHON", (3, 9)),
                  patch.object(linux_engines, "missing", return_value=["one"]), patch.object(linux_engines, "require_libraries"),
                  patch.object(linux_engines, "fetch", return_value=["LiteRT-LM v1", "llama.cpp b1"])):
            p.start()
            self.addCleanup(p.stop)

    def run_main(self, main, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(*args)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_what_this_computer_is(self):
        for platform, machine, device in (("linux", "x86_64", "linux-cpu"), ("darwin", "arm64", "m4max"),
                                          ("linux", "aarch64", None), ("win32", "AMD64", "windows")):
            with self.subTest(platform=platform, machine=machine), patch.object(sys, "platform", platform), \
                    patch.object(compare.this_system, "machine", return_value=machine):
                self.assertEqual(compare.this_computer(), device)
                if device is None:
                    code, _, err = self.run_main(compare.main, ["Qwen/Qwen3-0.6B", "--dry-run"])
                    self.assertEqual(code, 2)
                    self.assertIn("is not one that compare can measure", err)

    def test_setup_without_a_word_is_this_computer(self):
        for words in ([], ["linux"]):
            code, out, err = self.run_main(bench_setup.main, words)
            self.assertEqual((code, err), (0, ""))
            self.assertIn("The programs are here and checked: LiteRT-LM v1, llama.cpp b1.", out)
            self.assertTrue(out.endswith(f"Next, the model files: {self.NEXT}\n"), out)
        with patch.object(sys, "platform", "darwin"), patch.object(bench_setup, "setup_mac") as mac:
            self.assertEqual(self.run_main(bench_setup.main, [])[0], 0)
        mac.assert_called_once()
        code, _, err = self.run_main(bench_setup.main, ["mac"])
        self.assertEqual(code, 2)
        self.assertIn("This is not a Mac. For this Linux computer run ./bench setup linux.", err)
        with patch.object(bench_setup.platform, "machine", return_value="aarch64"):
            code, _, err = self.run_main(bench_setup.main, [])
        self.assertEqual(code, 2)
        self.assertIn("a processor of the type aarch64, and the programs are built for x86-64", err)

    def doctor(self):
        with patch.object(doctor, "_RESULTS", []), patch.object(sys, "argv", ["doctor.py"]), \
                patch.object(doctor, "check_android"):
            return self.run_main(doctor.main)

    def test_doctor_ends_with_the_next_command(self):
        code, out, _ = self.doctor()
        self.assertEqual(code, 0)
        self.assertIn("Linux x86-64, Example CPU: compare uses 8 threads", out)
        self.assertNotIn("not a Mac", out)
        self.assertTrue(out.endswith("ready\nNext, a first comparison on this computer: ./bench setup\n"), out)
        with patch.object(linux_engines, "missing", return_value=[]):
            code, out, _ = self.doctor()
            self.assertEqual(code, 0)
            self.assertTrue(out.endswith(f"ready\nNext, a first comparison on this computer: {self.NEXT}\n"), out)
            with patch.object(linux_engines, "fetch", side_effect=ValueError("llama.cpp b1 does not start on this system: x")):
                code, out, _ = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("does not start on this system", out)
        with patch.object(linux_engines, "LITERT_PYTHON", (99, 1)):
            code, out, _ = self.doctor()
        self.assertEqual(code, 1)
        self.assertIn("needs Python 99.1 or newer", out)
        # said before the programs are here and after, once each time
        for missing in (["one"], []):
            with self.subTest(missing=missing), patch.object(linux_engines, "missing", return_value=missing), \
                    patch.object(linux_engines, "require_libraries", side_effect=ValueError("llama.cpp needs the library libgomp.so.1")):
                code, out, _ = self.doctor()
                self.assertEqual((code, out.count("libgomp.so.1"), out.endswith("\n1 failure(s)\n")), (1, 1, True), out)

    def test_a_program_that_cannot_be_downloaded(self):
        asset = {"tag": "b1", "artifact": "a.tar.gz", "bytes": 25_000_000}
        self.doCleanups()  # the real fetch
        with patch.object(linux_engines, "releases", return_value={"llama.cpp": asset}), \
                patch.object(linux_engines, "missing", return_value=[asset]), patch.object(linux_engines, "require_libraries"):
            for error, words in ((URLError("no route"), "a.tar.gz"), (OSError(28, "No space left"), "The disk is full: free some space")):
                said = []
                with self.subTest(error=error), patch.object(linux_engines, "download", side_effect=error), \
                        self.assertRaisesRegex(ValueError, words) as stopped:
                    linux_engines.fetch(["llama.cpp"], "./bench setup", said.append)
                self.assertIn("./bench setup", str(stopped.exception))
                self.assertEqual(said, ["Downloading the program llama.cpp b1 (25 MB)"])


    def test_a_damaged_program_is_loaded_again(self):
        self.doCleanups()  # the real fetch
        good = b"the program"
        asset = {"tag": "b1", "artifact": "a.tar.gz", "bytes": 25_000_000, "url": "https://example.com/a.tar.gz",
                 "artifact_sha256": hashlib.sha256(good).hexdigest()}
        with tempfile.TemporaryDirectory() as temp, patch.object(linux_engines, "cache_folder", return_value=Path(temp)), \
                patch.object(linux_engines, "releases", return_value={"llama.cpp": asset}), \
                patch.object(linux_engines, "install"), patch.object(linux_engines, "require_libraries"), \
                patch.object(linux_engines, "urlopen", side_effect=lambda *_, **__: io.BytesIO(good)) as get:
            path = Path(temp) / "b1/a.tar.gz"
            path.parent.mkdir()
            path.write_bytes(good[:5])
            said = []
            self.assertEqual(linux_engines.fetch(["llama.cpp"], "./bench setup", said.append), ["llama.cpp b1"])
            self.assertEqual((said, path.read_bytes()),
                             (["The program llama.cpp b1 on this computer is damaged.", "Downloading the program llama.cpp b1 (25 MB)"], good))
            linux_engines.fetch(["llama.cpp"], "./bench setup", said.append)
            self.assertEqual((get.call_count, len(said)), (1, 2))

    def test_a_full_folder_for_temporary_files(self):
        asset = {"tag": "b1", "artifact": "a.tar.gz", "bytes": 25_000_000}
        self.doCleanups()
        with patch.object(linux_engines, "releases", return_value={"llama.cpp": asset}), \
                patch.object(linux_engines, "missing", return_value=[]), patch.object(linux_engines, "damaged", return_value=None), \
                patch.object(linux_engines, "download"), patch.object(linux_engines, "require_libraries"), \
                patch.object(linux_engines, "install", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(ValueError) as stopped:
                linux_engines.fetch(["llama.cpp"], "./bench setup")
        self.assertEqual(str(stopped.exception), f"The folder for temporary files, {tempfile.gettempdir()}, is full. Free some space there, or "
                                                 "put TMPDIR=/another/folder in front of the command, then run ./bench setup again.")


class AndroidTest(SetupCase):
    PHONE = "/data/local/tmp/llmbench"

    def setUp(self):
        super().setUp()
        tools = ("litert_lm_main", "litert_lm_advanced_main")
        self.engines = {
            "v2.1.0": {name: f"flat {name}".encode() for name in (*tools, "libdawn.so")},
            "v2.1.0-pregpu": {name: f"gpu {name}".encode() for name in (*tools, "libdawn.so", "libgpu.so")},
            "v2.0.0": {name: f"old {name}".encode() for name in (*tools, "libdawn.so")},
            "b200": {name: f"llama {name}".encode() for name in ("llama-cli", "llama-bench", "llama-server", "libllama.so")}}

        def entry(label, tools):
            files = self.engines[label]
            return {**{f"{name.replace('-', '_')}_sha256": sha256(files[name]) for name in tools},
                    "so_files": {name: sha256(data) for name, data in files.items() if name.endswith(".so")}}
        self.pins = {"android_pins": {"litert-lm": "v2.1.0", "llama.cpp": "b200"},
                     "litert-lm": {label: entry(label, tools) for label in ("v2.0.0", "v2.1.0", "v2.1.0-pregpu")},
                     "llama.cpp": {"b200": entry("b200", ("llama-cli", "llama-bench", "llama-server"))}}
        for label, variant in (("v2.1.0", "standard"), ("v2.1.0-pregpu", "pregpu")):
            name = f"litert-lm-{label}-android-arm64"
            self.publish("android-arm64", "v2.1.0", variant, f"android-{label}", f"{name}.tar.gz",
                         packed(name, {**self.engines[label], "SHA256SUMS": b"not read"}, modes=tools), {})
        body = packed("llama-b200", {**self.engines["b200"], "LICENSE": b"MIT"}, modes=("llama-cli", "llama-bench", "llama-server"))
        self.server["https://github.com/ggml-org/llama.cpp/releases/download/b200/llama-b200.tar.gz"] = body
        self.lock["arms"]["llama.cpp"]["android"] = {"tag": "b200", "artifact": "llama-b200.tar.gz",
                                                     "artifact_sha256": sha256(body)}
        self.write("releases/index.json", self.index)
        self.write("environment.lock.json", self.lock)
        self.write("android/engine-pins.json", self.pins)
        self.write("ops/dashboard-v1/schedule.json", {"devices": {
            "s99": {"platform": "android", "identifier": "SM-S999"}, "m9": {"platform": "mac", "identifier": "Mac9,9"}}})
        shutil.copy2(REPO / "android/scripts/deploy_litert_lm_android.sh", self.root / "android/scripts")
        self.phones = self.work / "phones"
        self.phones.mkdir()
        bin_dir = self.work / "bin"
        bin_dir.mkdir()
        # started for each of a few hundred commands: without site-packages, which it does not need
        (bin_dir / "adb").write_text(ADB.replace("#!/usr/bin/env python3", f"#!{sys.executable} -IS", 1))
        (bin_dir / "adb").chmod(0o755)
        os.environ.update(FAKE_PHONES=str(self.phones), PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        self.attach("ONE")

    def attach(self, serial, model="SM-S999", state="device", abi="arm64-v8a"):
        phone = self.phones / serial
        (phone / "root").mkdir(parents=True)
        for name, text in (("state", state), ("ro.product.model", model), ("ro.product.cpu.abi", abi)):
            (phone / name).write_text(text)
        return phone

    def flat(self, serial="ONE"):
        return self.phones / serial / "root/llmbench"

    def put(self, label, folder=None):
        folder = folder or self.flat()
        folder.mkdir(parents=True, exist_ok=True)
        for name, data in self.engines[label].items():
            (folder / name).write_bytes(data)

    def setup_android(self, *args):
        return self.run_setup("setup_android", "android", *args)

    def assert_pinned(self, serial="ONE"):
        for label, folder in (("v2.1.0", self.flat(serial)), ("b200", self.flat(serial)),
                              ("v2.1.0-pregpu", self.flat(serial) / "engines/v2.1.0-pregpu")):
            for name, data in self.engines[label].items():
                self.assertEqual((folder / name).read_bytes(), data, name)
                if not name.endswith(".so"):
                    self.assertTrue(os.access(folder / name, os.X_OK), name)
        self.assertFalse((self.flat(serial) / ".setup").exists())

    def test_a_week_updates_only_the_files_setup_left_on_the_phone(self):
        self.assertEqual(self.setup_android()[0], 0)
        builds = bench_setup.android_builds(self.root, "./bench setup android")
        flat = self.flat()
        old = builds[0]._replace(files=bench_setup.pinned_files(self.pins["litert-lm"]["v2.0.0"], builds[0].tools),
                                 folder="v2.0.0", label="v2.0.0")
        self.put(old.label, self.root / "android/bin" / old.folder)
        with patch.object(bench_setup, "reset_caches"):
            bench_setup.install_android(self.root, "ONE", [old], "./bench setup android", weekly=True)
            self.assertEqual((flat / old.tools[0]).read_bytes(), self.engines[old.label][old.tools[0]])
            (flat / "llama-cli").write_text("another build")
            with self.assertRaisesRegex(bench_setup.Stop, "./bench setup android --replace"):
                bench_setup.install_android(self.root, "ONE", builds, "./bench setup android", weekly=True)
            self.assertEqual((flat / "llama-cli").read_text(), "another build")
            self.assertEqual((flat / old.tools[0]).read_bytes(), self.engines[old.label][old.tools[0]])

    def test_first_and_second_call(self):
        code, out, err = self.setup_android()
        self.assertEqual((code, err), (0, ""), out)
        self.assert_pinned()
        self.assertEqual(len(self.asked), 3)
        self.assertEqual(sorted(p.name for p in (self.root / "android/bin").iterdir()),
                         [".setup.lock", "llama-b200", "v2.1.0", "v2.1.0-pregpu"])
        self.assertEqual(json.loads((self.work / "config/device_ids.json").read_text()), {"s99": {"serial": "ONE"}})
        self.assertIn("The phone has LiteRT-LM v2.1.0, LiteRT-LM v2.1.0-pregpu, llama.cpp b200.", out)
        self.assertIn("--device s99", out)
        pushed = (self.phones / "ONE/pushed").read_text()
        code, out, err = self.setup_android()
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(out.count("already on the phone"), 3)
        self.assertEqual((len(self.asked), (self.phones / "ONE/pushed").read_text()), (3, pushed))

    def test_a_phone_with_a_llama_file_of_its_own(self):
        """The rows on its CPU start that file (android/phone-settings.json): the setup lays it beside the plain one."""
        sys.path.append(str(REPO / "android/bench"))
        import phone_settings
        import run_cell
        import side_build_fetch
        label, asked, said = phone_settings.llama_release() + "-snapdragon", [], ["could not be read: it is not on the device"]
        with patch.dict(phone_settings.LLAMA_CPU, {"SM-S999": {"file": "snapdragon", "ubatch": None}}, clear=True), \
                patch.object(side_build_fetch, "fetch", lambda build, found, problem: asked.append(("fetch", build.label, found.name))), \
                patch.object(run_cell, "side_build_witness", lambda tool, serial: said[0]), \
                patch.object(run_cell, "push_side_build", lambda build, serial: asked.append(("push", build.path, serial))):
            with patch.object(run_cell, "side_build_problem", lambda build, pins, required: None):
                code, out, err = self.setup_android()
            self.assertEqual((code, err), (0, ""), out)
            self.assert_pinned()
            self.assertEqual(asked, [("fetch", label, f"fetch_llama_android.sh {label}"), ("push", f"{self.PHONE}/engines/{label}", "ONE")])
            self.assertIn(f"llama.cpp b200, llama.cpp {label}.", out)
            said[0] = None      # a second setup: the phone has it, and nothing is sent
            with patch.object(run_cell, "side_build_problem", lambda build, pins, required: None):
                code, out, err = self.setup_android()
            self.assertEqual((code, err, [x[0] for x in asked]), (0, "", ["fetch", "push", "fetch"]), out)
            with patch.object(run_cell, "side_build_problem", lambda build, pins, required: "llama-server is missing"):
                self.assert_stops(self.setup_android(), f"is not the pinned llama.cpp {label} (llama-server is missing)", "Move that folder away")

    def test_a_folder_of_its_own_for_a_test_on_a_phone_in_use(self):
        """BENCH_PHONE_DIR: a first setup, while the engines the phone already has stay as they are."""
        self.put("v2.0.0")
        (self.flat() / "models").mkdir()
        before = {path: path.stat().st_mtime_ns for path in self.flat().rglob("*")}
        with patch.dict(os.environ, {"BENCH_PHONE_DIR": f"{self.PHONE}-first"}):
            code, out, err = self.setup_android()
            self.assertEqual((code, err), (0, ""), out)
            first = self.flat().with_name("llmbench-first")
            self.assertEqual((first / "litert_lm_main").read_bytes(), self.engines["v2.1.0"]["litert_lm_main"])
            self.assertTrue((first / "engines/v2.1.0-pregpu/libgpu.so").is_file())
            self.assertFalse((first / ".setup").exists())
            self.assertEqual(self.setup_android()[1].count("already on the phone"), 3)
        self.assertEqual({path: path.stat().st_mtime_ns for path in self.flat().rglob("*")}, before)
        shutil.rmtree(first)
        for folder in ("/data/local/tmp", "/data/local/tmp/other", "/sdcard/llmbench", f"{self.PHONE}/../other",
                       f"{self.PHONE}/engines", f"{self.PHONE} x", f"{self.PHONE};reboot", f"{self.PHONE}\n"):
            with self.subTest(folder=folder), patch.dict(os.environ, {"BENCH_PHONE_DIR": folder}):
                code, _, err = self.setup_android()
                self.assertEqual(code, 2)
                self.assertIn(f"setup: BENCH_PHONE_DIR has to be {self.PHONE} with", err)
        self.assertEqual({path: path.stat().st_mtime_ns for path in self.flat().rglob("*")}, before)
        self.assertEqual([p.name for p in self.flat().parent.iterdir()], ["llmbench"])

    def test_unknown_phone_model(self):
        (self.phones / "ONE/ro.product.model").write_text("Pixel 99")
        code, out, _ = self.setup_android()
        self.assertEqual(code, 0)
        self.assertFalse((self.work / "config/device_ids.json").exists())
        self.assertIn("BENCH_ANDROID_SERIAL=ONE ./bench matrix matrices/anchors.cells --platform android", out)

    def test_an_id_that_names_another_phone_is_kept(self):
        path = self.work / "config/device_ids.json"
        path.parent.mkdir()
        path.write_text('{"s99": {"serial": "MINE"}}')
        self.assertIn("names another phone as s99", self.setup_android()[1])
        self.assertEqual(path.read_text(), '{"s99": {"serial": "MINE"}}')

    def test_which_phone(self):
        self.attach("TWO", model="Pixel 99")
        self.assert_stops(self.setup_android(), "2 phones are attached: ONE (SM-S999), TWO (Pixel 99)", "--serial ONE")
        self.assertEqual(self.asked, [])
        self.assertEqual(self.setup_android("--serial", "TWO")[0], 0)
        self.assert_pinned("TWO")
        self.assertFalse(self.flat("ONE").exists())
        with patch.dict(os.environ, {"BENCH_ANDROID_SERIAL": "ONE"}):
            self.assertEqual(self.setup_android()[0], 0)
        self.assert_pinned("ONE")
        self.assert_stops(self.setup_android("--serial", "THREE"), "No phone THREE is attached (attached: ONE, TWO)")

    def test_no_usable_phone(self):
        (self.phones / "ONE/state").write_text("unauthorized")
        self.assert_stops(self.setup_android(), "ONE is unauthorized", "accept the USB debugging question")
        (self.phones / "ONE/state").write_text("device")
        (self.phones / "ONE/ro.product.cpu.abi").write_text("x86_64")
        self.assert_stops(self.setup_android(), "arm64-v8a")
        shutil.rmtree(self.phones / "ONE")
        self.assert_stops(self.setup_android(), "No phone is attached", "USB debugging")
        with patch.object(shutil, "which", return_value=None):
            self.assert_stops(self.setup_android(), "adb is not installed", "platform-tools")
        self.assertEqual(self.asked, [])

    def test_another_build_on_the_phone(self):
        self.put("v2.0.0")
        cache, marker = self.flat() / "models/m.litertlm_cache", self.flat() / "markers/m.litertlm.gpu.cachebuilt"
        for path in (self.flat() / "models/m.litertlm", cache, marker):
            path.parent.mkdir(exist_ok=True)
            path.write_text("x")
        before = {p: p.read_bytes() for p in self.flat().rglob("*") if p.is_file()}
        self.assert_stops(self.setup_android(), "holds LiteRT-LM v2.0.0 and this checkout pins LiteRT-LM v2.1.0",
                          "nothing was changed", "./bench setup android --replace")
        self.assertEqual(before, {p: p.read_bytes() for p in self.flat().rglob("*") if p.is_file()})
        self.assertEqual(self.asked, [])
        self.assertEqual(self.setup_android("--replace")[0], 0)
        self.assert_pinned()
        self.assertEqual([p.exists() for p in (self.flat() / "models/m.litertlm", cache, marker)], [True, False, False])

    def test_unknown_build_on_the_phone(self):
        self.put("v2.1.0")
        (self.flat() / "litert_lm_main").write_bytes(b"built by hand")
        self.assert_stops(self.setup_android(), "holds another LiteRT-LM build")

    def test_missing_files_are_added(self):
        self.put("v2.1.0")
        (self.flat() / "libdawn.so").unlink()
        self.assertEqual(self.setup_android()[0], 0)
        self.assert_pinned()
        self.assertEqual((self.phones / "ONE/pushed").read_text().split()[0], "libdawn.so")

    def test_another_build_on_this_computer(self):
        folder = self.root / "android/bin/v2.1.0"
        self.put("v2.0.0", folder)
        self.assert_stops(self.setup_android(), "android/bin/v2.1.0 is there and is not the pinned LiteRT-LM v2.1.0",
                          "Move that folder away")
        self.assertEqual((folder / "litert_lm_main").read_bytes(), b"old litert_lm_main")
        self.assertFalse((self.flat() / "litert_lm_main").exists())

    def test_a_build_on_this_computer_is_used(self):
        self.put("v2.1.0", self.root / "android/bin/v2.1.0")
        self.assertEqual(self.setup_android()[0], 0)
        self.assertEqual(len(self.asked), 2)
        self.assert_pinned()

    def test_a_copy_that_was_cut_off(self):
        with patch.dict(os.environ, {"FAKE_CUT": "litert_lm_main"}):
            self.assert_stops(self.setup_android(), "The copy of litert_lm_main on the phone is not complete")
        self.assertFalse((self.flat() / "litert_lm_main").exists())
        self.assertEqual(self.setup_android()[0], 0)
        self.assert_pinned()

    def test_a_wrong_archive(self):
        url = next(url for url in self.server if "ggml-org" in url)
        self.server[url] = packed("llama-b200", {"llama-cli": b"another"})
        self.assert_stops(self.setup_android(), "SHA-256 differs", "./bench setup android again")
        self.assertFalse((self.root / "android/bin/llama-b200").exists())

    def test_a_running_benchmark(self):
        with (self.work / "edge-llm-bench-android-ONE.lock").open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assert_stops(self.setup_android(), "A benchmark is running on the phone ONE")

    def test_this_checkouts_own_pins_have_archives(self):
        builds = bench_setup.android_builds(REPO, "./bench setup android")
        self.assertEqual([build.phone_dir for build in builds],
                         [self.PHONE, f"{self.PHONE}/engines/{builds[0].label}-pregpu", self.PHONE])
        for build in builds:
            self.assertTrue(build.url.startswith("https://github.com/"), build.url)
            self.assertTrue(all(re.fullmatch("[0-9a-f]{64}", digest) for digest in [build.sha256, *build.files.values()]))


class StandInTimeoutTest(unittest.TestCase):
    TOOL = str(REPO / "scripts/lib/stand-in/gtimeout")

    def code(self, *args):
        return subprocess.run([sys.executable, self.TOOL, *args], stderr=subprocess.DEVNULL).returncode

    def test_exit_codes(self):
        self.assertEqual(self.code("5", "sh", "-c", "exit 7"), 7)
        self.assertEqual(self.code("5", "/not/there"), 127)
        self.assertEqual(self.code("5", str(REPO / "README.md")), 126)
        self.assertEqual(self.code("5", "sh", "-c", "kill -9 $$"), 137)
        self.assertEqual(self.code("5"), 125)

    def test_a_timeout_ends_the_whole_group(self):
        # The pipe is at its end only when nobody of the group holds it any more, the command in the background included.
        run = subprocess.run([sys.executable, self.TOOL, "0.5", "sh", "-c", "sleep 60 & wait"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=40)
        self.assertEqual(run.returncode, 124)
        # A command that ignores TERM: from its first moment on (it inherits that), however late it starts.
        run = subprocess.run([sys.executable, self.TOOL, "--kill-after=0.5", "0.5", "sleep", "60"], timeout=40,
                             preexec_fn=lambda: signal.signal(signal.SIGTERM, signal.SIG_IGN))
        self.assertEqual(run.returncode, 137)

    def test_foreground_keeps_the_callers_group_and_a_deaf_command_ends_after_a_signal(self):
        deaf = ("import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                "print(os.getpgrp(), flush=True); time.sleep(20)")
        for options, own in ((["--foreground"], False), ([], True)):
            with self.subTest(options), subprocess.Popen(
                    [sys.executable, self.TOOL, *options, "--kill-after=0.5", "20", sys.executable, "-c", deaf],
                    stdout=subprocess.PIPE, text=True) as tool:
                self.assertEqual(int(tool.stdout.readline()) != os.getpgrp(), own)
                tool.send_signal(signal.SIGTERM)
                self.assertEqual(tool.wait(timeout=120), 137)

    def test_ctrl_c_reaches_the_command(self):
        tool = subprocess.Popen([sys.executable, self.TOOL, "100", sys.executable, "-c",
                                 "import signal, time; signal.signal(signal.SIGINT, signal.SIG_DFL); "
                                 "print('up', flush=True); time.sleep(50)"], stdout=subprocess.PIPE, text=True,
                                preexec_fn=lambda: signal.signal(signal.SIGINT, signal.default_int_handler))
        self.assertEqual(tool.stdout.readline(), "up\n")
        tool.send_signal(signal.SIGINT)
        self.assertEqual(tool.wait(timeout=90), 130)
        tool.stdout.close()

    def test_a_signal_while_the_command_starts(self):
        """The command runs already and this program does not know its number yet."""
        early = ("import os, runpy, subprocess, sys\n"
                 "start, number = subprocess.Popen, int(sys.argv[1])\n"
                 "def popen(*args, **options):\n"
                 "    child = start(*args, **options)\n"
                 "    print(child.pid, flush=True)\n"
                 "    os.kill(os.getpid(), number)\n"
                 "    return child\n"
                 "subprocess.Popen, sys.argv = popen, sys.argv[2:]\n"
                 "runpy.run_path(sys.argv[0], run_name='__main__')\n")
        numbers = signal.SIGINT, signal.SIGTERM, signal.SIGHUP
        for number in numbers:
            with self.subTest(signal=number.name):
                run = subprocess.run([sys.executable, "-c", early, str(int(number)), self.TOOL, "100", "sleep", "50"], text=True,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=100,
                                     preexec_fn=lambda: [signal.signal(n, signal.SIG_DFL) for n in numbers])
                self.assertEqual((run.returncode, run.stderr), (128 + number, ""))
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(run.stdout), 0)


class SmallCloneTest(unittest.TestCase):
    """The README's clone without results/raw: its summary keeps every committed row."""

    def git(self, *args, cwd=None):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "protocol.file.allow=always",
                               *args], cwd=cwd or self.full, check=True, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL).stdout

    def record(self, root, campaign, name, speed):
        folder = root / "results/raw" / campaign / "app-path"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.json").write_text(json.dumps({
            "id": name, "timestamp": f"2099-01-01T00:00:0{speed}Z", "runtime": "litert-lm", "task": "short-chat",
            "device": {"modelIdentifier": "Mac9,9", "systemName": "macOS"}, "model": {"id": "org/m"},
            "metrics": {"decodeTokensPerSecond": speed, "coldRun": False}}))

    def summary(self, root):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch.object(build_summary, "ROOT", str(root)), \
                patch.object(build_summary, "OUT", str(root / "results/summary")):
            build_summary.main([])
        with (root / "results/summary/device-runs.csv").open() as stream:
            return out.getvalue(), [(row["campaign"], row["decode_tps"]) for row in csv.DictReader(stream)]

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        work = Path(temp.name).resolve()
        self.full, self.small = work / "full", work / "small"
        self.full.mkdir()
        self.git("init", "-q", "-b", "main")
        self.record(self.full, "2099-01-01-a-mac", "one", 1)
        self.record(self.full, "2099-01-03-c-mac", "three", 3)
        (self.full / "results/raw/2099-01-03-c-mac/SESSION.json").write_text('{"admitted": false}')
        self.assertEqual(len(self.summary(self.full)[1]), 2)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "records")
        self.git("clone", "-q", "--sparse", str(self.full), str(self.small))
        self.git("sparse-checkout", "set", "--no-cone", "/*", "!/results/raw/", cwd=self.small)
        self.assertFalse((self.small / "results/raw").exists())

    def test_unchanged_then_one_more_campaign(self):
        out, rows = self.summary(self.small)
        self.assertIn("kept 2 rows of the committed summary", out)
        self.assertEqual(self.git("status", "--short", "--", "results/summary", cwd=self.small), "")
        self.record(self.small, "2099-01-02-b-mac", "two", 2)
        for _ in range(2):  # a second build starts from the committed summary again
            _, rows = self.summary(self.small)
            self.assertEqual(rows, [("results/raw/2099-01-01-a-mac", "1"), ("results/raw/2099-01-02-b-mac", "2"),
                                    ("results/raw/2099-01-03-c-mac", "3")])
        self.assertNotIn("kept", self.summary(self.full)[0])

    def test_a_summary_that_cannot_be_read_is_not_written_over(self):
        path = self.small / "results/summary/device-runs.csv"
        before = path.read_bytes()
        self.git("rm", "-q", "--cached", "results/summary/device-runs.csv", cwd=self.small)
        self.git("commit", "-q", "-m", "without it", cwd=self.small)
        with self.assertRaisesRegex(SystemExit, "git sparse-checkout disable"):
            self.summary(self.small)
        self.assertEqual(path.read_bytes(), before)

    def clone_without_results(self):
        """The clone of docs/cloud-week.md."""
        self.git("sparse-checkout", "set", "--no-cone", "/*", "!/results/", cwd=self.small)
        self.assertFalse((self.small / "results").exists())

    def test_the_line_gets_what_is_missing(self):
        summary, record = "results/summary/device-runs.csv", "results/raw/2099-01-01-a-mac/app-path/one.json"
        self.assertIsNone(bench_common.left_out_here(self.small / summary, root=str(self.small)))
        self.clone_without_results()
        for path, folder in ((summary, "results/summary"), (record, "results/raw/2099-01-01-a-mac"), (os.path.dirname(record), None)):
            said = bench_common.left_out_here(self.small / path, root=str(self.small))
            if folder is None:      # the folder came with the record in it
                self.assertIsNone(said)
                continue
            self.assertEqual(said, f"this clone leaves out {path}: run `git sparse-checkout add '/{folder}/'` first")
            subprocess.run(said.split("`")[1], shell=True, cwd=self.small, check=True)
            self.assertTrue((self.small / path).exists())
        self.assertFalse((self.small / "results/raw/2099-01-03-c-mac").exists())
        both = bench_common.left_out_here(self.small / "results/raw/2099-01-03-c-mac", self.small / "results/none.csv", self.full / summary, root=str(self.small))
        self.assertEqual(both.count(" and "), 0, both)
        for path, root in ((self.small / "results/none.csv", self.small), (self.full / "none", self.full), (self.full / "none", self.small), (self.full.parent, self.small)):
            self.assertIsNone(bench_common.left_out_here(path, root=str(root)))
        self.assertIn("git sparse-checkout disable", bench_common.get_records(["results"]))

    def test_a_clone_without_results_builds_its_summary(self):
        self.clone_without_results()
        self.record(self.small, "2099-01-02-b-mac", "two", 2)
        self.assertEqual([speed for _, speed in self.summary(self.small)[1]], ["1", "2", "3"])

    def test_regress_says_before_it_measures_which_records_are_left_out(self):
        """The comparison reads the records of the older version, which this clone does not have on the disk."""
        loader = importlib.machinery.SourceFileLoader("bench_command", str(REPO / "bench"))
        bench = importlib.util.module_from_spec(importlib.util.spec_from_loader("bench_command", loader))
        loader.exec_module(bench)
        table, cells = self.small / "results/summary/device-runs.csv", self.small / "week.cells"
        with table.open() as stream:
            rows = list(csv.DictReader(stream))
        with table.open("w", newline="") as stream:
            out = csv.DictWriter(stream, rows[0])
            out.writeheader()
            out.writerows({**row, "engine_version": "v1.4.0"} for row in rows)
        cells.write_text("mac litert-lm org/m short-chat beside=v1.6.0\n")

        def misses(selector):
            return bench.baseline_misses(selector, "LiteRT-LM", str(cells))
        get = "run `git sparse-checkout add '/results/raw/{}/'` first"
        with patch.object(bench, "ROOT", str(self.small)), patch.dict(os.environ), patch.object(sys, "path", list(sys.path)):
            os.environ.pop("BENCH_RAW_ROOT", None)
            self.assertIn(get.format("2099-01-03-c-mac"), misses("campaign:01-03-c"))
            self.assertIn("no directory", misses("campaign:2098"))
            self.assertIn("no directory", misses("campaign:three"))   # the name of a file, not of a campaign
            self.assertIn("leaves out these records: run `git sparse-checkout add '/results/raw/2099-01-01-a-mac/' '/results/raw/2099-01-03-c-mac/'` first", misses("engine:v1.4"))
            self.assertIn("no stored run of LiteRT-LM has that version", misses("engine:v1.5.0"))
            self.assertEqual(misses("engine:v1.6.0"), "")               # the list measures it beside the new one
            self.git("sparse-checkout", "add", "/results/raw/2099-01-01-a-mac/", cwd=self.small)
            self.assertEqual((misses("engine:v1.4"), misses("campaign:01-01-a")), ("", ""))
            os.environ["BENCH_RAW_ROOT"] = str(self.small)
            self.assertIn("no directory", misses("campaign:01-03-c"))
            self.assertEqual(misses("engine:v1.4"), "")                 # another place has no summary to ask

    def test_the_dashboard_asks_for_the_records(self):
        """Where the summary does not say which sessions count, as one from before that column."""
        table, err = self.small / "results/summary/device-runs.csv", io.StringIO()
        with table.open(newline="") as stream:
            rows = [{key: value for key, value in row.items() if key != "session_rejected"} for row in csv.DictReader(stream)]
        with table.open("w", newline="") as stream:
            out = csv.DictWriter(stream, rows[0])
            out.writeheader()
            out.writerows(rows)
        with patch.object(render_dashboard, "ROOT", str(self.small)), contextlib.redirect_stderr(err):
            self.assertEqual(render_dashboard.main(["--check", "--summary-csv", str(table)]), 2)
        self.assertIn("git sparse-checkout disable", err.getvalue())


class CommandTest(unittest.TestCase):
    def bench(self, *args, **env):
        return subprocess.run([sys.executable, str(REPO / "bench"), *args], text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, env={**os.environ, **env})

    def test_usage(self):
        self.assertEqual(self.bench("setup", "--help").returncode, 0)
        self.assertEqual(self.bench("setup", "windows").returncode, 2)
        self.assertEqual(self.bench("setup", "mac", "--replace").returncode, 2)
        self.assertIn("setup", self.bench("--help").stdout)

    @unittest.skipIf(sys.platform == "darwin", "a Mac may set itself up")
    def test_not_a_mac(self):
        ran = self.bench("setup", "mac")
        self.assertEqual((ran.returncode, ran.stdout), (2, ""))
        self.assertIn("not a Mac", ran.stderr)


DRIVER = '''import os, sys
folder = os.path.join("results", "raw", os.environ["CAMPAIGN"], "app-path-android")
os.makedirs(folder, exist_ok=True)
for n in range(int(os.environ["STORED"])):
    open(os.path.join(folder, f"run{n}.json"), "w").write("{}")
print("campaign dir: " + folder, flush=True)
if int(os.environ["CODE"]):
    print("error: a made-up reason", file=sys.stderr)
sys.exit(int(os.environ["CODE"]))
'''


class ALabRun(unittest.TestCase):
    """./bench matrix --ddp, with stand-ins for the driver and for the programs that build the tables."""

    def ended(self, stored, code, summary=""):
        """The driver stores so many records and ends with this code -> (exit code, lines on the screen, what was built)."""
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            for name, text in {
                    "bench": (REPO / "bench").read_text(encoding="utf-8"), "android/ddp/run_ddp.py": DRIVER, "scripts/validate_cells.py": "",
                    "scripts/build_summary.py": "open('built', 'a').write('summary ')\nprint('wrote the summary')\n" + summary,
                    "scripts/render_leaderboard.py": "open('built', 'a').write('table ')\nprint('wrote LEADERBOARD.md')\n",
                    "one.cells": "android litert-lm org/m short-chat backend=cpu\n"}.items():
                (work / name).parent.mkdir(parents=True, exist_ok=True)
                (work / name).write_text(text, encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if k not in ("BENCH_RAW_ROOT", "BENCH_SUMMARY_LATER")}
            r = subprocess.run([sys.executable, "bench", "matrix", "one.cells", "--ddp", "akita-35", "--campaign", "c"], cwd=work, text=True,
                               env={**env, "STORED": str(stored), "CODE": str(code)}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            built = (work / "built").read_text().split() if (work / "built").exists() else []
        return r.returncode, [line for line in r.stdout.splitlines() if line.strip()], built

    def test_the_reason_is_the_last_line_and_nothing_is_rebuilt_for_nothing(self):
        for stored, code, built in ((0, 1, []), (0, 2, []), (2, 1, ["summary", "table"])):
            with self.subTest(stored=stored, code=code):
                got, lines, made = self.ended(stored, code)
                self.assertEqual((got, lines[-1], made), (code, "error: a made-up reason", built), lines)

    def test_a_run_that_went_well(self):
        code, lines, built = self.ended(2, 0)
        self.assertEqual((code, lines[-1], built), (0, "wrote LEADERBOARD.md", ["summary", "table"]), lines)

    def test_a_table_that_cannot_be_built_is_said_after_a_failure_too(self):
        code, lines, _ = self.ended(2, 1, "raise SystemExit('the summary cannot be read')")
        self.assertEqual(code, 1)
        self.assertIn("the summary cannot be read", lines)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""build_ios_apps.py with stand-ins for Xcode, codesign and the profile reader: no Mac, no network, no signing."""
import contextlib
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import build_ios_apps as b
import mac_build

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = "com.example.bench"
# One stand-in for every tool: it is called by its name. The app it "builds" carries what lies in Vendored and what the
# package file says, as the real build does; TOOLS_BREAK names what goes wrong.
TOOL = r'''#!%s
import json, os, pathlib, plistlib, shutil, subprocess, sys
name, args = pathlib.Path(sys.argv[0]).name, sys.argv[1:]
broken = os.environ.get("TOOLS_BREAK", "")
with open(os.environ["TOOLS_LOG"], "a") as log:
    log.write(json.dumps([name, *args]) + "\n")
after = lambda key: args[args.index(key) + 1]
if name == "xcodebuild" and "-version" in args:
    print("Build version " + ("other" if broken == "compiler" else "27A1"))
elif name == "xcrun" and "--show-sdk-build-version" in args:
    print("other" if broken == "sdk" else "24A1")
elif name == "xcodebuild" and "build" in args:
    app_dir = pathlib.Path(after("-project")).parent
    if broken == "compile":
        print("a.swift:1:1: error: cannot find 'x' in scope"); sys.exit(65)
    if broken == "link":
        print("linker error: no such library"); sys.exit(65)
    said = dict(a.split("=", 1) for a in args if "=" in a and not a.startswith("-"))
    out = pathlib.Path(after("-derivedDataPath")) / "Build/Products/Release-iphoneos/BenchmarkApp.app"
    if out.exists():
        shutil.rmtree(out)
    lib = lambda kind, text: (out / "Frameworks" / f"{kind}.framework").mkdir(parents=True) or \
        (out / "Frameworks" / f"{kind}.framework" / kind).write_text(text)
    llama = (app_dir / "Vendored/llama.xcframework/ios-arm64/llama.framework/llama").read_text()
    lib("llama", "UUID other" if broken == "stale" else llama)
    litert = (app_dir / "Vendored/LiteRT-LM/version").read_text().strip()
    lib("CLiteRTLM", "UUID litert-same" if broken == "same-library" else f"UUID litert-{litert}")
    (out / "BenchmarkApp").write_text(f"{llama} {litert} {said['BENCH_APP_BUILD']}")
    pins = {"litert-lm": {"version": litert}, "llama.cpp": {"version": (app_dir / "Vendored/llama.xcframework.tag").read_text().strip()},
            "mlx-swift": {"version": "lm0"}, "cactus": {"version": "c0" if broken != "other-engine" or litert == "v0.21.0" else "c1"}}
    (out / "engine-pins.json").write_text(json.dumps(pins))
    number = "1" if broken == "number" else said["BENCH_APP_BUILD"]
    (out / "Info.plist").write_bytes(plistlib.dumps({"CFBundleVersion": number, "DTXcodeBuild": "27A1", "DTSDKBuild": "24A1",
                                                     "CFBundleIdentifier": said["PRODUCT_BUNDLE_IDENTIFIER"]}))
elif name == "xcrun":
    assert args[:2] == ["dwarfdump", "--uuid"], args
    print(pathlib.Path(args[2]).read_text())
elif name == "security":
    sys.stdout.buffer.write(pathlib.Path(after("-i")).read_bytes())
elif name == "codesign" and broken == "sign" and "--entitlements" in args:
    print("errSecInternalComponent", file=sys.stderr); sys.exit(1)
''' % sys.executable
PROJECT = """packages:
  mlx-swift-lm:
    url: https://github.com/ml-explore/mlx-swift-lm
    revision: lm0
  mlx-swift:
    url: https://github.com/ml-explore/mlx-swift
    exactVersion: 0.33.0
"""
RIGHTS = {"com.apple.developer.kernel.increased-memory-limit": True}


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text) if isinstance(text, bytes) else path.write_text(text, encoding="utf-8")


class Apps(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root, self.work = self.tmp / "bench", self.tmp / "work"
        app = self.root / mac_build.APP
        write(app / "Sources/a.swift", "a")
        write(app / "patches/p.patch", "p")
        write(app / "project.yml", PROJECT)
        write(app / "BenchmarkApp.entitlements", plistlib.dumps(RIGHTS))
        write(self.root / "apple/YardstickCLI/Sources/y.swift", "y")
        write(self.root / mac_build.RECIPE, "#\n")
        write(self.root / "environment.lock.json", json.dumps({"arms": {
            "litert-lm": {"ios": {"tag": "v0.21.0"}}, "llama.cpp": {"ios": {"tag": "b13368"}},
            "mlx-swift-lm": {"ios": {"revision": "lm0", "mlx_swift": "0.33.0"}}}}))
        write(self.root / mac_build.RESOLVED, json.dumps({"pins": [
            {"identity": "mlx-swift", "state": {"revision": "m0", "version": "0.33.0"}},
            {"identity": "mlx-swift-lm", "state": {"revision": "lm0"}}, {"identity": "jinja", "state": {"revision": "j0"}}]}))
        write(app / "scripts/bootstrap.sh", "echo \"$LITERTLM_TAG $BOOTSTRAP_YARDSTICK_RELEASE\" > \"$1/patched\"\n")
        git = lambda *args: subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                                           check=True, stdout=subprocess.DEVNULL)
        self.download = b.fetch_llama
        git("init", "-q")
        git("add", ".")
        git("commit", "-q", "-m", "one")
        vendored = app / "Vendored"
        write(vendored / "llama.xcframework/ios-arm64/llama.framework/llama", "UUID llama-b13368")
        write(vendored / "llama.xcframework.tag", "b13368\n")
        write(vendored / "llama.xcframework.b1/x", "old")
        write(vendored / "LiteRT-LM/version", "v0.21.0\n")
        write(vendored / "cactus/c", "c")
        write(self.tmp / "p.mobileprovision", plistlib.dumps({
            "Name": "bench", "ExpirationDate": b.datetime.datetime(2999, 1, 1), "Entitlements": {
                **RIGHTS, "application-identifier": f"TEAM.{BUNDLE}", "com.apple.developer.team-identifier": "TEAM", "get-task-allow": True}}))
        write(self.tmp / "signing.json", json.dumps({"identity": "ABC", "profile": str(self.tmp / "p.mobileprovision")}))
        tools = self.tmp / "bin"
        for name in ("xcodebuild", "xcodegen", "xcrun", "security", "codesign"):
            write(tools / name, TOOL)
            (tools / name).chmod(0o755)
        env = {"PATH": f"{tools}:{os.environ['PATH']}", "TOOLS_LOG": str(self.tmp / "log"), "TOOLS_BREAK": "",
               "BENCH_IOS_APPS": str(self.tmp / "apps"), "BENCH_IOS_SIGNING": str(self.tmp / "signing.json")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.apps = self.tmp / "apps"
        # the two downloads: the release's library and the tag's package, as they would lie there
        for name, stand_in in (("fetch_llama", self.llama), ("fetched", self.clone), ("move_mlx", self.mlx),
                               ("litert_tag", lambda folder: (folder / "version").read_text().strip())):
            patch = mock.patch.object(b, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def llama(self, version, target, work):
        write(target / "llama.xcframework/ios-arm64/llama.framework/llama", f"UUID llama-{version}")
        write(target / "llama.xcframework.tag", version + "\n")

    def clone(self, cmd, what):
        self.assertEqual(cmd[:2], ["git", "clone"])
        write(Path(cmd[-1]) / "version", cmd[cmd.index("--branch") + 1] + "\n")

    def mlx(self, version, checkout):
        path = checkout / mac_build.RESOLVED
        data = json.loads(path.read_text())
        data["pins"][0]["state"] = {"revision": "m1", "version": version}
        path.write_text(json.dumps(data))
        return {"mlx-swift": "m1"}

    def main(self, *args, breaks=""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.dict(os.environ, {"TOOLS_BREAK": breaks}):
            code = b.main([args[0], "--root", str(self.root), "--work", str(self.work), *args[1:]] if args[0] != "list"
                          else ["list", "--root", str(self.root)])
        return code, out.getvalue() + err.getvalue()

    def calls(self, name, word=""):
        path = self.tmp / "log"
        lines = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [call for call in lines if call[0] == name and (not word or word in call)]

    def both(self, spec):
        self.assertEqual(self.main("prepare", "pinned", spec)[0], 0)
        self.assertEqual(self.main("build", "pinned")[0], 0)

    def app(self, n):
        return b.app_of(b.table(self.apps)[n]["number"], self.root)[1]

    def week(self, tag="b99999"):
        import iphone_app
        self.both("llama.cpp=b123")
        self.shelf = iphone_app.Shelf("p", self.root)
        self.shelf.write(self.shelf.path, dict(number=self.app(0)["number"]))
        self.publish(tag)

    def publish(self, tag):
        git = lambda *a: subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True)
        plan = dict(platform="iphone", beside=dict(cells="matrices/short.cells", sittings=2))
        write(self.root / b.SCHEDULE, json.dumps(dict(cells="matrices/all.cells", anchors="matrices/anchors.cells",
              devices=dict(p=plan, mac=dict(platform="mac", parts=[dict(cells="matrices/mac.cells")])))))
        write(self.root / "matrices/all.cells", "android llama.cpp m t beside=b9999\n# android llama.cpp m t beside=b999999\n")
        write(self.root / "matrices/mac.cells", f"mac llama.cpp m t beside={tag}\nmac mlx-swift m t beside=9.1.0\n")
        write(self.root / "matrices/short.cells", "ios llama.cpp m t\nios litert-lm m t\n")
        git("add", "matrices", "ops")
        git("commit", "-qm", "lists", "--allow-empty")
        git("update-ref", "refs/remotes/origin/main", "HEAD")
        write(self.root / "matrices/mac.cells", "mac llama.cpp m t beside=b999999\n")

    def test_no_iphone_needs_no_shelf_or_fetch(self):
        write(self.root / b.SCHEDULE, json.dumps(dict(devices=dict(mac=dict(platform="mac")))))
        before = {p: p.read_bytes() for p in self.tmp.rglob("*") if p.is_file()}
        self.assertEqual(self.main("due"), (0, ""))
        self.assertEqual(before, {p: p.read_bytes() for p in self.tmp.rglob("*") if p.is_file()})

    def test_only_the_newest_on_main_from_the_commit_of_the_week(self):
        self.week()
        self.assertIn("would build", self.main("due", "--dry-run")[1])
        self.assertEqual(len(b.table(self.apps)), 1)
        code, said = self.main("due")
        self.assertEqual(code, 0, said)
        app = self.app(1)
        self.assertIn(f"llama.cpp=b99999: built {app['number']}", said)
        self.assertIn("litert-lm: nothing due", said)
        self.assertEqual((app["commit"], app["beside"]), (self.app(0)["commit"], "llama.cpp=b99999"))
        self.assertFalse((self.work / self.app(0)["number"] / "llama.cpp-b99999").exists())
        self.assertIn("there already", self.main("due")[1])
        self.assertEqual(len(self.calls("xcodebuild", "build")), 2)

    def test_the_week_needs_a_number_and_the_same_xcode(self):
        self.week()
        for why in ("compiler", "sdk", "no number"):
            if why == "no number":
                self.shelf.write(self.shelf.path, dict(app="week.app"))
            code, said = self.main("due", breaks=why)
            self.assertEqual((code, len(said.splitlines())), (75, 1))
            self.assertIn("weekly --number", said)
        self.assertEqual(len(self.calls("xcodebuild", "build")), 1)

    def test_an_archive_can_come_later(self):
        self.week()
        with mock.patch.object(b, "fetch_llama", self.download), mock.patch.object(b.release_watch, "said_by", return_value='{"assets":[]}'):
            for _ in range(3):
                self.assertEqual(self.main("due")[0], 75)
        self.assertEqual(self.main("due")[0], 0)

    def test_the_same_error_twice_stops_one_release(self):
        self.week()
        for why, want in (("compile", 75), ("link", 75), ("link", 1), ("", 1)):
            self.assertEqual(self.main("due", breaks=why)[0], want)
        self.assertEqual(len(self.calls("xcodebuild", "build")), 4)
        self.publish("b99998")
        self.assertEqual(self.main("due")[0], 0)
        self.assertEqual(self.app(1)["beside"], "llama.cpp=b99998")

    def test_a_new_commit_can_build_the_same_release(self):
        self.week()
        for want in (75, 1):
            self.assertEqual(self.main("due", breaks="compile")[0], want)
        self.work = self.tmp / "second"
        self.both("llama.cpp=b123")
        self.shelf.write(self.shelf.path, dict(number=self.app(1)["number"]))
        self.assertEqual(self.main("due")[0], 0)
        self.assertEqual(self.app(2)["commit"], self.app(1)["commit"])
        self.assertNotEqual(self.app(2)["commit"], self.app(0)["commit"])

    def test_a_matching_app_built_by_hand_is_enough(self):
        self.week("b99999")
        self.assertEqual(self.main("prepare", "llama.cpp=b99999", "--commit", self.app(0)["commit"])[0], 0)
        self.assertEqual(self.main("build", "llama.cpp=b99999")[0], 0)
        self.assertIn("there already", self.main("due")[1])
        self.assertEqual(len(b.table(self.apps)), 2)

    def test_the_last_app_and_the_ones_still_needed(self):
        self.week()
        self.assertEqual(self.main("build", "llama.cpp=b123")[0], 0)
        self.assertEqual(self.main("due")[0], 0)
        number = self.app(2)["number"]
        self.shelf.write(self.shelf.note, dict(number=number))
        self.publish("b99998")
        self.assertEqual(self.main("due")[0], 0)
        self.assertTrue((self.apps / number).is_dir())
        self.shelf.note.unlink()
        import iphone_beside
        folder = self.root / "results/raw/a-iphone-beside-x"
        write(folder / "compare.json", json.dumps(dict(kind=iphone_beside.KIND, old=self.app(0)["number"], new=number)))
        self.main("due")
        self.assertTrue((self.apps / number).is_dir())
        write(folder / "beside_pairs.json", json.dumps(dict(pairs=[dict(slug="llama_cpp_m_t", counts=True)] * 2)))
        self.main("due")
        self.assertFalse((self.apps / number).exists())
        self.assertEqual([self.app(n)["beside"] for n in (0, 1, 3)], [None, "llama.cpp=b123", "llama.cpp=b99998"])

    def test_four_apps_that_differ_in_one_engine_each(self):
        specs = ("pinned", "litert-lm=v0.20.1", "llama.cpp=b13642", "mlx-swift=0.33.1")
        self.assertEqual(self.main("prepare", *specs)[0], 0)
        code, said = self.main("build", *specs)
        self.assertEqual(code, 0, said)
        rows = b.table(self.apps)
        self.assertEqual([r["number"].split(".")[1] for r in rows], ["1", "2", "3", "4"])
        self.assertEqual([(r["beside"], r["litert-lm"], r["llama.cpp"], r["mlx-swift"]) for r in rows], [
            ("-", "v0.21.0", "b13368", "0.33.0"), ("litert-lm=v0.20.1", "v0.20.1", "b13368", "0.33.0"),
            ("llama.cpp=b13642", "v0.21.0", "b13642", "0.33.0"), ("mlx-swift=0.33.1", "v0.21.0", "b13368", "0.33.1")])
        pinned, litert, _, mlx = (self.app(n) for n in range(4))
        self.assertEqual(litert["litert_caches"], f"litert-v0.20.1-{litert['number']}")
        self.assertNotEqual(pinned["litert_caches"], mlx["litert_caches"])
        # the records of the app with another MLX name the release and both packages; the pinned app's stamp is as it was
        pins = json.loads((self.apps / mlx["number"] / b.PRODUCT / "engine-pins.json").read_text())["mlx-swift"]
        self.assertEqual(pins["version"], "0.33.1")
        self.assertIn("mlx-swift 0.33.1 with mlx-swift-lm lm0", pins["artifact"])
        self.assertEqual(json.loads((self.apps / pinned["number"] / b.PRODUCT / "engine-pins.json").read_text())["mlx-swift"], {"version": "lm0"})
        self.assertEqual(mlx["mlx_commits"], {"mlx-swift": "m1", "mlx-swift-lm": "lm0"})
        self.assertIn("litert-lm v0.20.1", self.main("list")[1])
        for name, tag in (("litert-lm-v0.20.1", "v0.20.1"), ("pinned", "v0.21.0")):   # the patches of the tag that is there, in every app
            self.assertEqual((self.work / name / "checkout" / mac_build.APP / "patched").read_text(), f"{tag} 1\n")
        self.assertFalse((self.work / "pinned/checkout" / b.VENDORED / "llama.xcframework.b1").exists())

    def test_nothing_is_asked_of_the_apple_account(self):
        self.both("llama.cpp=b13642")
        for call in self.calls("xcodebuild"):
            self.assertFalse([a for a in call if "Provisioning" in a or "DEVELOPMENT_TEAM" in a])
        build, = self.calls("xcodebuild", "build")
        self.assertIn("CODE_SIGNING_ALLOWED=NO", build)
        self.assertIn(f"PRODUCT_BUNDLE_IDENTIFIER={BUNDLE}", build)
        self.assertIn("-disableAutomaticPackageResolution", build)
        signed = self.calls("codesign", "--sign")
        self.assertEqual(Path(signed[-1][-1]).name, b.PRODUCT)   # what is inside first, the app last
        self.assertIn("--entitlements", signed[-1])
        rights = plistlib.loads((self.work / "pinned/entitlements.plist").read_bytes())
        self.assertEqual(rights["application-identifier"], f"TEAM.{BUNDLE}")
        self.assertTrue(rights["com.apple.developer.kernel.increased-memory-limit"])

    def test_a_second_call_builds_nothing_again(self):
        self.both("llama.cpp=b13642")
        first = len(self.calls("xcodebuild"))
        self.assertEqual(self.main("prepare", "pinned", "llama.cpp=b13642")[0], 0)
        self.assertEqual(self.main("build", "pinned")[0], 0)
        self.assertEqual(len(self.calls("xcodebuild")), first)

    def test_a_build_that_was_cut_goes_on_under_its_number(self):
        self.assertEqual(self.main("prepare", "pinned", "llama.cpp=b13642")[0], 0)
        code, said = self.main("build", "pinned", breaks="compile")
        self.assertEqual(code, 1)
        self.assertIn("error: cannot find 'x' in scope", said)
        self.assertEqual(b.table(self.apps), [])
        self.assertEqual(self.main("build", "pinned", "llama.cpp=b13642")[0], 0)
        self.assertEqual([r["number"].split(".")[1] for r in b.table(self.apps)], ["1", "2"])
        folders = {call[call.index("-derivedDataPath") + 1] for call in self.calls("xcodebuild", "build")}
        self.assertEqual(len(folders), 2)

    def test_no_app_appears_when_it_is_not_what_was_asked_for(self):
        for breaks, spec, word in (("number", "pinned", "says number 1"), ("stale", "pinned", "not the one that was put there"),
                                   ("sign", "pinned", "codesign of the app"),
                                   ("same-library", "litert-lm=v0.20.1", "carries the library of the pinned app"),
                                   ("other-engine", "litert-lm=v0.20.1", "in more than litert-lm: cactus")):
            with self.subTest(breaks):
                self.setUp()
                self.assertEqual(self.main("prepare", "pinned", "litert-lm=v0.20.1")[0], 0)
                if spec != "pinned":
                    self.assertEqual(self.main("build", "pinned", breaks=breaks)[0], 0)
                code, said = self.main("build", spec, breaks=breaks)
                self.assertEqual(code, 1, said)
                self.assertIn(word, said)
                self.assertEqual(len(b.table(self.apps)), 0 if spec == "pinned" else 1)

    def test_the_pinned_app_comes_first(self):
        self.assertEqual(self.main("prepare", "pinned", "llama.cpp=b13642")[0], 0)
        code, said = self.main("build", "llama.cpp=b13642")
        self.assertEqual(code, b.WAITS)
        self.assertIn("the pinned app of this work folder comes first", said)
        self.assertEqual(self.main("build", "mlx-swift=0.33.1")[0], b.WAITS)   # not prepared

    def test_code_that_changed_between_the_two_apps(self):
        self.both("llama.cpp=b13642")
        write(self.work / "llama.cpp-b13642/checkout" / mac_build.APP / "Sources/a.swift", "b")
        code, said = self.main("build", "llama.cpp=b13642")
        self.assertEqual(code, 1)
        self.assertIn("in more than llama.cpp: code", said)

    def test_a_pinned_app_with_other_engines_than_the_lock(self):
        write(self.root / b.VENDORED / "llama.xcframework.tag", "b12986\n")
        self.assertEqual(self.main("prepare", "pinned")[0], 0)
        code, said = self.main("build", "pinned")
        self.assertEqual(code, 1)
        self.assertIn("llama.cpp b12986 and not b13368", said)
        self.assertEqual(b.table(self.apps), [])

    def test_the_version_the_pinned_app_has(self):
        self.both("llama.cpp=b13368")
        code, said = self.main("build", "llama.cpp=b13368")
        self.assertEqual(code, 1)
        self.assertIn("already has llama.cpp b13368", said)

    def test_a_profile_that_does_not_fit(self):
        self.assertEqual(self.main("prepare", "pinned")[0], 0)
        path = self.tmp / "p.mobileprovision"
        good = plistlib.loads(path.read_bytes())
        for change, word in (({"ExpirationDate": b.datetime.datetime(2020, 1, 1)}, "ends on 2020-01-01"),
                             ({"Entitlements": {**good["Entitlements"], "application-identifier": "TEAM.*"}}, "every app of its team"),
                             ({"Entitlements": {k: v for k, v in good["Entitlements"].items() if k not in RIGHTS}}, "does not allow")):
            with self.subTest(word):
                path.write_bytes(plistlib.dumps({**good, **change}))
                code, said = self.main("build", "pinned")
                self.assertEqual(code, 1)
                self.assertIn(word, said)
                self.assertEqual(b.table(self.apps), [])

    def test_a_damaged_app_is_built_again_and_kept_aside(self):
        self.both("llama.cpp=b13642")
        number = b.table(self.apps)[0]["number"]
        (self.apps / number / b.PRODUCT / "BenchmarkApp").write_text("x")
        self.assertEqual(b.damaged(self.apps / number), f"{b.PRODUCT}/BenchmarkApp")
        self.assertEqual(self.main("build", "pinned")[0], 0)
        self.assertIsNone(b.damaged(self.apps / number))
        self.assertEqual(len(list(self.apps.glob(".*damaged*"))), 1)

    def test_numbers_only_grow(self):
        self.assertEqual([b.next_number(self.apps, d) for d in ("20261224", "20261224", "20261225")], ["20261224.1", "20261224.2", "20261225.1"])
        with self.assertRaises(b.Stop):
            b.next_number(self.apps, "20261224")
        self.assertLess(b.number_key("20261224.2"), b.number_key("20261224.10"))
        with self.assertRaises(ValueError):
            b.number_key("1")

    def test_a_work_folder_holds_one_commit(self):
        self.assertEqual(self.main("prepare", "pinned")[0], 0)
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "two"], check=True)
        code, said = self.main("prepare", "pinned")
        self.assertEqual(code, 1)
        self.assertIn("name another --work folder", said)


class Download(unittest.TestCase):
    """fetch_llama against a made-up release: the archive has to be the one GitHub names."""

    def test_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            write(tmp / "a/build-apple/llama.xcframework/ios-arm64/x", "new")
            shutil.make_archive(str(tmp / "zip"), "zip", tmp / "a")
            digest = "sha256:" + mac_build.sha256(tmp / "zip.zip")
            for said, ok in ((digest, True), ("sha256:" + "0" * 64, False), (None, False)):
                work, target = Path(tempfile.mkdtemp(dir=tmp)), Path(tempfile.mkdtemp(dir=tmp))
                write(target / "llama.xcframework/old", "old")

                asset = {"name": "llama-b2-xcframework.zip", "digest": said, "size": (tmp / "zip.zip").stat().st_size}
                with mock.patch.object(b.release_watch, "said_by", lambda cmd, what: json.dumps({"assets": [asset]})), \
                        mock.patch.object(b, "fetched", lambda cmd, what: shutil.copyfile(tmp / "zip.zip", cmd[cmd.index("-o") + 1])):
                    if ok:
                        b.fetch_llama("b2", target, work)
                        self.assertEqual((target / "llama.xcframework/ios-arm64/x").read_text(), "new")
                        self.assertFalse((target / "llama.xcframework/old").exists())
                        self.assertEqual((target / "llama.xcframework.tag").read_text(), "b2\n")
                    else:
                        with self.assertRaises(b.Stop):
                            b.fetch_llama("b2", target, work)
                        self.assertTrue((target / "llama.xcframework/old").exists())

    def test_a_download_that_was_cut_goes_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            write(tmp / "curl", """#!/bin/bash
for a in "$@"; do case "$a" in https*) url="$a" ;; esac; done
while [ "$1" != -o ]; do [ "$1" = -C ] && more=1; shift; done
have=$(cat "$2" 2>/dev/null | wc -c); [ -n "$more" ] || have=0
[ "$have" -lt 10 ] || { echo "curl: (22) The requested URL returned error: 416"; exit 22; }
printf '%s' 0123456789 | tail -c +$((have + 1)) | head -c ${STOP:-10} >> "$2"
[ -z "$STOP" ] || { echo "curl: (28) timed out"; exit 28; }
""")
            (tmp / "curl").chmod(0o755)
            archive = tmp / "f"
            get = lambda: b.fetched(["curl", "-fsSL", "-C", "-", "-o", archive, "https://x"], "f")
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}:{os.environ['PATH']}", "STOP": "4"}):
                with self.assertRaises(b.Stop) as stop:
                    get()
                self.assertEqual(stop.exception.code, b.WAITS)
                os.environ.pop("STOP")
                get()
            self.assertEqual(archive.read_text(), "0123456789")
            with mock.patch.object(b, "FETCH_S", 0.2), self.assertRaises(b.Stop) as stop:
                b.fetched(["sleep", "5"], "f")
            self.assertEqual(stop.exception.code, b.WAITS)


if __name__ == "__main__":
    unittest.main()

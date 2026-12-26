#!/usr/bin/env python3
"""The Mac program with a newer release of MLX Swift or llama.cpp: scripts/mac_build.py (what a program was built from) and
scripts/build_mac_beside.py (the second program of a pair). The real build script runs with a stand-in Xcode, a made-up
llama.cpp release comes from a stand-in GitHub; no Mac, no network (runs on Linux).

  python3 scripts/test_build_mac_beside.py
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import URLError
import zipfile

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import bench_setup  # noqa: E402
import build_mac_beside as builder  # noqa: E402
import dashboard_job  # noqa: E402
import mac_build  # noqa: E402
import mac_beside  # noqa: E402
import mac_program  # noqa: E402
import pin_bump  # noqa: E402
import release_programs  # noqa: E402
import release_watch  # noqa: E402

LM, NEWER_LM, SWIFT, NEW_SWIFT = "a" * 40, "b" * 40, "1" * 40, "2" * 40
PROJECT = f"""name: App
packages:
  mlx-swift-lm:
    url: https://github.com/ml-explore/mlx-swift-lm
    # a comment that stays
    revision: {LM}
  mlx-swift:
    url: https://github.com/ml-explore/mlx-swift
    exactVersion: 0.33.0
  swift-tokenizer:
    from: "1.0.0"
targets:
  yardstick:
    type: tool
"""
TAKES = '  dependencies: [.package(url: "https://github.com/ml-explore/mlx-swift", {}("{}")),'
MINOR = TAKES.replace('("{}")', '(from: "{}")')
# what xcodebuild leaves: the program says which MLX the project file asked for, and the framework lies beside it as it was given
XCODEBUILD = """#!/usr/bin/env python3
import json, os, plistlib, re, shutil, sys
from pathlib import Path
args = sys.argv[1:]
app = Path(args[args.index("-project") + 1]).parent
products = Path(args[args.index("-derivedDataPath") + 1]) / "Build/Products/Release"
if os.environ.get("FAKE_FAIL"):
    print("Sources/A.swift:3:1: error: cannot find 'x' in scope"); sys.exit(65)
version = re.search(r"exactVersion: (\\S+)", (app / "project.yml").read_text())[1]
products.mkdir(parents=True, exist_ok=True)
(products / "yardstick").write_text(f"#!/bin/sh\\n# {version}{os.environ.get('FAKE_AGAIN', '')}\\necho yardstick flavor=full harness=r4\\n")
(products / "yardstick").chmod(0o755)
(products / "Cmlx.o").write_text("object")
(products / "libengine.dylib").write_text("library")
vendored = app / "Vendored"
if not os.environ.get("FAKE_OLD_LIBRARY") or not (products / "llama.framework").exists():
    shutil.rmtree(products / "llama.framework", ignore_errors=True)
    shutil.copytree(Path(os.environ.get("FAKE_OLD_LIBRARY") or vendored / "llama.xcframework/macos-arm64_x86_64/llama.framework"),
                    products / "llama.framework", symlinks=True)
tag = (vendored / "llama.xcframework.tag").read_text().strip()
plist = products / "mlx-swift_Cmlx.bundle/Contents/Info.plist"
plist.parent.mkdir(parents=True, exist_ok=True)
plist.write_bytes(plistlib.dumps({"DTXcodeBuild": os.environ.get("FAKE_XCODE", "27A1"), "DTSDKBuild": "26A1"}))
(vendored / "engine-pins.json").write_text(json.dumps({
    "mlx-swift": {"version": re.search(r"revision: (\\S+)", (app / "project.yml").read_text())[1]},
    "llama.cpp": {"version": tag, "artifact": os.environ.get("FAKE_ARTIFACT", f"llama-{tag}-xcframework.zip")}}))
if os.environ.get("FAKE_LIST"):     # the list holds every package at first, and only what is used once the packages lie there
    listed, packages = app / "BenchmarkApp.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved", products.parents[2] / "SourcePackages"
    pins, how = [pin for pin in json.loads(listed.read_text())["pins"] if pin["identity"] != "unused"], os.environ["FAKE_LIST"]
    if how == "other":
        pins[-1]["state"] = {"revision": "5" * 40, "version": "1.0.1"}
    listed.write_text(json.dumps({"pins": pins + [{"identity": "unused", "state": {"revision": "4" * 40}}] * (how != "1" or not packages.is_dir()), "version": 3}))
    packages.mkdir(exist_ok=True)
if os.environ.get("FAKE_EDIT"):
    (app / "Sources/A.swift").write_text("edited while it was built")
print("** BUILD SUCCEEDED **")
"""


def framework(version, put, link, top="llama.xcframework/macos-arm64_x86_64/llama.framework"):
    """The parts of a llama.cpp framework that matter here."""
    put(f"{top}/Versions/A/llama", f"the library of {version}")
    put(f"{top}/Versions/A/Headers/llama.h", f"header of {version}")
    link(f"{top}/Versions/Current", "A")
    link(f"{top}/llama", "Versions/Current/llama")


def release_zip(version):
    """The archive of a release, with links as the project's own has them."""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as packed:
        def link(name, target):
            member = zipfile.ZipInfo(f"build-apple/{name}")
            member.create_system, member.external_attr = 3, 0o120755 << 16
            packed.writestr(member, target)
        framework(version, lambda name, text: packed.writestr(f"build-apple/{name}", text), link)
    return data.getvalue()


class Repo(unittest.TestCase):
    """A small checkout with its own program, built by the real scripts/build_yardstick_mac.sh."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name).resolve()
        self.root = self.work / "repo"
        put = lambda name, text: ((self.root / name).parent.mkdir(parents=True, exist_ok=True), (self.root / name).write_text(text))
        put(mac_build.PROJECT, PROJECT)
        put(mac_build.RESOLVED, json.dumps({"pins": [
            {"identity": "mlx-swift", "state": {"revision": SWIFT, "version": "0.33.0"}},
            {"identity": "mlx-swift-lm", "state": {"revision": LM}},
            {"identity": "swift-tokenizer", "state": {"revision": "3" * 40, "version": "1.0.0"}}], "version": 3}))
        put("ios/BenchmarkApp/Sources/A.swift", "let a = 1\n")
        put("ios/BenchmarkApp/patches/one.patch", "patch\n")
        put("apple/YardstickCLI/Sources/main.swift", "main()\n")
        put("ops/beside-pins.json", json.dumps({"_about": "x", "mlx-lm": {"0.33.0": {}}}, indent=2) + "\n")
        put("environment.lock.json", "{}")
        put(".gitignore", ".build/\nios/BenchmarkApp/Vendored/\n")
        for name in ("build_yardstick_mac.sh", "mac_build.py"):
            (self.root / "scripts").mkdir(exist_ok=True)
            shutil.copy(SCRIPTS / name, self.root / "scripts" / name)
        self.git("init", "-q")
        self.commit("one")
        elsewhere = self.work / "elsewhere/LiteRT-LM"
        elsewhere.mkdir(parents=True)
        (elsewhere / "Package.swift").write_text("package")
        (elsewhere / "swift").mkdir()       # what the build script asks for: one of our patches makes this method public
        (elsewhere / "swift/Engine.swift").write_text("  public func initializeForBenchmark(prefillTokens: Int")
        vendored = self.root / builder.VENDORED
        lay = lambda name, text: ((vendored / name).parent.mkdir(parents=True, exist_ok=True), (vendored / name).write_text(text))
        framework("b13368", lay, lambda name, target: (vendored / name).symlink_to(target))
        lay("llama.xcframework.tag", "b13368\n")
        lay("llama.xcframework.b12986/one", "the framework before that, kept")
        lay("llama.xcframework.tag.b12986", "b12986\n")
        (vendored / "LiteRT-LM").symlink_to(elsewhere)
        tools = self.work / "bin"
        tools.mkdir()
        (tools / "xcodegen").write_text("#!/bin/sh\n")
        (tools / "xcodebuild").write_text(XCODEBUILD)
        for tool in tools.iterdir():
            tool.chmod(0o755)
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("YS_", "DD_", "BENCH_", "GIT_"))}
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        enter(patch.dict(os.environ, {**clean, "PATH": f"{tools}:{os.environ['PATH']}"}, clear=True))
        self.asked = []
        self.tags = {("mlx-swift", "0.33.1"): NEW_SWIFT, ("mlx-swift", "0.34.0"): NEW_SWIFT, ("mlx-swift-lm", "3.34.0"): NEWER_LM}
        self.manifests = {LM: MINOR.format(".upToNextMinor", "0.33.0"), NEWER_LM: MINOR.format(".upToNextMinor", "0.34.0")}
        enter(patch.object(release_watch, "said_by", self.said_by))
        enter(patch.object(release_watch, "newest_release", lambda repo: ("3.34.0", None)))
        self.zip = release_zip("b13642")
        self.assets = [{"name": "llama-b13642-bin-macos-arm64.tar.gz"}, {
            "name": "llama-b13642-xcframework.zip", "size": len(self.zip), "digest": f"sha256:{hashlib.sha256(self.zip).hexdigest()}"}]
        enter(patch.object(pin_bump, "urlopen", self.urlopen))

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=a", "-c", "user.email=a@b", *args], check=True,
                              stdout=subprocess.PIPE, text=True).stdout.strip()

    def commit(self, text):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", text)
        return self.git("rev-parse", "HEAD")

    def urlopen(self, url, timeout):
        self.asked.append(url)
        answer = contextlib.closing(io.BytesIO(self.zip))
        answer.thing.headers = {}
        return answer

    def said_by(self, command, what):
        self.asked.append(command[0])
        if command[0] == "gh":
            self.assertEqual(command[1:], ["api", "repos/ggml-org/llama.cpp/releases/tags/b13642"])
            return json.dumps({"assets": self.assets})
        if command[0] == "git":
            package, tag = command[3].rsplit("/", 1)[1], command[4]
            sha = self.tags.get((package, tag))
            return f"{'9' * 40}\trefs/tags/{tag}\n{sha}\trefs/tags/{tag}^{{}}\n" if sha else ""
        return self.manifests[command[-1].split("/")[-2]]

    def pinned(self, **env):
        with patch.dict(os.environ, env):
            ran = subprocess.run(["bash", str(self.root / "scripts/build_yardstick_mac.sh")], stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True)
        self.assertEqual(ran.returncode, 0, ran.stdout)
        self.said = ran.stdout
        return Path(ran.stdout.splitlines()[-1])

    def build(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = builder.main([*args, "--root", str(self.root)])
        return code, out.getvalue().strip(), err.getvalue().strip()

    def beside(self):
        place = mac_program.beside_root(self.root)
        return sorted(p.name for p in place.iterdir() if not p.name.startswith(".")) if place.exists() else []


class Witness(Repo):
    def test_what_the_program_was_built_from(self):
        program = self.pinned()
        said = mac_build.read(program)
        self.assertEqual((said["recipe"], said["commit"], said["code"], said["mlx-swift"], said["mlx-swift-lm"], said["xcode"], said["sdk"]),
                         ("scripts/build_yardstick_mac.sh", self.git("rev-parse", "HEAD"), mac_build.code(self.root), "0.33.0", LM, "27A1", "26A1"))
        self.assertEqual(said["program_sha256"], mac_build.sha256(program))
        program.write_text("another program")
        self.assertEqual(mac_build.read(program), {})

    def test_a_program_is_behind_once_the_code_has_moved(self):
        program = self.pinned()
        resolved, source, beside = self.root / mac_build.RESOLVED, self.root / "ios/BenchmarkApp/Sources/A.swift", program.parent / mac_build.NAME

        def asked():
            out = io.StringIO()
            with patch.object(mac_build, "ROOT", self.root), contextlib.redirect_stdout(out):
                code = mac_build.main(["fresh"])
            return code, out.getvalue().strip()
        self.assertEqual(asked(), (0, ""))
        resolved.write_text(resolved.read_text().replace("1.0.0", "1.0.1"))      # git put the project's own list back: the program is what it was
        self.assertEqual(asked(), (0, ""))
        source.write_text(source.read_text() + "// more\n")
        code, why = asked()
        self.assertEqual((code, why.split(", on ")[0]), (1, "it was built from other code"))
        with patch.dict(os.environ, {"YS_BIN": str(program)}):
            self.assertEqual(asked(), (0, ""))                                   # named by hand: whoever named it chose it
        self.pinned()
        self.assertEqual(asked(), (0, ""))
        project, one, packages = self.root / mac_build.PROJECT, self.root / "ios/BenchmarkApp/patches/one.patch", program.parent / "Package.resolved"
        said = project.read_text()
        project.write_text(said.replace("0.33.0", "0.33.1"))
        self.assertEqual(asked(), (1, "it holds mlx-swift 0.33.0, and this checkout pins 0.33.1"))
        project.write_text(said)
        one.write_text("another patch\n")                                        # the build does not apply it: a new program would have the old one
        code, why = asked()
        self.assertEqual((code, why.split("; ")[1]), (3, "ios/BenchmarkApp/patches changed since: run ios/BenchmarkApp/scripts/bootstrap.sh, then scripts/build_yardstick_mac.sh"))
        one.write_text("patch\n")
        packages.unlink()
        self.assertEqual(asked(), (1, "no Package.resolved says which packages are in it"))
        self.pinned()
        self.assertEqual(asked(), (0, ""))
        beside.unlink()
        self.assertEqual(asked(), (1, "no BUILD.json says what it was built from"))

    def test_the_hash_moves_with_everything_but_mlx(self):
        before = mac_build.code(self.root)
        project, resolved = self.root / mac_build.PROJECT, self.root / mac_build.RESOLVED

        def after(path, old, new):
            text = path.read_text()
            self.assertIn(old, text)
            path.write_text(text.replace(old, new))
            found = mac_build.code(self.root)
            path.write_text(text)
            return found
        for path, old, new in ((project, "exactVersion: 0.33.0", "exactVersion: 0.33.1"), (project, f"revision: {LM}", f"revision: {NEWER_LM}"),
                               (resolved, SWIFT, NEW_SWIFT), (resolved, LM, NEWER_LM)):
            with self.subTest(mlx=new):
                self.assertEqual(after(path, old, new), before)
        for path, old, new in ((project, "type: tool", "type: app"), (resolved, "1.0.0", "1.0.1"),
                               (self.root / "ios/BenchmarkApp/Sources/A.swift", "1", "2"), (self.root / "ios/BenchmarkApp/patches/one.patch", "patch", "x"),
                               (self.root / "apple/YardstickCLI/Sources/main.swift", "main", "start"),
                               (self.root / "scripts/build_yardstick_mac.sh", "ARCHS=arm64", "ARCHS=arm64e")):
            with self.subTest(changed=path.name):
                self.assertNotEqual(after(path, old, new), before)
        with self.subTest("a new file"):
            (self.root / "ios/BenchmarkApp/Sources/B.swift").write_text("")
            self.assertNotEqual(mac_build.code(self.root), before)
        (self.root / "ios/BenchmarkApp/Sources/B.swift").rename(self.root / "ios/BenchmarkApp/Sources/.B.swift.swp")
        self.assertEqual(mac_build.code(self.root), before)
        with self.subTest("extra conditions"), patch.dict(os.environ, {"YS_SWIFT_CONDITIONS": "X"}):
            self.assertNotEqual(mac_build.code(self.root), before)

    def test_what_has_to_be_the_same_in_a_pair(self):
        said = mac_build.read(self.pinned())
        self.assertEqual(mac_build.differs(said, {**said, "mlx-swift": "0.33.1", "commit": "other", "program_sha256": "other"}), [])
        for name in ("recipe", "code", "xcode", "sdk"):
            for other in ("other", None):
                with self.subTest(name, other=other):
                    self.assertEqual(len(mac_build.differs(said, {**said, name: other})), 1)
                    self.assertEqual(len(mac_build.differs({**said, name: other}, {**said, name: other})), 0 if other else 1)

    def test_code_that_changes_during_the_build_leaves_no_word(self):
        program = self.pinned(FAKE_EDIT="1")
        self.assertTrue(program.is_file())  # the build itself stands
        self.assertIn("no BUILD.json", self.said)
        self.assertEqual(mac_build.read(program), {})


class Renew(Repo):
    """mac_build.py renew: the program of a checkout whose code has moved."""

    def setUp(self):
        super().setUp()
        project = self.root / mac_build.APP / "BenchmarkApp.xcodeproj/project.pbxproj"
        project.write_text("as committed")
        (self.root / mac_build.APP / "Sources/Info.plist").write_text("as committed")
        (self.work / "bin/xcodegen").write_text(f"#!/bin/sh\necho once >> '{self.work}/builds'\necho as xcodegen writes it > BenchmarkApp.xcodeproj/project.pbxproj\n")
        shutil.copy(SCRIPTS / "mac_program.py", self.root / "scripts/mac_program.py")
        self.commit("the project's files")
        self.program = self.pinned()
        self.git("checkout", "-q", "HEAD", "--", mac_build.APP)
        (self.work / "builds").unlink()

    def move(self, root=None):
        """The benchmark's own code goes on."""
        ((root or self.root) / "apple/YardstickCLI/Sources/main.swift").write_text("main() // more\n")
        if not root:
            self.commit("more")

    def renew(self, *args, root=None):
        out = io.StringIO()
        with patch.object(mac_build, "ROOT", root or self.root), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = mac_build.main(["renew", *map(str, args)])
        builds = self.work / "builds"
        times = len(builds.read_text().splitlines()) if builds.exists() else 0
        builds.unlink(missing_ok=True)
        self.assertEqual(self.git("status", "--porcelain"), "", "what a build writes into the repository is put back")
        return code, out.getvalue().strip(), times

    def test_it_is_built_again_when_the_code_moved(self):
        self.assertEqual(self.renew(), (0, "", 0))
        was = mac_build.sha256(self.program)
        self.move()
        for environ, times in ({"FAKE_AGAIN": "2"}, 1), ({"FAKE_AGAIN": "3", "FAKE_LIST": "whole"}, 2):     # the first build can move the list of packages
            with self.subTest(environ), patch.dict(os.environ, environ):
                (self.program.parent / mac_build.NAME).unlink()
                code, said, n = self.renew("--dry-run")
                self.assertEqual((code, said, n), (0, "no BUILD.json says what it was built from: it would be built again", 0))
                code, said, n = self.renew()
                self.assertEqual((code, said, n), (0, "no BUILD.json says what it was built from: it is built again", times))
                self.assertEqual((mac_build.state(self.root), mac_build.read(self.program)["commit"]), ((0, ""), self.git("rev-parse", "HEAD")))
                self.assertNotEqual(mac_build.sha256(self.program), was)
        with self.subTest("the build fails"), patch.dict(os.environ, {"FAKE_FAIL": "1"}):
            (self.program.parent / mac_build.NAME).unlink()
            code, said, n = self.renew()
            self.assertEqual((code, said.splitlines()[-1], n), (2, f"the build failed, see {self.root}/.build/renew-mac.log", 1))
            self.assertIn("cannot find 'x' in scope", (self.root / ".build/renew-mac.log").read_text())
        with self.subTest("a program that somebody chose"), patch.dict(os.environ, {"YS_BIN": str(self.program)}):
            self.assertEqual(self.renew(), (0, "", 0))

    def test_the_program_of_another_checkout_takes_its_place(self):
        other = self.work / "other"
        shutil.copytree(self.root, other, symlinks=True)
        theirs = mac_program.find(other, {}).path.parent
        why = "it was built from other code"
        self.move()
        with patch.dict(os.environ, {"FAKE_FAIL": "1"}):          # no build helps here
            code, said, _ = self.renew("--from", other)
            self.assertEqual((code, said.split(", on ")[0]), (2, why), "the other one is as old")
            self.move(other)
        built = subprocess.run(["bash", str(other / "scripts/build_yardstick_mac.sh")], env={**os.environ, "FAKE_AGAIN": " theirs"}, stdout=subprocess.PIPE, text=True)
        self.assertEqual(built.returncode, 0, built.stdout)
        (self.work / "builds").unlink()
        pins, said = theirs / "engine-pins.json", (theirs / "engine-pins.json").read_text()
        with patch.dict(os.environ, {"FAKE_FAIL": "1"}):
            pins.write_text(said.replace("b13368", "b13642"))
            self.assertEqual(self.renew("--from", other)[0], 2, "another engine is in it")
            pins.write_text(said)
            was = mac_build.sha256(self.program)
            code, words, n = self.renew("--from", self.work / "nothing", "--from", other, "--dry-run")
            self.assertEqual((code, words.split(": ")[-1], n, mac_build.sha256(self.program)), (0, f"the program of {other} would take its place", 0, was))
            one = self.root / "ios/BenchmarkApp/patches/one.patch"      # the build applies no patch: only a program that has it helps
            for checkout in (self.root, other):
                (checkout / "ios/BenchmarkApp/patches/one.patch").write_text("another patch\n")
            self.commit("a patch")
            self.assertEqual((self.renew()[0], self.renew("--dry-run")[0], one.read_text()), (3, 3, "another patch\n"))
        self.assertEqual(subprocess.run(["bash", str(other / "scripts/build_yardstick_mac.sh")], stdout=subprocess.PIPE).returncode, 0)
        (self.work / "builds").unlink()
        code, words, n = self.renew("--from", other)
        self.assertEqual((code, words.split(": ")[-1], n), (0, f"the program of {other} took its place", 0))
        self.assertEqual((mac_build.state(self.root), mac_build.sha256(self.program)), ((0, ""), mac_build.sha256(theirs / "yardstick")))
        self.assertEqual([p.name for p in self.program.parent.parent.iterdir()], ["Release"])

    def test_the_job_asks_before_it_measures(self):
        logged, settings = [], self.work / "local-paths.json"
        with patch.object(dashboard_job, "ROOT", str(self.root)), patch.object(dashboard_job, "LOCAL_PATHS", str(settings)), \
                patch.object(dashboard_job, "log", logged.append), patch.object(dashboard_job, "mac_guard", lambda: None), \
                patch.object(dashboard_job, "hdd_gate", lambda *a: None), patch.object(dashboard_job, "sh", self.sh):
            self.assertEqual((dashboard_job.preflight_mac({}, False), logged), ({}, []))
            self.move()
            self.assertEqual(dashboard_job.preflight_mac({}, True), {})
            self.assertRegex(logged.pop(), "^the Mac's program: it was built from other code, on .*: it would be built again \\[dry-run\\]$")
            with patch.dict(os.environ, {"FAKE_FAIL": "1"}), self.assertRaisesRegex(
                    dashboard_job.NotReady, "^the Mac's program is not of this checkout's code: the build failed, see "):
                dashboard_job.preflight_mac({}, False)
            self.assertEqual(dashboard_job.preflight_mac({}, False), {})
            self.assertEqual((mac_build.state(self.root), len(logged)), ((0, ""), 1))
            for given, asked in ({"checkouts": ["~/one", 3, "/two"]}, ["--from", os.path.expanduser("~/one"), "--from", "/two"]), ({"checkouts": "x"}, []), ([], []):
                settings.write_text(json.dumps(given))
                with patch.object(dashboard_job, "sh", lambda command, timeout: self.assertEqual(command[2:], ["renew", *asked]) or (0, "")):
                    dashboard_job.mac_program_now(False)

    def sh(self, command, timeout, real=dashboard_job.sh):
        return (0, "") if command[1:2] == ["doctor"] else real(command, timeout)


class Build(Repo):
    def test_the_same_program_with_mlx_moved(self):
        pinned = mac_build.read(self.pinned())
        commit = self.commit_more()  # main goes on; the second program is built from the pinned one's commit
        code, folder, err = self.build("0.33.1", "--register")
        self.assertEqual((code, err), (0, ""))
        folder = Path(folder)
        said = json.loads((folder / "BUILD.json").read_text())
        self.assertNotEqual(commit, pinned["commit"])
        self.assertEqual((said["commit"], said["code"], said["mlx-swift"], said["mlx-swift-lm"]), (pinned["commit"], pinned["code"], "0.33.1", LM))
        self.assertEqual(mac_build.differs(said, pinned), [])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), sorted([
            "BUILD.json", mac_build.FILES, "Package.resolved", "engine-pins.json", "libengine.dylib", "llama.framework", "mlx-swift_Cmlx.bundle", "yardstick"]))
        self.assertEqual(os.readlink(folder / "llama.framework/Versions/Current"), "A")
        self.assertIsNone(bench_setup.damaged(folder, mac_build.FILES))
        # the program stamps its records from this file: the release, and how to build both programs again
        text = f"mlx-swift {{}} with mlx-swift-lm {LM}, built by scripts/build_yardstick_mac.sh at {pinned['commit']}, program sha256:{{}}"
        self.assertEqual(mac_program.read_json(folder / "engine-pins.json")["mlx-swift"], {"version": "0.33.1", "artifact":
                         f"{text.format('0.33.1', said['program_sha256'])}; beside {text.format('0.33.0', pinned['program_sha256'])}"})
        self.assertEqual(mac_build.resolved(folder / "Package.resolved"), {
            "mlx-swift": {"revision": NEW_SWIFT, "version": "0.33.1"}, "mlx-swift-lm": {"revision": LM},
            "swift-tokenizer": {"revision": "3" * 40, "version": "1.0.0"}})
        pins = json.loads((self.root / "ops/beside-pins.json").read_text())
        self.assertEqual({k: pins[k] for k in ("_about", "mlx-lm")}, {"_about": "x", "mlx-lm": {"0.33.0": {}}})
        self.assertEqual(pins["mlx-swift"], {"0.33.1": {
            "engine_version": "0.33.1", "recipe": "python3 scripts/build_mac_beside.py 0.33.1", "mlx_swift_revision": NEW_SWIFT,
            "mlx_swift_lm_revision": LM, "commit": pinned["commit"], "program_sha256": mac_build.sha256(folder / "yardstick"),
            "code": pinned["code"], "xcode": "27A1", "sdk": "26A1",
            "pinned": {"engine_version": "0.33.0", "mlx_swift_lm_revision": LM, "commit": pinned["commit"], "program_sha256": pinned["program_sha256"]},
            "built": said["built"]}})
        with self.subTest("no pin of the checkout moved, and nothing else is left"):
            self.assertEqual(self.git("status", "--porcelain"), "M ops/beside-pins.json")
            self.assertEqual([p.name for p in mac_program.beside_root(self.root).glob(".build-*")], [])
            self.assertTrue((self.root / builder.VENDORED / "LiteRT-LM").is_symlink())
            self.assertEqual(sorted(p.name for p in (self.work / "elsewhere/LiteRT-LM").iterdir()), ["Package.swift", "swift"])
        with self.subTest("a second call finds it"):
            self.asked.clear()
            self.assertEqual(self.build("0.33.1"), (0, str(folder), ""))
            self.assertEqual(self.asked, [])
        with self.subTest("the program that this checkout runs is still the pinned one"):
            self.assertEqual(mac_build.read(mac_program.find(self.root, {}).path), pinned)

    def test_the_second_program_has_the_packages_of_the_pinned_one(self):
        resolved = self.root / mac_build.RESOLVED
        listed = json.loads(resolved.read_text())
        resolved.write_text(json.dumps({**listed, "pins": [*listed["pins"], {"identity": "unused", "state": {"revision": "4" * 40}}]}))
        self.commit("a package that nothing uses")
        builds = []

        def compile_it(*args, real=builder.compile_it):
            builds.append(args)
            return real(*args)
        with patch.dict(os.environ, {"FAKE_LIST": "1"}), patch.object(builder, "compile_it", compile_it):
            whole, _, short = [mac_build.read(self.pinned())["code"] for _ in range(3)]      # the second build shortens the list, and leaves no word
            self.assertNotEqual(whole, short)
            program = mac_program.find(self.root).path
            pinned, packages = mac_build.read(program), program.parents[3] / "SourcePackages"
            self.git("checkout", "-q", "HEAD", "--", mac_build.RESOLVED)
            for version, there, times in (("0.33.1", True, 1), ("b13642", False, 3)):
                with self.subTest(version=version, there=there):
                    if not there:
                        packages.rmdir()
                    builds.clear()
                    code, folder, err = self.build(version)
                    self.assertEqual((code, err, len(builds)), (0, "", times))
                    self.assertEqual(mac_build.differs(mac_build.read(Path(folder) / "yardstick"), pinned), [])
                    self.assertEqual(sorted(mac_build.resolved(Path(folder) / "Package.resolved")), ["mlx-swift", "mlx-swift-lm", "swift-tokenizer"])
            shutil.rmtree(mac_program.own_builds("b13642", self.root)[0][0])
            for how, status in ("whole", 0), ("other", 1):       # a package that nothing uses is in neither program; another version of one is a difference
                with self.subTest(how=how), patch.dict(os.environ, {"FAKE_LIST": how}):
                    code, folder, err = self.build("b13642")
                    self.assertEqual((code, "differs from the pinned one in the benchmark's own code" in err), (status, bool(status)), err)
                    if not status:
                        said = mac_build.read(Path(folder) / "yardstick")
                        self.assertEqual((mac_build.differs(said, pinned), len(mac_build.resolved(Path(folder) / "Package.resolved"))), ([], 4))
                        shutil.rmtree(folder)
        with self.subTest("a list that moves with every build"), patch.object(mac_build, "read", lambda program, real=mac_build.read:
                                                                              {} if ".build-" in str(program) else real(program)):
            code, _, err = self.build("0.33.1")
            self.assertEqual((code, "nothing says what the build was made from" in err), (0, False))      # that one is there already
            shutil.rmtree(mac_program.own_builds("0.33.1", self.root)[0][0])
            code, _, err = self.build("0.33.1")
            self.assertEqual((code, "nothing says what the build was made from" in err), (1, True), err)

    def test_a_list_gets_the_program_of_each_of_its_pairs(self):
        self.pinned()
        cells = self.work / "part.cells"
        cells.write_text("# a line with beside=0.33.1 is a pair\nmac mlx-swift org/m short-chat\nmac mlx-swift org/m short-chat beside=0.33.1\n"
                         "mac mlx-swift org/n short-chat beside=0.33.1\nmac llama.cpp org/m short-chat backend=gpu beside=b13642\n"
                         "mac mlx-lm org/m short-chat beside=0.33.2\nmac litert-lm org/m short-chat beside=v0.21.0\nios llama.cpp org/m short-chat beside=b13700\n")
        self.assertEqual((self.build("--for", str(cells)), self.asked), ((0, "", ""), []))        # no such program is registered as built here
        for version in ("0.33.1", "b13642"):
            self.assertEqual(self.build(version, "--register")[0], 0)
        self.asked.clear()
        code, said, err = self.build("--for", str(cells))
        self.assertEqual((code, err, self.asked, [Path(line).name.rsplit("-", 2)[0] for line in said.splitlines()]),
                         (0, "", [], ["own-mlx-swift-0.33.1", "own-llama.cpp-b13642"]))           # both fit: nothing is built and nobody is asked
        first = said.splitlines()
        self.commit_more()
        pinned = mac_build.read(self.pinned())                                                    # the pinned program was built again from newer code
        self.manifests.clear()                                                                    # GitHub does not say what the MLX release needs
        code, said, err = self.build("--for", str(cells))
        self.assertEqual((code != 0, len(said.splitlines())), (True, 1), err)                     # one lacks its program, the other one has it
        self.assertEqual((said in first, mac_build.differs(mac_build.read(Path(said) / "yardstick"), pinned)), (False, []))
        for args in ([], ["b13642", "--for", str(cells)], ["--for", str(cells), "--register"]):
            with self.subTest(args=args), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                builder.main([*args, "--root", str(self.root)])
        self.assertEqual(self.build("--for", str(self.work / "none.cells"))[0], 1)

    def commit_more(self):
        (self.root / "ios/BenchmarkApp/Sources/A.swift").write_text("let a = 2\n")
        return self.commit("two")

    def test_record_reuses_the_build_until_the_pinned_program_changes(self):
        self.pinned()
        self.assertIn("names no folder release_programs", self.build("9.1.0", "--record")[2])
        self.assertEqual(self.asked, [])
        paths = self.root / "ops/local-paths.json"
        paths.write_text(json.dumps({"release_programs": str(self.work / "records")}))
        arms = {"mlx-swift-lm": {"mac": {"mlx_swift": "0.33.0", "revision": LM}}, "llama.cpp": {"tag": "b13368"}}
        (self.root / "environment.lock.json").write_text(json.dumps({"arms": arms}))
        before = (self.root / builder.PINS).read_bytes()
        for runtime, tag in ((builder.LLAMA, "b13642"), (builder.SWIFT, "0.33.1")):
            code, folder, err = self.build(tag)
            self.assertEqual((code, err), (0, ""))
            self.asked.clear()
            with patch.dict(os.environ, FAKE_FAIL="1"):
                self.assertEqual(self.build(tag, "--record"), (0, folder, ""))
            self.assertEqual(self.asked, [])
            entry = builder.entry_of(json.loads((Path(folder) / "BUILD.json").read_text()))
            self.assertEqual(release_programs.programs(self.root, runtime, tag), {"mac": {tag: entry}})
            self.assertEqual((self.root / builder.PINS).read_bytes(), before)
        self.pinned(FAKE_AGAIN=" rebuilt")
        self.assertIn("another pinned program", release_programs.programs(self.root, runtime, tag)["mac"])
        code, new, err = self.build(tag, "--record")
        self.assertEqual((code, err), (0, ""))
        self.assertNotEqual(new, folder)
        fresh = release_programs.programs(self.root, runtime, tag)["mac"][tag]
        self.assertNotEqual(fresh["pinned"], entry["pinned"])

    def test_a_new_pinned_program_gets_a_new_second_one(self):
        self.pinned()
        self.build("0.33.1")
        self.commit_more()
        self.pinned()
        code, folder, _ = self.build("0.33.1")
        self.assertEqual((code, len(mac_program.own_builds("0.33.1", self.root))), (0, 2))
        self.assertEqual(json.loads((Path(folder) / "BUILD.json").read_text())["commit"], self.git("rev-parse", "HEAD"))

    def test_what_stops_it(self):
        code, _, err = self.build("0.33.1")
        self.assertEqual((code, "run scripts/build_yardstick_mac.sh first" in err), (75, True), err)
        self.pinned()
        for args, env, code, words in ((["0.33"], {}, 1, "0.33 is no release"), (["0.33.0"], {}, 75, "already has MLX Swift 0.33.0"),
                                       (["0.33.9"], {}, 1, "mlx-swift has no release 0.33.9"),
                                       (["0.33.1"], {"FAKE_FAIL": "1"}, 1, "the build failed: Sources/A.swift:3:1: error: cannot find"),
                                       (["0.33.1"], {"FAKE_XCODE": "27B9"}, 1, "differs from the pinned one in Xcode")):
            with self.subTest(args=args, env=env), patch.dict(os.environ, env):
                got, out, err = self.build(*args)
                self.assertEqual((got, out, self.beside()), (code, "", ["build-0.33.1.log"] if env or self.beside() else []))
                self.assertIn(words, err)
        with self.subTest("a build that did not take the new release"), patch.object(builder, "move", lambda checkout, moves: None):
            self.assertIn("the build has MLX Swift 0.33.0", self.build("0.33.1")[2])
            self.assertEqual(self.beside(), ["build-0.33.1.log"])
        with self.subTest("the pinned program has code of no commit"):
            (self.root / "ios/BenchmarkApp/Sources/A.swift").write_text("let a = 3\n")
            self.pinned()
            code, _, err = self.build("0.33.1")
            self.assertEqual((code, "has code that its commit" in err), (75, True), err)

    def test_a_minor_release_waits_for_an_mlx_swift_lm_that_takes_it(self):
        self.pinned()
        self.manifests[NEWER_LM] = self.manifests[LM]
        code, _, err = self.build("0.34.0")
        self.assertEqual((code, err), (75, "build_mac_beside: no release of mlx-swift-lm takes mlx-swift 0.34.0 yet (the newest is 3.34.0)"))
        self.manifests[NEWER_LM] = MINOR.format(".upToNextMinor", "0.34.0")
        code, folder, _ = self.build("0.34.0")
        self.assertEqual((code, json.loads((Path(folder) / "BUILD.json").read_text())["mlx-swift-lm"]), (0, NEWER_LM))
        self.assertEqual(mac_build.resolved(Path(folder) / "Package.resolved")["mlx-swift-lm"], {"revision": NEWER_LM})

    def test_no_answer_is_no_failed_build(self):
        self.pinned()

        def silent(command, what):
            raise release_watch.NotRead(f"{what}: no answer in 60 s")
        with patch.object(release_watch, "said_by", silent):
            self.assertEqual(self.build("0.33.1")[0], 75)

    def test_which_releases_an_mlx_swift_lm_takes(self):
        exact = '.package(url: "https://github.com/ml-explore/mlx-swift.git", exact: "0.33.0")'
        plain = '.package(\n url: "https://github.com/ml-explore/mlx-swift", from: "0.33.0")'
        minor, major = MINOR.format(".upToNextMinor", "0.33.0"), MINOR.format(".upToNextMajor", "0.33.0")
        for text, version, want in ((minor, "0.33.1", True), (minor, "0.34.0", False), (minor, "0.32.9", False), (exact, "0.33.0", True),
                                    (exact, "0.33.1", False), (plain, "0.34.0", True), (plain, "1.0.0", False), (major, "0.40.0", True)):
            with self.subTest(text=text, version=version):
                self.assertEqual(builder.takes(text, version), want)
        with self.assertRaisesRegex(builder.Stop, "a form this script does not know"):
            builder.takes('.package(url: "https://github.com/ml-explore/mlx-swift", branch: "main")', "0.33.1")


class Llama(Repo):
    def test_the_same_program_with_llama_cpp_moved(self):
        program = self.pinned()
        pinned = mac_build.read(program)
        vendored = self.root / builder.VENDORED
        seen = []

        def compile_it(checkout, log, real=builder.compile_it):
            seen.extend(sorted(p.name for p in (checkout / builder.VENDORED).iterdir()))
            return real(checkout, log)
        with patch.object(builder, "compile_it", compile_it):
            code, folder, err = self.build("b13642", "--register")
        self.assertEqual((code, err), (0, ""))
        folder = Path(folder)
        self.assertRegex(folder.name, r"^own-llama\.cpp-b13642-[0-9a-f]{12}-[0-9a-f]{12}$")
        library = folder / "llama.framework/llama"
        self.assertEqual((library.read_text(), os.readlink(library)), ("the library of b13642", "Versions/Current/llama"))
        self.assertEqual((program.parent / "llama.framework/llama").read_text(), "the library of b13368")
        self.assertIsNone(bench_setup.damaged(folder, mac_build.FILES))
        said = json.loads((folder / "BUILD.json").read_text())
        self.assertEqual(mac_build.differs(said, pinned), [])
        self.assertEqual({k: said[k] for k in ("commit", "code", "mlx-swift", "mlx-swift-lm", "llama.cpp", "runtime")},
                         {**{k: pinned[k] for k in ("commit", "code", "mlx-swift", "mlx-swift-lm")}, "llama.cpp": "b13642", "runtime": "llama.cpp"})
        self.assertEqual(mac_program.versions(folder / "engine-pins.json"), {"llama.cpp": "b13642", "mlx-swift": LM})
        text = f"llama-{{}}-xcframework.zip, in a program built by scripts/build_yardstick_mac.sh at {pinned['commit']}, program sha256:{{}}"
        self.assertEqual(mac_program.read_json(folder / "engine-pins.json")["llama.cpp"]["artifact"],
                         f"{text.format('b13642', said['program_sha256'])}; beside {text.format('b13368', pinned['program_sha256'])}")
        pins = json.loads((self.root / "ops/beside-pins.json").read_text())
        self.assertNotIn("llama.cpp", pins)   # the phones' releases are held against that key (session_check.py)
        self.assertEqual(pins["llama.cpp-mac"], {"b13642": {
            "engine_version": "b13642", "recipe": "python3 scripts/build_mac_beside.py b13642", "archive": "llama-b13642-xcframework.zip",
            "archive_sha256": hashlib.sha256(self.zip).hexdigest(), "library_sha256": hashlib.sha256(b"the library of b13642").hexdigest(),
            "commit": pinned["commit"], "program_sha256": mac_build.sha256(folder / "yardstick"), "code": pinned["code"], "xcode": "27A1",
            "sdk": "26A1", "pinned": {"engine_version": "b13368", "commit": pinned["commit"], "program_sha256": pinned["program_sha256"]},
            "built": said["built"]}})
        self.assertEqual(mac_program.registered("b13642", self.root), pins["llama.cpp-mac"]["b13642"])
        with self.subTest("the checkout keeps its own framework, and an older one kept there is not copied"):
            self.assertEqual((vendored / "llama.xcframework.tag").read_text(), "b13368\n")
            self.assertEqual((vendored / "llama.xcframework/macos-arm64_x86_64/llama.framework/llama").read_text(), "the library of b13368")
            self.assertEqual(seen, ["LiteRT-LM", "llama.xcframework", "llama.xcframework.tag"])
            self.assertEqual(self.git("status", "--porcelain"), "M ops/beside-pins.json")
        with self.subTest("a second call finds it and asks nobody"):
            self.asked.clear()
            self.assertEqual((self.build("b13642"), self.asked), ((0, str(folder), ""), []))
        with self.subTest("it is no program with another MLX Swift"):
            self.assertEqual(mac_program.own_builds("0.33.0", self.root), [])
            self.assertEqual(self.build("0.33.1")[0], 0)
            self.assertEqual(len(self.beside()), 4)     # two programs and the log of each build

    def test_a_pair_takes_it_when_the_pinned_program_was_built_here_too(self):
        program = self.pinned()
        folder = Path(self.build("b13642", "--register")[1])
        self.assertEqual(mac_beside.second_program("llama.cpp", "b13642", self.root, program), (folder / "yardstick", None))
        (program.parent / "BUILD.json").unlink()    # as a published program: then the second one is a published one as well
        with self.assertRaises(mac_beside.Refused) as caught:
            mac_beside.second_program("llama.cpp", "b13642", self.root / "no-index", program)
        self.assertEqual(caught.exception.args[0], "not-published")

    def test_what_stops_it(self):
        self.pinned()
        whole = self.assets[1]
        for version, assets, env, code, words in (
                ("b13368", None, {}, 75, "the pinned program already has llama.cpp b13368"), ("b12986", None, {}, 75, "already has llama.cpp b13368"),
                ("13642", None, {}, 1, "13642 is no release of MLX Swift (0.33.1) or llama.cpp (b13642)"),
                ("v0.21.0", None, {}, 1, "v0.21.0 is no release of"),
                ("b13642", self.assets[:1], {}, 1, "llama.cpp b13642 has no llama-b13642-xcframework.zip"),
                ("b13642", [{**whole, "digest": None}], {}, 1, "GitHub gives no digest for llama-b13642-xcframework.zip"),
                ("b13642", [{**whole, "digest": "sha256:" + "0" * 64}], {}, 1, "llama-b13642-xcframework.zip: SHA-256 differs"),
                ("b13642", [whole], {"FAKE_FAIL": "1"}, 1, "the build failed: Sources/A.swift:3:1: error: cannot find"),
                ("b13642", [whole], {"FAKE_XCODE": "27B9"}, 1, "differs from the pinned one in Xcode"),
                ("b13642", [whole], {"FAKE_OLD_LIBRARY": str(self.root / builder.VENDORED / "llama.xcframework/macos-arm64_x86_64/llama.framework")},
                 1, "the build has another llama.cpp than the release's own binary")):
            with self.subTest(version=version, words=words), patch.dict(os.environ, env):
                self.assets = assets
                got, out, err = self.build(version)
                self.assertEqual((got, out), (code, ""), err)
                self.assertIn(words, err)
                self.assertEqual([name for name in self.beside() if name.startswith("own-")], [])
        self.assets = [whole]
        with self.subTest("no answer is no failed build"), patch.object(pin_bump, "urlopen", side_effect=URLError("no route")):
            self.assertEqual(self.build("b13642")[0], 75)

        def halves(times):
            self.asked.clear()

            def urlopen(url, timeout):
                answer = self.urlopen(url, timeout)
                if self.asked.count(url) <= times:
                    answer.thing.truncate(len(self.zip) // 2)
                return answer
            return patch.object(pin_bump, "urlopen", urlopen)
        fetched = lambda: sum(str(asked).startswith("https://github.com/") for asked in self.asked)
        with self.subTest("nor is a download that stops halfway every time"), halves(9):
            code, _, err = self.build("b13642")
            self.assertEqual((code, fetched(), "the download stopped after" in err), (75, 3, True), err)
        with self.subTest("one that stopped halfway is fetched again"), halves(2):
            self.assertEqual((self.build("b13642")[0], fetched()), (0, 3))

    def test_a_pinned_program_with_a_llama_cpp_of_no_release_has_no_pair(self):
        self.pinned(FAKE_ARTIFACT="built from source at 0123abc")
        code, _, err = self.build("b13642")
        self.assertEqual((code, "is not a release's own binary (b13368, built from source at 0123abc)" in err), (75, True), err)


if __name__ == "__main__":
    unittest.main(verbosity=2)

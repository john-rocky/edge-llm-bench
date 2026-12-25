#!/usr/bin/env python3
"""published_app.py and adhoc_sign.py with made-up apps: no network, no Mac, no phone.

    python3 ios/ddp/test_published_app.py [-k name]
"""
import datetime
import hashlib
import io
import json
import os
import pathlib
import plistlib
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import adhoc_sign  # noqa: E402
import published_app  # noqa: E402

BUNDLE_ID = "org.example.bench"
ROOM = 1024         # where a made-up program's text begins; before it: the header and room for load commands


# ---------------------------------------------------------------- made-up apps, also for scripts/cloud_week/test_iphone.py

def macho(text, kind=2):
    """A small 64-bit Mach-O file (kind 2 = program, 6 = library, 8 = test bundle) with `text` in its __TEXT segment."""
    body = text + bytes(-(ROOM + len(text)) % 16384)
    size = ROOM + len(body)
    commands = struct.pack("<II16sQQQQIIII", 0x19, 72 + 80, b"__TEXT", 0, size, 0, size, 5, 5, 1, 0)
    commands += struct.pack("<16s16sQQIIIIIIII", b"__cstring", b"__TEXT", ROOM, len(text), ROOM, 0, 0, 0, 0, 0, 0, 0)
    commands += struct.pack("<II16sQQQQIIII", 0x19, 72, b"__LINKEDIT", size, 16384, size, 32, 1, 1, 0, 0)
    head = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x100000C, 0, kind, 2, len(commands), 0, 0)
    return (head + commands).ljust(ROOM, b"\0") + body + b"s" * 32


def make_bundle(folder, name, engines, text=b"\0YARDSTICK_DDP_ARGS\0", bundle_id=BUNDLE_ID):
    """A release archive in the form of the published ones -> its path. engines = {folder: a word its app holds}"""
    path = pathlib.Path(folder, f"{name}.tar.gz")
    with tarfile.open(path, "w:gz") as tar:
        for engine, word in engines.items():
            app = {"BenchmarkAppDDP": macho(text + word.encode() + b"\0"), "Frameworks/libengine.dylib": macho(b"library\0", 6),
                   "engine-pins.json": json.dumps({"engine": engine, "version": word}).encode(),
                   "Info.plist": plistlib.dumps({"CFBundleIdentifier": bundle_id, "CFBundleExecutable": "BenchmarkAppDDP"})}
            tests = {"BenchmarkAppDDPTests": macho(b"tests\0", 8), "Info.plist": plistlib.dumps(
                {"CFBundleIdentifier": f"{bundle_id}.tests", "CFBundleExecutable": "BenchmarkAppDDPTests"})}
            for out, top, files in (("BenchmarkAppDDP.ipa", "Payload/BenchmarkAppDDP.app", app),
                                    ("BenchmarkAppDDPTests.zip", "BenchmarkAppDDPTests.xctest", tests)):
                packed = io.BytesIO()
                with zipfile.ZipFile(packed, "w") as z:
                    for member, data in files.items():
                        info = zipfile.ZipInfo(f"{top}/{member}")
                        info.external_attr = (0o100644 if member.endswith(".plist") else 0o100755) << 16
                        z.writestr(info, data)
                info = tarfile.TarInfo(f"{name}/{engine}/{out}")
                info.size = len(packed.getvalue())
                tar.addfile(info, io.BytesIO(packed.getvalue()))
    return path


def index_of(bundles):
    """A release index that names these files: {LiteRT-LM version: path}."""
    return {"latest": {"ios-arm64": {v: {"standard": {"tag": f"ios-{v}", "archives": [p.name]}} for v, p in bundles.items()}},
            "releases": [{"tag": f"ios-{v}", "engines": {"litert-lm": {"version": v}, "llama.cpp": {"version": "b1"}},
                          "archives": [{"name": p.name, "bytes": p.stat().st_size,
                                        "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}]} for v, p in bundles.items()]}


def signature(data):
    """What a thin Mach-O file's ad-hoc signature says, after its hashes were counted again."""
    ncmds, at = struct.unpack_from("<I", data, 16)[0], 32
    for _ in range(ncmds):
        command, size = struct.unpack_from("<II", data, at)
        if command == 0x1D:
            offset, length = struct.unpack_from("<II", data, at + 8)
        at += size
    blob = data[offset:offset + length]
    magic, _, count = struct.unpack_from(">III", blob)
    parts = {struct.unpack_from(">I", blob, 12 + 8 * i)[0]: struct.unpack_from(">I", blob, 16 + 8 * i)[0] for i in range(count)}
    directory = blob[parts[0]:]
    _, _, _, flags, hashes, ident, special, pages, limit = struct.unpack_from(">IIIIIIIII", directory)
    said = [directory[hashes + 32 * k:hashes + 32 * k + 32] for k in range(-special, pages)]
    real = [hashlib.sha256(data[4096 * k:min(4096 * (k + 1), limit)]).digest() for k in range(pages)]
    assert magic == 0xFADE0CC0 and flags == 2 and limit == offset and said[special:] == real, "a wrong page hash"
    return {"identifier": directory[ident:directory.index(b"\0", ident)].decode(), "special": dict(zip(range(-special, 0), said))}


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="published-app-test-")
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)
        self.old = make_bundle(self.folder, "old", {"litert": "one", "llamacpp": "two", "mlx": "three"})

    def make(self, *launches, name="app.zip"):
        """launches = (runtime, name) or (runtime, name, bundle)"""
        return published_app.make([{"runtime": runtime, "name": word, "args": ["--task", word], "bundle": str((*more, self.old)[0])}
                                   for runtime, word, *more in launches], str(self.folder / name))

    def targets(self, made):
        """[(the target of the test manifest, the files of its app)] of an archive"""
        with zipfile.ZipFile(made["path"]) as z:
            manifest = next(n for n in z.namelist() if n.endswith(".xctestrun"))
            self.assertNotIn("/", manifest)
            out = []
            for target in plistlib.loads(z.read(manifest))["TestConfigurations"][0]["TestTargets"]:
                top = target["TestHostPath"].replace("__TESTROOT__/", "") + "/"
                out.append((target, {n[len(top):]: z.read(n) for n in z.namelist() if n.startswith(top)}))
        return out

    def test_native_mlx_launch(self):
        task = "native-benchmark-1024x256"
        made = self.make(("mlx-swift", task), ("mlx-swift", "short-chat"), ("llama.cpp", task))
        args = [json.loads(t["TestingEnvironmentVariables"][published_app.WORDS]) for t, _ in self.targets(made)]
        self.assertEqual(args, [["--task", task, "--mlx-native-step", "package"], ["--task", "short-chat"], ["--task", task]])

    def test_a_download_with_a_wrong_hash_is_not_used(self):
        entry = published_app.find("v0.21.0", index_of({"v0.21.0": self.old}))
        entry["url"] = self.old.as_uri()
        cache = self.folder / "cache"
        self.assertEqual(pathlib.Path(published_app.fetch(entry, cache)).read_bytes(), self.old.read_bytes())
        (cache / self.old.name).write_bytes(b"cut")         # a broken copy is fetched again
        self.assertEqual(pathlib.Path(published_app.fetch(entry, cache)).read_bytes(), self.old.read_bytes())
        with self.assertRaisesRegex(published_app.AppError, "the index says 0{64}: not used"):
            published_app.fetch({**entry, "sha256": "0" * 64}, cache / "other")
        self.assertEqual(os.listdir(cache / "other"), [])

    def test_an_entry_of_the_index_names_a_file_and_no_other_place(self):
        """A tag that ends in "?" makes a name with ".." reach a published file: what comes after the "?" is no part of the address."""
        cache, mine = self.folder / "cache", self.folder / "mine.py"
        mine.write_text("mine")
        for tag, name in (("ios-v0.21.0/old.tar.gz?", "../mine.py"), ("ios-v0.21.0", "../mine.py"), ("ios-v0.21.0", str(mine)),
                          ("ios-v0.21.0", ".."), ("ios-v0.21.0", "old.tar.gz\n"), ("../ios-v0.21.0", "old.tar.gz")):
            with self.subTest(tag=tag, name=name):
                index = index_of({"v0.21.0": self.old})
                index["releases"][0]["tag"] = index["latest"]["ios-arm64"]["v0.21.0"]["standard"]["tag"] = tag
                index["releases"][0]["archives"][0]["name"] = name
                index["latest"]["ios-arm64"]["v0.21.0"]["standard"]["archives"] = [name]
                with self.assertRaisesRegex(published_app.AppError, "is no name of a file: not used"):
                    published_app.fetch({**published_app.find("v0.21.0", index), "url": self.old.as_uri()}, cache)
                self.assertEqual((mine.read_text(), cache.exists()), ("mine", False))

    def test_the_version_is_all_it_needs(self):
        new = make_bundle(self.folder, "new", {"litert": "one"})
        index = index_of({"v0.9.0": self.old, "v0.21.0": new})
        self.assertEqual(published_app.find(None, index)["version"], "v0.21.0")
        self.assertEqual(published_app.find("v0.9.0", index)["name"], "old.tar.gz")
        with self.assertRaisesRegex(published_app.AppError, r"v0\.8\.0 \(there are: v0\.21\.0, v0\.9\.0\)"):
            published_app.find("v0.8.0", index)

    def test_only_consecutive_launches_of_the_same_app_share_a_copy(self):
        newer = make_bundle(self.folder, "newer", {"litert": "six"})
        made = self.make(("litert-lm", "a"), ("mlx-swift", "b"), ("mlx-swift", "c"), ("litert-lm", "d", newer), ("litert-lm", "e"))
        self.assertEqual(made["bundle_id"], BUNDLE_ID)
        targets = self.targets(made)
        self.assertEqual([t["TestHostPath"].rsplit("/", 1)[1] for t, _ in targets],
                         ["litert-1.app", "mlx-1.app", "mlx-1.app", "litert-2.app", "litert-1-again-2.app"])
        self.assertEqual([json.loads(files["engine-pins.json"])["version"] for _, files in targets],
                         ["one", "three", "three", "six", "one"])
        self.assertEqual(len({t["BlueprintName"] for t, _ in targets}), 5)
        said = [t["TestingEnvironmentVariables"] for t, _ in targets]
        self.assertEqual([(json.loads(e["YARDSTICK_DDP_ARGS"]), e["YARDSTICK_DDP_LAUNCH"], e["YARDSTICK_DDP_WAIT"]) for e in said],
                         [(["--task", w], w, "300") for w in "abcde"])
        for target, files in targets:
            self.assertEqual(target["TestingEnvironmentVariables"]["BENCH_FULL_OUTPUT_SAMPLE"], "1")
            program = files["BenchmarkAppDDP"]
            said = signature(program)["special"]
            self.assertEqual(said[-1], hashlib.sha256(files["Info.plist"]).digest())
            self.assertEqual(said[-3], hashlib.sha256(files["_CodeSignature/CodeResources"]).digest())
            self.assertEqual(signature(files["Frameworks/libengine.dylib"])["identifier"], "libengine")
            self.assertEqual(signature(files["PlugIns/BenchmarkAppDDPTests.xctest/BenchmarkAppDDPTests"])["identifier"],
                             f"{BUNDLE_ID}.tests")
            sealed = plistlib.loads(files["_CodeSignature/CodeResources"])["files2"]
            for name in ("Frameworks/libengine.dylib", "PlugIns/BenchmarkAppDDPTests.xctest/BenchmarkAppDDPTests"):
                self.assertEqual(sealed[name]["hash2"], hashlib.sha256(files[name]).digest())
        with zipfile.ZipFile(made["path"]) as z:
            self.assertEqual({i.external_attr >> 16 & 0o111 for i in z.infolist() if i.filename.endswith("/BenchmarkAppDDP")},
                             {0o111})

    def test_no_file_of_one_app_looks_like_one_of_another(self):
        """By its name, its size and its date: the lab can leave out what looks like the file that is there."""
        newer = make_bundle(self.folder, "newer", {"litert": "six"})
        apps = {}
        made = self.make(("litert-lm", "a"), ("litert-lm", "b", newer), ("mlx-swift", "c"), ("litert-lm", "d"))
        with zipfile.ZipFile(made["path"]) as z:
            for i in z.infolist():
                app, _, name = i.filename.partition(".app/")
                if name:
                    apps.setdefault((name, i.file_size, i.date_time), []).append(app)
        self.assertEqual({key: found for key, found in apps.items() if len(found) > 1}, {})
        self.assertEqual(len({size for name, size, _ in apps if name == "engine-pins.json"}), 2, "one and six have one size, three another")

    def test_each_return_has_its_own_date_even_after_a_month_of_copies(self):
        launches = [("litert-lm" if n % 2 else "llama.cpp", str(n)) for n in range(32)]
        with zipfile.ZipFile(self.make(*launches)["path"]) as z:
            dates = {}
            for info in z.infolist():
                app, _, name = info.filename.partition(".app/")
                if name:
                    dates.setdefault(app, set()).add(datetime.datetime(*info.date_time))
        self.assertEqual(len(dates), len(launches))
        self.assertTrue(all(len(found) == 1 for found in dates.values()))
        self.assertEqual(len(set.union(*dates.values())), len(launches))

    def test_an_older_app_cannot_take_a_file_per_launch(self):
        old = make_bundle(self.folder, "file", {"litert": "one", "mlx": "three"}, b"\0yardstick_args.json\0")
        for launches in ((("litert-lm", "a", old), ("mlx-swift", "b", old), ("litert-lm", "c", old)),
                         (("litert-lm", "a"), ("litert-lm", "b"), ("mlx-swift", "c"), ("litert-lm", "d", old))):
            with self.assertRaisesRegex(published_app.AppError, "takes no words from the test manifest"):
                self.make(*launches)

    def test_a_newer_app_takes_its_words_from_the_manifest(self):
        new = make_bundle(self.folder, "new", {"litert": "one", "mlx": "three"}, b"\0yardstick_args.json\0YARDSTICK_DDP_ARGS\0")
        made = self.make(("litert-lm", "a", new), ("litert-lm", "b", new), ("mlx-swift", "c", new), ("litert-lm", "d", self.old))
        self.assertNotIn("args_files", made)
        targets = self.targets(made)
        self.assertEqual([t["TestHostPath"].rsplit("/", 1)[1] for t, _ in targets],
                         ["litert-1.app", "litert-1.app", "mlx-1.app", "litert-2.app"])
        said = [t["TestingEnvironmentVariables"] for t, _ in targets]
        self.assertEqual([json.loads(e["YARDSTICK_DDP_ARGS"]) for e in said[:3]], [["--task", w] for w in "abc"])
        self.assertEqual([(e["YARDSTICK_DDP_LAUNCH"], e["YARDSTICK_DDP_WAIT"]) for e in said[:3]], [(w, "300") for w in "abc"])
        self.assertEqual(json.loads(said[3]["YARDSTICK_DDP_ARGS"]), ["--task", "d"])
        self.assertEqual([e["BENCH_FULL_OUTPUT_SAMPLE"] for e in said], ["1"] * 4)      # the whole reply, from every app

    def test_the_same_job_is_the_same_file(self):
        launches = [("litert-lm", "a"), ("llama.cpp", "b"), ("llama.cpp", "c"), ("litert-lm", "d")]
        first, second = (self.make(*launches, name=n) for n in ("one.zip", "two.zip"))
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertNotEqual(first["sha256"], self.make(*reversed(launches))["sha256"])

    def test_apps_that_do_not_fit_are_refused(self):
        other = make_bundle(self.folder, "other", {"mlx": "three"}, bundle_id="org.example.other")
        file = make_bundle(self.folder, "file", {"litert": "one"}, b"\0yardstick_args.json\0")
        for launches, words in (((("llama.cpp", "a", other),), "has no app for llama.cpp"),
                                ((("litert-lm", "a"), ("mlx-swift", "b", other)), "2 bundle ids"),
                                ((("litert-lm", "a", file),), "takes no words from the test manifest")):
            with self.assertRaisesRegex(published_app.AppError, words):
                self.make(*launches)

    def test_the_command(self):
        index = self.folder / "index.json"
        index.write_text(json.dumps(index_of({"v0.21.0": self.old})))
        (self.folder / "cache").mkdir()
        shutil.copy(self.old, self.folder / "cache")
        done = subprocess.run([sys.executable, HERE / "published_app.py", "--index", index, "--downloads", self.folder / "cache",
                               "--launch", "litert-lm --task 'two words'", "--out", self.folder / "a.zip"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        (target, _), = self.targets(json.loads(done.stdout))
        self.assertEqual(json.loads(target["TestingEnvironmentVariables"]["YARDSTICK_DDP_ARGS"]),
                         ["--yardstick-autorun", "--runtime", "litert-lm", "--task", "two words"])


class SignTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="adhoc-sign-test-")
        self.addCleanup(folder.cleanup)
        self.path = pathlib.Path(folder.name, "program")

    def test_a_signed_program_can_be_signed_again(self):
        self.path.write_bytes(macho(b"words\0"))
        self.path.chmod(0o755)
        adhoc_sign.sign_macho(str(self.path), "org.example.first")
        once = self.path.read_bytes()
        adhoc_sign.sign_macho(str(self.path), "org.example.other")
        self.assertEqual(signature(self.path.read_bytes())["identifier"], "org.example.other")
        adhoc_sign.sign_macho(str(self.path), "org.example.first")
        self.assertEqual(self.path.read_bytes(), once)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o755)

    def test_a_universal_file_gets_one_signature_per_slice(self):
        slices, starts = [macho(b"one\0", 6), macho(b"two\0", 6)], [16384, 65536]
        data = struct.pack(">II", 0xCAFEBABE, 2) + b"".join(
            struct.pack(">IIIII", 0x100000C, k, start, len(one), 14) for k, (start, one) in enumerate(zip(starts, slices)))
        for start, one in zip(starts, slices):
            data = data.ljust(start, b"\0") + one
        self.path.write_bytes(data)
        adhoc_sign.sign_macho(str(self.path), "libtwo")
        data = self.path.read_bytes()
        for k, word in enumerate((b"one\0", b"two\0")):
            start, size = struct.unpack_from(">II", data, 8 + 20 * k + 8)
            self.assertEqual(start % 16384, 0)
            self.assertEqual(signature(data[start:start + size])["identifier"], "libtwo")
            self.assertIn(word, data[start:start + size])

    def test_a_file_it_cannot_sign_is_named(self):
        for data, words in ((b"#!/bin/sh\n" + bytes(40), "not a 64-bit Mach-O"), (macho(b"x") + b"more", "after the __LINKEDIT")):
            self.path.write_bytes(data)
            with self.assertRaisesRegex(adhoc_sign.SignError, f"program: .*{words}"):
                adhoc_sign.sign_macho(str(self.path), "x")
            self.assertEqual(self.path.read_bytes(), data)


if __name__ == "__main__":
    unittest.main(verbosity=2)

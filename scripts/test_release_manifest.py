import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent
DATA = ROOT / "testdata" / "release_manifest"
RELEASES = DATA / "github-releases.json"
RECORDS = ROOT.parent / "releases" / "records"
MAC_TAG = "macos-yardstick-20261214-3786ea28"
IOS_TAG = "ios-yardstick-20261210-5eab7c46"
ANDROID_TAG = "android-litert-lm-v0.20.1"


class ReleaseManifestTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)
        self.manifest = self.work / "release.json"
        self.index = self.work / "index.json"

    def run_cli(self, *args, code=0):
        result = subprocess.run([sys.executable, "-I", ROOT / "release_manifest.py", *args],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def archive(self, name, *records):
        path = self.work / name
        with tarfile.open(path, "w:gz") as stream:
            for record in records:
                stream.add(DATA / record, arcname="bundle/" + record.removeprefix("mac."))
        return path

    def make(self, platform, tag, records, archives, default, *options, code=0):
        record_args = [arg for record in records for arg in ("--record", DATA / record)]
        archive_args = [arg for archive in archives for arg in ("--archive", archive)]
        return self.run_cli("make", "--platform", platform, "--tag", tag, *record_args,
                            *archive_args, "--default", default, "--out", self.manifest,
                            *options, code=code)

    def build_index(self, releases=RELEASES, *options, code=0):
        return self.run_cli("index", "--releases", releases, "--out", self.index, *options, code=code)

    def check_index(self, releases=RELEASES, code=0):
        return self.run_cli("check", "--releases", releases, "--index", self.index, code=code)

    def load(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def save(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_make_android_hashes_both_variants(self):
        records = ["BUILD_INFO.v0.20.1", "BUILD_INFO.v0.20.1-pregpu"]
        cpu = self.archive("cpu.tar.gz", records[0], "SHA256SUMS.v0.20.1")
        gpu = self.archive("pregpu.tar.gz", records[1], "SHA256SUMS.v0.20.1-pregpu")
        self.make("android", ANDROID_TAG, records, [f"{cpu}:standard:static", f"{gpu}:pregpu:prebuilt"],
                  "standard", "--checked-on", "Test device|Android 16|2026-12-05")
        data = self.load(self.manifest)
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["tag"], ANDROID_TAG)
        self.assertEqual(data["platform"], "android-arm64")
        self.assertEqual(data["built"], "2026-12-04")
        facts = dict(line.split("=", 1) for line in (DATA / records[0]).read_text().splitlines())
        self.assertEqual(data["source"], dict(repo=facts["remote"], commit=facts["commit"]))
        self.assertEqual(data["engines"], {"litert-lm": dict(version="v0.20.1", commit=facts["commit"])})
        self.assertEqual(data["checked_on"], [dict(device="Test device", os="Android 16", date="2026-12-05")])
        self.assertEqual(data["archives"], [
            dict(name=path.name, bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                 variant=variant, gpu=backend, default=(path == cpu),
                 litert_lm_library_version="v0.20.1")
            for path, variant, backend in ((cpu, "standard", "static"), (gpu, "pregpu", "prebuilt"))
        ])

    def test_make_macos_maps_mlx_lm_commit(self):
        record = "mac.BUNDLE.json"
        archive = self.archive("mac.tar.gz", record)
        self.make("macos", MAC_TAG, [record], [str(archive)], "default")
        data = self.load(self.manifest)
        mac = self.load(DATA / record)
        self.assertEqual(data["platform"], "macos-arm64")
        self.assertEqual(data["source"], dict(repo=mac["bench_repo"], commit=mac["bench_commit"]))
        self.assertIsNone(data["built"])
        self.assertEqual(data["engines"], {
            "litert-lm": dict(version="v0.20.2", commit="5a1cfa11ddc9c46c81a9641224ab4204c1ae8f83"),
            "llama.cpp": dict(version="b12110"),
            "mlx-swift": dict(version=None, commit=None),
            "mlx-swift-lm": dict(commit=mac["engine_pins"]["mlx-swift"]["version"]),
        })
        context = self.load(DATA / "ios.mlx.BUILD_INFO.json")["context"]["mlx-swift"]
        resolution = self.save(self.work / "Package.resolved", dict(pins=[
            dict(identity="mlx-swift", state=dict(version=context["version"], revision=context["revision"])),
            dict(identity="mlx-swift-lm", state=dict(revision=context["mlx-swift-lm_revision"])),
        ]))
        build_info = self.work / "build-info.txt"
        build_info.write_text("Build date: 2026-12-14\n", encoding="utf-8")
        self.make("macos", MAC_TAG, [record, resolution, build_info], [str(archive)], "default")
        data = self.load(self.manifest)
        self.assertEqual(data["built"], "2026-12-14")
        self.assertEqual(data["engines"]["mlx-swift"], dict(version=context["version"], commit=context["revision"]))

    def test_make_ios_reports_only_engines_with_a_record(self):
        records = ["ios.litert.BUILD_INFO.json", "ios.llamacpp.BUILD_INFO.json", "ios.mlx.BUILD_INFO.json"]
        archive = self.archive("ios.tar.gz", *records)
        context = self.load(DATA / records[0])["context"]
        self.make("ios", IOS_TAG, records, [f"{archive}:canonical"], "canonical")
        data = self.load(self.manifest)
        self.assertEqual(data["platform"], "ios-arm64")
        self.assertEqual(data["source"], dict(repo=None, commit=context["bench_commit"]))
        self.assertEqual(data["built"], "2026-12-10")
        self.assertEqual(data["engines"], {
            "litert-lm": dict(version="v0.20.1", commit=context["litertlm"]["commit"]),
            "llama.cpp": dict(version="b12110"),
            "mlx-swift": dict(version="0.31.6", commit=context["mlx-swift"]["revision"]),
            "mlx-swift-lm": dict(commit=context["mlx-swift"]["mlx-swift-lm_revision"]),
        })
        single = self.archive("ios-litert.tar.gz", records[0])
        self.make("ios", IOS_TAG, records[:1], [str(single)], "default")
        self.assertEqual(set(self.load(self.manifest)["engines"]), {"litert-lm"})
        repo = self.load(DATA / "mac.BUNDLE.json")["bench_repo"]
        pairs = [self.load(DATA / record) for record in records]
        bundle = self.save(self.work / "BUNDLE.json", dict(bench_repo=repo, bench_commit=context["bench_commit"],
                           engines={pair["engine"]: pair["pins"] for pair in pairs}))
        self.make("ios", IOS_TAG, [bundle, records[0]], [str(archive)], "default")
        self.assertEqual(self.load(self.manifest)["source"]["repo"], repo)
        self.assertEqual(self.load(self.manifest)["engines"], data["engines"])

    def test_make_refuses_zero_or_two_defaults(self):
        record = "mac.BUNDLE.json"
        first = self.archive("first.tar.gz", record)
        second = self.archive("second.tar.gz", record)
        for default in ("absent", "same"):
            with self.subTest(default=default):
                result = self.make("macos", MAC_TAG, [record], [f"{first}:same", f"{second}:same"],
                                   default, code=1)
                self.assertIn("exactly one archive must be the default", result.stderr)
                self.assertFalse(self.manifest.exists())

    def test_bundle_records_fill_older_apple_releases(self):
        self.build_index(RELEASES, "--records", RECORDS)
        data = self.load(self.index)
        entries = {entry["tag"]: entry for entry in data["releases"]}
        ios = entries[IOS_TAG]
        self.assertEqual(ios["source"], "bundle-records")
        self.assertEqual(ios["engines"]["litert-lm"]["version"], "v0.20.1")
        self.assertEqual(ios["engines"]["llama.cpp"]["version"], "b12110")
        for tag, entry in entries.items():
            if "yardstick" in tag:
                self.assertEqual(entry["engines"]["mlx-swift"]["version"], "0.31.6", tag)
        self.check_index()

    def test_latest_groups_archives_by_their_library_version(self):
        self.build_index(RELEASES, "--records", RECORDS)
        data = self.load(self.index)
        mac = next(entry for entry in data["releases"] if entry["tag"] == MAC_TAG)
        libraries = {row["name"]: row["litert_lm_library_version"] for row in mac["archives"]}
        older = [name for name, version in libraries.items() if version == "v0.20.1"]
        self.assertEqual(len(older), 1)
        self.assertIn("-v0.20.2-a475237d972c", older[0])
        self.assertEqual(data["latest"]["macos-arm64"]["v0.20.1"]["standard"],
                         dict(tag=MAC_TAG, archives=older))
        self.assertEqual(sorted(data["latest"]["macos-arm64"]["v0.20.2"]["standard"]["archives"]),
                         sorted(set(libraries) - set(older)))

    def test_index_refuses_an_apple_release_without_records(self):
        releases = self.load(RELEASES)
        next(row for row in releases if row["tag_name"] == IOS_TAG)["tag_name"] = "ios-yardstick-new"
        snapshot = self.save(self.work / "github.json", releases)
        result = self.build_index(snapshot, "--records", RECORDS, code=1)
        self.assertIn("ios-yardstick-new: add a release.json or build records", result.stderr)

    def test_latest_skips_prereleases_and_releases_without_an_archive(self):
        for change in (dict(prerelease=True), dict(assets=[])):
            releases = self.load(RELEASES)
            next(row for row in releases if row["tag_name"] == ANDROID_TAG).update(change)
            self.build_index(self.save(self.work / "github.json", releases))
            self.assertEqual(list(self.load(self.index)["latest"]["android-arm64"]["v0.20.1"]), ["pregpu"])

    def test_index_refuses_a_tag_without_a_platform(self):
        releases = [dict(tag_name="v0.22.0-rc.1", assets=[]), *self.load(RELEASES)]
        result = self.build_index(self.save(self.work / "github.json", releases), code=1)
        self.assertIn("starts with a platform name", result.stderr)

    def test_index_all_releases_and_all_three_macos_archives(self):
        self.build_index()
        data = self.load(self.index)
        self.assertEqual(len(data["releases"]), 19)
        self.assertEqual([entry["published_at"] for entry in data["releases"]],
                         sorted((entry["published_at"] for entry in data["releases"]), reverse=True))
        entries = {entry["tag"]: entry for entry in data["releases"]}
        mac = entries[MAC_TAG]
        self.assertEqual(mac["source"], "derived")
        self.assertEqual(mac["engines"]["llama.cpp"]["version"], "b12110")
        self.assertEqual(len(mac["archives"]), 3)
        github = next(release for release in self.load(RELEASES) if release["tag_name"] == MAC_TAG)
        expected = {row["name"]: row["digest"].split(":")[1] for row in github["assets"]
                    if row["name"].endswith(".tar.gz")}
        self.assertEqual({row["name"]: row["sha256"] for row in mac["archives"]}, expected)
        self.assertEqual(data["latest"]["macos-arm64"]["v0.20.2"]["standard"]["tag"], MAC_TAG)
        self.assertEqual({build: row["tag"] for build, row in data["latest"]["android-arm64"]["v0.20.1"].items()},
                         {"standard": ANDROID_TAG, "pregpu": ANDROID_TAG + "-pregpu"})
        self.assertEqual(data["latest"]["ios-arm64"], {})
        self.assertIsNone(entries[IOS_TAG]["engines"]["litert-lm"]["version"])
        self.assertIsNone(entries[IOS_TAG]["engines"]["llama.cpp"]["version"])
        self.assertIsNone(mac["engines"]["mlx-swift"]["version"])
        self.assertIsNone(entries["android-litert-lm-v0.17.0"]["build_source"]["commit"])
        self.assertEqual(mac["build_source"]["commit"], github["target_commitish"])
        self.check_index()

    def test_an_executorch_release_names_its_source_in_its_text(self):
        """Its tag can stand at a later commit of main."""
        built, tagged, linux = "a"*40, "b"*40, "linux-executorch-v1.7.0"
        text = f"One process.\nSource at https://github.com/o/r/tree/{built}/android/executorch/ (passes.h)."
        for tag, body, source in ((linux, text, built), (linux, "no source", tagged), (linux, None, tagged),
                                  (ANDROID_TAG, text, tagged)):
            self.build_index(self.save(self.work / "github.json", [dict(tag_name=tag, body=body, target_commitish=tagged, assets=[])]))
            entry, = self.load(self.index)["releases"]
            self.assertEqual(entry["build_source"]["commit"], source, (tag, body))

    def test_symbols_need_the_runner_archive(self):
        stem = "executorch-v1.5.1-android-arm64-xnnpack"
        assets = [dict(name=stem+"-symbols.tar.gz"+suffix) for suffix in ("", ".sha256")]
        release = dict(tag_name="android-executorch-v1.5.1", assets=assets)
        path = self.save(self.work / "github.json", [release])
        self.assertIn("runner archive", self.build_index(path, code=1).stderr)
        self.assertFalse(self.index.exists())
        assets.append(dict(name=stem+".tar.gz"))
        self.build_index(self.save(path, [release]))
        entry, = self.load(self.index)["releases"]
        self.assertEqual([row["name"] for row in entry["archives"]], [stem+".tar.gz"])
        self.assertEqual(len(entry["assets"]), 3)
        self.check_index(path)

    def test_an_executorch_release_has_its_files_and_licences(self):
        """From the stored records of its archive; without them, or with another program in them, no index is written."""
        tag = "android-executorch-v1.5.1"
        stem = "executorch-v1.5.1-android-arm64-xnnpack"
        asset = dict(name=stem + ".tar.gz", size=1, digest="sha256:" + "1" * 64)
        snapshot = self.save(self.work / "github.json", [
            dict(tag_name=tag, published_at="2026-12-20T01:00:00Z", assets=[asset]), *self.load(RELEASES)])
        self.build_index(snapshot, "--records", RECORDS)
        data = self.load(self.index)
        entry = next(entry for entry in data["releases"] if entry["tag"] == tag)
        pins = ROOT.parent / "android" / "engine-pins.json"
        if pins.exists():
            pin = self.load(pins)["executorch"]["v1.5.1"]
        else:
            saved = next(r for r in self.load(RECORDS.parent / "index.json")["releases"] if r["tag"] == tag)
            pin = dict(saved["engines"]["executorch"], **{n+"_sha256": h for n, h in saved["archives"][0]["files"].items()})
        self.assertEqual(entry["engines"], {"executorch": {"version": "v1.5.1", "commit": pin["commit"]}})
        row, = entry["archives"]
        self.assertEqual((row["name"], row["sha256"], row["variant"], row["default"]), (asset["name"], "1" * 64, "xnnpack", True))
        for name in ("llama_main", "gemma4_e2e_runner", "et_native_bench"):
            self.assertEqual(row["files"][name], pin[name + "_sha256"])
        self.assertEqual({name for name in row["files"] if name.endswith(".txt")}, {"NOTICE.txt", "THIRD_PARTY_LICENSES.txt"})
        self.assertNotIn("v1.5.1", json.dumps(data["latest"]), "`latest` answers for LiteRT-LM alone")
        self.check_index(snapshot)

        records = self.work / "records"
        folder = records / tag / stem
        shutil.copytree(RECORDS / tag / stem, folder)
        for other in RECORDS.iterdir():
            if other.name != tag:
                (records / other.name).symlink_to(other)
        self.build_index(snapshot, "--records", records)
        sums = folder / "SHA256SUMS"
        kept = sums.read_text()
        sums.write_text(kept.replace(pin["et_native_bench_sha256"], "0" * 64))
        self.assertIn("records disagree on et_native_bench", self.build_index(snapshot, "--records", records, code=1).stderr)
        sums.write_text("".join(line for line in kept.splitlines(True) if "NOTICE" not in line))
        self.assertIn("NOTICE.txt", self.build_index(snapshot, "--records", records, code=1).stderr)
        shutil.rmtree(records / tag)
        self.assertIn("build records", self.build_index(snapshot, "--records", records, code=1).stderr)

    def test_executorch_linux(self):
        from types import SimpleNamespace
        import side_build_fetch
        tag = "linux-executorch-v1.7.0"
        stem = "executorch-v1.7.0-linux-x64-xnnpack"
        records = self.work/"records"
        folder = records/tag/stem
        folder.mkdir(parents=True)
        asset = dict(name=stem+".tar.gz", size=1, digest="sha256:"+"1"*64)
        snapshot = self.save(self.work/"github.json", [dict(tag_name=tag, assets=[asset])])
        programs = {n: dict(sha256="2"*64) for n in ("llama_main", "et_llama_passes")}
        data = dict(engine="executorch", tag="v1.7.0", commit="a"*40, backend="xnnpack", runners=programs)
        files = {**{n: "2"*64 for n in programs}, "NOTICE.txt": "3"*64, "THIRD_PARTY_LICENSES.txt": "4"*64}
        def record(**changes):
            path = self.save(folder/"BUILD_INFO.json", dict(data, **changes))
            sums = hashlib.sha256(path.read_bytes()).hexdigest()+"  BUILD_INFO.json\n"
            (folder/"SHA256SUMS").write_text(sums+"".join(f"{h}  {n}\n" for n,h in files.items()))
        record()
        self.build_index(snapshot, "--records", records)
        self.check_index(snapshot)
        index = self.load(self.index)
        entry, = index["releases"]
        self.assertEqual(entry["platform"], "linux-x64")
        self.assertEqual(entry["engines"], {"executorch": dict(version="v1.7.0", commit="a"*40)})
        self.assertEqual(entry["archives"][0]["files"], files)
        self.assertNotIn("linux-x64", index["latest"])
        phone = SimpleNamespace(engine="executorch", label="v1.7.0", local="executorch-v1.7.0")
        self.assertIsNone(side_build_fetch.source(phone, index))
        for change in (dict(backend="mlx"), dict(runners={}), dict(tag="v1.6.0"), dict(commit="bad")):
            record(**change)
            self.assertIn("wrong Linux build", self.build_index(snapshot, "--records", records, code=1).stderr)
        for wrong in (tag+"-mlx", tag.replace("linux", "macos"), tag.replace("executorch", "yardstick")):
            self.build_index(self.save(snapshot, [dict(tag_name=wrong, assets=[asset])]), code=1)

    def test_executorch_mlx(self):
        tag = "macos-executorch-v1.7.0-mlx"
        stem = "executorch-v1.7.0-macos-arm64-mlx"
        records = self.work/"records"
        folder = records/tag/stem
        folder.mkdir(parents=True)
        asset = dict(name=stem+".tar.gz", size=1, digest="sha256:"+"1"*64)
        snapshot = self.save(self.work/"github.json", [dict(tag_name=tag, published_at="2026-12-27", assets=[asset])])
        programs = {name: dict(sha256="2"*64) for name in ("llama_main", "et_llama_passes")}
        info = self.save(folder/"BUILD_INFO.json", dict(engine="executorch", tag="v1.7.0", commit="a"*40, backend="mlx",
                         mlx_commit="b"*40, runners=programs, metallib=dict(sha256="3"*64, size_bytes=123)))
        files = {**{name: "2"*64 for name in programs}, "mlx.metallib": "3"*64,
                 "NOTICE.txt": "4"*64, "THIRD_PARTY_LICENSES.txt": "5"*64}
        sums = folder/"SHA256SUMS"
        keep = hashlib.sha256(info.read_bytes()).hexdigest()+"  BUILD_INFO.json\n"
        keep += "".join(f"{digest}  {name}\n" for name, digest in files.items())
        sums.write_text(keep)
        self.build_index(snapshot, "--records", records)
        entry, = self.load(self.index)["releases"]
        row, = entry["archives"]
        self.assertEqual(entry["engines"], {"executorch": dict(version="v1.7.0", commit="a"*40)})
        self.assertEqual((row["variant"], row["files"]), ("mlx", files))
        self.check_index(snapshot)
        for bad in (keep.replace("3"*64, "7"*64), keep.replace("mlx.metallib", "other"), keep+"6"*64+"  extra\n"):
            sums.write_text(bad)
            self.build_index(snapshot, "--records", records, code=1)
        for wrong in (tag.removesuffix("-mlx"), tag.replace("macos", "android")):
            self.build_index(self.save(snapshot, [dict(tag_name=wrong, assets=[asset])]), code=1)

    def test_index_is_byte_identical(self):
        self.build_index()
        expected = self.index.read_bytes()
        self.build_index()
        self.assertEqual(self.index.read_bytes(), expected)
        releases = self.load(RELEASES)
        for release in releases:
            release["assets"].reverse()
        releases.reverse()
        self.build_index(self.save(self.work / "reversed.json", releases))
        self.assertEqual(self.index.read_bytes(), expected)

    def test_derived_version_keeps_an_explicit_android_prerelease(self):
        release = self.load(RELEASES)[0]
        release["tag_name"] = "android-litert-lm-v0.21.0-rc.1-pregpu"
        release["assets"][-1]["name"] = "litert-lm-v0.21.0-rc.1-pregpu-android-arm64.tar.gz"
        self.build_index(self.save(self.work / "prerelease.json", [release]))
        data = self.load(self.index)
        self.assertEqual(data["releases"][0]["engines"]["litert-lm"]["version"], "v0.21.0-rc.1")

    def test_index_uses_a_downloaded_manifest(self):
        tag = "ios-yardstick-future-test"
        record = "ios.litert.BUILD_INFO.json"
        archive = self.archive("ios.tar.gz", record)
        self.make("ios", tag, [record], [str(archive)], "default")
        manifests = self.work / "manifests"
        downloaded = manifests / tag / "release.json"
        downloaded.parent.mkdir(parents=True)
        downloaded.write_bytes(self.manifest.read_bytes())
        release = dict(tag_name=tag, published_at="2026-12-19T01:00:00Z", assets=[
            dict(name=file.name, size=file.stat().st_size,
                 digest="sha256:" + hashlib.sha256(file.read_bytes()).hexdigest())
            for file in (archive, downloaded)
        ])
        snapshot = self.save(self.work / "github.json", [release, *self.load(RELEASES)])
        self.build_index(snapshot, code=1)
        self.build_index(snapshot, "--manifests", manifests)
        index = self.load(self.index)
        entry = index["releases"][0]
        manifest = self.load(downloaded)
        self.assertEqual(entry["source"], "manifest")
        self.assertEqual(entry["build_source"], manifest["source"])
        self.assertEqual(entry["engines"], manifest["engines"])
        self.assertEqual(entry["archives"], manifest["archives"])
        self.assertEqual(index["latest"]["ios-arm64"]["v0.20.1"],
                         {"standard": dict(tag=tag, archives=[archive.name])})
        self.check_index(snapshot)
        listed = self.load(downloaded)
        listed["archives"].append(dict(listed["archives"][0], name="ios.tar.gz.sha256", default=False))
        self.save(downloaded, listed)
        release["assets"][1].update(size=downloaded.stat().st_size,
                                    digest="sha256:" + hashlib.sha256(downloaded.read_bytes()).hexdigest())
        release["assets"].append(dict(release["assets"][0], name="ios.tar.gz.sha256"))
        result = self.build_index(self.save(snapshot, [release]), "--manifests", manifests, code=1)
        self.assertIn("indexed asset is gone: ios.tar.gz.sha256", result.stderr)
        downloaded.write_text(downloaded.read_text() + " ")
        result = self.build_index(snapshot, "--manifests", manifests, code=1)
        self.assertIn("differs from the published release.json", result.stderr)

    def test_check_reports_changed_size_and_publication(self):
        self.build_index()
        releases = self.load(RELEASES)
        releases[0]["assets"][0]["size"] += 1
        releases[0]["published_at"] = "2026-12-19T01:00:00Z"
        text = self.check_index(self.save(self.work / "changed.json", releases), code=1).stdout
        self.assertIn("changed size for", text)
        self.assertIn("changed published_at", text)

    def test_check_reports_release_name_and_digest_differences(self):
        self.build_index()
        releases = self.load(RELEASES)
        changed = next(row for row in releases if row["tag_name"] == MAC_TAG)
        changed["assets"][0]["digest"] = "sha256:" + "0" * 64
        changed["assets"][-1]["name"] = "renamed.txt"
        removed = releases.pop()["tag_name"]
        releases.append(dict(tag_name="new-release", assets=[]))
        snapshot = self.save(self.work / "changed.json", releases)
        lines = self.check_index(snapshot, code=1).stdout.splitlines()
        self.assertEqual(len(lines), 5)
        self.assertIn(f"{removed}: indexed release is gone", lines)
        self.assertIn("new-release: release missing from index", lines)
        self.assertIn(f"{MAC_TAG}: asset missing from index: renamed.txt", lines)
        self.assertIn(f"{MAC_TAG}: indexed asset is gone: LICENSES-3786ea28.txt", lines)
        self.assertTrue(any(f"{MAC_TAG}: changed digest for {changed['assets'][0]['name']}" in line
                            for line in lines))

    def test_check_refuses_a_wrong_platform_or_lookup(self):
        for change in ("platform", "latest"):
            self.build_index(RELEASES, "--records", RECORDS)
            index = self.load(self.index)
            mac = next(entry for entry in index["releases"] if entry["tag"] == MAC_TAG)
            if change == "platform":
                mac["platform"] = "android-arm64"
            else:
                index["latest"]["macos-arm64"]["v0.20.2"]["standard"]["archives"] = [mac["archives"][0]["name"]]
            self.save(self.index, index)
            self.assertIn(change, self.check_index(code=1).stdout)

    def test_make_reads_the_library_version_inside_each_macos_archive(self):
        archives = []
        for number, folder in enumerate(sorted((RECORDS / MAC_TAG).iterdir())):
            path = self.work / f"{number}.tar.gz"
            with tarfile.open(path, "w:gz") as stream:
                stream.add(folder / "BUNDLE.json", arcname=f"{folder.name}/BUNDLE.json")
            archives.append(f"{path}:variant{number}")
        self.make("macos", MAC_TAG, ["mac.BUNDLE.json"], archives, "variant1")
        rows = self.load(self.manifest)["archives"]
        self.assertEqual([row["litert_lm_library_version"] for row in rows], ["v0.20.1", "v0.20.2", "v0.20.2"])

    def test_latest_uses_archive_build_time_to_break_publication_ties(self):
        records = self.work / "records"
        published = "2026-12-19T01:00:00Z"
        releases = []
        for tag, publication, builds in (
            ("macos-yardstick-v0.20.2-z", published, {"older": "2026-12-18T18:00:00+02:00"}),
            ("macos-yardstick-v0.20.2-a", published, {"winner": "2026-12-18T17:00:00Z",
                                                     "other": "2026-12-18T16:00:00Z"}),
            ("macos-yardstick-v0.20.2-x", "2026-12-19T00:00:00Z", {"early": "2026-12-19T00:00:00Z"}),
        ):
            assets = []
            for name, built in builds.items():
                folder = records / tag / name
                folder.mkdir(parents=True)
                record = self.load(DATA / "mac.BUNDLE.json")
                self.save(folder / "BUNDLE.json", dict(record, date=built))
                assets.append(dict(name=f"{name}.tar.gz"))
            releases.append(dict(tag_name=tag, published_at=publication, assets=assets))
        snapshot = self.save(self.work / "github.json", releases)
        self.build_index(snapshot, "--records", records)
        result = self.load(self.index)["latest"]["macos-arm64"]["v0.20.2"]["standard"]
        self.assertEqual(result, dict(tag="macos-yardstick-v0.20.2-a", archives=["winner.tar.gz"]))
        self.check_index(snapshot)

    def test_core_ai_pins_come_from_each_archive(self):
        records = self.work / "records"
        manifests = self.work / "manifests"
        manifest = manifests / MAC_TAG / "release.json"
        manifest.parent.mkdir(parents=True)
        for second_pin in (None, "b" * 40, "a" * 40):
            with self.subTest(second_pin=second_pin):
                archives = []
                for name, pin in (("first", "a" * 40), ("second", second_pin)):
                    folder = records / MAC_TAG / name
                    folder.mkdir(parents=True, exist_ok=True)
                    record = self.load(DATA / "mac.BUNDLE.json")
                    record["date"] = ("2026-12-18T18:00:00Z" if name == "first"
                                      else "2026-12-19T00:00:00Z")
                    if pin:
                        record["engine_pins"]["core-ai"] = {"version": pin}
                    path = self.save(folder / "BUNDLE.json", record)
                    archive = self.work / f"{name}.tar.gz"
                    with tarfile.open(archive, "w:gz") as stream:
                        stream.add(path, arcname="bundle/BUNDLE.json")
                    archives.append(archive)

                self.make("macos", MAC_TAG, [records / MAC_TAG / "first" / "BUNDLE.json"],
                          [str(archives[0]), f"{archives[1]}:other"], "default")
                data = self.load(self.manifest)
                # Seed an old release-level claim to verify that index checks the archive pins.
                self.save(manifest, dict(data, engines={
                    **data["engines"], "coreai-models": {"commit": "a" * 40},
                }))
                entries = [data]
                for files, option, directory in ((archives, "--records", records),
                                                 ([*archives, manifest], "--manifests", manifests)):
                    snapshot = self.save(self.work / "github.json", [dict(tag_name=MAC_TAG, assets=[
                        dict(name=file.name, size=file.stat().st_size,
                             digest="sha256:" + hashlib.sha256(file.read_bytes()).hexdigest())
                        for file in files
                    ])])
                    self.build_index(snapshot, option, directory)
                    self.check_index(snapshot)
                    indexed = self.load(self.index)
                    self.assertEqual(indexed["latest"]["macos-arm64"]["v0.20.2"]["standard"],
                                     dict(tag=MAC_TAG, archives=[archives[1].name]))
                    entries.append(indexed["releases"][0])
                for entry in entries:
                    self.assertEqual(entry["archives"][0]["coreai_models_commit"], "a" * 40)
                    self.assertEqual(entry["archives"][1].get("coreai_models_commit"), second_pin)
                    self.assertEqual(entry["archives"][1]["built"], "2026-12-19T00:00:00+00:00")
                    if second_pin == "a" * 40:
                        self.assertEqual(entry["engines"]["coreai-models"], {"commit": second_pin})
                    else:
                        self.assertNotIn("coreai-models", entry["engines"])
                if second_pin is None:
                    self.assertNotIn("coreai_models_commit", data["archives"][1])
                    index = self.load(self.index)
                    index["releases"][0]["engines"]["coreai-models"] = {"commit": "a" * 40}
                    self.save(self.index, index)
                    self.assertIn("release-level Core AI pin", self.check_index(snapshot, code=1).stdout)

    def test_check_refuses_changed_digest_in_index_archive(self):
        self.build_index()
        index = self.load(self.index)
        mac = next(entry for entry in index["releases"] if entry["tag"] == MAC_TAG)
        archive = mac["archives"][0]
        archive["sha256"] = "0" * 64
        self.save(self.index, index)
        lines = self.check_index(code=1).stdout.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn(f"changed digest for {archive['name']}", lines[0])


if __name__ == "__main__":
    unittest.main()

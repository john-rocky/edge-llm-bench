#!/usr/bin/env python3
"""Offline release-day checks. Run with python3 scripts/test_release_litert_lm_android.py."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "android/scripts"))
import release_litert_lm_android as release

FIXTURES = release.SCRIPTS / "testdata/litert_lm_release"
TAG = "v0.20.1"
FAKE_NOTICES = release.third_party_licenses.render(TAG, [
    {"name": "fake", "version": "1", "licence": "MIT", "files": [("LICENSE", "a licence text\n")]}])
FAKE_LICENSES = {name: (FAKE_NOTICES if name == release.third_party_licenses.NAME else f"{name}\n").encode()
                 for name in release.LICENSES}


class ReleaseDayTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)
        self.read_licenses = release.read_licenses
        licenses = patch.object(release, "read_licenses", return_value=FAKE_LICENSES)
        licenses.start()
        self.addCleanup(licenses.stop)

    def test_maven_poms(self):
        for version, gpu in (("0.19.0", None), ("0.20.0", "2.4.0"), ("0.20.1", "2.4.1")):
            with self.subTest(version=version):
                pom = FIXTURES / "maven" / f"litertlm-android-{version}.pom"
                self.assertEqual(release.direct_gpu_version(pom), gpu)

    def test_only_one_concrete_direct_dependency(self):
        dependency = ("<dependency><groupId>com.google.ai.edge.litert</groupId>"
                      "<artifactId>litert-gpu</artifactId><version>2.4.1</version></dependency>")
        managed = f"<dependencyManagement><dependencies>{dependency}</dependencies></dependencyManagement>"
        self.assertIsNone(release.direct_gpu_version(io.StringIO(f"<project>{managed}</project>")))
        for dependencies in (dependency * 2, dependency.replace("2.4.1", "${gpu.version}")):
            with self.subTest(dependencies=dependencies), self.assertRaisesRegex(release.ReleaseError, "one direct"):
                release.direct_gpu_version(io.StringIO(f"<project><dependencies>{dependencies}</dependencies></project>"))

    def test_fixes_table(self):
        table = release.read_fixes()
        self.assertNotIn("v0.20.0", table)
        fix, = table[TAG]
        self.assertEqual(fix.patch.name, "ml-drift-gl-include.patch")
        self.assertEqual(fix.patch.relative_to(release.SCRIPTS).as_posix(), release.ML_DRIFT_FIX)
        self.assertIn("-I external/ml_drift", fix.patch.read_text())
        self.assertIn("GL schema", fix.reason)

    def test_maven_versions_table(self):
        self.assertEqual(release.engine_version(TAG), "0.20.1")
        self.assertEqual(release.engine_version("v0.20.2"), "0.20.1")
        self.assertIn("/litertlm-android/0.20.1/litertlm-android-0.20.1.pom", release.pom_url("v0.20.2"))
        version, reason = release.read_maven_versions()["v0.20.2"]
        self.assertEqual(version, "0.20.1")
        self.assertIn("no litertlm-android 0.20.2", reason)

    @patch.object(release, "dashboard_gpu_build", return_value="v0.19.0-pregpu")
    def test_four_release_bodies(self, _dashboard_gpu_build):
        fixtures = FIXTURES / "build_info"
        fix_table = release.read_fixes()
        for tag in ("v0.20.0", TAG):
            cpu_sums = release.checksums((fixtures / f"SHA256SUMS.{tag}").read_text())
            for label in (tag, tag + "-pregpu"):
                with self.subTest(label=label):
                    facts = release.build_info((fixtures / f"BUILD_INFO.{label}").read_text())
                    sums = release.checksums((fixtures / f"SHA256SUMS.{label}").read_text())
                    fixes = fix_table.get(tag, ())
                    body = release.render_body(tag, cpu_sums, facts, sums, fixes)
                    self.assertEqual(body.splitlines().count(release.CHECKED), 1)
                    self.assertNotIn("Checked on ", body)
                    note = release.checked_note(release.SCRIPTS / "release_notes" / f"{label}.md")
                    body = release.render_body(tag, cpu_sums, facts, sums, fixes, note)
                    expected = FIXTURES / "bodies" / f"body.{label}.md"
                    self.assertEqual(body.encode("utf-8"), expected.read_bytes())

    def test_historical_bodies_do_not_depend_on_the_live_matrix(self):
        with patch.object(release, "dashboard_gpu_build", return_value="v0.99.0-pregpu") as live:
            self.test_four_release_bodies()
        live.assert_not_called()

    def test_checkout_accelerator_is_unsupported(self):
        native = self.work / "prebuilt/android_arm64" / release.NATIVE_GPU
        native.parent.mkdir(parents=True)
        native.write_bytes(b"tag accelerator")
        with patch.object(release, "run") as runner:
            with self.assertRaisesRegex(release.ReleaseError, "only.*Maven"):
                release.gpu_environment("v0.19.0", self.work, self.work, {})
        runner.assert_not_called()
        digest = "a" * 64
        facts = {"gpu_accelerator_file": f"{native.name} sha256 {digest} "
                 f"(the checkout's prebuilt/android_arm64/{native.name})"}
        with self.assertRaisesRegex(release.ReleaseError, "only.*Maven"):
            release.accelerator_provenance(facts, {native.name: digest}, "v0.19.0")

    def test_maven_accelerator_records_aar_digest_and_member(self):
        def download(command, **_kwargs):
            destination = command[-1]
            if destination.suffix == ".pom":
                pom = FIXTURES / "maven" / command[-3].rsplit("/", 1)[-1]
                destination.write_bytes(pom.read_bytes())
            else:
                with zipfile.ZipFile(destination, "w") as archive:
                    archive.writestr(release.AAR_MEMBER, b"arm64 accelerator")

        with patch.object(release, "run", side_effect=download) as runner:
            env = release.gpu_environment(TAG, self.work, self.work, {})
        urls = [call.args[0][-3] for call in runner.call_args_list]
        aar_url = release.aar_url("2.4.1")
        self.assertEqual(urls, [release.pom_url(TAG), aar_url.removesuffix(".aar") + ".pom", aar_url])
        self.assertEqual(Path(env["LITERTLM_GPU_ACCELERATOR_SO"]).read_bytes(), b"arm64 accelerator")
        digest = release.sha256_file(self.work / "litert-gpu.aar")
        self.assertEqual(env["LITERTLM_GPU_ACCELERATOR_SOURCE"],
                         f"{urls[0]} -> {aar_url} sha256 {digest}, {release.AAR_MEMBER}")

    def test_maven_accelerator_refuses_non_apache_pom(self):
        def download(command, **_kwargs):
            url = command[-3]
            self.assertTrue(url.endswith(".pom"), "AAR download must follow the license check")
            source = FIXTURES / "maven" / url.rsplit("/", 1)[-1]
            text = source.read_text().replace("The Apache Software License, Version 2.0", "Other Software License")
            command[-1].write_text(text)

        with patch.object(release, "run", side_effect=download), \
                self.assertRaisesRegex(release.ReleaseError, "Apache"):
            release.gpu_environment(TAG, self.work, self.work, {})

    def fake_build(self):
        label = self.work / TAG
        label.mkdir()
        artifacts = (*release.TOOLS, "libFake.so")
        (label / "BUILD_INFO").write_bytes((FIXTURES / "build_info" / f"BUILD_INFO.{TAG}").read_bytes())
        contents = {name: name.encode("ascii") for name in artifacts}
        sums = []
        for name, data in contents.items():
            (label / name).write_bytes(data)
            sums.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
        for name in release.TOOLS:
            (label / name).chmod(0o755)
        (label / "SHA256SUMS").write_text("".join(sums))
        return label, contents

    def test_pack_file_list_metadata_and_checksums(self):
        label, contents = self.fake_build()
        for extra in (".DS_Store", "._litert_lm_main"):
            (label / extra).write_bytes(b"macOS metadata")
        with redirect_stdout(io.StringIO()):
            path = release.pack(release.read_build(label, TAG, TAG), self.work, FAKE_LICENSES)
        top = release.archive_root(TAG)
        with tarfile.open(path, "r:gz") as tar:
            members = tar.getmembers()
            self.assertEqual({m.name for m in members}, {top, f"{top}/SHA256SUMS",
                             *(f"{top}/{name}" for name in (*contents, *release.LICENSES))})
            for name, data in FAKE_LICENSES.items():
                with tar.extractfile(f"{top}/{name}") as stream:
                    self.assertEqual(stream.read(), data)
            for member in members:
                self.assertEqual((member.uid, member.gid, member.uname, member.gname), (0, 0, "root", "wheel"))
                self.assertEqual(member.pax_headers, {})
            with tar.extractfile(f"{top}/SHA256SUMS") as manifest:
                archived = manifest.read()
            self.assertEqual(archived, (label / "SHA256SUMS").read_bytes())
            for name, digest in release.checksums(archived.decode()).items():
                with tar.extractfile(f"{top}/{name}") as stream:
                    self.assertEqual(hashlib.sha256(stream.read()).hexdigest(), digest)
            self.assertEqual(tar.getmember(f"{top}/litert_lm_main").mode, 0o755)

    def test_pack_rejects_manifest_mismatch_and_unsafe_paths(self):
        label, _ = self.fake_build()
        (label / "libFake.so").write_bytes(b"changed")
        with self.assertRaisesRegex(release.ReleaseError, "SHA256SUMS mismatch"):
            release.read_build(label, TAG, TAG)
        with self.assertRaisesRegex(release.ReleaseError, "unexpected or duplicate"):
            release.checksums(f"{'a' * 64}  ../outside.so\n")

    def packed(self, licenses=FAKE_LICENSES):
        label, _ = self.fake_build()
        build = release.read_build(label, TAG, TAG)
        with redirect_stdout(io.StringIO()):
            return release.pack(build, self.work, licenses), build

    def test_archive_licence_files_are_checked_by_their_bytes(self):
        path, build = self.packed()
        top = release.archive_root(TAG)
        self.assertTrue(release.verified_tar(path, top, build.sums, build.manifest, FAKE_LICENSES))
        other = dict(FAKE_LICENSES, **{release.LICENSES[1]: b"another text\n"})
        with self.assertRaisesRegex(release.ReleaseError, "LICENSE-Dawn.txt differs"):
            release.verified_tar(path, top, build.sums, build.manifest, other)
        with self.assertRaisesRegex(release.ReleaseError, "unexpected or duplicate"):
            release.verified_tar(path, top, build.sums, build.manifest)

    def test_a_published_archive_may_be_the_old_form_but_not_half_of_the_new(self):
        path, build = self.packed()
        top = release.archive_root(TAG)
        self.assertTrue(release.verified_tar(path, top, build.sums, build.manifest, published=True))
        old = self.work / "old.tar.gz"
        half = self.work / "half.tar.gz"
        for target, dropped in ((old, release.LICENSES), (half, release.LICENSES[2:])):
            with tarfile.open(path, "r:gz") as source, tarfile.open(target, "x:gz", format=tarfile.USTAR_FORMAT) as out:
                for member in source:
                    if member.name.rsplit("/", 1)[-1] not in dropped:
                        out.addfile(member, source.extractfile(member) if member.isfile() else None)
        self.assertFalse(release.verified_tar(old, top, build.sums, build.manifest, published=True))
        with self.assertRaisesRegex(release.ReleaseError, "missing archive members"):
            release.verified_tar(old, top, build.sums, build.manifest, FAKE_LICENSES)
        with self.assertRaisesRegex(release.ReleaseError, "missing archive members"):
            release.verified_tar(half, top, build.sums, build.manifest, published=True)

    def unattended(self, tag=TAG, extra=b"", publishing=False, committed=None):
        """package() as the build step leaves a new tag: no committed file unless COMMITTED."""
        label = self.work / TAG
        if not label.exists():
            self.fake_build()
        (label / "libFake.so").write_bytes(extra or b"libFake.so")
        lines = [f"{hashlib.sha256((label / name).read_bytes()).hexdigest()}  {name}\n"
                 for name in (*release.TOOLS, "libFake.so")]
        (label / "SHA256SUMS").write_text("".join(lines))
        args = SimpleNamespace(tag=tag, work_dir=self.work / "out", replay_device_notes=False)
        args.work_dir.mkdir(exist_ok=True)
        licenses = committed if committed is not None else {
            name: data for name, data in FAKE_LICENSES.items() if name != release.third_party_licenses.NAME}
        with patch.object(release, "read_licenses", return_value=licenses), \
                patch.dict(release.os.environ, {"BENCH_NOTICES_LOG": str(self.work / "notices.log")}), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            release.package(args, [release.read_build(label, TAG, TAG)], (), {TAG: release.CHECKED},
                            publishing=publishing)
        return err.getvalue()

    def test_a_tag_without_its_file_is_packed_and_only_publishing_waits(self):
        self.assertIn("publishing would wait for a person", self.unattended())
        self.assertTrue((self.work / "out" / (release.archive_root(TAG) + ".tar.gz")).is_file())
        self.assertFalse((self.work / "notices.log").exists())
        with self.assertRaisesRegex(release.NoticesHeld, "could not write it"):
            self.unattended(publishing=True)
        line = (self.work / "notices.log").read_text()
        self.assertRegex(line, rf"^\d{{4}}-\d\d-\d\d \d\d:\d\d:\d\d {TAG} waits: publishing needs a person: ")
        self.assertEqual(line.count("\n"), 1)

    def test_a_library_the_file_does_not_name_holds_publishing(self):
        err = self.unattended(extra=b"external/a_new_library/src/x.cc", committed=FAKE_LICENSES)
        self.assertIn("external/a_new_library", err)
        with self.assertRaisesRegex(release.NoticesHeld, "external/a_new_library"):
            self.unattended(extra=b"external/a_new_library/src/x.cc", committed=FAKE_LICENSES, publishing=True)

    def test_the_builds_own_file_publishes_only_without_new_matter(self):
        notices = release.third_party_licenses
        root = self.work / "scripts/release_licenses"
        def render(*parts):
            return notices.render(TAG, [{"name": n, "version": "1", "licence": "MIT",
                                         "files": [("LICENSE", text)]} for n, text in parts])
        first = ("first", "Copyright (c) 2020 One\nPermission is hereby granted, free of charge\n")
        (root / "v0.1.0").mkdir(parents=True)
        (root / "v0.1.0" / notices.NAME).write_text(render(first))
        build = SimpleNamespace(label="v0.2.0", directory=self.work, sums={}, facts={})
        def holds(text):
            return release.notice_holds("v0.2.0", {notices.NAME: text.encode()}, [build], self.work / "scripts")
        with patch.object(release, "check_third_party"):
            self.assertEqual(holds(render(first)), [])
            self.assertEqual(holds(render(first, ("second", "another text\n"))), ["new components: second"])
            grown = ("first", first[1] + "Copyright 2027 Two\nGNU GENERAL PUBLIC LICENSE\n")
            self.assertEqual(holds(render(grown)),
                             ["new licence kinds: GPL", "new copyright lines in: first",
                              "changed licence texts in: first"])
            (root / "v0.1.0" / notices.NAME).unlink()
            self.assertEqual(holds(render(first)), ["no earlier tag's file to compare with"])
            (root / "v0.2.0").mkdir()
            (root / "v0.2.0" / notices.NAME).write_text(render(first))
            self.assertEqual(holds(render(grown)), [])  # a committed file was read by a person

    def test_a_failed_write_of_the_file_does_not_stop_the_build(self):
        built, scratch = self.work / "built", self.work / "scratch"
        built.mkdir()
        scratch.mkdir()
        args = SimpleNamespace(tag=TAG)
        def fail(command, **options):
            (built / release.third_party_licenses.NAME).write_text("half")
            return SimpleNamespace(returncode=2)
        with patch.object(release.subprocess, "run", side_effect=fail), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()) as err:
            release.write_notices(args, self.work, scratch, self.work, built, {}, self.work / "notices.log")
        self.assertIn("NOT written", err.getvalue())
        self.assertFalse((built / release.third_party_licenses.NAME).exists())

    def test_the_accelerator_notices_are_those_of_the_shipped_version(self):
        digest = hashlib.sha256(b"accelerator").hexdigest()
        (self.work / release.MAVEN_GPU).write_bytes(b"accelerator")
        origin = (f"com.google.ai.edge.litert:litert-gpu:2.5.0 (Google Maven; AAR sha256 {digest}), its "
                  f"{release.AAR_MEMBER}: the GPU accelerator that com.google.ai.edge.litertlm:litertlm-android:"
                  f"{release.engine_version(TAG)} depends on")
        build = SimpleNamespace(label=f"{TAG}-pregpu", directory=self.work, sums={release.MAVEN_GPU: digest},
                                facts={"gpu_accelerator_file": f"{release.MAVEN_GPU} sha256 {digest} ({origin})"})

        def licenses(version):
            name = release.third_party_licenses.GPU_COMPONENT
            text = release.third_party_licenses.render(TAG, [
                {"name": name, "version": version, "licence": "Apache-2.0", "files": [("LICENSE", "a text\n")]}])
            return {release.third_party_licenses.NAME: text.encode()}

        release.check_third_party(licenses("2.5.0"), [build], TAG)
        with self.assertRaisesRegex(release.ReleaseError, "litert-gpu 2.4.1; .*of 2.5.0"):
            release.check_third_party(licenses("2.4.1"), [build], TAG)

    def test_committed_licence_files_of_the_current_tag(self):
        files = self.read_licenses("v0.21.0")
        self.assertEqual(sorted(files), sorted(release.LICENSES))

    def test_existing_outputs_are_reused_or_refused(self):
        label, _ = self.fake_build()
        builds = [release.read_build(label, TAG, TAG)]
        args = SimpleNamespace(tag=TAG, work_dir=self.work, replay_device_notes=False)
        archive = self.work / (release.archive_root(TAG) + ".tar.gz")
        body = self.work / f"body.{TAG}.md"
        with redirect_stdout(io.StringIO()):
            release.package(args, builds, (), {TAG: release.CHECKED})
            initial = archive.read_bytes()
            initial_body = body.read_bytes()
            with patch.object(release, "pack", side_effect=AssertionError("must reuse the existing archive")):
                release.package(args, builds, (), {TAG: release.CHECKED})
                with self.assertRaisesRegex(release.ReleaseError, "different bytes"):
                    release.package(args, builds, (), {TAG: "Checked on the test phone."})
        self.assertEqual(archive.read_bytes(), initial)
        self.assertEqual(body.read_bytes(), initial_body)

    def test_pregpu_pin_stamps_upstream_tag(self):
        label, _ = self.fake_build()
        pins = self.work / "engine-pins.json"
        pins.write_text(json.dumps({"android_pins": {"litert-lm": "v0.19.0"}}, indent=2) + "\n")
        for build_label in (TAG, TAG + "-pregpu"):
            command = release.pin_command(build_label, label, pins, TAG, TAG, "fixture")
            subprocess.run([command[0], "-B", *command[1:]], check=True, capture_output=True)
        registry = json.loads(pins.read_text())
        self.assertEqual(registry["litert-lm"][TAG + "-pregpu"]["engine_version"], TAG)
        self.assertNotIn("engine_version", registry["litert-lm"][TAG])
        self.assertEqual(registry["android_pins"], {"litert-lm": "v0.19.0"})

    def test_publish_requires_checked_note(self):
        argv = [TAG, "--work-dir", str(self.work / "untouched"), "--from-built", str(self.work), "--publish"]
        with patch.object(release.subprocess, "run") as runner, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as refused:
                release.main(argv)
            self.assertEqual(refused.exception.code, 2)
            note = self.work / f"{TAG}.md"
            for text in ("\n", "Still <CHECKED>\n"):
                note.write_text(text)
                self.assertEqual(release.main([*argv, "--device-note-dir", str(self.work)]), 1)
        runner.assert_not_called()
        self.assertFalse((self.work / "untouched").exists())

    def test_publish_requires_from_built(self):
        argv = [TAG, "--work-dir", str(self.work), "--publish", "--device-note-dir", str(self.work)]
        stderr = io.StringIO()
        with patch.object(release.subprocess, "run") as runner, redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as refused:
                release.main(argv)
        self.assertEqual(refused.exception.code, 2)
        self.assertIn("--publish requires --from-built", stderr.getvalue())
        runner.assert_not_called()

    def test_note_directory_is_read_per_label(self):
        labels = (TAG, TAG + "-pregpu")
        for label in labels:
            (self.work / f"{label}.md").write_text(f"Checked {label}.\n")
        argv = [TAG, "--work-dir", str(self.work / "work"), "--from-built", str(self.work),
                "--device-note-dir", str(self.work)]
        with patch.object(release, "read_pair"), patch.object(release, "package") as package, \
                redirect_stdout(io.StringIO()):
            self.assertEqual(release.main(argv), 0)
            self.assertEqual(package.call_args.args[-1], {label: f"Checked {label}." for label in labels})
            (self.work / f"{labels[1]}.md").write_text("<CHECKED>\n")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(release.main(argv), 1)
            package.assert_called_once()

    def test_work_directory_in_bench_is_refused(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr), patch.object(release.subprocess, "run") as runner:
            with self.assertRaises(SystemExit) as refused:
                release.main([TAG, "--work-dir", str(release.BENCH / "scratch"), "--dry-run"])
        self.assertEqual(refused.exception.code, 2)
        self.assertIn("outside the bench checkout", stderr.getvalue())
        runner.assert_not_called()

    def test_publish_reads_each_release_back_before_creating_the_next(self):
        labels = (TAG, TAG + "-pregpu")
        head = "8" * 40
        for label in labels:
            (self.work / f"{release.archive_root(label)}.tar.gz").write_bytes(label.encode())
            (self.work / f"body.{label}.md").write_text(f"Checked {label}.\n")

        for mismatch in ("archive", "body", "assets", None):
            with self.subTest(mismatch=mismatch):
                commands = []

                def gh(command, **_kwargs):
                    commands.append(command)
                    tag = command[3] if command[1] == "release" else command[2].rsplit("/", 1)[-1]
                    label = tag.removeprefix("android-litert-lm-")
                    archive = f"{release.archive_root(label)}.tar.gz"
                    if command[1:3] == ["release", "download"]:
                        readback = Path(command[command.index("--dir") + 1])
                        self.assertTrue(readback.is_relative_to(self.work))
                        self.assertEqual(command[command.index("--pattern") + 1], archive)
                        data = b"changed" if mismatch == "archive" else (self.work / archive).read_bytes()
                        (readback / archive).write_bytes(data)
                    if command[1] == "api":
                        body = (self.work / f"body.{label}.md").read_text()
                        names = [archive, *release.LICENSES]
                        if mismatch == "body":
                            body += "\n"
                        if mismatch == "assets":
                            names.append("extra.txt")
                        return json.dumps({"body": body, "assets": [{"name": n} for n in names]})

                with patch.object(release, "run", side_effect=gh), redirect_stdout(io.StringIO()):
                    if mismatch:
                        with self.assertRaisesRegex(release.ReleaseError, mismatch):
                            release.publish_releases(labels, self.work, head)
                    else:
                        release.publish_releases(labels, self.work, head)
                creates = [command for command in commands if command[1:3] == ["release", "create"]]
                self.assertEqual([command[3] for command in creates],
                                 [release.release_tag(label) for label in reversed(labels)][:1 if mismatch else 2])
                actions = [(c[1], c[2]) for c in commands]
                one_release = [("release", "create"), ("release", "download")]
                if mismatch != "archive":
                    one_release += [("api", f"repos/{release.REPO}/releases/tags/{release.release_tag(labels[1])}")]
                self.assertEqual(actions[:len(one_release)], one_release)
                if not mismatch:
                    self.assertEqual(actions[3:], [("release", "create"), ("release", "download"),
                                     ("api", f"repos/{release.REPO}/releases/tags/{release.release_tag(TAG)}")])
                    for command in creates:
                        self.assertEqual(command[command.index("--target") + 1], head)

    def test_publish_titles_and_latest_flags(self):
        for label, title, latest in (
            (TAG, f"LiteRT-LM {TAG} Android arm64 binaries", "true"),
            (TAG + "-pregpu", f"LiteRT-LM {TAG} Android arm64 binaries, prebuilt GPU accelerator", "false"),
        ):
            for older in (True, False):
                with self.subTest(label=label, not_latest=older):
                    cmd = release.release_command(label, self.work, "8" * 40, not_latest=older)
                    self.assertEqual(cmd[cmd.index("--title") + 1], title)
                    self.assertIn("--latest=" + ("false" if older else latest), cmd)

    def rerun_publish(self, existing, corrupt_label=None, mismatch=None):
        directory, _ = self.fake_build()
        cpu = release.read_build(directory, TAG, TAG)
        gpu = replace(cpu, facts={**cpu.facts, "label": TAG + "-pregpu"})
        builds = [cpu, gpu]
        work = self.work / "release"
        for build in builds:
            (self.work / f"{build.label}.md").write_text(f"Checked {build.label}.\n")

        def package(_args, prepared, _fixes, notes, publishing=False):
            self.assertEqual(publishing, len(existing) < len(builds))
            for build in prepared:
                release.pack(build, work, FAKE_LICENSES)
                (work / f"body.{build.label}.md").write_text(notes[build.label] + "\n")

        actions = []

        def gh(command, **_kwargs):
            action, name = ("api", command[2].rsplit("/", 1)[-1]) if command[1] == "api" else command[2:4]
            label = name.removeprefix("android-litert-lm-")
            actions.append((action, label))
            top = release.archive_root(label)
            archive = work / f"{top}.tar.gz"
            problem = mismatch if label == corrupt_label else None
            if action == "download":
                data = archive.read_bytes()
                if label in existing:
                    tar = bytearray(gzip.decompress(data))
                    if problem in ("checksum", "members"):
                        with tarfile.open(fileobj=io.BytesIO(tar), mode="r:") as payload:
                            library = payload.getmember(f"{top}/libFake.so")
                        if problem == "checksum":
                            tar[library.offset_data] ^= 1
                        else:
                            del tar[library.offset:library.offset_data + tarfile.BLOCKSIZE]
                    data = gzip.compress(tar, mtime=1)
                    self.assertNotEqual(data, archive.read_bytes())
                out = command[command.index("--dir") + 1]
                (out / archive.name).write_bytes(data)
            if action == "api":
                body = (work / f"body.{label}.md").read_text()
                names = [archive.name, *release.LICENSES]
                if problem == "body":
                    body += "\n"
                if problem == "assets":
                    names.pop()
                return json.dumps({"body": body, "assets": [{"name": name} for name in names]})

        argv = [TAG, "--work-dir", str(work), "--from-built", str(self.work),
                "--device-note-dir", str(self.work), "--publish"]
        with patch.object(release, "release_exists", side_effect=lambda label: label in existing), \
                patch.object(release, "resolve_tag", return_value=cpu.facts["commit"]), \
                patch.object(release, "read_pair", return_value=builds), \
                patch.object(release, "publish_target", return_value="8" * 40), \
                patch.object(release, "package", side_effect=package), \
                patch.object(release, "run", side_effect=gh), \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
            result = release.main(argv)
        return result, actions, stderr.getvalue()

    def publish_notices(self, case="plain", digest=None, addition=True):
        notices = release.third_party_licenses
        directory, _ = self.fake_build()
        build = release.read_build(directory, TAG, TAG)
        for label in (TAG, TAG + "-pregpu"):
            (self.work / f"{label}.md").write_text(f"Checked {label}.\n")
        first = {"name": "larch", "licence": "MIT", "files": [("LICENSE", "Permission is hereby granted, free of charge")]}
        second = {**first, "name": "pine"}
        if case in ("unknown", "mixed"):
            second["files"] = [("LICENSE", "Terms unknown")]
        previous = self.work / "v0.1.0" / notices.NAME
        previous.parent.mkdir()
        previous.write_text(notices.render("v0.1.0", [first]))
        if case == "changed terms":
            first["files"] = [("LICENSE", "Keep a copy of this notice.")]
        built = directory / notices.NAME
        if case != "missing":
            parts = [first, second] if addition else [first]
            if case == "mixed":
                parts.append({**first, "name": "elm"})
            data = notices.render(TAG, parts).encode().replace(b"\n", b"\r\n", 1)
            built.write_bytes(data.replace(notices.END.encode(), b"") if case == "broken" else data)
        if case == "unsettled":
            (directory / notices.UNSETTLED).write_text("twig.cc: copied from a branch\n")
        if case == "check":
            (directory / "libFake.so").write_bytes(b"external/thorn/src/leaf.cc")
        log = self.work / "notices.log"
        argv = [TAG, "--work-dir", str(self.work / "release"), "--from-built", str(self.work),
                "--device-note-dir", str(self.work), "--publish"]
        if digest:
            argv += ["--notices-read", hashlib.sha256(built.read_bytes()).hexdigest() if digest == "right" else digest]
        with patch.object(release, "release_exists", return_value=False), \
                patch.object(release, "resolve_tag", return_value="1" * 40), \
                patch.object(release, "read_pair", return_value=[build]), \
                patch.object(release, "publish_target", return_value="8" * 40), \
                patch.object(release, "read_licenses", self.read_licenses), \
                patch.object(notices, "previous_file", return_value=None if case == "no prior" else previous), \
                patch.dict(os.environ, {"BENCH_NOTICES_LOG": str(log)}), \
                patch.object(release, "publish_releases") as published, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            status = release.main(argv)
        if case == "plain" and digest == "right":
            self.assertEqual(status, 0, err.getvalue())
            published.assert_called_once()
            top = release.archive_root(TAG)
            with tarfile.open(self.work / "release" / f"{top}.tar.gz") as archive:
                self.assertEqual(archive.extractfile(f"{top}/{notices.NAME}").read(), data)
            self.assertFalse(log.exists())
            return
        published.assert_not_called()
        diff = built.with_suffix(".diff")
        if case == "plain":
            self.assertEqual(status, 6, err.getvalue())
            for words in (err.getvalue(), log.read_text()):
                self.assertIn(f"{TAG} plain news: new components: pine", words)
            lines = diff.read_text().splitlines()
            self.assertEqual(lines[:2], [f"--- {previous}", f"+++ {built}"])
            self.assertIn(f"+{notices.COMPONENT}pine =====", lines)
        else:
            self.assertEqual(status, 4, err.getvalue())
            self.assertIn(f"{TAG} waits: publishing needs a person", log.read_text())
            if case == "changed terms":
                self.assertIn("changed licence texts in: larch", err.getvalue())
            if case in ("check", "unsettled") and addition:      # one hold hides no other
                self.assertIn("new components: pine", err.getvalue())
            self.assertFalse(diff.exists())

    def test_plain_news_leave_a_diff(self):
        self.publish_notices()

    def test_the_digest_of_the_file_publishes_it(self):
        self.publish_notices(digest="right")

    def test_another_digest_publishes_nothing(self):
        self.publish_notices(digest="0" * 64)

    def test_a_digest_settles_no_changed_terms(self):
        self.publish_notices("changed terms", "right", addition=False)

    def test_a_digest_settles_no_other_hold(self):
        for case in ("check", "unsettled", "no prior", "unknown", "mixed", "broken", "missing"):
            for addition in ((False, True) if case in ("check", "unsettled", "no prior") else (True,)):
                with self.subTest(case=case, addition=addition), tempfile.TemporaryDirectory() as work:
                    with patch.object(self, "work", Path(work)):
                        self.publish_notices(case, "right" if case != "missing" else "0" * 64, addition)

    def test_notices_read_requires_publish(self):
        argv = [TAG, "--work-dir", str(self.work), "--notices-read", "0" * 64]
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as stop:
            release.main(argv)
        self.assertEqual(stop.exception.code, 2)
        self.assertIn("--notices-read requires --publish", err.getvalue())

    def test_a_held_publication_ends_with_its_own_code_and_creates_nothing(self):
        for label in (TAG, TAG + "-pregpu"):
            (self.work / f"{label}.md").write_text(f"Checked {label}.\n")
        argv = [TAG, "--work-dir", str(self.work / "release"), "--from-built", str(self.work),
                "--device-note-dir", str(self.work), "--publish"]
        with patch.object(release, "release_exists", return_value=False), \
                patch.object(release, "resolve_tag", return_value="1" * 40), \
                patch.object(release, "read_pair", return_value=[]), \
                patch.object(release, "publish_target", return_value="8" * 40), \
                patch.object(release, "package", side_effect=release.NoticesHeld("NOTICES: waits")), \
                patch.object(release, "publish_releases") as published, \
                redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as stderr:
            self.assertEqual(release.main(argv), release.NOTICES_HELD)
        published.assert_not_called()
        self.assertIn("NOTICES: waits", stderr.getvalue())

    def test_publish_rerun_checks_existing_pregpu_before_creating_cpu(self):
        gpu = TAG + "-pregpu"
        result, actions, stderr = self.rerun_publish((gpu,))
        self.assertEqual(result, 0, stderr)
        self.assertEqual(actions, [("download", gpu), ("api", gpu), ("create", TAG),
                                   ("download", TAG), ("api", TAG)])

    def test_publish_rerun_checks_both_existing_releases(self):
        gpu = TAG + "-pregpu"
        result, actions, stderr = self.rerun_publish((TAG, gpu))
        self.assertEqual(result, 0, stderr)
        self.assertCountEqual(actions, [("download", TAG), ("api", TAG), ("download", gpu), ("api", gpu)])

    def test_publish_rerun_stops_on_existing_archive_mismatch(self):
        gpu = TAG + "-pregpu"
        result, actions, stderr = self.rerun_publish((gpu,), gpu, "checksum")
        self.assertEqual(result, 1)
        self.assertEqual(actions, [("download", gpu)])
        self.assertIn("checksum mismatch", stderr)
        self.assertIn("already public and must be fixed or deleted before a rerun", stderr)

    def test_publish_rerun_rejects_a_missing_archive_member(self):
        gpu = TAG + "-pregpu"
        result, actions, stderr = self.rerun_publish((gpu,), gpu, "members")
        self.assertEqual(result, 1)
        self.assertEqual(actions, [("download", gpu)])
        self.assertIn("missing archive members", stderr)
        self.assertIn("already public and must be fixed or deleted before a rerun", stderr)

    def test_publish_rerun_stops_on_existing_body_mismatch(self):
        gpu = TAG + "-pregpu"
        result, actions, stderr = self.rerun_publish((gpu,), gpu, "body")
        self.assertEqual(result, 1)
        self.assertEqual(actions, [("download", gpu), ("api", gpu)])
        self.assertIn("readback body differs", stderr)
        self.assertIn("already public and must be fixed or deleted before a rerun", stderr)

    def test_publish_rerun_stops_on_existing_asset_mismatch(self):
        gpu = TAG + "-pregpu"
        result, actions, stderr = self.rerun_publish((TAG, gpu), gpu, "assets")
        self.assertEqual(result, 1)
        self.assertTrue(all(action != "create" for action, _ in actions))
        self.assertIn("readback assets differ", stderr)
        self.assertIn("already public and must be fixed or deleted before a rerun", stderr)

    def test_publish_requires_pins_in_head_and_origin_main(self):
        head = "8" * 40
        sums = {name: hashlib.sha256(name.encode()).hexdigest() for name in (*release.TOOLS, "libFake.so")}
        builds = [SimpleNamespace(label=label, sums=sums) for label in (TAG, TAG + "-pregpu")]
        entry = {f"{name}_sha256": sums[name] for name in release.TOOLS}
        entry["so_files"] = {"libFake.so": sums["libFake.so"]}
        pins_path = self.work / release.PINS
        pins_path.parent.mkdir()
        gpu = TAG + "-pregpu"
        pinned = json.dumps({"litert-lm": {TAG: entry, gpu: {**entry, "engine_version": TAG}}})
        failures = {
            "worktree": "missing LiteRT-LM pins",
            "uncommitted": "missing LiteRT-LM pins",
            "tool": "differ from SHA256SUMS",
            "library": "differ from SHA256SUMS",
            "missing-pin": "missing pin entry for " + gpu,
            "missing-version": "engine_version.*" + re.escape(TAG),
            "wrong-version": "engine_version.*" + re.escape(TAG),
            "missing-origin": "origin/main not found",
            "ancestor": "if the pins are pushed, run git fetch first",
        }

        for failure in (*failures, None):
            with self.subTest(failure=failure):
                pins_path.write_text("{}" if failure == "worktree" else pinned)

                def git(command, **_kwargs):
                    args = command[3:]
                    if args == ["rev-parse", "HEAD"]:
                        return head + "\n"
                    if args == ["show", f"{head}:{release.PINS}"]:
                        if failure == "uncommitted":
                            return "{}"
                        if failure == "tool":
                            return pinned.replace(sums[release.TOOLS[0]], "0" * 64)
                        if failure == "library":
                            return pinned.replace(sums["libFake.so"], "0" * 64)
                        if failure == "missing-pin":
                            return json.dumps({"litert-lm": {TAG: entry}})
                        if failure == "missing-version":
                            return json.dumps({"litert-lm": {TAG: entry, gpu: entry}})
                        if failure == "wrong-version":
                            return json.dumps({"litert-lm": {TAG: entry, gpu: {**entry, "engine_version": gpu}}})
                        return pinned
                    if args == ["rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"]:
                        if failure == "missing-origin":
                            raise release.ReleaseError("reference missing")
                        return head + "\n"
                    self.assertEqual(args, ["merge-base", "--is-ancestor", head, "refs/remotes/origin/main"])
                    if failure in ("ancestor", "missing-origin"):
                        raise release.ReleaseError("not an ancestor")

                with patch.object(release, "BENCH", self.work), patch.object(release, "run", side_effect=git):
                    if failure:
                        with self.assertRaisesRegex(release.ReleaseError, failures[failure]):
                            release.publish_target(builds)
                    else:
                        self.assertEqual(release.publish_target(builds), head)

    def test_pregpu_body_reads_active_gpu_matrix_build(self):
        tag = TAG
        label = tag + "-pregpu"
        meta = FIXTURES / "build_info"
        facts = release.build_info((meta / f"BUILD_INFO.{label}").read_text())
        cpu_sums = release.checksums((meta / f"SHA256SUMS.{tag}").read_text())
        gpu_sums = release.checksums((meta / f"SHA256SUMS.{label}").read_text())
        matrix = self.work / "matrices/dashboard-text-v1.cells"
        matrix.parent.mkdir()
        row = "android litert-lm org/model short-chat backend=gpu engine-build=v1.2.3-pregpu\n"
        matrix.write_text(row + "  # " + row.replace("1.2.3", "2.3.4"))
        with patch.object(release, "BENCH", self.work):
            body = release.render_body(tag, cpu_sums, facts, gpu_sums, ())
            self.assertIn("pick `v1.2.3-pregpu`", body)
            matrix.write_text(row.replace("1.2.3", tag[1:]))
            body = release.render_body(tag, cpu_sums, facts, gpu_sums, ())
            self.assertIn(f"pick `{label}`.", body)
            with matrix.open("a") as output:
                output.write(row.replace("1.2.3", "3.4.5"))
            with self.assertRaisesRegex(release.ReleaseError, "engine-build"):
                release.render_body(tag, cpu_sums, facts, gpu_sums, ())

    def test_dashboard_gpu_build_uses_only_android_litert_rows_and_bench_tokenization(self):
        matrix = self.work / release.DASHBOARD_MATRIX
        matrix.parent.mkdir()
        valid = "android litert-lm org/model short-chat backend=gpu engine-build=v1.2.3-pregpu"
        llama = "android llama.cpp org/model short-chat backend=gpu engine-build=b11469-snapdragon"
        mac = "mac litert-lm org/model short-chat backend=gpu engine-build=v1.2.4"
        for rows in ((valid, llama, mac), (valid + " note=author's # inline comment", llama, mac)):
            with self.subTest(rows=rows), patch.object(release, "BENCH", self.work):
                matrix.write_text("\n".join(rows) + "\n")
                self.assertEqual(release.dashboard_gpu_build(), "v1.2.3-pregpu")

    def test_builder_puts_back_changes_after_term_and_group_interrupt(self):
        for signum in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signal=signum):
                scratch = self.work / signum.name
                builder = scratch / release.BUILDER
                builder.parent.mkdir(parents=True)
                marker = scratch / "put_back"
                ready = scratch / "ready"
                finished = scratch / "bazel_finished"
                fake_bazel = scratch / "bazel.py"
                fake_bazel.write_text(
                    "import signal, sys, time\n"
                    "from pathlib import Path\n"
                    "def interrupt(*_):\n"
                    "    time.sleep(0.4)\n"
                    f"    Path({str(finished)!r}).touch()\n"
                    "    sys.exit(130)\n"
                    "signal.signal(signal.SIGINT, interrupt)\n"
                    f"Path({str(ready)!r}).touch()\n"
                    "time.sleep(60)\n")
                builder.write_text("set -e\n"
                                   'trap \'touch "$MARKER"\' EXIT\n'
                                   '"$PYTHON" -B "$FAKE_BAZEL"\n')
                driver = scratch / "driver.py"
                driver.write_text(
                    "import os, signal, sys\n"
                    "from pathlib import Path\n"
                    f"sys.path.insert(0, {str(release.SCRIPTS)!r})\n"
                    "import release_litert_lm_android as release\n"
                    "signal.signal(signal.SIGTERM, release.interrupted)\n"
                    "try:\n"
                    f"    release.invoke_builder(Path({str(scratch)!r}), os.environ, Path({str(scratch / 'builder.log')!r}), ())\n"
                    "except KeyboardInterrupt:\n"
                    "    sys.exit(130)\n")
                env = dict(os.environ, PYTHON=sys.executable, FAKE_BAZEL=str(fake_bazel), MARKER=str(marker))
                with subprocess.Popen([sys.executable, "-B", driver], env=env, start_new_session=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as child:
                    deadline = time.monotonic() + 120
                    while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(ready.exists(), "fake compiler did not start")
                    if signum == signal.SIGTERM:
                        child.send_signal(signum)
                    else:
                        os.killpg(child.pid, signum)
                    stdout, _ = child.communicate(timeout=120)
                    self.assertEqual(child.returncode, 130, stdout)
                    deadline = time.monotonic() + 120
                    while not finished.exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    self.assertTrue(finished.exists(), stdout)
                    self.assertTrue(marker.is_file(), stdout)

    def test_cleanup_failure_reports_original_build_error(self):
        with redirect_stderr(io.StringIO()) as stderr, \
                patch.object(release, "verify_checkout", side_effect=release.ReleaseError("cleanup failed")):
            with self.assertRaisesRegex(release.ReleaseError, "cleanup failed"):
                with release.patched_checkout(self.work, "8" * 40, (), {}):
                    raise release.ReleaseError("original build error")
        self.assertIn("original build error", stderr.getvalue())

    def test_each_interrupt_signals_the_builder_group(self):
        with patch.object(release.subprocess, "Popen") as popen, \
                patch.object(release.os, "killpg") as killpg, redirect_stdout(io.StringIO()):
            builder = popen.return_value.__enter__.return_value
            builder.pid = 123
            builder.wait.side_effect = [KeyboardInterrupt(), KeyboardInterrupt(), 130]
            with self.assertRaises(KeyboardInterrupt):
                release.invoke_builder(self.work, {}, self.work / "builder.log", ())
        self.assertEqual(killpg.call_args_list, [call(123, signal.SIGINT)] * 2)
        self.assertEqual(builder.wait.call_count, 3)

    def test_release_tests_have_their_own_ci_job(self):
        workflow = (release.BENCH / ".github/workflows/data-pipeline.yml").read_text()
        driver = re.split(r"\n  [a-z][a-z-]*:\n", workflow.split("  android-driver-selftest:\n", 1)[1], maxsplit=1)[0]
        job = workflow.split("  release-day-selftest:\n", 1)[1].split("\n  scripts-compile:", 1)[0]
        compile_job = workflow.split("  scripts-compile:\n", 1)[1]
        self.assertNotIn("scripts/test_release_litert_lm_android.py", driver)
        self.assertIn('python-version: "3.11"', job)
        self.assertIn("python scripts/test_release_litert_lm_android.py", job)
        self.assertNotIn("curl ", job)
        self.assertIn("android/scripts/release_litert_lm_android.py", compile_job)

    def test_ci_workflow_regex_split_passes_maxsplit_by_keyword(self):
        with patch.object(re, "split", wraps=re.split) as split:
            self.test_release_tests_have_their_own_ci_job()
        split.assert_called_once()
        self.assertEqual(split.call_args.kwargs, {"maxsplit": 1})

    def test_operations_links_release_workflow(self):
        operations = (release.BENCH / "docs/OPERATIONS.md").read_text()
        self.assertIn("../android/scripts/release_litert_lm_android.py", operations)
        self.assertIn("../android/scripts/README-release-litert-lm-android.md", operations)

    def test_early_stop_when_both_releases_exist(self):
        work = self.work / "untouched"
        response = subprocess.CompletedProcess([], 0, "HTTP/2.0 200 OK\n\n{}", "")
        with patch.object(release.subprocess, "run", return_value=response) as gh, redirect_stdout(io.StringIO()) as log:
            self.assertEqual(release.main([TAG, "--work-dir", str(work)]), 0)
        commands = [call.args[0] for call in gh.call_args_list]
        self.assertEqual(commands, [release.gh_lookup(label) for label in (TAG, TAG + "-pregpu")])
        self.assertIn("Both Android releases", log.getvalue())
        self.assertFalse(work.exists())

    def test_gh_lookup_distinguishes_absence_from_error(self):
        for status, result in (("404", False), ("403", None)):
            response = subprocess.CompletedProcess([], 1, f"HTTP/2.0 {status}\n\n{{}}", f"HTTP {status}")
            with patch.object(release.subprocess, "run", return_value=response), redirect_stdout(io.StringIO()):
                if result is None:
                    with self.assertRaisesRegex(release.ReleaseError, "could not check"):
                        release.release_exists(TAG)
                else:
                    self.assertFalse(release.release_exists(TAG))

    def test_dry_run_invokes_no_commands(self):
        work = self.work / "untouched"
        output = io.StringIO()
        with patch.object(release.subprocess, "run") as runner, redirect_stdout(output):
            self.assertEqual(release.main([TAG, "--work-dir", str(work), "--dry-run"]), 0)
        runner.assert_not_called()
        self.assertFalse(work.exists())
        self.assertIn("--output_base=", output.getvalue())
        self.assertIn("--output_user_root=", output.getvalue())
        self.assertIn("git -C", output.getvalue())
        self.assertIn("apply --reverse", output.getvalue())


if __name__ == "__main__":
    unittest.main()

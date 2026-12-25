#!/usr/bin/env python3
"""The third-party notice files. Run with python3 scripts/test_third_party_licenses.py."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

BENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BENCH / "android/scripts"))
import third_party_licenses as notices

APACHE = "Apache License\nVersion 2.0, January 2004\n"
TABLE = {"folders": {"darts_clone": "^sentencepiece$"},
         "names": {"Eigen": {"mark": "Eigen::|N5Eigen", "component": "(?i)^eigen"}}}


def part(name, repository="", text=APACHE, version="1", licence="Apache-2.0"):
    return {"name": name, "repository": repository, "version": version, "licence": licence,
            "source": f"https://example.org/{name}", "files": [("LICENSE", text)]}


class Scratch(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.work = Path(scratch.name)

    def put(self, path, data):
        file = self.work / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data if isinstance(data, bytes) else data.encode())
        return file


class CheckTest(Scratch):
    def problems(self, text, *contents):
        binaries = [self.put(f"bin{index}", data) for index, data in enumerate(contents)]
        return notices.check(text, binaries, TABLE)

    def test_a_named_library_passes_and_a_missing_one_is_red(self):
        text = notices.render("v1", [part("com_google_absl", "com_google_absl"), part("eigen_archive", "eigen_archive"),
                                     part("serde (Rust crate)", "crate_index__serde-1.0.228")])
        binary = (b"\x00external/com_google_absl/absl/base/x.cc\x00_ZN5Eigen6Tensor\x00"
                  b"external/crate_index__serde-1.0.228/src/lib.rs\x00")
        self.assertEqual(self.problems(text, binary), [])
        for extra, mark in ((b"external/XNNPACK/src/a.c", "external/XNNPACK"),
                            (b"/cargo/registry/src/index.crates.io-1949cf/rayon-1.11.0/src/x.rs", "crate rayon"),
                            (b"third_party/newthing/a.h", "third_party/newthing")):
            with self.subTest(mark=mark):
                found = self.problems(text, binary, extra)
                self.assertEqual(len(found), 1, found)
                self.assertIn(f"bin1: '{mark}'", found[0])

    def test_a_name_without_a_path_is_red_without_its_component(self):
        text = notices.render("v1", [part("com_google_absl", "com_google_absl")])
        found = self.problems(text, b"_ZN5Eigen6Tensor")
        self.assertEqual(len(found), 1, found)
        self.assertIn("'Eigen'", found[0])

    def test_a_version_is_not_taken_for_another_repository(self):
        text = notices.render("v1", [part("regex-automata (Rust crate)", "crate_index__regex-automata-0.4.14")])
        found = self.problems(text, b"external/crate_index__regex-1.12.3/src/lib.rs")
        self.assertEqual(len(found), 1, found)

    def test_an_entry_without_a_text_is_red(self):
        text = notices.render("v1", [part("first"), part("second", text="MIT text\n")])
        self.assertEqual(notices.check(text, [], TABLE), [])
        head, mark, tail = text.partition(f"{notices.COMPONENT}second =====")
        without = head + mark + tail.split(notices.BEGIN)[0]
        self.assertEqual(notices.check(without, [], TABLE), ["second: no licence text"])
        blank = text.replace("MIT text\n", "\n")
        self.assertEqual(notices.check(blank, [], TABLE), ["second: no licence text"])

    def test_a_shared_text_stands_once_and_has_to_exist(self):
        text = notices.render("v1", [part("first"), part("second")])
        self.assertEqual(text.count(APACHE.strip()), 1)
        self.assertIn(f"{notices.SAME}LICENSE = first / LICENSE -----", text)
        self.assertEqual(notices.check(text, [], TABLE), [])
        broken = text.replace("= first / LICENSE", "= gone / LICENSE")
        self.assertEqual(notices.check(broken, [], TABLE),
                         ["second: LICENSE points to 'gone / LICENSE', which has no text",
                          "second: no licence text"])
        self.assertEqual(notices.check("", [], TABLE), ["the file has no component"])

    def test_render_refuses_an_empty_text(self):
        with self.assertRaisesRegex(notices.LicenseError, "is empty"):
            notices.render("v1", [part("first", text=" \n")])

    def test_the_command_ends_red_on_a_missing_library(self):
        file = self.put("THIRD_PARTY_LICENSES.txt", notices.render("v1", [part("com_google_absl", "com_google_absl")]))
        good = self.put("good", b"external/com_google_absl/a.cc")
        bad = self.put("bad", b"external/ruy/ruy/a.cc")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(notices.main(["check", str(file), str(good)]), 0)
            self.assertEqual(notices.main(["check", str(file), str(good), str(bad)]), 1)
        self.assertIn("RED: bad: 'external/ruy'", out.getvalue())


class CollectTest(Scratch):
    """A small build graph in the form of `bazel aquery --output=jsonproto`."""

    def graph(self):
        labels = {}
        fragments, artifacts, depsets, actions = [], [], [], []

        def fragment(path):
            parent = 0
            for index, label in enumerate(path.split("/")):
                key = "/".join(path.split("/")[:index + 1])
                if key not in labels:
                    labels[key] = len(fragments) + 1
                    fragments.append({"id": labels[key], "label": label, "parentId": parent})
                parent = labels[key]
            return parent

        def artifact(path):
            artifacts.append({"id": len(artifacts) + 1, "pathFragmentId": fragment(path)})
            return len(artifacts)

        def depset(ids):
            depsets.append({"id": len(depsets) + 1, "directArtifactIds": ids})
            return len(depsets)

        def action(mnemonic, inputs, outputs):
            actions.append({"mnemonic": mnemonic, "inputDepSetIds": [depset(inputs)], "outputIds": outputs})

        base = "bazel-out/arm64-v8a-opt/bin"
        source = artifact("external/linked/src/a.cc")
        obj, dotd = artifact(f"{base}/external/linked/_objs/a/a.o"), artifact(f"{base}/external/linked/_objs/a/a.d")
        archive = artifact(f"{base}/external/linked/liba.a")
        rlib = artifact(f"{base}/external/crate_index__crate-1.2.3/libcrate.rlib")
        unused = artifact(f"{base}/external/notlinked/libb.a")
        binary = artifact(f"{base}/runtime/engine/tool")
        hidden = artifact("bazel-out/k8-opt-exec-ST/bin/runtime/engine/tool")
        action("CppCompile", [source], [obj, dotd])
        action("CppArchive", [obj], [archive])
        action("CppLink", [archive, rlib], [binary])
        action("CppLink", [unused], [hidden])
        return {"pathFragments": fragments, "artifacts": artifacts, "depSetOfFiles": depsets, "actions": actions}

    def test_linked_objects_bring_their_headers(self):
        dotd = ("bazel-out/x/a.o: external/linked/src/a.cc \\\n external/headeronly/include/h.hpp "
                "runtime/mine\\ file.h \\\n /ndk/sysroot/usr/include/stdio.h\n")
        used = notices.used_files(self.graph(), ["tool"], lambda path: dotd)
        repositories = {notices.split_repository(path)[0] for path in used if not path.startswith("/")}
        self.assertEqual(repositories, {"linked", "headeronly", "crate_index__crate-1.2.3", ""})
        self.assertIn("runtime/mine file.h", used)

    def test_without_a_depfile_every_declared_input_counts(self):
        used = notices.used_files(self.graph(), ["tool"], lambda path: None)
        self.assertIn("external/linked/src/a.cc", used)

    def test_components_and_their_licence_files(self):
        external, workspace = self.work / "external", self.work / "checkout"
        self.put("external/linked/LICENSE", APACHE)
        self.put("external/linked/third_party/inner/COPYING", "Mozilla Public License Version 2.0\n")
        self.put("external/linked/third_party/other/LICENSE", "not used\n")
        self.put("external/linked/license.h", "int x;\n")
        self.put("external/crate_index__crate-1.2.3/Cargo.toml", '[package]\nlicense = "MIT OR Apache-2.0"\n')
        self.put("external/crate_index__crate-1.2.3/vendor/lib/COPYING", "vendored C library\n")
        self.put("external/crate_index__crate-1.2.3/LICENSE-MIT", "Permission is hereby granted, free of charge\n")
        self.put("external/bare/include/h.h", "")
        self.put("checkout/LICENSE", APACHE)
        used = {"external/linked/third_party/inner/x.h": {"tool"},
                "bazel-out/c/bin/external/crate_index__crate-1.2.3/libcrate.rlib": {"tool"},
                "runtime/engine/main.cc": {"tool"}, "/ndk/usr/include/stdio.h": {"tool"}}
        facts = {"linked": {"url": "https://github.com/o/linked/archive/refs/tags/v2.tar.gz"}}
        main = {"name": "LiteRT-LM", "version": "v1", "source": "https://example.org"}
        parts = notices.collect(used, external, workspace, facts, {}, main)
        by_name = {item["name"]: item for item in parts}
        self.assertEqual(set(by_name), {"linked", "crate (Rust crate)", "LiteRT-LM"})
        self.assertEqual([name for name, _ in by_name["linked"]["files"]],
                         ["LICENSE", "third_party/inner/COPYING"])
        self.assertEqual(by_name["linked"]["version"], "v2")
        self.assertEqual(by_name["linked"]["mpl_source"], facts["linked"]["url"])
        self.assertEqual([name for name, _ in by_name["crate (Rust crate)"]["files"]],
                         ["LICENSE-MIT", "vendor/lib/COPYING"])
        self.assertEqual(by_name["crate (Rust crate)"]["licence"], "MIT OR Apache-2.0")
        skip = {"not_linked": {"linked": {"third_party/inner/COPYING": "covers its tests only"}}}
        kept = notices.collect(used, external, workspace, facts, skip, main)
        self.assertEqual([name for name, _ in next(p for p in kept if p["name"] == "linked")["files"]], ["LICENSE"])
        used["external/bare/include/h.h"] = {"tool"}
        with self.assertRaisesRegex(notices.LicenseError, "no licence file for: bare"):
            notices.collect(used, external, workspace, facts, {}, main)

    def test_a_version_the_rule_does_not_give_is_written_as_not_read(self):
        with redirect_stderr(io.StringIO()) as err:
            facts = notices.trusted_facts({"a": {"sha256": "0" * 64, "url": "u"}, "b": {"commit": "c"}}, ["a", "b"],
                                          self.work, {})
        self.assertEqual(facts, {"a": {"version": "not read from its rule", "url": "u"}, "b": {"commit": "c"}})
        self.assertIn("version of a", err.getvalue())

    def test_a_notice_that_stands_only_in_a_source_file_is_found(self):
        grant = "// Copyright (c) 2002 Someone Else\n// Permission is hereby granted, free of charge, to any person\n"
        for name, text in {
                "external/bsd/a.c": "// Copyright 2024 Intel Corporation\n// see the LICENSE file\nint a;\n",
                "external/bsd/b.c": "/* Copyright 2019 The Named Authors */\nint b;\n",
                "external/apache/c.h": "// Copyright 2020 Nobody Named\nint c;\n",
                "external/apache/d.h": grant + "int d;\n",
                "runtime/e.cc": "// A bit-exact port of Pillow's Resample.c.\nint e;\n"}.items():
            self.put(name, text)
        used = {name: {"tool"} for name in ("external/bsd/a.c", "external/bsd/b.c", "external/apache/c.h",
                                            "external/apache/d.h", "runtime/e.cc")}
        components = [{"repository": "bsd", "licence": "BSD-3-Clause",
                       "files": [("LICENSE", "Copyright (c) 2019, The Named Authors\n")]},
                      {"repository": "apache", "licence": "Apache-2.0", "files": [("LICENSE", "Apache License\n")]}]
        notices.source_notices(used, components, self.work, self.work / "external", self.work, [])
        found = [dict(c["files"]).get(notices.NOTICES_IN_SOURCES, "") for c in components]
        self.assertEqual(found[0], "Copyright 2024 Intel Corporation\n    in a.c")
        self.assertIn("From d.h:\n\nCopyright (c) 2002 Someone Else\nPermission is hereby", found[1])
        self.assertNotIn("Nobody", found[1])
        mentions = notices.ported_files(used, self.work, self.work / "external", self.work)
        self.assertEqual(list(mentions), ["runtime/e.cc"])
        self.assertEqual(notices.unsettled(mentions, self.work), mentions)
        self.put("provenance.json", json.dumps({"runtime/e*": "entry Pillow"}))
        self.assertEqual(notices.unsettled(mentions, self.work), {})

    def test_entries_of_their_own_builds_only(self):
        build = {"tag": "v0.21.0", "rust": "1.86.0", "used": ["runtime/components/preprocessor/pil_resize.cc",
                                                            "bazel-out/x/bin/external/crate_index__llguidance-1.9.1/libllguidance.rlib"],
                 "libraries": {"libwebgpu_dawn.so": "6cc2c8e053ac740538033a3e0ce58fa788c5b929ca947a9a6e4fd5020336cdd9"}}
        root = notices.LICENSE_ROOT
        mine = [c["name"] for c in notices.read_extra(root, build)]
        self.assertEqual(mine, [c["name"] for c in notices.read_extra(root)])
        with redirect_stderr(io.StringIO()):
            other = notices.read_extra(root, {**build, "tag": "v0.20.2", "used": [], "rust": "1.87.0",
                                              "libraries": {"libwebgpu_dawn.so": "0" * 64}})
        self.assertNotIn("Pillow (image resizing)", [c["name"] for c in other])
        self.assertNotIn("Files by Intel in XNNPACK", [c["name"] for c in other])
        self.assertEqual(next(c["version"] for c in other if c["name"] == "SPIRV-Tools"), "not known")

    def test_only_a_new_holder_is_new_matter_not_a_year(self):
        def render(*lines):
            return notices.render("v1", [part("first", text="".join(line + "\n" for line in lines) + "MIT\n")])
        old = render("Copyright (c) 2018-2025 Someone")
        self.assertEqual(notices.news(old, render("Copyright (c) 2018-2026 Someone", "SPDX-FileCopyrightText: 2019 Someone")), [])
        self.assertEqual(notices.news(old, render("Copyright (c) 2018-2025 Someone", "Copyright 2027 Another")),
                         ["new copyright lines in: first"])

    def test_plain_words_are_not_a_port(self):
        for words in ("derived from the model's metadata", "copied from handlers[i-1]", "taken from the config"):
            self.assertIsNone(notices.PORTED.search(words), words)
        for words in ("A bit-exact port of Pillow's Resample.c", "code copied from ML Drift", "derived from https://x.org/y"):
            self.assertIsNotNone(notices.PORTED.search(words), words)

    def test_a_crate_of_the_standard_library_by_its_path(self):
        text = notices.render("v1", [part("Crates inside the Rust standard library", version="gimli 0.31.1")])
        self.put("THIRD_PARTY_LICENSES.txt", text)
        binary = self.work / "tool"
        binary.write_bytes(b"/rust/deps/gimli-0.31.1/src/x.rs\0/rust/deps/rustc-demangle-0.1.24/src/y.rs\0")
        found = notices.check(text, [binary], {"folders": {}, "names": {}})
        self.assertEqual(found, ["tool: '/rust/deps/rustc-demangle-0.1.24' stands in it and no component names "
                                 "rustc-demangle 0.1.24"])

    def test_the_previous_tag(self):
        for tag in ("v0.9.0", "v0.10.0", "v0.21.0"):
            self.put(f"{tag}/{notices.NAME}", "x")
        self.assertEqual(notices.previous_file("v0.20.0", self.work).parent.name, "v0.10.0")
        self.assertIsNone(notices.previous_file("v0.9.0", self.work))

    def test_rule_facts(self):
        text = ('# /x/WORKSPACE:1:1\nhttp_archive(\n  name = "eigen",\n'
                '  urls = ["https://mirror/e.tgz", "https://github.com/e/e/archive/abc.tar.gz"],\n'
                '  sha256 = "f00",\n)\n# Rule\ngit_repository(\n  name = "g",\n  commit = "123",\n'
                '  remote = "https://github.com/g/g.git",\n)\n')
        facts = notices.rule_facts(text)
        self.assertEqual(notices.version_and_source("eigen", facts["eigen"]),
                         ("abc", "https://github.com/e/e/archive/abc.tar.gz"))
        self.assertEqual(notices.version_and_source("g", facts["g"]), ("123", "https://github.com/g/g.git"))


class CommittedFilesTest(unittest.TestCase):
    """The committed files against the names read from the published archives (testdata)."""

    def test_every_tag_file_has_a_text_for_each_entry_and_names_what_its_binaries_name(self):
        folders = sorted(path.parent for path in notices.LICENSE_ROOT.glob(f"*/{notices.NAME}"))
        self.assertTrue(folders)
        for folder in folders:
            tag = folder.name
            with self.subTest(tag=tag):
                marks = BENCH / f"android/scripts/testdata/third_party_licenses/{tag}.marks"
                self.assertEqual(notices.check((folder / notices.NAME).read_text(encoding="utf-8"),
                                               [marks], notices.read_table()), [])


if __name__ == "__main__":
    unittest.main()

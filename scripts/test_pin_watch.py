from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import pin_watch


PLATFORMS = {
    "android-arm64": ("standard", "pregpu"),
    "macos-arm64": ("standard",),
    "ios-arm64": ("standard",),
}
PIN = "v0.21.0"
NEXT = "v0.22.0"
SHA = "ab" * 32


def archive(index, platform, version, variant, *, library=None, name=None, prerelease=False):
    tag = f"{platform}-{version}-{variant}"
    name = name or f"{tag}.tar.gz"
    index["latest"].setdefault(platform, {}).setdefault(version, {})[variant] = {
        "tag": tag, "archives": [name],
    }
    index["releases"].append(dict(
        tag=tag, platform=platform, prerelease=prerelease, engines={"litert-lm": {"version": version}},
        archives=[dict(name=name, sha256=SHA, litert_lm_library_version=library)],
    ))
    return name


def index_for(version, omit=()):
    index = dict(schema=1, latest={}, releases=[])
    for platform, variants in PLATFORMS.items():
        for variant in variants:
            if (platform, variant) not in omit:
                archive(index, platform, version, variant)
    return index


class PinWatchTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.save(pin_watch.LOCK, {"arms": {"litert-lm": {
            block: dict(tag=PIN, since="2026-12-19") for block in ("android", "mac", "ios")
        }}})
        self.save(pin_watch.ANDROID_PINS, {"android_pins": {"litert-lm": PIN}, "litert-lm": {}})
        self.save(pin_watch.SCHEDULE, dict(anchors="anchors.cells", cells="weekly.cells", devices={}))
        (self.root / "anchors.cells").write_text("")
        (self.root / "weekly.cells").write_text(
            f"android litert-lm model short-chat engine-build={PIN}-pregpu\n"
            f"android litert-lm model short-chat backend=cpu engine-build={PIN} ynnpack=0\n")
        bootstrap = self.root / pin_watch.BOOTSTRAP
        bootstrap.parent.mkdir(parents=True)
        self.write_bootstrap(PIN)

    def save(self, path, data):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def check(self, index):
        return pin_watch.report(index, self.root)

    def write_bootstrap(self, tag):
        (self.root / pin_watch.BOOTSTRAP).write_text(f'LITERTLM_TAG="${{LITERTLM_TAG:-{tag}}}"\n')

    def test_no_version_newer_than_the_pins(self):
        result = self.check(index_for(PIN))
        self.assertIsNone(result["new_version"])
        self.assertEqual(result["blocked_platforms"], ["android", "macos-arm64", "ios"])
        self.assertEqual(result["edits"], [])
        self.assertEqual({r["newest"] for r in result["platforms"].values()}, {PIN})

    def test_new_version_on_two_platforms(self):
        for missing, expected in ((('ios-arm64', 'standard'), 'ios'),
                                  (('android-arm64', 'pregpu'), 'android')):
            with self.subTest(missing=missing):
                result = self.check(index_for(NEXT, omit={missing}))
                self.assertIsNone(result["new_version"])
                self.assertEqual(result["blocked_platforms"], [expected])
                self.assertEqual(result["blocked_version"], NEXT)
                self.assertIsNone(result["platforms"][expected]["newest"])

    def test_all_platforms_pick_highest_common_version_and_report_edits(self):
        index = index_for("v0.100.0")
        for platform, variants in PLATFORMS.items():
            for variant in variants:
                archive(index, platform, "v0.99.0", variant)
        archive(index, "macos-arm64", "v0.101.0", "standard")
        result = self.check(index)
        self.assertEqual(result["verdict"], "new version v0.100.0 on every platform")
        self.assertEqual(result["platforms"]["macos-arm64"]["newest"], "v0.101.0")
        edits = {(e["file"], e["key"]): e for e in result["edits"]}
        for block in ("android", "mac", "ios"):
            row = edits[pin_watch.LOCK, f"arms.litert-lm.{block}.tag"]
            self.assertEqual((row["old_value"], row["new_value"]), (PIN, "v0.100.0"))
            self.assertEqual(row["archives"][0]["sha256"], SHA)
            self.assertIn("v0.100.0", row["archives"][0]["name"])
        android = edits[pin_watch.ANDROID_PINS, "android_pins.litert-lm"]
        self.assertEqual((android["old_value"], android["new_value"]), (PIN, "v0.100.0"))
        self.assertEqual(len(edits[pin_watch.BOOTSTRAP, "LITERTLM_TAG"]["archives"]), 2)
        gpu = edits["weekly.cells", "engine-build at lines 1"]
        self.assertEqual((gpu["old_value"], gpu["new_value"]), (f"{PIN}-pregpu", "v0.100.0-pregpu"))
        self.assertEqual(gpu["archives"][0]["name"], "android-arm64-v0.100.0-pregpu.tar.gz")
        own = edits["weekly.cells", "engine-build at lines 2"]
        self.assertEqual((own["old_value"], own["new_value"]), (PIN, "v0.100.0"))
        self.assertEqual(own["archives"][0]["name"], "android-arm64-v0.100.0-standard.tar.gz")

    def test_prerelease_is_ineligible_even_with_a_stable_library_version(self):
        index = index_for(PIN)
        for platform, variants in PLATFORMS.items():
            for variant in variants:
                archive(index, platform, NEXT, variant, prerelease=True)
                archive(index, platform, "v0.23.0-rc1", variant)
        result = self.check(index)
        self.assertIsNone(result["new_version"])
        self.assertEqual({r["newest"] for r in result["platforms"].values()}, {PIN})

    def test_named_v0202_archive_with_v0201_library_is_ineligible_for_v0202(self):
        index = index_for("v0.20.2", omit={("macos-arm64", "standard")})
        name = archive(index, "macos-arm64", "v0.20.2", "standard", library="v0.20.1",
                       name="20261214-yardstick-3786ea28ec52-llama_b12110-v0.20.2-a475237d972c.tar.gz")
        release = index["releases"][-1]
        index["latest"]["macos-arm64"]["v0.20.1"] = {"standard": dict(tag=release["tag"], archives=[name])}
        lock = json.loads((self.root / pin_watch.LOCK).read_text())
        for block in lock["arms"]["litert-lm"].values():
            block["tag"] = "v0.20.1"
        self.save(pin_watch.LOCK, lock)
        self.save(pin_watch.ANDROID_PINS, {"android_pins": {"litert-lm": "v0.20.1"}})
        self.write_bootstrap("v0.20.1")
        result = self.check(index)
        self.assertIsNone(result["new_version"])
        self.assertEqual(result["blocked_platforms"], ["macos-arm64"])
        self.assertEqual(result["platforms"]["macos-arm64"]["newest"], "v0.20.1")

        for block in lock["arms"]["litert-lm"].values():
            block["tag"] = "v0.19.0"
        self.save(pin_watch.LOCK, lock)
        self.save(pin_watch.ANDROID_PINS, {"android_pins": {"litert-lm": "v0.19.0"}})
        self.write_bootstrap("v0.19.0")
        for platform in ("android-arm64", "ios-arm64"):
            for variant in PLATFORMS[platform]:
                archive(index, platform, "v0.20.1", variant)
        result = self.check(index)
        self.assertEqual(result["new_version"], "v0.20.1")
        mac = next(edit for edit in result["edits"] if edit["key"] == "arms.litert-lm.mac.tag")
        self.assertEqual(mac["archives"][0]["name"], name)

    def test_disagreeing_lock_tags_are_refused_without_newer_bundles(self):
        lock = json.loads((self.root / pin_watch.LOCK).read_text())
        lock["arms"]["litert-lm"]["ios"]["tag"] = NEXT
        self.save(pin_watch.LOCK, lock)
        with self.assertRaisesRegex(ValueError, rf"old pin mismatch: .*ios={NEXT}"):
            self.check(index_for(PIN))

    def test_drifted_bootstrap_exits_without_a_proposal(self):
        old, target, drifted = "v900.0.0", "v900.0.1", "v900.0.2"
        self.save(pin_watch.LOCK, {"arms": {"litert-lm": {
            block: dict(tag=old, since="2099-01-01") for block in ("mac", "ios", "android")
        }}})
        self.save(pin_watch.ANDROID_PINS, {"android_pins": {"litert-lm": old}})
        self.write_bootstrap(drifted)
        index_path = self.save("index.json", index_for(target))

        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(pin_watch, "ROOT", self.root), redirect_stdout(stdout), redirect_stderr(stderr):
            status = pin_watch.main(["--index", str(index_path), "--json"])

        self.assertEqual(status, 2, stdout.getvalue() + stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")
        error = stderr.getvalue()
        self.assertIn("old pin mismatch", error)
        for block in ("mac", "ios", "android"):
            self.assertIn(f"{pin_watch.LOCK} {block}={old}", error)
        self.assertIn(f"{pin_watch.ANDROID_PINS}={old}", error)
        self.assertIn(f"{pin_watch.BOOTSTRAP}={drifted}", error)

    def test_bench_entrypoint_and_exit_codes(self):
        bench = pin_watch.ROOT / "bench"
        lock = json.loads((pin_watch.ROOT / pin_watch.LOCK).read_text())
        highest = max(pin_watch.version_key(lock["arms"]["litert-lm"][block]["tag"])
                      for block in ("android", "mac", "ios"))
        target = "v{}.{}.{}".format(highest[0] + 1, highest[1], highest[2])
        for index, code in ((index_for(target), 10), (index_for("v0.0.0"), 0), ({}, 2)):
            with self.subTest(code=code):
                path = self.save("index.json", index)
                command = [sys.executable, bench, "pin-watch", "--index", path, "--json"]
                result = subprocess.run(command, text=True, capture_output=True)
                self.assertEqual(result.returncode, code, result.stdout + result.stderr)
                if code == 2:
                    self.assertFalse(result.stdout)
                    self.assertIn("schema", result.stderr)
                else:
                    self.assertEqual(json.loads(result.stdout)["new_version"], target if code == 10 else None)


if __name__ == "__main__":
    unittest.main()

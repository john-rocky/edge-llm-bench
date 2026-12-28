#!/usr/bin/env python3
"""Fixture tests for the weekly LiteRT-LM pin move."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import linux_engines
import litert_weekly_pin
import pin_bump
import pins_add
import session_check


ROOT = Path(__file__).resolve().parents[1]
OLD = "v900.0.0"
TARGET = "v900.0.1"
DATE = "2099-01-06"
ROWS = Path("matrices/dashboard-text-v1-android-a.cells")
ANCHORS = Path("matrices/anchors.cells")
REGRESSION = Path("matrices/release-regression-litert.cells")
WINDOWS, LINUX = Path("matrices/fixture-windows.cells"), Path("matrices/fixture-linux.cells")
NDK = "90000001"


def android_program(text, ndk_build):
    """A 64-bit ELF file with two notes in its note segment, as the linker of the Android NDK lays them down: a build id and
    the one that names the NDK. ndk_build None: that one ends after the API level, as an old NDK wrote it."""
    def note(name, kind, body):
        return struct.pack("<III", len(name), len(body), kind) + name.ljust(len(name) + 3 & ~3, b"\0") + body
    ident = struct.pack("<I", 30) + (b"" if ndk_build is None else b"r90".ljust(64, b"\0") + ndk_build.encode().ljust(64, b"\0"))
    notes = note(b"GNU\0", 3, b"build id of 20 bytes") + note(b"Android\0", 1, ident)
    segments = [(1, 0, 64), (4, 64 + 2 * 56, len(notes))]     # a loaded one, the notes
    header = b"\x7fELF\x02\x01\x01".ljust(16, b"\0") + struct.pack("<HHIQQQIHHHHHH", 3, 183, 1, 0, 64, 0, 0, 64, 56, 2, 0, 0, 0)
    return header + b"".join(struct.pack("<IIQQQQQQ", kind, 4, at, at, at, size, size, 4) for kind, at, size in segments) + notes + text


def machine_row(platform, runtime="litert-lm", options=" backend=cpu"):
    """A line of the weekly list of the Windows PC or of the Linux machine, as scripts/validate_cells.py takes it."""
    return (f"{platform} {runtime} org/m short-chat{options} file=fixture context-tokens=2048"
            + (f" revision={'0' * 40}" if platform == "linux" else ""))


def archive_bytes(name, payloads):
    output = io.BytesIO()
    payloads = {**payloads, "SHA256SUMS": "".join(
        f"{sha256(data).hexdigest()}  {filename}\n" for filename, data in payloads.items()
    ).encode()}
    with tarfile.open(fileobj=output, mode="w:gz") as tar:
        top = name.removesuffix(".tar.gz")
        for filename, data in payloads.items():
            info = tarfile.TarInfo(f"{top}/{filename}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return output.getvalue()


class PinBumpTest(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        for relative in (pin_bump.LOCK, pin_bump.PINS, pin_bump.BOOTSTRAP, pin_bump.WINDOWS_PINS, pin_bump.LINUX_FILES,
                         ROWS, ANCHORS, REGRESSION, "scripts/validate_cells.py", "scripts/bench_common.py",
                         "models/tracked-models.json", "scripts/testdata/phone-week.json"):     # what validate_cells reads of the phones' limits
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, target)
        self.schedule = {
            "cells": str(ROWS),
            "anchors": str(ANCHORS),
            "devices": {key: {"platform": "android"} for key in ("s26", "pixel8a", "pixel11pro")}
            | {"pc": {"platform": "windows", "parts": [{"tag": "chat", "cells": str(WINDOWS)}]},
               "linux": {"platform": "linux", "split": [{"tag": "cpu", "cells": str(LINUX)}]}},
        }
        (self.root / pin_bump.SCHEDULE).parent.mkdir(parents=True)
        self.write_schedule()

        lock_path = self.root / pin_bump.LOCK
        lock = json.loads(lock_path.read_text())
        litert = lock["arms"]["litert-lm"]
        original_tag = litert["mac"]["tag"]
        for block in pin_bump.LOCK_BLOCKS:
            litert[block].update(tag=OLD, since="2099-01-01")
        litert["android"].update(tag_built=OLD, observed=OLD)
        lock_path.write_text(json.dumps(lock, indent=2) + "\n")
        pins_path = self.root / pin_bump.PINS
        pins = json.loads(pins_path.read_text())
        pins["android_pins"]["litert-lm"] = OLD
        pins_path.write_text(json.dumps(pins, indent=2) + "\n")
        bootstrap = self.root / pin_bump.BOOTSTRAP
        bootstrap.write_text(bootstrap.read_text().replace(f"LITERTLM_TAG:-{original_tag}", f"LITERTLM_TAG:-{OLD}"))
        patch_dir = self.root / "ios/BenchmarkApp/patches"
        patch_dir.mkdir()
        (patch_dir / f"litert-lm-swift-benchmarkinfo-turns-{OLD}.patch").touch()

        for relative in (ROWS, ANCHORS, REGRESSION):
            path = self.root / relative
            path.write_text(re.sub(r"engine-build=v[0-9]+\.[0-9]+\.[0-9]+-pregpu(?=\s|$)",
                                   f"engine-build={OLD}-pregpu", path.read_text()))
        source = self.root / ROWS
        self.comment = f"# historical reference engine-build={OLD}-pregpu\n"
        self.other = f"android litert-lm org/other short-chat backend=gpu engine-build={OLD}-pregpu-special\n"
        active = f"android litert-lm org/gpu short-chat backend=gpu engine-build={OLD}-pregpu file=fixture.litertlm\n"
        own_build = f"android litert-lm org/cpu short-chat backend=cpu engine-build={OLD} ynnpack=0 file=fixture.litertlm\n"
        with source.open("a", encoding="utf-8") as stream:
            stream.write(self.comment + self.other + active + own_build)

        # the machines without a phone: a list each, with the new release beside the pinned one, and its program on record
        for path, platform in ((WINDOWS, "windows"), (LINUX, "linux")):
            row = machine_row(platform)
            (self.root / path).write_text(f"{row}\n{pin_bump.BESIDE_NOTE} (2099): beside={TARGET} rows\n{row} beside={TARGET}\n")
        self.edit(pin_bump.WINDOWS_PINS, lambda pins: (
            pins["windows_pins"].update({"litert-lm": OLD}),
            pins["litert-lm"].update({tag: {"tag": tag, "litert_lm_advanced_main_windows_sha256": digit * 64, "openvino_dir": "openvino"}
                                      for tag, digit in ((OLD, "a"), (TARGET, "b"))})))
        self.runs(f"windows,litert-lm-cpu,{TARGET},9.9", f"linux,litert-lm-cpu,{TARGET},9.9")
        self.edit(pin_bump.LINUX_FILES, lambda files: files["litert-lm"].update({
            tag: {"artifact": f"fixture-{tag}.whl", "bytes": 1, "artifact_sha256": digit * 64, "url": f"https://example.com/fixture-{tag}.whl"}
            for tag, digit in ((OLD, "c"), (TARGET, "d"))}))

        self.downloads, self.payloads = {}, {}
        self.index = {"schema": 1, "latest": {}, "releases": []}
        for platform, variants in pin_bump.WEEKLY.items():
            platform_key = pin_bump.PLATFORMS[platform]
            choices = self.index["latest"].setdefault(platform_key, {TARGET: {}})[TARGET]
            for variant in variants:
                label = f"{TARGET}-pregpu" if variant == "pregpu" else TARGET
                tag = f"android-litert-lm-{label}" if platform == "android" else f"{platform}-fixture"
                name = f"litert-lm-{label}-{platform_key}.tar.gz"
                payloads = {tool: f"{label} {tool}".encode() for tool in pin_bump.TOOLS}
                if variant == "pregpu":     # its other tool carries no number: a file that is no program
                    payloads["litert_lm_main"] = android_program(payloads["litert_lm_main"], NDK)
                payloads["libwebgpu_dawn.so"] = b"shared library fixture"
                if variant == "pregpu":
                    payloads["libLiteRtClGlAccelerator.so"] = b"prebuilt accelerator fixture"
                body = archive_bytes(name, payloads)
                if platform == "android":
                    self.downloads[f"{pin_bump.RELEASE_DOWNLOAD}/{tag}/{name}"] = body
                    self.payloads[label] = payloads
                self.index["releases"].append({
                    "tag": tag, "platform": platform_key, "prerelease": False,
                    "engines": {"litert-lm": {"version": TARGET}},
                    "archives": [{"name": name, "sha256": sha256(body).hexdigest(), "bytes": len(body),
                                  "litert_lm_library_version": TARGET}],
                })
                choices[variant] = {"tag": tag, "archives": [name]}
        self.index_path = self.root / "release-fixture.json"

    def edit(self, path, change):
        data = json.loads((self.root / path).read_text())
        change(data)
        (self.root / path).write_text(json.dumps(data, indent=2) + "\n")

    def runs(self, *rows):
        """The runs that are in the results, as platform,runtime,engine_version,decode_tps."""
        path = self.root / litert_weekly_pin.SUMMARY
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(["platform,runtime,engine_version,decode_tps", *rows, ""]))

    def missing(self, given=None, runtime="litert-lm", release=TARGET, **options):
        return litert_weekly_pin.missing_programs(lambda path: (self.root / path).read_text(), runtime, release, given, **options)

    def snapshot(self):
        return {path.relative_to(self.root): (path.read_bytes(), path.stat().st_mode, path.stat().st_mtime_ns)
                for path in self.root.rglob("*") if path.is_file()}

    def run_bump(self, *options, allow_downloads=False):
        expected_before = self.snapshot()
        stdout, stderr = io.StringIO(), io.StringIO()
        with (patch("pin_bump.Path.cwd", return_value=self.root),
              patch("pin_bump.urlopen", side_effect=lambda url, **_: io.BytesIO(self.downloads[url])) as get,
              redirect_stdout(stdout), redirect_stderr(stderr)):
            status = pin_bump.main([TARGET, "--date", DATE, "--index", str(self.index_path), *options])
        if not allow_downloads:
            get.assert_not_called()
            self.assertEqual(self.snapshot(), expected_before)
            self.assertFalse((self.root / pin_bump.BIN).exists() and
                             pin_bump.REPORT not in expected_before)
        return status, stdout.getvalue(), stderr.getvalue()

    def write_index(self):
        self.index_path.write_text(json.dumps(self.index), encoding="utf-8")

    def write_schedule(self):
        (self.root / pin_bump.SCHEDULE).write_text(json.dumps(self.schedule), encoding="utf-8")

    def test_missing_platform_and_variant(self):
        self.index["latest"]["ios-arm64"] = {}
        del self.index["latest"]["android-arm64"][TARGET]["pregpu"]
        self.write_index()
        status, _, error = self.run_bump()
        self.assertEqual(status, 2)
        self.assertIn("ios-arm64 standard", error)
        self.assertIn("android-arm64 pregpu", error)

    def test_archive_holds_another_library_version(self):
        self.index["releases"][0]["archives"][0]["litert_lm_library_version"] = OLD
        self.write_index()
        status, _, error = self.run_bump()
        self.assertEqual(status, 2)
        self.assertIn("macos-arm64 standard", error)

    def test_dry_run(self):
        self.write_index()
        status, plan, error = self.run_bump("--dry-run")
        self.assertEqual(status, 0, error)
        self.assertIn(f"{OLD} -> {TARGET}", plan)
        self.assertIn(str(ROWS), plan)
        self.assertIn(str(pin_bump.REPORT), plan)

    def test_only_scheduled_matrices_retarget(self):
        self.write_index()
        split = "matrices/split-fixture.cells"
        extra = "matrices/extra-fixture.cells"
        part = "matrices/part-fixture.cells"
        ddp = "matrices/lab-fixture.cells"
        manual = "matrices/dashboard-text-v1-android-manual.cells"
        self.schedule["devices"]["s26"].update(split=[{"cells": split}], extra_cells=[{"cells": extra}])
        self.schedule["devices"]["pixel8a"]["split"] = [{"cells": split}]
        self.schedule["devices"]["iphone"] = {"platform": "iphone", "parts": [{"cells": part}]}
        self.schedule["devices"]["lab"] = {"platform": "ddp", "cells": ddp}
        self.schedule["_doc"] = f"Run {manual} manually."
        self.write_schedule()
        row = f"android litert-lm org/gpu short-chat backend=gpu engine-build={OLD}-pregpu\n"
        for path in (split, extra, part, ddp, manual):
            (self.root / path).write_text(row)
        regression = (self.root / REGRESSION).read_bytes()

        status, _, error = self.run_bump(allow_downloads=True)

        self.assertEqual(status, 0, error)
        for path in (split, extra, part, ddp):
            self.assertEqual((self.root / path).read_text(), row.replace(OLD, TARGET), path)
        self.assertIn(f"engine-build={TARGET}-pregpu", (self.root / ANCHORS).read_text())
        self.assertEqual((self.root / manual).read_text(), row)
        self.assertEqual((self.root / REGRESSION).read_bytes(), regression)

    def test_the_lists_the_model_list_writes_move_whatever_their_name(self):
        self.write_index()
        row = f"android litert-lm org/gpu short-chat backend=gpu engine-build={OLD}-pregpu\n"
        written, by_hand = "matrices/any-name.cells", "matrices/dashboard-tracked-by-hand.cells"    # the schedule names neither
        head = f"# A title.\n{pin_bump.GENERATED} write from a list\n"
        (self.root / written).write_text(head + row)
        (self.root / by_hand).write_text(row)
        others = {"matrices/names-the-mark.cells": f"# Not one with {pin_bump.GENERATED}\n" + row,
                  "matrices/mark-far-down.cells": "# A line.\n" * 5 + pin_bump.GENERATED + "\n" + row}
        for name, text in others.items():
            (self.root / name).write_text(text)

        status, plan, error = self.run_bump(allow_downloads=True)

        self.assertEqual(status, 0, error)
        self.assertEqual({name: (self.root / name).read_text() for name in others}, others)
        self.assertEqual((self.root / written).read_text(), head + row.replace(OLD, TARGET))
        self.assertEqual((self.root / by_hand).read_text(), row)
        self.assertIn(written, plan)

    def test_a_list_for_a_few_nights_moves_and_one_that_says_why_keeps_its_build(self):
        self.write_index()
        nights, stays = "matrices/nights-fixture.cells", "matrices/nights-fixture-stays.cells"
        self.schedule["for_now"] = {"until": "2099-01-01T20:00", "devices": {"s26": {"first": [{"cells": nights}, {"cells": stays}]}}}
        self.write_schedule()
        row = f"android litert-lm org/gpu short-chat backend=gpu engine-build={OLD}-pregpu\n"
        kept = f"# engine-build {OLD}-pregpu stays: the night compares it\n{row}"
        cpu = f"android litert-lm org/cpu short-chat backend=cpu engine-build={OLD}\n"
        (self.root / nights).write_text(row)
        (self.root / stays).write_text(kept + cpu)

        status, plan, error = self.run_bump(allow_downloads=True)

        self.assertEqual(status, 0, error)
        self.assertEqual((self.root / nights).read_text(), row.replace(OLD, TARGET))
        self.assertEqual((self.root / stays).read_text(), kept + cpu.replace(OLD, TARGET))
        self.assertIn(nights, plan)

    def test_the_checks_of_the_lists_are_green_after_a_move(self):
        """This repository's own lists, moved to a made-up release: model_list.py check and validate_cells.py --check-builds, which every
        change has to pass."""
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            for name in ("matrices", "models", "ops", "scripts", "methodology", "results/answer-check", "ios/BenchmarkApp/Sources/Models", "android/bench"):
                shutil.copytree(ROOT / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
            pins = json.loads((ROOT / pin_bump.PINS).read_text())
            old = pins["android_pins"]["litert-lm"]
            edits, _ = pin_bump.matrix_edits(root, pin_bump.lists_of(root)[1], old, TARGET)
            for path, data in edits.items():
                (root / path).write_bytes(data)
            pins["android_pins"]["litert-lm"] = TARGET
            pins["litert-lm"].update({f"{TARGET}{end}": pins["litert-lm"][f"{old}{end}"] for end in ("", "-pregpu")})
            (root / pin_bump.PINS).write_text(json.dumps(pins))
            for check in ("model_list.py check", "validate_cells.py --check-builds"):
                done = subprocess.run([sys.executable, "-B", *f"scripts/{check}".split()], cwd=root, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(edits)

    def test_schedule_refuses_paths_outside_checkout(self):
        self.write_index()
        self.schedule["cells"] = "../outside.cells"
        self.write_schedule()
        status, _, error = self.run_bump()
        self.assertEqual(status, 2)
        self.assertIn("invalid cells path ../outside.cells", error)

    def test_scheduled_matrix_preserves_manual_and_excluded_rows(self):
        self.write_index()
        path = self.root / ROWS
        controls = (
            f"android litert-lm org/manual-gpu short-chat backend=gpu engine-build={OLD}-pregpu manual=1\n"
            f"android litert-lm org/excluded-gpu short-chat backend=gpu engine-build={OLD}-pregpu exclude=review-only\n"
        ).encode()
        with path.open("ab") as stream:
            stream.write(controls)

        status, _, error = self.run_bump(allow_downloads=True)

        self.assertEqual(status, 0, error)
        changed = path.read_bytes()
        self.assertTrue(changed.endswith(controls), changed.splitlines()[-2:])
        self.assertIn(f"engine-build={TARGET}-pregpu file=fixture.litertlm".encode(), changed)

    def test_full_move_and_repeat(self):
        self.write_index()
        old_lock = pin_bump.read_json(self.root / pin_bump.LOCK)["arms"]["litert-lm"]
        status, _, error = self.run_bump("--from", OLD, allow_downloads=True)
        self.assertEqual(status, 0, error)
        lock = pin_bump.read_json(self.root / pin_bump.LOCK)["arms"]["litert-lm"]
        pins = pin_bump.read_json(self.root / pin_bump.PINS)
        for platform in pin_bump.LOCK_BLOCKS:
            self.assertEqual(lock[platform]["tag"], TARGET)
            self.assertEqual(lock[platform]["since"], DATE)
            for key, value in lock[platform]["previous"].items():
                self.assertEqual(value, old_lock[platform][key])
            self.assertEqual(lock[platform]["previous"]["tag"], OLD)
        capture = lock["captures"][f"{DATE} Android, Mac and iPhone dashboard pin"]
        self.assertEqual(capture["tag"], TARGET)
        self.assertEqual(len(capture["artifacts"]), 2)
        self.assertEqual(pins["android_pins"]["litert-lm"], TARGET)
        for label, payloads in self.payloads.items():
            for name, data in payloads.items():
                installed = self.root / pin_bump.BIN / label / name
                self.assertEqual(installed.read_bytes(), data)
                digest = sha256(data).hexdigest()
                if name in pin_bump.TOOLS:
                    self.assertTrue(installed.stat().st_mode & 0o111)
                    self.assertEqual(pins["litert-lm"][label][f"{name}_sha256"], digest)
                    if label == TARGET:
                        self.assertEqual(lock["android"][f"{name}_sha256"], digest)
                else:
                    self.assertEqual(pins["litert-lm"][label]["so_files"][name], digest)
        self.assertIn(f'LITERTLM_TAG:-{TARGET}', (self.root / pin_bump.BOOTSTRAP).read_text())
        changed = (self.root / ROWS).read_text()
        self.assertIn(f"engine-build={TARGET}-pregpu ", changed)
        self.assertIn(f"engine-build={TARGET} ynnpack=0 ", changed)
        self.assertIn(self.comment, changed)
        self.assertIn(self.other, changed)
        report = (self.root / pin_bump.REPORT).read_text()
        self.assertIn(f"litert-lm-swift-benchmarkinfo-turns-{OLD}.patch", report)
        self.assertIn("android/bench/test_longctx*.py", report)
        for check in ("runs none of them", "android/bench/run_cell.py", "android/bench/parsers.py",
                      "model filenames and SHA-256", "matrices/dashboard-stress-v1-s26-android.cells",
                      "qwen35-protocol-s26-android.cells", "CLiteRTLM_mac.xcframework.zip",
                      "CLiteRTLM.xcframework.zip", "git apply --check", "iPhone 18 Pro",
                      "Galaxy S26, Pixel 8a and Pixel 11 Pro", "new engine stamp"):
            self.assertIn(check, report)
        status, message, error = self.run_bump("--from", OLD)
        self.assertEqual(status, 0, error)
        self.assertIn("already pinned", message)

    def test_builds_recorded_beside_the_pin_and_the_move_after_it(self):
        self.write_index()
        files = lambda: {path: data for path, (data, _, _) in self.snapshot().items()}
        before = files()
        status, plan, error = self.run_bump("--beside", "--dry-run")
        self.assertEqual(status, 0, error)
        self.assertIn(f"record {TARGET} and {TARGET}-pregpu; the pin stays {OLD}", plan)
        start = Path(TemporaryDirectory().name)
        shutil.copytree(self.root, start)
        self.addCleanup(shutil.rmtree, start)
        status, _, error = self.run_bump(allow_downloads=True)
        self.assertEqual(status, 0, error)
        moved = files()
        shutil.rmtree(self.root)
        shutil.copytree(start, self.root)

        status, said, error = self.run_bump("--beside", "--from", OLD, allow_downloads=True)

        self.assertEqual(status, 0, error)
        after = files()
        self.assertEqual({path for path in after if after[path] != before.get(path)}, {Path(pin_bump.PINS)})
        self.assertEqual(before.keys(), after.keys())
        pins, both = json.loads(after[Path(pin_bump.PINS)]), json.loads(moved[Path(pin_bump.PINS)])
        self.assertEqual(pins["android_pins"]["litert-lm"], OLD)
        self.assertEqual(pins["litert-lm"], both["litert-lm"])
        # the number of the NDK stands beside the program's sha256; a program without one is entered all the same
        cpu, gpu = (pins["litert-lm"][label] for label in (TARGET, f"{TARGET}-pregpu"))
        self.assertEqual({key: value for entry in (cpu, gpu) for key, value in entry.items() if key.endswith("_ndk_build")},
                         {"litert_lm_main_ndk_build": NDK})
        self.assertEqual(gpu["litert_lm_main_sha256"], sha256(self.payloads[f"{TARGET}-pregpu"]["litert_lm_main"]).hexdigest())
        self.assertEqual([line for line in said.splitlines() if "no NDK" in line], [
            f"{pin_bump.PINS}: no NDK build number in litert_lm_main and litert_lm_advanced_main of {TARGET}: entered without it",
            f"{pin_bump.PINS}: no NDK build number in litert_lm_advanced_main of {TARGET}-pregpu: entered without it"])
        # the move finds the entries there, takes the rows beside the pin out, and ends where the move alone does
        path = self.root / ROWS
        rows = path.read_text()
        gpu = f"android litert-lm org/gpu short-chat backend=gpu engine-build={OLD}-pregpu file=fixture.litertlm\n"
        path.write_text(rows.replace(gpu, f"{pin_bump.BESIDE_NOTE} (2099): beside={TARGET} rows\n" + gpu
                                     + gpu.replace(OLD, TARGET).replace("\n", f" beside={TARGET}\n")))
        status, _, error = self.run_bump("--from", OLD, allow_downloads=True)
        self.assertEqual(status, 0, error)
        again = files()
        self.assertEqual(again[ROWS], moved[ROWS])
        self.assertEqual({path for path in again if again[path] != moved.get(path)} - {pin_bump.REPORT}, set())
        status, _, error = self.run_bump("--beside")
        self.assertEqual(status, 2)
        self.assertIn(f"{TARGET} is not newer than the current pin {TARGET}", error)

    def test_windows_and_linux_move_in_the_same_change(self):
        self.write_index()
        windows, linux = (json.loads((self.root / path).read_text()) for path in (pin_bump.WINDOWS_PINS, pin_bump.LINUX_FILES))
        status, plan, error = self.run_bump("--dry-run")
        self.assertEqual(status, 0, error)
        self.assertIn(f"{pin_bump.WINDOWS_PINS}: update the Windows default", plan)
        self.assertIn(f"fixture-{TARGET}.whl is on record", plan)

        status, _, error = self.run_bump("--from", OLD, allow_downloads=True)

        self.assertEqual(status, 0, error)
        windows["windows_pins"]["litert-lm"] = TARGET        # and nothing else in the two files
        self.assertEqual(json.loads((self.root / pin_bump.WINDOWS_PINS).read_text()), windows)
        self.assertEqual(json.loads((self.root / pin_bump.LINUX_FILES).read_text()), linux)
        for path, platform in ((WINDOWS, "windows"), (LINUX, "linux")):     # the row beside the pin leaves with its note
            self.assertEqual((self.root / path).read_text(), machine_row(platform) + "\n")
        report = (self.root / pin_bump.REPORT).read_text()
        self.assertIn(f"- windows: the build on record in `{pin_bump.WINDOWS_PINS}` (SHA-256 `{'b' * 64}`)", report)
        self.assertIn(f"- linux: `fixture-{TARGET}.whl` (SHA-256 `{'d' * 64}`)", report)
        # what the lists and the check of a session read afterwards: one release on every platform
        lock = json.loads((self.root / pin_bump.LOCK).read_text())
        pins = dict(json.loads((self.root / pin_bump.PINS).read_text()), windows_pins=windows["windows_pins"])
        day = date.fromisoformat(DATE)
        for platform in ("windows", "linux", "android", "mac", "ios"):
            self.assertEqual(session_check.registry_pin(platform, "litert-lm", pins, lock, day)[0], TARGET, platform)
        self.assertEqual(session_check.newest_litert(pins, lock, day)[1], TARGET)
        with patch.object(linux_engines, "ROOT", self.root), patch.object(linux_engines, "LITERT_LINUX", linux["litert-lm"]):
            self.assertEqual(linux_engines.releases()["litert-lm"]["artifact"], f"fixture-{TARGET}.whl")

    def test_nothing_moves_while_a_machine_lacks_the_release(self):
        self.write_index()
        start = {path: (self.root / path).read_bytes() for path in (pin_bump.WINDOWS_PINS, pin_bump.LINUX_FILES)}
        for without in ((pin_bump.WINDOWS_PINS,), (pin_bump.LINUX_FILES,), (pin_bump.WINDOWS_PINS, pin_bump.LINUX_FILES)):
            for path in without:
                self.edit(path, lambda registry: registry["litert-lm"].pop(TARGET))
            for options in ((), ("--dry-run",)):
                status, plan, error = self.run_bump(*options)      # nothing downloaded, no file changed: it looks at both
                self.assertEqual((status, plan), (2, ""))
                self.assertIn(f"on every platform at once, and not yet to {TARGET}: ", error)
                self.assertEqual(f"Windows has no build of {TARGET}: none in {pin_bump.WINDOWS_PINS}" in error, pin_bump.WINDOWS_PINS in without)
                self.assertEqual(f"Linux has no build of {TARGET}: none in {pin_bump.LINUX_FILES}" in error, pin_bump.LINUX_FILES in without)
            # its builds for the phones are still entered beside the pin: the new release is measured meanwhile
            status, _, error = self.run_bump("--beside", "--dry-run")
            self.assertEqual(status, 0, error)
            for path in without:
                (self.root / path).write_bytes(start[path])

    def test_the_pin_waits_until_both_have_measured_the_release(self):
        self.write_index()
        windows, linux = f"windows,litert-lm-gpu,{TARGET},9.9", f"linux,litert-lm-cpu,{TARGET},9.9"
        for runs, waits in (((), "Windows Linux"), ((windows,), "Linux"), ((linux,), "Windows"),
                            # another platform's run, the old release's, one without a speed, another runtime's, a longer number
                            ((windows, f"android,litert-lm-cpu,{TARGET},9.9", f"linux,litert-lm-cpu,{OLD},9.9",
                              f"linux,litert-lm-cpu,{TARGET},", f"linux,llama.cpp,{TARGET},9.9", f"linux,litert-lm-cpu,{TARGET}0,9.9"), "Linux")):
            self.runs(*runs)
            status, plan, error = self.run_bump()
            self.assertEqual((status, plan), (2, ""), runs)
            self.assertEqual([f"{name} has not measured {TARGET} yet" in error for name in ("Windows", "Linux")],
                             [name in waits for name in ("Windows", "Linux")], (runs, error))
            self.assertEqual(self.missing(measured=False), {})
            status, _, error = self.run_bump("--ahead", "--dry-run")
            self.assertEqual(status, 0, error)
        self.runs(windows, linux)
        self.assertEqual(self.missing(), {})
        # --ahead asks for the program all the same
        self.edit(pin_bump.LINUX_FILES, lambda files: files["litert-lm"].pop(TARGET))
        status, _, error = self.run_bump("--ahead")
        self.assertEqual(status, 2)
        self.assertIn(f"Linux has no build of {TARGET}", error)

    def test_a_release_that_no_line_runs_beside_the_pin_says_so(self):
        self.runs()
        no_line = "no run of it in results/summary/device-runs.csv, and no line of its lists runs it beside the pinned one"
        for path, platform in ((WINDOWS, "windows"), (LINUX, "linux")):
            rows = [row for row in (self.root / path).read_text().splitlines() if "beside=" not in row]
            (self.root / path).write_text("\n".join([*rows, f"{machine_row(platform)} beside={TARGET}", ""]))
        for said in self.missing().values():
            self.assertTrue(said.endswith("no run of it in results/summary/device-runs.csv"), said)
        for path in (WINDOWS, LINUX):       # the line of another release does not help
            (self.root / path).write_text((self.root / path).read_text().replace(f"beside={TARGET}", "beside=v9.9.9"))
        said = self.missing()
        self.assertTrue(said["linux"].endswith(no_line), said)
        self.assertTrue(said["windows"].endswith(f"{no_line} (release_mornings in ops/dashboard-v1/schedule.json)"), said)

    def test_the_backends_without_a_run_are_named_and_hold_nothing(self):
        self.write_index()
        with (self.root / WINDOWS).open("a") as stream:
            stream.write("".join(machine_row("windows", options=f" backend={backend}") + "\n" for backend in ("gpu", "npu")))
        read = lambda path: (self.root / path).read_text()
        for runs, said in ((("cpu",), ["Windows has no run of {} on its GPU, NPU yet"]), (("cpu-threads8", "gpu-igpu"), ["Windows has no run of {} on its NPU yet"]),
                           (("gpu", "npu"), ["Windows has no run of {} on its CPU yet"]),       # Linux has one
                           (("cpu", "gpu", "npu"), [])):
            self.runs(*(f"windows,litert-lm-{arm},{TARGET},9.9" for arm in runs), f"linux,litert-lm-cpu,{TARGET},9.9")
            self.assertEqual(litert_weekly_pin.without_a_run(read, TARGET), [line.format(TARGET) for line in said])
            status, plan, error = self.run_bump("--dry-run")
            self.assertEqual((status, [line.partition(": ")[2] for line in plan.splitlines() if line.startswith("Before the approval")]),
                             (0, [line.format(TARGET) for line in said]), error)
        self.runs()
        status, plan, error = self.run_bump("--ahead", "--dry-run")     # nothing has run there yet, and apply says it at the time
        self.assertEqual((status, "Before the approval" in plan), (0, False), error)

    def test_which_step_of_a_program_is_missing(self):
        self.assertEqual(self.missing(), {})
        self.edit(pin_bump.WINDOWS_PINS, lambda pins: pins["litert-lm"].pop(TARGET))
        self.assertEqual(self.missing({"linux": "not asked"}), {"windows": f"Windows has no build of {TARGET}: none in {pin_bump.WINDOWS_PINS}"})
        self.assertEqual(self.missing({"windows": {TARGET: {"tag": TARGET}}}), {
            "windows": f"Windows has no build of {TARGET}: it is on record, but not in {pin_bump.WINDOWS_PINS} yet"})
        self.assertEqual(self.missing({"windows": f"no windows program of litert-lm {TARGET}: one.dll was not read"}), {
            "windows": f"Windows has no build of {TARGET}: one.dll was not read"})

    def test_the_programs_of_llama_cpp_are_asked_for_too(self):
        with (self.root / LINUX).open("a") as stream:
            stream.write(machine_row("linux", "llama.cpp", "") + "\n")
        with (self.root / WINDOWS).open("a") as stream:
            stream.write(machine_row("windows", "llama.cpp", " backend=gpu") + "\n")
        self.runs("windows,llama.cpp-gpu,b9-win-vulkan-x64,9.9", "linux,llama.cpp,b9,9.9")
        self.edit(pin_bump.WINDOWS_PINS, lambda pins: pins["llama.cpp"].update({"b9-win-vulkan-x64": {"tag": "b9", "flavor": "vulkan"}}))
        self.assertEqual(self.missing(None, "llama.cpp", "b9"), {"linux": f"Linux has no build of b9: none in {pin_bump.LINUX_FILES}"})
        self.edit(pin_bump.LINUX_FILES, lambda files: files["llama.cpp"].update({"b9": {"artifact": "fixture.tar.gz"}}))
        self.assertEqual(self.missing(None, "llama.cpp", "b9"), {})
        self.assertEqual(set(self.missing(None, "llama.cpp", "b10")), {"windows", "linux"})
        with (self.root / WINDOWS).open("a") as stream:
            stream.write(machine_row("windows", "onnxruntime-genai", "") + "\n")
        self.assertEqual(self.missing(None, "onnxruntime-genai", "0.99.0"), {})       # its programs are kept elsewhere

    def test_an_npu_row_needs_its_runtime(self):
        self.edit(pin_bump.WINDOWS_PINS, lambda pins: pins["litert-lm"][TARGET].pop("openvino_dir"))
        self.assertEqual(self.missing(), {})
        rows = (self.root / WINDOWS).read_text()
        npu = machine_row("windows", options=" backend=npu")
        for left_out in (" exclude=no-npu-here", " manual=1"):
            (self.root / WINDOWS).write_text(f"{rows}{npu}{left_out}\n# {npu}\n")
            self.assertEqual(self.missing(), {})
        (self.root / WINDOWS).write_text(f"{rows}{npu}\n")
        self.assertIn("names no OpenVINO runtime", self.missing()["windows"])

    def test_a_machine_without_a_litert_lm_row_holds_nothing(self):
        for path in (pin_bump.WINDOWS_PINS, pin_bump.LINUX_FILES):
            self.edit(path, lambda registry: registry["litert-lm"].pop(TARGET))
        (self.root / LINUX).write_text(machine_row("linux", "llama.cpp", "") + "\n")
        del self.schedule["devices"]["pc"]
        self.write_schedule()
        self.write_index()
        status, _, error = self.run_bump(allow_downloads=True)
        self.assertEqual(status, 0, error)
        # the default never names a build that is not there
        self.assertEqual(json.loads((self.root / pin_bump.WINDOWS_PINS).read_text())["windows_pins"]["litert-lm"], OLD)

    def test_ndk_build_number_of_a_program(self):
        whole = android_program(b"code", NDK)
        other = whole.replace(b"Android\0", b"Androix\0")
        for data, number in ((whole, NDK), (android_program(b"code", None), None), (android_program(b"code", ""), None),
                             (android_program(b"code", "r90-beta"), None), (other, None), (b"\x7fELF\x01" + whole[5:], None),
                             (whole[:32] + b"\xff" * 8 + whole[40:], None), (whole[:40], None), (whole[:120], None), (whole[:230], None), (b"", None), (b"#!/bin/sh\n", None)):
            path = self.root / "program"
            path.write_bytes(data)
            self.assertEqual(pins_add.ndk_build(path), number, data[:240])

    def test_the_phones_builds_need_no_other_platforms_bundle(self):
        for platform in ("macos-arm64", "ios-arm64"):
            self.index["latest"][platform].pop(TARGET)
        self.write_index()
        status, plan, error = self.run_bump("--beside", "--dry-run")
        self.assertEqual(status, 0, error)
        self.assertIn(f"record {TARGET} and {TARGET}-pregpu; the pin stays {OLD}", plan)
        status, _, error = self.run_bump("--dry-run")
        self.assertEqual(status, 2)
        self.assertIn(f"{TARGET} is missing from the weekly release index for: macos-arm64 standard, ios-arm64 standard", error)
        self.index["latest"]["android-arm64"][TARGET].pop("pregpu")
        self.write_index()
        status, _, error = self.run_bump("--beside", "--dry-run")
        self.assertEqual(status, 2)
        self.assertIn("index for: android-arm64 pregpu", error)

    def test_a_list_of_one_version_keeps_the_second_copy_of_the_pin(self):
        row = "android litert-lm org/m short-chat backend=cpu"
        text = f"# only for the spread: one version beside itself\n{row}\n{row} engine-build={OLD} beside={OLD}\n"
        (self.root / ROWS).write_text(text)
        edits, counts = pin_bump.matrix_edits(self.root, [ROWS], OLD, TARGET)
        self.assertEqual(edits[ROWS].decode(), text.replace(OLD, TARGET))
        self.assertEqual(counts[ROWS], (1, 0))

    def test_rows_beside_the_pin_leave_with_it(self):
        row = "android litert-lm org/m short-chat backend=cpu"
        llama = "android llama.cpp org/m short-chat engine-build=b9 beside=b9"
        note = f"{pin_bump.BESIDE_NOTE} (2099): each line ending in beside={{}} runs beside"
        old, new, later = "v899.0.0", TARGET, "v900.0.2"
        twin = lambda tag: f"{row} engine-build={tag} beside={tag}"
        for end in ("\n", "\r\n"):
            source = [note.format(old), note.format(new), row, twin(old), twin(new), note.format(later), twin(later), llama, twin(new)]
            text, taken = pin_bump.without_beside(end.join(source), TARGET)
            self.assertEqual((text, taken), (end.join([row, note.format(later), twin(later), llama]), 3))

    def test_wrong_expected_pin(self):
        self.write_index()
        status, _, error = self.run_bump("--from", "v0.19.0")
        self.assertEqual(status, 2)
        self.assertIn(f"expected v0.19.0, found {OLD}", error)

    def test_disagreeing_platform_pins(self):
        self.write_index()
        path = self.root / pin_bump.BOOTSTRAP
        path.write_text(path.read_text().replace(f"LITERTLM_TAG:-{OLD}", "LITERTLM_TAG:-v0.20.0"))
        status, _, error = self.run_bump()
        self.assertEqual(status, 2)
        self.assertIn("old pin mismatch", error)

    def test_bad_archive_digest_leaves_checkout_unchanged(self):
        for release in self.index["releases"]:
            if release["tag"] == f"android-litert-lm-{TARGET}-pregpu":
                release["archives"][0]["sha256"] = "0" * 64
        self.write_index()
        before = self.snapshot()
        status, _, error = self.run_bump(allow_downloads=True)
        self.assertEqual(status, 2)
        self.assertIn("SHA-256 differs from index", error)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.root / pin_bump.BIN).exists())

    def test_failed_anchor_check_rolls_back_files_and_binaries(self):
        self.write_index()
        path = self.root / REGRESSION
        path.write_text(path.read_text().replace(" anchor=1", ""))
        before = self.snapshot()
        status, _, error = self.run_bump(allow_downloads=True)
        self.assertEqual(status, 2)
        self.assertIn("--require-anchor", error)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.root / pin_bump.BIN).exists())


class LlamaPin(unittest.TestCase):
    """android/scripts/fetch_llama_android.sh. Nothing is downloaded: the build is unpacked already, or there is no curl."""

    def test_without_curl_it_says_what_to_install(self):
        with TemporaryDirectory() as work:
            for tool in ("dirname", "mkdir"):
                (Path(work) / tool).symlink_to(shutil.which(tool))
            done = subprocess.run([shutil.which("bash"), str(ROOT / "android/scripts/fetch_llama_android.sh")], capture_output=True, text=True,
                                  env=dict(os.environ, PATH=work, BENCH_BIN_ROOT=work, LLAMA_TAG="b1", LLAMA_FLAVOR=""))
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("curl is not installed: install its package curl (Ubuntu, Debian: sudo apt install curl)", done.stderr)

    def test_the_pins_file_changes_only_with_the_build(self):
        with TemporaryDirectory() as work:
            build, pins = Path(work) / "llama-b1", Path(work) / "pins.json"
            build.mkdir()
            for tool in ("llama-bench", "llama-cli", "llama-server"):
                (build / tool).write_text(tool)
                (build / tool).chmod(0o755)
            shutil.copy2(ROOT / pin_bump.PINS, pins)
            before = json.loads(pins.read_text())

            def run():
                os.utime(pins, ns=(10 ** 18, 10 ** 18))
                done = subprocess.run(["bash", str(ROOT / "android/scripts/fetch_llama_android.sh")], capture_output=True, text=True,
                                      env=dict(os.environ, BENCH_BIN_ROOT=work, LLAMA_TAG="b1", LLAMA_FLAVOR="", LLAMA_PINS_FILE=str(pins)))
                self.assertEqual(done.returncode, 0, done.stderr)
                return pins.read_text(), pins.stat().st_mtime_ns != 10 ** 18

            first, written = run()
            entry = json.loads(first)["llama.cpp"]["b1"]
            before["llama.cpp"]["b1"] = entry
            self.assertEqual((first, written), (json.dumps(before, indent=2) + "\n", True))
            self.assertEqual(run(), (first, False))
            (build / "llama-cli").write_text("another build")
            second, written = run()
            self.assertTrue(written and second.endswith("}\n"))
            self.assertNotEqual(json.loads(second)["llama.cpp"]["b1"]["llama_cli_sha256"], entry["llama_cli_sha256"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

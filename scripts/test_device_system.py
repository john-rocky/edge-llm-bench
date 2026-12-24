#!/usr/bin/env python3
"""Which system a device ran (device_system.py), on made-up records. No device, no network.

    python3 scripts/test_device_system.py [-v]
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_summary  # noqa: E402
import device_system  # noqa: E402

SEPTEMBER, DECEMBER = "2026-09-01", "2026-12-05"


def android(patch=SEPTEMBER, build="", model="Phone 1", **more):
    return {"modelIdentifier": model, "systemName": "Android", "systemVersion": "17", "securityPatch": patch, **({"systemBuild": build} if build else {}), **more}


def iphone(version="27.2", **more):
    return {"modelIdentifier": "iPhone99,1", "systemName": "iOS", "systemVersion": version, **more}


class Raw(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.raw = os.path.join(scratch.name, "results", "raw")
        device_system._provenance_build.cache_clear()

    def session(self, name, device, at="09:00", provenance=None):
        """One record of a campaign -> its path."""
        folder = os.path.join(self.raw, name, "app-path-android" if device["systemName"] == "Android" else "device-jsonl")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"{at.replace(':', '')}.json")
        with open(path, "w") as fh:
            json.dump({"runtime": "llama.cpp", "engineVersion": "b1", "task": "short-chat", "timestamp": f"{name[:10]}T{at}:00Z", "model": {"id": "m/A"},
                       "device": device, "conditions": {}, "metrics": {"decodeTokensPerSecond": 50, "coldRun": True}}, fh)
        if provenance is not None:
            with open(os.path.join(self.raw, name, "session_provenance.txt"), "w") as fh:
                fh.write(provenance)
        return path

    def columns(self, path):
        with open(path) as fh:
            row = build_summary.as_csv_row(build_summary.device_row(path, json.load(fh), {}, raw_dirs=[self.raw]))
        return row["os_version"], row["security_patch"], row["os_build"]


class Columns(Raw):
    def test_the_build_of_a_system_is_where_each_writes_it(self):
        for device, build in ((android(), ""), (android(build="B1A.1/77"), "B1A.1/77"), (iphone("27.2 (24B1a)"), "24B1a"), (iphone(), ""),
                              ({"systemName": "macOS", "systemVersion": "Version 27.0 (Build 26A428)"}, "26A428"),
                              ({"systemVersion": "Microsoft Windows 11 Home 10.0.26200.9711"}, "26200.9711"),
                              ({"systemVersion": "Microsoft Windows 11 Home 10.0.26200"}, ""), ({"systemName": "Linux", "systemVersion": "24.04 (noble)"}, ""), ({}, "")):
            self.assertEqual(device_system.build_of(device), build, device)

    def test_the_summary_has_the_patch_and_the_build(self):
        self.assertEqual(self.columns(self.session("2026-12-01-android", android(build="B1A.1/77"))), ("17", SEPTEMBER, "B1A.1/77"))
        self.assertEqual(self.columns(self.session("2026-12-02-android", android())), ("17", SEPTEMBER, ""))
        self.assertEqual(build_summary.DEVICE_FIELDS[-2:], ["security_patch", "os_build"])     # new columns come last

    def test_the_build_of_an_iphone_comes_from_its_campaign(self):
        for n, (provenance, build) in enumerate((("  • OS Build Update: 24B1a\n  • OS Version: 27.2\n", "24B1a"), ("session start\n", ""), (None, ""),
                                                 ("OS Build Update: 24B1a\nOS Build Update: 24B2b\n", ""))):       # it went on after an update
            self.assertEqual(self.columns(self.session(f"2026-12-0{n + 1}-ios", iphone(), provenance=provenance)), ("27.2", "", build))


if __name__ == "__main__":
    unittest.main()

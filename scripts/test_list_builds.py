#!/usr/bin/env python3
"""validate_cells.py --check-builds: no list that runs keeps an old engine build without a reason. No device, no network."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate_cells  # noqa: E402

PINS = {"android_pins": {"llama.cpp": "b200", "litert-lm": "v0.3.0"}, "llama.cpp": {"b200": {}, "b200-snapdragon": {}, "b100-snapdragon": {}},
        "litert-lm": {"v0.3.0": {}, "v0.3.0-pregpu": {}, "v0.2.0-pregpu": {}}}
GPU = "android llama.cpp org/g short-chat backend=gpu engine-build={} file=x.gguf\n"
LITERT = "android litert-lm org/l short-chat backend=gpu engine-build={} file=x.litertlm\n"


class ListBuilds(unittest.TestCase):
    def tree(self, text: str) -> Path:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        for name in ("android", "matrices"):
            (root / name).mkdir()
        (root / "android/engine-pins.json").write_text(json.dumps(PINS))
        (root / "schedule.json").write_text(json.dumps({"devices": {"p": {"extra_cells": [{"cells": "matrices/a.cells"}]}}}))
        (root / "matrices/a.cells").write_text(text)
        (root / "matrices/by-hand.cells").write_text(GPU.format("b100-snapdragon"))   # no schedule names it
        return root

    def check(self, root: Path, write: bool = False) -> list:
        return validate_cells.check_builds(root, root / "schedule.json", write)

    def test_every_list_that_runs_here_is_at_the_pin(self):
        self.assertEqual(validate_cells.check_builds(), [])
        names = validate_cells.lists_that_run()
        for name in ("matrices/dashboard-npu-v1-android-s26-short.cells", "matrices/ddp-weekly-v1.cells", *validate_cells.PLAN_LISTS):
            self.assertIn(name, names)

    def test_the_pinned_builds_pass(self):
        rows = GPU.format("b200-snapdragon") + LITERT.format("v0.3.0") + LITERT.format("v0.3.0-pregpu") + "android llama.cpp org/g short-chat file=x\n"
        self.assertEqual(self.check(self.tree(rows)), [])

    def test_an_old_build_is_named_with_its_list_and_the_way_out(self):
        errors = self.check(self.tree(GPU.format("b100-snapdragon") * 2 + LITERT.format("v0.2.0-pregpu")))
        self.assertEqual(len(errors), 2)
        self.assertIn("matrices/a.cells: 1 litert-lm rows name the build v0.2.0-pregpu, and the pin is v0.3.0-pregpu", errors[0])
        self.assertIn("matrices/a.cells: 2 llama.cpp rows name the build b100-snapdragon, and the pin is b200-snapdragon", errors[1])
        self.assertIn("--check-builds --write", errors[1])

    def test_a_reason_keeps_its_own_build_only(self):
        reason = "# engine-build b100-snapdragon stays: the newer one does not start on this phone\n"
        self.assertEqual(self.check(self.tree(reason + GPU.format("b100-snapdragon"))), [])
        self.assertEqual(len(self.check(self.tree(reason + GPU.format("b90-snapdragon")))), 1)
        self.assertEqual(len(self.check(self.tree("# engine-build b100-snapdragon stays:\n" + GPU.format("b100-snapdragon")))), 1)

    def test_a_release_beside_the_pin_is_no_old_build(self):
        self.assertEqual(self.check(self.tree(GPU.format("b300-snapdragon beside=b300-snapdragon"))), [])

    def test_write_moves_the_rows_and_nothing_else(self):
        text = "# head: b100-snapdragon\n\n" + GPU.format("b100-snapdragon") + LITERT.format("v0.2.0-pregpu") + GPU.format("b1-snapdragon-own")
        root = self.tree(text)
        errors = self.check(root, write=True)
        self.assertEqual((root / "matrices/a.cells").read_text(), "# head: b100-snapdragon\n\n" + GPU.format("b200-snapdragon")
                         + LITERT.format("v0.3.0-pregpu") + GPU.format("b1-snapdragon-own"))
        self.assertEqual(len(errors), 1, "a build that is no release's is left to a person")
        self.assertIn("b100", (root / "matrices/by-hand.cells").read_text())


if __name__ == "__main__":
    unittest.main()

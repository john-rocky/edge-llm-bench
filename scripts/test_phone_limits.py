"""No list of a phone holds a model file above the largest one that phone loads (scripts/validate_cells.py limit_errors)."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import validate_cells as v  # noqa: E402

ROW = "android llama.cpp org/M-GGUF native-benchmark-1024x256 file=m.gguf"
LIMITS, SIZES = {"big": 100, "small": 50}, {"org_M-GGUF_m.gguf": 80, "org_F_dir/a": 30, "org_F_dir/b": 40}


class PhoneLimitTests(unittest.TestCase):
    def errors(self, row, where="extra_cells", named="x.cells", phones=("big", "small")):
        with tempfile.TemporaryDirectory() as tmp:
            cells, schedule = os.path.join(tmp, "x.cells"), os.path.join(tmp, "schedule.json")
            with open(cells, "w") as fh:
                fh.write(row + "\n")
            entry = {k: {where: [{"cells": f"matrices/{named}"}]} for k in phones}
            nights = where == "first"
            with open(schedule, "w") as fh:
                json.dump({"devices": {} if nights else entry, "for_now": {"devices": entry if nights else {}}}, fh)
            return v.limit_errors(cells, schedule, LIMITS, SIZES)

    def test_a_file_above_the_limit_of_one_phone(self):
        for where in ("split", "extra_cells", "first"):
            (error,) = self.errors(ROW, where)
            self.assertIn(f"exclude-on=small:{v.OVER_LIMIT}", error)

    def test_a_row_that_stays_off_that_phone_or_a_list_no_phone_runs(self):
        self.assertEqual(self.errors(f"{ROW} exclude-on=small:{v.OVER_LIMIT}"), [])
        self.assertEqual(self.errors(ROW, phones=("big",)), [])
        self.assertEqual(self.errors(ROW, named="other.cells"), [])

    def test_a_folder_counts_whole_and_an_unknown_size_is_an_error(self):
        self.assertEqual(len(self.errors("android onnxruntime-genai org/F short-chat file=sub/dir")), 1)
        (error,) = self.errors(ROW.replace("m.gguf", "new.gguf"))
        self.assertIn("no size of new.gguf", error)

    def test_every_list_in_the_schedule(self):
        lists = sorted(n for n in os.listdir(os.path.join(v.ROOT, "matrices")) if n.endswith(".cells"))
        self.assertEqual([e for n in lists for e in v.limit_errors(os.path.join(v.ROOT, "matrices", n))], [])


if __name__ == "__main__":
    unittest.main()

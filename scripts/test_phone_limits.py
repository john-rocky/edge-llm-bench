"""No list of a phone holds a model file above the size limit this bench sets for it (scripts/validate_cells.py limit_errors), except a file
let through by name (models/phone-size-exceptions.json). A row waiting for its file keeps its last number in the tables."""
import datetime
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hold_eta  # noqa: E402
import model_list  # noqa: E402
import render_dashboard  # noqa: E402
import validate_cells as v  # noqa: E402

ROW = "android llama.cpp org/M-GGUF native-benchmark-1024x256 file=m.gguf"
NAMED = {"phone": "small", "engine": "llama.cpp", "place": "cpu", "file": "org/M-GGUF/m.gguf", "bytes": 80, "sha256": "ab" * 32, "allowed": "2026-01-01"}
LIMITS, SIZES = {"big": 100, "small": 50}, {"org_M-GGUF_m.gguf": 80, "org_F_dir/a": 30, "org_F_dir/b": 40}


class PhoneLimitTests(unittest.TestCase):
    def errors(self, row, where="extra_cells", named="x.cells", phones=("big", "small"), sizes=SIZES, lines=()):
        with tempfile.TemporaryDirectory() as tmp:
            cells, schedule = os.path.join(tmp, "x.cells"), os.path.join(tmp, "schedule.json")
            with open(cells, "w") as fh:
                fh.write(row + "\n")
            entry = {k: {where: [{"cells": f"matrices/{named}"}]} for k in phones}
            nights = where == "first"
            with open(schedule, "w") as fh:
                json.dump({"devices": {} if nights else entry, "for_now": {"devices": entry if nights else {}}}, fh)
            return v.limit_errors(cells, schedule, LIMITS, sizes, list(lines))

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

    def test_a_file_let_through_by_name_runs_only_where_its_line_says(self):
        self.assertEqual(self.errors(ROW, lines=[NAMED]), [])
        other = {**SIZES, "org_M-GGUF_n.gguf": 80}
        for row, sizes, line in ((ROW.replace("m.gguf", "n.gguf"), other, NAMED), (ROW.replace("org/M-GGUF", "org/N-GGUF"), {"org_N-GGUF_m.gguf": 80}, NAMED),      # another file
                                 (f"{ROW} backend=gpu", SIZES, NAMED), (f"{ROW} backend=npu", SIZES, NAMED), (ROW, SIZES, {**NAMED, "place": "gpu"}),         # another place
                                 (ROW.replace("llama.cpp", "litert-lm") + " backend=cpu", SIZES, NAMED), (ROW, {"org_M-GGUF_m.gguf": 81}, NAMED),               # another engine, content
                                 (ROW, SIZES, {**NAMED, "phone": "big"})):                                                                                      # another phone
            self.assertEqual(len(self.errors(row, sizes=sizes, lines=[line])), 1, (row, line))
        self.assertEqual(LIMITS, {"big": 100, "small": 50})                                 # the limit does not move by it

    def test_the_runner_starts_only_the_content_the_line_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            schedule = os.path.join(tmp, "schedule.json")
            with open(schedule, "w") as fh:
                json.dump({"devices": {"small": {"identifier": "Phone S"}, "big": {"identifier": "Phone B"}}}, fh)

            def said(identifier="Phone S", engine="llama.cpp", place=None, file=NAMED["file"], size=80, sha="ab" * 32, rows=(NAMED,)):
                return v.named_on_phone(list(rows), identifier, engine, place, file, size, sha, LIMITS, schedule)
            self.assertIn("let through by name: org/M-GGUF/m.gguf, 80 bytes, sha256 abababababab, llama.cpp on the CPU", said())
            for change in ({"rows": ()}, {"identifier": "Phone B"}, {"place": "gpu"}, {"engine": "litert-lm"}, {"file": "org/M-GGUF/n.gguf"}, {"size": 50}):
                self.assertIsNone(said(**change), change)
            for change in ({"sha": "cd" * 32}, {"size": 81}):
                with self.assertRaisesRegex(ValueError, "lets through 80 bytes, abababababab"):
                    said(**change)
            for change in ({}, {"sha": "cd" * 32}, {"size": 50}):       # somebody else's phone starts, and is told what nobody checked
                self.assertRegex(said(identifier="Another phone", **change), "^Another phone is not in ops/dashboard-v1/schedule.json: .* was not compared with")
            self.assertIsNone(said(identifier="Another phone", file="org/M-GGUF/n.gguf"))

    def test_the_generated_rows_follow_the_line(self):
        d = {"devices": {"small": {"platform": "android", "max_file_bytes": 50}}}
        files = [{"repo": "org/M-GGUF", "file": "m.gguf", "bytes": 80, "sha256": "ab" * 32}, {"repo": "org/M", "file": "m.litertlm", "bytes": 40, "sha256": "ef" * 32}]
        places = [("llama.cpp", None), ("litert-lm", "gpu")]
        with patch.object(v, "size_exceptions", return_value=[NAMED]):
            self.assertIsNone(model_list.holds(d, {"skip": {}}, "small", files, places))
            for files_, places_ in ((files, None), (files, [("llama.cpp", "gpu"), places[1]]), ([{**files[0], "sha256": "cd" * 32}, files[1]], places),
                                    ([files[0], {**files[1], "bytes": 60}], places)):
                self.assertIn("over this device's", model_list.holds(d, {"skip": {}}, "small", files_, places_))
            self.assertEqual(model_list.holds(d, {"skip": {"small": "left out"}}, "small", files, places), "left out")

    def test_the_lines_are_whole_and_name_what_the_lists_run(self):
        """A line that is not whole stops the check; each line's bytes and sha256 are those of the sizes file and of the model list."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "x.json")
            for bad in ({"sha256": "ab"}, {"place": "tpu"}, {"engine": "any"}, {"bytes": "80"}, {"allowed": "yes"}, {"note": "one more"}):
                with open(path, "w") as fh:
                    json.dump({"files": [{**NAMED, **bad}]}, fh)
                with self.assertRaisesRegex(ValueError, "not whole"):
                    v.size_exceptions(path)
        with open(v.SIZES_PATH, encoding="utf-8") as fh:
            sizes = json.load(fh)["sizes"]
        with open(v.MODELS_PATH, encoding="utf-8") as fh:
            known = {model_list.ref_of(f): f["sha256"] for m in json.load(fh)["models"] for f in m["files"]}
        rows, limits = v.size_exceptions(), v.phone_limits()
        self.assertEqual(len({(r["phone"], r["engine"], r["place"], r["file"]) for r in rows}), len(rows))
        for r in rows:
            self.assertGreater(r["bytes"], limits[r["phone"]], r)
            self.assertEqual(r["bytes"], sizes[r["file"].replace("/", "_")], r)
            self.assertEqual(r["sha256"], known.get(r["file"], r["sha256"]), r)

    def test_every_list_in_the_schedule(self):
        lists = sorted(n for n in os.listdir(os.path.join(v.ROOT, "matrices")) if n.endswith(".cells"))
        self.assertEqual([e for n in lists for e in v.limit_errors(os.path.join(v.ROOT, "matrices", n))], [])

    def test_a_wait_for_a_file_is_only_a_list_decision(self):
        reason = "core-ai-bundle-not-on-the-iphone"
        self.assertIn(reason, render_dashboard.LIST_ONLY)
        self.assertIn(reason, v.KEEPS_LAST_NUMBER)

    def test_a_row_that_waits_for_its_file_keeps_its_last_number(self):
        row = "ios core-ai core-ai/qwen3-4b-gpu short-chat cooldown=300"
        with tempfile.TemporaryDirectory() as tmp:
            cells, runs = os.path.join(tmp, "x.cells"), os.path.join(tmp, "runs.csv")
            with open(render_dashboard.SUMMARY_CSV) as fh, open(runs, "w") as out:    # the rows of this file alone
                out.writelines(line for i, line in enumerate(fh) if not i or "core-ai/qwen3-4b-gpu" in line)
            for reason in (*v.KEEPS_LAST_NUMBER, "ple-bundle-needs-engine-patch"):
                with open(cells, "w") as fh:
                    fh.write(f"{row} exclude={reason}\n")
                got, *_ = render_dashboard.build(cells, v.DEFAULT_SCHEDULE, 14, datetime.date(2026, 12, 24), summary_csv=runs)
                measured = {c["device"] for c in got if c["status"] == "measured" and c["decode_tps"]}
                self.assertEqual("iPhone19,2" in measured, reason in v.KEEPS_LAST_NUMBER, reason)
                self.assertEqual(bool(measured), reason in v.KEEPS_LAST_NUMBER, reason)


class LinesOfANewerRelease(unittest.TestCase):
    """hold_eta.PhoneWeek.left_out, which is asked before such lines come into a phone's lists: a made-up phone with nights of six
    hours and an anchor phase of half an hour."""

    def left_out(self, needs, first=(), new=(), by_day=()):
        """The tags without a turn. `new`: the numbers of the lists that have not run in their present form."""
        row = hold_eta.launch_row("android", "llama.cpp", "o/m", "native-benchmark-1024x256", {})
        week = hold_eta.PhoneWeek.__new__(hold_eta.PhoneWeek)
        week.room, week.by_day, week.anchor = 6 * 3600, by_day, None
        week.runs = [hold_eta.Stage("matrix", f"m{n}.cells", f"list{n}", rows=[row]) for n in range(len(needs))]
        week.lengths = {"made": {r.key: [{f"{row.label}|1": row.runs - (n in new)}] for n, r in enumerate(week.runs)},
                        "passes": {r.key: [1] for r in week.runs}}
        with patch.object(hold_eta.Sitting, "start_length", lambda *a: 1800.0):
            return week.left_out(needs, first)

    def test_a_list_loses_its_turn(self):
        whole = 6 * 3600 - hold_eta.GATE_RESERVE_S - hold_eta.WEEK_FREE_S       # a night with this list alone
        self.assertEqual(self.left_out([whole] * 7), [])
        self.assertEqual(self.left_out([*[whole] * 3, whole + 1, *[whole] * 3]), ["list3"])
        self.assertEqual(self.left_out([whole] * 8), ["list7"])
        self.assertEqual(self.left_out([whole] * 8, first=[7]), ["list6"])
        # Sunday's hours count; those kept back are for what a night did not get to
        self.assertEqual(self.left_out([whole] * 8, by_day=[[6, 7 * 3600, False]]), [])
        self.assertEqual(self.left_out([whole] * 8, by_day=[[5, 7 * 3600, True]]), ["list7"])
        # a list that has not run as it runs now may take half as long again; the anchor phase is known
        most = 1800 + (whole - 1800) / hold_eta.NOT_RUN_YET
        self.assertEqual(self.left_out([whole, most], new=[1]), [])
        self.assertEqual(self.left_out([whole, most + 1], new=[1]), ["list1"])

    def test_the_present_form(self):
        """A run on record is of the present form when it made every launch, with as many replies as each makes now."""
        row = hold_eta.launch_row("android", "llama.cpp", "o/m", "short-chat", {})
        week, run = hold_eta.PhoneWeek.__new__(hold_eta.PhoneWeek), hold_eta.Stage("matrix", "m.cells", "m", rows=[row])
        run.replies = {row.label: hold_eta.Replies((120, 120, 120), 120, 2, 1)}
        for made, passes, so in (([{f"{row.label}|1": row.runs}], [2], True), ([{f"{row.label}|1": row.runs}], [1], False),
                                 ([{f"{row.label}|1": row.runs - 1}], [2], False), ([], [], False)):
            week.lengths = {"made": {run.key: made}, "passes": {run.key: passes}}
            self.assertEqual(week.ran_so(run), so, (made, passes))


if __name__ == "__main__":
    unittest.main()

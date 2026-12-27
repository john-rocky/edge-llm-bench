#!/usr/bin/env python3
"""A cell without a number has the same reason on every page, in plain words: a number whose row is not measured again keeps its place with the reason
beside it, a run that was set aside is named beside the older number, and an older version's number stands where the newest version has none. Offline, made-up records."""
import datetime
import csv
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "history_page"), HERE]
import build_summary  # noqa: E402
import coverage_table  # noqa: E402
import page  # noqa: E402
import reasons  # noqa: E402
import render_dashboard as dash  # noqa: E402
import render_dashboard_html  # noqa: E402
import render_leaderboard as board  # noqa: E402
import set_aside  # noqa: E402
import standings  # noqa: E402
import version_trigger  # noqa: E402

BIG = {"model_id": "litert-community/Qwen3-4B", "model_file": "qwen3_4b_mixed_int4.litertlm"}
CODE = "pixel8a-model-over-size-limit"
WORDS = "this list skips models of this size on this phone"


def row(device="Pixel 8a", runtime="litert-lm-gpu", speed=6.7, **extra):
    """One line of device-runs.csv."""
    return {**dict.fromkeys(build_summary.DEVICE_FIELDS, ""), "campaign": "results/raw/2026-12-05-fixture", "platform": "android", "timestamp": "2026-12-05T01:00:00Z",
            "runtime": runtime, "engine_version": "v0.21.0", "task": "short-chat", "decode_tps": str(speed), "prefill_tps": "100.0", "ttft_ms": "300", "prompt_tokens": "19",
            "gen_tokens": "100", "cold_run": "True", "device": device, **BIG, **extra}


class LeftOut(unittest.TestCase):
    def test_the_dashboards_list_says_which_rows_a_device_no_longer_runs(self):
        self.assertEqual(dash.left_out(row()), CODE)
        for other in (row("SM-S942Q"), row(model_file="another.litertlm"), row(model_id="litert-community/Qwen3-0.6B"), row(task="native-benchmark-1024x256"), row(platform="mac")):
            self.assertIsNone(dash.left_out(other))
        # two lines of one place: only what both leave out is left out
        cell = {"exclude": None, "exclude_on": {"p": "why"}, "context_tokens": "", "opts": {}}
        for second, want in (({**cell}, "why"), ({**cell, "exclude_on": {}}, None), ({**cell, "exclude_on": {}, "base_arm": "litert-lm-gpu", "opts": {"beside": "v0.20.0"}}, "why")):
            with patch.object(dash, "_left_out", lambda: ({("android", "litert-lm-gpu", BIG["model_id"], "short-chat"): [cell, second]}, {"Pixel 8a": {"p"}})):
                self.assertEqual(dash.left_out(row()), want)

    def test_a_line_that_only_the_list_skips_gives_no_remark(self):
        mac = {"platform": "mac", "model_id": "litert-community/Qwen4-35B-A3B", "model_file": "qwen4-35b-a3b.litertlm"}
        self.assertIsNone(dash.left_out(row("Mac16,9", "litert-lm", **mac)))
        mac = {"platform": "mac", "model_id": "org/a-model", "model_file": "a-model.litertlm"}
        cell = {"exclude": "not-measured-by-this-list", "exclude_on": {}, "context_tokens": "", "opts": {}}
        for lines, want in (([cell], None), ([cell, {**cell, "exclude": CODE}], None), ([{**cell, "exclude": CODE}], CODE)):
            with patch.object(dash, "_left_out", lambda: ({("mac", "litert-lm", mac["model_id"], "short-chat"): lines}, {})):
                self.assertEqual(dash.left_out(row("Mac16,9", "litert-lm", speed=10, **mac)), want)
        self.assertEqual({code for code in reasons.LIST_ONLY if "measured" in reasons.reason_text(code)}, set())     # beside a number "not measured" is wrong

    def test_a_number_from_before_stays_with_the_reason_beside_it(self):
        """Simulate a measured cell that a later list excludes on this phone."""
        rows = [row(), row("SM-S942Q", speed=20.5)]
        with patch.object(board, "load", lambda name: rows if name == "device-runs.csv" else []), patch.object(board, "structural_exclusions", lambda: {}), \
             patch.object(board, "beside_tags", lambda: ({}, {})):
            text = board.generate()
            with patch.object(dash, "_left_out", lambda: ({}, {})):
                plain = board.generate()
        ours, other = (next(line for line in text.splitlines() if speed in line) for speed in ("| 6.7", "| 20.5"))
        self.assertTrue(ours.endswith(f"| 2026-12-05 ({WORDS}) |"), ours)
        self.assertNotIn(WORDS, other)
        self.assertEqual(text.replace(f" ({WORDS})", ""), plain)                        # nothing else moves
        self.assertEqual(coverage_table.section(rows).count("Pixel 8a"), 1)
        point = self.point(rows[0])
        self.assertEqual([point[k] for k in ("decode_tps", "prefill_tps", "ttft_ms", "status")], [6.7, 100.0, 300.0, "measured"])
        self.assertEqual([words for words in standings.number_notes(point) if words], [WORDS])
        self.assertFalse(any(standings.number_notes(self.point(rows[1]))))

    def point(self, r):
        with patch.object(standings, "_runs", lambda *a: [{"decode_tps": 6.7, "gpu": None}]):
            return standings.make_point("2026-12-05-fixture", "v0.21.0", [{**r, "_build": "", "_sha256": "", "_unit": ""}])

    def test_a_cell_without_any_number_shows_the_reason_alone(self):
        said = []
        notes = type("Notes", (), {"mark": lambda self, words: said.append(words) or ""})()
        for device, alone in (("Pixel 8a", True), ("SM-S942Q", False)):
            point = {**self.point(row(device)), "decode_tps": None}
            page.cell({"last": []}, {"cells": {"LiteRT-LM": {"current": point}}, "processor": "GPU"}, "LiteRT-LM", "decode_tps", {}, notes, {})
            self.assertEqual(said.pop(), page.sentence(WORDS if alone else standings.why_empty(point, "decode_tps")))


class Words(unittest.TestCase):
    def test_every_reason_of_the_dashboards_list_has_plain_words(self):
        def of(name):
            return {why for c in dash.load_cells(os.path.join(dash.ROOT, name)) for why in (c["exclude"], *c["exclude_on"].values()) if why}
        codes = of(dash.DEFAULT_CELLS)
        self.assertGreater(len(codes), 4)
        # without its hyphens the name of a model or a count is no word: two more lists whose rows stand on a page
        codes |= {why for name in ("matrices/mac-weekly-v1.cells", "matrices/dashboard-uzu-v1-mac.cells") for why in of(name) if any(x.isdigit() or x.isupper() for x in why)}
        # a newer release brings these into the lists by itself, so its landing may not be the first time that a test reads them
        codes |= {version_trigger.NO_TIME, version_trigger.NO_FILE, version_trigger.NOT_NAMED}
        self.assertEqual({c for c in codes if c not in reasons.REASONS}, set())
        self.assertEqual(reasons.reason_text("a-code-of-its-own (exit 3)"), "a code of its own")
        self.assertEqual(reasons.reason_text("words as they are, 4-bit"), "words as they are, 4-bit")

    def test_the_dashboard_writes_words_and_explains_its_signs(self):
        cell = {"status": "excluded", "reason": CODE}
        self.assertEqual(dash.grid_text(cell), f"— ({WORDS})")
        self.assertIn(render_dashboard_html.esc(WORDS), render_dashboard_html.grid_entry(cell, 1)[1])
        with tempfile.TemporaryDirectory() as folder:
            cells, _ = dash.build(os.path.join(dash.ROOT, dash.DEFAULT_CELLS), os.path.join(dash.ROOT, dash.DEFAULT_SCHEDULE), 10, datetime.date(2026, 12, 24),
                                  summary_csv=os.path.join(folder, "none.csv"), raw_dirs=[folder])
        text = dash.render_md(cells, dash.DEFAULT_CELLS, 10, datetime.date(2026, 12, 24))
        self.assertEqual([code for code in reasons.REASONS if code in text], [])
        self.assertRegex(text, r"\| · \|")
        self.assertEqual(text.count("a cell with `·` alone has no row in the list"), 1)
        self.assertLess(text.index("`·` alone"), text.index("Reading rules:"))


class SetAside(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.raw = folder.name

    def record(self, sitting, place, day, runtime="litert-lm-gpu", version="v0.21.0", device=None):
        inside = os.path.join(self.raw, sitting, place)
        os.makedirs(inside, exist_ok=True)
        with open(os.path.join(inside, f"{runtime}-{version}.json"), "w", encoding="utf-8") as fh:
            json.dump({"runtime": runtime, "engineVersion": version, "task": "short-chat", "timestamp": f"{day}T10:00:00Z", "model": {"id": BIG["model_id"]}}, fh)
        if device:
            with open(os.path.join(self.raw, sitting, "SESSION.json"), "w", encoding="utf-8") as fh:
                json.dump({"device_identifier": device}, fh)

    def test_only_a_row_with_every_record_aside_counts(self):
        self.record("late", "flagged", "2026-12-17", device="SM-S942Q")
        self.record("late", "app-path-android", "2026-12-17", runtime="llama.cpp")       # where the summary reads
        self.record("both", "flagged", "2026-12-18", device="SM-S942Q")
        self.record("named", "cut-short", "2026-12-19")
        rows = [row("SM-S942Q", campaign="results/raw/both"), row("Pixel 11 Pro", campaign="results/raw/named", task="long-context-1024-gen256")]
        place = "litert-lm-gpu", BIG["model_id"], "short-chat"
        self.assertEqual(set_aside.whole_rows([self.raw], rows), {("SM-S942Q", *place): [("2026-12-17", "v0.21.0")], ("Pixel 11 Pro", *place): [("2026-12-19", "v0.21.0")]})
        self.assertEqual([r[4:] for r in set_aside.records(self.raw, "late")], [("flagged", "2026-12-17")])
        self.assertEqual(set_aside.records(self.raw, "gone"), [])

    def measured(self):
        """The one cell of the dashboard with a number, from one stored row of a Galaxy S26."""
        path = os.path.join(self.raw, "rows.csv")
        with open(path, "w", newline="", encoding="utf-8") as fh:
            table = csv.DictWriter(fh, build_summary.DEVICE_FIELDS, extrasaction="ignore")
            table.writeheader()
            table.writerow(row("SM-S942Q", speed=18.5))
        cells, _ = dash.build(os.path.join(dash.ROOT, dash.DEFAULT_CELLS), os.path.join(dash.ROOT, dash.DEFAULT_SCHEDULE), 10, datetime.date(2026, 12, 24),
                              summary_csv=path, raw_dirs=[self.raw])
        cell, = (c for c in cells if c["status"] == "measured")
        return cell

    def test_the_dashboard_names_the_newer_run_beside_the_older_number(self):
        self.record("early", "flagged", "2026-12-01", device="SM-S942Q")
        self.assertNotIn("set aside", dash.grid_text(self.measured()), "a run before the number's own says nothing")
        self.record("late", "flagged", "2026-12-17", device="SM-S942Q")
        cell, words = self.measured(), "(a newer run, of 2026-12-17, was set aside)"
        self.assertIn(words, dash.grid_text(cell))
        self.assertIn(words, render_dashboard_html.grid_entry(cell, 20)[1])


class TheGrid(unittest.TestCase):
    """A column for a device that a list holds, and only for it; a place without a record says why where the lists say it."""

    def test_columns_and_reasons_come_from_the_lists(self):
        with tempfile.TemporaryDirectory() as folder:
            def put(name, text):
                path = os.path.join(folder, name)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
                return path
            small = "android litert-lm litert-community/Qwen3-0.6B short-chat backend=cpu\n"
            cells = put("all.cells", small + "android llama.cpp Qwen/Qwen3-0.6B-GGUF short-chat\nios litert-lm litert-community/Qwen3-0.6B short-chat\nios mlx-swift mlx-community/Qwen3-0.6B-4bit short-chat\n")
            schedule = put("schedule.json", json.dumps({"cells": cells, "devices": {
                "night": {"platform": "android", "identifier": "Night", "display": "Night phone"},
                "lab": {"platform": "ddp", "identifier": "Lab", "display": "Lab phone", "cells": put("lab.cells", small)},
                "own": {"platform": "android", "identifier": "Own", "display": "Own phone", "auto": False, "own_rounds": True},
                "hand": {"platform": "iphone", "identifier": "Hand", "display": "Hand phone", "auto": False}}}))
            summary = os.path.join(folder, "device-runs.csv")
            with open(summary, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=build_summary.DEVICE_FIELDS)
                writer.writeheader()
                for device in ("Once", "Lab"):
                    writer.writerow(row(device, "litert-lm-cpu", model_id="litert-community/Qwen3-0.6B", model_file="qwen3.litertlm"))
                writer.writerow(row("Hand", "mlx-swift", platform="ios", model_id="mlx-community/Qwen3-0.6B-4bit", model_file="", cold_run="False"))
            out, _ = dash.build(cells, schedule, 30, datetime.date(2026, 12, 6), summary_csv=summary, raw_dirs=[])
            got = {(c["device"], c["model_id"]): (c["status"], c["reason"]) for c in out}
            self.assertEqual(got["Night", "Qwen/Qwen3-0.6B-GGUF"], ("missing", "in-a-list-that-starts-by-itself"))
            self.assertEqual(got["Lab", "litert-community/Qwen3-0.6B"], ("measured", ""))
            self.assertEqual(got["Lab", "Qwen/Qwen3-0.6B-GGUF"], ("missing", "not-in-this-devices-list"))
            self.assertEqual(got["Hand", "litert-community/Qwen3-0.6B"], ("missing", "phone-measured-only-when-free"))
            self.assertEqual(got["Own", "litert-community/Qwen3-0.6B"], ("missing", ""))
            self.assertEqual({c["device"] for c in dash.on_grid(out)}, {"Night", "Lab", "Own", "Hand"})
            self.assertEqual([(c["device"], c["status"]) for c in dash.measured_once(out)], [("Once", "measured")])
            for text in (dash.render_md(out, cells, 30, datetime.date(2026, 12, 6)),
                         render_dashboard_html.render(out, {}, "2026-12-06T00:00:00", 30, [], False, "")):
                self.assertIn(dash.ONCE_HEAD, text)
                self.assertIn("this phone is measured only when it is free; no date", text)
                self.assertIn("not measured: the lists scheduled for this device do not hold this row", text)
            page = dash.render_md(out, cells, 30, datetime.date(2026, 12, 6))
            self.assertNotIn("## Once", page)
            self.assertIn("not measured yet; it is in a list that starts by itself", page)


if __name__ == "__main__":
    unittest.main()

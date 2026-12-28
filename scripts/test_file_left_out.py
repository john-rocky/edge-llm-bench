#!/usr/bin/env python3
"""A phone can leave out one public file of a model."""
import csv
import datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import gaps
import remeasure
import render_dashboard as dash
from records import _cells
from test_empty_cells import row

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "android/ddp"))
import run_ddp  # noqa: E402

TODAY = datetime.date(2026, 12, 27)
DEVICE = "SM-S942Q"
DDP = "SM-S942U1 (DDP m1q-36)"
MODEL = "Qwen 3 1.7B"
GGUF = "mlboydaisuke/edge-llm-bench-files"
PURE = "Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf"
LITERT = "litert-community/Qwen3-1.7B"
LITERT_FILE = "Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm"
OLD = "a-faster-public-file-runs-on-this-phone"
UNTRIED = "another-file-of-this-model-runs-on-this-phone"
CELLS = "matrices/phone.cells"


class FileLeftOut(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.schedule = self.root / dash.DEFAULT_SCHEDULE
        self.summary = self.root / "results/summary/device-runs.csv"
        self.cells = self.root / CELLS
        for path in (self.schedule, self.summary, self.cells):
            path.parent.mkdir(parents=True, exist_ok=True)
        self.schedule.write_text(json.dumps({"cells": CELLS, "devices": {
            "s26": {"identifier": DEVICE, "display": "Galaxy S26", "platform": "android", "auto": False},
            "s26-ddp": {"identifier": DDP, "display": "Galaxy S26", "platform": "ddp", "ddp_id": "m1q-36", "cells": CELLS, "auto": False},
        }}))
        catalog = self.root / "android/ddp/devices.json"
        catalog.parent.mkdir(parents=True)
        catalog.write_text(Path(run_ddp.DEVICES).read_text())
        self.write_rows([])

    def write_rows(self, rows):
        with self.summary.open("w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=row().keys())
            writer.writeheader()
            writer.writerows(rows)

    def build(self, cells=None):
        out, _ = dash.build(self.cells, self.schedule, 10, TODAY, summary_csv=self.summary, raw_dirs=[], cells=cells)
        return out

    def test_file_only_exclusion_keeps_the_other_file_in_a_proposal(self):
        task = remeasure.FORCED_TASK
        table = [{"platform": "android", "processor": "CPU", "device": DEVICE, "model": MODEL, "cells": {}}]
        judge = Mock()
        judge.bits_apart.return_value = []
        excluded = remeasure.excluded_by(dash.load_schedule(self.schedule)["devices"])
        for reason in (OLD, UNTRIED, "pixel8a-model-over-size-limit", "did-not-run"):
            with self.subTest(reason=reason):
                lines = [
                    f"android litert-lm {LITERT} {task} backend=cpu file={LITERT_FILE}",
                    f"android llama.cpp unsloth/Qwen3-1.7B-GGUF {task} file=old-Q4_0.gguf exclude-on=s26:{reason}",
                    f"android llama.cpp {GGUF} {task} file={PURE}",
                ]
                slots = _cells(str(self.cells.with_name(reason)), CELLS, lines=lines)
                proposals = remeasure.new_pair_sittings({DEVICE: table}, [], judge, Mock(), slots, lambda _: 1, excluded)
                if reason in (OLD, UNTRIED):
                    self.assertEqual(len(proposals), 1)
                    self.assertIn(f"file={PURE}", proposals[0]["cells"][1])
                    self.assertNotIn("old-Q4_0.gguf", " ".join(proposals[0]["cells"]))
                else:
                    self.assertEqual(proposals, [])

    def two_repositories(self):
        self.cells.write_text(
            f"android llama.cpp {GGUF} short-chat file={PURE}\n"
            f"android litert-lm {LITERT} short-chat backend=cpu file={LITERT_FILE}\n")
        return row(DEVICE, "llama.cpp", model_id=GGUF, model_file=Path(PURE).name), row(
            DEVICE, "litert-lm-cpu", model_id=LITERT, model_file=LITERT_FILE)

    def test_dashboard_compares_two_repository_labels(self):
        self.write_rows(self.two_repositories())
        with patch.object(dash, "read_files", wraps=dash.read_files) as compare:
            measured = [c for c in self.build() if c["status"] == "measured"]
        self.assertEqual([c["model"] for c in measured], [MODEL, MODEL])       # the shared repository holds files of several models: a row goes by its file
        self.assertEqual([len(call.args[2]) for call in compare.call_args_list], [2])

    def test_gaps_looks_up_the_other_repository_by_model(self):
        first, _ = self.two_repositories()
        self.write_rows([first])
        found = gaps.Gaps(str(self.root), TODAY)
        why = found.place(DEVICE, "CPU", GGUF, "short-chat", "LiteRT-LM", [(GGUF, PURE)])
        self.assertTrue(why.startswith("not measured yet. Next:"), why)

    def ddp_excluded(self):
        runner_key = run_ddp.device_entry("m1q-36")["scheduleKey"]
        self.cells.write_text(
            f"android litert-lm {LITERT} short-chat backend=gpu file={LITERT_FILE} exclude-on={runner_key}:{OLD}\n")
        kept, skipped = run_ddp.select_cells(str(self.cells), "m1q-36", runner_key)
        self.assertEqual(kept, [])
        self.assertEqual([(key, why) for _, why, key in skipped], [(runner_key, OLD)])
        return row(DDP, "litert-lm-gpu", model_id=LITERT, model_file=LITERT_FILE)

    def test_dashboard_keeps_ddp_number_with_the_runners_reason(self):
        run = self.ddp_excluded()
        self.write_rows([run])
        with patch.object(dash, "ROOT", str(self.root)), patch.object(dash, "DEFAULT_CELLS", CELLS):
            dash._left_out.cache_clear()
            self.addCleanup(dash._left_out.cache_clear)
            self.assertEqual(dash.left_out(run), OLD)
            cell, = [c for c in self.build() if c["device"] == DDP]
        self.assertEqual(cell["status"], "measured")
        self.assertEqual(cell["decode_tps"], 6.7)
        self.assertIn(dash.reason_text(OLD), dash.grid_text(cell))

    def test_gaps_reads_the_ddp_runners_key(self):
        self.ddp_excluded()
        found = gaps.Gaps(str(self.root), TODAY)
        cell, = found.cells(str(self.cells))
        self.assertIn(DDP, cell["asked"])
        self.assertNotIn(DDP, cell["runs"])
        why = found.place(DDP, "GPU", MODEL, "short-chat", "LiteRT-LM", [(LITERT, LITERT_FILE)])
        self.assertIn(dash.reason_text(OLD), why.lower())


if __name__ == "__main__":
    unittest.main()

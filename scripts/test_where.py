#!/usr/bin/env python3
"""scripts/where_row.py (./bench where): a made-up schedule, lists and records in a temporary folder; then a slice of the public lists.
No device, no network.

  python3 scripts/test_where.py [-k name]
"""
import contextlib
import csv
import datetime
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
if __name__ == "__main__":
    from frozen_records import checkout
    checkout()

import where_row as where  # noqa: E402
import validate_cells  # noqa: E402

ROOT = Path(where.ROOT)
with open(ROOT / "results/summary/device-runs.csv", encoding="utf-8", newline="") as header:
    COLUMNS = list(dict.fromkeys([*next(csv.reader(header)), "session_rejected"]))
WEDNESDAY = datetime.date(2027, 1, 20)       # its week: Monday 18 to Sunday 24 January; the month's first Monday: the 4th

SCHEDULE = {
    "cells": "matrices/whole.cells",
    "slots": [{"at": "02:00", "device": "auto"}, {"at": "05:30", "device": "auto"}, {"at": "03:15", "device": "auto", "only": "one"}],
    "devices": {
        "one": {"platform": "android", "display": "Phone One", "identifier": "P-1", "cpu_mask": "f0",
                "split": [{"cells": "matrices/set-a.cells"}, {"cells": "matrices/set-b.cells"}],
                "extra_cells": [{"cells": "matrices/extra.cells"}, {"cells": "matrices/first.cells", "every_week": True}],
                "monthly": [{"cells": "matrices/long-phone.cells"}]},
        "desk": {"platform": "mac", "display": "Desk", "identifier": "D-1", "queue": {"lane": "desk", "mem_gb": 1}, "env": {"BENCH_EXTRA_CATALOG": "models/x.json"},
                 "parts": [{"cells": "matrices/desk.cells"}], "monthly": [{"cells": "matrices/long-desk.cells"}]},
        "hand": {"platform": "iphone", "display": "Phone Two", "identifier": "P-2", "auto": False},
        "away": {"platform": "iphone", "display": "Phone Three", "identifier": "P-3", "auto": False, "own_rounds": True},
        "lab": {"platform": "ddp", "display": "Phone One (DDP p1-36)", "identifier": "P-1U (DDP p1-36)",
                "cells": "matrices/lab.cells", "interval_days": 6}}}
ANCHOR = "android llama.cpp acme/Base-1B-GGUF short-chat anchor=1 runs=3 file=Base-1B-Q4_K_M.gguf\n"
LISTS = {
    "whole": "ios mlx-swift acme/Tiny-1B-4bit short-chat\n",
    "set-a": "# the first half\n" + ANCHOR + "\nandroid litert-lm acme/Tiny-1B short-chat backend=cpu file=Tiny-1B.litertlm\n"
             "android litert-lm acme/Tiny-1B short-chat backend=gpu file=Tiny-1B.litertlm exclude-on=one:file-over-this-device-limit-models-tracked-models-json\n",
    "set-b": ANCHOR + "android litert-lm acme/Tiny-1B long-context-1024-gen256 backend=cpu file=Tiny-1B.litertlm context-tokens=2048\n",
    "extra": "android llama.cpp acme/Tiny-1B-GGUF short-chat file=Tiny-1B-Q8_0.gguf\n"
             "android llama.cpp acme/Tiny-1B-GGUF short-chat file=Tiny-1B-Q4_0.gguf\n"
             "android llama.cpp acme/Tiny-1B-GGUF energy file=Tiny-1B-Q8_0.gguf manual=1\n",
    "first": "android llama.cpp acme/Tiny-1B-GGUF native-benchmark-1024x256 file=Tiny-1B-Q8_0.gguf\n",
    "long-phone": "android llama.cpp acme/Tiny-1B-GGUF long-context-8192-gen256 file=Tiny-1B-Q8_0.gguf\n",
    "desk": "mac mlx-swift acme/Tiny-1B-4bit short-chat\n",
    "long-desk": "mac mlx-swift acme/Tiny-1B-4bit long-context-8192-gen256\n",
    "lab": "android litert-lm acme/Tiny-1B short-chat backend=cpu file=Tiny-1B.litertlm\n",
    "dashboard-tracked-onchange-v1-mac": "\n\nmac mlx-swift acme/Small-2B-4bit short-chat\n"
                                         "mac mlx-swift acme/Lone-3B-4bit short-chat exclude=too-big\n",
}


class Where(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for name in ("results/summary", "matrices", "ops/dashboard-v1"):
            (self.root / name).mkdir(parents=True)
        (self.root / "ops/dashboard-v1/schedule.json").write_text(json.dumps(SCHEDULE))
        for name, text in LISTS.items():
            (self.root / f"matrices/{name}.cells").write_text(text)
        self.runs = []
        patch = mock.patch.object(where, "ROOT", str(self.root))
        patch.start()
        self.addCleanup(patch.stop)
        where.session_of.cache_clear()

    def measured(self, campaign, day, speeds, device="P-1", runtime="litert-lm-cpu", model="acme/Tiny-1B", file="acme_Tiny-1B_Tiny-1B.litertlm",
                 task="short-chat", platform="android", engine="v0.21.0", context="", cells=None, admitted=True, **more):
        """One session: a run for each speed; with `cells`, its SESSION.json as well."""
        for i, speed in enumerate(speeds):
            run = {**dict.fromkeys(COLUMNS, ""), "campaign": f"results/raw/{campaign}", "platform": platform, "timestamp": f"{day}T12:0{i}:00Z",
                   "source": f"results/raw/{campaign}/app-path-android/{runtime}_{task}_run{i}.json", "runtime": runtime, "engine_version": engine,
                   "model_id": model, "model_file": file, "task": task, "decode_tps": str(speed), "prefill_tps": str(10 * speed), "device": device,
                   "context_tokens": context, "quantization": "INT8", "cold_run": "True" if platform == "android" else "False", **more}
            self.runs.append(run)
        if cells:
            (self.root / f"results/raw/{campaign}").mkdir(parents=True)
            (self.root / f"results/raw/{campaign}/SESSION.json").write_text(json.dumps({"cells": cells, "admitted": admitted}))

    def ask(self, *words, today=WEDNESDAY):
        """-> (exit code, what it says)"""
        with open(self.root / "results/summary/device-runs.csv", "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, COLUMNS)
            writer.writeheader()
            writer.writerows(self.runs)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = where.main(list(words), today=today)
        return code, out.getvalue()

    def line(self, label, *words, **more):
        """What stands behind one label of the one row that fits."""
        code, text = self.ask(*words, **more)
        self.assertEqual((code, len(re.findall(r"^  Page ", text, re.M))), (0, 1), text)
        return "\n".join(re.sub(r"^ {12}", "", x) for x in re.search(rf"^  {label} +(.*(?:\n {{12}}.*)*)", text, re.M).group(1).split("\n"))

    CHAT = ("Tiny-1B", "Phone One", "litert-lm-cpu", "short-chat")

    def test_two_samplers(self):
        path = self.root / "matrices/sampler.cells"
        path.write_text("".join(f"mac litert-lm acme/Tiny-1B short-chat turns=chat sampler={pick}\n" for pick in ("file", "top1")))
        for stamp in ("+litert-file-sampler", "+litert-top1"):
            self.measured("sampler-mac", "2026-12-23", [100, 101, 102], device="D-1", runtime="litert-lm", platform="mac",
                          harness_stamp="app" + stamp)
        now = self.line("Now", "Desk", "Tiny-1B", "top1")
        self.assertIn("matrices/sampler.cells", now)
        text = subprocess.check_output(shlex.split(now.split(" > ")[0]), cwd=self.root, text=True)
        self.assertEqual(text, "mac litert-lm acme/Tiny-1B short-chat sampler=top1\n")

    def test_iphone_command_takes_both_halves(self):
        rows = "".join(f"ios litert-lm acme/Tiny-1B short-chat turns=chat drafter={mode}\n" for mode in ("off", "adaptive"))
        (self.root / "matrices/whole.cells").write_text(rows + "ios litert-lm acme/Tiny-1B short-chat\n")
        now = self.line("Now", "Phone Two", "Tiny-1B", "litert-lm-drafter-adaptive")
        text = subprocess.check_output(shlex.split(now.split(" > ")[0]), cwd=self.root, text=True)
        self.assertEqual(text, rows)

    def test_a_half_measured_again_alone_does_not_stand_for_the_pair(self):
        for day, halves in (("2027-01-11", {"off": 30, "on": 60}), ("2027-01-12", {"off": 90})):
            for half, speed in halves.items():
                self.measured(day + "-pair-mac", day, [speed] * 4, device="D-1", runtime="litert-lm-drafter-" + half, platform="mac")
        for half, speed in (("off", 30), ("on", 60)):
            number = self.line("Number", "Tiny-1B", "Desk", "litert-lm-drafter-" + half, "short-chat")
            self.assertIn(f"{speed}.0 tok/s decode", number)
            self.assertIn("11 January", number)

    def test_old_helper_halves_are_in_the_helper_table_for_every_question(self):
        self.measured("2027-01-12-new", "2027-01-12", [20, 21, 22])
        for task in ("short-chat", "long-context-1024-gen256", "short-chat-code-gen256"):
            for half in ("off", "on"):
                self.measured("2026-10-10-pair", "2026-10-10", [30] * 4, device="D-1", platform="mac",
                              runtime="litert-lm-drafter-" + half, task=task)
            with self.subTest(task=task):
                line = self.line("Page", "Tiny-1B", "Desk", "litert-lm-drafter-on", task)
                self.assertIn('under "With and without a helper model"', line)
                self.assertNotIn("weeks before the last run", line)
                self.assertNotIn("column", line)

    def test_a_small_clone(self):
        """docs/cloud-week.md leaves out results/, the README results/raw/. Each command that is printed, typed as it stands, brings what is missing."""
        def git(*args, cwd):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)
        self.measured("2027-01-12-new", "2027-01-12", [20, 21, 22])
        self.ask(*self.CHAT)  # writes the summary
        for run in self.runs:
            record = self.root / run["source"]
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text("{}")
        git("init", "-q", cwd=self.root)
        git("add", ".", cwd=self.root)
        git("commit", "-q", "-m", "x", cwd=self.root)
        small = self.root / "small"
        git("clone", "-q", "--sparse", str(self.root), str(small), cwd=self.root)
        git("sparse-checkout", "set", "--no-cone", "/*", "!/results/", cwd=small)

        def ask():
            with mock.patch.object(where, "ROOT", str(small)), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(out):
                return where.main(list(self.CHAT), today=WEDNESDAY), out.getvalue()
        code, text = ask()
        self.assertEqual((code, text), (2, "bench: this clone leaves out results/summary/device-runs.csv: run `git sparse-checkout add '/results/summary/'` first\n"))
        subprocess.run(text.split("`")[1], shell=True, cwd=small, check=True, capture_output=True)
        code, text = ask()
        self.assertEqual(code, 0, text)
        self.assertIn("This clone leaves them out: run `git sparse-checkout add '/results/raw/2027-01-12-new/'` first", text)
        subprocess.run(re.search("`(git .*?)`", text)[1], shell=True, cwd=small, check=True, capture_output=True)
        self.assertTrue((small / self.runs[0]["source"]).exists())
        self.assertNotIn("leaves them out", ask()[1])

    # ---- the number and its records

    def test_the_number_is_the_one_of_the_tables(self):
        self.measured("2027-01-05-old", "2027-01-05", [30, 31, 32])
        self.measured("2027-01-12-new", "2027-01-12", [5, 20, 22, 21], first_ever="")
        self.runs[3]["first_ever"] = "True"    # the launch that built the cache
        self.assertEqual(self.line("Number", *self.CHAT), "21.0 tok/s decode, 210 tok/s prompt, from 3 runs: Tuesday 12 January, LiteRT-LM v0.21.0")
        self.assertEqual(self.line("Records", *self.CHAT), "results/raw/2027-01-12-new/app-path-android/litert-lm-cpu_short-chat_run0.json\n"
                         "and 3 more in the same folder; 3 of its 4 runs count")
        self.assertEqual(self.line("Others", *self.CHAT), "1 other session since Tuesday 5 January")

    def test_an_estimate_stands_with_its_range_as_on_the_page(self):
        """LiteRT-LM's own prompt speed leaves the first output token out. Where nobody timed that step, the page prints an estimate below it."""
        self.measured("2027-01-12-new", "2027-01-12", [20, 21, 22], task="long-context-1024-gen256", context="2048", prompt_tokens="1000", gen_tokens="256")
        self.assertRegex(self.line("Number", "Tiny-1B", "Phone One", "litert-lm-cpu", "long-context-1024-gen256"),
                         r"^21\.0 tok/s decode, 20\d tok/s prompt \(estimate, at most 210\), from 3 runs: ")

    def test_a_session_that_failed_its_check_does_not_count(self):
        self.measured("2027-01-05-old", "2027-01-05", [30, 31, 32])
        self.measured("2027-01-12-new", "2027-01-12", [20, 21, 22], cells="matrices/set-a.cells", admitted=False)
        self.assertIn("31.0 tok/s decode", self.line("Number", *self.CHAT))
        self.runs = self.runs[3:]
        self.assertEqual(self.line("Number", *self.CHAT), "none that counts: the check before the run failed in every session (3 runs)")

    def test_a_session_that_does_not_count_in_a_clone_without_the_records(self):
        """There is no SESSION.json: the summary says it, for the number and for the next turn."""
        self.measured("2027-01-05-old", "2027-01-05", [30, 31, 32])
        self.measured("2027-01-19-dashboard-v1-one-a-android", "2027-01-19", [20, 21, 22], session_rejected="the first row was too slow")
        self.assertIn("31.0 tok/s decode", self.line("Number", *self.CHAT))
        self.assertIn("this week, by Sunday 24 January.", self.line("Next", *self.CHAT))
        self.runs = self.runs[3:]
        self.assertEqual(self.line("Number", *self.CHAT), "none that counts: the check before the run failed in every session (3 runs)")

    def test_a_row_without_a_valid_run_says_why(self):
        self.measured("2027-01-12-new", "2027-01-12", [20, 21], run_flags="timeout")
        self.assertRegex(self.line("Number", *self.CHAT), r"^none: .*timeout \(2 of 2 runs\).*; Tuesday 12 January, ")
        self.assertIn('line "Tiny-1B", column "LiteRT-LM"', self.line("Page", *self.CHAT))

    def test_the_newest_version_is_the_number_as_on_the_page(self):
        self.measured("2027-01-12-new", "2027-01-12", [20, 21, 22])
        self.measured("2027-01-13-older-version", "2027-01-13", [40, 41, 42], engine="v0.20.0")
        self.assertIn("21.0 tok/s decode", self.line("Number", *self.CHAT))
        self.assertEqual(self.line("Others", *self.CHAT), "1 other session since Wednesday 13 January")

    def test_a_task_without_a_table(self):
        self.measured("2027-01-12-new", "2027-01-12", [20, 21, 22])
        self.measured("2027-01-13-speech", "2027-01-13", [""], task="asr-rtf-x")
        words = ("Tiny-1B", "one", "asr-rtf-x")
        self.assertEqual(self.line("Number", *words), "the page has no table for asr-rtf-x; last measured on Wednesday 13 January")
        self.assertEqual(self.line("Page", *words), "nowhere: the page has no table for asr-rtf-x")

    # ---- the page

    def test_its_place_on_the_page(self):
        self.measured("2027-01-12-new", "2027-01-12", [20, 21, 22])
        self.assertEqual(self.line("Page", *self.CHAT), '`./bench page` writes it. Section "Phone One (P-1)", part "CPU", table "Short question", '
                         'line "Tiny-1B", column "LiteRT-LM"')
        self.assertIn("a page shows measured rows only", self.line("Page", "Tiny-1B", "Phone One", "long-context-1024-gen256"))

    def test_a_file_that_the_table_does_not_show(self):
        self.measured("2027-01-05-old", "2027-01-05", [30, 31, 32], file="acme_Tiny-1B_Tiny-1B-old.litertlm")
        self.measured("2027-01-12-new", "2027-01-12", [20, 21, 22])
        self.assertTrue(self.line("Page", "one", "Tiny-1B-old").endswith(
            'line "Tiny-1B", below the table at "commands, runs and earlier numbers", as another model file: the column "LiteRT-LM" shows Tiny-1B.litertlm'))
        self.assertIn("31.0 tok/s decode", self.line("Number", "one", "Tiny-1B-old"))

    def test_a_row_the_page_folds_away(self):
        self.measured("2026-11-10-old", "2026-11-10", [30, 31, 32], engine="v0.19.0")
        self.assertNotIn("weeks before the last run", self.line("Page", *self.CHAT))
        self.measured("2027-01-12-other", "2027-01-12", [20, 21, 22], model="acme/Other-2B", file="Other-2B.litertlm")
        self.assertIn('table "Short question", under "last measured more than 8 weeks before the last run", line "Tiny-1B"', self.line("Page", *self.CHAT))

    # ---- when it is measured next

    def test_this_week(self):
        self.measured("2027-01-12-new", "2027-01-12", [20, 21, 22], cells="matrices/set-a.cells")
        self.assertEqual(self.line("Next", *self.CHAT), "this week, by Sunday 24 January. The nights start at 03:15.\nList: matrices/set-a.cells, line 4")

    def test_a_replacement_list_has_its_turn_before_the_standing_one(self):
        end = WEDNESDAY + datetime.timedelta(days=1)
        first = {"cells": "matrices/short.cells", "tag": "short", "instead_of": ["set-a"]}
        (self.root / first["cells"]).write_text(LISTS["set-a"])
        block = {"until": f"{end}T00:00", "devices": {"one": {"set": ["set-b"], "first": [first]}}}
        (self.root / "ops/dashboard-v1/schedule.json").write_text(json.dumps(dict(SCHEDULE, for_now=block)))
        code, during = self.ask(*self.CHAT)
        self.assertEqual(code, 0)
        self.assertIn("standing schedule", during)
        self.assertLess(during.index("List: matrices/short.cells"), during.index("List: matrices/set-a.cells"))
        self.assertIn("matrices/set-a.cells", self.line("Next", *self.CHAT, today=end))
        self.assertNotIn("matrices/short.cells", self.ask(*self.CHAT, today=end)[1])

    def test_next_week_once_its_turn_was_there(self):
        self.measured("2027-01-19-week", "2027-01-19", [20, 21, 22], cells="/Users/USER/code/bench/matrices/set-a.cells")
        self.assertIn("in the week that begins on Monday 25 January; this week it was measured on Tuesday 19 January.", self.line("Next", *self.CHAT))

    def test_a_run_of_another_list_is_not_its_turn(self):
        self.measured("2027-01-19-dashboard-v1-one-x", "2027-01-19", [20, 21, 22], cells="matrices/other.cells")
        self.assertIn("this week, by Sunday 24 January.", self.line("Next", *self.CHAT))

    def test_a_session_that_failed_is_not_its_turn(self):
        self.measured("2027-01-19-week", "2027-01-19", [20, 21, 22], cells="matrices/set-a.cells", admitted=False)
        self.assertIn("this week, by Sunday 24 January.", self.line("Next", *self.CHAT))

    def test_a_clone_without_the_records_goes_by_the_name_of_the_session(self):
        self.measured("2027-01-19-dashboard-v1-one-a-android", "2027-01-19", [20, 21, 22])
        said = "in the week that begins on Monday 25 January; this week it was measured on Tuesday 19 January"
        self.assertIn(said + ". The nights", self.line("Next", *self.CHAT))
        with mock.patch.object(where, "left_out_records", return_value={"a record"}):
            self.assertIn(said + ", going by the name of that session: this clone leaves out which list it ran. The nights", self.line("Next", *self.CHAT))

    def test_a_list_the_nights_may_have_no_room_for(self):
        room = "what the nights have no room for is among the first of the next week"
        self.assertIn(room, self.line("Next", "Tiny-1B-Q8_0", "Phone One", "short-chat"))
        self.assertNotIn(room, self.line("Next", "Tiny-1B-Q8_0", "Phone One", "1024x256"))
        self.assertNotIn(room, self.line("Next", *self.CHAT))

    def test_once_a_month(self):
        words = ("Tiny-1B", "desk", "long-context-8192-gen256")
        self.assertRegex(self.line("Next", *words), r"^this month, by Sunday 31 January\. The nights start at 02:00 and 05:30 and put it into this Mac's queue")
        self.measured("2027-01-05-l", "2027-01-05", [50, 51], device="D-1", platform="mac", runtime="mlx-swift", model="acme/Tiny-1B-4bit", file="",
                      task="long-context-8192-gen256", cells="matrices/long-desk.cells")
        self.assertIn("in the month that begins on Monday 1 February; this month it was measured on Tuesday 5 January.", self.line("Next", *words))
        self.assertIn("once a month, when a person starts it: `python3 scripts/long_inputs.py`", self.line("Next", "Tiny-1B", "one", "long-context-8192-gen256"))

    def test_a_cloud_phone_and_a_device_measured_by_hand(self):
        self.measured("2027-01-17-lab", "2027-01-17", [20, 21], device="P-1U (DDP p1-36)")
        self.assertIn("from Saturday 23 January on, every 6 days, where the switch ddp_weekly is on", self.line("Next", "Tiny-1B", "DDP"))
        self.assertIn("by hand only (`./bench dashboard-job hand` runs its list)", self.line("Next", "Tiny-1B", "Phone Two"))
        self.assertIn("this device runs rounds of its own (`./bench cloud-week` on it)", self.line("Next", "Tiny-1B", "Phone Three"))

    def test_a_row_the_list_leaves_out(self):
        words = ("Tiny-1B", "one", "litert-lm-gpu")
        for label in ("Next", "Now"):
            self.assertIn("the model file is larger than the largest one that this phone loads", self.line(label, *words))

    def test_a_short_code_in_a_list_is_explained(self):
        self.assertIn("Core AI failed", where.left_out("hand", {"exclude": "invoke-fail-bd71203"}))
        self.assertIn("No driver", where.left_out("hand", {"exclude": "no-driver"}))

    def test_only_the_default_cloud_phones_get_a_week(self):
        (self.root / "matrices/ddp-weekly-v1.cells").write_text("android llama.cpp acme/Other short-chat file=Other.gguf\n")
        for device, weekly in (("Pixel 8a", False), ("Pixel 8a (DDP akita-35)", False), ("Pixel 9 (DDP tokay-35)", True)):
            self.runs.clear()
            self.measured("old", "2027-01-12", [20], device=device, runtime="llama.cpp", model="acme/Other", file="Other.gguf")
            said = self.line("Next", "Other")
            self.assertEqual("with the next week on cloud phones" in said, weekly, said)
            self.assertEqual("does not rent this phone" in said, not weekly, said)

    def test_followed_without_a_row_on_this_device(self):
        (self.root / "models").mkdir()
        model = {"name": "Little 2B", "id": "little-2b", "base": "acme/Little-2B"}
        (self.root / "models/tracked-models.json").write_text(json.dumps({"models": [model]}))
        for name in model.values():
            code, said = self.ask(name, "Phone One")
            self.assertEqual(code, 2)
            self.assertIn("Little 2B is followed but has not been measured on this device yet", said)
            self.assertIn("./bench track", said)
        self.assertIn("nearest names", self.ask("Littel-2B", "Phone One")[1])

    def test_a_line_is_of_its_own_file_and_context_size(self):
        self.assertIn("matrices/extra.cells, line 1", self.line("Next", "Tiny-1B-Q8_0", "one", "short-chat"))
        self.assertIn("matrices/extra.cells, line 2", self.line("Next", "Tiny-1B-Q4_0", "one", "short-chat"))
        self.measured("2027-01-12-long", "2027-01-12", [20, 21, 22], task="long-context-1024-gen256", context="4096")
        self.assertIn("no schedule runs this row", self.line("Next", "Tiny-1B", "one", "long-context-1024-gen256", "ctx4096"))
        self.assertIn("nobody has measured", self.line("Number", "Tiny-1B", "one", "long-context-1024-gen256", "ctx2048"))
        self.assertIn('No name here has "energy" in it.', self.ask("Tiny-1B", "one", "energy")[1])      # manual=1: no runner takes the line

    def test_a_line_that_measures_another_version_comes_after_the_rows_own(self):
        """Its own list says when the row's number is measured again, wherever that list stands in the schedule."""
        line = LISTS["set-a"].splitlines(keepends=True)[3]
        (self.root / "matrices/set-a.cells").write_text(line.replace("\n", " beside=v0.22.0\n"))
        (self.root / "matrices/set-b.cells").write_text(LISTS["set-b"] + line)
        self.assertTrue(self.line("Next", *self.CHAT).endswith("List: matrices/set-b.cells, line 3"))
        self.assertIn("sed -n 3p matrices/set-b.cells", self.line("Now", *self.CHAT))
        self.assertEqual(self.ask(*self.CHAT)[1].count("  Next "), 1)

    def test_the_row_every_sitting_starts_with(self):
        self.assertIn("Every sitting on this device starts with this row.\nList: matrices/set-a.cells, line 2", self.line("Next", "Base-1B", "one"))

    def test_a_row_no_schedule_runs(self):
        small = {"device": "D-1", "platform": "mac", "runtime": "mlx-swift", "file": ""}
        self.measured("2027-01-12-s", "2027-01-12", [40, 41], model="acme/Small-2B-4bit", **small)
        self.measured("2027-01-12-t", "2027-01-12", [40, 41], model="acme/Lone-3B-4bit", **small)
        said = self.line("Next", "Small-2B", "desk")
        self.assertIn("no schedule runs this row; a person starts it. It is due when its model enters the list and when a runtime's version changes.", said)
        self.assertIn("List: matrices/dashboard-tracked-onchange-v1-mac.cells, line 3", said)
        self.assertIn("No list runs it.", self.line("Next", "Lone-3B", "desk"))
        self.assertIn("./bench matrix", self.line("Now", "Lone-3B", "desk"))

    def test_a_mac_points_to_its_profile_or_the_guide(self):
        self.measured("2027-01-12-speed", "2027-01-12", [40, 41], model="litert-community/MiniCPM5-2B",
                      platform="mac", runtime="litert-lm", device="D-1", file="MiniCPM5-2B_int8.litertlm")
        words = ("MiniCPM5-2B", "Desk", "litert-lm", "gpu")
        guide = "skills/profile-litert-lm-system/SKILL.md"
        self.assertEqual(self.line("Why slow", *words), guide)
        self.assertNotIn("./bench profile", self.ask(*words)[1])

        def profile(campaign, device=None):
            path = self.root / "results/raw" / campaign / "profiles/PROFILE.md"
            path.parent.mkdir(parents=True)
            path.write_text("# Profile")
            if device:
                (path.parent.parent / "SESSION.json").write_text(json.dumps({"device": device}))
            return str(path.relative_to(self.root))

        profile("2027-01-16-minicpm5-2b-profile-android")
        profile("2027-01-15-minicpm5-2b-profile-mac", "D-2")
        profile("2027-01-14-minicpm5-2b-instruct-profile-mac")
        self.assertEqual(self.line("Why slow", *words), guide)
        stored = profile("2026-09-16-minicpm5-2b-profile-mac")
        self.assertEqual(self.line("Why slow", *words), stored)
        newest = profile("2027-01-12-speed")
        self.assertEqual(self.line("Why slow", *words), newest)

    # ---- the command

    def test_the_command_measures_this_row(self):
        for words, wanted, line in (
                (self.CHAT, "BENCH_CPU_MASK=f0 ./bench matrix /tmp/row.cells", "android litert-lm acme/Tiny-1B short-chat backend=cpu"),
                (("Tiny-1B", "desk", "short-chat"), "BENCH_EXTRA_CATALOG=models/x.json ./bench matrix /tmp/row.cells", "mac mlx-swift acme/Tiny-1B-4bit short-chat"),
                (("Tiny-1B", "Phone Two"), "BENCH_UDID=<the phone's id> ./bench matrix /tmp/row.cells", "ios mlx-swift acme/Tiny-1B-4bit short-chat"),
                (("Tiny-1B", "DDP"), "./bench matrix /tmp/row.cells --ddp p1-36 --dry-run", "android litert-lm acme/Tiny-1B short-chat")):
            with self.subTest(words):
                take, run = self.line("Now", *words).split("\n")[:2]
                self.assertEqual(run, wanted)
                self.assertTrue(take.endswith(" > /tmp/row.cells"))
                got = subprocess.run(take.rsplit(" > ", 1)[0].split(), cwd=self.root, capture_output=True, text=True).stdout
                self.assertTrue(got.startswith(line), got)
                self.assertEqual(got.count("\n"), 1)

    # ---- words

    def test_the_ways_to_name_a_row(self):
        self.measured("2027-01-12-new", "2027-01-12", [20, 21, 22])
        record = "results/raw/2027-01-12-new/app-path-android/litert-lm-cpu_short-chat_run1.json"
        self.assertIn("matrices/first.cells", self.line("Next", "Tiny-1B-Q8_0", "one", "1024"))
        for words in (self.CHAT, ("litert-lm", "cpu", "tiny", "1b", "P-1", "short-chat"), ("one", "Tiny-1B.litertlm", "CPU", "short"),
                      ("Phone One litert-lm-cpu acme/Tiny-1B Tiny-1B.litertlm short-chat",), (record,), (str(self.root / record),)):
            with self.subTest(words):
                self.assertIn("21.0 tok/s", self.line("Number", *words))

    def test_a_phone_at_hand_comes_before_the_cloud_phone_of_its_name(self):
        self.assertIn("set-a.cells", self.line("Next", *self.CHAT))
        self.assertIn("lab.cells", self.line("Next", *self.CHAT, "DDP"))

    def test_a_line_without_a_context_size_is_the_newest_runs(self):
        for context, day in (("2523", "2027-01-05"), ("2554", "2027-01-12")):
            self.measured(f"{day}-{context}", day, [50, 51], device="D-1", platform="mac", runtime="mlx-swift", model="acme/Tiny-1B-4bit", file="",
                          task="long-context-8192-gen256", context=context)
        words = ("Tiny-1B", "desk", "long-context-8192-gen256")
        self.assertIn("matrices/long-desk.cells", self.line("Next", *words, "ctx2554"))
        self.assertIn("no schedule runs this row", self.line("Next", *words, "ctx2523"))

    def test_words_that_fit_no_row(self):
        self.measured("2027-01-12-new", "2027-01-12", [20, 21], model="acme/Large-4B", file="Large-4B.litertlm", device="P-9")
        for words, said in (
                (("Tiny-1C", "one"), 'No name here has "Tiny-1C" in it. The nearest names: Tiny-1B'),
                (("Tiny-1B", "Phone", "Onne"), 'No name here has "Onne" in it. The nearest names: Phone One'),
                (("Tiny-1B", "one", "llama"), 'No name here has "llama" in it. The nearest names: llama.cpp'),
                (("Tiny-1B", "one", "mlx-swift"), "There is no row of mlx-swift for Tiny-1B one. For Tiny-1B one there is: litert-lm-cpu, litert-lm-gpu, llama.cpp"),
                (("Base-1B", "desk"), "There is no row of desk for Base-1B. For Base-1B there is: Phone One"),
                (("Tiny-4B", "one"), 'No name here has "Tiny-4B" in it. The nearest names: Tiny-1B'),     # 4B is in another model's name
                (("results/raw/x/y.json",), "results/summary/device-runs.csv holds no record results/raw/x/y.json. After a run of your own: "
                                            "python3 scripts/build_summary.py"),
                (("Zzzzzzzzzz", "one"), 'No name here has "Zzzzzzzzzz" in it. `cut'),
                (("--", "-"), "Say at least a model and a device")):
            with self.subTest(words):
                code, text = self.ask(*words)
                self.assertEqual(code, 2)
                self.assertTrue(text.startswith(said), text)

    def test_more_rows_than_can_be_told(self):
        for i in range(20):
            self.measured(f"2027-01-12-{i}", "2027-01-12", [20, 21], task=f"native-benchmark-{i + 1}x9")
        code, text = self.ask("Tiny-1B", "one", "litert-lm-cpu")
        self.assertEqual(code, 0)              # the two that the schedule runs are told, the others named
        self.assertEqual(len(re.findall("^  Next ", text, re.M)), 2)
        self.assertIn("20 more rows of these words, which no schedule runs:", text)
        self.assertIn("  ... and 8 more", text)
        code, text = self.ask("Tiny-1B")
        self.assertEqual(code, 2)
        self.assertRegex(text, r"^\d+ rows fit\. Add a word, or name one")
        name = re.search(r"\./bench where '(.*)'", text).group(1)
        self.assertEqual(self.ask(name)[0], 0)
        self.assertEqual(len(re.findall("^  Next ", self.ask("Tiny-1B", "one", "litert-lm-cpu", "--all")[1], re.M)), 22)


class Sample(unittest.TestCase):
    def test_the_temporary_schedule_uses_the_prior_week_and_skips_resting_lists(self):
        import dashboard_plan
        change = {"week": {"split": [{"cells": "old.cells"}]}, "rests": {"native-a-cpu": "already run"}}
        phone = {"split": [{"cells": "new.cells"}], "extra_cells": [{"cells": "native-a-cpu.cells"}]}
        schedule = {"devices": {"phone": phone}, "for_now": {"until": "2026-12-27T20:00", "devices": {"phone": change}}}
        active = dashboard_plan.standing_or_changed(schedule, datetime.datetime(2026, 12, 27, 19, 59))
        self.assertEqual([x["cells"] for x in dashboard_plan.plan_entries(active["devices"]["phone"])], ["old.cells"])

    def test_row_names_distinguish_two_files_of_one_model(self):
        rows = [where.Row("android", "Pixel 8a", "litert-lm-cpu", "org/Qwen3-0.6B", name,
                          "long-context-1024-gen256", 2048, "Pixel 8a") for name in ("one.litertlm", "two.litertlm")]
        self.assertNotEqual(rows[0].name, rows[1].name)

    def test_every_row_of_the_schedule_is_found_by_its_name(self):
        lists = where.Lists(str(ROOT))
        rows = where.load(str(ROOT), lists)
        live = [r for r in rows if r.lists]
        self.assertGreaterEqual(len(live), 10)
        names = {}
        for r in rows:
            names.setdefault(r.name.lower(), []).append(r)
        self.assertEqual({r.name.lower() for r in live if len(names[r.name.lower()]) > 1}, set())
        for row in live:
            self.assertEqual(where.find([row.name], rows, lists.keys), ([row], ""))
        page = where.Page(rows, lists)
        for row in live:
            text = where.describe(row, page, WEDNESDAY, lists)
            for label in ("Number", "Page", "Next", "Now"):
                self.assertIn(f"\n  {label} ", text)

    def test_the_line_of_each_command_is_a_valid_list(self):
        lists, texts, removes_turns = where.Lists(str(ROOT)), {}, set()
        for row in [r for r in where.load(str(ROOT), lists) if r.lists and not where.left_out(r.lists[0][0], r.lists[0][3])]:
            line = where.now_line(row, lists)
            taken = re.match(r"sed -n (?:(\d+)p|'(\d+)s/\[\[:space:\]\]turns=\[\^\[:space:\]\]\*//p') (\S+) > ", line)       # a line that takes turns loses the word
            self.assertTrue(taken, line)
            removes_turns.add(bool(taken[2]))
            number, path = int(taken[1] or taken[2]), taken[3]
            if path not in texts:
                texts[path] = (ROOT / path).read_text(encoding="utf-8").splitlines()
            text = texts[path][number - 1]
            platform, runtime, model_id, task, opts = validate_cells.parse_line(text.split("#")[0])
            self.assertEqual(bool(taken[2]), bool(opts.get("turns") and (opts.get("sampler") or opts.get("native-prompt"))))
            self.assertEqual((platform, where.arm_of(platform, runtime, opts), model_id, task), (row.platform, row.arm, row.model_id, row.task))

        self.assertEqual(removes_turns, {False, True})

    def test_it_is_quick_and_asks_no_network(self):
        code = ("import socket, sys, time\n"
                "def no(*a, **k): raise SystemExit('network')\n"
                "socket.socket.connect = socket.create_connection = no\n"
                "opened = []\n"
                "sys.addaudithook(lambda event, args: opened.append(1) if event == 'open' and 'results/raw' in str(args[0]) else None)\n"
                f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\nimport where_row as where\n"
                "rc = where.main(['Qwen3-0.6B', 'Galaxy S26', 'litert-lm-cpu'])\n"
                "print('files', len(opened), 'seconds', time.process_time())\nsys.exit(rc)\n")
        run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        files, seconds = re.search(r"files (\d+) seconds ([\d.]+)\n$", run.stdout).groups()
        self.assertEqual(int(files), 0)  # the sample holds no captures of this row
        self.assertLess(float(seconds), 60)     # of the processor: it did not hang

    def test_the_command_of_bench(self):
        run = subprocess.run([sys.executable, str(ROOT / "bench"), "where", "Qwen3-0.6B", "no-such-phone"], capture_output=True, text=True)
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn('No name here has "no-such-phone" in it.', run.stdout)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""In a clone made as the README says, without results/raw: `./bench page` and `./bench dashboard` give the numbers of the whole clone,
say what is missing and which command brings it, and every place without a number says why. The lists, the schedule and the followed
models are this repository's own; the records are made up. No device, no network.

  python3 scripts/test_own_place.py
"""
import collections
import contextlib
import csv
import datetime
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/history_page")]
import gaps  # noqa: E402
import render_dashboard  # noqa: E402

PARTS = ("bench", "scripts", "matrices", "ops", "models", "devices", "methodology", "android", "prompts/text")
WHOLE = "git sparse-checkout disable"
MAC, PHONE = "Mac16,9", "SM-S942Q"
TODAY = datetime.date.today()


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "protocol.file.allow=always", *args],
                          cwd=cwd, check=True, text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout


def bench(root, *args):
    run = subprocess.run([sys.executable, str(root / "bench"), *args], cwd=root, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert "Traceback" not in run.stderr, run.stderr
    return run


def record(root, campaign, number, speed, days_ago, cell, device, version="v9.9.9", **metrics):
    """One run of a row of the lists, as the runners write it."""
    folder = root / "results/raw" / campaign / "app-path"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{number}.json").write_text(json.dumps({
        "id": f"{campaign}-{number}", "timestamp": f"{TODAY - datetime.timedelta(days=days_ago)}T03:00:{number:02}Z", "runtime": cell["arm"], "task": cell["task"],
        "device": {"modelIdentifier": device, "systemName": "macOS" if device == MAC else "Android", "systemVersion": "26"},
        "model": {"id": cell["model_id"], "file": os.path.basename(cell["opts"].get("file") or ""), "sha256": "a" * 64},
        "engineVersion": version, "conditions": {"contextTokens": 2048, "engineCommand": "./made-up --fast"},
        "metrics": {"decodeTokensPerSecond": speed, "coldRun": device != MAC, **metrics}}))


def session(root, campaign, **fields):
    (root / "results/raw" / campaign / "SESSION.json").write_text(json.dumps(fields))


class OwnPlace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.full, cls.small = Path(temp.name).resolve() / "full", Path(temp.name).resolve() / "small"
        for name in filter(None, git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *PARTS, cwd=ROOT).split("\0")):
            if (ROOT / name).is_file():
                (cls.full / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / name, cls.full / name)
        standing = render_dashboard.load_cells(str(ROOT / render_dashboard.DEFAULT_CELLS))
        cls.mac, cls.phone = (next(c for c in standing if c["platform"] == platform and c["arm"] == arm and c["task"] == "short-chat" and not c["exclude"]
                                   and not c["exclude_on"]) for platform, arm in (("mac", "llama.cpp"), ("android", "llama.cpp")))
        # the made-up records hold 2,048 tokens, also where the list has just changed the row to that and its last number is an older one
        cls.mac, cls.phone = ({**c, "context_tokens": "2048", "context_on": {}} for c in (cls.mac, cls.phone))
        for number in range(3):
            record(cls.full, "2026-01-01-counts-mac", number, 43.21, 2, cls.mac, MAC)
            record(cls.full, "2026-01-02-rejected-mac", number, 98.76, 1, cls.mac, MAC)
            record(cls.full, "2026-01-01-phone-android", number, 21.43, 2, cls.phone, PHONE)
        session(cls.full, "2026-01-01-counts-mac", admitted=True)
        session(cls.full, "2026-01-02-rejected-mac", admitted=False, reason="the first row  ran\nslow")
        subprocess.run([sys.executable, str(cls.full / "scripts/build_summary.py")], check=True, stdout=subprocess.DEVNULL)
        git("init", "-q", "-b", "main", cwd=cls.full)
        git("add", "-A", cwd=cls.full)
        git("commit", "-q", "-m", "all", cwd=cls.full)
        git("clone", "-q", "--depth", "1", "--sparse", f"file://{cls.full}", str(cls.small), cwd=cls.full)
        git("sparse-checkout", "set", "--no-cone", "/*", "!/results/raw/", cwd=cls.small)
        assert not (cls.small / "results/raw").exists()
        for _ in range(2):      # both hold the day and how old a number is on it: where midnight lies between them, once more
            day = datetime.date.today()
            cls.page = {root: bench(root, "page") for root in (cls.full, cls.small)}
            cls.table = {root: bench(root, "dashboard") for root in (cls.full, cls.small)}
            if datetime.date.today() == day:
                break

    def html(self, root):
        return (root / ".dashboard/history/index.html").read_text(encoding="utf-8")

    def test_the_page_of_the_small_clone(self):
        run = self.page[self.small]
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertRegex(run.stdout, rf"\n9 of the runs come from results/summary/device-runs\.csv, .* missing are .*the whole replies.*{WHOLE}")
        page = self.html(self.small)
        for text in ("43.2", "21.4", "9 of the runs come from results/summary/device-runs.csv", WHOLE):
            self.assertIn(text, page)
        for text in ("98.8", "98.76", "--fast"):        # a session that does not count; a command that is not here
            self.assertNotIn(text, page)
        whole = self.html(self.full)
        self.assertIn("--fast", whole)
        self.assertNotIn("come from results/summary", whole + self.page[self.full].stdout)
        numbers = [re.findall(r'<td[^>]*>(?:<a href="#[^"]*">)?([\d.,]+)', text) for text in (page, whole)]
        self.assertEqual(*numbers)
        self.assertGreater(len(numbers[0]), 1)

    def test_runs_of_ones_own_stand_beside_the_others(self):
        root = self.small.parent / "own"
        shutil.copytree(self.small, root, symlinks=True)
        for number in range(3):
            record(root, "2026-01-03-mine-mac", number, 54.32, 0, self.mac, MAC)
        subprocess.run([sys.executable, str(root / "scripts/build_summary.py")], check=True, stdout=subprocess.DEVNULL)
        run = bench(root, "page")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("(12 runs, 2 devices", run.stdout)        # the summary has them as well now: none counts twice
        page = self.html(root)
        for text in ("54.3", "21.4", "--fast", "9 of the runs come from"):
            self.assertIn(text, page)
        self.assertNotIn("98.8", page)

    def test_a_run_against_an_older_version_gives_the_same_answer(self):
        """./bench regress ends in this command: the new runs are on the disk, those of the older version only in the summary."""
        name, told = "2026-01-04-new-version", {}
        for kind in ("full", "small"):
            root = self.small.parent / f"new-{kind}"
            shutil.copytree(getattr(self, kind), root, symlinks=True)
            for number in range(3):
                record(root, name, number, 10.5, 0, self.mac, MAC, version="v10.0.0")
            run = bench(root, "digest", "--subject", "llama.cpp", "--run", name, "--baseline", "engine:v9.9.9", "--version", "v10.0.0")
            self.assertIn(run.returncode, (0, 10), run.stderr)
            said = re.sub(r"^bench: .* \(\d+ s\)\n", "", run.stderr, flags=re.M)      # a slow computer hears how far the command is
            told[kind] = run.returncode, (root / ".dashboard/history/digest.txt").read_text(encoding="utf-8"), said
        self.assertEqual(told["full"], told["small"])
        for text in ("43.2 with v9.9.9", "10.5 tokens per second with v10.0.0"):
            self.assertIn(text, told["small"][1])

    def test_a_run_whose_records_are_left_out_is_not_judged(self):
        campaign = next(path.split("/")[2] for path in git("ls-files", "results/raw", cwd=self.small).splitlines())
        for more in ((), ("--subject", "llama.cpp", "--baseline", "engine:v9.9.9")):
            run = bench(self.small, "digest", "--run", campaign, *more)
            self.assertEqual((run.returncode, run.stdout), (2, ""), run.stderr)
            self.assertIn(f"git sparse-checkout add '/results/raw/{campaign}/'", run.stderr)

    def test_the_digest_says_it_too(self):
        run = bench(self.small, "digest")
        self.assertIn(run.returncode, (0, 10), run.stderr)
        self.assertIn(WHOLE, run.stdout)

    def test_the_table_is_the_same_in_both_clones(self):
        for root, run in self.table.items():
            self.assertEqual(run.returncode, 0, run.stderr)
        small, full = ((root / "DASHBOARD.md").read_text(encoding="utf-8") for root in (self.small, self.full))
        self.assertEqual(small, full)
        self.assertIn("| 43.2", small)
        self.assertRegex(small, r"^# Dashboard v1 — every list of .*, each on the devices it runs on\n")
        self.assertNotIn("98.8", small)
        for root in (self.small, self.full):
            subprocess.run([sys.executable, str(root / "scripts/render_dashboard_html.py")], check=True, stdout=subprocess.DEVNULL)
        history = [(root / ".dashboard/dashboard-v1-history.csv").read_text(encoding="utf-8") for root in (self.small, self.full)]
        self.assertEqual(*history)
        self.assertNotIn("98.76", history[0])

    def test_a_summary_that_does_not_say_which_sessions_count(self):
        root = self.small.parent / "old"
        shutil.copytree(self.small, root, symlinks=True)
        path = root / "results/summary/device-runs.csv"
        with path.open(encoding="utf-8", newline="") as fh:
            rows = [{k: v for k, v in row.items() if k != "session_rejected"} for row in csv.DictReader(fh)]
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, rows[0])
            writer.writeheader()
            writer.writerows(rows)
        for command in ("page", "dashboard"):
            shutil.rmtree(root / ".dashboard", ignore_errors=True)
            run = bench(root, command)
            self.assertEqual((run.returncode, WHOLE in run.stderr, (root / ".dashboard").exists()), (2, True, False), command)
        path.unlink()           # the clone of docs/cloud-week.md leaves the whole of results/ out
        for command in ("page", "dashboard"):
            self.assertEqual(bench(root, command).returncode, 2, command)

    def test_a_folder_of_somebody_else_without_records(self):
        with tempfile.TemporaryDirectory() as folder:
            run = bench(self.small, "page", "--results", folder)
        self.assertEqual(run.returncode, 2)
        self.assertIn("has no raw/ folder", run.stderr)

    # ------------------------------------------------------------ every gap says why

    def test_a_gap_of_the_page_says_why(self):
        """Another file of the model, a list with its next turn, no list; and where no list is known, no reason is made up."""
        import page
        row = {"platform": "mac", "device": MAC, "processor": "GPU", "model": "M 1B", "task": "short-chat", "cells": {}}
        asked = []

        class Said:
            def place(self, *key):
                asked.append(key)
                return "not measured yet. Next: this week."
        data = {"missing": [], "tables": {("mac", MAC, "GPU", "short-chat"): [row]}, "gaps": Said()}
        self.assertEqual(page.why_missing(data, row, "MLX"), "MLX: not measured yet. Next: this week.")
        self.assertEqual(asked, [(MAC, "GPU", "M 1B", "short-chat", "MLX", [])])
        self.assertEqual(page.why_missing({**data, "gaps": None}, row, "MLX"), "No run of MLX with this model and task could be used.")
        notes = page.Notes()        # the tables of a device
        self.assertEqual((page.cell(data, row, "MLX", "decode_tps", {}, notes, None), notes.found),
                         (("soft", "—<sup>1</sup>"), [("", "MLX: not measured yet. Next: this week.")]))
        data["tables"][("mac", MAC, "GPU", "short-chat")].append({**row, "cells": {"MLX": {}}})
        self.assertEqual(page.why_missing(data, row, "MLX"), "MLX: it ran another file of this model, which has a row of its own.")

    def test_a_session_that_does_not_count_changes_no_context(self):
        """context-was=: a row takes its new context with the first number of a session that counts. Here only the summary says which do."""
        rows = [r for r in render_dashboard.read_rows(str(self.full / "results/summary/device-runs.csv")) if r["campaign"].endswith("-counts-mac")]
        self.assertTrue(rows)
        opts = {"context-tokens": "4096", "context-was": "2048", "file": self.mac["opts"].get("file")}
        for rejected, want in (("", ("4096", {})), ("slow", ("2048", {}))):
            newer = [{**r, "context_tokens": "4096", "campaign": "results/raw/2026-01-03-newer-mac", "session_rejected": rejected} for r in rows]
            got = render_dashboard.context_of("mac", self.mac["arm"], self.mac["model_id"], self.mac["task"], opts, [*rows, *newer])
            self.assertEqual(got, want, rejected)

    def test_the_reasons_of_the_lists(self):
        """One place of every kind, taken from the lists as they are now."""
        found = gaps.Gaps(str(ROOT), TODAY)
        cells = found.cells(str(ROOT / render_dashboard.DEFAULT_CELLS))
        for cell in cells:      # a device keeps an old context size (context-was=) for the sake of its numbers, and here nobody has one
            cell["context_on"] = {}
        out, _ = render_dashboard.build("", str(ROOT / render_dashboard.DEFAULT_SCHEDULE), 10, TODAY, summary_csv=os.devnull, raw_dirs=[], cells=cells)
        missing = [c for c in out if c["status"] == "missing"]
        said = collections.Counter(re.split(r"[.:]", found.cell(c))[0] for c in missing)
        self.assertEqual(set(said), {"not measured yet"}, said)
        self.assertEqual(len(missing), sum(said.values()))
        by_hand = {dev["identifier"] for dev in found.lists.devices.values() if dev.get("auto") is False and not dev.get("own_rounds")}
        for cell in missing:
            why = found.cell(cell)
            self.assertEqual("by hand only" in why, cell["device"] in by_hand and "no schedule runs it" not in why, (cell["device"], why))
            self.assertNotIn(gaps.IN_NO_LIST, why, (cell["device"], cell["model_id"], cell["file"]))     # each of these rows comes from a list of its device
        # a record names a file inside the folder that the list names, and a line has a new context size that nobody ran yet
        key, entry, _ = next(x for x in found.lists.scheduled() if found.lists.devices[x[0]]["identifier"] == MAC)
        row = gaps.where.Row("mac", MAC, "onnxruntime-genai-cpu", "org/M-ONNX", "genai_config.json", "short-chat", "4096", "Mac")
        row.lists = [(key, entry, 1, {"file": "cpu/int4", "context-tokens": "4096", "context-was": "2048"})]
        found.of_arm[MAC, row.arm, row.model_id, row.task] = [row]
        place = {"platform": "mac", "device": MAC, "device_display": "Mac", "arm": row.arm, "model_id": row.model_id, "task": row.task}
        for file, context, asked in (("cpu/int4", "4096", True), ("cpu/int4", "2048", True), ("cpu/int8", "4096", False), ("cpu/int4", "8192", False)):
            why = found.cell({**place, "file": file, "context_tokens": context})
            self.assertEqual(gaps.IN_NO_LIST not in why, asked, (file, context, why))
        # what somebody measured is no gap of the lists
        row = gaps.where.Row("mac", MAC, "llama.cpp", "org/M-1B-GGUF", "m.gguf", "short-chat", "", "Mac")
        found.of_column[MAC, "GPU", "M", "short-chat", "llama.cpp"] = [row]
        self.assertIn("no list of this repository asks", found.place(MAC, "GPU", "M", "short-chat", "llama.cpp", []))
        row.runs = [{"decode_tps": ""}]
        self.assertIsNone(found.place(MAC, "GPU", "M", "short-chat", "llama.cpp", []))
        # a runtime without a public file of a followed model, by the list of the followed models
        for model in json.loads((ROOT / "models/tracked-models.json").read_text(encoding="utf-8"))["models"]:
            for file in model["files"]:
                sets = [per for name, per in model["sets"].items() if name == file.get("set")]
                if sets and isinstance(sets[0].get("llama.cpp"), dict) and "missing" in sets[0]["llama.cpp"] and file["runtime"] == "litert-lm":
                    self.assertRegex(found.no_file("llama.cpp", [(file["repo"], file.get("file") or "")]) or "", "^there is no public file of this model for llama.cpp", file)
                    return
        self.fail("no followed model without a llama.cpp file")

    def test_a_model_with_rows_is_in_no_list_of_models_without(self):
        """Without a set for every runtime a model is in no list for a new version, and can have rows of its own in a weekly list."""
        found = gaps.Gaps(str(ROOT), TODAY)
        why = "no public files with the same bits for every runtime"
        names = found.without_rows(MAC)[why]
        self.assertNotIn(why, found.without_rows(MAC, names))
        self.assertEqual(found.without_rows(MAC, names[1:])[why], names[:1])
        for section in re.split(r"^## ", (self.small / "DASHBOARD.md").read_text(encoding="utf-8"), flags=re.M)[1:]:
            rows = {re.split(r"\*\*|, ", line)[1] for line in section.splitlines() if line.startswith("| **")}
            absent = {name for text in re.findall(r"^- \*\*In no list: no public files .*?\*\* (.*)\.$", section, re.M) for name in text.split("; ")}
            self.assertEqual(rows & absent, set(), section.splitlines()[0])

    def test_a_list_that_is_not_there_ends_nothing(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "ops/dashboard-v1").mkdir(parents=True)
            (Path(root) / "ops/dashboard-v1/schedule.json").write_text(json.dumps(
                {"cells": "matrices/gone.cells", "devices": {"m": {"identifier": MAC, "platform": "mac"}}}))
            said = io.StringIO()
            with contextlib.redirect_stderr(said):
                lists = gaps.where.Lists(root)
                self.assertEqual([*lists.scheduled(), *lists.scheduled()], [])
            self.assertEqual(said.getvalue().count("matrices/gone.cells"), 1)

    def test_no_place_of_the_table_is_empty_without_a_reason(self):
        text = (self.small / "DASHBOARD.md").read_text(encoding="utf-8")
        for grid in re.split(r"^### ", text, flags=re.M)[1:]:
            grid = grid.split("<details>")[0]
            given = set(re.findall(r"^\[(\d+)\] \S", grid, re.M))
            for line in (x for x in grid.splitlines() if x.startswith("| **")):
                for place in re.split(r" \| |<br>", line)[1:]:
                    if "·" == place[:1] or "not yet measured" in place:
                        self.assertRegex(place, r"\[\d+\]", line)
                        self.assertIn(re.search(r"\[(\d+)\]", place).group(1), given)
        for cell in json.loads((self.small / ".dashboard/dashboard-v1.json").read_text())["cells"]:
            if cell["status"] in ("missing", "excluded"):
                self.assertTrue(cell["reason"], cell)
        for words in ("Next: this week, by ", "No schedule runs it. A person starts it", "There is no public file of this model for ",
                      "This runtime runs another file or context size of the model: it has a row of its own"):
            self.assertIn(words.lower(), text.lower())

    def test_a_row_that_waits_for_a_newer_program_says_so(self):
        line = "mac litert-lm m/B native-benchmark-1024x256 runs=4 native-prompt=text"
        opts = {"runs": "4", "native-prompt": "text"}
        row = gaps.where.Row("mac", MAC, "litert-lm", "m/B", "", "native-benchmark-1024x256", "", "Mac", text=True)     # as the page makes it
        row.lists = [("m", {}, 1, opts)]
        self.assertEqual(row.runtime, "LiteRT-LM")
        with tempfile.TemporaryDirectory() as root, unittest.mock.patch.object(gaps.where, "turn", return_value="this week"):
            of = gaps.Gaps.__new__(gaps.Gaps)
            of.root, of.today, of.lists, of.changes = root, datetime.date(2099, 1, 4), None, set()
            self.assertEqual(of.next_turn(row), "not measured yet. Next: this week")
            folder = Path(root, "results/raw/2099-01-02-dashboard-v1-m-k-mac")
            folder.mkdir(parents=True)
            entry = gaps.not_run.entry(line, "c", gaps.not_run.TOO_OLD, "x")
            (folder / "SESSION.json").write_text(json.dumps({"not_run": [entry]}))
            old = ("not measured yet: on 2 January the program on this device did not know an option of the row "
                   "(native-prompt=text). A newer program measures it")
            self.assertEqual(of.next_turn(row), old)
            other, out = ("m", {}, 1, {**opts, "turns": "chat"}), ("m", {}, 1, {**opts, "exclude": "by-hand"})
            for lists, said in (([other, ("m", {}, 1, opts)], old), ([out, other, ("m", {}, 1, opts)], old),       # in two lists, one of which ran
                                ([other], "not measured yet. Next: this week"), ([out, other], "not measured yet. Next: this week"),
                                ([("m", {}, 1, {"runs": "4"})], "not measured yet. Next: this week")):
                row.lists = lists
                self.assertEqual(of.next_turn(row), said, lists)
            row.lists = [("m", {}, 1, opts)]
            row.arm = "llama.cpp"
            self.assertEqual(of.next_turn(row), "not measured yet. Next: this week")

    def test_the_text_rows_of_the_lists_say_that_they_wait_for_a_newer_program(self):
        """Every row of the committed Mac lists that asks for a text, as the page has it, after a run of any of its lists that left it out."""
        today, rows = datetime.date(2099, 1, 4), []
        of = gaps.Gaps(str(ROOT), today)
        for row in {id(r): r for found in of.of_arm.values() for r in found}.values():
            rows += [(row, x) for x in row.lists if row.platform == "mac" and x[3].get("native-prompt") and not gaps.where.left_out(x[0], x[3])]
        self.assertTrue(rows)
        texts = {text.split("#")[0].strip() for path in (ROOT / "matrices").rglob("*.cells") for text in path.read_text(encoding="utf-8").splitlines()
                 if text.startswith("mac litert-lm ") and "native-prompt=text" in text}
        for row, (key, _, _, opts) in rows:
            line = next(text for text in texts if gaps.parse_line(text)[2:] == (row.model_id, row.task, opts))
            with tempfile.TemporaryDirectory() as root:
                folder = Path(root, f"results/raw/2099-01-02-dashboard-v1-{key}-k-mac")
                folder.mkdir(parents=True)
                (folder / "SESSION.json").write_text(json.dumps({"not_run": [gaps.not_run.entry(line, "c", gaps.not_run.TOO_OLD, "x")]}))
                of.root = root
                self.assertIn("on 2 January the program on this device did not know an option of the row", of.next_turn(row), line)

    def test_a_row_with_first_runs_only_says_so(self):
        """A Mac's number is that of a later run: launches of one run each leave the place without one, and their records have one."""
        rows = [{**r, "cold_run": "True"} for r in render_dashboard.read_rows(str(self.full / "results/summary/device-runs.csv")) if r["campaign"].endswith("-counts-mac")]
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "device-runs.csv")
            with open(path, "w", newline="", encoding="utf-8") as fh:
                out = csv.DictWriter(fh, rows[0])
                out.writeheader()
                out.writerows(rows)
            cells, _ = render_dashboard.build("", str(ROOT / render_dashboard.DEFAULT_SCHEDULE), 10, TODAY, summary_csv=path, raw_dirs=[], cells=[self.mac])
        cell = next(c for c in cells if c["device"] == MAC)
        self.assertEqual((cell["status"], cell["decode_tps"]), ("no-decode", None))
        self.assertIn("only a first run after a start gave a number", render_dashboard.grid_text(cell))

    def test_every_followed_model_is_named_for_every_device(self):
        """A row in a table, or its name with the reason."""
        text = (self.small / "DASHBOARD.md").read_text(encoding="utf-8")
        models = [m["name"] for m in json.loads((ROOT / "models/tracked-models.json").read_text())["models"]]
        followed = {name for path in Path(ROOT / "matrices").glob("dashboard-tracked-onchange-v1-*.cells") for name, _ in gaps.headings(path)[1]}
        self.assertGreater(len(models), 30)
        # A phone whose results are not published here appears only after a run of your own.
        self.assertNotIn("`Pixel 8a`, ", text)
        root = self.small.parent / "local-phone"
        shutil.copytree(self.small, root, symlinks=True)
        record(root, "2026-01-03-mine-android", 0, 25.0, 0, self.phone, "Pixel 8a")
        subprocess.run([sys.executable, str(root / "scripts/build_summary.py")], check=True, stdout=subprocess.DEVNULL)
        run = bench(root, "dashboard")
        self.assertEqual(run.returncode, 0, run.stderr)
        text = (root / "DASHBOARD.md").read_text(encoding="utf-8")
        for ident in (MAC, PHONE, "Pixel 8a", "iPhone19,2"):
            self.assertIn(f"`{ident}`, ", text)
            part = text.split(f"`{ident}`, ", 1)[1].split("\n## ")[0]
            gone = [name for name in models if name not in part]
            self.assertEqual([n for n in gone if any(f.startswith(n) for f in followed)], [], ident)

    def test_what_is_not_in_the_table_is_said(self):
        printed = self.table[self.small].stdout
        own = [line for line in printed.splitlines() if line and not line.startswith("$ ")]      # ./bench names the program it starts
        self.assertRegex(own[-1], r"^wrote DASHBOARD\.md and .* device-cells.*; every other one says why$")
        self.assertNotIn("Not in this table", printed)      # the made-up runs are all rows of the lists
        one = bench(self.small, "dashboard", "--cells", "matrices/dashboard-longctx-v1.cells") if (ROOT / "matrices/dashboard-longctx-v1.cells").is_file() else None
        if one:
            self.assertRegex(one.stdout, r"Not in this table: \d+ measured rows that --cells does not name\. \./bench page shows every row")

    def test_the_standing_rows_did_not_move(self):
        """The rows of the standing list are read as before, and no list of the schedule is left out."""
        found = gaps.Gaps(str(ROOT), TODAY)
        standing = str(ROOT / render_dashboard.DEFAULT_CELLS)
        cells = found.cells(standing)
        old = render_dashboard.load_cells(standing)
        self.assertEqual([gaps.key_of(c) for c in cells[:len(old)]], [gaps.key_of(c) for c in old])
        self.assertEqual({c["more"] for c in cells[:len(old)]}, {False})
        keys = collections.Counter(gaps.key_of(c) for c in cells)
        self.assertEqual([k for k, n in keys.items() if n > 1], [])
        for key in found.lists.devices:
            for entry in found.lists.entries(key):
                asked = {gaps.key_of(c) for c in cells if found.lists.devices[key]["identifier"] in c["asked"]}
                self.assertLessEqual({gaps.key_of(c) for c in render_dashboard.load_cells(str(ROOT / entry["cells"]))}, asked, entry["cells"])


if __name__ == "__main__":
    unittest.main()

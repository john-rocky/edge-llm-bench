#!/usr/bin/env python3
"""scripts/form_trial.py on a small repository of its own: which two forms a trial holds, what it costs, how it is started, and what its
answer writes. Every speed here is made up. Run: python3 scripts/test_form_trial.py"""
import collections
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fastest_forms  # noqa: E402
import form_trial as ft  # noqa: E402

Due = collections.namedtuple("Due", "day place what kind words next")
LLAMA = "github:ggml-org/llama.cpp"
TRIED = "2026-12-03 results/trials/2026-12-03-t"
LISTS = {
    "matrices/a.cells": """
android llama.cpp org/Tiny-1B-GGUF long-context-1024-gen256 file=Tiny-1B-Q4_K_M.gguf context-tokens=2048
android llama.cpp org/Tiny-1B-GGUF short-chat file=Tiny-1B-Q4_K_M.gguf   # a note
android llama.cpp org/Mid-2B-GGUF long-context-1024-gen256 cooldown=300 file=Mid-2B-Q4_K_M.gguf context-tokens=2048 exclude-on=other:too-big
android llama.cpp org/Mid-2B-GGUF short-chat cooldown=300 file=Mid-2B-Q4_K_M.gguf exclude-on=other:too-big
android llama.cpp org/Big-9B-GGUF long-context-1024-gen256 file=Big-9B-Q4_K_M.gguf context-tokens=2048
android llama.cpp org/Big-9B-GGUF short-chat file=Big-9B-Q4_K_M.gguf
android llama.cpp org/Tiny-1B-GGUF native-benchmark-1024x256 backend=gpu engine-build=b100-snapdragon file=Tiny-1B-Q4_K_M.gguf
android llama.cpp org/Tiny-1B-GGUF short-chat backend=gpu engine-build=b100-snapdragon file=Tiny-1B-Q4_K_M.gguf
android llama.cpp org/Mid-2B-GGUF short-chat cooldown=300 backend=gpu engine-build=b100-snapdragon file=Mid-2B-Q4_K_M.gguf
android litert-lm org/Tiny-1B short-chat backend=gpu engine-build=v1.0.0-pregpu file=Tiny-1B.litertlm
android litert-lm org/Mid-2B short-chat backend=gpu engine-build=v1.0.0-pregpu file=Mid-2B.litertlm
""",
    "matrices/shared.cells": "android llama.cpp org/Tiny-1B-GGUF native-benchmark-1024x256 file=Tiny-1B-Q4_K_M.gguf engine-build=b100-snapdragon\n",
    "matrices/ios.cells": "ios llama.cpp org/Tiny-1B-GGUF/Q4_K_M short-chat context-tokens=2048\n",
    "matrices/mac.cells": "mac mlx-swift org/Tiny-1B-4bit short-chat context-tokens=2048\n",
}
SCHEDULE = {"cells": "matrices/a.cells", "anchors": "matrices/anchors.cells", "devices": {
    "phone": {"platform": "android", "display": "Phone", "extra_cells": [{"cells": "matrices/a.cells"}, {"cells": "matrices/shared.cells"}]},
    "other": {"platform": "android", "display": "Other", "extra_cells": [{"cells": "matrices/shared.cells"}]},
    "iphone": {"platform": "iphone", "display": "iPhone", "cells": "matrices/ios.cells"},
    "mac": {"platform": "mac", "display": "Mac", "cells": "matrices/mac.cells"}}}
PINS = {"android_pins": {"llama.cpp": "b100", "litert-lm": "v1.0.0"},
        "llama.cpp": {"b100": {}, "b100-snapdragon": {}, "b200": {}, "b200-snapdragon": {}}, "litert-lm": {"v1.0.0": {}, "v1.0.0-pregpu": {}}}
PHONES = {"estimate": {"scheduleKey": "other", "speeds": {"llama.cpp": [100, 10]}},
          "lab-1": {"scheduleKey": "phone", "speeds": {"llama.cpp": [200, 20], "llama.cpp-gpu": [400, 20], "litert-lm-gpu": [400, 20]}}}


def line(name, **more):
    x = dict.fromkeys(fastest_forms.COLUMNS, "-")
    x.update(id=name, platform="android", devices="Phone", processor="CPU", runtime="llama.cpp", status="fastest", form="the general file of b100",
             proof="default, nothing else known", found="Nothing else is known", source="https://example.org/a", joins="replaces", release="b100", since="always",
             checked_on="2026-12-01", watch=LLAMA)
    for kind in getattr(fastest_forms, "TRIED", ()):
        x[kind] = "not tried" if x["status"] == "fastest" and not (kind == "tried_threads" and more.get("processor", "CPU") != "CPU") else "-"
    x.update(more)
    if x["status"] != "fastest":
        x.update({k: "-" for k in getattr(fastest_forms, "TRIED", ())})
    return x


SNAP = " | ".join(f"android llama.cpp org/Tiny-1B-GGUF short-chat file=Tiny-1B-Q4_K_M.gguf{more}" for more in ("", " engine-build=b100-snapdragon"))
ROWS = [
    line("cpu"),
    line("cpu-snapdragon", status="open", form="the Snapdragon file of b100", since="-", release="-", shows="engine_version~snapdragon", trial=SNAP, proof="not measured"),
    line("cpu-file", status="open", form="an own file", since="-", release="-", joins="adds, another file", shows="model_file~q4_0", proof="not measured",
         trial="android llama.cpp other/files short-chat file=Tiny/Tiny-1B-Q4_0.gguf | android llama.cpp org/Tiny-1B-GGUF short-chat file=Tiny-1B-Q4_K_M.gguf"),
    line("cpu-threads", status="open", form="6 threads", since="-", release="-", proof="not measured", trial="by hand: 4 and 6 threads in turns"),
    line("cpu-old", status="not taken", form="an old form", since="-", release="-", joins="-", proof="measured in turns", source="results/trials/x"),
    line("gpu", processor="GPU", form="the Snapdragon file of b100", shows="engine_version~snapdragon"),
    line("litert", processor="GPU", runtime="litert-lm", release="v1.0.0", form="v1.0.0"),
    line("ios", platform="ios", devices="iPhone", processor="GPU"),
    line("mac", platform="mac", devices="Mac", processor="GPU", runtime="mlx-swift", release="1.0"),
    line("windows", platform="windows", devices="all", trial="by hand: both files in turns"),
]


def release(tag, place=LLAMA):
    return Due("2026-12-02", place, tag, "release", f"{tag} is out", "a trial")


class Repository(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for path, text in {**LISTS, "ops/dashboard-v1/schedule.json": json.dumps(SCHEDULE), "android/engine-pins.json": json.dumps(PINS),
                           "android/ddp/devices.json": json.dumps(PHONES), "models/tracked-models.json": json.dumps(
                               {"models": [{"files": [{"file": f, "bytes": b} for f, b in
                                                      (("Tiny-1B-Q4_K_M.gguf", 10**9), ("Mid-2B-Q4_K_M.gguf", 2 * 10**9), ("Big-9B-Q4_K_M.gguf", 9 * 10**9))]}]}),
                           "results/trials/x/README.md": "x\n"}.items():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text)
        self.table = self.root / fastest_forms.TABLE
        self.table.parent.mkdir()
        self.write(ROWS)
        self.due, self.unknown = {}, []
        for p in (patch.object(ft, "PIECE", 10**6),      # one piece; the class Pieces has the real length
                  patch.dict(os.environ, {"BENCH_FORM_TRIALS": str(self.root / "trials")}),
                  patch.dict(sys.modules, {"check_again": types.SimpleNamespace(look=lambda root: types.SimpleNamespace(due=self.due, unknown=self.unknown))})):
            p.start()
            self.addCleanup(p.stop)

    def write(self, rows):
        self.table.write_text("# a comment\n" + "\n".join("\t".join(r) for r in [fastest_forms.COLUMNS, *([x[c] for c in fastest_forms.COLUMNS] for x in rows)]) + "\n")

    def plan(self, *rows, **more):
        *out, self.not_seen = ft.plan(self.root, rows, **more)
        return tuple(out)

    def cells(self, name):
        return (self.root / "trials" / name / "compare.cells").read_text().splitlines()

    def read(self):
        return ft.raw_rows(self.table.read_text())


class Plan(Repository):
    def test_a_new_release(self):
        """The smallest model and the middle one, both tasks, each row beside itself in the new release."""
        self.due = {"cpu": [release("b200")]}
        made, no, had = self.plan()
        self.assertEqual((made, no, had), (["cpu-b200"], {}, []))
        rows = [ft.cell_of(x) for x in self.cells("cpu-b200")]
        self.assertEqual([(c.model, c.task) for c in rows[::2]], [(m, t) for m in ("org/Tiny-1B-GGUF", "org/Mid-2B-GGUF") for t in ft.TASKS[:2]])
        for present, new in zip(rows[::2], rows[1::2]):
            self.assertEqual(new, ft.with_opts(present, **{"engine-build": "b200", "beside": "b200"}))
            self.assertEqual(present.opts["runs"], "3")
            self.assertNotIn("exclude-on", present.opts)
        trial = ft.trials(self.root)["cpu-b200"]
        self.assertEqual((trial["launches"], trial["dollars"], trial["device"]), (24, None, "phone"))
        self.assertEqual(ft.open_trials(self.root), {"cpu": trial["made"]})
        with patch.dict(os.environ):
            del os.environ["BENCH_FORM_TRIALS"]
            self.assertEqual(ft.open_trials(str(self.root)), {})      # scripts/check_again.py passes the path as text
        self.assertEqual(self.plan()[::2], ([], ["cpu-b200"]))      # it is not made twice

    def test_the_kind_of_build_stays(self):
        self.due = {"gpu": [release("b200")]}
        self.plan()
        rows = [ft.cell_of(x).opts for x in self.cells("gpu-b200")]
        self.assertEqual({(x["engine-build"], x.get("beside")) for x in rows}, {("b100-snapdragon", None), ("b200-snapdragon", "b200-snapdragon")})
        self.assertEqual({x["runs"] for x in rows}, {"4"})      # the first launch builds the GPU's cache

    def test_litert_lm_on_the_gpu(self):
        self.due = {"litert": [release("v2.0.0", "github:google-ai-edge/LiteRT-LM")]}
        self.assertIn("has no v2.0.0-pregpu: ./bench version-trigger", self.plan()[1]["litert v2.0.0"])
        pins = json.loads(json.dumps(PINS))
        pins["litert-lm"]["v2.0.0-pregpu"] = {}
        (self.root / "android/engine-pins.json").write_text(json.dumps(pins))
        self.plan()
        self.assertEqual([(x["engine-build"], x.get("beside")) for x in (ft.cell_of(x).opts for x in self.cells("litert-v2.0.0"))],
                         [("v1.0.0-pregpu", None), ("v2.0.0-pregpu", "v2.0.0")] * 2)

    def test_another_build_of_one_release(self):
        """The two rows of the column `trial` name one model; the difference between them is tried with two."""
        self.assertEqual(self.plan("cpu-snapdragon")[0], ["cpu-snapdragon-forms"])
        rows = [ft.cell_of(x) for x in self.cells("cpu-snapdragon-forms")]
        self.assertEqual(len({c.model for c in rows}), 2)
        self.assertEqual({(c.opts.get("engine-build"), c.opts.get("beside")) for c in rows}, {(None, None), ("b100-snapdragon", "b100-snapdragon")})
        fixed = [c.opts.get("engine-build") for c in rows if c.task == "native-benchmark-1024x256"]      # this row of the lists runs the new build already
        self.assertEqual(fixed, [None, "b100-snapdragon"])

    def test_another_file(self):
        """The new form is the one that `shows` describes, wherever it stands in the column."""
        self.plan("cpu-file")
        rows = [ft.cell_of(x) for x in self.cells("cpu-file-forms")]
        self.assertEqual([(c.model, c.opts["file"], c.opts.get("engine-build")) for c in rows], [      # the short chat, and the other two weekly rows of the model
            pair for build in (None, None, "b100-snapdragon") for pair in (("org/Tiny-1B-GGUF", "Tiny-1B-Q4_K_M.gguf", build), ("other/files", "Tiny/Tiny-1B-Q4_0.gguf", build))])
        self.assertEqual({c.task for c in rows}, set(ft.TASKS))
        self.due = {"cpu": [Due("2026-12-02", "hub:org/Mid-2B-GGUF", "Mid-2B-Q4_0.gguf", "file", "-", "-")]}
        self.plan()
        self.assertEqual({(c.model, c.opts["file"]) for c in map(ft.cell_of, self.cells("cpu-Mid-2B-Q4_0.gguf"))},
                         {("org/Mid-2B-GGUF", "Mid-2B-Q4_K_M.gguf"), ("org/Mid-2B-GGUF", "Mid-2B-Q4_0.gguf")})

    def test_a_place_with_one_model_gets_no_trial_of_a_release(self):
        lists = LISTS["matrices/a.cells"].splitlines(keepends=True)
        (self.root / "matrices/a.cells").write_text("".join(x for x in lists if "Mid-2B.litertlm" not in x))
        pins = json.loads(json.dumps(PINS))
        pins["litert-lm"]["v2.0.0-pregpu"] = {}
        (self.root / "android/engine-pins.json").write_text(json.dumps(pins))
        self.due = {"litert": [release("v2.0.0", "github:google-ai-edge/LiteRT-LM")]}
        made, no, _ = self.plan()
        self.assertEqual(made, [])
        self.assertIn("is decided with two models", no["litert v2.0.0"])

    def test_what_gets_no_trial_is_named(self):
        self.due = {"cpu": [release("b150"), release("b200"), Due("2026-12-02", "guide:x", "read", "guide", "-", "read it")],
                    "cpu-old": [release("b200")], "ios": [release("b200")], "mac": [release("1.1")], "windows": [release("b200")],
                    "gpu": [Due("2026-12-02", "hub:org/Tiny-1B-GGUF", "Tiny.onnx", "file", "-", "-")]}
        made, no, _ = self.plan()
        self.assertEqual(made, ["cpu-b200"])
        self.assertEqual(no["cpu b150"], "b200 is newer and is tried")
        self.assertEqual(no["cpu read"], "a person first: read it")
        self.assertIn("tried in the `fastest` row", no["cpu-old"])
        self.assertNotIn("cpu-threads", no)
        self.assertIn("the app holds one release", no["ios b200"])
        self.assertIn("use ./bench forms on the Mac", no["mac 1.1"])
        self.assertIn("no trial by machine on Windows", no["windows b200"])
        self.assertIn("no file that llama.cpp opens", no["gpu Tiny.onnx"])
        self.assertEqual(self.plan("cpu-threads")[1], {"cpu-threads": "by hand: 4 and 6 threads in turns"})

    def test_a_file_that_several_rows_watch_is_tried_once(self):
        file = Due("2026-12-02", "hub:org/Mid-2B-GGUF", "Mid-2B-Q4_0.gguf", "file", "-", "-")
        self.due = {"cpu-file": [file, release("b200")], "cpu": [file]}
        made, no, _ = self.plan()
        self.assertEqual((made, no), (["cpu-Mid-2B-Q4_0.gguf"], {"cpu-file Mid-2B-Q4_0.gguf": "tried in the row cpu"}))

    def test_a_file_for_one_chip(self):
        self.write([line("cpu", runtime="litert-lm", release="v1.0.0")])
        self.due = {"cpu": [Due("2026-12-02", "hub:org/Tiny-1B", "Tiny-1B.qualcomm.sm8750.litertlm", "file", "-", "-")]}
        self.assertIn("is made for one chip", self.plan()[1]["cpu Tiny-1B.qualcomm.sm8750.litertlm"])

    def test_a_place_that_does_not_answer_is_said(self):
        self.unknown = ["llama.cpp: no answer"]
        out = io.StringIO()
        with patch.object(ft, "ROOT", self.root), contextlib.redirect_stdout(out):
            self.assertEqual(ft.main(["plan"]), 2)
        self.assertIn("Not looked at, 1, so nobody knows what came out there:\n- llama.cpp: no answer", out.getvalue())

    def test_an_iphone_row_with_beside_is_refused(self):
        """Its runner would measure the present form twice and say nothing."""
        cell = ft.cell_of(LISTS["matrices/ios.cells"].strip())
        with patch.object(ft, "pairs_of", lambda *a: [(cell, ft.with_opts(cell, beside="b200"))]), self.assertRaisesRegex(ft.No, "reads no beside="):
            ft.make({**line("ios", platform="ios", devices=None, processor="GPU")}, release("b200"), self.root)

    def test_what_does_not_fit(self):
        self.due = {"cpu": [release("b200")], "gpu": [release("b200")]}
        self.plan("cpu", "gpu")
        minutes = {n: t["minutes"] for n, t in ft.trials(self.root).items()}
        shutil.rmtree(self.root / "trials")
        made, no, _ = self.plan("cpu", "gpu", limit=minutes["cpu-b200"] + 1)
        self.assertEqual((made, no), (["cpu-b200"], {"gpu": f"does not fit: {minutes['gpu-b200']} minutes, 1 are left"}))

    def test_a_rented_phone(self):
        self.due = {"cpu": [release("b200")]}
        with patch.object(ft, "price", lambda: 0.1):
            self.assertEqual(self.plan(lab="lab-1")[0], ["cpu-b200-lab-1"])
        trial = ft.trials(self.root)["cpu-b200-lab-1"]
        self.assertAlmostEqual(trial["dollars"], trial["minutes"] * 0.1)
        self.assertEqual({(c.opts["cooldown"], c.opts["turns"]) for c in map(ft.cell_of, self.cells("cpu-b200-lab-1"))}, {("30", "trial")})
        self.assertIn("rented (lab-1)", ft.words(trial))

    def test_the_rests_of_the_lists_count(self):
        """The middle model's rows ask for 300 s of rest before each launch: 12 launches of each model."""
        self.due = {"cpu": [release("b200")]}
        self.plan()
        self.assertGreater(ft.trials(self.root)["cpu-b200"]["minutes"], (12 * 300 + 12 * 120) / 60)


class Settings(Repository):
    """set= in a list: another flag of the engine."""
    ROW = "android llama.cpp org/Tiny-1B-GGUF {task} file=Tiny-1B-Q4_K_M.gguf{more}"

    def test_a_trial_of_a_setting(self):
        """The difference between the two rows of the column `trial` is tried with two models, the lists' own setting beside it."""
        rows = " | ".join(self.ROW.format(task="short-chat", more=more) for more in ("", " set=threads:6"))
        self.write([line("cpu"), line("six", status="open", form="6 threads", since="-", release="-", proof="not measured", trial=rows)])
        self.assertEqual(self.plan("six")[:2], (["six-forms"], {}))
        cells = [ft.cell_of(x) for x in self.cells("six-forms")]
        self.assertEqual([c.opts.get("set") for c in cells], [None, "threads:6"] * 5)
        chat, text, fixed = "short-chat", "long-context-1024-gen256", "native-benchmark-1024x256"
        self.assertEqual({(c.model, c.task) for c in cells}, {("org/Tiny-1B-GGUF", t) for t in (chat, text, fixed)} | {("org/Mid-2B-GGUF", t) for t in (chat, text)})
        self.assertEqual(self.plan("six", lab="lab-1")[1], {"six": "the driver of the rented phones takes no set= yet"})
        trial = ft.trials(self.root)["six-forms"]
        self.assertEqual(ft.list_patch(self.root, line("cpu"), trial), ("", ["every row of the place gets its settings from android/bench/run_cell.py: enter threads:6 there"]))

    def test_the_longest_prompt_and_a_task_that_knows_no_such_setting(self):
        long = "".join(f"android llama.cpp org/{m}-GGUF {task} file={m}-Q4_K_M.gguf context-tokens=8192\n" for m in ("Tiny-1B", "Big-9B")
                       for task in ("native-benchmark-3072x256", "long-context-8192-gen256"))
        (self.root / "matrices/dashboard-longinput-v1-android-phone-8k-two.cells").write_text(long)
        (self.root / "matrices/dashboard-longinput-v1-android-other-8k-mid.cells").write_text(long.replace("Tiny-1B", "Mid-2B"))      # another phone's
        rows = " | ".join(self.ROW.format(task="short-chat", more=more) for more in ("", " set=checkpoints:0"))
        self.write([line("cpu"), line("none", status="open", form="no checkpoints", since="-", release="-", proof="not measured", trial=rows)])
        self.plan("none")
        cells = [ft.cell_of(x) for x in self.cells("none-forms")]
        self.assertEqual({(c.model, c.task) for c in cells}, {("org/Tiny-1B-GGUF", "long-context-8192-gen256"),
                         *((f"org/{m}-GGUF", t) for m in ("Tiny-1B", "Mid-2B") for t in ("short-chat", "long-context-1024-gen256"))})

    def test_the_longest_prompt_with_a_file(self):
        """The weekly ladder of lengths counts as the monthly lists do. The present file of the trial stands on one side at every length, also where the long
        list runs a third file or the new one."""
        a_cells, ladder = self.root / "matrices/a.cells", "android llama.cpp org/Tiny-1B-GGUF native-benchmark-31744x256 {more} context-tokens=32768\n"
        pair = " | ".join(f"android llama.cpp {repo} short-chat file={file}" for repo, file in (("org/Tiny-1B-GGUF", "Tiny-1B-Q4_K_M.gguf"), ("other/files", "Tiny-1B-Q4_0.gguf")))
        for text in (ladder.format(more="file=Tiny-1B-Q8_0.gguf"), ladder.replace("org/Tiny-1B-GGUF", "other/files").format(more="file=Tiny-1B-Q4_0.gguf")):
            a_cells.write_text(LISTS["matrices/a.cells"] + text)
            shutil.rmtree(self.root / "trials", ignore_errors=True)
            self.write([line("cpu"), line("q4", status="open", form="a lighter file", since="-", release="-", proof="not measured", shows="model_file~Q4_0", trial=pair)])
            with patch.object(ft, "model_name", lambda cell: "Tiny" if "Tiny" in cell.model + cell.opts.get("file", "") else cell.model):
                self.plan("q4")
            rows = [ft.cell_of(x) for x in self.cells("q4-forms")]
            self.assertEqual([(c.model, c.opts["file"]) for c in rows if c.task == "native-benchmark-31744x256"],
                             [("org/Tiny-1B-GGUF", "Tiny-1B-Q4_K_M.gguf"), ("other/files", "Tiny-1B-Q4_0.gguf")])
            self.assertEqual(len(rows), 8)      # three weekly tasks and the ladder

    def test_a_file_of_a_shared_upload_has_the_name_of_its_model(self):
        names = [ft.model_name(ft.cell_of(f"android llama.cpp {model} short-chat file={file}")) for model, file in (
            ("mlboydaisuke/edge-llm-bench-files", "Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf"), ("unsloth/Qwen3-1.7B-GGUF", "Qwen3-1.7B-Q4_K_M.gguf"))]
        self.assertEqual(names, ["Qwen 3 1.7B"] * 2)

    def test_a_setting_that_the_engine_does_not_know(self):
        rows = " | ".join(f"android litert-lm org/Tiny-1B short-chat file=Tiny-1B.litertlm{more}" for more in ("", " set=threads:6"))
        a_cells = self.root / "matrices/a.cells"
        a_cells.write_text(a_cells.read_text() + rows.split(" | ")[0] + "\n")
        self.write([line("lm", runtime="litert-lm"), line("six", runtime="litert-lm", status="open", form="6 threads", since="-", release="-", proof="not measured", trial=rows)])
        self.assertEqual(self.plan("six")[1], {"six": "litert-lm knows no set=threads:6 in the lists"})

    def test_the_command(self):
        import run_cell
        base = ("llama.cpp", None, "/m.gguf", "short-chat", "/p.txt", 128, None, None)
        plain, new = run_cell.engine_command(*base)[0], run_cell.engine_command(*base, settings="threads:6+ubatch:60")[0]
        self.assertEqual(new, plain.replace(" -t 4 ", " -t 6 ") + " -ub 60")
        gpu = ("llama.cpp", "gpu", "/m.gguf", "short-chat", "/p.txt", 128, None, None)
        with patch.object(run_cell, "script_settings", return_value={"threads": 4}):
            side = run_cell.engine_command(*gpu, engine_dir="/e/b1-snapdragon", settings="ubatch:512")[0]
        self.assertEqual((side.count("-ub "), "-ub 512" in side), (1, True))
        pte = ("executorch", "xnnpack", "/m/org_Qwen3-0.6B-x-ctx2048_Qwen3-0.6B-x-ctx2048.pte", "short-chat", "/p.txt", 128, None, 2048)
        plain, new = run_cell.engine_command(*pte)[0], run_cell.engine_command(*pte, settings="threads:6")[0]
        self.assertEqual(new, plain.replace("--cpu_threads=4", "--cpu_threads=6"))
        self.assertEqual(new.count("--cpu_threads="), 1)
        self.assertLess(new.index("--cpu_threads=6"), new.index("2>"))
        with patch.object(run_cell, "executorch_threads_flag", return_value=""):
            self.assertEqual(run_cell.engine_command(*pte, settings="threads:6")[0], new)
        for wrong in (dict(runtime="litert-lm", task="short-chat", text="threads:4"), dict(runtime="llama.cpp", task="short-chat", text="threads:4+threads:6"),
                      dict(runtime="llama.cpp", task="native-benchmark-1024x256", text="checkpoints:0"), dict(runtime="executorch", task="native-benchmark-1024x256", text="threads:4"),
                      dict(runtime="llama.cpp", task="short-chat", text="threads:4;reboot"), dict(runtime="llama.cpp", task="short-chat", text="threads:0"),
                      dict(runtime="llama.cpp", task="short-chat", text="threads:99999"), dict(runtime="executorch", task="short-chat", text="threads:0")):
            with self.assertRaises(ValueError, msg=wrong):
                ft.validate_cells.settings_of("android", **wrong)

    def test_onchip_is_only_for_android_llama_cpp_on_the_gpu(self):
        path = self.root / "trial.cells"
        row = self.ROW.format(task="short-chat", more=" backend=gpu engine-build=b13642-snapdragon set=onchip:1+ubatch:512")
        for text, wanted in (
                (row, None), (row.replace("onchip:1", "onchip:0"), None),
                (row.replace("onchip:1", "onchip:2"), "onchip is a number from 0 to 1"),
                (row.replace("backend=gpu", "backend=npu"), "onchip is for an android llama.cpp row with backend=gpu only"),
                (row.replace(" backend=gpu", ""), "onchip is for an android llama.cpp row with backend=gpu only"),
                (row.replace("android ", "ios "), "onchip is for an android llama.cpp row with backend=gpu only"),
                (row.replace("llama.cpp", "litert-lm"), "onchip is for an android llama.cpp row with backend=gpu only")):
            with self.subTest(row=text):
                path.write_text(text + "\n")
                errors, _ = ft.validate_cells.validate_file(path)
                if wanted:
                    self.assertIn(wanted, "\n".join(errors))
                else:
                    self.assertEqual(errors, [])

    def test_plan_onchip(self):
        path = self.root / "matrices/a.cells"
        path.write_text(path.read_text().replace("b100-snapdragon", "b13642-snapdragon"))
        gpu = " backend=gpu engine-build=b13642-snapdragon"
        rows = " | ".join(self.ROW.format(task="short-chat", more=gpu + more) for more in ("", " set=onchip:1"))
        self.write([line("gpu", processor="GPU", release="b13642"),
                    line("chip", processor="GPU", status="open", form="on-chip", since="-", release="-", proof="not measured", trial=rows)])
        self.assertEqual(self.plan("chip")[:2], (["chip-forms"], {}))
        self.assertEqual([ft.cell_of(x).opts.get("set") for x in self.cells("chip-forms")], [None, "onchip:1"] * 3)

    def test_onchip_launch_commands(self):
        import run_campaign
        import run_cell
        opts = dict(backend="gpu", file="m.gguf", **{"engine-build": "b13642-snapdragon"})
        row = dict(runtime="llama.cpp", model_id="org/Tiny", task="short-chat", opts=opts)
        with patch.object(run_cell, "TWO_PASS", True):
            plain, binary, _ = run_campaign.planned_command(row)
            row["opts"] = dict(opts, set="onchip:1+ubatch:512")
            command, _, _ = run_campaign.planned_command(row)
            self.assertEqual(binary, "llama-server")
            self.assertEqual(command, plain.replace(" sh ", " GGML_OPENCL_FA_GMEM=1 GGML_OPENCL_KERNEL_CACHE_DEBUG=1 sh ").replace("-ub 1024", "-ub 512"))
        row["task"] = "native-benchmark-1024x256"
        for phase in ("prefill", "decode"):
            row["opts"] = opts
            plain, binary, _ = run_campaign.planned_command(row, bench_phase=phase)
            self.assertEqual(binary, "llama-bench")
            for value in ("0", "1"):
                row["opts"] = dict(opts, set=f"onchip:{value}")
                with patch.dict(run_cell.phone_settings.LLAMA_GPU, {"Phone": {"from": "b13642"}}):
                    switched, _, _ = run_campaign.planned_command(row, bench_phase=phase, phone="Phone" if value == "0" else None)
                self.assertEqual(switched, plain.replace("/clcache ", f"/clcache GGML_OPENCL_FA_GMEM={value} GGML_OPENCL_KERNEL_CACHE_DEBUG=1 ", 1))

    def test_failed_program(self):
        from run_cell import opencl_fa_gmem
        name = "kernel_flash_attn_gmem"
        compiling = "ggml_opencl: compiling " + name
        failed = "0.04.649.932 I ggml_opencl: fa_cache MISS ms=23 ok=0 tag=" + name
        for log in (compiling + "\n" + failed, failed + "\n" + compiling):
            self.assertEqual(opencl_fa_gmem([log], "1"), ({"openclFaGmem": []}, ["opencl-fa-gmem-not-seen"]))
        for log in (failed + "\n" + failed.replace("ok=0", "ok=1"), compiling + "\n" + failed + "_decode"):
            self.assertEqual(opencl_fa_gmem([log], "1"), ({"openclFaGmem": [name]}, []))

    def test_unexpected_program(self):
        from run_cell import opencl_fa_gmem
        name = "kernel_flash_attn_gmem"
        self.assertEqual(opencl_fa_gmem(["", "ggml_opencl: compiling " + name], "0"),
                         ({"openclFaGmem": [name]}, ["opencl-fa-gmem-unexpected"]))

    def test_onchip_evidence(self):
        from run_cell import opencl_fa_gmem
        decode = "0.04.649.932 I ggml_opencl: compiling kernel_flash_attn_gmem_decode"
        prefill = "ggml_opencl: fa_cache HIT ms=1 ok=1 tag=kernel_flash_attn_gmem"
        ordinary = "ggml_opencl: fa_cache HIT ms=1 ok=1 tag=fa f32_f16 decode512 vec"
        untrusted = "answer: ggml_opencl: compiling kernel_flash_attn_gmem"
        failed = "ggml_opencl: fa_cache MISS ms=23 ok=0 tag=kernel_flash_attn_gmem"
        field, flag = "openclFaGmem", "opencl-fa-gmem-not-seen"
        self.assertEqual(opencl_fa_gmem([ordinary + "\n" + untrusted + "\n" + failed], None), ({}, []))
        self.assertEqual(opencl_fa_gmem([ordinary], "0"), ({}, []))
        self.assertEqual(opencl_fa_gmem([ordinary], "1"), ({field: []}, [flag]))
        self.assertEqual(opencl_fa_gmem([prefill, ordinary], "1"), ({field: ["kernel_flash_attn_gmem"]}, [flag]))
        self.assertEqual(opencl_fa_gmem([failed], "1"), ({field: []}, [flag]))
        cold = "\b-\b\\ggml_opencl: fa_cache MISS ms=163 ok=1 tag=kernel_flash_attn_gmem"
        warm = "|../." + prefill
        self.assertEqual(opencl_fa_gmem([cold, warm], "1"), ({field: ["kernel_flash_attn_gmem"]}, []))
        names = ["kernel_flash_attn_gmem", "kernel_flash_attn_gmem_decode"]
        self.assertEqual(opencl_fa_gmem([decode + "\n" + prefill + "\n" + decode], None), ({field: names}, []))
        self.assertEqual(opencl_fa_gmem([decode, prefill], "1"), ({field: names}, []))

    def test_a_run_with_onchip_attention_is_a_program_of_its_own(self):
        import build_summary
        plain = "2026-08-android-cli-v1+llama-bench-d1024"
        record = dict(runtime="llama.cpp-gpu", task="native-benchmark-1024x256", timestamp="2026-12-28T08:00:00Z", engineVersion="b13642-snapdragon",
                      device={"systemName": "Android", "modelIdentifier": "SM-S942Q"}, model={"id": "org/Tiny", "file": "m.gguf"},
                      metrics={"harnessStamp": plain, "decodeTokensPerSecond": 47.7})
        for programs, wanted in ((None, plain), ([], plain), (["kernel_flash_attn_gmem"], plain + "+onchip-attention")):
            with self.subTest(programs=programs):      # [] = the switch was on, and the engine's log shows no such program
                row = build_summary.device_row("/none/r.json", dict(record, conditions={} if programs is None else {"openclFaGmem": programs}), {}, campaign="c")
                self.assertEqual(row["harness_stamp"], wanted)

    def test_opencl_cache_messages_inside_llama_bench_json(self):
        from parsers import parse_llama_bench_json
        cache = "ggml_opencl: cache HIT  [h=1 m=0 s=0] key=904c1bd106557d52 src=5228B opts='-cl-std=CL3.0'"
        miss = "\b-\b\\ggml_opencl: fa_cache MISS ms=27 ok=1 tag=fa f32_f16 decode512 vec"
        hit = "|../.ggml_opencl: fa_cache HIT ms=1 ok=1 tag=kernel_flash_attn_gmem"
        data = '[\n{"n_prompt": 1024, "avg_ts": 100},\n{"n_gen": 256, "avg_ts": 20}\n]'
        mixed = "\n".join((cache, data.replace("},\n", "},\n" + miss + "\n"), hit))
        self.assertEqual(parse_llama_bench_json(mixed), parse_llama_bench_json(data))
        for line in (cache, miss, hit, "ggml_opencl: compiling kernel_flash_attn_gmem"):
            for stamp in ("", "0.04.649.932 I "):
                with self.subTest(line=line, stamp=stamp):
                    inside = data.replace("[\n", "[\n" + stamp + line + "\r\n")
                    self.assertEqual(parse_llama_bench_json(inside), parse_llama_bench_json(data))
        compact = '[{"n_prompt": 1024, "avg_ts": 100}]'
        self.assertEqual(parse_llama_bench_json("\n".join((cache, compact, hit))),
                         parse_llama_bench_json(compact))

    def test_a_setting_that_the_row_has_already(self):
        """The two sides of a trial would be one form."""
        import run_cell
        for text in ("threads:4", "threads:04"):
            with self.assertRaisesRegex(SystemExit, "nothing to compare"):
                run_cell.engine_command("llama.cpp", None, "/m.gguf", "short-chat", "/p.txt", 128, None, None, settings=text)
        run_cell.engine_command("llama.cpp", None, "/m.gguf", "short-chat", "/p.txt", 128, None, None, settings="threads:4+ubatch:60")

    def test_its_captures_stay_apart(self):
        import run_campaign
        out = self.root / "out"
        out.mkdir()
        cells = [dict(runtime="llama.cpp", model_id="org/Tiny", task="short-chat", opts=dict(file="x.gguf", **more)) for more in ({}, {"set": "threads:6"})]
        for cell in cells:
            stem = run_campaign.capture_stem("llama.cpp", None, "org/Tiny", "short-chat", "x.gguf", settings=cell["opts"].get("set"))
            (out / f"{stem}_2026-12-03T01-00-00.000000_run1.json").write_text("{}")
        self.assertEqual([len(run_campaign.cell_records(cell, str(out))) for cell in cells], [1, 1])
        self.assertEqual(len({run_campaign.cell_id(cell) for cell in cells}), 2)

    def test_a_list_of_the_regular_runs_has_none(self):
        for name, wants in (("trial.cells", ""), ("dashboard-x.cells", "set= is for a trial")):
            path = self.root / name
            path.write_text(self.ROW.format(task="short-chat", more=" set=threads:6") + "\n")
            self.assertIn(wants, str(ft.validate_cells.validate_file(str(path))))
            self.assertEqual("set=" in str(ft.validate_cells.validate_file(str(path))), bool(wants))

    def test_no_summary_counts_it(self):
        """The same record twice, once with a setting."""
        import build_summary
        records = [({"conditions": more}, str(i)) for i, more in enumerate(({}, {"settings": "threads:6"}))]
        seen = []
        with patch.object(build_summary, "iter_device_records", lambda **kw: [("f", record, key) for record, key in records]), \
                patch.object(build_summary, "device_row", lambda f, d, *a, **kw: seen.append(d) and None):
            build_summary.build_device(raw_dirs=["x"], out_dir=str(self.root / "summary"))
        self.assertEqual(seen, [{"conditions": {}}])


class Run(Repository):
    def said(self, *args, **more):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ft.run(self.root, *args, **more)
        return code, out.getvalue()

    def setUp(self):
        super().setUp()
        self.due = {"cpu": [release("b200")]}
        self.calls = []

    def answer(self, *results):
        results = list(results)

        def run(command, **more):
            self.calls.append(command)
            return results.pop(0) if results else subprocess.CompletedProcess(command, 0, "", "")
        return patch.object(ft.subprocess, "run", run)

    def test_a_rented_phone_waits_for_the_dollars(self):
        with patch.object(ft, "price", lambda: 0.1):
            self.plan(lab="lab-1")
            jobs = json.dumps({"job": "x", "executionTimeout": "1800s"}) + "\n" + json.dumps({"summary": {"deviceMinutes": 20.0}}) + "\n"
            dry = subprocess.CompletedProcess([], 0, jobs, "")
            for pay in (None, 2.9):
                with self.answer(dry):
                    code, out = self.said("cpu-b200-lab-1", pay=pay)
                self.assertEqual(code, 3)
                self.assertIn("about 20 phone minutes and 2.00 dollars, 3.00 dollars at most", out)
                self.assertEqual(len(self.calls), 1)
                self.assertIn("--dry-run", self.calls.pop())
            with self.answer(dry):
                self.assertEqual(self.said("cpu-b200-lab-1", pay=3.0)[0], 0)
            self.assertNotIn("--dry-run", self.calls[1])
            campaign = self.calls[1][self.calls[1].index("--campaign") + 1]
            self.assertEqual(json.loads((self.root / "results/raw" / f"{campaign}-android" / "compare.json").read_text())["form_trial"]["row"], "cpu")

    def test_what_is_no_number_of_dollars_starts_nothing(self):
        with patch.object(ft, "price", lambda: 0.1):
            self.plan(lab="lab-1")
            time = {"executionTimeout": "1800s"}
            for job, pay in ((time, float("nan")), (time, -1.0), ({}, 0.0), ({}, 99.0)):
                dry = subprocess.CompletedProcess([], 0, json.dumps({"job": "x", **job}) + "\n" + json.dumps({"summary": {"deviceMinutes": 20.0}}) + "\n", "")
                self.calls.clear()
                with self.answer(dry):
                    if job:
                        self.assertEqual(self.said("cpu-b200-lab-1", pay=pay)[0], 3)
                    else:
                        with self.assertRaisesRegex(ft.No, "names no longest time"):
                            self.said("cpu-b200-lab-1", pay=pay)
                self.assertEqual(len(self.calls), 1, pay)      # the driver's dry run alone

    def test_a_row_that_the_driver_skips_stops_it(self):
        self.plan(lab="lab-1")
        skip = json.dumps({"skip": "a row", "reason": "engine-build-not-on-this-host"}) + "\n" + json.dumps({"summary": {"deviceMinutes": 20.0}})
        with self.answer(subprocess.CompletedProcess([], 0, skip, "")), self.assertRaisesRegex(ft.No, "a row: engine-build-not-on-this-host"):
            self.said("cpu-b200-lab-1", pay=99)

    def test_our_phone_goes_through_the_job(self):
        self.plan()
        with self.answer():
            self.assertEqual(self.said("cpu-b200", dry=True)[0], 0)
        command = self.calls[0]
        self.assertEqual(command[command.index("--cells") + 1], str(self.root / "trials/cpu-b200/compare.cells"))
        self.assertEqual(command[command.index("--comparison") + 1], str(self.root / "trials/cpu-b200/compare.json"))
        self.assertEqual(command[command.index("--suffix") + 1], "trial-cpu-b200")      # a value with a dash in front is an option to the job
        self.assertIn("phone", command)
        self.assertEqual(command[-1], "--dry-run")

    def test_a_phone_that_another_process_holds(self):
        """The trial runs in the foreground, and `judge` waits for it."""
        self.plan()
        with self.answer():
            self.assertEqual(self.said("cpu-b200", holder=4711)[0], 0)
        self.assertEqual(self.calls[0][-2:], ["--hold-held-by", "4711"])
        self.assertTrue(ft.runs_now(self.root / "trials/cpu-b200"))
        with self.assertRaisesRegex(ft.No, "still running"):
            ft.judge(self.root, "cpu-b200")

    def test_a_busy_phone_is_said(self):
        import compare
        self.plan()
        with patch.object(compare, "submit_phone", side_effect=ValueError("the phone run did not start")), self.assertRaisesRegex(ft.No, "did not start"):
            self.said("cpu-b200")
        self.assertFalse((self.root / "trials/cpu-b200/running.json").exists())

    def test_a_new_build_is_entered_in_a_checkout_of_its_own(self):
        self.due = {"cpu": [release("b300")]}
        self.plan()
        self.assertEqual(ft.missing_builds(self.root, ft.trials(self.root)["cpu-b300"]), [("llama.cpp", "b300")])
        main, own = subprocess.CompletedProcess([], 0, "main\n", ""), subprocess.CompletedProcess([], 1, "", "")
        with self.answer(main), self.assertRaisesRegex(ft.No, "git worktree add"):
            self.said("cpu-b300")
        name = "llama-b300-bin-android-arm64.tar.gz"
        with patch.object(ft.shutil, "which", lambda name: None), self.answer(own), self.assertRaisesRegex(ft.No, "gh is not installed"):
            self.said("cpu-b300")
        gh = patch.object(ft.shutil, "which", lambda name: name)
        gh.start()
        self.addCleanup(gh.stop)
        for digest, wants in (("", 0), ("sha256:" + "a" * 64, 1)):
            self.calls.clear()
            assets = subprocess.CompletedProcess([], 0, json.dumps({"assets": [{"name": name, "digest": digest}]}), "")
            with self.answer(own, assets):
                if wants:
                    self.assertIn("SHA-256 " + "a" * 64, self.said("cpu-b300", dry=True)[1])
                else:
                    with self.assertRaisesRegex(ft.No, "names no SHA-256"):
                        self.said("cpu-b300")


class Pieces(Repository):
    """A trial that holds an attached phone for longer than PIECE minutes."""

    def setUp(self):
        super().setUp()
        self.due = {"cpu": [release("b200")]}

    def cut(self, minutes):
        with patch.object(ft, "PIECE", minutes):
            return self.plan()

    def longest(self):
        self.plan()
        trial = ft.trials(self.root)["cpu-b200"]
        pairs = [[ft.cell_of(t) for t in pair] for pair in trial["pairs"]]
        shutil.rmtree(self.root / "trials")
        return max(ft.cost([p], trial["runs"], self.root, "phone", None)[1] for p in pairs), trial["minutes"]

    def test_every_pair_is_in_one_piece_whole(self):
        one, every = self.longest()
        self.assertEqual(self.cut(one)[0], ["cpu-b200"])
        trial = ft.trials(self.root)["cpu-b200"]
        self.assertGreater(len(trial["pieces"]), 1)
        self.assertEqual(sorted(i for p in trial["pieces"] for i in p["pairs"]), [0, 1, 2, 3])
        self.assertLessEqual(max(p["minutes"] for p in trial["pieces"]), one)
        found = []
        for n in range(1, len(trial["pieces"]) + 1):
            rows = self.cells(f"cpu-b200/piece-{n}")
            for a, b in zip(rows[::2], rows[1::2]):
                self.assertEqual(ft.cell_of(b), ft.with_opts(ft.cell_of(a), **{"engine-build": "b200", "beside": "b200"}))
            found += rows
        self.assertEqual(sorted(found), sorted(self.cells("cpu-b200")))
        self.assertIn(f"in {len(trial['pieces'])} pieces", ft.words(trial))

    def test_a_pair_that_is_too_long_gets_no_trial(self):
        one, _ = self.longest()
        made, no, _ = self.cut(one - 1)
        self.assertEqual(made, [])
        self.assertIn(f"alone takes {one} minutes", no["cpu b200"])

    def test_the_anchor_rows_of_every_piece_are_counted(self):
        """A sitting on a phone runs them before its own list. A pair that is too long only with them is a piece of its own."""
        one, every = self.longest()
        (self.root / "matrices/anchors.cells").write_text("# first\nandroid llama.cpp org/Tiny-1B-GGUF short-chat anchor=1 runs=3 file=Tiny-1B-Q4_K_M.gguf\n"
                                                          "ios llama.cpp org/Tiny-1B-GGUF/Q4_K_M short-chat anchor=1 runs=3\n")
        first = ft.anchor_minutes(self.root, "phone")
        self.assertGreater(first, 0)
        for limit, most in ((every + first, every + first), (every, every), (one, one + first)):
            shutil.rmtree(self.root / "trials", ignore_errors=True)
            self.assertEqual(self.cut(limit)[0], ["cpu-b200"])
            trial = ft.trials(self.root)["cpu-b200"]
            there = trial["pieces"]
            self.assertEqual(len(there) == 1, limit == every + first)
            self.assertLessEqual(max(p["minutes"] for p in there), most)
            self.assertTrue(all(len(p["pairs"]) == 1 for p in there if p["minutes"] > limit))
            self.assertEqual(trial["minutes"], sum(p["minutes"] for p in there))

    def test_a_short_trial_and_a_rented_phone_are_not_cut(self):
        _, every = self.longest()
        self.cut(every)
        self.assertEqual([p["pairs"] for p in ft.trials(self.root)["cpu-b200"]["pieces"]], [[0, 1, 2, 3]])
        self.assertFalse((self.root / "trials/cpu-b200/piece-1").exists())
        with patch.object(ft, "price", lambda: 0.1), patch.object(ft, "PIECE", 1):
            self.plan(lab="lab-1")
        self.assertNotIn("pieces", ft.trials(self.root)["cpu-b200-lab-1"])

    def test_one_piece_is_started_at_a_time(self):
        self.cut(self.longest()[0])
        calls, there = [], ft.trials(self.root)["cpu-b200"]["pieces"]
        with patch.object(ft.subprocess, "run", lambda command, **more: calls.append(command) or subprocess.CompletedProcess(command, 0, "", "")):
            for wrong in (None, 0, len(there) + 1):
                with self.assertRaisesRegex(ft.No, "--piece 1 to"):
                    ft.run(self.root, "cpu-b200", piece=wrong)
            self.assertEqual(calls, [])
            self.assertEqual(ft.run(self.root, "cpu-b200", holder=4711, piece=2), 0)
        command = calls[0]
        self.assertEqual(command[command.index("--cells") + 1], str(self.root / "trials/cpu-b200/piece-2/compare.cells"))
        self.assertEqual(command[command.index("--suffix") + 1], "trial-cpu-b200-2")
        self.assertTrue(ft.runs_now(self.root / "trials/cpu-b200"))

    def test_no_answer_before_every_piece_has_run(self):
        """What the first piece says is no answer for the other ones; then the launches come with the row, from different days."""
        self.cut(self.longest()[0])
        trial = ft.trials(self.root)["cpu-b200"]
        pairs = [ft.cell_of(pair[0]) for pair in trial["pairs"]]
        out = self.root / "results/raw/x"
        out.mkdir(parents=True)
        (out / "compare.json").write_text(json.dumps({"form_trial": {"name": "cpu-b200"}}))

        def judged(parts):
            found = []
            for n in parts:
                for a in (pairs[i] for i in trial["pieces"][n]["pairs"]):
                    more = dict(model=ft.model_name(a), task=a.task, day=f"2026-12-0{n + 3}", night=str(n), device="no such device", out="")
                    found += launches("present", **more) + launches("new", prefill=200.0, decode=20.0, **more)
            with patch.object(ft, "launches_of", lambda *a: found):
                return ft.judge(self.root, "cpu-b200")
        answer, reason, _, _, place = judged([0])
        self.assertEqual(answer, ft.OPEN)
        self.assertIn("not measured yet: ", reason)
        self.assertFalse((place / "table.patch").exists())
        every = range(len(trial["pieces"]))
        self.assertEqual(judged(every)[0], ft.FASTER)
        day = f"2026-12-0{len(trial['pieces']) + 2}"
        text = (place / "table.patch").read_text()
        self.assertIn(f"+++ b/results/trials/{day}-cpu-b200/launches.tsv", text)
        self.assertIn("\n+# a trial; no row of the page\n", text)
        self.assertNotIn("results/raw", text)


def launches(side, model="Tiny", task="short-chat", prefill=100.0, decode=10.0, n=3, day="2026-12-03", **more):
    """n launches whose speeds lie within one percent."""
    return [{"side": side, "model": model, "task": task, "start": f"{day}T01:{i:02d}:00", "prompt_tokens": 100.0,
             "prefill_tps": prefill * (1 + i / 300), "decode_tps": decode * (1 + i / 300), **more} for i in range(n)]


class Judge(Repository):
    def judge(self, found, row="cpu", kind="release", what="b200", pairs=(), **more):
        given = self.root / "given.json"
        present = "android llama.cpp org/Tiny-1B-GGUF short-chat file=Tiny-1B-Q4_K_M.gguf"
        trial = dict(row=row, what=what, kind=kind, display="Phone", identifier="no such device", name="t",
                     pairs=[[present, f"{present} engine-build={what} beside={what}"]] if pairs == () else pairs)
        trial.update(more)
        given.write_text(json.dumps({"form_trial": trial, "launches": found}))
        with patch.object(ft, "model_name", lambda cell: cell.model.removeprefix("org/").split("-")[0]):
            out = ft.judge(self.root, given=str(given))      # the launches name a model as the pages do, "Tiny" for org/Tiny-1B-GGUF
        self.place = out[4]
        return out

    def apply(self, patch_file="table.patch"):
        subprocess.run(["git", "init", "-q", "."], cwd=self.root, check=True)
        subprocess.run(["git", "apply", str(self.place / patch_file)], cwd=self.root, check=True)
        return self.read()

    EVERY = {"Tiny": ft.TASKS, "Mid": ft.TASKS[:2]}      # the weekly tasks of the two models on the phone's CPU (LISTS)

    def two(self, first, second, tasks=None, **more):
        """Two models: how many times as fast the new form is with each, in the short chat or in the `tasks` of each."""
        return [x for model, f in (("Tiny", first), ("Mid", second)) for task in (tasks or {}).get(model, ["short-chat"]) for x in
                launches("present", model, task, **more) + launches("new", model, task, prefill=100 * f, decode=10 * f, **more)]

    def test_the_mac_and_phone_use_the_same_margin_and_table(self):
        import forms
        self.assertFalse(forms.forms.faster(fastest_forms.saved_seconds_pct(100, 95)))
        self.assertTrue(forms.forms.faster(fastest_forms.saved_seconds_pct(100, 94)))
        row = ft.Judged("Tiny", "short-chat", 10, ft.NOT_SLOWER, {"prefill_tps": 1.04, "decode_tps": 1.12}, (3, 3))
        self.assertEqual(ft.times_text([row]), forms.forms.gains(row.model, row.task, row.times))
        self.assertEqual(ft.times_text([row]), "Tiny @ short-chat: prefill_tps 1.04 decode_tps 1.12")

    def test_faster(self):
        answer, reason, rows, left, _ = self.judge(self.two(1.5, 1.25))
        self.assertEqual(answer, ft.FASTER)
        self.assertEqual([round(r.shorter) for r in rows], [33, 20])      # 1 - 1 / 1.5 and 1 - 1 / 1.25
        new = self.apply()["cpu"]
        self.assertEqual((new["release"], new["form"], new["proof"], new["checked_on"], new["since"]),
                         ("b200", "the general file of b200", "measured in turns", "2026-12-03", "not yet"))
        self.assertEqual(new["times"], "Tiny @ short-chat: prefill_tps 1.50 decode_tps 1.50; Mid @ short-chat: prefill_tps 1.25 decode_tps 1.25")
        self.assertEqual(new["source"], "results/trials/2026-12-03-t")
        self.assertEqual(new.get("tried_release", TRIED), TRIED)      # a table may have no such column
        records = (self.root / new["source"] / "launches.tsv").read_text().splitlines()      # the launches come with the patch
        self.assertEqual(records[0], "# a trial; no row of the page")
        self.assertEqual(records[3:5], ["# Tiny, short-chat: not slower; 33.3 % shorter; counted launches 3 and 3", "# Mid, short-chat: not slower; 20.0 % shorter; counted launches 3 and 3"])
        self.assertEqual([len(records), records[5].split("\t")[:3], records[6].split("\t")[:3]], [18, ["side", "model", "task"], ["present", "Tiny", "short-chat"]])
        self.assertTrue(any("move the pin" in text for text in left))      # the rows of the lists name no build
        fastest_forms.load(str(self.table))

    def test_not_faster(self):
        """The release stays, and the row says what was tried: scripts/check_again.py asks no second time."""
        self.assertEqual(self.judge(self.two(1.02, 1.0))[0], ft.NOT_FASTER)
        new = self.apply()["cpu"]
        self.assertEqual((new["release"], new["form"], new["proof"], new["times"]), ("b100", "the general file of b100", "default, nothing else known", "-"))
        self.assertIn("b200: not faster", new["found"])
        self.assertEqual((new["checked_on"], new.get("tried_release", TRIED)), ("2026-12-03", TRIED))

    def test_the_launches_of_another_program(self):
        """It has no list of rows, and the release that the row names can be another part's: `old` and `release` say both."""
        self.write([line("cpu", form="part 1.0 on engine 1.0", release="1.0=abc")])
        found = dict(what="engine 1.1", pairs=None, runtime="llama.cpp", old="engine 1.0", release="1.0=abc")
        self.assertEqual(self.judge(self.two(1.5, 1.5), **found)[0], ft.FASTER)
        self.assertFalse((self.place / "lists.patch").exists())
        new = self.apply()["cpu"]
        self.assertEqual((new["form"], new["release"], new["trial"]), ("part 1.0 on engine 1.1", "1.0=abc", "by hand: both forms in turns (A B, B A)"))

    def test_one_model_decides_no_release(self):
        one = launches("present") + launches("new", prefill=200.0, decode=20.0)
        answer, reason, *_ = self.judge(one, pairs=None, runtime="llama.cpp")
        self.assertEqual(answer, ft.NOT_FASTER)
        self.assertIn("for 2 models", reason)
        self.assertEqual(self.judge(one)[0], ft.NOT_FASTER)      # also where the trial has a list of its own
        self.assertEqual(self.judge(self.two(2.0, 1.01))[0], ft.NOT_FASTER)

    def test_a_task_of_the_trial_without_a_record(self):
        """Both models have one task; the other task was planned and left nothing."""
        cells = [f"android llama.cpp org/{m}-GGUF {task} file={m}-Q4_K_M.gguf" for task in ("short-chat", "long-context-1024-gen256") for m in ("Tiny-1B", "Mid-2B")]
        answer, reason, *_ = self.judge(self.two(1.5, 1.5), pairs=[[x, x + " engine-build=b200 beside=b200"] for x in cells])
        self.assertEqual((answer, reason), (ft.OPEN, "not measured yet: Tiny in long-context-1024-gen256, Mid in long-context-1024-gen256"))
        self.assertEqual(list(self.place.iterdir()), [])

    def test_one_file_is_decided_with_its_one_model(self):
        present = "android llama.cpp org/Tiny-1B-GGUF short-chat file=Tiny-1B-Q4_K_M.gguf"
        one = [x for task in ft.TASKS for x in launches("present", task=task) + launches("new", task=task, prefill=200.0, decode=20.0)]
        self.assertEqual(self.judge(one, kind="file", what="Tiny-1B-Q4_0.gguf", pairs=[[present, present.replace("Q4_K_M", "Q4_0")]])[0], ft.FASTER)
        self.assertIn("file Tiny-1B-Q4_0.gguf", self.apply()["cpu"]["form"])

    def test_a_model_that_stays_open_keeps_the_present_form(self):
        """Two nights, one model twice as fast; the other one is a fifth slower in the middle on both, and the ranges touch."""
        found = []
        for day in ("2026-12-03", "2026-12-05"):
            slow = launches("new", "Mid", day=day)
            for x, f in zip(slow, (0.6, 0.81, 1.02)):
                x.update(prefill_tps=100.0 * f, decode_tps=10.0 * f)
            found += launches("present", "Tiny", day=day) + launches("new", "Tiny", day=day, prefill=200.0, decode=20.0) + launches("present", "Mid", day=day) + slow
        answer, reason, *_ = self.judge(found)
        self.assertEqual(answer, ft.NOT_FASTER)
        self.assertIn("still open after at least 6 starts a side with Mid in short-chat", reason)
        self.assertIn(reason, self.apply()["cpu"]["found"])

    def test_the_two_columns_of_a_newer_table(self):
        """`against`: the phone and the release that the sizes were measured against. `name`: the form in a few words."""
        with patch.object(fastest_forms, "COLUMNS", (*(c for c in fastest_forms.COLUMNS if c not in ("against", "name")), "against", "name")):
            def row(id, name, **more):
                return {**line(id, against="-", **more), "name": name}
            self.write([row("cpu", "the general file, b100"),
                        row("own", "our build", status="open", form="an own build", since="-", release="-", proof="not measured", trial="by hand: both in turns")])
            with patch.object(ft.fastest_forms, "load", lambda path: [dict(x, watch=[], checked_on=None) for x in ft.raw_rows(Path(path).read_text()).values()]):
                self.judge(self.two(1.5, 1.25))
                new = self.apply()["cpu"]
                self.assertEqual((new["against"], new["name"]), ("Phone: b100", "the general file, b200"))
                self.judge(self.two(1.0, 1.0, self.EVERY), "own", "forms", "an own build", None, runtime="llama.cpp", name="own")
                new = self.apply()["own"]
                self.assertEqual((new["status"], new["against"], new["name"], new["times"]), ("not taken", "-", "-", "-"))

    def test_one_slower_model_is_enough(self):
        answer, reason, *_ = self.judge(self.two(2.0, 0.5))
        self.assertEqual(answer, ft.SLOWER)
        self.assertIn("Mid in short-chat", reason)

    def test_the_gain_is_the_whole_task(self):
        """A prompt that is read much faster changes little where the reply takes most of the time."""
        found = [x for model in ("Tiny", "Mid") for x in launches("present", model, prefill=1000.0) + launches("new", model, prefill=2000.0)]
        answer, _, rows, *_ = self.judge(found)
        self.assertEqual(answer, ft.NOT_FASTER)
        self.assertLess(rows[0].shorter, 1)

    def test_the_whole_task_has_the_reply_that_the_task_asks_for(self):
        x = dict(prompt_tokens=100, prefill_tps=100.0, decode_tps=64.0)
        for task, seconds in (("short-chat", 3), ("long-context-1024-gen256", 5), ("native-benchmark-1024x128", 3)):
            self.assertAlmostEqual(ft.whole(dict(x, task=task)), seconds, msg=task)

    def test_a_reply_of_another_length_is_no_gain(self):
        a, b = launches("present"), launches("new")
        for x in b:
            x["gen_tokens"] = 1
        self.assertAlmostEqual(ft.whole(a[0]), ft.whole(b[0]))

    def test_too_few_launches_write_nothing(self):
        found = self.two(1.5, 1.5)
        found[0]["out"] = "the reply was wrong"
        answer, reason, *_ = self.judge(found)
        self.assertEqual(answer, ft.OPEN)
        self.assertIn("Tiny, short-chat: 2 and 3", reason)
        self.assertEqual(list(self.place.iterdir()), [])

    def test_open_needs_three_more_starts_only_once(self):
        def night(day):
            new = launches("new", day=day)
            for x, f in zip(new, (1.01, .94, .92)):
                x.update(prefill_tps=100 * f, decode_tps=10 * f)
            return launches("present", day=day) + new

        first = night("2026-12-03")
        answer, reason, rows, *_ = self.judge(first)
        self.assertEqual((answer, rows[0].verdict, rows[0].counted), (ft.OPEN, ft.OVERLAP, (3, 3)))
        self.assertIn("once more with 3 more starts a side", reason)
        # Another session on the same day also counts.
        second = [dict(x, night="repeat") for x in first]
        answer, reason, rows, *_ = self.judge(first + second)
        self.assertEqual((answer, rows[0].verdict, rows[0].counted), (ft.NOT_FASTER, ft.OVERLAP, (6, 6)))
        self.assertIn("The present form stays", reason)

    def test_one_start_with_four_passes(self):
        def side(name, seconds):
            found = launches(name, n=4)       # the passes of a phone's launch share the time of its start
            return [dict(x, start=found[0]["start"], cold=i == 0, out="first pass" if i == 0 else "", prefill_tps=100 / seconds[i],
                         decode_tps=1e9) for i, x in enumerate(found)]

        answer, _, rows, *_ = self.judge(side("present", [10, 4, 1, 2]) + side("new", [10, 1, 1, 1]))
        self.assertEqual((answer, rows[0].counted), (ft.OPEN, (1, 1)))
        launches_by_night = [dict(x, night=str(n)) for n in range(3)
                             for x in side("present", [10, 4, 1, 2]) + side("new", [10, 1, 1, 1])]
        _, _, rows, *_ = self.judge(launches_by_night)
        self.assertEqual(rows[0].counted, (3, 3))
        self.assertAlmostEqual(rows[0].shorter, 50, places=4)

    def test_what_makes_one_start(self):
        """A phone's fixed-length record holds only the warm pass; its text record holds both passes at one time; the passes of an app and of a
        Linux computer differ in time."""
        def passes(platform, *marks):
            return [len(s) for s in ft.start_passes([dict(night="one", start=start, cold=cold) for start, cold in marks], platform)]

        self.assertEqual(passes("android", ("10:00", False), ("10:05", False), ("10:10", False)), [1, 1, 1])
        self.assertEqual(passes("android", ("10:00", True), ("10:00", False), ("10:05", False), ("10:05", True)), [2, 2])
        for platform in ("mac", "iphone", "linux"):
            self.assertEqual(passes(platform, ("10:00", True), ("10:01", False), ("10:02", False), ("10:05", True), ("10:06", False)), [3, 2], platform)

    def test_not_slower_margins_and_touching_ranges(self):
        for old, new in ((1.0, 1.02), (.1, .105)):
            with self.subTest(old=old):
                self.assertEqual(ft.speed_verdict([old] * 3, [new] * 3), ft.NOT_SLOWER)
                self.assertEqual(ft.speed_verdict([old] * 3, [new + .00001] * 3), ft.SLOWER)
        self.assertEqual(ft.speed_verdict([1, 1, 1.1], [1.1, 1.2, 1.2]), ft.OVERLAP)

    def test_the_tasks_that_the_rule_asks_for(self):
        """A setting that ran in the short chat alone has no answer yet, however fast it was there; a release and a slower form have one."""
        (self.root / "matrices/dashboard-longinput-v1-android-phone-8k-tiny-1b.cells").write_text("".join(
            f"android llama.cpp org/Tiny-1B-GGUF {task} file=Tiny-1B-Q4_K_M.gguf context-tokens=8192\n" for task in ("native-benchmark-7168x256", "long-context-8192-gen256")))
        setting = dict(row="cpu-threads", kind="forms", what="6 threads", pairs=None, runtime="llama.cpp")
        answer, reason, *_ = self.judge(self.two(1.5, 1.5), **setting)
        self.assertEqual((answer, reason), (ft.OPEN, "not measured yet: Tiny in long-context-1024-gen256, Tiny in native-benchmark-1024x256, "
                                            "Tiny in long-context-8192-gen256, Mid in long-context-1024-gen256"))
        self.assertEqual(list(self.place.iterdir()), [])
        self.assertEqual(self.judge(self.two(1.5, 0.5), **setting)[0], ft.SLOWER)
        every = dict(self.EVERY, Tiny=(*ft.TASKS, "long-context-8192-gen256"))
        self.assertEqual(self.judge(self.two(1.5, 1.5, every), **setting)[0], ft.FASTER)
        self.assertEqual(self.judge(self.two(1.5, 1.5))[0], ft.FASTER)      # a release
        repos = {"Tiny": "org/Tiny-1B-GGUF", "Mid": "org/Mid-2B-GGUF"}      # another program names the repositories
        with patch.object(ft.render_dashboard, "model_row", lambda name: name.removeprefix("org/").split("-")[0]):
            answer, reason, *_ = self.judge([dict(x, model=repos[x["model"]]) for x in self.two(1.5, 1.5)], **setting)
        self.assertEqual((answer, reason.count(" in ")), (ft.OPEN, 4))
        answer, reason, *_ = self.judge(self.two(1.5, 1.5), "cpu-snapdragon", "forms", "the Snapdragon file of b100", None, display="Another phone", runtime="llama.cpp")
        self.assertEqual(answer, ft.FASTER)
        self.assertIn("No schedule names Another phone, so nobody looked whether a weekly task is missing", reason)
        elsewhere = [dict(x, model="Nobody") if x["model"] == "Mid" else x for x in self.two(1.5, 1.5, every)]
        answer, reason, *_ = self.judge(elsewhere, "cpu-snapdragon", "forms", "the Snapdragon file of b100", None, runtime="llama.cpp")
        self.assertEqual(answer, ft.FASTER)
        self.assertIn("No weekly list of this place has Nobody, so nobody looked whether a task is missing", reason)

    def test_an_open_row_that_is_taken(self):
        """The `fastest` row of the place gets the form, the open one goes, and the lists get the build."""
        present = "android llama.cpp org/Tiny-1B-GGUF short-chat file=Tiny-1B-Q4_K_M.gguf"
        build = "engine-build=b100-snapdragon beside=b100-snapdragon"
        found = self.judge(self.two(1.5, 1.5, self.EVERY), "cpu-snapdragon", "forms", "the Snapdragon file of b100", [[present, f"{present} {build}"]])
        self.assertEqual((found[0], found[3]), (ft.FASTER, []))
        rows = self.apply()
        self.assertNotIn("cpu-snapdragon", rows)
        self.assertEqual((rows["cpu"]["form"], rows["cpu"]["shows"], rows["cpu"]["release"]), ("the Snapdragon file of b100", "engine_version~snapdragon", "b100"))
        self.apply("lists.patch")
        after = (self.root / "matrices/a.cells").read_text()
        self.assertIn("android llama.cpp org/Tiny-1B-GGUF short-chat file=Tiny-1B-Q4_K_M.gguf engine-build=b100-snapdragon   # a note\n", after)
        self.assertEqual(after.count("beside="), 0)
        self.assertEqual(after.count("engine-build=b100-snapdragon"), 9)      # six rows on the CPU, three on the GPU had it

    def test_an_open_row_that_is_not_taken(self):
        present = "android llama.cpp org/Tiny-1B-GGUF short-chat file=Tiny-1B-Q4_K_M.gguf"
        self.judge(self.two(1.0, 1.0, self.EVERY), "cpu-snapdragon", "forms", "x", [[present, f"{present} engine-build=b100-snapdragon beside=b100-snapdragon"]])
        rows = self.apply()
        self.assertEqual((rows["cpu-snapdragon"]["status"], rows["cpu-snapdragon"]["joins"], rows["cpu"]["form"]), ("not taken", "-", "the general file of b100"))
        self.assertFalse((self.place / "lists.patch").exists())

    def test_the_entry_of_a_new_build_comes_with_the_lists(self):
        git = ["git", "-c", "user.name=x", "-c", "user.email=x@example.org"]
        for command in (["init", "-q", "."], ["add", "-A"], ["commit", "-q", "-m", "x"]):
            subprocess.run([*git, *command], cwd=self.root, check=True)
        pins = json.loads(json.dumps(PINS))
        pins["llama.cpp"]["b300-snapdragon"] = {}
        (self.root / "android/engine-pins.json").write_text(json.dumps(pins))
        gpu = "android llama.cpp org/Tiny-1B-GGUF short-chat backend=gpu file=Tiny-1B-Q4_K_M.gguf"
        self.judge(self.two(1.5, 1.5), "gpu", what="b300", pairs=[[f"{gpu} engine-build=b100-snapdragon", f"{gpu} engine-build=b300-snapdragon beside=b300-snapdragon"]])
        subprocess.run(["git", "checkout", "-q", "--", "."], cwd=self.root, check=True)
        self.apply("lists.patch")
        self.assertIn("b300-snapdragon", json.loads((self.root / "android/engine-pins.json").read_text())["llama.cpp"])
        self.assertEqual((self.root / "matrices/a.cells").read_text().count("engine-build=b300-snapdragon"), 3)

    def test_a_list_of_two_phones_is_left_to_a_person(self):
        """The Snapdragon release moves on one phone; the list that another phone also reads is named."""
        gpu = "android llama.cpp org/Tiny-1B-GGUF short-chat backend=gpu file=Tiny-1B-Q4_K_M.gguf"
        (self.root / "matrices/shared.cells").write_text(f"{gpu} engine-build=b100-snapdragon\n")
        found = self.judge(self.two(1.5, 1.5), "gpu", what="b200", pairs=[[f"{gpu} engine-build=b100-snapdragon", f"{gpu} engine-build=b200-snapdragon beside=b200-snapdragon"]])
        self.assertEqual([x.split(":")[0] for x in found[3]], ["matrices/shared.cells is also the list of Other, which the trial did not measure"])
        self.apply("lists.patch")
        self.assertEqual((self.root / "matrices/a.cells").read_text().count("engine-build=b200-snapdragon"), 3)

    def test_a_list_of_a_phone_that_was_not_measured_stays(self):
        """The row speaks of every phone, and the trial ran on one."""
        self.write([line("cpu", devices="all")])
        present = "android llama.cpp org/Tiny-1B-GGUF short-chat backend=gpu file=Tiny-1B-Q4_K_M.gguf engine-build=b100-snapdragon"
        (self.root / "matrices/shared.cells").write_text(present.replace(" backend=gpu", "") + "\n")
        cpu = present.replace(" backend=gpu", "")
        found = self.judge(self.two(1.5, 1.5), pairs=[[cpu, cpu.replace("b100", "b200") + " beside=b200-snapdragon"]], what="b200")
        self.assertEqual(found[0], ft.FASTER)
        self.assertFalse(any("shared.cells" in x for x in (self.place / "lists.patch").read_text().splitlines()) if (self.place / "lists.patch").exists() else False)
        self.assertTrue(any(x.startswith("matrices/shared.cells is also the list of Other, which the trial did not measure") for x in found[3]))


class Records(unittest.TestCase):
    """Which of the two forms a record ran, on rows as scripts/build_summary.py makes them."""
    PRESENT = "android llama.cpp org/Tiny-1B-GGUF short-chat file=Tiny-1B-Q4_K_M.gguf"

    def read(self, pairs, rows):
        import build_summary
        import run_mac_matrix
        base = dict(task="short-chat", runtime="llama.cpp", model_id="org/Tiny-1B-GGUF", model_file="Tiny-1B-Q4_K_M.gguf", engine_version="b100", first_ever="",
                    cold_run="True", timestamp="2026-12-03T01:00:00", prompt_tokens="10", prefill_tps="1", decode_tps="1", device="no such device", run_flags="")
        with patch.object(run_mac_matrix, "campaign_records", lambda path: [(str(i), row, None) for i, row in enumerate(rows)]), \
                patch.object(build_summary, "device_row", lambda source, record, screens, raw_dirs: collections.defaultdict(str, {**base, **record})), \
                patch.object(build_summary, "as_csv_row", lambda row: row):
            return [(x["side"], x["out"]) for x in ft.launches_of(Path("."), {"pairs": pairs}, ["x"])]

    def test_a_phone_names_the_repository_before_the_file(self):
        """One file's name ends like the other's."""
        pairs = [[self.PRESENT.replace("Tiny-1B-Q4", "Q4"), self.PRESENT.replace("Tiny-1B-Q4", "own-Q4")]]
        self.assertEqual(self.read(pairs, [{"model_file": f"org_Tiny-1B-GGUF_{f}"} for f in ("Q4_K_M.gguf", "own-Q4_K_M.gguf")]), [("present", ""), ("new", "")])

    def test_two_builds(self):
        pairs = [[self.PRESENT, f"{self.PRESENT} engine-build=b100-snapdragon beside=b100-snapdragon"]]
        self.assertEqual(self.read(pairs, [{}, {"engine_version": "b100-snapdragon"}, {"task": "long-context-1024-gen256"}]), [("present", ""), ("new", "")])

    def test_two_files(self):
        pairs = [[self.PRESENT, "android llama.cpp other/files short-chat file=Tiny/Tiny-1B-Q4_0.gguf"]]
        self.assertEqual(self.read(pairs, [{}, {"model_id": "other/files", "model_file": "Tiny-1B-Q4_0.gguf"}]), [("present", ""), ("new", "")])

    def test_what_does_not_count(self):
        pairs = [[self.PRESENT, f"{self.PRESENT} engine-build=b200 beside=b200"]]
        got = self.read(pairs, [{"first_ever": "True"}, {"run_flags": "engine-exit-1"}, {"cold_run": "False"}, {}])
        self.assertEqual([side for side, _ in got], ["present"] * 4)
        self.assertEqual([bool(out) for _, out in got], [True, True, False, True])
        self.assertEqual(got[3][1], "the first pass of its process")


if __name__ == "__main__":
    unittest.main()

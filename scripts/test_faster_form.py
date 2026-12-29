"""A number whose runtime has a faster public form (methodology/fastest-forms.tsv, scripts/fastest_forms.py) says so on every page and in
./bench compare, and says it no longer once it ran in that form. A made-up table of ten lines and made-up numbers; no network, no device.

  python3 scripts/test_faster_form.py"""
import contextlib
import csv
import datetime
import io
import json
import os
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "history_page"), HERE]
import build_summary  # noqa: E402
import compare  # noqa: E402
import compare_screen  # noqa: E402
import digest  # noqa: E402
import fastest_forms as forms  # noqa: E402
import render_dashboard  # noqa: E402
import render_dashboard_html  # noqa: E402
import render_leaderboard as board  # noqa: E402
import standings  # noqa: E402
import test_history_page  # noqa: E402

patch.object(board.public_files, "not_public", return_value="").start()      # the made-up records name files that no table has

TRIED = ("tried_release", "tried_threads", "tried_flags", "tried_file")
SHORT, LONG, NATIVE = "short-chat", "long-context-1024-gen256", "native-benchmark-1024x256"
CELL = "android llama.cpp unsloth/Qwen3-0.6B-GGUF short-chat"
QWEN = {"model_id": "unsloth/Qwen3-0.6B-GGUF", "model_file": "Qwen3-0.6B-Q4_K_M.gguf"}


def line(id, platform, devices, processor, runtime, status, form, **x):
    base = {"package": "-", "proof": "measured in turns", "found": "as the source has it", "source": "results", "times": "-", "shows": "-", "release": "b200", "since": "-",
            "name": form, "against": "-", "checked_on": "2026-12-01", "trial": CELL, "joins": "replaces" if status in ("fastest", "open") else "-", "watch": "github:owner/engine"}
    base.update(dict.fromkeys(TRIED, "not tried" if status == "fastest" else "-"))
    if processor != "CPU":
        base["tried_threads"] = "-"
    return {"id": id, "platform": platform, "devices": devices, "processor": processor, "runtime": runtime, "status": status, "form": form, **base, **x}


TEN = [
    line("cpu", "android", "Galaxy S26", "CPU", "llama.cpp", "fastest", "b200, the Snapdragon file", since="not yet", shows="engine_version~snapdragon",
         times=f"Qwen3 0.6B @ {LONG}: prefill_tps 3 decode_tps <1.9; any @ {LONG}: prefill_tps any; Qwen3 0.6B @ short-chat: decode_tps <1.1"),
    line("cpu-q4_0", "android", "Galaxy S26", "CPU", "llama.cpp", "open", "a Q4_0 file", times="any: decode_tps 1.2", shows="model_file~q4_0", proof="measured once"),
    line("cpu-step", "android", "Pixel 8a", "CPU", "llama.cpp", "fastest", "b200 with -ub 60", since="not yet", shows="engine_command~-ub 60",
         times=f"any @ {LONG}: prefill_tps 1.7 ttft_ms 1.7"),
    line("cpu-other", "android", "Pixel 8a", "CPU", "llama.cpp", "open", "the Snapdragon file", proof="not measured", times="any: prefill_tps 5", shows="engine_version~snapdragon"),
    line("cpu-threads", "android", "Pixel 8a", "CPU", "llama.cpp", "slower", "nine threads", trial="-"),
    line("gpu", "android", "all", "GPU", "litert-lm", "fastest", "v0.21.0 with the new file", release="v0.21.0", since="always", times="LFM3 1.7B: decode_tps 1.33",
         shows="model_file!~mixed"),
    line("gpu-kept", "android", "all", "GPU", "litert-lm", "kept", "the old file", shows="model_file~mixed", found="the lists do not name the new file yet"),
    line("mac", "mac", "all", "GPU", "llama.cpp", "fastest", "b200, the release's framework", since="always"),
    line("mac-step", "mac", "all", "GPU", "llama.cpp", "open", "-ub 2048", proof="by its maker's words", times="any: prefill_tps any", shows="engine_command~-ub 2048"),
    line("mlx", "mac", "all", "GPU", "mlx-swift", "fastest", "3.33.0", release="3.33.0", since="2026-12-10", times="any: decode_tps 1.1", trial="-"),
]


def written(folder, lines, name="forms.tsv"):
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as fh:
        columns = [*forms.COLUMNS, *(c for c in ("name", "against", "package", *TRIED) if c not in forms.COLUMNS)]
        fh.write("# made up\n" + "\t".join(columns) + "\n" + "".join("\t".join(x[c] for c in columns) + "\n" for x in lines))
    return path


def row(platform, runtime, task, speed, minute=0, **extra):
    """One line of device-runs.csv."""
    return {**dict.fromkeys(build_summary.DEVICE_FIELDS, ""), "campaign": "results/raw/2026-12-05-fixture", "platform": platform,
            "timestamp": f"2026-12-05T01:{minute:02d}:00Z", "runtime": runtime, "engine_version": "b200", "task": task, "decode_tps": str(speed), "prefill_tps": "100.0",
            "ttft_ms": "300", "prompt_tokens": "1024", "gen_tokens": "256", "cold_run": str(platform == "android"), "context_tokens": "2048",
            "device": {"android": "SM-S942Q", "mac": "Mac16,9"}[platform], "harness_stamp": "cli+llama-bench-d1024", **QWEN, **extra}


class OnChip(unittest.TestCase):
    @patch.object(forms, "TABLE", "methodology/fastest-forms.tsv")
    def test_form_uses_the_stamp(self):
        """A number without the mark can still gain what the table's line says. One with the mark has it already."""
        line = next(x for x in forms.table() if x["id"] == "android-gpu-llama.cpp-on-chip")
        for task in (LONG, NATIVE):
            for mark in ("", "+onchip-attention"):
                run = row("android", "llama.cpp-gpu", task, 40, engine_version="b13642-snapdragon", harness_stamp="cli" + mark)
                one = run["runtime"], board.arm_row([run])
                want = 1 if mark else forms.factors(line, {**run, "model": "Qwen3 0.6B"})["decode_tps"]
                self.assertTrue(mark or want > 1)
                with self.subTest(task=task, mark=mark):
                    self.assertEqual(board.form_answer("android", task, one, "decode_tps").factor, want)


class Table(unittest.TestCase):
    """The made-up table in the place of the repository's own."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.use(TEN)

    def use(self, lines):
        table = patch.object(forms, "TABLE", written(self.folder, lines, f"forms-{len(os.listdir(self.folder))}.tsv") if lines else os.path.join(self.folder, "none"))
        table.start()
        self.addCleanup(table.stop)

    def found(self, platform, runtime, task, **extra):
        """(the id of the form, its gains) for one number."""
        form = board.faster_form(platform, task, runtime, board.arm_row([row(platform, runtime, task, 20, **extra)]))
        return form and (form.line["id"], form.gains)


class TheRule(Table):
    def test_a_version_that_nobody_knows_has_no_number(self):
        for text in ("unknown", "unknown (b13368?)", "unknown (litert-lm.exe unmatched in v0.21.0)"):
            self.assertIsNone(forms.numbers(text), text)
            self.assertTrue(forms.older(text, "v0.21.0"), text)     # it is not taken for the release
        self.assertEqual([forms.numbers(text) for text in ("v0.21.0", "b13368-snapdragon")], [(0, 21, 0), (13368,)])

    def test_a_number_in_another_form_and_one_in_that_form(self):
        self.assertEqual(self.found("android", "llama.cpp", LONG), ("cpu", {"prefill_tps": 3.0}))
        self.assertEqual(self.found("android", "llama.cpp", LONG, engine_version="b200-snapdragon"), ("cpu-q4_0", {"decode_tps": 1.2}), "the next one that is known")
        self.assertIsNone(self.found("android", "llama.cpp", LONG, engine_version="b200-snapdragon", model_file="Qwen3-0.6B-Q4_0.gguf"))
        self.assertIsNone(self.found("android", "llama.cpp", LONG, engine_version="b201-snapdragon", model_file="Qwen3-0.6B-Q4_0.gguf"), "a newer release is no older form")
        self.assertEqual(self.found("android", "llama.cpp", LONG, engine_version="b199-snapdragon")[0], "cpu")

    def test_the_factor_is_the_one_of_the_model_and_the_task(self):
        self.assertEqual(self.found("android", "llama.cpp", LONG, model_id="unsloth/Qwen3-1.7B-GGUF"), ("cpu", {"prefill_tps": None}))
        self.assertEqual(self.found("android", "llama.cpp", SHORT), ("cpu-q4_0", {"decode_tps": 1.2}), "a bound is no gain, so the Snapdragon file is none for a short chat")
        self.assertIsNone(self.found("android", "litert-lm-gpu", LONG, engine_version="v0.21.0", model_id="litert-community/Qwen3-0.6B", model_file="mixed.litertlm"))

    def test_what_nobody_measured_and_what_was_slower_is_no_faster_form(self):
        self.assertEqual(self.found("android", "llama.cpp", LONG, device="Pixel 8a"), ("cpu-step", {"prefill_tps": 1.7, "ttft_ms": 1.7}))
        self.assertIsNone(self.found("android", "llama.cpp", SHORT, device="Pixel 8a"))

    def test_a_place_or_device_without_a_line_and_a_checkout_without_the_table(self):
        self.assertIsNone(self.found("android", "llama.cpp", LONG, device="Pixel 11 Pro"))
        self.assertIsNone(self.found("android", "llama.cpp-gpu", LONG))
        self.use(None)
        self.assertEqual(forms.table(), [])
        self.assertIsNone(self.found("android", "llama.cpp", LONG))

    def test_the_command_in_the_records_says_the_prompt_step(self):
        a = board.arm_row([row("android", "llama.cpp", LONG, 20, n, device="Pixel 8a", source="r.jsonl", source_record=f"line:{n}") for n in (1, 2)])
        for commands, want in ((["x -ub 60 -t 4", "x -ub 60 -t 4"], None), (["x -ub 60 -t 4", "x -t 4"], "cpu-step"), (["", ""], "cpu-step")):
            records = {f"line:{n}": {"conditions": {"engineCommand": c}} for n, c in enumerate(commands, 1)}
            with patch.object(board, "_raw_file", lambda source: records):
                form = board.faster_form("android", LONG, "llama.cpp", a)
            self.assertEqual(form and form.line["id"], want, commands)
        with patch.object(board, "_raw_file", lambda source: None):
            self.assertEqual(board.faster_form("android", LONG, "llama.cpp", a).line["id"], "cpu-step", "a record that is not here says nothing")

    def test_all_conditions_of_a_group_and_one_group_are_enough(self):
        shows = forms.read_shows("engine_version~b200; model_file!~mixed or runtime~vulkan")
        for row, want in (({"engine_version": "b200", "model_file": "new"}, True), ({"engine_version": "b200", "model_file": "mixed"}, False), ({"engine_version": "b100", "model_file": "new"}, False),
                          ({"engine_version": "b100", "model_file": "mixed", "runtime": "llama.cpp-Vulkan"}, True), ({}, False)):
            self.assertEqual(forms.fits(shows, row), want, row)

    def test_a_day_decides_where_no_column_says_it(self):
        mlx = dict(engine_version="3.33.0", model_id="mlx-community/Qwen3-0.6B-4bit", model_file="")
        self.assertEqual(self.found("mac", "mlx-swift", LONG, **mlx), ("mlx", {"decode_tps": 1.1}))
        self.assertIsNone(self.found("mac", "mlx-swift", LONG, timestamp="2026-12-10T01:00:00Z", **mlx))

    def test_a_row_that_is_kept_in_another_form_says_why(self):
        old = dict(engine_version="v0.21.0", model_id="litert-community/LFM3-1.7B-LiteRT", model_file="LFM3-1.7B_mixed_int4.litertlm")
        form = board.faster_form("android", LONG, "litert-lm-gpu", board.arm_row([row("android", "litert-lm-gpu", LONG, 20, **old)]))
        self.assertEqual(forms.sentence(form, "LiteRT-LM"), "A faster public form of LiteRT-LM is known; this number was not measured in it. The form: v0.21.0 with the new file. Where it was measured, it was up to 1.33 "
                         f"times as fast at the reply (measured in turns; gpu in {forms.TABLE}). Why such rows still run another form: the lists do not name the new file yet.")
        self.assertIsNone(self.found("android", "litert-lm-gpu", LONG, **{**old, "model_file": "LFM3-1.7B_int4.litertlm"}))

    def test_what_our_own_runs_have_shown_is_told_from_what_the_maker_says(self):
        rows = [("mac", "llama.cpp", {}, "it has not been measured here yet"), ("android", "llama.cpp", {}, "this number was not measured in it")]
        for platform, runtime, extra, want in rows:
            form = board.faster_form(platform, LONG, runtime, board.arm_row([row(platform, runtime, LONG, 20, **extra)]))
            self.assertTrue(forms.sentence(form, "llama.cpp").startswith(f"A faster public form of llama.cpp is known; {want}. The form: "))

    def test_a_gain_of_another_model_or_phone_is_not_said_of_this_one(self):
        times = "Qwen3 0.6B: prefill_tps 5.5; any: prefill_tps ~5.5 ttft_ms ~5.5 decode_tps any"
        lines = forms.load(written(self.folder, [line("a", "android", "all", "CPU", "llama.cpp", "fastest", "b200", since="not yet", times=times, shows="engine_version~snapdragon")]))
        at = {"place": ("android", "CPU", "llama.cpp"), "shown": "Pixel 8a", "task": LONG, "day": "2026-12-11", "engine_version": "b200"}
        self.assertEqual(forms.size_words(forms.known({**at, "model": "Qwen 3 0.6B"}, lines)), "Where it was measured, it was up to 5.5 times as fast at the prompt")
        self.assertEqual(forms.size_words(forms.known({**at, "model": "Qwen 3 4B"}, lines)), "With another model, device or text it was up to 5.5 times as fast at the prompt and the "
                         "first token, and here that is not measured; how much faster it is at the reply is not known for this model")

    def test_the_factors_of_several_forms_become_one(self):
        of = lambda joins, factor: ({"joins": joins}, {"decode_tps": factor})  # noqa: E731
        for pairs, want in (([], 1), ([of("replaces", 1.2), of("replaces", 1.5)], 1.5), ([of("replaces", 1.2), of("adds", 1.5)], 1.8), ([of("replaces", 1.2), of("adds?", 1.5)], 1.8),
                            ([of("replaces", None), of("adds", 1.5)], None), ([of("adds, another file", 2.0), of("adds, another file", 3.0), of("replaces", 1.5)], 4.5),
                            ([of("-", 3.0)], 1)):
            self.assertEqual(forms.joined(pairs, "decode_tps")[0], want, pairs)
        self.assertEqual(forms.joined([of("replaces", 1.2)], "prefill_tps"), (1, []))

    def test_the_words_of_the_size(self):
        size = lambda proof="measured in turns", **gains: forms.size_words(forms.Form({"proof": proof}, gains, None))  # noqa: E731
        self.assertEqual(size(prefill_tps=5.3, ttft_ms=5.3, decode_tps=1.5), "Where it was measured, it was up to 5.3 times as fast at the prompt and the first token, up to 1.5 times at the reply")
        self.assertEqual(size(prefill_tps=None), "How much faster it is at the prompt is not known for this model")
        self.assertEqual(size("by its maker's words", prefill_tps=3.0), "It is up to 3 times as fast at the prompt")
        self.assertEqual(size(prefill_tps=2.0, decode_tps=None), "Where it was measured, it was up to 2 times as fast at the prompt; how much faster it is at the reply is not known for this model")

    def test_where_a_new_form_would_come_out(self):
        for watch, want in (("github:owner/engine; pypi:mlx-lm", ["github:owner/engine", "pypi:mlx-lm"]), ("github:owner/models@main", ["github:owner/models@main"]),
                            ("hub:owner/a-model; maven:com.maker.engine:engine-android", ["hub:owner/a-model", "maven:com.maker.engine:engine-android"])):
            self.assertEqual(forms.load(written(self.folder, [{**TEN[0], "watch": watch}], "watch.tsv"))[0]["watch"], want)
        for bad in ("owner/engine", "github:engine", "github:owner/engine@", "github:owner/engine, pypi:x"):
            with self.assertRaisesRegex(forms.Broken, "watch"):
                forms.load(written(self.folder, [{**TEN[0], "watch": bad}], "watch.tsv"))

    def test_a_table_that_is_not_whole_is_an_error(self):
        for bad in (dict(times="any: decode_tps 0.9"), dict(times="any: decode_tps <1"), dict(proof="heard"), dict(shows="engine_version b200"), dict(since="-")):
            with self.subTest(bad=bad), self.assertRaises(forms.Broken):
                forms.load(written(self.folder, [{**TEN[0], **bad}], "bad.tsv"))

    def test_a_package_that_is_recorded_by_its_commit_has_its_release(self):
        commit, before, tag = "0a1b2c3d" * 5, "f" * 40, "3.33.0=0a1b2c3d0a1b"
        for version, want in ((commit, False), ("3.33.0", False), ("3.34.1", False), ("3.31.4", True), (before, True), ("", True), (None, True)):
            self.assertEqual(forms.older(version, tag), want, version)
        lines = forms.load(written(self.folder, [line("mlx", "mac", "all", "GPU", "mlx-swift", "fastest", "3.33.0", release=tag, since="2026-12-10", times="any: decode_tps 1.1", trial="-")]))
        for version, want in ((commit, "fastest"), (before, "faster")):
            at = {"place": ("mac", "GPU", "mlx-swift"), "shown": "Mac", "model": "Qwen3 0.6B", "task": LONG, "day": "2026-12-11", "engine_version": version}
            self.assertEqual(forms.state(at, lines), want)

    def test_an_open_line_with_a_gain_says_which_rows_ran_it(self):
        for shows, times in (("-", "any: prefill_tps 1.2"), ("-", "any: prefill_tps <1.2")):
            with self.assertRaisesRegex(forms.Broken, "how does a record say that it ran this form"):
                forms.load(written(self.folder, [line("a", "mac", "all", "CPU", "llama.cpp", "open", "x", shows=shows, times=times)]))
        self.assertEqual(len(forms.load(written(self.folder, [line("a", "mac", "all", "CPU", "llama.cpp", "open", "x")]))), 1)

    def test_a_column_of_another_reader_changes_nothing(self):
        path = os.path.join(self.folder, "wide.tsv")
        head = ("kind", *reversed(forms.COLUMNS), "price")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join("\t".join(x) for x in (head, *([{"kind": "", "price": "a:b; c:d", **one}[c] for c in head] for one in TEN))) + "\n")
        wide = forms.load(path)
        self.assertEqual([{k: v for k, v in x.items() if k not in ("kind", "price")} for x in wide], [{k: v for k, v in x.items() if k in forms.COLUMNS} for x in forms.table()])
        self.assertEqual((wide[0]["kind"], wide[0]["price"]), ("", "a:b; c:d"))
        for missing in ("since", "times"):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\t".join(c for c in head if c != missing) + "\n")
            with self.assertRaises(forms.Broken):
                forms.load(path)

    def test_the_count_of_a_page(self):
        lines = forms.table()
        def state(platform, runtime, task, **extra):
            return forms.state(*board.form_row(platform, task, runtime, board.arm_row([row(platform, runtime, task, 20, **extra)])))
        self.assertEqual([state("android", "llama.cpp", LONG), state("android", "litert-lm-gpu", LONG, engine_version="v0.21.0"),
                          state("android", "litert-lm-gpu", LONG, engine_version="v0.19.0"), state("mac", "executorch-mlx", LONG)], ["faster", "fastest", "open", ""])
        self.assertEqual(len(lines), 10)
        self.assertEqual(forms.count_words({"faster": 2, "fastest": 1200, "open": 3, "": 1}),
                         "Of the 1,206 numbers in these tables, 1,200 ran the fastest public form of their runtime that is known for their device and processor. Of the others, 2 ran "
                         "another form, and a faster one is known (⇡; its note says what is known of it); 3 ran another release, file or setting, and what the fastest form would change there is not "
                         "measured; 1 have no known fastest form to be held against.")
        self.assertEqual(forms.count_words({"fastest": 2}), "All 2 numbers in these tables ran the fastest public form of their runtime that is known for their device and processor.")
        self.assertEqual([forms.count_words(x) for x in ({}, {"": 7})], ["", ""], "without a table nothing is said")


class ThePages(Table):
    ROWS = [row("android", "llama.cpp", SHORT, 20.5), row("android", "litert-lm-gpu", SHORT, 30.5, engine_version="v0.21.0", model_id="litert-community/Qwen3-0.6B",
            model_file="a.litertlm"), row("mac", "llama.cpp", SHORT, 90.5)]

    def leaderboard(self, rows):
        with patch.object(board, "load", lambda name: rows if name == "device-runs.csv" else []), patch.object(board, "structural_exclusions", lambda: {}), \
             patch.object(board, "beside_tags", lambda: ({}, {})):
            return board.generate()

    def test_the_leaderboard_marks_the_number_and_names_the_form_below(self):
        text = self.leaderboard(self.ROWS)
        mine, = (x for x in text.splitlines() if x.startswith("| llama.cpp (CPU) |"))
        self.assertRegex(mine, r"\| — \| 20\.5[^|]* ⇡\d \|")
        self.assertRegex(mine, r"\| 100\.0 \| 300\.0 \|", "the form is not known to be faster at the prompt of a short chat")
        self.assertRegex(next(x for x in text.splitlines() if "| litert-lm-gpu (GPU) |" in x), r"\| 30\.5[^|⇡]*\|")
        self.assertRegex(text, r"\n- ⇡\d A faster public form of llama\.cpp is known; this number was not measured in it\. The form: a Q4_0 file\. Where it was measured, it was up to 1\.2 times as fast at the reply \(measured once;")
        self.assertIn("\nOf the 3 numbers in these tables, 1 ran the fastest public form of their runtime that is known", text)
        self.assertLess(text.index("Of the 3 numbers"), text.index("## mac"))

    def test_the_mark_goes_when_the_row_ran_in_that_form(self):
        text = self.leaderboard([dict(r, model_file="Qwen3-0.6B-Q4_0.gguf", engine_version="b200-snapdragon") if r["platform"] == "android" and "GGUF" in r["model_id"] else r
                                 for r in self.ROWS[:2]])
        self.assertNotIn("⇡", text)
        self.assertIn("All 2 numbers in these tables ran the fastest public form", text)

    def test_without_the_table_the_page_makes_no_claim(self):
        self.use(None)
        text = self.leaderboard(self.ROWS)
        self.assertNotIn("⇡", text)
        self.assertNotIn("fastest public form", text)

    def test_the_head_of_the_page_claims_nothing_for_every_row(self):
        old = board.HEADER.replace(", because a comparison is only\nfair when the recipe is visible.",
                                   ": arms run at their own best\navailable build, which is only a fair comparison when the recipe is visible.")
        self.assertNotEqual(old, board.HEADER)
        target = os.path.join(self.folder, "LEADERBOARD.md")
        for before in (None, old + board.BEGIN + "\n" + board.END + "\n"):
            if before:
                with open(target, "w", encoding="utf-8") as fh:
                    fh.write(before)
            with patch.object(board, "TARGET", target), patch.object(board, "generate", lambda: f"{board.BEGIN}\n{board.END}\n"), patch.object(sys, "argv", ["x"]), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(board.main(), 0)
            with open(target, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), f"{board.HEADER}{board.BEGIN}\n{board.END}\n")
            os.unlink(target)
        self.assertNotIn("best", board.HEADER)

    def test_both_dashboards_mark_the_cell_and_name_the_form(self):
        summary, matrix = os.path.join(self.folder, "device-runs.csv"), os.path.join(self.folder, "fixture.cells")
        rows = [row("android", "llama.cpp", LONG, 20.5), row("android", "litert-lm-gpu", LONG, 30.5, engine_version="v0.21.0", model_id="litert-community/Qwen3-0.6B")]
        with open(summary, "w", newline="") as fh:
            out = csv.DictWriter(fh, fieldnames=build_summary.DEVICE_FIELDS)
            out.writeheader()
            out.writerows(rows)
        with open(matrix, "w") as fh:
            fh.write(f"android llama.cpp {QWEN['model_id']} {LONG}\nandroid litert-lm litert-community/Qwen3-0.6B {LONG} backend=gpu\n")
        today = datetime.date(2026, 12, 6)
        with patch.object(render_dashboard, "SUMMARY_CSV", summary), patch.object(render_dashboard, "ROOT", self.folder), patch.object(render_dashboard_html, "SUMMARY_CSV", summary):
            cells, _ = render_dashboard.build(matrix, os.path.join(self.folder, "no-schedule.json"), 10, today)
            md = render_dashboard.render_md(cells, matrix, 10, today)
            page = render_dashboard_html.render(json.loads(json.dumps(cells)), {}, "2026-12-06T00:00:00", 10, [], False, "")
            render_dashboard.write_outputs(cells, md, os.path.join(self.folder, "D.md"), self.folder)
        by = {c["arm"]: c for c in cells}
        self.assertEqual({arm: (c["faster_form"], c["faster_form_at"]) for arm, c in by.items()}, {"llama.cpp": ("cpu", ["prefill_tps"]), "litert-lm-gpu": ("", [])})
        grid, detail = (next(x for x in md.splitlines() if x.startswith(start)) for start in ("| **Qwen 3 0.6B**", "| Qwen 3 0.6B | llama.cpp "))
        self.assertRegex(grid, r"30\.5[^|⇡]*\| 20\.5[^|]* ⇡1[^|]*\|")
        self.assertRegex(detail, r"\| 20\.5[^|⇡]*\|.*\| 100\.0 \(the engine's own, first pass\) ⇡1 \| 300 \|")
        self.assertRegex(md, r"\n- ⇡1 A faster public form of llama\.cpp is known; .*Where it was measured, it was up to 3 times as fast at the prompt \(measured in turns; cpu in ")
        self.assertEqual(page.count("⇡1 a faster public form is known</span>"), 1)
        self.assertEqual(page.count("<li>⇡1 A faster public form of llama.cpp is known; "), 1)
        with open(os.path.join(self.folder, "dashboard-v1.csv"), newline="") as fh:
            self.assertEqual([c["faster_form"] for c in csv.DictReader(fh)], ["cpu", ""])
        self.assertIn(" `⇡1` = a faster public form of the runtime is known; ", md)
        self.assertIn("· ⇡1 = a faster public form of the runtime is known; ", page)
        bare = [{k: v for k, v in c.items() if not k.startswith("faster_form")} for c in cells]      # as without the table, and as cells written before this
        self.assertNotIn("⇡", render_dashboard_html.render(bare, {}, "2026-12-06T00:00:00", 10, [], False, ""), "nor in the legend")
        self.assertNotIn("⇡", render_dashboard.render_md(bare, matrix, 10, today), "nor in the legend")


class TheWeek(test_history_page.HistoryPage):
    """bench page and bench digest on made-up records: one phone, LiteRT-LM and llama.cpp side by side."""
    TABLE = [line("s26", "android", "Galaxy S26", "GPU", "llama.cpp", "fastest", "b300, the Snapdragon file", release="b300", since="not yet", shows="engine_version~snapdragon",
                  times="any: prefill_tps 2.1 ttft_ms 2.1")]
    PHONE = {**test_history_page.PHONE, "modelIdentifier": "SM-S942Q", "ddp": {}}

    def both(self, version, table=TABLE):
        """(digest, page) after one session with this version of llama.cpp."""
        with tempfile.TemporaryDirectory() as folder:
            self.results = test_history_page.Results(folder)
            self.results.session("2026-12-05", [("litert-lm-gpu", "v0.21.0", 50.0, 900.0), ("llama.cpp-gpu", version, 40.0, 500.0)], run="0001")
            with patch.object(forms, "TABLE", written(folder, table) if table else os.path.join(folder, "none")), \
                 patch.object(board, "_shown_devices", lambda: {"SM-S942U1 (DDP m1q-36)": "Galaxy S26", "SM-S942U1": "Galaxy S26"}):
                return self.digest()[0], self.page()

    def test_the_week_s_page_and_digest(self):
        text, page = self.both("b299")
        self.assertIn("; a faster public form of llama.cpp is known.", text)
        self.assertIn('<tr id="tried-s26">', page)
        self.assertIn('<td data-label="threads">—</td>', page)
        self.assertIn("<li>※ another form measured faster: Qwen3-0.6B (llama.cpp)</li>", page)
        self.assertRegex(page, r"A faster public form of llama\.cpp is known; this number was not measured in it\. The form: b300, the Snapdragon file\. Where it was measured, it was up to 2\.1 times as fast at the prompt")
        self.assertRegex(page, r'>500(</a>)?<span class="note">')
        # The older release is marked even at decode, where this trial reported no gain.
        self.assertRegex(page, r'>40\.0(</a>)?<span class="note">')
        self.assertIn("older version b299", page)
        self.assertNotIn("times as fast at the reply", page)
        for version, table in (("b300-snapdragon", self.TABLE), ("b299", None)):
            text, page = self.both(version, table)
            self.assertNotIn("faster public form", text + page, version)

    def test_the_digest_counts_where_it_only_counts(self):
        rows = [{"names": names} for names in (["llama.cpp"], ["llama.cpp", "MLX"], [])]
        with patch.object(digest, "not_fastest", lambda r: r["names"]):
            self.assertEqual(digest._faster_count(rows), " In 2 of them a faster public form of a runtime is known: llama.cpp in 2 and MLX in 1.")
            self.assertEqual(digest._faster_words(rows[1]), "; a faster public form of llama.cpp and MLX is known")
            self.assertEqual((digest._faster_count(rows[2:]), digest._faster_words(rows[2])), ("", ""))


for name in [n for n in dir(test_history_page.HistoryPage) if n.startswith("test_")]:
    setattr(TheWeek, name, None)      # its helpers are used here, its tests run in their own file


class Compare(Table):
    FILE = {"runtime": "llama.cpp", "model_id": "ggml-org/Qwen3-0.6B-GGUF", "repo": "ggml-org/Qwen3-0.6B-GGUF", "file": "Qwen3-0.6B-Q4_0.gguf", "ref": "x", "bytes": 1}

    def test_a_plan_says_which_form_it_does_not_run(self):
        said, = compare.slower_forms([self.FILE], {"llama.cpp": "b200"}, "mac")
        self.assertEqual(said, "A faster public form of llama.cpp is known; this comparison runs b200 and the listed file. The form: -ub 2048. How much faster it is at the prompt is not "
                         f"known for this model (by its maker's words; mac-step in {forms.TABLE}).")
        self.assertEqual(compare.slower_forms([self.FILE], {}, "mac"), [], "no program here yet: its version is not known")
        self.assertEqual(compare.slower_forms([self.FILE], {"llama.cpp": "b200"}, "linux"), [])
        out = io.StringIO()
        screen = compare_screen.Screen()
        screen.out = out
        with contextlib.redirect_stdout(io.StringIO()):
            screen.plan({"base": "Qwen/Qwen3-0.6B"}, "w4", [self.FILE], [], {"llama.cpp": "b200"}, machine="on this Mac", forms=[said])
        self.assertIn(f"\n  {said}\n", out.getvalue())

    def test_a_phone_s_plan_reads_the_build_of_the_row_or_the_pinned_one(self):
        cell = f"android llama.cpp {QWEN['model_id']} {LONG} file={QWEN['model_file']}"
        said = compare.slower_phone_forms("s26", "android", [(cell, {"runtime": "llama.cpp", "file": QWEN["model_file"]})])
        self.assertEqual(len(said), 1, said)
        self.assertRegex(said[0], r"this comparison runs b\d+ and the listed file\. The form: b200, the Snapdragon file\. Where it was measured, it was up to 3 times as fast at the prompt")
        said = compare.slower_phone_forms("s26", "android", [(cell.replace("Q4_K_M", "Q4_0") + " engine-build=b200-snapdragon", {"runtime": "llama.cpp"})])
        self.assertEqual(said, [])

    def test_the_texts_of_a_plan_give_a_form_one_sentence(self):
        self.use([dict(TEN[0], times=f"Qwen3 0.6B @ {LONG}: prefill_tps 3; Qwen3 0.6B @ {NATIVE}: prefill_tps ~3 decode_tps 1.1"),
                  dict(TEN[0], id="linux", platform="linux", devices="all", times=f"Qwen3 0.6B @ {LONG}: prefill_tps 3; Qwen3 0.6B @ {NATIVE}: prefill_tps ~3 decode_tps 1.1")])
        whole = "Where it was measured, it was up to 3 times as fast at the prompt, up to 1.1 times at the reply (measured in turns"
        cell = f"android llama.cpp {QWEN['model_id']} %s file={QWEN['model_file']}"
        for tasks in ((NATIVE, LONG), (LONG, NATIVE)):
            said, = compare.slower_phone_forms("s26", "android", [(cell % task, {"runtime": "llama.cpp"}) for task in tasks])
            self.assertIn(whole, said)
            said, = compare.slower_forms([self.FILE], {"llama.cpp": "b200"}, "linux", tasks=tasks)
            self.assertIn(whole, said)

    def test_a_report_says_it_under_the_table(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            compare.print_slower_forms("android", LONG, {name: ("llama.cpp", board.arm_row([row("android", "llama.cpp", LONG, 20, engine_version=v)]))
                                                         for name, v in (("one", "b200"), ("two", "b200"))})
        self.assertEqual(out.getvalue().count("A faster public form of llama.cpp is known; it was not measured here. The form: b200, the Snapdragon file."), 1)


if __name__ == "__main__":
    unittest.main()

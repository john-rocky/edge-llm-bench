#!/usr/bin/env python3
"""Device-free checks of pair_orders.py: the lines say what render_leaderboard.order says, of the runs that a page names.

  python3 scripts/test_pair_orders.py
"""
import contextlib
import csv
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import build_summary  # noqa: E402
import pair_orders  # noqa: E402
import render_leaderboard as board  # noqa: E402
from test_same_state import FOUR, FULL, LONG, PURE, SHORT, UNREAD, row  # noqa: E402

OLD, NEW = "results/raw/2026-12-22-fixture-mac", "results/raw/2026-12-23-fixture-mac"
LITERT, LLAMA, OTHER_FILE = ("litert-lm", FOUR), ("llama.cpp", PURE), ("llama.cpp", UNREAD)


def runs(campaign, *sides):
    """Rows of one day on a Mac's GPU. sides: ((arm, file), reply speed), each with one first pass and three later ones."""
    day = os.path.basename(campaign)[:10]
    return [row("mac", arm, SHORT, i == 0, speed + i / 100, campaign=campaign, **file, timestamp=f"{day}T01:{10 * n + i:02d}:00Z")
            for n, ((arm, file), speed) in enumerate(sides) for i in range(4)]


def cell(campaign, side, speed, **more):
    """A cell of a page with the number of those runs."""
    arm, file = side
    return {"platform": "mac", "device": "FIXTURE-MAC", "task": SHORT, "arm": arm, "runtime": board.ENGINES[arm], "model": "Qwen3-1.7B",
            "model_id": file["model_id"], "artifact_file": "", "context_tokens": "2048", "engine": "v1", "raw_path": campaign, "decode_tps": speed, **more}


class Orders(unittest.TestCase):
    def test_mac_llama_cpu_reads_the_pin_with_a_newer_release_beside_it(self):
        pin = board._pin("mac", "llama.cpp")
        newer = f"b{int(pin[1:]) + 1}"
        rows = [dict(r, engine_version=version) for version in (pin, newer)
                for r in runs(NEW, (("llama.cpp-cpu", PURE), 20))]
        self.assertEqual({r["engine_version"] for r in board.latest_session(rows)[0]}, {pin})

    def test_an_order_from_an_older_set_names_it(self):
        """The rows stand on two sets; both ran on the older day. `times` is of that day, and a page reads only sets that it may show."""
        both, MLX = "results/raw/2026-12-20-dashboard-fixture-mac", ("mlx-swift", FOUR)
        rows = [dict(r, harness_stamp="cli+litert-cap-engine") for r in runs(both, (LITERT, 100), (MLX, 150)) + runs(NEW, (LITERT, 104))]
        for r in rows:
            if r["runtime"] == "litert-lm" and r["campaign"] == both:
                r.update(reply_tps=r["decode_tps"], reply_least_tps="100", reply_most_tps="103")
        with mock.patch.object(board, "_sittings_differ", lambda: {}):
            got = self.lines(rows)[0]["decode_tps"]
            self.assertEqual(got["clocks"]["reply_span_pct"], 3)
            clocks = got["clocks"]
            self.assertEqual((got["leads"], got["times"], got["set"], [r["campaign"] for r in got["rows"]]),
                             (1, 1.5, os.path.basename(both), [os.path.basename(x) for x in (NEW, both)]))
            page = [cell(NEW, LITERT, 104.02), cell(both, MLX, 150.02)]
            got = self.lines(rows, page)[0]["decode_tps"]
            self.assertEqual(got["clocks"], clocks)
            self.assertEqual((got["leads"], got["set"]), (1, os.path.basename(both)))
            # a trial's folder is no set of the page, but it is where one of its rows stands
            trial = [dict(r, campaign=OLD) if r["campaign"] == both else r for r in rows]
            self.assertEqual([self.lines(trial, [page[0], cell(OLD, MLX, 150.02)])[0]["decode_tps"][k] for k in ("leads", "set")], [1, os.path.basename(OLD)])

    def lines(self, rows, cells=None, questions=None, code=0, flags=()):
        """What the command writes for these rows: {metric: line}, and its words on stderr."""
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            args = ["--summary", os.path.join(tmp, "device-runs.csv"), *flags]
            with open(args[1], "w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, build_summary.DEVICE_FIELDS)
                writer.writeheader()
                writer.writerows(rows)
            for name, content in (("cells", cells and {"cells": cells}), ("questions", questions and {"holds": questions})):
                if content:
                    args += [f"--{name}", os.path.join(tmp, name + ".json")]
                    pathlib.Path(args[-1]).write_text(json.dumps(content), encoding="utf-8")
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                self.assertEqual(pair_orders.main(args), code, err.getvalue())
        found = [json.loads(line) for line in out.getvalue().splitlines()]
        if "--untold" in flags:
            self.assertEqual(found.pop(), len(found))
        self.assertEqual(len(found), len({x["metric"] for x in found}))
        return {x["metric"]: x for x in found}, err.getvalue()

    def pair(self, campaign, *sides, **more):
        """The reply speeds of two sides, as a page shows them."""
        cells = [cell(campaign, side, speed + 0.02) for side, speed in sides]
        return self.lines(runs(campaign, *sides), cells, **more)[0]["decode_tps"]

    def test_untold_reads_the_older_launches_even_when_the_sentence_is_gone(self):
        mlx = ("mlx-swift", FOUR)
        rows = runs(OLD, (LITERT, 100), (mlx, 150)) + runs(NEW, (LITERT, 104))
        rows += [dict(r, timestamp=r["timestamp"].replace("T01", "T02")) for r in runs(OLD, (mlx, 150)) + runs(NEW, (LITERT, 104))]
        rows = [dict(r, harness_stamp="cli+litert-cap-engine") for r in rows]
        with mock.patch.object(board, "_sittings_differ", lambda: {}):
            line = self.lines(rows)[0]["decode_tps"]
            self.assertEqual(line["set"], os.path.basename(OLD))
            self.assertIn("LiteRT-LM had 1 launch of 3 counted passes and MLX had 2 launches of 3 counted passes", line["notes"])
            self.assertEqual(self.lines(rows, flags=["--untold"])[0], {})
            with mock.patch.object(board, "order_notes", return_value=[]):
                found = self.lines(rows, code=1, flags=["--untold"])[0]
                self.assertEqual(found["decode_tps"]["untold"], ["launches and passes"])

    def test_untold_finds_a_missing_word_about_other_programs(self):
        rows = [dict(r, harness_stamp="cli+litert-cap-engine") for r in runs(NEW, (LITERT, 100), (("mlx-swift", FOUR), 150))]
        with mock.patch.object(board, "before_launch", lambda a, metric: 1.5 if a["warm"] < 125 else 0):
            self.assertEqual(self.lines(rows, flags=["--untold"])[0], {})
            notes = board.order_notes

            def without_load(*args):
                return [n for n in notes(*args) if "other programs" not in n]

            with mock.patch.object(board, "order_notes", without_load):
                found = self.lines(rows, code=1, flags=["--untold"])[0]
                self.assertEqual(found["decode_tps"]["untold"], ["other programs"])

    def test_a_build_between_releases_is_in_no_count(self):
        for arm in ("litert-lm", "llama.cpp", "core-ai"):
            side = (arm, {**(PURE if arm == "llama.cpp" else FOUR), "engine_version": "1.0.0-10-gbd3c539"})
            other = LLAMA if arm != "llama.cpp" else LITERT
            rows = runs(NEW, (side, 200), (other, 20))
            lines, _ = self.lines(rows, [cell(NEW, side, 200.02, engine=side[1]["engine_version"]), cell(NEW, other, 20.02)])
            got = lines["decode_tps"]
            self.assertEqual((got["leads"], got["counts"], got["step"]), (None, False, "open"))
            self.assertIn(board.NO_RELEASE, got["why"])

    def test_a_prompt_allowance_is_named_once_even_when_the_order_uses_older_runs(self):
        task = "native-benchmark-1024x256"
        measured = {("FIXTURE-MAC", "GPU", "LiteRT-LM", "prompt speed", task): 9}
        def pair(speed):
            rows = [dict(r, task=task, harness_stamp="2026-07-30-protocol-r4" + ("+litert-one-engine" if r["runtime"] == "litert-lm" else "+mlx-default-step"),
                         prefill_tps=str(speed if r["runtime"] == "litert-lm" else 100), first_step_ms="1")
                    for r in runs(OLD, (LITERT, 40), (("mlx-swift", FOUR), 30)) + runs(NEW, (LITERT, 40))]
            return self.lines(rows)[0]["prefill_tps"]

        with mock.patch.object(board, "_sittings_differ", return_value={}), mock.patch.object(board.widths, "prompt_lines", return_value=measured):
            lead = pair(130)
            self.assertEqual(lead["set"], os.path.basename(OLD))
            self.assertEqual(len([s for s in lead["notes"] if "repeated token" in s]), 1)
            self.assertEqual(len([s for s in lead["notes"] if board.set_words(OLD) == s]), 1)
            lost = pair(110)
            self.assertEqual((lost["leads"], lost["counts"], lost["why"]), (None, False, [board.PROMPT_COST]))

    def test_only_the_draw_takes_the_order_away(self):
        drawn = ("litert-lm", {**FOUR, "run_settings": "sampler=model file: temperature 0.6"})
        self.assertEqual(self.pair(NEW, (LITERT, 100), (LLAMA, 108))["leads"], 1)
        line = self.pair(NEW, (drawn, 100), (LLAMA, 108))
        self.assertEqual((line["leads"], line["counts"], line["why"]), (None, False, [board.SAMPLER_COST]))

    def test_prompt_lengths_and_reasoning(self):
        rows = [dict(r, source=r["runtime"], harness_stamp="2026-07-30-protocol-r4",
                     prompt_tokens="21" if r["runtime"] == "litert-lm" else "63",
                     ttft_ms="900" if r["runtime"] == "litert-lm" else "100")
                for r in runs(NEW, (LITERT, 100), (("mlx-swift", FOUR), 200))]
        near = [dict(r, prompt_tokens="23") if r["prompt_tokens"] == "63" else r for r in rows]
        with mock.patch.object(board, "_reply_starts", return_value={"answer"}):
            plain, accepted = self.lines(rows)[0], self.lines(near)[0]
            self.assertEqual(accepted["ttft_ms"]["leads"], 1)
            clocks = accepted["ttft_ms"]["clocks"]
            self.assertEqual(clocks["span_pct"], 0)
            self.assertEqual([x["stop"] for x in clocks["sides"]], ["first streamed text"] * 2)
            self.assertIn("LiteRT-LM read 21 prompt tokens and MLX read 23", accepted["ttft_ms"]["notes"])
        # who read more and is ahead had more to do and stays ahead, and the note has both counts
        self.assertEqual(plain["ttft_ms"]["leads"], 1)
        for metric in ("ttft_ms", "decode_tps"):
            self.assertEqual([n for n in plain[metric]["notes"] if "prompt tokens" in n], ["LiteRT-LM read 21 prompt tokens and MLX read 63: the lead is larger than that can be worth"], metric)
        self.assertFalse([n for n in accepted["decode_tps"]["notes"] if "prompt tokens" in n])
        for arm in ("mlx-swift", "litert-lm"):
            with mock.patch.object(board, "_reply_starts", lambda records: {"tag"} if records[0][0] == arm else {"answer"}):
                self.assertIsNone(self.lines(rows)[0]["ttft_ms"]["leads"])     # one side thinks and the prompts differ: 16.11
                for metric, line in self.lines(near)[0].items():
                    self.assertEqual(line["leads"], accepted[metric]["leads"])
                    self.assertIn(f"{board.runtime_name(arm)} (this runtime's reply begins with its reasoning)", line["notes"])

    def test_ordered_clocks(self):
        rows = [dict(r, task="native-benchmark-1024x256", harness_stamp="2026-07-30-protocol-r4+litert-one-engine",
                     ttft_ms="200" if lite else "100", ttft_how="estimate" if lite else "timed",
                     ttft_least_ms="180" if lite else "", ttft_most_ms="216" if lite else "",
                     reply_tps=r["decode_tps"], reply_least_tps="90" if lite else "", reply_most_tps="99" if lite else "")
                for r in runs(NEW, (LITERT, 95), (("mlx-swift", FOUR), 200)) for lite in [r["runtime"] == "litert-lm"]]

        def speed(r):
            return board.prompt_clock.Speed(80, 90, 100, 120) if r["runtime"] == "litert-lm" else board.prompt_clock.Speed(200, 200, 220, 220)

        with mock.patch.object(board, "prompt_speed", speed):
            lines = self.lines(rows)[0]
        # Both intervals matter. No part of the unadjusted rate of 120 enters the result.
        self.assertEqual(lines["prefill_tps"]["clocks"]["span_pct"], 37.5)
        first = lines["ttft_ms"]["clocks"]
        self.assertEqual(first["span_pct"], 20)
        self.assertIn("estimated", first["sides"][0]["conversion"])
        reply = lines["decode_tps"]["clocks"]
        self.assertEqual([x["owner"] for x in reply["sides"]], ["LiteRT-LM", "MLX Swift"])
        self.assertEqual((reply["span_pct"], reply["reply_span_pct"]), (0, 10))
        self.assertIsNone(self.pair(NEW, (LITERT, 100), (LLAMA, 100))["clocks"])
        open_rows = [dict(r, reply_most_tps="") for r in rows]
        self.assertIsNone(self.lines(open_rows)[0]["decode_tps"]["clocks"]["reply_span_pct"])

    def test_direction_and_kind(self):
        for mine, its, leads in ((20, 40, 1), (40, 20, 0)):
            line = self.pair(NEW, (LITERT, mine), (LLAMA, its))
            self.assertEqual((line["leads"], line["times"], line["kind"], line["why"]), (leads, 1.999, board.SAME_BITS, []))
            self.assertEqual([(r["arm"], r["runtime"], r["campaign"], r["value"]) for r in line["rows"]],
                             [("litert-lm", "LiteRT-LM", os.path.basename(NEW), mine + 0.02), ("llama.cpp", "llama.cpp", os.path.basename(NEW), its + 0.02)])
            self.assertEqual((line["device"], line["backend"], line["unit"], line["task"]), ("FIXTURE-MAC", "GPU", "", SHORT))

    def test_about_the_same(self):
        """Nothing but the distance is in the way and it is small: a result. A pair with an order, one that fails a condition and one inside a wide line are none."""
        for mine, its, same in ((20, 20.8, "within 5 %"), (20, 40, ""), (40, 20, "")):
            self.assertEqual(self.pair(NEW, (LITERT, mine), (LLAMA, its))["same"], same)
        self.assertEqual(self.pair(NEW, (LITERT, 20), (OTHER_FILE, 20.8))["same"], "within 5 %")         # other bits do not keep two numbers apart
        with mock.patch.object(board, "_needs", lambda *x: (3, 10, 0)):          # one side has a single launch, which can be that far off
            line = self.pair(NEW, (LITERT, 20), (LLAMA, 20.8))
            self.assertEqual((line["leads"], line["same"]), (None, ""))
        with mock.patch.object(board, "_blocked", lambda *x: ["not the same prompt"]):
            self.assertEqual(self.pair(NEW, (LITERT, 20), (LLAMA, 20))["same"], "")

    def test_the_model_name_leaves_the_bits_to_each_file(self):
        lite = ("litert-lm", dict(model_id="litert-community/LFM2.5-350M", model_file="LFM2.5-350M_int8.litertlm"))
        llama = ("llama.cpp", dict(model_id="LiquidAI/LFM2.5-350M-GGUF", model_file="LFM2.5-350M-Q8_0.gguf"))
        line = self.lines(runs(NEW, (lite, 100), (llama, 80)))[0]["decode_tps"]
        self.assertEqual(line["model"], "LFM2.5-350M")

    def test_each_file_of_a_collection_has_the_name_of_its_model(self):
        """One repository of the list holds files of several models: a file is never called after another one's model."""
        name_of, repo = pair_orders.model_names(), "mlboydaisuke/edge-llm-bench-files"
        self.assertEqual([board._one_model(name_of(f"{repo}/{file}")) for file in ("Qwen3-1.7B/Qwen3-1.7B-Q4_0-pure.gguf", "MiniCPM5-2B/a-file-that-no-list-has.gguf")],
                         [board._one_model(name) for name in ("Qwen3-1.7B", "MiniCPM5-2B")])
        # a phone's row names the repository alone, and the file beside it without its folder
        self.assertEqual([board._one_model(name_of(repo, file)) for file in ("Qwen3-1.7B-Q4_0-pure.gguf", "MiniCPM5-2B-another-form.gguf")],
                         [board._one_model(name) for name in ("Qwen3-1.7B", "MiniCPM5-2B")])
        self.assertEqual(name_of("litert-community/Qwen3-0.6B", "model.litertlm"), name_of("litert-community/Qwen3-0.6B"))
        with open(os.path.join(pair_orders.ROOT, "models", "tracked-models.json"), encoding="utf-8") as fh:
            for m in json.load(fh)["models"]:
                for f in m["files"]:
                    for model_id in (f["repo"], f"{f['repo']}/{f['file']}"):
                        if model_id != repo:
                            self.assertEqual(board._one_model(name_of(model_id)), board._one_model(m.get("name") or str(m["id"])), model_id)

    def test_every_comparison_counts_once(self):
        """Several files of one runtime in a comparison give several orders. Files of 4 bits and of 8 bits are two comparisons; in each the strongest order counts,
        and of equals the one with the smaller lead. Files of two sizes count only where none of one size were measured."""
        def line(arms, times, metric="decode_tps", leads=0):
            return {"metric": metric, "leads": leads, "times": times if leads is not None else None, "rows": [{"arm": arm} for arm in arms]}
        two, cpu = ("litert-lm-gpu", "llama.cpp-gpu"), ("litert-lm-cpu", "llama.cpp")
        same, other, unread = (False, False), (True, False), (True, True)
        for lines, want in (([(line(two, 1.2), other, 4), (line(two, 1.5), same, 4), (line(two, 1.1), other, None)], [False, True, False]),
                            ([(line(two, 1.2), other, 4), (line(two, 1.5), same, 8), (line(two, 1.1), other, None)], [True, True, False]),      # 4 against 4, 8 against 8
                            ([(line(two, 1.5), other, 4), (line(two, 1.2), other, 4), (line(two, 1.1), unread, 4)], [False, True, False]),
                            ([(line(two, 1.5), same, 8), (line(two, 1.5, "prefill_tps"), other, None), (line(("mlx-swift", "llama.cpp-gpu"), 1.5), other, None)], [True] * 3),
                            ([(line(two, 1, leads=None), other, 4), (line(two, 1.5), other, None)], [False, False]),     # one size was measured, and it is too close or not known
                            ([(dict(line(two, 1, leads=None), why=[board.NO_RELEASE]), other, 4), (line(two, 1.5), other, None)], [False, True]),
                            ([(line(two, 1, leads=None), other, None), (line(two, 1.5), other, None), (line(two, 1.4), other, None)], [False, False, True]),
                            ([(line(two, 1, "ttft_ms", None), other, 4), (line(two, 1.5), other, None)], [False, True]),
                            ([(line(two, 1.5), other, ""), (line(two, 1.4), other, 4)], [True, True]),
                            ([(line(("litert-lm-cpu-xnnpack", "llama.cpp"), 1.5), other, 4), (line(cpu, 1.4), other, 4)], [False, True]),        # two arms of one runtime
                            ([(line(("litert-lm-cpu", "litert-lm-cpu-threads16"), 1.5), same, 4), (line(("mlx-swift", "mlx-lm"), 1.5), same, 4)], [False, False])):
            self.assertEqual([x["counts"] for x in pair_orders.counted(lines)], want)
            self.assertFalse([x for x, *_ in lines if x["depends_on_file"]])
        # with one file of a size this runtime is ahead, with another that one: none counts, and both say it; other sizes turn nothing
        lines = [(line(two, 1.5), same, 4), (line(two, 1.2, leads=1), other, 4), (line(two, 1.2, leads=1), other, None), (line(two, 1.2, leads=1), same, 8)]
        self.assertEqual([(x["counts"], x["depends_on_file"]) for x in pair_orders.counted(lines)], [(False, True), (False, True), (False, False), (True, False)])
        self.assertEqual([x["counts"] for x in pair_orders.counted([lines[0], lines[2]])], [True, False])
        # and in the lines themselves: with other bits it counts as long as no stronger pair has an order
        self.assertTrue(self.pair(NEW, (LITERT, 40), (OTHER_FILE, 20))["counts"])
        self.assertFalse(self.pair(NEW, (LITERT, 20), (LLAMA, 20))["counts"])

    def test_runs_that_overlap_are_not_the_same(self):
        wide = [dict(r, decode_tps=str(float(r["decode_tps"]) + (4 if i % 4 == 3 else 0))) for i, r in enumerate(runs(NEW, (LITERT, 20), (LLAMA, 22)))]
        line = self.lines(wide, [cell(NEW, LITERT, 20.02), cell(NEW, LLAMA, 22.02)])[0]["decode_tps"]
        self.assertEqual((line["leads"], line["same"]), (None, ""))
        self.assertRegex(line["why"][0], r"^the runs of the two overlap: [\d.]+ to [\d.]+ against [\d.]+ to [\d.]+ tok/s$")

    def test_an_order_has_to_hold_over_both_attempts(self):
        first = [dict(r, made_again="first") for r in runs(NEW, (LITERT, 29))]
        latest = [dict(r, made_again="again", timestamp=r["timestamp"].replace("T01:0", "T01:2"))
                  if r["runtime"] == LITERT[0] else r for r in runs(NEW, (LITERT, 46), (LLAMA, 30))]
        theirs = cell(NEW, LLAMA, 30.02)
        alone = self.lines(latest, [cell(NEW, LITERT, 46.02), theirs])[0]["decode_tps"]
        self.assertEqual((alone["leads"], alone["kind"]), (0, board.SAME_BITS))
        together = self.lines(first + latest, [cell(NEW, LITERT, 37.52), theirs])[0]["decode_tps"]
        self.assertEqual(together["leads"], None)
        self.assertGreater(together["rows"][0]["value"], 1.05 * together["rows"][1]["value"])
        self.assertTrue(any(why.startswith("the runs of the two overlap") for why in together["why"]))

    def test_no_order_has_its_reason(self):
        near = self.pair(NEW, (LITERT, 20), (LLAMA, 20))
        self.assertEqual((near["leads"], near["times"], near["kind"]), (None, None, ""))
        self.assertTrue(near["why"])
        self.assertEqual(near["same"], "within 5 %")
        own = self.pair(NEW, (LITERT, 20), (OTHER_FILE, 40))
        self.assertEqual((own["leads"], own["kind"]), (1, board.AS_PUBLISHED))
        self.assertIn("the model files are not known to have the same bits", own["why"])

    def test_two_files_of_one_runtime(self):
        """The tables set them side by side, so their orders are counted too, apart from those of two runtimes."""
        given = runs(NEW, (LLAMA, 30), (OTHER_FILE, 60)), [cell(NEW, LLAMA, 30.02), cell(NEW, OTHER_FILE, 60.02)]
        for reach, leads in (("", 1), ("this file is not published", None)):
            with mock.patch.object(board, "size_class", lambda a: None), mock.patch.object(board, "_not_public", lambda a: reach if a["model_id"] == UNREAD["model_id"] else ""):
                usual, said = self.lines(*given)
                found, same = self.lines(*given, flags=["--one-runtime"])
            self.assertEqual((usual, said), ({}, same))
            line = found["decode_tps"]
            self.assertEqual(line["clocks"] is not None, leads is not None)
            self.assertEqual((line["leads"], [r["arm"] for r in line["rows"]], round(line["rows"][1]["value"])), (leads, ["llama.cpp"] * 2, 60))
            self.assertEqual(said.splitlines()[-1], f"0 pairs of two runtimes, 0 with an order, 0 that count; {len(found)} pairs of one runtime with itself, "
                                                    f"{sum(x['leads'] is not None for x in found.values())} with an order, 0 that count")

    def test_two_states_are_named_and_what_is_to_be_timed(self):
        """An order of two numbers that were timed in two states says so and past which line; without a line there is none, and --to-time names the runtime that has to be timed both ways."""
        alike = [dict(r, harness_stamp="cli+litert-cap-engine", ttft_ms="60") for r in runs(NEW, (LITERT, 100), (("mlx-swift", FOUR), 150))]
        rows = [dict(r, pass_state=board.NEW_ENGINE) if r["runtime"] == "litert-lm" and r["cold_run"] == "False" else r for r in alike]
        states, there = [board.NEW_ENGINE, board.FULL_PASS], ("FIXTURE-MAC", "GPU", "LiteRT-LM", "reply speed", SHORT, board.NEW_ENGINE, board.FULL_PASS)
        for line, leads in ((None, None), (20, 1), (45, None)):
            lines = {there: {"width_percent": str(line), "largest_percent": str(line / 1.5)}} if line else {}
            with mock.patch.object(board.widths, "state_lines", lambda: lines):
                got = self.lines(rows)[0]["decode_tps"]
                self.assertEqual((got["leads"], got["unlike_states"]), (leads, {"states": states, "line": line, "largest": line and line / 1.5}))
                self.assertEqual([sum(w.startswith(board.UNLIKE_STATES) for w in got[k]) for k in ("notes", "why")], [int(leads is not None), 0])
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.lines_of(rows, "--to-time")
                asked, = (json.loads(x) for x in out.getvalue().splitlines())       # the first token has no line in any case
                self.assertEqual([asked[k] for k in ("device", "backend", "runtime", "task", "earlier", "later")], ["FIXTURE-MAC", "GPU", "LiteRT-LM", SHORT, *states])
                self.assertEqual(("decode_tps" in asked["metrics"], "ttft_ms" in asked["metrics"], asked["pairs"]), (line is None, True, 1))
        self.assertIsNone(self.lines(alike)[0]["decode_tps"]["unlike_states"])

    def lines_of(self, rows, *flags):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stderr(io.StringIO()):
            path = os.path.join(tmp, "device-runs.csv")
            with open(path, "w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, build_summary.DEVICE_FIELDS)
                writer.writeheader()
                writer.writerows(rows)
            self.assertEqual(pair_orders.main(["--summary", path, *flags]), 0)

    def test_the_notes_in_place_of_the_pairs(self):
        rows = [dict(r, **({"beside_cores": "1.9", "beside_read": "counted passes"} if r["runtime"] == "llama.cpp" else {})) for r in runs(NEW, (LITERT, 20), (LLAMA, 30))]
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "device-runs.csv")
            with open(path, "w", encoding="utf-8", newline="") as fh:
                writer = csv.DictWriter(fh, build_summary.DEVICE_FIELDS)
                writer.writeheader()
                writer.writerows(rows)
            with contextlib.redirect_stdout(out):
                self.assertEqual(pair_orders.main(["--notes", "--summary", path]), 0)
        (line,) = map(json.loads, out.getvalue().splitlines())      # the row with nothing to say has no line
        self.assertEqual((line["arm"], line["campaign"], line["notes"]), ("llama.cpp", os.path.basename(NEW), ["Other programs kept up to 1.9 CPU cores busy while it was timed."]))

    def test_the_runs_a_page_names(self):
        rows = runs(OLD, (LITERT, 40), (LLAMA, 20)) + runs(NEW, (LITERT, 20), (LLAMA, 40))
        for campaign, mine, its, leads in ((OLD, 40.02, 20.02, 0), (NEW, 20.02, 40.02, 1)):
            line = self.lines(rows, [cell(campaign, LITERT, mine), cell(campaign, LLAMA, its)])[0]["decode_tps"]
            self.assertEqual((line["leads"], {r["campaign"] for r in line["rows"]}), (leads, {os.path.basename(campaign)}))

    def test_without_a_page_the_newest(self):
        llama = "llama.cpp", {"model_id": "unsloth/Qwen3-1.7B-GGUF/Q4_0", "model_file": "Qwen3-1.7B-Q4_0.gguf"}
        line = self.lines(runs(OLD, (LITERT, 40), (llama, 20)) + runs(NEW, (LITERT, 20), (llama, 40)))[0]["decode_tps"]
        self.assertEqual((line["model"], line["leads"], line["rows"][1]["artifact_file"]), ("Qwen3-1.7B", 1, "Qwen3-1.7B-Q4_0.gguf"))
        # a file that is in no list of models is one of its model all the same
        for arm, model_id in (("core-ai", "core-ai/qwen3-1.7b-gpu"), ("executorch-mlx", "own-export/Qwen3-1.7B-ET1.5.1-mlx-4w-emb8-ctx2048")):
            line = self.lines(runs(NEW, (LITERT, 20), ((arm, {"model_id": model_id}), 40)))[0]["decode_tps"]
            self.assertEqual((line["model"], {r["arm"] for r in line["rows"]}), ("Qwen3-1.7B", {"litert-lm", arm}))

    def test_one_file_has_one_sitting(self):
        """MLX's context grows with the text, and the 1K text got another last sentence in October: the old session of its file had a row of its own, 434.9 tokens
        a second, and stood 13 % ahead of a LiteRT-LM number of December. Side by side in December MLX read 363.5 and LiteRT-LM 385.3."""
        text = {"prompt_version": "noref-2026-10-19", "prompt_tokens": "1355"}
        litert = {**FOUR, **text, "engine_version": "v0.21.0", "context_tokens": "2048"}
        mlx = {"model_id": "mlx-community/Qwen3-1.7B-4bit", "engine_version": "60bd0d7880c82980f9481f8be78862e9b63c58a3"}
        new = {**mlx, **text, "context_tokens": "2554"}

        def sitting(day, *sides, passes=4):
            """sides: (arm, reply speed, what its rows say)"""
            return [row("mac", arm, LONG, i == 0, speed + i / 100, **{"prompt_tokens": "1338", "gen_tokens": "256", "campaign": f"results/raw/{day}-fixture-mac", **says},
                        timestamp=f"{day}T01:{10 * n + i:02d}:00Z") for n, (arm, speed, says) in enumerate(sides) for i in range(passes)]

        def shown(line):
            return sorted((r["arm"], round(r["value"], 2), r["context_tokens"], r["campaign"][:10]) for r in line["rows"])
        october = sitting("2026-10-19", ("mlx-swift", 434.9, {**mlx, "context_tokens": "2523"}))
        for engine in (mlx["engine_version"], "ca661dc6885f8603e911746838b60d312439a368"):
            december = sitting("2026-12-21", ("litert-lm", 385.3, litert), ("mlx-swift", 363.5, {**new, "engine_version": engine}))
            for rows in (october + december, december + october):
                self.assertEqual(shown(self.lines(rows)[0]["decode_tps"]), [("litert-lm", 385.32, "2048", "2026-12-21"), ("mlx-swift", 363.52, "2554", "2026-12-21")])
        # a check run after it does not take its place, not even one with a pass at each of three lengths
        now = {**new, "engine_version": engine}
        for check in (sitting("2026-12-22", ("mlx-swift", 300, now), passes=2),
                      sitting("2026-12-22", *(("mlx-swift", 300, {**now, "context_tokens": n}) for n in ("2554", "4096", "8192")), passes=2)):
            self.assertEqual(shown(self.lines(october + december + check)[0]["decode_tps"]), [("litert-lm", 385.32, "2048", "2026-12-21"), ("mlx-swift", 363.52, "2554", "2026-12-21")])
        # a file with no newer session keeps the old one, with its day and its version
        line = self.lines(october + sitting("2026-12-21", ("litert-lm", 385.3, litert)))[0]["decode_tps"]
        self.assertEqual(shown(line), [("litert-lm", 385.32, "2048", "2026-12-21"), ("mlx-swift", 434.92, "2523", "2026-10-19")])

    def test_several_lengths_of_one_sitting(self):
        """They stay rows of their own, the one that counts first: the smallest that holds question and answer. A length that only an older session has is gone."""
        def runs_at(day, speed, *lengths):
            return [row("mac", "litert-lm", LONG, i == 0, speed + n + i / 100, **{**FOUR, "context_tokens": length}, prompt_tokens="1900", gen_tokens="256",
                        campaign=f"results/raw/{day}-fixture-mac", timestamp=f"{day}T01:{10 * n + i:02d}:00Z") for n, length in enumerate(lengths) for i in range(4)]
        rows = runs_at("2026-12-20", 90, "2304", "16384") + runs_at("2026-12-21", 40, "8192", "2048", "2304", "4096")
        self.assertEqual([(c["context_tokens"], {r["campaign"][12:22] for r in found}) for c, found in pair_orders.of_summary(rows)],
                         [(length, {"2026-12-21"}) for length in ("2304", "4096", "8192", "2048")])

    def test_a_cell_that_these_runs_do_not_make(self):
        rows = runs(NEW, (LITERT, 20), (LLAMA, 40))
        for wrong, says in ((cell(NEW, LITERT, 25.0), "these runs give 20.02"), (cell(OLD, LITERT, 20.02), "the summary has no such runs")):
            self.assertIn(says, self.lines(rows, [wrong, cell(NEW, LLAMA, 40.02)], code=1)[1])

    LISTED = "llama.cpp", {"model_id": "unsloth/Qwen3-1.7B-GGUF/Q4_0", "model_file": "Qwen3-1.7B-Q4_0.gguf"}

    def test_a_trial_of_a_setting_is_in_no_pair(self):
        """The page gives it no column, so the list gives it no order, against another program or against its own. The other pairs stay as they are."""
        trial, cuda = ("litert-lm-gpu-threads8", FOUR), ("llama.cpp-cuda", self.LISTED[1])
        plain, _ = self.lines(runs(NEW, (LITERT, 20), (self.LISTED, 40)))
        self.assertEqual(plain["decode_tps"]["leads"], 1)
        with mock.patch.object(board, "read_files", wraps=board.read_files) as read:       # which file of a runtime is read: a trial has no say there either
            self.assertEqual(self.lines(runs(NEW, (LITERT, 20), (self.LISTED, 40), (trial, 90)))[0], plain)
        self.assertEqual({tuple(sorted(arm for arm, _ in call.args[2].values())) for call in read.call_args_list}, {("litert-lm", "llama.cpp")})
        self.assertEqual(self.lines(runs(NEW, (LITERT, 20), (trial, 90)), flags=["--one-runtime"])[0], {})
        self.assertTrue(self.lines(runs(NEW, (self.LISTED, 20), (cuda, 90)), flags=["--one-runtime"])[0])      # another build is no setting

    def test_a_speed_at_a_long_input_asks_for_its_answer(self):
        """The same question as on the page: a checked reply to a text of that length by the same file, version and context."""
        rows = [dict(r, context_tokens="8192") for r in runs(NEW, (LITERT, 20), (self.LISTED, 40))]
        speeds = [dict(r, task="native-benchmark-7168x256", pass_state=FULL) for r in rows]
        def said(litert, llama):
            """The reply speeds of the benchmark, with these checks of the text for the two ("" = a reply that nobody checked, None = no reply)."""
            checks, out = {"litert-lm": litert, "llama.cpp": llama}, io.StringIO()
            with contextlib.redirect_stdout(out):
                self.lines_of(speeds + [dict(r, task="long-context-8192-gen256", text_check=checks[r["runtime"]]) for r in rows if checks[r["runtime"]] is not None])
            found = [line for line in map(json.loads, out.getvalue().splitlines()) if line["task"].startswith("native-") and line["metric"] == "decode_tps"]
            return found and (found[0]["leads"], found[0]["counts"], [w for w in found[0]["why"] if "answer" in w])
        self.assertEqual(said("PASS", "PASS"), (1, True, []))
        self.assertEqual(said("PASS", None), (None, False, ["no answer at this length"]))
        self.assertEqual(said(None, None), (None, False, ["no answer at this length"]))
        self.assertEqual(said("PASS", ""), (None, False, ["its answer was not checked"]))
        self.assertEqual(said("PASS", "FAIL:empty"), [])       # no table shows a speed whose answer failed

    def test_an_open_question(self):
        ask = {"name": "q", "which": {"runtimes": ["LiteRT-LM"]}, "times": {"decode_tps": 3}, "words": "a faster setting was not measured"}
        rows = runs(NEW, (LITERT, 20), (LLAMA, 40))
        for filters in ({"runtimes": ["LiteRT-LM"]}, {"a_filter_of_the_page": True}):       # the page has read the filters itself
            for asked, leads in (({}, 1), ({"decode_tps": ["q"]}, None)):
                cells = [cell(NEW, LITERT, 20.02, not_judged=asked), cell(NEW, LLAMA, 40.02, not_judged={})]
                line = self.lines(rows, cells, [{**ask, "which": filters}])[0]["decode_tps"]
                self.assertEqual((line["leads"], any(ask["words"] in w for w in line["why"])), (leads, leads is None), line)
        with self.assertRaises(SystemExit):     # a page that does not say which of its numbers a question is about
            self.lines(rows, [cell(NEW, LITERT, 20.02), cell(NEW, LLAMA, 40.02)], [ask])


if __name__ == "__main__":
    unittest.main(verbosity=2)

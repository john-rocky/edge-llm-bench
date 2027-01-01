#!/usr/bin/env python3
"""./bench remeasure: which reasons a new sitting settles, which lines it writes, and what the list counts."""
import ast
import contextlib
import io
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "history_page"))

if __name__ == "__main__":
    from frozen_records import checkout
    checkout()

import bench_common
import records
import remeasure
import render_leaderboard as judge
import standings


def phrases(node):
    """Every wording an expression can take, with 0 for each value in it. Of a tuple or a list, its first one."""
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else []
    if isinstance(node, ast.JoinedStr):
        return ["".join(part.value if isinstance(part, ast.Constant) else "0" for part in node.values)]
    if isinstance(node, ast.IfExp):
        return phrases(node.body) + phrases(node.orelse)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        first, then = phrases(node.left), phrases(node.right)
        return [a + b for a in first or ["0"] for b in then or ["0"]] if first or then else []
    return phrases(node.elts[0]) if isinstance(node, (ast.Tuple, ast.List)) and node.elts else []


class Reasons(unittest.TestCase):
    def test_what_a_sitting_settles(self):
        for why, kind in (("one side has fewer than 3 launches", "sitting"),
                          ("one side has fewer than 3 counted passes", "sitting"),
                          ("measured on different days (measured 2026-12-01 / measured 2026-12-02)", "sitting"),
                          ("the reply did not start at the same place (a / b)", "sitting"),
                          ("the reply had not the same number of tokens (reply of 90 tokens / reply of 256 tokens)", "cannot"),
                          ("a reply was longer than its task allows (the reply was longer than the task allows (492 of 128 tokens) / reply of 128 tokens)", "sitting"),
                          ("a reply ended before its token limit (the reply ended after 90 of 256 tokens / reply of 256 tokens)", "cannot"),
                          ("one side read the prompt in a step that our program set, the usual rows read it in MLX's own steps", "sitting"),
                          ("one side was measured by the Mac and iPhone program of before 23 December 2026, which ran it another way (a / )", "sitting"),
                          ("one of the two phones is in a device lab: another phone (a phone in a device lab / )", "sitting"),
                          ("the size of a model file is not known, and a large one heats the machine", "sitting"),
                          ("the speeds of one side do not fit the time its runs took", "sitting"),
                          ("the launches of one side are not one build", "sitting"),
                          ("a release that reads a long prompt too slowly on this phone (microsoft/onnxruntime#33196)", "cannot"),
                          ("more threads than cores (9 on 4)", "cannot"),
                          (judge.ONE_TOKEN_PROMPT, "sitting"),
                          (judge.PROMPT_COST, "cannot"),
                          ("not known to be measured inside one job on one phone of the lab (another job / another job)", "sitting"),
                          ("the lab's phone started with its big cores' clock ceiling at 80 % of the maximum", "sitting"),
                          ("the two sides differ in how they use a helper model that guesses the next tokens (a / b)", "cannot"),
                          ("these runs belong to the table with and without a helper model", "cannot"),
                          ("one side took the likeliest token each time (a / b)", "cannot"),
                          ("the model files have different bits (body 4 vs 8)", "cannot"),
                          ("the file of llama.cpp is heavier: a reply step reads 8.5 bits a weight against 4.5", "cannot"),
                          ("the model files are not known to have the same bits", "read"),
                          ("still rising: pass 5 over the middle of passes 2 to 4, reply 9 %", "maybe"),
                          ("llama.cpp may be faster here with a Q4_0 file: not measured", "cannot"),
                          ("the number of the prompt's tokens was not recorded", "maybe"),
                          ("the number of the reply's tokens was not recorded", "maybe"),
                          ("its own page calls it a test file", "cannot"),
                          ("one reply went round in circles", "cannot"),
                          ("the two clocks of one side's reply disagree: its engine's speed and its tokens by the wall clock are more than 10 % apart", "sitting"),
                          ("an earlier file of this model; the comparison reads new.gguf", "cannot"),
                          ("a lighter file of this model than MLX's, whose right answers are not counted yet", "cannot"),
                          ("a lighter file of this model with fewer right answers than MLX's", "cannot"),
                          (judge.TOO_FEW, "cannot"),
                          (judge.NOT_ASKED, "cannot"),
                          ("a heavier file of this model; the comparison reads small.gguf", "cannot"),
                          ("a file of this model whose replies fail the text check; the comparison reads ok.gguf", "cannot"),
                          ("a reason nobody has written down", "unknown")):
            self.assertEqual(remeasure.classify(why)[0], kind, why)
        self.assertIn("./bench answers", remeasure.classify("a lighter file of this model than MLX's, whose right answers are not counted yet")[1])
        self.assertIn("too few right answers", remeasure.classify(judge.TOO_FEW)[1])
        self.assertIn("models/not-asked.tsv", remeasure.classify(judge.NOT_ASKED)[1])

    def test_the_notes_of_the_judge_are_known(self):
        """What render_leaderboard keeps as a sentence of its own: a new one needs a line in REASONS."""
        notes = [getattr(judge, name, "") for name in ("CACHE_NOTE", "CEILING_NOTE")]
        for why in filter(None, [*notes, *(words for places in getattr(judge, "OUR_BUILDS_LACK", {}).values() for words, _ in places.values())]):
            self.assertNotEqual(remeasure.classify(why)[0], "unknown", why)

    def test_every_phrase_of_the_judge_is_known(self):
        """Read from the judge's own source: a phrase that no stored result has used yet is asked about here, before a night's results are the first to."""
        with open(judge.__file__, encoding="utf-8") as fh:
            functions = {f.name: f for f in ast.parse(fh.read()).body if isinstance(f, ast.FunctionDef)}
        asked = ["not_ranked", "_blocked", "_holds"]
        asked += {c.func.id for name in asked[:2] for c in ast.walk(functions[name]) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
        found = set()
        for name in set(asked) & set(functions) - {"_state_note", "context_words", "place", "about_the_same"}:       # they name a state, a length, a processor and a distance
            for node in ast.walk(functions[name]):
                if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "append" and node.args:
                    found.update(phrases(node.args[0]))
                elif isinstance(node, (ast.Return, ast.AugAssign)) and node.value is not None:
                    found.update(phrases(node.value))
                elif isinstance(node, ast.ListComp):        # out += [f"..." for x in (a, b) if ...]
                    found.update(phrases(node.elt))
                elif isinstance(node, ast.Name) and isinstance(getattr(judge, node.id, None), str) and node.id.isupper():
                    found.add(getattr(judge, node.id))
        found = {words for words in found if " " in words.strip() and not words.startswith("0")}       # not a table's mark, nor what goes on behind a phrase
        found -= {judge.SAME_BITS, judge.AS_PUBLISHED, judge.LOAD_READ}       # the two kinds of an order, and a row's name for its reading of the load
        self.assertGreater(len(found), 40)
        self.assertEqual(sorted(words for words in found if remeasure.classify(words)[0] == "unknown"), [])

    def test_another_program_on_the_gpu_is_settled_by_a_quiet_run(self):
        self.assertEqual(remeasure.classify(f"{judge.GPU_SHARED} beside a launch (8 % of the time)")[0], "sitting")

    def test_a_state_is_settled_only_where_both_would_be_timed_alike(self):
        self.assertEqual(remeasure.classify("not timed in the same state (a / b)", True)[0], "sitting")
        self.assertEqual(remeasure.classify("not timed in the same state (a / b)", False)[0], "cannot")

    def test_one_reason_that_stays_keeps_the_pair_without_an_order(self):
        self.assertEqual(remeasure.worst(["sitting", "cannot", "read"]), "cannot")
        self.assertEqual(remeasure.worst(["sitting", "sitting"]), "sitting")

    def test_every_reason_of_the_page_is_known(self):
        """The judge's own phrases: a new one would be listed as unknown, so it is named here."""
        for why in remeasure.REASONS:
            self.assertIn(why[1], remeasure.ORDER_OF_KINDS)

    def test_a_line_is_written_as_the_sitting_runs_it(self):
        line = {"platform": "android", "task": "native-benchmark-1024x256", "arm": "litert-lm-cpu"}
        self.assertEqual(remeasure.written("android litert-lm a/b native-benchmark-1024x256 backend=cpu runs=1 file=f", line),
                         "android litert-lm a/b native-benchmark-1024x256 backend=cpu file=f runs=3 regime=warm")


    def test_minutes_go_from_one_launch_to_the_next(self):
        row = lambda stamp, cold: {"campaign": "c", "device": "d", "runtime": "litert-lm", "task": "t", "cold_run": cold,
                                   "timestamp": stamp, "model_file": "f", "source": "s", "model_id": "m"}
        rows = [row("2026-12-01T10:00:00Z", "True"), row("2026-12-01T10:00:30Z", "False"), row("2026-12-01T10:01:00Z", "False"),
                row("2026-12-01T10:09:00Z", "True"), row("2026-12-01T10:09:30Z", "False")]
        minutes = remeasure.minutes_of(rows, standings)
        self.assertEqual(minutes({"device": "d", "arm": "litert-lm", "file": "f", "task": "t"}), 9.0)

    def test_a_line_no_standing_or_earlier_list_holds_is_taken_from_any_list(self):
        line = {"platform": "windows", "arm": "llama.cpp-cuda", "task": "short-chat", "file": "f.gguf",
                "current": {"model_id": "a/b", "sitting": "s"}}
        other = {"platform": "windows", "arm": "llama.cpp-cuda", "model_id": "a/b", "task": "short-chat", "opts": {"file": "f.gguf"},
                 "file": "matrices/x.cells", "line": "windows llama.cpp a/b short-chat backend=cuda file=f.gguf context-tokens=2048"}
        self.assertEqual(remeasure.cells_line(line, {}, [other]), other["line"] + " runs=3")

    def test_a_mixture_of_experts_reads_a_text_whatever_it_read_before(self):
        """The number that the line replaces read the repeated token, and so did the earlier list. A model without experts keeps the prompt of its number."""
        task = "native-benchmark-1024x256"
        def line(model, platform="mac", arm="litert-lm", text=False, file="m.litertlm"):
            return {"platform": platform, "arm": arm, "task": task, "file": file, "current": {"model_id": model, "sitting": "s", "rows": [{"task": task, "harness_stamp": judge.TEXT_PROMPT * text}]}}
        def listed(one, *options, file="matrices/x.cells"):
            runtime, _, backend = one["arm"].partition("-lm-")
            words = [one["platform"], "litert-lm" if backend else one["arm"], one["current"]["model_id"], task, *([f"backend={backend}"] if backend else []), f"file={one['file']}", *options]
            return {"platform": one["platform"], "arm": one["arm"], "model_id": one["current"]["model_id"], "task": task, "file": file,
                    "opts": dict(w.split("=", 1) for w in words[4:]), "line": " ".join(words)}
        mixture, plain = "org/Some-26B-A4B-it-litert-lm", "org/gemma-E4B"
        for platform, arm in (("mac", "litert-lm"), ("ios", "litert-lm"), ("android", "litert-lm-gpu"), ("windows", "litert-lm-gpu"), ("linux", "litert-lm-cpu")):
            for model, experts in ((mixture, True), (plain, False)):
                one = line(model, platform, arm)
                filled, text = listed(one, "cooldown=60", "context-tokens=2048", "runs=4"), listed(one, "native-prompt=text", "cooldown=30", "runs=4")
                for lists in ([], [filled]):
                    said = remeasure.cells_line(one, {"s": lists}, []).split()
                    self.assertEqual(("native-prompt=text" in said, said.count("runs=3"), "cooldown=60" in said), (experts, 1, bool(lists)), said)
                self.assertEqual("cooldown=30" in remeasure.cells_line(one, {"s": [filled]}, [text]).split(), experts)       # a list's own line with the text comes first
        self.assertNotIn("native-prompt", remeasure.cells_line(line("org/Some-26B-A4B-it-GGUF", arm="llama.cpp"), {}, []))
        self.assertIn("native-prompt=text", remeasure.cells_line(line(plain, text=True), {}, []).split())

    def test_a_line_is_never_taken_from_a_trial_of_two_forms(self):
        """Its runs would fill no cell, and its other options belong to the trial."""
        line = {"platform": "mac", "arm": "litert-lm", "task": "short-chat", "file": "", "current": {"model_id": "a/b", "sitting": "new"}}
        def listed(*options):
            return {"platform": "mac", "arm": "litert-lm", "model_id": "a/b", "task": "short-chat", "file": "x.cells",
                    "opts": dict(w.split("=", 1) for w in options), "line": " ".join(("mac litert-lm a/b short-chat", *options))}
        trial, plain = listed("sampler=file", "forms=two-samplers"), listed("context-tokens=2048")
        self.assertEqual(remeasure.cells_line(line, {"new": [trial], "old": [plain]}, [trial]), plain["line"] + " runs=3")
        self.assertEqual(remeasure.cells_line(line, {"new": [trial]}, [trial]), "mac litert-lm a/b short-chat runs=3")

    def test_the_windows_file_says_how_many_passes(self):
        sitting = {"platform": "windows", "model": "m", "processor": "GPU", "freed": 1, "minutes": 3, "settles": ["x"], "cells": ["windows a"]}
        self.assertIn("--passes 4", remeasure.cells_file("PC", [sitting]))


class NoRecords(unittest.TestCase):
    def test_the_line_says_how_a_small_clone_gets_them(self):
        raw = os.path.join(records.ROOT, "results", "raw")
        with mock.patch.object(remeasure.os.path, "isdir", lambda p: p != raw), mock.patch.object(bench_common._os.path, "exists", lambda p: p != raw), \
                mock.patch.object(bench_common, "left_out_records", lambda root, *under: {"results/raw/a/b.json"}), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(remeasure.main([]), 2)
        self.assertEqual(err.getvalue(), f"bench: this clone leaves out results/raw: {bench_common.GET_ALL_RECORDS}.\n")

    def test_a_folder_of_ones_own(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(remeasure.main(["--results", "/no-such-folder"]), 2)
        self.assertEqual(err.getvalue(), "bench: /no-such-folder has no raw/ folder.\n")


class TheList(unittest.TestCase):
    def test_the_stored_results_give_a_list_whose_counts_add_up(self):
        import news
        folder = records.read(os.path.join(records.ROOT, "results"))
        # Leave just one counted pass on one side of a same-bits pair.
        # It needs a new set of runs. Three other pairs still have orders.
        short = [r for r in folder.rows if r["platform"] == "ios" and r["runtime"] == "litert-lm"
                 and r["model_id"] == "litert-community/Qwen3-1.7B"]
        self.assertGreater(len(short), 2)
        folder.rows = [r for r in folder.rows if r not in short[2:]]
        pairs = remeasure.pairs_of(news.compute(folder)["tables"], standings, judge,
                                   remeasure.listed_lines(records, folder))
        self.assertTrue(pairs)
        self.assertFalse([p["reasons"] for p in pairs if p["kind"] == "unknown"])
        sittings = remeasure.sittings_of(pairs, remeasure.minutes_of(folder.rows, standings), folder.commands)
        self.assertTrue(sittings)
        self.assertEqual(sum(s["freed"] for s in sittings), sum(p["kind"] == "sitting" for p in pairs))
        for s in sittings:
            self.assertTrue(s["cells"] and s["minutes"] > 0, s["model"])
            for text in s["cells"]:
                self.assertIsNotNone(records.row_of(text), text)


if __name__ == "__main__":
    unittest.main()

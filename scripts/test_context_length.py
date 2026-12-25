#!/usr/bin/env python3
"""Device-free checks of what an order says of a LiteRT-LM file that runs with a context length of its own, whatever is asked
(render_leaderboard.own_length; methodology/fairness-rules.md same-state-rule; CI: leaderboard-check).

  python3 scripts/test_context_length.py
"""
import csv
import functools
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import test_same_state as fixture
from test_same_state import FOUR, LONG, PURE, ROOT, SHORT, board, cell

BUILT, SIZED = "a" * 64, "b" * 64
LENGTHS = {BUILT: (4096, True), SIZED: (32770, False)}
NOBODY = "nobody has measured"


def one(arm, value, sha=None, context="2048", metric="decode_tps", task=LONG, plat="mac", **extra):
    """A number of three passes. Every file here has the bits of FOUR, so that only the length can keep an order from being one of runtimes."""
    files = {**(PURE if arm.startswith("llama.cpp") else FOUR), **({"harness_stamp": "2026-07-30-protocol-r4"} if metric == "ttft_ms" else {})}    # the test app's clock
    if plat == "mac":
        extra.setdefault("device", "Mac16,9")
    got = cell(plat, arm, [value, value * 1.004, value * 1.008], task, cold=False, metric=metric, context_tokens=context, **{**files, **extra})
    return got[0], dict(got[1], model_sha256=sha) if sha else got[1]


class ContextLength(unittest.TestCase):
    def setUp(self):
        read = board._reply_starts.__wrapped__      # a made-up number has no record: its reply begins with the answer (test_same_state)
        starts = functools.cache(lambda records: read(records) if any(s for s, _ in records) else {"answer"})
        for name, value in (("_litertlm_lengths", lambda: (LENGTHS, {}, {})), ("bits_apart", lambda a, b: []), ("_reply_starts", starts)):
            patched = patch.object(board, name, value)
            patched.start()
            self.addCleanup(patched.stop)

    def both(self, pair, metric="decode_tps", plat="mac", task=LONG):
        """The kind of the order of a pair, asked from both sides, and what stands against a call."""
        got = [board.order(plat, task, *two, metric) for two in (pair, pair[::-1])]
        self.assertEqual([g and g[1] for g in got], [got[0] and got[0][1]] * 2)
        if got[0]:
            self.assertEqual(got[0][0], 1 - got[1][0])
        whys = [board.not_ranked(plat, task, *two, metric) for two in (pair, pair[::-1])]
        self.assertEqual(*(bool(w) for w in whys))
        return got[0], whys[0]

    def test_the_length_a_number_ran_with(self):
        for arm, sha, asked, own, words, note in (
                ("litert-lm", BUILT, "2048", 4096, "context of 4,096 tokens", "asked for a context of 2,048 tokens, runs with 4,096: its file is built for that length"),
                ("litert-lm", BUILT, "4096", 4096, "context of 4,096 tokens", ""),
                ("litert-lm", BUILT, "", 4096, "context of 4,096 tokens", ""),            # nothing was asked, the file says it all the same
                ("litert-lm-cpu", SIZED, "2048", 0, "context of 2,048 tokens", ""),
                ("litert-lm", "c" * 64, "2048", None, "context of 2,048 tokens", "the file's own context length is not on record"),
                ("litert-lm-npu", "c" * 64, "2048", 0, "context of 2,048 tokens", ""),
                ("llama.cpp", BUILT, "672", 0, "context of 768 tokens", ""), ("mlx-swift", None, "2048", 0, "context as the work needs it", ""),
                ("mlx-lm", None, "", 0, "context as the work needs it", ""), ("core-ai", None, "", 0, "context as the work needs it", ""),
                ("core-ai", None, "2048", 0, "context as the work needs it", ""),         # an older record: asked, and never passed on
                ("litert-lm", SIZED, "", 0, "context length not recorded", "")):          # for any other engine an empty field is a gap
            number = one(arm, 100, sha, asked)
            self.assertEqual((board.own_length("mac", number), board.context_words("mac", LONG, number), board.context_note("mac", number)), (own, words, note), (arm, sha, asked))

    def test_a_rival_that_does_not_depend_on_the_length_keeps_its_order(self):
        """At 4,096 on both sides the numbers would be the same ones: the order stands, and says what the lengths were."""
        for rival, metrics, says in (("llama.cpp", ("decode_tps", "prefill_tps"), "llama.cpp is as fast with 4,096 tokens reserved as with 2,048 (measured)"),
                                     ("mlx-swift", board.SPEEDS, "R reserves no length: its cache grows with the text (by its design)"),
                                     ("mlx-lm", ("decode_tps",), "R reserves no length: its cache grows with the text (by its design)"),
                                     ("core-ai", board.SPEEDS, "R reserves no length: its cache grows with the text (by its design)")):
            for metric in metrics:
                for value in (60, 170):
                    pair = one("litert-lm", 100, BUILT, metric=metric), one(rival, value, metric=metric, context="" if rival == "core-ai" else "2048")
                    got, why = self.both(pair, metric)
                    self.assertEqual((got[1], why), (board.SAME_BITS, []), (rival, metric, value))
                    names = ("LiteRT-LM", rival if rival == "llama.cpp" else "R")
                    self.assertIn(f"(same bits); the file of LiteRT-LM is built for 4,096 tokens and runs so; {says}", board.order_words("mac", LONG, *pair, metric, names=names))
                    # no word of it where the file takes what is asked, or where that is not on record
                    for sha in (SIZED, "c" * 64):
                        same = one("litert-lm", 100, sha, metric=metric), pair[1]
                        self.assertEqual(self.both(same, metric), (got, []))
                        self.assertNotIn("built for", board.order_words("mac", LONG, *same, metric))

    def test_a_rival_nobody_has_measured_is_not_called_faster(self):
        """Nor is LiteRT-LM: the number stays, and the order is one of the files."""
        for rival, metric in (("onnxruntime-genai-webgpu", "decode_tps"), ("onnxruntime-genai-webgpu", "prefill_tps"), ("onnxruntime-genai-webgpu", "ttft_ms")):
            for value in (60, 170):
                for sha, says in ((BUILT, "a model file runs with the context length it was built for (context of 4,096 tokens / context of 2,048 tokens)"),
                                  ("c" * 64, "the context length that a model file runs with is not on record")):
                    pair = one("litert-lm", 100, sha, metric=metric), one(rival, value, metric=metric)
                    got, why = self.both(pair, metric)
                    self.assertEqual(got[1], board.AS_PUBLISHED, (rival, metric, value, sha))
                    self.assertTrue(why[0].startswith(says) and NOBODY in why[0], why)
                    self.assertNotIn("is faster", board.order_words("mac", LONG, *pair, metric))
                    self.assertEqual(board.ranks("mac", LONG, dict(zip("ab", pair)), metric), {})
                pair = one("litert-lm", 100, SIZED, metric=metric), one(rival, value, metric=metric)
                self.assertEqual(self.both(pair, metric)[0][1], board.SAME_BITS, (rival, metric, value))
        with patch.object(board, "_reserved_lines", lambda: []):        # an empty table: the same for every rival
            for rival in ("llama.cpp", "mlx-swift"):
                self.assertEqual(self.both((one("litert-lm", 100, BUILT), one(rival, 170)))[0][1], board.AS_PUBLISHED)

    def test_a_measured_cost_is_part_of_the_gap(self):
        cost = {"engine": "llama.cpp", "platforms": ["mac"], "metrics": ["decode_tps", "ttft_ms"], "times": [0.8, 0.9], "how": "measured", "says": "{name} is slower at {own}"}
        with patch.object(board, "_reserved_lines", lambda: [cost]):
            # with a tenth more than was measured 120 may be 87 at the length of the other file, 150 still 109
            for value, want in ((120, None), (150, (1, board.SAME_BITS)), (90, (0, board.SAME_BITS))):
                pair = one("litert-lm", 100, BUILT), one("llama.cpp", value)
                self.assertEqual(self.both(pair)[0], want, value)
            self.assertIn("llama.cpp is slower at 4,096", board.order_words("mac", LONG, *pair))
            self.assertEqual(self.both((one("litert-lm", 100, SIZED), one("llama.cpp", 120)))[0], (1, board.SAME_BITS))
            # a time to the first token gets longer by it
            for value, want in ((85, None), (65, (1, board.SAME_BITS))):
                self.assertEqual(self.both((one("litert-lm", 100, BUILT, metric="ttft_ms"), one("llama.cpp", value, metric="ttft_ms")), "ttft_ms")[0], want, value)
            for times, want in (([0.985, 1.015], (1, board.SAME_BITS)), ([0.9, 1], None)):      # within 2 % it does not depend on it
                with patch.object(board, "_reserved_lines", lambda t=times: [dict(cost, times=t)]):
                    self.assertEqual(self.both((one("litert-lm", 100, BUILT), one("llama.cpp", 107)))[0], want, times)
        # the range may reach upwards too: 90 may be 117 then, 70 no more than 91
        with patch.object(board, "_reserved_lines", lambda: [dict(cost, times=[1, 1.3])]):
            for value, want in ((90, None), (70, (0, board.SAME_BITS))):
                self.assertEqual(self.both((one("litert-lm", 100, BUILT), one("llama.cpp", value)))[0], want, value)

    def test_the_lengths_that_were_really_made_are_compared(self):
        rival = "onnxruntime-genai-webgpu"
        # 4,096 on both sides, asked for or built: the same work
        for asked in ("2048", "4096", ""):
            self.assertEqual(self.both((one("litert-lm", 100, BUILT, asked), one(rival, 170, context="4096")))[0][1], board.SAME_BITS, asked)
        # a file that takes what is asked, and was asked for half the length: it may owe a lead of up to 1.34 times to that, a tenth more than was measured
        for value, want in ((170, (1, board.SAME_BITS)), (80, None), (60, (0, board.SAME_BITS))):
            got, why = self.both((one("litert-lm", 100, SIZED), one(rival, value, context="4096")))
            self.assertEqual((got, any(w.startswith("not the same context length") for w in why)), (want, want is None), value)
        # two numbers of one file have one length, whether or not it is on record; two files that are built for two lengths have not
        for sha in (BUILT, "c" * 64):
            self.assertEqual(self.both((one("litert-lm", 100, sha), one("litert-lm-gpu", 170, sha)))[0][1], board.SAME_BITS)
        with patch.dict(LENGTHS, {"d" * 64: (8192, True)}):
            self.assertEqual(self.both((one("litert-lm", 100, BUILT), one("litert-lm-gpu", 170, "d" * 64)))[0][1], board.AS_PUBLISHED)


class Tables(unittest.TestCase):
    def test_a_file_is_found_by_its_content_first_and_then_by_its_name(self):
        entries = {"1" * 64: (4096, True, "org/m/x.litertlm"), "2" * 64: (32770, False, "org/m/y.litertlm"),
                   "3" * 64: (4096, True, "org/m/z.litertlm"), "4" * 64: (32770, False, "org/m/z.litertlm")}       # z was made again under its name
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.json")
            with open(path, "w") as fh:
                json.dump({sha: {"tokens": n, "fixed": fixed, "read_from": ref} for sha, (n, fixed, ref) in entries.items()}, fh)
            for table, wants in ((path, (4096, 4096, 0, None, 0, None)), (os.path.join(tmp, "none.json"), (None,) * 6)):
                board._litertlm_lengths.cache_clear()
                with patch.object(board, "LITERTLM_CONTEXT_JSON", table):
                    for (model, name, sha), want in zip((("org/m", "x.litertlm", ""), ("org/m/int4", "org_m_int4_X.litertlm", ""), ("org/m", "x.litertlm", "2" * 64),
                                                         ("org/m", "z.litertlm", ""), ("org/m", "z.litertlm", "4" * 64), ("org/m", "x.litertlm", "9" * 64)), wants):
                        self.assertEqual(board.own_length("mac", ("litert-lm", {"model_id": model, "model_file": name, "model_sha256": sha})), want, (name, sha))
        board._litertlm_lengths.cache_clear()

    def test_a_name_that_two_files_had_is_told_by_the_revision(self):
        """z.litertlm was built for one length up to the commit c1 and is sized at load since c2. A record that names its revision says which one it ran."""
        entries = {"3" * 64: {"tokens": 4096, "fixed": True, "read_from": "org/m/z.litertlm", "commits": ["c0", "c1"]},
                   "4" * 64: {"tokens": 32770, "fixed": False, "read_from": "org/m/z.litertlm", "commits": ["c2"]}}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.json")
            with open(path, "w") as fh:
                json.dump(entries, fh)
            with patch.object(board, "LITERTLM_CONTEXT_JSON", path), patch.object(board, "ROOT", tmp):
                board._litertlm_lengths.cache_clear()
                for n, (revisions, want) in enumerate(((["c1"], 4096), (["c0", "c1"], 4096), (["c2"], 0), (["c1", "c2"], None), (["c9"], None), ([None], None), (["c1", None], None))):
                    with open(os.path.join(tmp, f"{n}.jsonl"), "w") as fh:
                        fh.writelines(json.dumps({"id": str(i), "modelRevision": r}) + "\n" for i, r in enumerate(revisions))
                    row = {"model_id": "org/m", "model_file": "z.litertlm", "model_sha256": "", "records": [(f"{n}.jsonl", str(i)) for i in range(len(revisions))]}
                    self.assertEqual(board.own_length("mac", ("litert-lm", row)), want, revisions)
                self.assertIsNone(board.own_length("mac", ("litert-lm", dict(row, records=[]))))
        board._litertlm_lengths.cache_clear()

    def test_the_first_token_of_llama_cpp(self):
        """The test app clears the whole cache inside the time to the first token, llama.cpp's own server does not."""
        for plat, known in (("mac", False), ("ios", False), ("android", True), ("windows", True), ("linux", True)):
            self.assertEqual(board._any_length(plat, ("llama.cpp-gpu", {"device": "Mac16,9"} if plat == "mac" else {}), "ttft_ms"), known, plat)
            self.assertTrue(board._reserved_line(plat, ("llama.cpp-gpu", {"device": "Mac16,9"} if plat == "mac" else {}), "decode_tps"))

    def test_every_line_on_a_reserved_length_has_its_source(self):
        """What stands there lets a runtime be called faster: each line was read in the engine's source or measured, and says where."""
        lines, seen = board._reserved_lines(), set()
        for x in lines:
            self.assertIn(x["engine"], board.ENGINES)
            self.assertLessEqual(set(x["metrics"]), set(board.SPEEDS))
            self.assertIn("{name}", x["says"])
            self.assertTrue(x["source"])
            # "measured" holds for the place it was measured at, and names its records; "by its design" was read in the engine's code, for one place or for all
            self.assertEqual((x["how"], bool(x["records"] and x.get("place"))), ("measured", True) if x["records"] else ("by its design", False))
            for source in x["records"]:      # a file, or a set of runs where the records are here
                self.assertTrue((ROOT / source).exists() or source.startswith("results/raw/") and not (ROOT / "results" / "raw").is_dir(), source)
            for key in ((x["engine"], p, x.get("place"), m) for p in x["platforms"] for m in x["metrics"]):
                self.assertNotIn(key, seen)
                seen.add(key)
        how = lambda plat, arm: board._reserved_line(plat, (arm, {"device": "Mac16,9"} if plat == "mac" else {}), "decode_tps")["how"]  # noqa: E731
        self.assertEqual([how(*x) for x in (("mac", "llama.cpp"), ("mac", "llama.cpp-cpu"), ("android", "llama.cpp"), ("android", "llama.cpp-gpu"), ("windows", "llama.cpp-gpu"))],
                         ["measured", "by its design", "measured", "by its design", "by its design"])

    def test_a_row_of_this_repository(self):
        """Qwen3 0.6B at 8 bits: the runs on the Mac asked for 2,048, the file holds 4,096."""
        with open(ROOT / "results" / "summary" / "device-runs.csv", encoding="utf-8", newline="") as fh:
            runs = [r for r in csv.DictReader(fh) if (r["platform"], r["runtime"], r["model_id"], r["context_tokens"]) == ("mac", "litert-lm", "litert-community/Qwen3-0.6B/dynamic_int8", "2048")]
        self.assertTrue(runs)
        self.assertEqual(board.context_note("mac", ("litert-lm", board.arm_row(runs))), "asked for a context of 2,048 tokens, runs with 4,096: its file is built for that length")


del fixture, SHORT
if __name__ == "__main__":
    unittest.main()

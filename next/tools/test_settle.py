#!/usr/bin/env python3
"""Tests of settle.py: which of two files has the place after they were measured in turns."""
import copy
import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "next"), str(ROOT / "next/tools")]
import settle       # noqa: E402

MAC, CPU, GPU = {"machine": "kind:Mac", "processor": "gpu"}, {"machine": "kind:Mac", "processor": "cpu"}, "gpu"


class Book(dict):
    def file_of(self, mark):
        return self["files"].get(mark)

    def runtimes_for(self, file):
        return self.get("programs", ["a-runtime"])


def number(file, ms, day="2027-01-01", session=1, checked=True, **more):
    return {"file": {"mark": file}, "values": {"total_ms": {"v": ms}}, "day": day, "session": session, "checked": checked, "conditions": {}, **more}


def page(**rows):
    """rows: {name of a row: its numbers}, all on one Mac's GPU"""
    view = {"rows": [], "numbers": {}}
    for name, numbers in rows.items():
        ids = []
        for n in numbers:
            ids.append(len(view["numbers"]))
            view["numbers"][str(ids[-1])] = n
        view["rows"].append({"id": name, "machine": "m1", "processor": GPU, "task": "t", "cells": {"a-runtime": {"all": ids}}})
    return view


class Settle(unittest.TestCase):
    programs = ["a-runtime"]

    def setUp(self):
        line = {"model": "m", "kind": "gguf", "facts": {"bits": "4"}, "from": "hf:x/y/z.gguf"}
        self.book = Book(machines={"m1": {"kind": "Mac"}}, processors={"cpu": {}, "gpu": {}, "npu": {}}, files={
            "old": {"id": "old", **line, "first_on": [dict(MAC), dict(CPU)]}, "new": {"id": "new", **line, "beside_on": [dict(MAC)]}})

    def word(self, **rows):
        return settle.judge(settle.pairs(self.book, page(**rows), "new", "old", "Mac", GPU))[0]

    def test_words(self):
        pair = lambda old, new, **k: [number("old", old, **k), number("new", new, **k)]
        self.assertEqual(self.word(a=pair(1000, 900), b=pair(1000, 1010)), "faster")
        self.assertEqual(self.word(a=pair(1000, 1100)), "kept")
        self.assertEqual(self.word(a=pair(1000, 980)), "kept")                              # within 3 percent
        self.assertEqual(self.word(a=pair(1000, 700), b=pair(1000, 1050)), "open")          # one row each way
        self.assertEqual(self.word(a=pair(1000, 900, checked=False)), "open")
        self.assertEqual(self.word(a=pair(1000, 900, uncoloured=["answers"])), "open")
        self.assertEqual(self.word(a=pair(1000, 1100, checked=False)), "kept")              # a slow file needs no answers
        self.assertEqual(self.word(a=[number("old", 1000)]), "open")

    def test_the_width_of_the_row(self):
        pair = [number("old", 1100), number("new", 1000)]
        self.assertEqual(self.word(a=pair), "faster")
        self.book["widths"] = {("kind:Mac", GPU, "total_ms", "t"): {"percent": 20}}
        self.book["widths"][("m1", GPU, "total_ms", "t")] = {"percent": 20}
        self.assertEqual(self.word(a=pair), "kept")
        self.assertEqual(self.word(a=[number("old", 1300), number("new", 1000)]), "faster")

    def test_a_shorter_reply_does_not_win(self):
        self.assertEqual(self.word(a=[number("old", 1000, reply_tokens=256), number("new", 500, reply_tokens=128)]), "open")
        self.assertEqual(self.word(a=[number("old", 1000, reply_tokens=256), number("new", 500, reply_tokens=255)]), "faster")

    def test_numbers_of_another_kind_of_machine_are_not_read(self):
        self.book["machines"]["m1"]["kind"] = "iPhone"
        self.assertEqual(self.word(a=[number("old", 1000), number("new", 500)]), "open")

    def test_only_one_sitting_is_read_and_the_latest(self):
        apart = [number("old", 1000, session=1), number("new", 500, session=2)]
        self.assertEqual(self.word(a=apart), "open")
        self.assertEqual(self.word(a=[number("old", 1000), number("new", 500, release="2")]), "open")      # two releases are no pair
        early = [number("old", 1000), number("new", 500)]
        late = [number("old", 1000, day="2027-01-08"), number("new", 1200, day="2027-01-08")]
        self.assertEqual(self.word(a=late + early), "kept")

    def test_all_releases_timed_together_are_read(self):
        """Whichever release the page names first: one faster and one slower is no verdict."""
        pair = lambda old, new, release: [number("old", old, release=release), number("new", new, release=release)]
        for some in (pair(1000, 800, "1") + pair(1000, 1200, "2"), pair(1000, 1200, "2") + pair(1000, 800, "1")):
            self.assertEqual(self.word(a=some), "open")
        self.assertEqual(self.word(a=pair(1000, 800, "1") + pair(1000, 850, "2")), "faster")

    def test_a_second_program_keeps_its_file(self):
        """One program takes a file by a word of its own. Where the lines cannot say both, nothing changes."""
        self.book["programs"] = self.programs = ["a-runtime", "another"]
        self.book["files"]["old"]["first_on"] = [MAC, {**CPU, "runtime": "a-runtime"}]
        before = self.first(self.book["files"])
        changed, said = self.lines(1000, 800)
        after = self.first({**self.book["files"], **changed})
        self.assertEqual({p: x for p, x in before.items() if p != ("Mac", "gpu")}, {p: x for p, x in after.items() if p != ("Mac", "gpu")})

    def test_the_mean_needs_three_percent_too(self):
        self.assertEqual(self.word(a=[number("old", 1040), number("new", 1000)], b=[number("old", 1000), number("new", 1000)]), "kept")

    def test_the_fastest_launch_counts_and_all_of_them_are_checked(self):
        self.assertEqual(self.word(a=[number("old", 1000), number("new", 800), number("new", 1200)]), "faster")
        self.assertEqual(self.word(a=[number("old", 1000), number("new", 800), number("new", 900, checked=False)]), "open")

    def test_a_machine_with_words_of_its_own_is_watched(self):
        self.book["files"]["old"]["first_on"] = [MAC]
        self.book["files"]["rest"] = {**{k: v for k, v in self.book["files"]["old"].items() if k != "first_on"}, "id": "rest", "first_on": [{"machine": "m1", "processor": "cpu"}]}
        before = settle.first(self.book["files"], settle.run.sort_of(self.book["files"]["old"]), {"a-runtime": ""}, "m1", "Mac", "cpu")
        changed, said = self.lines(1000, 800)
        self.assertEqual(before, settle.first({**self.book["files"], **changed}, settle.run.sort_of(self.book["files"]["old"]), {"a-runtime": ""}, "m1", "Mac", "cpu"))

    def test_machines_have_to_agree(self):
        self.assertEqual(settle.judge({("m1", "r"): {"a": (1.2, True, .05)}, ("m2", "r"): {"a": (1.0, True, .05)}})[0], "open")
        self.assertEqual(settle.judge({("m1", "r"): {"a": (1.2, True, .05)}, ("m2", "r"): {"a": (1.1, True, .05)}})[0], "faster")

    def lines(self, old, new):
        before = copy.deepcopy(self.book)
        changed, said = settle.lines(self.book, page(a=[number("old", old), number("new", new)]))
        self.assertEqual(self.book, before)
        return changed, [s[3] for s in said]

    def test_the_faster_one_gets_this_place_and_no_other(self):
        changed, said = self.lines(1000, 800)
        self.assertEqual(said, ["faster"])
        self.assertTrue(any(settle.read_lists.is_here(w, "", "Mac", "gpu") for w in changed["new"]["first_on"]))
        self.assertNotIn("beside_on", changed["new"])
        self.assertTrue(all(settle.read_lists.is_here(w, "", "Mac", "cpu") for w in changed["old"]["first_on"]))
        self.assertFalse(any(settle.read_lists.is_here(w, "", "Mac", "gpu") for w in changed["old"]["first_on"]))

    def test_a_slower_one_leaves_the_turns(self):
        changed, said = self.lines(1000, 1200)
        self.assertEqual((said, list(changed)), (["kept"], ["new"]))
        self.assertFalse({"first_on", "beside_on"} & set(changed["new"]))

    def test_another_place_goes_on(self):
        self.book["files"]["new"]["beside_on"].append(dict(CPU))
        changed, said = self.lines(1000, 1200)
        self.assertEqual(said, ["open", "kept"] if settle.PROCESSORS.index("cpu") < settle.PROCESSORS.index("gpu") else ["kept", "open"])
        self.assertTrue(any(settle.read_lists.is_here(w, "", "Mac", "cpu") for w in changed["new"]["beside_on"]))
        self.assertFalse(any(settle.read_lists.is_here(w, "", "Mac", "gpu") for w in changed["new"]["beside_on"]))

    def first(self, files):
        return {p: settle.first(files, settle.run.sort_of(files["old"]), dict.fromkeys(self.programs, ""), "", *p) for p in settle.itertools.product(settle.PLATFORMS, ("cpu", "gpu", "npu"))}

    def test_who_goes_first_at_every_place(self):
        """Whatever the lines say: the settled place takes the one that won, and every other place the one that it took before."""
        line, iphone = {k: v for k, v in self.book["files"]["new"].items() if k != "beside_on"}, {"machine": "kind:iPhone", "processor": "gpu"}
        for name, more in (("the loser had no other word", dict(old=dict(first_on=[MAC]), rest={}, new={})), ("the rest comes first", dict(rest={}, old=dict(first_on=[MAC]), new={})),
                           ("made for the GPU alone", dict(old={}, new=dict(made_for=[dict(processor="gpu")]))), ("everywhere", dict(old=dict(first_on=[{"machine": "*"}]), new={})),
                           ("the first one stands beside another elsewhere", dict(old=dict(first_on=[MAC], beside_on=[iphone]), rest={}, new={}))):
            for ms, winner in ((800, "new"), (1200, "old")):
                with self.subTest(name, winner=winner):
                    self.book["files"] = {k: {**line, "id": k, **m, **(dict(beside_on=[dict(MAC)]) if k == "new" else {})} for k, m in more.items()}
                    want = {**self.first(self.book["files"]), ("Mac", "gpu"): {"a-runtime": {winner}}}
                    changed, said = self.lines(1000, ms)
                    self.assertIn("faster" if winner == "new" else "kept", said)
                    self.assertEqual(want, self.first({**self.book["files"], **changed}))

    def test_counted_answers_that_were_not_compared_are_no_check(self):
        self.assertEqual(self.word(a=[number("old", 1000), number("new", 900, uncoloured=["unchecked"])]), "open")

    def test_the_command(self):
        """The whole command on the real lists: one place of the first small pair it finds."""
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(ROOT / "next/lists", Path(tmp) / "next/lists")
            path = Path(tmp) / "next/lists/files.jsonl"
            rows = [json.loads(x) for x in path.read_text().splitlines()]
            book = settle.read_lists.read(path.parent)
            old, new = next((a, b) for a in rows for b in rows if a["id"] != b["id"] and a["kind"] == "gguf" and a["model"] == b["model"]
                            and settle.run.sort_of(book["files"][a["id"]]) == settle.run.sort_of(book["files"][b["id"]]) and a.get("mark") and b.get("mark")
                            and not {"first_on", "beside_on", "made_for", "helper"} & (set(a) | set(b)) and rows.index(a) < rows.index(b)
                            and settle.first(book["files"], settle.run.sort_of(book["files"][a["id"]]), {"llama.cpp": ""}, "", "Mac", "gpu") == {"llama.cpp": {a["id"]}})
            new["beside_on"] = [MAC]
            path.write_text("".join(json.dumps(x, ensure_ascii=False, separators=(",", ":")) + "\n" for x in rows))
            before = path.read_bytes().splitlines()
            view = page(a=[number(old["mark"], 1000), number(new["mark"], 500)])
            view["rows"][0]["machine"] = next(k for k, m in book["machines"].items() if m.get("kind") == "Mac")
            (Path(tmp) / "view.json").write_text(json.dumps(view))
            for more, lines in ((["--dry-run"], 0), ([], 1)):
                with patch.object(settle, "ROOT", Path(tmp)), patch.object(sys, "argv", ["settle.py", tmp, *more]), redirect_stdout(io.StringIO()) as said:
                    settle.main()
                self.assertIn(f"faster: {new['id']} on Mac/gpu", said.getvalue())
                changed = [i for i, (a, b) in enumerate(zip(before, path.read_bytes().splitlines())) if a != b]
                self.assertEqual(len(changed) if more else changed, lines if more else [rows.index(new)])

    def test_nothing_measured_changes_nothing(self):
        self.assertEqual(settle.lines(self.book, page())[0], {})


if __name__ == "__main__":
    unittest.main()

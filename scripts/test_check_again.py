#!/usr/bin/env python3
"""scripts/check_again.py with a made-up table, made-up releases and pages (no network): when a line comes back, and when it goes.
The two lists of this checkout are read as they are."""
import datetime
import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

os.environ["TZ"] = "UTC0"       # a day below is one of this clock
time.tzset()
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_again as again  # noqa: E402
import fastest_forms  # noqa: E402
import release_watch as watch  # noqa: E402

TODAY = datetime.date(2026, 12, 24)
LOOK = again.look
NOTHING_LEFT = {"read_on": "2026-12-24", "files": []}
PAGE = "# Guide\n## Threads\nSet 4 on phones.\n```\n# a comment\n```\n### On tablets\nThe same.\n## Memory\nAny.\n"


def line(name="a", runtime="llama.cpp", watch=("github:ggml-org/llama.cpp",), checked="2026-12-23", release="b13368", processor="CPU", **more):
    return {**dict(id=name, platform="android", processor=processor, runtime=runtime, watch=list(watch), release=release, found="-",
                   form="its general build", source="-", checked_on=datetime.date.fromisoformat(checked)), **more}


def found(name, newest, day, news=(), why=None):
    return watch.Found(name, name, [], newest, day, True, why, "read its guide", list(news))


class CheckAgain(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = folder.name
        os.makedirs(os.path.join(self.root, "methodology"))
        self.pages = {}
        change = patch.object(watch, "said_by", self.said_by)
        change.start()
        self.addCleanup(change.stop)

    def said_by(self, cmd, what):
        if cmd[-1] not in self.pages:
            raise watch.NotRead(f"{what}: no answer")
        return self.pages[cmd[-1]]

    def look(self, lines, *found, left=NOTHING_LEFT, today=TODAY):
        with patch.object(fastest_forms, "table", lambda path=None: lines):
            return again.look(self.root, today, list(found), left)

    def due(self, *args, **kw):
        """{line: [(kind, place, what)]}"""
        return {k: [(d.kind, d.place, d.what) for d in v] for k, v in self.look(*args, **kw).due.items()}

    def source(self, part="## Threads", url="https://github.com/org/engine/blob/" + "a" * 40 + "/docs/guide.md", place="android CPU llama.cpp", sha=None):
        sha = sha or hashlib.sha256(again.passage(PAGE, part).encode()).hexdigest()
        with open(os.path.join(self.root, again.SOURCES), "w", encoding="utf-8") as fh:
            row = "threads", place, "threads", "4", "a file", url, part, sha, "2026-12-20"
            fh.write("\t".join(again.SOURCE_COLUMNS) + "\n" + "\t".join(row) + "\n")
        self.pages["https://raw.githubusercontent.com/org/engine/HEAD/docs/guide.md"] = PAGE

    def test_a_new_release(self):
        lines, place = [line()], "github:ggml-org/llama.cpp"
        self.assertEqual(self.due(lines, found("llama.cpp", "b13368", "2026-12-15")), {})
        self.assertEqual(self.due(lines, found("llama.cpp", "b13800", "2026-12-24")), {"a": [("release", place, "b13800")]})
        # looked at on a later day, and decided: gone, whatever the line runs
        self.assertEqual(self.due(lines, found("llama.cpp", "b13800", "2026-12-22")), {})
        # on the same day: only where the line names it, as a build of it too
        self.assertEqual(self.due(lines, found("llama.cpp", "b13800", "2026-12-23")), {"a": [("release", place, "b13800")]})
        tried = line(tried_release="2026-12-23 results/trials/b13800-snapdragon")
        self.assertEqual(self.due([tried], found("llama.cpp", "b13800", "2026-12-23")), {})
        self.assertIn("a", self.due([line(form="b138001")], found("llama.cpp", "b13800", "2026-12-23")))
        # the line is about a newer build than the newest release
        self.assertEqual(self.due([line(release="b13900")], found("llama.cpp", "b13800", "2026-12-24")), {})

    def test_what_came_out_later_on_the_day_of_the_look(self):
        """Looked at on the 24th at 02:00 in Japan; the release came out at 05:00 there, which is the 23rd in UTC."""
        os.environ["TZ"] = "JST-9"
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(os.environ.update, TZ="UTC0")
        day = watch.day_here("2026-12-23T20:00:00Z")
        self.assertEqual(self.due([line(checked="2026-12-24")], found("llama.cpp", "b13800", day)), {"a": [("release", "github:ggml-org/llama.cpp", "b13800")]})

    def test_a_broken_file_costs_one_sentence_and_not_the_morning(self):
        whole = {"look": lambda *a, **k: again.Report([], {}, [], []), "left_out": lambda *a: None, "counts": lambda *a: [], "paragraphs": lambda *a: []}
        for name, error in (("look", RuntimeError("a trial")), ("look", AttributeError("a list")), ("left_out", TypeError("no files")),
                            ("counts", KeyError("day")), ("paragraphs", IndexError("words"))):
            with patch.multiple(again, **{**whole, name: Mock(side_effect=error)}):
                said = again.report(self.root, whole=True)
            self.assertEqual((len(said), said[0].startswith("not known which lines"), type(error).__name__ in said[0]), (1, True, True), said)

    def test_two_places_of_one_runtime(self):
        """MLX Swift's lines hold the release of mlx-swift-lm; the core has numbers of its own. One release in two places is one entry."""
        swift = line(runtime="mlx-swift", release="3.33.0=ca661dc6885f",
                     watch=("github:ml-explore/mlx-swift-lm", "github:ml-explore/mlx-swift"))
        self.assertEqual(self.due([swift], found("mlx-swift-lm", "3.33.0", "2026-12-24"), found("mlx-swift", "0.34.0", "2026-12-24")),
                         {"a": [("release", "github:ml-explore/mlx-swift", "0.34.0")]})
        both = line(runtime="executorch", release="v1.5.1", watch=("github:pytorch/executorch", "maven:org.pytorch:executorch-android"))
        self.assertEqual(self.due([both], found("executorch", "1.7.0", "2026-12-24")),
                         {"a": [("release", "github:pytorch/executorch", "1.7.0")]})

    def test_a_commit_on_main_and_a_file(self):
        place, main = "hub:org/model", "github:apple/coreai-models@main"
        lines = [line("ane", "core-ai", (main,)), line("early", "litert-lm", (place,), "2026-12-20"), line("late", "litert-lm", (place,))]
        got = self.due(lines, found("core-ai main", "802ee4a3b", "2026-12-24", ["802ee4a3b 2026-12-24 Repair it", "3af45d0e9 2026-12-21 Before"]),
                       found(place, "2026-12-23", "2026-12-23", ["x/b.litertlm 2026-12-23", "a.litertlm 2026-12-21"]))
        self.assertEqual(got, {"ane": [("commit", main, "802ee4a3b")], "late": [("file", place, "x/b.litertlm")],
                               "early": [("file", place, "x/b.litertlm"), ("file", place, "a.litertlm")]})

    def test_a_line_that_nobody_looked_at(self):
        r = self.look([line("a", checked="2026-12-17"), line("b", checked="2026-12-16"), line("c", checked="2026-12-01")])
        self.assertEqual(sorted(r.due), ["b", "c"])
        self.assertEqual(again.counts(r)[0], "lines older than 7 days: 2 of 3 (the oldest: c, 2026-12-01)")
        self.assertIn("because something came out: 0 of 3 lines, 0 things", again.counts(r)[1])
        self.assertEqual(again.counts(self.look([line()]))[0], "lines older than 7 days: 0 of 1")

    def test_a_guide_that_changed(self):
        self.source()
        lines = [line("cpu"), line("gpu", processor="GPU"), line("other", runtime="uzu")]
        self.assertEqual(self.due(lines), {})
        url = "https://raw.githubusercontent.com/org/engine/HEAD/docs/guide.md"
        self.pages[url] = PAGE.replace("Any.", "More.")      # another section
        self.assertEqual(self.due(lines), {})
        self.pages[url] = PAGE.replace("Set 4", "Set 6")
        self.assertEqual(self.due(lines), {"cpu": [("guide", "guide:threads", "read")]})
        self.pages[url] = PAGE.replace("## Threads", "## Cores")
        self.assertIn("are gone from the page", self.look(lines).due["cpu"][0].words)
        del self.pages[url]      # no answer is not "no change"
        r = self.look(lines)
        self.assertEqual((r.due, len(r.unknown)), ({}, 1))
        self.source(place="* * *")
        self.pages[url] = PAGE.replace("Set 4", "Set 6")
        self.assertEqual(sorted(self.due(lines)), ["cpu", "gpu", "other"])

    def test_the_part_of_a_page(self):
        self.assertEqual(again.passage(PAGE, "## Threads"), "## Threads\nSet 4 on phones.\n```\n# a comment\n```\n### On tablets\nThe same.")
        self.assertEqual(again.passage(PAGE, "lines: phones|tablets"), "Set 4 on phones.\n### On tablets")
        self.assertEqual((again.passage(PAGE, "lines: windows"), again.passage(PAGE, "# Threads")), (None, None))
        self.assertEqual(again.passage("a \nb\n", "whole"), "a\nb")

    def test_a_person_read_the_guide(self):
        self.source()
        self.pages.update({"https://raw.githubusercontent.com/org/engine/HEAD/docs/guide.md": PAGE.replace("Set 4", "Set 6"),
                           "HEAD": "b" * 40 + "\tHEAD\n"})
        self.assertEqual(list(self.due([line()])), ["a"])
        again.take("threads", self.root, TODAY)
        self.assertEqual(self.due([line()]), {})
        x, = again.sources(self.root)
        self.assertEqual((x["read_on"], x["url"], x["value"]),
                         ("2026-12-24", "https://github.com/org/engine/blob/" + "b" * 40 + "/docs/guide.md", "4"))
        with self.assertRaisesRegex(ValueError, "no line nobody"):
            again.take("nobody", self.root, TODAY)

    def test_a_source_that_is_not_whole(self):
        for wrong in (dict(url="https://github.com/org/engine/blob/main/docs/guide.md"), dict(place="android CPU"),
                      dict(part="Threads", sha="0" * 64)):
            self.source(**wrong)
            with self.assertRaises(ValueError):
                again.sources(self.root)
            self.assertEqual(len(self.look([line()]).unknown), 1)

    def test_files_that_the_model_list_leaves_out(self):
        chip = {"ref": "org/model/a_sm8850.litertlm", "day": "2026-12-24", "reason": "made for one chip", "sha256": "0" * 64}
        left = {"read_on": "2026-12-24", "files": [chip, {**chip, "ref": "other/repo/sub/b.gguf"}], "not_read": ["ONNX files: not reached"]}
        r = self.look([line("a", "litert-lm", ("hub:org/model",)), line("b")], left=left)
        self.assertEqual([(d.kind, d.place, d.what) for d in r.due["a"]], [("file", "hub:org/model", "a_sm8850.litertlm")])
        self.assertEqual(([(d.place, d.what) for d in r.loose], r.unknown), ([("hub:other/repo", "sub/b.gguf")], ["ONNX files: not reached"]))
        self.assertIn("other/repo/sub/b.gguf of 2026-12-24 is in no list of ours: made for one chip", "\n".join(again.paragraphs(r)))
        looked = line("a", "litert-lm", ("hub:org/model",), found="a_sm8850.litertlm: slower", checked="2026-12-24")
        self.assertEqual(self.due([looked], left=left), {})
        for old in (None, {"read_on": "2026-12-21", "files": []}):
            self.assertEqual(len(self.look([line()], left=old).unknown), 1)

    def test_what_a_program_and_the_morning_get(self):
        lines = [line("a"), line("b")]
        with patch.object(fastest_forms, "table", lambda path=None: lines), patch.object(again, "left_out", lambda: NOTHING_LEFT), \
                patch.object(watch, "look", lambda: [found("llama.cpp", "b13800", "2099-01-01"), found("uzu", None, None, why="no answer")]):
            self.assertEqual(sorted(again.again(self.root)), ["a", "b"])
            short, whole = again.report(self.root), again.report(self.root, whole=True)
            path = os.path.join(self.root, "again.json")
            with patch("builtins.print"), patch.object(again, "look", lambda left: LOOK(self.root, today=TODAY, left=left)):
                self.assertEqual(again.main(["--json", path]), 2)
        self.assertTrue(short[0].startswith("lines older than 7 days: "))
        self.assertIn("because something came out: 2 of 2 lines, 1 things", short[1])
        self.assertIn("not looked at: uzu: no answer", short)
        self.assertEqual(whole[len(short):], ["llama.cpp b13800 is out since 2099-01-01. Lines: a, b. Next: read its guide"])
        with open(path, encoding="utf-8") as fh:
            written = json.load(fh)
        self.assertEqual((written["again"]["b"][0]["what"], written["not_read"]), ("b13800", ["uzu: no answer"]))
        with patch.object(fastest_forms, "table", side_effect=fastest_forms.Broken("line 7")):
            self.assertIn("Broken: line 7", again.report(self.root)[0])

    def test_no_table(self):
        self.assertEqual(self.look([]).unknown, [f"{fastest_forms.TABLE} has no lines"])

    def test_the_two_lists_of_this_checkout(self):
        """Each source belongs to a line of the table, and each number of threads that we pass has its maker's page."""
        lines, sources = fastest_forms.load(os.path.join(again.ROOT, fastest_forms.TABLE)), again.sources()
        self.assertTrue(sources)
        self.assertEqual([x["id"] for x in sources if not any(again.fits(x, one) for one in lines)], [])
        sys.path.insert(0, os.path.join(again.ROOT, "android", "bench"))
        import phone_settings
        for runtime, threads in phone_settings.THREADS.items():
            said = [x["value"] for x in sources if x["setting"].startswith("threads")
                    and again.fits(x, dict(platform="android", processor="CPU", runtime=runtime))]
            self.assertEqual(said, [str(threads)], f"{runtime}: {again.SOURCES} names the maker's page behind phone_settings.THREADS")


if __name__ == "__main__":
    unittest.main()

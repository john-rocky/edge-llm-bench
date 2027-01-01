"""Independent examples of what the page must display."""

from copy import deepcopy
import importlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

if __package__:
    from . import check_words
else:
    import check_words


PAGE = Path(__file__).resolve().parent
STEPS = [[99.95, 0], [9.995, 1], [0, 2]]


class Words(unittest.TestCase):
    def setUp(self):
        # Deliberately store the cells and measures out of display order.
        self.cells = {
            "red": {"show": {"now": {"rate": 3, "init": 3}}},
            "blue": {"show": {"now": {"init": 2, "rate": 2}, "then": {"rate": 2}}},
            "gold": {"show": {"now": {"init": 4, "rate": 1}, "then": {"rate": 5}}},
        }
        self.row = {"id": "row7", "cells": self.cells}
        self.view = {
            "orders": True,
            "rows": [self.row],
            "runtimes": [{"id": "gold", "label": "Fin"}, {"id": "blue", "label": "Fin.2"},
                         {"id": "red", "label": "Fern"}],
            "views": [{"id": "now"}, {"id": "then"}],
            "measures": [{"id": "rate", "label": "Rate", "digits": STEPS}, {"id": "init", "label": "Rate first", "digits": STEPS},
                         {"id": "size", "label": "Size", "digits": STEPS}],
        }
        self.pairs = []
        self.words = []

    def line(self, text, **fields):
        self.words.append({"text": text, "place": "head", **fields})

    def put(self, word, runtime="gold", view="now", comparison=None):
        cell = self.cells[runtime]
        if comparison:
            group = cell.setdefault("beside_in", {}).setdefault(comparison, {})
        else:
            group = cell.setdefault("beside", {})
        group.setdefault(view, []).append(word)

    def pair(self, why, **fields):
        self.pairs.append(dict({"row": "row7", "view": "now", "measure": "rate", "a": 1, "b": 2,
                                "order": "open", "may": False, "why": why}, **fields))

    def check(self):
        return check_words.faults(self.view, self.pairs, self.words)

    def reason_fault(self, text, measure="rate"):
        errors = self.check()
        parts = ("row7", "now", "gold", "blue", measure, text)
        self.assertTrue(any(all(part in error for part in parts) for error in errors), errors)

    def test_first_whole_match(self):
        self.line("archived *")
        self.line("* / *", holds="always")
        self.put("archived 1 / 2")
        self.put({"text": "1 / 2", "holds": ["rate", "init"]})
        self.assertEqual(self.check(), [])
        self.words.reverse()
        self.assertIn("archived 1 / 2", self.check()[0])

    def test_views_limit_first_match(self):
        self.line("label *", place="details", views=["then"])
        self.line("label 1", holds="always")
        self.put({"text": "label 1", "holds": ["rate", "init"]})
        self.put("label 1", view="then")
        self.assertEqual(self.check(), [])

    def test_patterns_are_literal_except_placeholders(self):
        self.line("{runtime}: [*](*)")
        for text in ("Fin: []()", "Fin.2: [a b](4)", "Finx2: []()", "Fin: []() extra",
                     "other Fin: []()", "blue: []()"):
            self.put(text)
        self.line("[*](*)")          # what stands behind a runtime's name is asked for by itself
        self.assertEqual(check_words.unknown(self.view, self.words),
                         ["Finx2: []()", "Fin: []() extra", "other Fin: []()", "blue: []()"])

    def test_a_name_in_front_is_taken_off(self):
        self.line("not shown: *")
        self.line("* of *", holds=["few"])
        self.line("{runtime}: *")
        self.pair("few")
        self.put({"text": "Fin.2: 1 of 3", "holds": ["rate"]})
        self.put({"text": "Fin.2: not shown: 1 of 3"})          # the first line that fits the whole of it means other words
        self.put({"text": "Fin.2: its fan was off", "measure": "size", "holds": ["size"]})
        self.row["open"] = {"now": ["Fin and Fin.2: few"]}
        self.assertEqual(self.check(), [])
        self.assertEqual(check_words.unknown(self.view, self.words), ["Fin.2: its fan was off"])
        self.line("its fan was off", place="details")
        self.assertIn("its fan was off", self.check()[0])          # what the list sends to the details is no letter behind a name either

    def test_unknown_once_in_table_order(self):
        self.line("known", views=["now"])
        self.put("third", "blue")
        self.put("first", "red")
        self.put("first")
        self.put("known")
        self.put({"text": "known"}, view="then")
        self.put("second", comparison="gold~blue")
        self.view["rows"].append({"id": "last", "cells": {"gold": {"beside": {"now": ["last"]}}}})
        self.assertEqual(check_words.unknown(self.view, self.words), ["first", "known", "second", "third", "last"])

    def test_unknown_always_and_no_input_changes(self):
        self.put({"text": "new", "holds": ["rate", "init"]})
        self.put({"text": "more", "measure": "init", "holds": ["init"]}, comparison="blue~gold")
        self.put("unlisted", view="then")
        before = deepcopy(self.view)
        errors = self.check()
        self.assertEqual(self.view, before)
        self.assertEqual(len(errors), 1)
        for part in ("row7", "then", "gold", "unlisted", "absent", "rate"):
            self.assertIn(part, errors[0])

    def test_always_explicit_unshown_measure(self):
        self.line("warning *", holds="always")
        self.put({"text": "warning 1", "measure": "size", "holds": ["size"]})
        self.put({"text": "warning 2", "holds": ["rate", "init"]}, comparison="gold~red")
        self.assertEqual(self.check(), [])

    def test_measures_exact_order_once(self):
        self.line("risk", holds="always")
        item = {"text": "risk", "holds": ["rate", "init"]}
        self.put(item)
        self.assertEqual(self.check(), [])
        for bad in (["rate"], ["rate", "init", "size"], ["init", "rate"], ["rate", "init", "init"], []):
            with self.subTest(bad=bad):
                item["holds"] = bad
                error, = self.check()
                for part in ("row7", "now", "gold", "risk", repr(bad), "['rate', 'init']"):
                    self.assertIn(part, error)

    def test_absence_is_distinct_from_empty(self):
        self.line("quiet")
        item = {"text": "quiet"}
        self.put(item)
        self.assertEqual(self.check(), [])
        for bad in ([], None, ["rate"]):
            item["holds"] = bad
            self.assertIn("absent", self.check()[0])

    def test_details_never_hold(self):
        self.line("private", place="details", holds="always")
        self.pair("private")
        self.row["open"] = {"now": ["Fin and Fin.2: private"]}
        item = {"text": "private"}
        self.put(item)
        self.assertEqual(self.check(), [])
        item["holds"] = ["rate"]
        self.assertIn("private", self.check()[0])

    def test_prefix_direction_and_literal_word(self):
        self.line("flag *")
        self.pair("flag A, with notes")
        self.row["open"] = {"now": ["Fin and Fin.2: flag A, with notes"]}
        self.put({"text": "flag A", "holds": ["rate"]})
        self.put("flag A, with notes and more")
        self.put("flag *")
        self.put("flag B")
        self.assertEqual(self.check(), [])

    def test_all_reasons_and_labels(self):
        self.line("cold")
        self.line("late")
        self.line("{runtime}: *")
        self.pair("Fin.2: cold; late")
        self.row["open"] = {"now": ["Fin and Fin.2: Fin.2: cold", "Fin and Fin.2: late"]}
        self.put("cold")
        self.put({"text": "cold", "holds": ["rate"]}, "blue")
        self.put({"text": "Fin.2: cold", "holds": ["rate"]})
        self.put({"text": "late", "holds": ["rate"]})
        self.put("Fern: late")
        self.put("Fin: cold", "blue")
        self.assertEqual(self.check(), [])
        self.row["open"]["now"].pop()
        self.reason_fault("late")

    def test_alias_binds_named_runtime_or_cell(self):
        self.line("trace", holds=["ignored", "{runtime} ran * trials"])
        self.line("{runtime}: trace", holds=["{runtime} ran * trials"])
        self.pair("Fin.2 ran 9 trials, yesterday")
        self.row["open"] = {"now": ["Fin and Fin.2: Fin.2 ran 9 trials, yesterday"]}
        self.put({"text": "Fin.2: trace", "holds": ["rate"]})
        self.put({"text": "trace", "holds": ["rate"]}, "blue")
        self.put("trace")
        self.put("Fin: trace", "blue")
        self.assertEqual(self.check(), [])

    def test_comparison_limits_pairs(self):
        self.line("missing")
        self.pair("missing")
        self.row["open"] = {"now": ["Fin and Fin.2: missing"]}
        self.put("missing", comparison="red~gold")
        self.put({"text": "missing", "holds": ["rate"]}, comparison="blue~gold")
        self.put("missing", "red")
        self.assertEqual(self.check(), [])

    def test_measure_selects_its_own_number(self):
        self.line("shaky")
        self.pair("shaky", a=2, b=4, measure="init")
        self.pair("unseen", a=4, b=2, measure="rate")
        self.row["open"] = {"now": ["Fin and Fin.2, Rate first: shaky"]}
        self.put({"text": "shaky", "holds": ["init"]})
        self.put({"text": "shaky", "measure": "rate"})
        self.put({"text": "shaky", "measure": "init", "holds": ["init"]})
        self.assertEqual(self.check(), [])

    def test_direct_and_listed_reasons_combine_once(self):
        self.line("mark", holds=["alias"])
        self.pair("alias; mark", measure="init", a=4)
        self.pair("mark")
        self.row["open"] = {"now": ["Fin and Fin.2, Rate first: alias", "Fin and Fin.2, Rate, Rate first: mark"]}
        self.put({"text": "mark", "holds": ["rate", "init"]})
        self.put({"text": "mark", "measure": "init", "holds": ["init"]}, "blue")
        self.assertEqual(self.check(), [])
        self.row["open"]["now"][0] = "Fin and Fin.2, Rate: alias"
        self.reason_fault("alias", "init")

    def test_row_b_and_other_row(self):
        self.pair("across", row_b="row8")
        self.pair("elsewhere", row="row8")
        self.assertEqual(self.check(), [])

    def test_unshown_and_other_view(self):
        self.line("past")
        self.pair("unshown", b=8, strongest=True)
        self.pair("past", view="then", a=5)
        self.row["open"] = {"then": ["Fin and Fin.2: past"]}
        self.put("past")
        self.put({"text": "past", "holds": ["rate"]}, view="then")
        self.assertEqual(self.check(), [])

    def test_only_open_orders(self):
        for order in ("a", "b", "same"):
            self.pair("ordered", order=order)
        self.assertEqual(self.check(), [])

    def test_shown_strongest_and_same_row(self):
        self.line("check")
        self.pair("check", strongest=True, row_b="row7")
        self.put({"text": "check", "holds": ["rate"]})
        self.row["open"] = {"now": ["Fin and Fin.2: check"]}
        self.assertEqual(self.check(), [])

    def test_known_reason_needs_only_prefix_in_list(self):
        self.pair("Fin: signal 3 lost, today")
        self.row["open"] = {"now": ["Fin and Fin.2: Fin: signal 3 lost, today"]}
        self.line("signal * lost", place="details", views=["then"])
        self.line("{runtime}: *")
        unlisted = lambda: check_words.unknown_reasons(self.view, self.pairs, self.words)
        self.assertEqual((self.check(), unlisted()), ([], ["signal 3 lost, today"]))          # told, and no fault
        self.words[0]["views"].append("now")
        self.assertEqual((self.check(), unlisted()), ([], []))

    def test_missing_alias_despite_another_line(self):
        self.pair("unstable")
        self.row["open"] = {"now": ["Fin and Fin.2: unstable"]}
        self.line("sample 1")
        self.line("sample *", holds=["unstable"])
        self.put("sample 1")
        self.reason_fault("unstable")
        self.words.pop()
        self.assertEqual(check_words.unknown_reasons(self.view, self.pairs, self.words), ["unstable"])

    def test_alias_coverage_requires_printed_measure(self):
        self.line("short", holds=["uncertain"])
        self.pair("uncertain")
        self.row["open"] = {"now": ["Fin and Fin.2: uncertain"]}
        word = {"text": "short", "holds": ["init"]}
        self.put(word)
        self.reason_fault("uncertain")
        word["holds"] = ["rate"]
        self.assertEqual(self.check(), [])

    def test_unrelated_hold_cannot_cover_alias(self):
        self.line("different", holds="always")
        self.line("sample", holds=["risk"])
        self.pair("risk")
        self.row["open"] = {"now": ["Fin and Fin.2: risk"]}
        self.put({"text": "different", "measure": "rate", "holds": ["rate"]})
        self.put("sample", comparison="gold~red")
        self.reason_fault("risk")

    def test_alias_coverage_respects_reason_label(self):
        self.line("sample", holds=["risk"])
        self.line("{runtime}: sample", holds=["risk"])
        self.pair("Fin.2: risk")
        self.row["open"] = {"now": ["Fin and Fin.2: Fin.2: risk"]}
        self.put("sample")
        self.reason_fault("Fin.2: risk")
        self.put({"text": "Fin.2: sample", "holds": ["rate"]})
        self.assertEqual(self.check(), [])

    def test_coverage_is_per_pair(self):
        self.line("sample", holds=["risk"])
        self.pair("risk")
        self.pair("risk", b=3)
        self.row["open"] = {"now": ["Fin and Fin.2: risk", "Fin and Fern: risk"]}
        self.put({"text": "sample", "holds": ["rate"]}, comparison="gold~red")
        self.reason_fault("risk")
        self.put({"text": "sample", "holds": ["rate"]}, "blue")
        self.assertEqual(self.check(), [])

    def test_undecided_is_enough_for_alias(self):
        self.line("alias", holds=["possible"])
        self.pair("possible", may=True, for_best="b")
        self.row["undecided"] = {"now": ["Fin and Fin.2: possible"]}
        self.assertEqual(self.check(), [])
        self.row["open"] = self.row.pop("undecided")
        self.reason_fault("possible")

    def test_undecided_must_name_this_pair_and_measure(self):
        self.line("weak")
        self.pair("weak", may=True, for_best="b")
        self.row["undecided"] = {"now": ["Fin and Fern: weak", "Fin and Fin.2, Rate first: weak"]}
        self.reason_fault("weak")

    def test_undecided_alone_where_the_marks_compare_the_two(self):
        self.line("weak")
        self.pair("weak", for_best="a")          # `may` false: an estimate leaves the order open, and somebody gets the mark
        self.row["open"] = {"now": ["Fin and Fin.2: weak"]}
        self.reason_fault("weak")
        self.row["undecided"] = self.row["open"]
        self.reason_fault("weak")
        del self.row["open"]
        self.assertEqual(self.check(), [])

    def test_undecided_still_holds(self):
        self.line("weak")
        self.pair("weak", may=True, for_best="a")
        self.row["undecided"] = {"now": ["Fin and Fin.2: weak"]}
        self.put({"text": "weak", "holds": ["rate"]})
        self.assertEqual(self.check(), [])
        del self.row["undecided"]
        self.reason_fault("weak")

    def test_exact_summary_location(self):
        self.line("note")
        self.pair("Fin.2: note: longer")
        why = "Fin.2: note: longer"
        for wrong in ("Fin and Fern: " + why, "Fin and Fin.2, Rate first: " + why,
                      "Fin and Fin.2: note: longer", "Fin and Fin.2: Fin.2: note",
                      "Fin and Fin.2 extra: " + why, "Fin and Fin.2: " + why + " still"):
            with self.subTest(wrong=wrong):
                self.row["open"] = {"now": [wrong], "then": ["Fin and Fin.2: " + why]}
                self.reason_fault(why)
        self.row["open"] = {"now": ["Fin.2 and Fin, Rate first, Rate: " + why]}
        self.assertEqual(self.check(), [])


class Best(unittest.TestCase):
    """The best number of a line without a mark: something in the line has to say why."""

    def setUp(self):
        self.pairs = []
        self.view = {
            "orders": True,
            "runtimes": [{"id": r, "label": r.title()} for r in "abc"], "views": [{"id": "now"}, {"id": "then"}],
            "measures": [{"id": "rate", "label": "Rate", "better": "high", "digits": STEPS},
                         {"id": "wait", "label": "Wait", "better": "low", "digits": STEPS},
                         {"id": "size", "label": "Size", "better": "low", "digits": STEPS, "between": False}],
            "numbers": {str(i): {"values": {"rate": {"v": rate}, "wait": {"v": wait}, "size": {"v": i}}}
                        for i, rate, wait in ((1, 9, 5), (2, 7, 3), (3, 7, 4), (4, 99, 1))},
            "rows": [{"id": "r", "cells": {k: {"all": [i, 4], "show": {"now": dict.fromkeys(("rate", "wait", "size"), i)}}
                                           for k, i in (("a", 1), ("b", 2), ("c", 3))}}],
        }
        self.cells = self.view["rows"][0]["cells"]
        self.cells["b"]["best"] = {"now": ["wait"]}

    def missing(self):
        return [tuple(part for part in ("a", "b", "c", "rate", "wait", "size", "now", "then")
                      if f" {part}," in f" {error}," or f" {part}:" in error)
                for error in check_words.faults(self.view, self.pairs, [])]

    def test_a_mark_is_enough(self):
        self.assertEqual(self.missing(), [("a", "rate", "now")])
        self.cells["b"]["best"]["now"].append("rate")          # the mark of a slower number says nothing of the best
        self.assertEqual(self.missing(), [("a", "rate", "now")])
        self.cells["a"]["best"] = {"now": ["rate"]}
        self.assertEqual(self.missing(), [])
        del self.cells["b"]["best"]
        self.assertEqual(self.missing(), [("b", "wait", "now")])          # here less is better

    def test_a_word_in_the_line(self):
        word = {"text": "why", "measure": "rate", "holds": ["rate"]}
        for runtime in "abc":
            with self.subTest(runtime):
                self.cells[runtime]["beside"] = {"now": [word]}
                self.assertEqual(self.missing(), [])
                del self.cells[runtime]["beside"]
        self.cells["a"]["beside_in"] = {"a~b": {"now": [word]}}          # said in one comparison alone
        self.assertEqual(self.missing(), [("a", "rate", "now")])
        self.cells["a"]["beside"] = {"now": [dict(word, measure="wait", holds=["wait"])], "then": [word]}
        self.assertEqual(self.missing(), [("a", "rate", "now")])

    def test_an_open_order(self):
        def pair(a, b, **more):
            return dict({"row": "r", "view": "now", "measure": "rate", "a": a, "b": b, "order": "open", "may": False, "why": "x"}, **more)
        self.view["rows"][0]["open"] = {"now": ["A and B: x", "A and C: x", "B and C: x"]}
        lines = [{"text": "x", "place": "details"}]
        for good, pairs in ((True, [pair(1, 2)]), (True, [pair(3, 1)]), (False, [pair(2, 3)]), (False, [pair(1, 4, strongest=True)]),
                            (False, [pair(1, 2, view="then")]), (False, [pair(1, 2, measure="size")]), (False, [pair(1, 2, order="a")]),
                            (False, [pair(1, 2, row_b="other")])):
            with self.subTest(pairs=pairs):
                self.assertEqual(any("no mark" in x for x in check_words.faults(self.view, pairs, lines)), not good)

    def test_no_mark_is_missed_without_orders(self):
        """The best number of a line needs a green or a reason only where the table has its orders."""
        self.assertEqual(self.missing(), [("a", "rate", "now")])
        self.view["orders"] = False
        self.assertEqual(self.missing(), [])
        del self.view["orders"]
        self.assertEqual(self.missing(), [])

    def test_two_best_numbers_and_one_alone(self):
        self.view["numbers"]["3"]["values"]["rate"]["v"] = 9
        self.assertEqual(self.missing(), [("a", "rate", "now"), ("c", "rate", "now")])
        self.cells["c"]["best"] = {"now": ["rate"]}
        self.assertEqual(self.missing(), [("a", "rate", "now")])
        for runtime in "bc":
            del self.cells[runtime]["show"]["now"]["rate"]
        self.assertEqual(self.missing(), [])          # beside nothing there is nothing to mark


class Build(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.view = json.loads((PAGE / "samples/14-compare.json").read_text(encoding="utf-8"))
        best = {m["id"]: {"high": max, "low": min}[m["better"]] for m in self.view["measures"]}
        for row in self.view["rows"]:
            row.pop("open", None)
            shown = [(cell, view, m, self.view["numbers"][str(i)]["values"][m]["v"]) for cell in row["cells"].values()
                     for view, choices in cell.get("show", {}).items() for m, i in choices.items()]
            for cell, view, m, value in shown:          # every best number has its mark here: without one it needs a reason
                marks = cell.setdefault("best", {}).setdefault(view, [])
                if m not in marks and value == best[m](v for _, *at, v in shown if at == [view, m]):
                    marks.append(m)
        self.entries = []
        self.view["rows"][0]["cells"]["mlx"]["beside"] = {"newest": self.entries}
        self.output = self.folder / "result"
        self.lists = []

    def layer(self, *lines):
        folder = self.folder / str(len(self.lists))
        folder.mkdir()
        (folder / "words.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        self.lists.extend(["--lists", folder.name])

    def build(self, pairs=None):
        (self.folder / "v.json").write_text(json.dumps(self.view), encoding="utf-8")
        command = [sys.executable, "-B", str(PAGE / "build.py"), "--view", "v.json", "--out", "result"]
        if pairs is not None:
            (self.folder / "p.json").write_text(json.dumps(pairs), encoding="utf-8")
            command += ["--pairs", "p.json"]
        return subprocess.run(command + self.lists, cwd=self.folder, capture_output=True, text=True)

    def test_skip_is_announced(self):
        self.entries.append("unlisted")
        run = self.build()
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        self.assertEqual(len(run.stdout.splitlines()), 1)
        self.assertIn("--pairs", run.stdout)
        self.assertTrue((self.output / "index.html").is_file())

    def test_a_wrong_holds_is_said_by_the_page(self):
        self.layer({"text": "first", "place": "head", "holds": "always"})
        self.entries.append("first")
        self.view["differs"] = [{"text": "said before"}]
        run = self.build([])
        self.assertEqual(run.returncode, 4)
        self.assertIn("first", run.stderr)
        self.assertIn("decode_tps", run.stderr)
        self.assertTrue((self.output / "index.html").is_file())
        before, found = json.loads((self.output / "view.json").read_text(encoding="utf-8"))["differs"]
        self.assertEqual((before, found["text"]), ({"text": "said before"}, run.stderr.strip()))

    def test_reports_all_pair_faults(self):
        self.layer()
        run = self.build([{"row": "r1", "view": "newest", "measure": "decode_tps", "a": 1, "b": 2,
                           "order": "open", "may": False, "why": "unknown one; unknown two"}])
        self.assertEqual(run.returncode, 4)
        view = json.loads((self.output / "view.json").read_text(encoding="utf-8"))
        for text in ("unknown one", "unknown two"):          # not in `open`: told, and carried by the page
            self.assertIn(f"Unlisted reason {text!r}.", run.stdout)
            self.assertIn(text, run.stderr)
            self.assertEqual(sum(text in entry["text"] for entry in view["differs"]), 1)
        self.assertIn("differs", (self.output / "index.html").read_text(encoding="utf-8"))

    def test_a_new_reason_stops_nothing(self):
        self.layer()
        self.view["rows"][0]["open"] = {"newest": [f"{self.label(1)} and {self.label(2)}, {self.view['measures'][0]['label']}: {text}" for text in ("a new one", f"{self.label(2)}: another new one")]}
        run = self.build([{"row": "r1", "view": "newest", "measure": "decode_tps", "a": 1, "b": 2,
                           "order": "open", "may": False, "why": f"a new one; {self.label(2)}: another new one"}])
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        self.assertEqual([line for line in run.stdout.splitlines() if "reason" in line], ["Unlisted reason 'a new one'.", "Unlisted reason 'another new one'."])

    def label(self, number):
        runtime = self.view["numbers"][str(number)]["runtime"]
        return next(r["label"] for r in self.view["runtimes"] if r["id"] == runtime)

    def test_unknown_once_and_build_continues(self):
        self.layer()
        word = {"text": "surprise", "holds": ["decode_tps"]}
        self.entries.extend([word, dict(word, text="next word")])
        self.view["rows"][1]["cells"]["mlx"]["beside"] = {"newest": [word]}
        run = self.build([])
        self.assertEqual((run.returncode, run.stderr), (0, ""))
        first, second = run.stdout.splitlines()
        self.assertIn("surprise", first)
        self.assertIn("next word", second)
        self.assertEqual(run.stdout.count("surprise"), 1)
        self.assertEqual((self.output / "view.json").read_bytes(), (self.folder / "v.json").read_bytes())
        self.assertTrue((self.output / "index.html").is_file())

    def test_layers_replace_in_order(self):
        self.layer({"text": "first", "place": "head", "holds": "always"}, {"text": "second", "place": "head"})
        self.layer({"text": "first", "place": "head"})
        self.entries.extend(["first", "second"])
        run = self.build([])
        self.assertEqual((run.returncode, run.stdout, run.stderr), (0, "", ""))

    def test_duplicate_list_key_refuses_build(self):
        line = {"text": "same", "place": "head"}
        self.layer(line, line)
        run = self.build([])
        self.assertEqual(run.returncode, 2)
        self.assertIn("words.jsonl", run.stderr)
        self.assertFalse(self.output.exists())


class Lists(unittest.TestCase):
    def test_the_list_knows_what_words_say_in_other_words(self):
        """A run only tells a reason that the list lost, so the loss has to be seen here: these three stand beside a number in other words."""
        lines = [json.loads(line) for line in (PAGE.parent / "lists/words.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        known = {text: [line["text"] for line in lines if line.get("holds") != "always" and text in line.get("holds", ())]
                 for text in ("too few runs", "an estimate that does not decide it", "{runtime} has a faster number that is not shown")}
        self.assertEqual({text: len(there) > 0 for text, there in known.items()}, dict.fromkeys(known, True))
        self.assertGreaterEqual(set(known["too few runs"]), {"* of * passes", "* of * runs", "a single launch"})
        self.assertGreaterEqual(set(known["an estimate that does not decide it"]), {"estimate", "estimate, or less", "estimate, or more"})

    def hidden(self, lines):
        """Find rules whose sample text matches an earlier rule first."""
        labels = [("a", "Fin.2"), ("b", "Fin")]
        view = {"runtimes": [{"id": i, "label": x} for i, x in labels], "rows": [], "measures": [],
                "views": [{"id": v} for v in dict.fromkeys(v for line in lines for v in line.get("views", ["any"]))]}
        rules, found = check_words._Rules(view, lines), []
        for line in lines:
            for sign in ("7", "seven of it"):
                text = line["text"].replace("{runtime}", "Fin.2").replace("*", sign)
                found += [(line["text"], v, text) for v in line.get("views", rules.views) if rules.first(v, text) is not line]
        return found

    def test_a_better_end_has_its_line_beside_another_number(self):
        """Check each improvement term used between runtimes. A wildcard would also match the worse direction."""
        read = lambda name: [json.loads(x) for x in (PAGE.parent / "lists" / name).read_text(encoding="utf-8").splitlines() if x.strip()]
        texts = {line["text"] for line in read("words.jsonl")}
        for better in {m.get("improved", "better") for m in read("measures.jsonl") if m.get("between", True)}:
            self.assertLessEqual({"{runtime}: could be " + end for end in (f"{better}, at * (earlier passes were faster)", f"a little {better} than shown (by the wall clock)", f"{better} (by the wall clock)")}, texts)
        # By the wall clock the order itself rests on both values, so there, and only there, the other directions have lines too.
        self.assertEqual({t for t in texts if t.startswith(("{runtime}: could be slower", "{runtime}: could be a little slower", "{runtime}: as shown"))},
                         {"{runtime}: " + t + " (by the wall clock)" for t in ("could be slower, at *", "could be a little slower than shown", "as shown")})

    def test_ranking_warnings_match_head_rules(self):
        """Warnings that can prevent ranking must match a rule in words.jsonl with place set to head.
        Require a rule for every tested message. Require `head` for cautions with `percent` or fact `set` except fact `own`, all `unknown` messages, context warnings and asides that block comparison or set `order`."""
        sys.path.insert(0, str(PAGE.parents[1]))
        self.addCleanup(sys.path.remove, str(PAGE.parents[1]))
        for_page = importlib.import_module("next.for_page")
        read = lambda name: [json.loads(x) for x in (PAGE.parent / "lists" / f"{name}.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        names = ("LiteRT-LM", "llama.cpp")
        said = {}
        for line in read("cautions"):
            if line["fact"] != "own":          # "*": the sentence that a number brings along itself; `bounds` and the ends have their own test
                said[line["says"]] = said.get(line["says"], False) or "percent" in line or line["fact"] == "set"
            if "unknown" in line:
                said[line["unknown"]] = True
        for line in read("asides"):
            text = line["id"].replace("*", "7 of 9")
            said[text] = said.get(text, False) or line["compare"] is False or "order" in line
        fields = importlib.import_module("next.fields")          # what the choice says of a number whose cost of context nobody can tell
        said.update(dict.fromkeys((fields.UNRECORDED, fields.UNMEASURED, fields.COST_UNKNOWN), True))
        self.assertGreater(sum(said.values()), 15)

        def wrong(lines):
            fits = [(for_page._pattern(line["text"], names), line) for line in lines]
            for text, acts in said.items():
                for whole in (text, names[0] + ": " + text):
                    line = next((line for pattern, line in fits if pattern.fullmatch(whole)), None)
                    if line is None or acts and line["place"] != "head":
                        yield whole
        lines = read("words")
        self.assertEqual(list(wrong(lines)), [])
        text = "drew its tokens at random, which takes time"
        moved = [dict(line, place="details") if line["text"] == text else line for line in lines]
        self.assertEqual(list(wrong(moved)), [text])
        self.assertEqual(list(wrong([line for line in lines if line["text"] != text])), [text])

    def test_every_line_of_the_list_can_be_met(self):
        lines = [json.loads(x) for x in (PAGE.parent / "lists" / "words.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
        self.assertEqual(self.hidden(lines), [])
        # A broad line that moves up hides the narrow ones behind it, and so does a second line with the same text.
        broad, narrow = {"text": "could be * (*)", "place": "head"}, next(line for line in lines if line["text"] == "could be *, at * (earlier passes were faster)")
        self.assertIn(narrow["text"], [x[0] for x in self.hidden([broad] + lines)])
        self.assertEqual({x[0] for x in self.hidden(lines + [dict(narrow)])}, {narrow["text"]})


if __name__ == "__main__":
    unittest.main()

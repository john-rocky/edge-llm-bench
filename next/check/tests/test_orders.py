"""A table without orders still explains its numbers and empty cells."""
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from next.check.tests.test_v5 import Witness, RATE, TOTAL, cell, launch, number, sample
from next.check.tests.test_sets import FEWER, run
from next.check.tests.test_v10 import aside


class Orders(Witness):
    def setUp(self):
        super().setUp()
        self.data["options"] = [dict(id="orders", value=False)]
        self.data["widths"][0]["machine"] = "*"
        self.data["asides"] = [aside("heat", "Hot")]
        self.xs = [launch(1, context=2048), launch(2, rt=2, speed=70),
                   launch(3, rt=3, day=2, unit="other", system="new"),
                   launch(4, col=2, rt=2), launch(5, col=2, rt=1, ms=None),
                   launch(6, mark=2, speed=200, ms=80)]

    def test_same_catalog_choices_and_reasons(self):
        options = self.data.pop("options")
        ordered, pairs, inputs = self.good(*self.xs)
        self.assertTrue(pairs)
        self.assertTrue(cell(ordered, 2)["best"])
        self.assertIn("gap", ordered["rows"][0])
        self.assertIn("width of this machine not measured", cell(ordered)["beside"]["newest"])
        self.data["options"] = options
        self.opt["orders"] = True
        self.assertEqual(self.good(*self.xs), (ordered, pairs, inputs))
        self.opt.clear()
        view, pairs, given = self.good(*self.xs)
        self.assertEqual(given, inputs)
        self.assertEqual(pairs, [])
        self.assertEqual(view["widths"], [])
        self.assertEqual([c["id"] for c in ordered["compares"]], ["all", "ru2~ru1", "ru2~ru3"])
        self.assertEqual(view["compares"], [dict(id="all", label="All runtimes"),
            dict(id="ru2~ru1", label="Runtime 2 and Runtime 1", runtimes=["ru2", "ru1"]),
            dict(id="ru2~ru3", label="Runtime 2 and Runtime 3", runtimes=["ru2", "ru3"]),
            dict(id="ru1~ru3", label="Runtime 1 and Runtime 3", runtimes=["ru1", "ru3"])])
        self.assertEqual(len(view["rows"]), 2)
        for row, original in zip(view["rows"], ordered["rows"]):
            self.assertEqual(set(row), {"machine", "processor", "model", "task", "condition",
                                        "id", "cells", "day", "coverage"})
            for field in ("day", "coverage"):
                self.assertEqual(row[field], original[field])
            for rt, c in row["cells"].items():
                self.assertEqual(set(c), {"show", "all", "history", "why", "beside"})
                for field in ("show", "all", "history", "why"):
                    self.assertEqual(c[field], original["cells"][rt][field])
        self.words(["another day", "another unit", "another system build", "context 2,048"])
        self.words(["another day", "another unit", "another system build", "context 1,024"], rt=2)
        self.spoil(lambda d: cell(d[0], 1, 1)["why"].clear(), "shows why")

    def test_any_two_runtimes_with_numbers(self):
        """The first runtime of the list has no part in it where it has no number, nor has one whose numbers all stand apart."""
        self.good(launch(1), launch(2, rt=3))
        self.assertEqual([c["id"] for c in self.view["compares"]], ["all", "ru1~ru3"])
        self.spoil(lambda d: d[0]["compares"][1].update(runtimes=["ru3", "ru1"]), "shows compares")
        self.spoil(lambda d: d[0]["compares"].append(dict(id="ru2~ru1", label="Runtime 2 and Runtime 1", runtimes=["ru2", "ru1"])), "shows compares")
        self.good(launch(1), launch(2, rt=2), launch(3, rt=3, apart="Set aside"))
        self.assertEqual([c["id"] for c in self.view["compares"]], ["all", "ru2~ru1"])
        self.good(launch(1))
        self.assertEqual([c["id"] for c in self.view["compares"]], ["all"])

    def test_no_replay_of_comparisons(self):
        self.opt["fastest_by"] = "reply"
        targets = ["evidence.Evidence.attach_bounds", "rules.Replay.opponents", "rules.Replay.contests",
                   "rules.compare", "rules.MarkReview", "page.mark_words", "page.distances", "page.width",
                   "page.stronger_text", "page.row_reasons", "table.refused", "table.beside_in",
                   "table.Audit.check_pairs", "table.current.checkout", "stand_in.pair_entries"]
        with ExitStack() as stack:
            for target in targets:
                stack.enter_context(patch("check." + target, side_effect=AssertionError(target)))
            self.good(*self.xs)

    def test_reject_even_empty_comparison_fields(self):
        self.good(*self.xs)
        for field in ("best", "best_in", "beside_in"):
            with self.subTest(field=field):
                self.spoil(lambda d: cell(d[0]).update({field: {}}), "shows " + field)
                self.spoil(lambda d: cell(d[0]).update({field: None}), "shows " + field)
        for field in ("gap", "open", "undecided", "unordered", "refused", "rank"):
            with self.subTest(field=field):
                self.spoil(lambda d: d[0]["rows"][1].update({field: {}}), "shows " + field)
        self.spoil(lambda d: d[0]["widths"].append(self.data["widths"][0]), "shows widths")
        self.spoil(lambda d: d[0].pop("widths"), "shows widths")
        self.spoil(lambda d: d[0]["compares"].pop(), "shows compares")
        self.spoil(lambda d: d[1].append(dict(view="newest", measure=RATE, a=1, b=2)), "shows pairs")

    def test_newer_set_on_another_unit_of_the_same_engine(self):
        self.good(launch(1), launch(2, rt=2),
                  launch(3, unit="second", speed=80, start="2026-03-01T19:00:00Z"))
        self.require_words([dict(measure=RATE, text="newer that day on another unit: 80.0")], "day")

    def test_reject_each_comparison_word(self):
        self.good(*self.xs)
        forbidden = ["another day", "another unit", "another system build", "width of this machine not measured",
                     "whether a longer context helps has not been measured", "another file faster: 200",
                     "another setting faster: 130", "older version faster: 180", "another program faster: 120",
                     "a faster one is not shown: Runtime 3 v1, 600 on 2026-03-02 (Not measured that day)",
                     "not compared with a better one: Runtime 2 300", "answers right: 2 of 5; Runtime 2: 5 of 5",
                     "Runtime 2: another public form is faster", "Runtime 2 could be at 180",
                     "numbers up to 10 % apart count as about the same here", "Runtime 2: Hot"]
        for word in forbidden:
            with self.subTest(word=word):
                self.spoil(lambda d: cell(d[0])["beside"]["newest"].append(word), "shows beside")

    def require_words(self, expected, mode="newest"):
        self.assertEqual(cell(self.view)["beside"][mode], expected)
        for index, word in enumerate(expected):
            with self.subTest(word=word):
                self.spoil(lambda d: cell(d[0])["beside"][mode].pop(index), "shows beside")

    def test_clocks_short_measures_file_answers_helper_and_asides(self):
        self.data["machines"][0]["complete"] = {"*": {"passes": 2}}
        a = launch(1, mark=6, asides=["heat"], draft=dict(name="Small"), context=None,
                   passes=[sample(how="estimate"), sample(0)])
        a["file"]["public"] = False
        for p in a["passes"]:
            p["values"][TOTAL].update(how="outside", made=True)
        self.good(a)
        self.require_words(["file not public", "answers not checked",
                            dict(measure=RATE, text="estimate"), dict(measure=TOTAL, text="another clock"),
                            dict(measure=TOTAL, text="added up from the engine's own times"),
                            dict(measure=RATE, text="1 of 2 passes"), "Hot", "draft model Small",
                            "context not recorded"])
        self.good(launch(1, rel=None, mark=9))
        self.require_words(["not a release", "1 of 2 passes", "answers failed the check"])

    def test_release_explanations_and_newer_set(self):
        self.data["machines"][0].update(planned=2, complete={"*": {"passes": 3}})
        self.good(run(1), run(2), run(3, day=2))
        self.require_words([FEWER])
        self.good(run(1), run(2, rel=2, mark=9))
        self.require_words(["older release", "a newer release is not shown: its file failed the check of its answers"])
        self.good(run(1), launch(2, rel=2))
        self.require_words(["older release", "a newer release has no complete set yet"])

    def test_reasons_for_holding_back_a_newer_or_faster_number(self):
        self.opt["fastest_by"] = "reply"
        self.good(launch(1), launch(2, speed=150, ms=100, day=2, asides=["heat"]))
        self.require_words(["a newer one is not shown: Hot"])
        self.assertNotIn("fastest", cell(self.view)["beside"])
        self.spoil(lambda d: cell(d[0])["beside"].update(fastest=["a faster one is not shown: Hot"]), "shows beside")
        self.opt["orders"] = True
        self.good(launch(1), launch(2, speed=150, ms=100, day=2, asides=["heat"]))
        self.assertIn("a faster one is not shown: Hot", cell(self.view)["beside"]["fastest"])

    def test_a_set_with_one_warning_more_stands_behind(self):
        self.data["asides"] += [dict(aside("trial", "Trial"), views=["newest"]), dict(aside("odd", "Odd"), views=["*"])]
        for one, two, newest, fastest in ((["heat"], ["heat", "trial"], 1, 2), (["heat"], ["odd"], 2, 2), (["heat", "odd"], ["odd", "trial"], 2, 2), (["heat"], ["heat", "odd"], 1, 1)):
            with self.subTest(one=one, two=two):
                self.good(launch(1, asides=one, settings=dict(threads=2)), launch(2, asides=two, settings=dict(threads=4), speed=150, ms=40))
                shown = cell(self.view)["show"]
                self.assertEqual((shown["newest"][RATE], shown["fastest"][RATE]), (number(self.view, newest), number(self.view, fastest)))

    def test_a_number_in_a_word_is_no_reason_of_its_own(self):
        self.data["asides"].append(dict(aside("used * cores", "Cores"), views=[]))
        self.good(launch(1, asides=["used 1.4 cores"]), launch(2, day=2, asides=["heat", "used 1.2 cores"]))
        self.require_words(["a newer one is not shown: Hot", "used 1.4 cores"])
        self.good(launch(1), launch(2, day=2, asides=["heat", "used 1.2 cores"]))
        self.require_words(["a newer one is not shown: Hot, used 1.2 cores"])

    def test_same_printed_speed(self):
        self.opt["fastest_by"] = "reply"
        self.data["asides"] = [dict(aside("heat", "Hot"), views=[]), dict(aside("used * cores", "Cores"), views=[]),
                               dict(aside("slow start", "Slow start"), views=[], measures=[TOTAL])]
        self.data["words"] = [dict(text="used * cores", place="details")]
        self.data["measures"][0]["digits"] = 1
        self.assertEqual(self.data["measures"][0]["id"], RATE)
        for speed, old, new, chosen in ((100.04, [], ["heat"], 1), (100.06, [], ["heat"], 2), (100.04, ["heat"], ["heat"], 2),
                                        (100.04, [], ["used 1.4 cores"], 2), (100.04, [], ["slow start"], 2), (100.04, ["used 1.4 cores"], ["heat"], 1)):
            with self.subTest(speed=speed, old=old, new=new):
                view = self.good(launch(1, speed=100.01, ms=900, asides=old), launch(2, rel=2, day=2, speed=speed, ms=900, asides=new))[0]
                speeds = {1: 100.01, 2: speed}
                shown = cell(view)["show"]
                self.assertEqual(view["numbers"][str(shown["fastest"][RATE])]["values"][RATE]["v"], speeds[chosen])
                self.assertEqual(view["numbers"][str(shown["newest"][RATE])]["values"][RATE]["v"], speed)
                other = next(i for i in cell(view)["all"] if i != shown["fastest"][RATE])
                self.spoil(lambda d: cell(d[0])["show"]["fastest"].update({RATE: other}), "shows selection")

    def test_measure_specific_aside_and_context(self):
        self.opt["fastest_by"] = "measure"
        self.data["asides"][0].update(measures=[RATE])
        self.good(launch(1, rel=2), launch(2, speed=150, ms=120, context=2048, asides=["heat"]))
        self.require_words([dict(measure=RATE, text="older release"), dict(measure=RATE, text="Hot"),
                            dict(measure=RATE, text="context 2,048"), dict(measure=TOTAL, text="context 1,024")],
                           "fastest")

    def test_command_lines_and_option_precedence(self):
        check = Path(__file__).resolve().parents[1]
        with TemporaryDirectory(dir=check) as folder:
            root = Path(folder)
            lists = root / "lists"
            lists.mkdir()
            for name, lines in self.data.items():
                (lists / (name + ".jsonl")).write_text("".join(json.dumps(x) + "\n" for x in lines))
            xs = [launch(1, rel=2, ms=10), launch(2, speed=150), launch(3, rt=2)]
            launches = root / "launches.jsonl"
            launches.write_text("".join(json.dumps(x) + "\n" for x in xs))
            args = ["--launches", launches, "--lists", lists, "--fastest-by", "reply"]
            outputs = [root / (name + ".json") for name in ("view", "pairs", "inputs")]
            paths = [arg for path in outputs for arg in ("--" + path.stem, path)]
            for flag in ([], ["--orders"], ["--no-orders"]):
                with self.subTest(flag=flag):
                    subprocess.run([sys.executable, "-B", check / "stand_in.py", *args, *flag, "--out", root],
                                   check=True)
                    view, pairs, _ = [json.loads(path.read_text()) for path in outputs]
                    self.assertEqual(bool(pairs), flag == ["--orders"])
                    self.assertEqual(cell(view)["show"]["fastest"][TOTAL], cell(view)["all"][1])
                    subprocess.run([sys.executable, "-B", check / "table.py", *args, *flag, *paths], check=True)


if __name__ == "__main__":
    unittest.main()

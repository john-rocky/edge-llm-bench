"""Test how selection rules interact with each other and with the bundled list overrides."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.tests import test_changes as changes
from next.tests.test_choose import NEXT, run, sample, estimate, read_lists, FIRST, REPLY, TOTAL, D1, D2, D3


class Interactions(unittest.TestCase):
    setUp = changes.Changes.setUp
    build = changes.Changes.build
    pick = changes.Changes.pick
    pair = changes.Changes.pair

    def test_scoped_aside_and_unchecked_newest(self):
        # The fast view must start with the actual newest winner even when its own demotions differ.
        self.lists["asides"] = {"x": dict(id="x", label="Extra", views=["newest"], compare=True)}
        self.build(run("a", mark="one", total=1, asides=["x"]), run("b", mark="two", total=20),
                   run("c", "ash"))
        self.assertEqual(self.pick()["source"], "b.json")
        self.assertEqual(self.pick("fastest")["source"], "b.json")
        self.assertEqual(self.pick("day")["source"], "a.json")
        self.assertEqual(self.cells["reed"]["beside"]["day"], ["answers not checked", "Extra"])

    def test_a_word_of_one_measure_names_it_where_the_cell_shows_no_other(self):
        self.lists["asides"] = {"x": dict(id="x", label="Slower and slower", views=[], compare=True, measures=[REPLY]), "y": dict(id="y", label="Hot", views=[], compare=True)}
        self.build(run("a", passes=[sample(10)], asides=["x", "y"]), run("b", "ash", passes=[sample(20)]))
        self.assertEqual(list(self.pick("newest", REPLY)["values"]), [REPLY])
        self.assertEqual([w for w in self.cells["reed"]["beside"]["newest"] if w != "answers not checked"], [dict(text="Slower and slower", measure=REPLY), "Hot"])

    def test_a_runtime_with_a_number_kept_beside_counts_among_those_of_the_row(self):
        """`coverage` = the runtimes shown and those with a number in the row, also one that no view shows."""
        self.build(run("a", apart="kept beside"))
        self.assertEqual((self.view["rows"][0]["coverage"], self.cells["reed"].get("show")), ({"day": [0, 1]}, None))
        self.assertEqual(self.cells["reed"]["why"], {"*": "kept beside"})       # it was measured: the reason of the number, not that nobody measured it
        self.build(run("a"), run("b", "ash", apart="kept beside"))
        self.assertEqual(self.view["rows"][0]["coverage"], {"day": [0, 2]})

    def test_checked_and_unchecked_one_pool_per_measure(self):
        self.build(run("a", total=80, speed=12), run("b", release=2, mark="other", total=30, speed=10),
                   run("c", mark="stem", passes=[sample(50, 50, ttft_ms=10)], asides=["unlisted"]), fastest_by="measure")
        self.assertEqual(self.pick("fastest", REPLY)["source"], "a.json")
        self.assertEqual(self.pick("fastest", TOTAL)["source"], "b.json")
        self.assertEqual(self.cells["reed"]["beside"]["fastest"],
                         [dict(text="answers not checked", measure=TOTAL), dict(text="older release", measure=REPLY),
                          dict(text="a faster one is not shown: unlisted", measure=REPLY)])

    def test_unknown_aside_can_compare(self):
        self.build(run("a", asides=["z"]), run("b", "ash"))
        self.assertEqual(self.cells["reed"]["beside"]["newest"], ["z"])
        self.assertTrue(self.pair()["may"])

    def test_blocker_order_and_no_duplicate_word(self):
        self.lists["asides"] = {w: dict(id=w, label=w, views=[], compare=False) for w in ("Z", "A")}
        self.lists["views"]["newest"]["apart"] = ["unit"]
        self.lists["machines"]["tulip"]["complete"]["*"]["passes"] = 2
        self.build(run("a", mark="bark", asides=["A", "Z"]), run("b", "ash", unit="red", asides=["Z"]))
        self.assertEqual(self.pair()["why"], "too few runs; answers failed the check; Z; A; another unit")
        self.assertEqual(self.cells["reed"]["beside"]["newest"][:4],
                         ["1 of 2 passes", "answers failed the check", "Z", "A"])

    def test_complete_representative_before_aside(self):
        self.lists["machines"]["tulip"]["complete"]["*"]["launches"] = 2
        self.build(run("a", asides=["x"]), run("b"), run("c", day=D2))
        self.assertEqual(self.pick()["day"], D1)
        self.assertEqual(self.pick()["asides"], ["x"])

    def test_open_extreme_order_and_veto(self):
        self.build(run("a", speed=estimate(18, 12, None)), run("b", "ash", speed=estimate(8, None, 10)))
        self.assertEqual(self.pair()["order"], "a")
        self.build(run("a", speed=100), run("b", "ash", speed=100),
                   run("c", "birch", speed=estimate(10, None, None)))
        self.assertEqual({r for r, c in self.cells.items() if REPLY in c.get("best", {}).get("newest", [])}, {"reed", "ash"})

    def test_day_group_before_variant(self):
        self.build(run("a"), run("b", "ash"), run("c", hour=4, unit="red", total=1),
                   run("d", "birch", day=D2), run("e", day=D3))
        self.assertEqual(self.pick("day")["source"], "a.json")
        self.assertEqual(self.pick()["source"], "e.json")
        self.assertEqual(self.rows[0]["coverage"]["day"], [2, 3])

    def test_build_date_from_list(self):
        self.build(run("a", "ash", order=None, release="sprout", day=D1),
                   run("b", "ash", order=None, release="bud", day=D2))
        self.assertEqual(self.pick(runtime="ash")["source"], "b.json")
        self.assertEqual(self.numbers[str(self.where["a"][0])]["release_day"], D2)

    def test_width_overlay_and_starter_columns(self):
        base = Path(read_lists.__file__).parent / "lists"
        with tempfile.TemporaryDirectory(dir=NEXT.parents[1]) as tmp:
            path = Path(tmp) / "widths.jsonl"
            lines = [dict(machine="*", processor="*", task=t, measure=FIRST, percent=p, least=10)
                     for t, p in (("*", 6), ("short", 30))]
            path.write_text("".join(json.dumps(x) + "\n" for x in lines))
            tables = read_lists.read(base, tmp)
        self.assertEqual(tables["widths"]["*", "*", FIRST, "*"]["percent"], 6)
        self.assertEqual(tables["widths"]["*", "*", FIRST, "short"]["percent"], 30)
        for turn, ident in (("first", "4bit+first"), ("after start-up", "4bit+after-start-up"), ("later", "4bit")):
            column = read_lists.column_of(tables, dict(bits="4", draft=False, context="usual", reply=turn))
            self.assertTrue(column.listed)
            self.assertEqual(column.id, ident)


if __name__ == "__main__":
    unittest.main()

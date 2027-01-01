"""One reply speed decides all the measures in the fastest view."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from next.check.tests.test_table import cell, launch, number, reading, sample, shown
from check.tests.test_v5 import Witness, RATE, TOTAL, FIRST, obj
from check.tests.test_v10 import aside


def duration(ms):
    return dict(counts=True, values={TOTAL: reading(ms)})


class Reply(Witness):
    def setUp(self):
        super().setUp()
        self.data["asides"] = [dict(aside("bad", "Bad clock"), measures=[RATE], wrong=True),
                               aside("hot", "Hot"), aside("slow", "Slow start")]
        self.data["options"] = [dict(id="fastest_by", value="reply")]

    def compare_modes(self, xs, time, reply, measure=RATE):
        self.opt["fastest_by"] = "time"
        before = self.good(*xs)[0]
        self.assertEqual(shown(before, "fastest", measure), number(before, time))
        self.opt.clear()
        self.good(*xs)
        for rt, old in before["rows"][0]["cells"].items():
            new = self.view["rows"][0]["cells"][rt]
            self.assertEqual(old["history"], new["history"])
            for view in ("newest", "day"):
                for field in ("show", "beside", "why", "best"):
                    self.assertEqual(old[field].get(view), new[field].get(view), (rt, view, field))
        self.chose(reply, time, "fastest", measure)
        picks = cell(self.view)["show"]["fastest"]
        self.assertEqual(picks, dict.fromkeys(obj(self.docs, reply)["values"], number(self.view, reply)))

    def test_exact_speed_beats_the_newest_time_ceiling(self):
        xs = [launch(1, speed=101.000002, ms=200), launch(2, day=2, rel=2, speed=101.000001, ms=10),
              launch(3, rt=2, day=2)]
        self.compare_modes(xs, 2, 1)
        self.assertEqual(obj(self.docs, 1)["values"][RATE]["v"], obj(self.docs, 2)["values"][RATE]["v"])

    def test_unchecked_newest_can_win_but_an_unchecked_older_one_cannot(self):
        xs = [launch(1, rel=3, mark=4, speed=200, ms=100), launch(2, rel=2, ms=20),
              launch(3, mark=5, speed=300, ms=5), launch(4, rel=4, mark=9, speed=400, ms=1)]
        self.compare_modes(xs, 2, 1)
        self.assertIn("a faster one is not shown: answers failed the check", cell(self.view)["beside"]["fastest"])

    def test_wrong_speed_is_a_last_resort(self):
        bad = launch(1, rel=2, speed=200, ms=10, asides=["bad"])
        self.compare_modes([bad, launch(2)], 1, 2)
        self.assertIn("a faster one is not shown: Bad clock", cell(self.view)["beside"]["fastest"])
        self.compare_modes([bad, launch(2, ms=1, passes=[duration(1)])], 2, 1, TOTAL)

    def test_only_the_count_of_the_reply_matters(self):
        self.data["machines"][0]["complete"] = {"*": {"passes": 3}}
        short = launch(1, rel=2, passes=[sample(200, 1)] * 2 + [duration(1)])
        complete = launch(2, passes=[sample(), sample(), sample(ms=None)])
        self.compare_modes([short, complete], 1, 2)
        self.assertIn("a faster one is not shown: decode_tps: 2 of 3 passes", cell(self.view)["beside"]["fastest"])
        self.compare_modes([short, launch(3, passes=[duration(0.5)] * 3)], 3, 1, TOTAL)

    def test_tied_speeds_take_the_latest_set_even_on_an_older_release(self):
        self.compare_modes([launch(1, rel=3, ms=10), launch(2, day=2, rel=1)], 1, 2)

    def test_each_program_names_its_fastest_writer(self):
        self.data["runtimes"][1]["counted_apart"] = ["p", "q"]
        self.data["measures"].append(dict(id=FIRST, label="First", better="low", digits=1))
        a, slow, b = launch(1, speed=200, ms=200), launch(3, program="q", mark=5, speed=90, ms=1), launch(2, program="q", speed=100, ms=5)
        b["passes"][0]["values"][FIRST] = reading(2)
        slow["passes"][0]["values"][FIRST] = reading(1)
        self.good(a, slow, b)
        self.assertEqual(cell(self.view)["show"]["fastest"], {m: number(self.view, i) for m, i in ((RATE, 1), (TOTAL, 1), (FIRST, 2))})
        self.spoil(lambda d: cell(d[0])["show"]["fastest"].update({FIRST: number(d[0], 3)}), "selection")

    def test_a_first_token_without_a_reply_speed_beside_a_failed_file(self):
        """Where orders are given, a faster file that failed its check is looked at from every number that the view shows."""
        self.opt["orders"] = True
        self.data["runtimes"][1]["counted_apart"] = ["p", "q"]
        self.data["measures"].append(dict(id=FIRST, label="First", better="low", digits=1))
        quick = duration(100)
        quick["values"][FIRST] = reading(5)
        self.good(launch(1), launch(2, program="q", passes=[quick]), launch(3, speed=200, mark=9))
        self.chose(1, 3, "fastest")
        self.chose(2, 1, "fastest", FIRST)

    def test_no_reply_uses_time_for_picks_and_warnings(self):
        xs = [launch(1, rel=2, passes=[duration(50)]), launch(2, passes=[duration(20)]),
              launch(3, rel=0, passes=[duration(10)], asides=["hot"])]
        self.opt["fastest_by"] = "time"
        before = self.good(*xs)
        self.opt.clear()
        self.assertEqual(self.good(*xs), before)
        self.chose(2, 1, "fastest", TOTAL)
        self.assertIn("a faster one is not shown: Hot", cell(self.view)["beside"]["fastest"])

    def test_speed_warning_ignores_shorter_times_and_absent_speeds(self):
        xs = [launch(1, rel=4), launch(2, rel=2, speed=200, ms=100, asides=["hot"]),
              launch(3, rel=3, speed=150, ms=2, asides=["slow"]),
              launch(4, rel=1, passes=[duration(1)], mark=9)]
        self.good(*xs)
        self.words(["a faster one is not shown: Hot"], "fastest")
        self.good(xs[0], xs[3], launch(5, rel=2, speed=100, ms=2, asides=["slow"]))
        self.words([], "fastest")

    def test_representatives_and_best_class_only(self):
        self.compare_modes([launch(1, rel=2, speed=100, ms=1), launch(2, day=2, speed=150),
                            launch(3, speed=400), launch(4, rel=None, speed=500)], 1, 2)
        self.good(launch(1, mark=9))
        self.assertEqual(cell(self.view)["show"]["fastest"], {})

    def test_custom_fastest_view(self):
        self.data["views"] = [dict(id="swift", label="Swift", pick="fastest")]
        self.good(launch(1, speed=200, ms=100), launch(2, rel=2))
        self.chose(1, 2, "swift")


if __name__ == "__main__":
    unittest.main()

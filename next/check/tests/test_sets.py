"""Selection by counted launches, with independent checks of completeness."""
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check.evidence import Evidence
from next.check.sets import alternate
from next.check.tests.test_table import launch, sample, cell, number
from next.check.tests.test_v5 import Witness, RATE, obj, pair

NEWER = "a newer set of runs, of 2026-03-02, does not give this number: "
FEWER = NEWER + "it has fewer launches or passes"
TURNS = NEWER + "it was run in another way or not in turns with another runtime"


def run(i, day=1, count=3, **options):
    return launch(i, day=day, passes=[sample() for _ in range(count)], **options)


def timeline(order):
    return [run(i, rt=1 if side == "A" else 2, start=f"2026-03-01T00:{i:02}:00Z")
            for i, side in enumerate(order, 1)]


class Sets(Witness):
    def setUp(self):
        super().setUp()
        self.machine = self.data["machines"][0]
        self.machine.update(launches=3,planned=2,complete={"*":{"passes":3}})
        self.old = [run(1),run(2)]
        self.new = run(3,day=2)

    def test_planned_and_equal_grades(self):
        self.good(*self.old,self.new)
        for mode in ("newest","fastest"):
            self.chose(1,3,mode)
            self.words([FEWER],mode)
        self.assertEqual(cell(self.view)["history"],[number(self.view,1)])
        self.good(*self.old,self.new,run(4,day=2))
        self.chose(3,1)
        self.words([])
        del self.machine["planned"]
        self.good(*self.old,self.new)
        self.chose(3,1)

    def test_only_launches_as_long_as_the_longest(self):
        self.machine["planned"] = 3
        short = run(6,day=2,count=2)
        short["passes"].append(sample(counts=False))
        self.good(*self.old,run(5),self.new,run(4,day=2),short)
        self.chose(1,3)
        self.words([FEWER])
        short["passes"][-1]["counts"] = True
        self.good(*self.old,run(5),self.new,run(4,day=2),short)
        self.chose(3,1)

    def test_program_mark_and_context(self):
        for x in self.old:
            x.update(ran_as="runner | libraries",way={"stamp":"old"})
        self.new["way"] = {"stamp":"new"}
        self.good(*self.old,self.new)
        self.chose(3,1)
        self.new["ran_as"] = "runner"
        self.good(*self.old,self.new)
        self.chose(3,1)
        self.new["ran_as"] = "runner | libraries"
        self.good(*self.old,self.new)
        self.chose(1,3)
        self.old[0]["ran_as"] = "runner"
        self.good(*self.old,self.new)
        self.chose(3,1)
        for x in [*self.old,self.new]:
            del x["ran_as"]
        self.good(*self.old,self.new)
        self.chose(1,3)
        self.new["context"] = 2048
        self.good(*self.old,self.new)
        self.chose(3,1)

    def test_halves_have_independent_grades(self):
        self.old[0]["made_again"] = "first"
        self.old[1]["made_again"] = "again"
        self.good(*self.old,self.new)
        self.chose(3,1)
        self.good(*self.old,self.new,run(4,made_again="again"))
        self.chose(1,3)

    def test_both_halves_short_can_still_take_marks(self):
        newer = [run(3,day=2,count=2,made_again="first"),
                 run(4,day=2,count=2,made_again="again")]
        self.good(*self.old,*newer)
        self.chose(1,3)
        self.words([FEWER])
        for x in newer:
            x["ran_as"] = "other"
        self.good(*self.old,*newer)
        self.chose(1,3)
        rival = launch(5,rt=2,day=2,passes=[sample(80)]*3)
        self.good(*newer,rival)
        self.assertTrue(obj(self.docs,3)["complete"])
        for mode in ("newest","fastest","day"):
            self.assertEqual(pair(self.docs,v=mode)["order"],"b")
            self.assertIn(RATE,cell(self.view)["best"][mode])

    def rounds(self):
        self.old[0]["start"] = "2026-03-01T00:00:00Z"
        self.old[1]["start"] = "2026-03-01T00:03:00Z"
        self.new["start"] = "2026-03-02T12:03:00Z"
        return [*self.old,self.new,run(4,day=2,start="2026-03-02T12:04:00Z"),
                run(5,rt=2,start="2026-03-01T00:01:00Z"),
                run(6,rt=2,start="2026-03-01T00:02:00Z")]

    def test_36_hours_from_last_to_first(self):
        xs = self.rounds()
        self.good(*xs)
        self.chose(1,3)
        self.words([TURNS])
        self.new["start"] = "2026-03-02T12:03:01Z"
        self.good(*xs)
        self.chose(3,1)
        self.assertNotIn(TURNS,cell(self.view)["beside"].get("newest",[]))

    def test_same_set_and_last_launches_only(self):
        xs = self.rounds()
        extra = run(7,rt=2,start="2026-02-28T23:59:00Z")
        self.good(*xs,extra)
        self.chose(1,3)
        xs[-1]["made_again"] = "again"
        self.good(*xs)
        self.chose(3,1)
        del xs[-1]["made_again"]
        for x in xs[-2:]:
            x["set"] = "elsewhere"
        self.good(*xs)
        self.chose(3,1)
        self.good(*xs[:-2])
        self.chose(3,1)

    def test_turns_need_both_directions(self):
        xs = self.rounds()
        xs[-1]["start"] = "2026-03-01T00:04:00Z"
        self.good(*xs)
        self.chose(3,1)

    def test_rounds_in_time_order(self):
        for order, expected in [
                ("ABABAB", False), ("ABBAABAB", True), ("AABB", False),
                ("ABBAA", True),    # The full sequence works, the tail BBAA fails.
                ("AAABBA", True),   # Only the tail ABBA works.
                ("ABBAAABB", False), ("AB", False), ("", False)]:
            a = [i for i, side in enumerate(order) if side == "A"]
            b = [i for i, side in enumerate(order) if side == "B"]
            with self.subTest(order=order):
                self.assertEqual(alternate(a, b), expected)
                self.assertEqual(alternate(b, a), expected)

    def test_first_launch_built_the_cache(self):
        cache, b, c, a = timeline("ABBA")
        cache.update(broken="Built the cache", passes=[], ran_as="setup")
        newer = run(5, day=2)
        self.good(cache, b, c, a, newer)
        self.chose(5, 4)
        self.assertEqual(self.view["left_out"][0]["source"], "1.json")
        before = obj(self.docs, 4)

        cache["in_sequence"] = True
        self.good(cache, b, c, a, newer)
        for mode in ("newest", "fastest"):
            self.chose(4, 5, mode)
            self.words([TURNS], mode)
        self.assertEqual(self.view["left_out"][0]["source"], "1.json")     # The cache launch still has an exclusion entry even though it affects launch order.
        self.assertEqual(obj(self.docs, 4), before)

        self.machine["complete"] = {"*": {"launches": 2}}
        book = Evidence([a, b, c, cache], self.data)
        runs = book.support["4"].runs
        self.assertEqual(len(runs.starts), 2)
        self.assertEqual(runs.grade, 1)
        self.assertFalse(runs.complete)
        self.assertNotIn("1", book.support)

    def test_cache_must_match_its_side(self):
        cache, b, c, a = timeline("ABBA")
        cache.update(broken="Setup", passes=[], in_sequence=True)
        for key in ("machine", "set", "model", "task", "runtime", "program", "release", "file"):
            with self.subTest(key=key):
                value = {"mark": "name:2"} if key == "file" else "different"
                book = Evidence([a, b, c, dict(cache, **{key: value})], self.data)
                self.assertFalse(book.support["4"].runs.turns)
                self.assertFalse(book.support["2"].runs.turns)

    def test_context_and_settings_limit_only_own_starts(self):
        cache, b, c, a = timeline("ABBA")
        cache.update(broken="Setup", passes=[], in_sequence=True)
        for change in (dict(context=2048), dict(settings={"threads": 4})):
            with self.subTest(change=change):
                book = Evidence([a, b, c, dict(cache, **change)], self.data)
                self.assertFalse(book.support["4"].runs.turns)
                self.assertTrue(book.support["2"].runs.turns)

    def test_other_runtime_need_not_give_a_number(self):
        a, b, c, d = timeline("ABBA")
        for x in (b, c):
            x.update(broken="Setup", passes=[], in_sequence=True)
        book = Evidence([a, b, c, d], self.data)
        self.assertEqual(len(book.numbers), 1)
        self.assertTrue(book.support["1"].runs.turns)

    def test_again_never_takes_a_turn(self):
        first, b, c, a = timeline("ABBA")
        first.update(made_again="again", in_sequence=True)
        for x in (first, dict(first, broken="Setup", passes=[])):
            with self.subTest(broken=x["broken"]):
                book = Evidence([x, b, c, a], self.data)
                self.assertEqual(len(book.support["4"].runs.starts), 1)
                self.assertFalse(any(n.runs.turns for n in book.numbers))

    def test_refused_start_cannot_complete_a_round(self):
        first,b,c,last = timeline("ABBA")
        for counted in (True, False):
            with self.subTest(counted=counted):
                start = first if counted else dict(first, broken="Setup", passes=[], in_sequence=True)
                accepted = Evidence([start,b,c,last], self.data)
                self.assertTrue(all(n.runs.turns for n in accepted.numbers))
                refused = dict(start, refused="Set check failed")
                book = Evidence([refused,b,c,last], self.data)
                self.assertFalse(any(n.runs.turns for n in book.numbers))
                self.assertEqual(len(book.support["4"].runs.starts), 1)
                self.assertEqual(book.support["4"].values, accepted.support["4"].values)
                self.assertEqual("1" in book.support, counted)

    def test_flag_on_counted_launch_does_nothing(self):
        xs = timeline("ABBA")
        before = self.good(*xs)
        xs[0]["in_sequence"] = True
        self.assertEqual(self.good(*xs), before)
        book = Evidence(xs, self.data)
        self.assertEqual(len(book.support["1"].runs.starts), 2)
        self.assertTrue(all(n.runs.turns for n in book.numbers))

    def test_every_view_uses_its_own_demotion(self):
        self.data["asides"] = [dict(id="note",label="Note",views=["newest"])]
        self.old[0]["asides"] = ["note"]
        self.new["passes"] = [sample(ms=70)]*3
        self.good(*self.old,self.new,run(4,rt=2,day=2))
        self.chose(3,1)
        self.chose(1,3,"fastest")
        self.chose(3,1,"day")
        self.assertFalse(any("newer set" in str(w) for w in cell(self.view)["beside"].get("day",[])))

    def test_complete_whole_precedes_an_incomplete_set(self):
        self.machine["complete"] = {"*":{"launches":2,"passes":2}}
        self.old[0]["made_again"] = "first"
        self.old[1]["made_again"] = "again"
        self.good(*self.old,self.new)
        self.chose(1,3)
        self.chose(1,3,"fastest")
        self.words(["a newer one is not shown: 1 of 2 runs"])

    def test_short_set_gets_only_the_existing_warning(self):
        self.good(*self.old,run(3,day=2,count=2))
        self.chose(1,3)
        self.words(["a newer one is not shown: 2 of 3 passes"])

    def test_day_mark_faces_the_graded_representative_of_the_row(self):
        for x in self.old:
            x["passes"] = [sample(140)]*3
        rival = launch(4,rt=2,day=2,passes=[sample(120)]*3)
        self.good(*self.old,self.new,rival)
        self.chose(1,3,"fastest")
        self.chose(3,1,"day")
        shown = pair(self.docs,v="day",a=4,z=3)
        hidden = pair(self.docs,v="day",a=4,z=1)
        self.assertEqual(shown["for_best"],"a")
        self.assertTrue(hidden["strongest"])
        self.assertEqual(hidden["order"],"b")
        self.assertNotIn(RATE,cell(self.view,2)["best"].get("day",[]))


if __name__ == "__main__":
    import unittest
    unittest.main()

"""The day of a set of runs: the start of its first launch, twelve hours back. Two machines can run sets of one name, and each has days of its own."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from next.read import read
from next.tests.test_read import modern, record

FIRST, SECOND = "machine-a", "machine-b"
EARLY, LATE = "2026-12-30T11:58:00Z", "2026-12-30T12:30:00Z"        # twelve hours back: two days


def old(machine, when):
    return record(timestamp=when, device=dict(systemName="New OS", modelIdentifier=machine, systemBuild="a"))


def new(machine, when, **more):
    return modern(id=f"example/{machine}-{when}", machine=machine, start=when, **more)


class Days(unittest.TestCase):
    def of(self, *records, folder="example", fields=None):
        """{(the machine, its start as it is told): the day} of these records of one set, or the set of what these fields hold"""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp, "results/raw", folder)
            folder.mkdir(parents=True)
            for i, r in enumerate(records):
                (folder / f"{i}.json").write_text(json.dumps(r), encoding="utf-8")
            launches = read(Path(tmp), {})[0]
            return {tuple(x.get(f) for f in fields) for x in launches} if fields else {(x["machine"], x["start"]): x["day"] for x in launches}

    def test_each_machine_has_the_day_of_its_own_first_launch(self):
        for name, a, b in (("records of the old form", old, old), ("records of the new form", new, new), ("one of each", old, new), ("one of each, the other way", new, old)):
            with self.subTest(name):
                self.assertEqual(self.of(a(FIRST, EARLY), b(SECOND, LATE)), {(FIRST, EARLY): "2026-12-29", (SECOND, LATE): "2026-12-30"})

    def test_a_record_that_names_no_set(self):
        """It is a set by itself: it has the date of its own start, and the day of that start."""
        for when in ("2026-12-31T07:06:00+09:00", "2026-12-31T07:06:00z"):
            self.assertEqual(self.of(new(FIRST, when, set=None), fields=("day", "began", "start")), {("2026-12-30", "2026-12-31", when)})

    def test_the_date_on_which_the_set_began(self):
        """`began`: the date in the start of the launch that decides the day, as the record wrote it on its own clock."""
        for name, records, wanted in (
                ("a morning by UTC, of which the day is the one before", ["2026-12-30T07:06:00Z"], ("2026-12-29", "2026-12-30")),
                ("an evening", ["2026-12-30T14:37:00Z"], ("2026-12-30", "2026-12-30")),
                ("a clock of its own", ["2026-12-30T08:00:00+09:00"], ("2026-12-29", "2026-12-30")),
                ("a clock behind, already the next day by UTC", ["2026-12-30T20:00:00-08:00"], ("2026-12-30", "2026-12-30")),
                ("the later file has the earlier start", ["2026-12-31T01:00:00Z", "2026-12-30T23:58:00Z"], ("2026-12-30", "2026-12-30")),
                ("the first by the instant, not by the text", ["2026-12-30T23:00:00Z", "2026-12-31T07:00:00+09:00"], ("2026-12-30", "2026-12-31"))):
            for form, make in (("old", old), ("new", new)):
                with self.subTest(name, form=form):
                    self.assertEqual(self.of(*(make(FIRST, when) for when in records), fields=("day", "began")), {wanted})

    def test_a_run_planned_with_one_runtime_alone(self):
        """The plan beside a record says whether another runtime was asked for on its line of the table. Without such a plan nothing is said."""
        def wish(i, runtime, release, **more):
            asked = dict(runtime=runtime, release=release, model="machine-learning", task="test", processor="cpu", conditions=dict(bits="8"))
            return dict(id=f"r{i}", asked=dict(asked, **more), launches=[dict(id=f"r{i}.1", at=i)])
        two = [wish(1, "engine", "1"), wish(2, "engine", "2")]
        for name, plan, wanted in (
                ("two releases of one runtime", dict(rows=two), True),
                ("one release", dict(rows=two[:1]), True), ("one release beside another runtime", dict(rows=[two[0], wish(3, "motor", "1")]), False),
                ("another runtime on the line", dict(rows=[*two, wish(3, "motor", "1")]), False),
                ("the other program of that runtime", dict(rows=[*two, wish(3, "engine-swift", "1")]), True),
                ("its two programs, each at one release", dict(rows=[two[0], wish(3, "engine-swift", "2")]), True),
                ("another runtime with another question, model, processor or width", dict(rows=[*two, *(wish(i, "motor", "1", **{k: v}) for i, (k, v) in enumerate(
                    dict(task="chat", model="other", processor="gpu", conditions=dict(bits="4")).items(), 3))]), True),
                ("a plan of another program", dict(campaign="x", args=[]), False), ("no plan that can be read", "{", False), ("no plan", None, False)):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp, "results/raw/example")
                folder.mkdir(parents=True)
                (folder / "0001.json").write_text(json.dumps(modern(launch="r1.1")), encoding="utf-8")
                if plan is not None:
                    (folder / "plan.json").write_text(plan if isinstance(plan, str) else json.dumps(plan), encoding="utf-8")
                lists = {"runtimes": {"engine-swift": dict(id="engine-swift", runtime="engine")}}
                one, = read(Path(tmp), lists)[0]
                self.assertEqual(one.get("alone", False), wanted)

    def test_a_set_without_any_time_has_no_such_date(self):
        found = self.of(old(FIRST, ""), folder="2026-10-08-example", fields=("day", "began"))
        self.assertEqual(found, {("2026-10-08", None)})
        self.assertEqual(self.of(old(FIRST, ""), old(FIRST, EARLY), folder="2026-10-08-example", fields=("day", "began")), {("2026-12-29", "2026-12-30")})

    def test_a_launch_that_failed_moves_the_day_of_its_own_machine_alone(self):
        failed = new(FIRST, EARLY, passes=[], broken="it stopped")
        self.assertEqual(self.of(failed, new(SECOND, LATE)).get((SECOND, LATE)), "2026-12-30")
        self.assertEqual(self.of(new(SECOND, EARLY, passes=[], broken="it stopped"), new(SECOND, LATE)).get((SECOND, LATE)), "2026-12-29")

    def test_one_machine_in_two_forms_has_one_day(self):
        self.assertEqual(set(self.of(old(FIRST, EARLY), new(FIRST, LATE)).values()), {"2026-12-29"})

    def test_a_time_without_an_offset(self):
        """It is UTC, whatever its neighbors say."""
        bare = "2026-12-30T20:30:00"
        for machine in (FIRST, SECOND):
            with self.subTest(machine):
                self.assertIn((SECOND, bare + "+00:00"), self.of(old(machine, "2026-12-30T21:00:00+09:00"), old(SECOND, bare)))

    def test_a_record_without_a_time_takes_no_date_from_another_machine(self):
        for folder, wanted in (("example", None), ("2026-12-28-example", "2026-12-28")):
            with self.subTest(folder):
                self.assertIn((SECOND, None, wanted), self.of(old(FIRST, EARLY), old(SECOND, ""), folder=folder, fields=("machine", "start", "day")))

    def test_a_later_reply_dates_no_set(self):
        def reply(n, when):
            d = old(FIRST, when)
            d["conditions"].update(launchID="one", countedPass=n)
            return d
        self.assertEqual(self.of(reply(1, "2026-12-30T13:00:00Z"), reply(2, "2026-12-30T11:00:00Z"), fields=("day", "began")), {("2026-12-30", "2026-12-30")})


if __name__ == "__main__":
    unittest.main()

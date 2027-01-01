"""Check limits against the record's clock and measurements, separate from display values."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from next.check import stand_in, table
from next.check.tests.test_table import launch
from next.check.tests.test_v5 import Witness, obj
from next.tests.test_launch_limits import AT, SAMPLE, outlier
from next.tests.test_not_a_number import read_records
from next.tests.test_read import modern, record
from next import read, read_lists
from next.choose import choose


class OriginalClock(Witness):
    def test_measured_outlier_before_display_rounding(self):
        x = launch(2, speed=1_000_000)
        x["passes"][0]["reported"] = {"decode_tps":1_000_000.01}
        self.good(launch(1), x)
        self.assertEqual(obj(self.docs)["runs"], 1)
        self.assertIn("reply speed", self.inputs[-1]["why"])

    def test_unknown_offset_at_the_last_possible_instant(self):
        self.opt["at"] = AT
        self.good(launch(1, start="2027-01-02T14:00:00+00:00", recorded_start="2027-01-02T14:00:00"),
                  launch(2, start=None, recorded_start="2027-01-02T14:00:00.000001"))
        self.assertIsNone(self.inputs[0]["why"])
        self.assertIn("more than a day", self.inputs[1]["why"])

    def test_lost_date_still_checked(self):
        self.good(launch(1), launch(2, start=None, recorded_start="19700101"))
        self.assertEqual(obj(self.docs)["runs"], 1)
        self.assertIn("before 2020", self.inputs[1]["why"])


class SetDate(Witness):
    def test_an_impossible_start_cannot_date_the_others(self):
        self.opt["at"] = AT
        good = dict(start="2026-12-30T18:00:00Z", day="2026-12-30", began="2026-12-30")
        for start in ("1970-01-01T10:00:00Z", "2027-01-15T10:00:00Z"):
            with self.subTest(start=start):
                one, odd = ({**launch(i), **good} for i in (1, 2))
                odd["start"] = start
                self.good(one, odd)
                one["began"] = odd["began"] = start[:10]
                docs = stand_in.produce([one, odd], self.data, self.opt)
                faults = [e["text"] for e in table.faults([one, odd], self.data, *docs, self.opt)]
                self.assertIn("expected 2026-12-30", "\n".join(faults))


    def faults(self, *xs):
        return "\n".join(e["text"] for e in table.faults(xs, self.data, *stand_in.produce(xs, self.data, self.opt), self.opt))

    def test_the_day_and_the_offset_are_not_taken_from_the_reader(self):
        self.opt["at"] = AT
        x = {**launch(1), "start":"2026-12-30T18:00:00Z", "day":"2026-12-30", "began":"2026-12-30"}
        self.good(x)
        self.assertIn("day '1969-12-31', expected 2026-12-30 and day 2026-12-30", self.faults(dict(x, day="1969-12-31")))
        morning = dict(x, start="2026-12-31T08:00:00+09:00", began="2026-12-31")
        self.good(morning)
        self.assertIn("expected 2026-12-31 and day 2026-12-30", self.faults(dict(morning, day="2026-12-31")))
        # One instant with two dates: each record offers its own pair, never the date of one with the day of the other.
        tied = "2026-12-29T23:00:00Z", "2026-12-30T13:00:00+14:00"
        for began, day, right in (("2026-12-29", "2026-12-29", True), ("2026-12-30", "2026-12-30", True),
                                  ("2026-12-29", "2026-12-30", False), ("2026-12-30", "2026-12-29", False)):
            with self.subTest(began=began, day=day):
                both = [{**launch(i), "start":start, "day":day, "began":began} for i, start in enumerate(tied, 1)]
                self.assertEqual("expected 2026-12-29 and day 2026-12-29 or 2026-12-30 and day 2026-12-30" in self.faults(*both), not right)
        x.update(start="2026-12-30T18:00:00+00:00", recorded_start="2026-12-30T18:00:00")
        self.good(x)
        self.assertIn("expected 2026-12-30T18:00:00 in UTC", self.faults(dict(x, start="2026-12-30T18:00:00-02:00")))
        self.assertIn("in UTC", self.faults(dict(x, start="2026-12-30T10:00:00-08:00")))


class Publication(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lists = read_lists.read()

    def checked(self, *ds):
        xs, records = read_records(*ds, made_at=AT, lists=self.lists)
        view, pairs, where = choose(xs, self.lists, made=dict(at=AT, source="records"))
        inputs = read.went(records, where)
        self.assertEqual(table.faults(xs, self.lists, view, pairs, inputs, where=where, records=records), [])
        return view["numbers"]

    @unittest.skipUnless(SAMPLE.exists(), "needs the Windows package capture")
    def test_failed_reply_never_publishes(self):
        d = outlier()
        d["conditions"]["protocolFlags"] = ["reply-broken"]
        self.assertFalse(self.checked(d))

    def test_date_only_alone_and_with_a_time(self):
        for make, field in ((record, "timestamp"), (modern, "start")):
            for day in ("20261230", "2026-W53", "2026-12-30", "2026-12-30Z"):
                with self.subTest(form=field, day=day):
                    x = make(id="a", **{field:day})
                    self.checked(x)
                    self.checked(x, make(id="b", **{field:"2026-12-30T18:00:00Z"}))

    def test_lower_case_utc_sorts_last(self):
        for end in ("19:00:00z", "19:00:00.1z"):
            with self.subTest(end=end):
                times = ["18:00:00Z", "18:01:00Z", "18:02:00Z", end]
                numbers = self.checked(*(modern(id=str(i), start="2026-12-30T"+t) for i,t in enumerate(times)))
                self.assertEqual(numbers["1"]["watch"]["launches"][-1]["start"], "2026-12-30T" + end)

    def test_an_empty_clock_dates_no_set(self):
        good = [dict(id=str(i), start=f"2026-12-30T18:0{i}:00Z") for i in (1, 2)]
        for start in ("0001-01-01T00:00:00Z", "0001-01-01T00:00:00+09:00", "0001-01-01T12:00:00+09:00", "9999-12-31T23:59:59-08:00"):
            for make, field in ((record, "timestamp"), (modern, "start")):
                with self.subTest(start=start, form=field):
                    rows = [make(id=x["id"], **{field:x["start"]}) for x in good]
                    self.assertEqual(self.checked(make(id="0", **{field:start}), *rows)["1"]["runs"], 2)

    def test_an_impossible_start_leaves_the_newest_set_chosen(self):
        def table_of(*odd):
            xs, _ = read_records(*odd, *(modern(id=f"{rt}-{day}", set=day, runtime=rt, program=rt, start=day + "T18:00:00Z")
                                         for rt in ("a", "b") for day in ("2026-12-28", "2026-12-29")), made_at=AT, lists=self.lists)
            view, _, _ = choose(xs, self.lists, made=dict(at=AT, source="records"))
            return [(n["day"], n["began"]) for n in view["numbers"].values()], view["rows"]
        days, rows = table_of()
        self.assertIn(("2026-12-29", "2026-12-29"), days)
        for start in ("1970-01-01T10:00:00Z", "2027-01-15T10:00:00Z"):
            with self.subTest(start=start):
                odd = modern(id="odd", set="2026-12-29", runtime="a", program="a", start=start)
                self.assertEqual(table_of(odd), (days, rows))
                self.checked(odd)

    def test_record_cannot_disown_its_failure(self):
        reason = "The reported reply speed is impossibly high."
        self.assertFalse(self.checked(modern(broken=reason, known={"broken":"list"})))


if __name__ == "__main__":
    unittest.main()

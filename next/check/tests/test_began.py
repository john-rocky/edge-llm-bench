"""Reader dates come from the first start, while day still groups comparisons."""
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check import stand_in, table
from next.check.tests.test_sets import run
from next.check.tests.test_table import launch
from next.check.tests.test_v5 import Witness, obj


class Began(Witness):
    def one_fault(self, *xs):
        # Let the publication agree with the bad launches to isolate the input fault.
        docs = stand_in.produce(xs, self.data)
        errors = table.faults(xs, self.data, *docs)
        self.assertEqual(len(errors), 1, errors)
        text = errors[0]["text"]
        self.assertIn("began", text)
        return text

    def test_morning_and_shared_day(self):
        a = launch(1, start="2026-03-02T07:06:00Z", began="2026-03-02")
        b = launch(2, rt=2, set="evening", start="2026-03-01T21:00:00Z", began="2026-03-01")
        self.good(a, b)
        self.assertEqual(self.view["rows"][0]["day"], "2026-03-01")
        self.assertEqual(obj(self.docs)["began"], "2026-03-02")
        self.spoil(lambda d: obj(d).pop("began"), "shows began missing")
        self.spoil(lambda d: obj(d).update(began=a["day"]), "shows began")
        self.spoil(lambda d: obj(d).update(began=None), "shows began")

    def test_local_date_in_newer_set_warning(self):
        self.data["machines"][0].update(launches=3, planned=2, complete={"*":{"passes":3}})
        newer = run(3, day=2, start="2026-03-03T08:00:00+09:00", began="2026-03-03")
        self.good(run(1), run(2), newer)
        self.words(["a newer set of runs, of 2026-03-03, does not give this number: "
                    "it has fewer launches or passes"])
        newer["began"] = "2026-03-02"
        self.assertIn("2026-03-03", self.one_fault(newer))

    def test_hidden_rival_and_legacy_fallback(self):
        a, b = launch(1, ms=None), launch(2, rt=2, speed=200, ms=None)
        rival = launch(3, rt=3, speed=600, ms=None, day=2, start="2026-03-03T07:06:00Z")
        for date in ("2026-03-02", "2026-03-03"):
            if date != rival["day"]:
                rival["began"] = date
            self.good(a, b, rival)
            text = f"a faster one is not shown: Runtime 3 v1, 600 on {date} (Not measured that day)"
            self.words([dict(measure="decode_tps", text=text)], "day", rt=2)

    def test_first_start_is_last_in_list_and_excluded(self):
        a = launch(1, start="2026-03-02T01:00:00Z", began="2026-03-01")
        b = launch(2, start="2026-03-01T23:00:00Z", began="2026-03-01", passes=[])
        self.good(a, b)
        b["began"] = "2026-03-02"
        self.assertIn("2026-03-01", self.one_fault(a, b))
        a["began"] = b["began"]
        self.assertIn("2026-03-01", self.one_fault(a, b))

    def test_instant_order_reverses_text_order(self):
        a = launch(1, start="2026-03-01T23:30:00Z", began="2026-03-02")
        b = launch(2, start="2026-03-02T08:00:00+09:00", began="2026-03-02")
        self.good(a, b)
        a["began"] = "2026-03-01"
        self.assertIn("2026-03-02", self.one_fault(a, b))

    def test_missing_start_uses_set_date(self):
        a = launch(1, start=None, began="2026-03-02")
        b = launch(2, start="2026-03-02T07:06:00Z", began="2026-03-02")
        self.good(a, b)
        self.assertIn("no start", self.one_fault(a))
        a["began"] = "2026-03-01"
        self.assertIn("2026-03-02", self.one_fault(a, b))

    def test_same_name_on_two_machines(self):
        a = launch(1, start="2026-03-02T07:06:00Z", began="2026-03-02")
        b = launch(2, machine="ma2", start="2026-03-01T22:00:00Z", began="2026-03-01")
        self.good(a, b)
        b["began"] = a["began"]
        text = self.one_fault(a, b)
        self.assertIn("ma2", text)
        self.assertIn(b["set"], text)
        # Without a start it has no date to show. The one of the other machine is not its own.
        del b["start"]
        self.assertIn("no start", self.one_fault(a, b))
        del b["began"]
        self.good(a, b)

    def test_date_supplied_by_only_one_contributor(self):
        a = launch(1, start="2026-03-02T07:06:00Z")
        b = launch(2, start="2026-03-02T07:08:00Z", began="2026-03-02")
        self.good(a, b)
        self.assertEqual(obj(self.docs)["began"], "2026-03-02")
        self.spoil(lambda d: obj(d).pop("began"), "shows began missing")

    def test_legacy_launches_do_not_supply_a_date(self):
        self.good(launch(1), launch(2, start=None))
        self.assertNotIn("began", obj(self.docs))
        self.spoil(lambda d: obj(d).update(began="2026-03-01"), "shows began")
        self.spoil(lambda d: obj(d).update(began=None), "shows began")


if __name__ == "__main__":
    import unittest
    unittest.main()

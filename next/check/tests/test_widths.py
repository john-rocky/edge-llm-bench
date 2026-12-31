"""The page states each place's mark width once, across all views."""
import unittest

if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check import stand_in, table
from next.check.tests.test_table import catalog, launch


class Widths(unittest.TestCase):
    def setUp(self):
        self.data = catalog()
        self.xs = [launch(1,rt=2,set="early"), launch(2,set="late")]
        place = dict(machine="ma1", processor="pr1", task="ta1")
        self.rate = dict(place, measure="decode_tps", percent=1)
        self.time = dict(place, measure="total_ms", percent=5)
        self.data["widths"].append(self.rate.copy())
        self.data["cautions"] = [dict(id="set", fact="set", says="different", percent=0)]
        self.view,self.pairs,self.inputs = stand_in.produce(self.xs,self.data)

    def audit(self, widths):
        view = dict(self.view, widths=widths)
        return [e["text"] for e in table.faults(self.xs,self.data,view,self.pairs,self.inputs)]

    def test_optional_unordered_and_independent_of_pairs(self):
        self.assertEqual(table.faults(self.xs,self.data,self.view,self.pairs,self.inputs), [])
        self.assertEqual(self.audit([self.time, self.rate]), [])
        self.assertEqual(self.audit([self.rate, self.time]), [])
        for pair in self.pairs:
            if pair["measure"] == "decode_tps":
                pair["width"] = 0
        self.assertIn("Page widths", str(self.audit([dict(self.rate,percent=0),self.time])))
        self.assertNotIn("Page widths", str(self.audit([self.rate,self.time])))

    def test_missing_extra_repeated_and_malformed(self):
        good = [self.rate, self.time]
        missing = dict(self.rate)
        del missing["percent"]
        for bad in (None, {}, [], [self.time], good+[self.rate], good+[dict(self.rate,task="ta2")],
                    good+[dict(self.rate,measure="other")], [missing,self.time], [None,self.time],
                    [dict(self.rate,extra=True),self.time], [dict(self.rate,percent=True),self.time],
                    [dict(self.rate,measure=[]),self.time]):
            with self.subTest(widths=bad):
                self.assertIn("Page widths", str(self.audit(bad)))

    def test_no_pairs(self):
        self.xs.pop()
        self.view,self.pairs,self.inputs = stand_in.produce(self.xs,self.data)
        self.assertEqual(self.audit([]), [])
        self.assertIn("Page widths", str(self.audit([self.rate])))

    def test_multiple_tasks_and_blocked_pairs(self):
        self.data["tasks"].append(dict(id="ta2", label="Other"))
        self.xs.extend([launch(3,rt=2,task="ta2",ms=None),launch(4,task="ta2",ms=None,mark=9)])
        self.view,self.pairs,self.inputs = stand_in.produce(self.xs,self.data)
        self.assertTrue(any(not pair["may"] for pair in self.pairs))
        other = dict(self.rate,task="ta2",percent=5)
        self.assertEqual(self.audit([other,self.time,self.rate]), [])
        self.assertIn("ta2",str(self.audit([self.rate,self.time])))

    def test_unknown_width_cannot_be_claimed_as_zero(self):
        self.data["widths"].pop(0)
        self.view,self.pairs,self.inputs = stand_in.produce(self.xs,self.data)
        self.assertEqual(table.faults(self.xs,self.data,self.view,self.pairs,self.inputs), [])
        self.assertIn("no matching list line", str(self.audit([self.rate,dict(self.time,percent=0)])))

    def test_only_pairs_with_a_list_line_need_an_entry(self):
        self.data["widths"] = [self.rate.copy()]
        self.view,self.pairs,self.inputs = stand_in.produce(self.xs,self.data)
        self.assertEqual(self.audit([self.rate]), [])
        self.assertIn("lacks an entry", str(self.audit([])))
        self.assertIn("no matching list line", str(self.audit([self.rate,self.time])))
        self.data["widths"] = []
        self.view,self.pairs,self.inputs = stand_in.produce(self.xs,self.data)
        self.assertEqual(self.audit([]), [])


if __name__ == "__main__":
    unittest.main()

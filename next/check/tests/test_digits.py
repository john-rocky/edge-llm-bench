"""Measure precision in table values and comparison text."""
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from check import stand_in, table
from check.limits import value_text
from check.tests.test_table import catalog


class MeasureDigits(unittest.TestCase):
    def test_steps(self):
        measure = dict(id="rate", digits=[[99.95, 0], [9.995, 1], [0, 2]])
        book = SimpleNamespace(measures={"rate": measure})
        cases = ((9.994, "9.99"), (9.995, "10.0"), (99.94, "99.9"),
                 (99.95, "100"), (999.95, "1,000"), (0, "0.00"),
                 (-9.995, "-10.0"), (1234.5, "1,235"))
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(value_text(book, None, "rate", value), expected)

    def test_other_steps(self):
        measure = dict(id="rate", digits=[[10.01, 4], [0, 2]])
        book = SimpleNamespace(measures={"rate": measure})
        for value, expected in ((10.009, "10.01"), (1234.5, "1,234.5000")):
            with self.subTest(value=value):
                self.assertEqual(value_text(book, None, "rate", value), expected)

    def test_steps_for_a_moved_value(self):
        book = SimpleNamespace(measures={"rate": dict(id="rate", digits=[[99.95, 0], [9.995, 1], [0, 2]])})
        for value, expected in ((Fraction("9.994"), "9.99"), (Fraction("9.995"), "10.0"), (Fraction("99.95"), "100"), (Fraction("-9.995"), "-10.0")):
            with self.subTest(value=value):
                self.assertEqual(value_text(book, None, "rate", value), expected)

    def test_fixed_digits_for_a_moved_value(self):
        measure = dict(id="rate", digits=100)
        book = SimpleNamespace(measures={"rate": measure})
        value = Fraction("0.0000002384185791015625") ** 2
        expected = "0.00000000000005684341886080801486968994140625" + "0" * 56
        self.assertEqual(value_text(book, None, "rate", value), expected)

    def test_faults_name_the_measure(self):
        data = catalog()
        for measure in data["measures"]:
            measure["digits"] = 2
        docs = stand_in.produce([], data)
        invalid = ({}, {"digits": None}, {"digits": True}, {"digits": "2"},
                   {"digits": 1.5}, {"digits": -1}, {"digits": 101},
                   {"digits": []}, {"digits": [[2], [0, 2]]},
                   {"digits": [["2", 1], [0, 2]]}, {"digits": [[2, 1]]},
                   {"digits": [[-1, 1], [0, 2]]},
                   {"digits": [[1, 1], [2, 1], [0, 2]]},
                   {"digits": [[1, 1], [1, 2], [0, 3]]},
                   *({"digits": [[0, count]]} for count in (True, "2", 1.5, -1, 101)))
        for fields in invalid:
            with self.subTest(fields=fields):
                bad = deepcopy(data)
                measure = bad["measures"][0]
                measure_id = measure["id"]
                measure.pop("digits")
                measure.update(fields)
                with self.assertRaisesRegex(ValueError, rf"{measure_id}.*digits"):
                    stand_in.produce([], bad)
                messages = [item["text"] for item in table.faults([], bad, *docs)]
                self.assertRegex("\n".join(messages), rf"{measure_id}.*digits")


if __name__ == "__main__":
    unittest.main()

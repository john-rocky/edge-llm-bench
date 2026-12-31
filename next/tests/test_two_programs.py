"""The programs that ask once and several times give separate numbers."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

NEXT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(NEXT.parent))

from next import choose
from next.tests.support import LISTS, read, read_lists


def load(name):
    return json.loads((NEXT / "testdata" / "several-replies" / name).read_text(encoding="utf-8"))


class TwoPrograms(unittest.TestCase):
    def numbers(self, *records):
        """What the table shows of these records: (program, first or later, tokens a second)."""
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / "2026-12-30-set"
            home.mkdir()
            for n, record in enumerate(records, 1):     # launches of one set: nothing but the program tells them apart
                (home / f"{n:04d}.json").write_text(json.dumps(dict(record, id=f"2026-12-30-set/{n:04d}", set="2026-12-30-set", launch=f"r1.{n}")), encoding="utf-8")
            lists = read_lists.read(LISTS)
            launches, _ = read.read(Path(folder), lists)
        table = choose.choose(launches, lists)
        numbers = table[0]["numbers"] if isinstance(table, tuple) else table["numbers"]
        numbers = numbers.values() if isinstance(numbers, dict) else numbers
        return sorted((n["program"], n["conditions"]["reply"], round(n["values"]["decode_tps"]["v"], 1)) for n in numbers)

    def test_one_place_two_programs(self):
        before, after = load("in/record.json"), load("out/record.json")
        speeds = [p["values"]["decode_tps"]["v"] for p in after["passes"]]
        first, later = round(speeds[0], 1), round(sorted(speeds[1:4])[1], 1)
        old = round(before["passes"][0]["values"]["decode_tps"]["v"], 1)
        self.assertEqual([("llama_server_replies.py", "first", first), ("llama_server_replies.py", "later", later)], self.numbers(after))
        self.assertEqual([("llama-cli", "first", old), ("llama_server_replies.py", "first", first), ("llama_server_replies.py", "later", later)],
                         self.numbers(before, after))


if __name__ == "__main__":
    unittest.main()

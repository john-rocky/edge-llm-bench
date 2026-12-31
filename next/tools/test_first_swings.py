"""Check the thresholds generated from the benchmark’s release comparisons."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import first_swings as tool


class Swings(unittest.TestCase):
    def test_lines(self):
        """Use changed.move_limit for each threshold. Preserve entries without use='place' and replace the generated thresholds on reruns."""
        place = {"device": "My phone", "processor": "GPU", "prompt": "long", "metric": "prefill", "runtime": "LiteRT-LM"}
        with TemporaryDirectory() as folder:
            moves, lists = Path(folder) / "moves.json", Path(folder) / "mine/lists"
            hand = {"id": "thin", "machine": "*", "percent": 9.0}
            def call(*places):
                moves.write_text(json.dumps({"places": places}), encoding="utf-8")
                with patch.object(sys, "argv", ["first_swings.py", "--moves", str(moves), "--lists", str(lists)]), redirect_stdout(io.StringIO()) as out:
                    tool.main()
                return [json.loads(row) for row in (lists / "swings.jsonl").read_text(encoding="utf-8").splitlines()], out.getvalue()
            # 5 percent of 40 counts are two, so the third largest is the limit.
            first = dict(place, pairs=40, sizes=[9.0, 7.5, 6.0, 1.0])
            rows, out = call(first, dict(first, runtime=None, metric="decode", pairs=10, sizes=[]))
            wanted = {"id": "place My phone gpu long litert-lm prefill_tps", "machine": "My phone", "processor": "gpu", "task": "long", "runtime": "litert-lm",
                      "measure": "prefill_tps", "percent": 6.0, "use": "place"}
            self.assertEqual([wanted, dict(wanted, id="place My phone gpu long * decode_tps", runtime="*", measure="decode_tps", percent=0.0)], rows, out)
            (lists / "swings.jsonl").write_text(json.dumps(hand) + "\n" + "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            rows, out = call(dict(first, sizes=[2.0]))
            self.assertEqual([hand, dict(wanted, percent=0.0)], rows, out)
            self.assertIn("1 lines of the count, 1 other lines", out)

    def test_few_runs(self):
        """A count of few runs gives a line for each kind of machine and one for all, the widest; --check tells an old list and writes nothing."""
        with TemporaryDirectory() as folder:
            moves, path = Path(folder) / "moves.json", Path(folder) / "swings.jsonl"
            def call(*more, mac=12):
                moves.write_text(json.dumps({"places": [], "thin": [dict(machine=m, processor="GPU", metric="memory", limit=x) for m, x in (("phone", 16), ("Mac", mac))]}), encoding="utf-8")
                with patch.object(sys, "argv", ["first_swings.py", "--moves", str(moves), "--lists", folder, *more]), redirect_stdout(io.StringIO()):
                    tool.main()
            path.write_text('{"id":"mine","machine":"*","percent":9}\n', encoding="utf-8")
            call()
            rows = [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([("mine", 9), ("* gpu memory_mb", 16), ("kind:Android gpu memory_mb", 16), ("kind:Mac gpu memory_mb", 12), ("kind:iPhone gpu memory_mb", 16)],
                             [(row["id"], row["percent"]) for row in rows])
            call("--check")
            before = path.read_bytes()
            with self.assertRaisesRegex(SystemExit, "2 lines differ"):
                call("--check", mac=13)
            self.assertEqual(before, path.read_bytes())
            call(mac=13)
            self.assertEqual(5, len(path.read_text(encoding="utf-8").splitlines()))

    def test_lines_of_a_hand(self):
        """A line that this program would not have written stays, also where its name looks like one, and it goes before the count's."""
        hand = [{"id": "My phone gpu memory_mb", "machine": "My phone", "processor": "gpu", "measure": "memory_mb", "percent": 9},
                {"id": "* gpu memory_mb", "machine": "*", "processor": "gpu", "measure": "memory_mb", "percent": 9, "runtime": "litert-lm"},
                {"id": "mine", "use": "place", "machine": "My phone", "processor": "gpu", "task": "long", "runtime": "*", "measure": "decode_tps", "percent": 9}]
        with TemporaryDirectory() as folder:
            moves, path = Path(folder) / "moves.json", Path(folder) / "swings.jsonl"
            moves.write_text(json.dumps({"places": [], "thin": [dict(machine="Mac", processor="GPU", metric="memory", limit=12)]}), encoding="utf-8")
            path.write_text("".join(json.dumps(line) + "\n" for line in hand), encoding="utf-8")
            for more in ((), (), ("--check",)):
                with patch.object(sys, "argv", ["first_swings.py", "--moves", str(moves), "--lists", folder, *more]), redirect_stdout(io.StringIO()):
                    tool.main()
                rows = [json.loads(row) for row in path.read_text(encoding="utf-8").splitlines()]
                self.assertEqual((hand, ["kind:Mac gpu memory_mb"]), (rows[:3], [row["id"] for row in rows[3:]]))

    def test_a_runtime_without_a_line(self):
        """A name that the lists do not have stops the tool before it writes."""
        with TemporaryDirectory() as folder:
            moves = Path(folder) / "moves.json"
            moves.write_text(json.dumps({"places": [{"device": "d", "processor": "CPU", "prompt": "short", "metric": "decode", "runtime": "Quill", "pairs": 9, "sizes": []}]}), encoding="utf-8")
            with patch.object(sys, "argv", ["first_swings.py", "--moves", str(moves), "--lists", folder]), self.assertRaisesRegex(SystemExit, "Quill.*add.py runtime"):
                tool.main()
            self.assertFalse((Path(folder) / "swings.jsonl").exists())


if __name__ == "__main__":
    unittest.main()

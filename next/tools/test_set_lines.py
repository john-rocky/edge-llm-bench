"""The lines of `cautions` on another set of runs, laid beside a small count."""
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import set_lines as tool

COUNT = {"rows": [{"device": "My Mac", "place": "GPU", "task": "short", "state": "counted", "decode_tps": 3.1, "prefill_tps": None, "ttft_ms": 12.4, "wide": {"ttft_ms": 31.0}}]}
PHONES = ("device\tplace\ttask\tnumber\ttimes\n" "iPhone 18 Pro\tCPU\tshort-chat\tdecode_tps\t1.0751\n" "iPhone 18 Pro\tCPU\tshort-chat\tttft_ms\t1.0690\n"
          "iPhone 18 Pro\tCPU\tevery chat task\tdecode_tps\t1.9\n" "Other phone\tCPU\tshort-chat\tdecode_tps\t1.9\n" "Galaxy S26\tCPU\tlong-context-1024-gen256\tprefill_tps\t1.5875\n")


def line(machine, processor, task, measure, percent, **more):
    return dict(id=f"{machine} {task} {measure}", fact="set", says="another set of runs", machine=machine, processor=processor, task=task, measure=measure, percent=percent, **more)


GOOD = [line("Mac1,1", "gpu", "short", "decode_tps", 10.0), line("Mac1,1", "gpu", "short", "ttft_ms", 12.4, wide=31.0),
        line("iPhone19,2", "cpu", "short-chat", "decode_tps", 29.1, reply="later"), line("iPhone19,2", "cpu", "short-chat", "ttft_ms", 28.3, reply="later"),
        line("SM-S942Q", "cpu", "long-context-1024-gen256", "prefill_tps", 90.5, reply="later")]
OTHERS = [line("Mac1,1", "gpu", "short", "decode_tps", None, reply="first"), line("Mac1,1", "gpu", "short", "decode_tps", 60.0, bytes=5),
          {"id": "set", "fact": "set", "says": "another set of runs", "percent": None}, {"id": "drawn", "fact": "drawn", "says": "drew", "machine": "Mac1,1", "percent": 5.0}]


class SetLines(unittest.TestCase):
    def ask(self, lines, count=COUNT, phones=PHONES):
        """-> (the sentence that it ends with, or None, the lines that it names)"""
        with TemporaryDirectory() as folder:
            top, lists = Path(folder), Path(folder) / "lists"
            (top / "devices").mkdir()
            lists.mkdir()
            (top / "devices/sittings-differ.json").write_text(json.dumps(count), encoding="utf-8")
            (top / "devices/conditions-differ.tsv").write_text(phones, encoding="utf-8")
            (lists / "machines.jsonl").write_text(json.dumps({"id": "Mac1,1", "label": "My Mac"}) + "\n", encoding="utf-8")
            (lists / "cautions.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
            before = (lists / "cautions.jsonl").read_bytes()
            with patch.object(sys, "argv", ["set_lines.py", "--root", folder, "--lists", str(lists)]), redirect_stdout(io.StringIO()) as out:
                try:
                    tool.main()
                    end = None
                except SystemExit as e:
                    end = str(e)
            self.assertEqual(before, (lists / "cautions.jsonl").read_bytes())
            return end, out.getvalue().splitlines()

    def test_in_step(self):
        """10 percent at least, the number for runs before a repair, a fifth more on a phone's CPU; lines that are none of the count's are left alone."""
        self.assertEqual((None, []), self.ask(GOOD + OTHERS))

    def test_a_line_that_differs_is_named(self):
        for name, lines, said in (("another number", [dict(GOOD[1], percent=12.0), *GOOD[:1], *GOOD[2:]], "the list says 12 %, 31 % for runs before a repair, the count says 12.4 %, 31 % for runs before a repair"),
                                  ("another number for runs before a repair", [dict(GOOD[1], wide=20.0), *GOOD[:1], *GOOD[2:]], "the list says 12.4 %, 20 % for runs before a repair"),
                                  ("none", GOOD[1:], "Mac1,1 gpu short decode_tps: the list says nothing, the count says 10 %"),
                                  ("one of a phone is missing", GOOD[:-1], "SM-S942Q cpu long-context-1024-gen256 later prefill_tps: the list says nothing, the count says 90.5 %"),
                                  ("one more", [*GOOD, line("Mac2,2", "gpu", "short", "decode_tps", 10.0)], "Mac2,2 gpu short decode_tps: the list says 10 %, the count says nothing")):
            with self.subTest(name):
                end, named = self.ask(lines + OTHERS)
                self.assertIn("1 line on another set of runs differs", end)
                self.assertEqual(1, len(named), named)
                self.assertIn(said, named[0])

    def test_a_count_that_moved(self):
        """A new machine in the count, and a row of a phone that the count has no more."""
        more = dict(COUNT["rows"][0], device="Mac9,9", ttft_ms=None)
        end, named = self.ask(GOOD, {"rows": [*COUNT["rows"], more]}, PHONES.replace("Galaxy S26", "Galaxy S27"))
        self.assertIn("2 lines on another set of runs differ", end)
        self.assertEqual(["Mac9,9 gpu short decode_tps: the list says nothing, the count says 10 %",
                          "SM-S942Q cpu long-context-1024-gen256 later prefill_tps: the list says 90.5 %, the count says nothing"], named)


if __name__ == "__main__":
    unittest.main()

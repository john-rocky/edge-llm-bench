"""Check the real nightly file selection against a two-number page."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import weekly_files as tool


class Weekly(unittest.TestCase):
    def test_weekly_file(self):
        book = tool.read_lists.read(Path(tool.__file__).resolve().parents[1] / "lists")
        machine, model = "Mac16,9", "gemma-4-e4b-it"
        task, day = "long-context-1024-gen256", "2026-12-01"
        slow, fast = [model + "/gguf/" + f for f in ("Q4_K_M", "Q4_K_XL")]
        other = dict(model=model, processor="gpu", task=task, bits="4", runtime="llama.cpp", file=slow)
        book["nights"]["other"] = dict(id="other", machine=machine, when=other, days=28)
        def number(file, speed):
            return dict(file=dict(mark=book["files"][file]["mark"]), day=day, checked=True, values=dict(decode_tps=dict(v=speed)))
        def row(**facts):
            key = tool.read_lists.row_id(machine, "gpu", model, task, dict(bits="4", **facts))
            return dict(id=key, machine=machine, cells={"llama.cpp": cell})
        cell = dict(all=[1, 2], show=dict(newest=dict(decode_tps=1), fastest=dict(decode_tps=2)))
        rival = number(fast, 104)
        page = dict(rows=[row()], numbers={"1": number(slow, 100), "2": rival})
        def check(since=day):
            return list(tool.changes(book, page, since))
        self.assertEqual([], check())
        # Give the fast file the separate 28-day turn instead.
        other["file"] = fast
        book["files"][slow]["first_on"].append(dict(machine=machine, processor="gpu", runtime="llama.cpp"))
        line, = check()
        for word in (machine, task, slow, "-> llama.cpp " + fast):
            self.assertIn(word, line)
        self.assertEqual([], check("2026-12-02"))
        page["rows"] = [row(reply="first")]
        self.assertEqual([], check())
        page["rows"] = [row()]
        for change in (dict(checked=None), dict(checked=False), dict(asides=["the reply repeats itself"]),
                       dict(asides=["its own page calls it a test file"]), dict(values=dict(decode_tps=dict(v=103)))):
            page["numbers"]["2"] = dict(rival, **change)
            self.assertEqual([], check(), change)

        # A change of package alone can make the difference in the shared MLX column.
        file = model + "/mlx/gemma-4-e4b-it-4bit"
        page["rows"][0]["cells"] = {"mlx": cell}
        page["numbers"] = {"1": dict(number(file, 100), program="mlx-swift"),
                           "2": dict(number(file, 104), program="mlx-lm")}
        line, = check()
        self.assertIn("mlx-swift " + file, line)
        self.assertIn("-> mlx " + file, line)


if __name__ == "__main__":
    unittest.main()

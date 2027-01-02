"""What a read keeps for its own time is gone after it, and the quick looks before a pattern miss nothing that the pattern finds."""
import sys
import tempfile
import unittest
from importlib import import_module
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[2]), str(Path(__file__).resolve().parents[2] / "scripts")]
from next.read import logs, summary

records, elapsed = (import_module("next.read." + name) for name in ("records", "elapsed"))


class KeptAnswers(unittest.TestCase):
    def test_a_read_puts_every_function_back(self):
        import fastest_forms
        for broken in (False, True):
            before = [dict(vars(m)) for m in (summary.board, fastest_forms, elapsed)]
            try:
                with summary.reading():
                    self.assertIsNot(elapsed.consoles, before[2]["consoles"])
                    if broken:
                        raise OSError
            except OSError:
                pass
            for module, held in zip((summary.board, fastest_forms, elapsed), before):
                self.assertEqual([k for k, v in held.items() if callable(v) and getattr(module, k) is not v], [])

    def test_private_words_in_other_letters(self):
        for text in ("/HOME/a", "\\u\u017fers\\a", "\u017fer\u0131al: 1", "SER\u0130AL no=1", "\u017f/n:", "home/a", "serial", "serial number 5", "/users"):
            self.assertEqual(records.holds_private(text), records.PRIVATE.search(text) is not None, text)

    def test_a_log_outside_the_folder_is_not_read(self):
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder).resolve()
            root = top / "raw"
            (root / "set").mkdir(parents=True)
            for place in (top / "x.log", top / "rawer.log", root / "set/x.log"):
                place.write_text("x")
            self.assertEqual(logs.lies(root, root / "set/a.json", "x.log"), root / "set/x.log")
            for name in ("../../x.log", "../../rawer.log", str(top / "x.log"), str(top / "rawer.log")):
                self.assertIsNone(logs.lies(root, root / "set/a.json", name), name)


if __name__ == "__main__":
    unittest.main()

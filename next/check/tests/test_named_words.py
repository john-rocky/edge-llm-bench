"""Regression tests for which words are said again beside the name of a runtime."""
import unittest
if not __package__:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from next.check import page


class Book:
    def __init__(self, *texts):
        self.words = {str(i): {"text": text} for i, text in enumerate(texts)}

    def lines(self, name):
        assert name == "words"
        return self.words


class NamedWords(unittest.TestCase):
    def test_a_line_with_two_open_places(self):
        b = Book("{runtime}: could be faster, at * (measured at context length *)")
        self.assertTrue(page.repeatable(b, "could be faster, at 260 (measured at context length 2048)"))
        self.assertFalse(page.repeatable(b, "could be slower, at 260 (measured at context length 2048)"))
        self.assertFalse(page.repeatable(b, "could be faster, at 260 (timed with text)"))

    def test_one_open_place_and_none(self):
        b = Book("{runtime}: context *", "{runtime}: answers not checked")
        self.assertTrue(page.repeatable(b, "context 1,056"))
        self.assertTrue(page.repeatable(b, "answers not checked"))
        self.assertFalse(page.repeatable(b, "answers not checked yet"))

    def test_a_sign_alone_and_a_line_without_a_runtime_name_nothing(self):
        b = Book("{runtime}: *", "estimate")
        self.assertFalse(page.repeatable(b, "estimate"))


if __name__ == "__main__":
    unittest.main()

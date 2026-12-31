"""Moving a records folder outside the checkout should preserve its launches and log evidence.

The fixtures include a LiteRT-LM run and an excluded control on the same iPhone.
The Android record stores its reply only in the accompanying log."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from next.read import read

FILES = HERE / "fixtures/elsewhere"


def launches(*without):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp, "somebody")
        shutil.copytree(FILES, root, ignore=shutil.ignore_patterns(*without))
        return {x["records"][0]["source"].split("/")[-1]: x for x in read(root, {})[0] if not x["broken"]}


class Elsewhere(unittest.TestCase):
    def test_a_record_that_nobody_opens_sets_no_limit(self):
        """The longest eligible first step can bound reply speed. An excluded control must not change that bound."""
        details = [{k: v for k, v in x["details"].items() if "reply_" in k} for found in (launches(), launches("controls")) for name, x in found.items() if "native_litert" in name]
        self.assertEqual(len(details), 2)
        self.assertEqual(*details)

    def test_the_log_lies_beside_its_record(self):
        x, = (x for name, x in launches().items() if "DeepSeek" in name)
        self.assertEqual(x["order_facts"]["begins"], "thought")


if __name__ == "__main__":
    unittest.main()

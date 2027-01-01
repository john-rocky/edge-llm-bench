"""The check finds each change to what a number says of another file."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from next.check.tests.test_v5 import Witness, RATE, TOTAL, cell, launch


class Untimed(Witness):
    def test_g_one_missing_one_more_name_ground_and_measure(self):
        self.opt.update(orders=False)
        self.data["forms"] = [dict(id="extra", runtime="ru1", machine="*", processor="*", model="*",
                                   task="*", release="*", file="*", measure=RATE, times=None,
                                   other="name:2", name="a smaller file", says="faster elsewhere")]
        word = dict(text="another public file may decode faster and was not timed in this task: a smaller file",
                    measure=RATE, ground="faster elsewhere")
        self.good(launch(1))

        def words(docs):
            return cell(docs[0])["beside"]["newest"]

        self.assertEqual(cell(self.view)["beside"].get("newest", []), [word])
        self.spoil(lambda d: words(d).pop(), "shows beside")
        self.spoil(lambda d: words(d).append(word), "shows beside")
        for change in (dict(text=word["text"] + "s"), dict(ground="here"), dict(measure=TOTAL)):
            with self.subTest(change=change):
                self.spoil(lambda d: words(d)[0].update(change), "shows beside")


if __name__ == "__main__":
    unittest.main()

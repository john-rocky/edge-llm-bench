"""Check that a superseded run contributes neither timings nor answer checks to the result.

fixtures/put_away = the records of one file of LiteRT-LM on a Mac's GPU: a launch of `native-benchmark-7168x256` (its speeds), the reply to a real text of that length with the
verdict of its check in text_screen.json, and the launch before it, which other programs disturbed and which was made again (`.busy`, no verdict)."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from next.read import read

FILES = HERE / "fixtures/put_away"
OPEN = "answer at this length not checked"


def told(*without):
    """Exclude files with the given suffixes and return warnings and ranking reasons for speed tests, plus launch failures."""
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp, "results/raw")
        shutil.copytree(FILES, raw)
        for f in [f for f in raw.rglob("*") if f.is_file() and f.name.endswith(without or ("-",))]:
            f.rename(f.with_name("put-out.txt"))
        launches = read(Path(tmp), {})[0]
    speeds = [(x["asides"], [e["says"] for e in x.get("for_order") or ()]) for x in launches if x["task"].startswith("native-benchmark-")]
    return speeds, [x["broken"] for x in launches if x["broken"]]


class PutAway(unittest.TestCase):
    def test_the_answer_of_a_launch_that_was_made_again_asks_for_nothing(self):
        speeds, reasons = told()
        self.assertEqual(sum("set this record aside (busy)" in r for r in reasons), 1)        # it is read, and stands with its reason
        self.assertTrue(speeds)
        for words, order in speeds:
            self.assertNotIn(OPEN, words)
            self.assertNotIn(OPEN, order)

    def test_as_without_that_launch(self):
        self.assertEqual(told()[0], told(".busy")[0])

    def test_a_reply_to_a_text_says_when_its_first_text_came(self):
        """The text task supplies first-text timing for prompt speed comparisons. The native benchmark supplies none."""
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copytree(FILES, Path(tmp, "results/raw"))
            launches = [x for x in read(Path(tmp), {})[0] if not x["broken"]]
        texts = {x["task"].split("-")[0]: (x.get("order_facts") or {}).get("first_text") for x in launches}
        self.assertEqual(texts.keys(), {"native", "long"})
        self.assertIsNone(texts["native"])
        self.assertGreater(texts["long"]["tokens"], 5000)
        self.assertGreater(texts["long"]["ms"], 0)

    def test_the_rest_that_a_pass_had(self):
        """Prefer the measured rest to the requested rest. Leave it unknown when both are missing."""
        for told, rest in ((dict(restBeforePassSeconds=90.5, restBeforeSecondPassSeconds=120), 90.5), (dict(restBeforeSecondPassSeconds=120), 120), ({}, None)):
            with self.subTest(told), tempfile.TemporaryDirectory() as tmp:
                shutil.copytree(FILES, Path(tmp, "results/raw"))
                for f in Path(tmp).rglob("*.jsonl*"):
                    records = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
                    for d in records:
                        d["conditions"] = dict({k: v for k, v in d["conditions"].items() if not k.startswith("restBefore")}, **told)
                    f.write_text("".join(json.dumps(d) + "\n" for d in records), encoding="utf-8")
                found = {x["conditions"]["reply"]: x["order_facts"].get("rest") for x in read(Path(tmp), {})[0] if not x["broken"] and x.get("order_facts")}
            self.assertEqual(found, dict(later=rest, first=None))        # nothing rested before a first reply

    def test_how_warm_a_phone_started(self):
        """The records of the same launch as those of an Android phone's processor: the battery at its start, once for a launch. Without it nothing is asked."""
        for degrees, start in ((31.5, [31.5]), (None, None)):
            with self.subTest(degrees), tempfile.TemporaryDirectory() as tmp:
                shutil.copytree(FILES, Path(tmp, "results/raw"))
                for f in Path(tmp).rglob("*.jsonl*"):
                    records = [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]
                    for d in records:
                        d.update(runtime="litert-lm-cpu", device=dict(d["device"], systemName="Android", modelIdentifier="SM-S942Q"))
                        d["conditions"].update(launchID=f.name, batteryTemperatureInitialC=degrees)
                    f.write_text("".join(json.dumps(d) + "\n" for d in records), encoding="utf-8")
                found = [x for x in read(Path(tmp), {})[0] if not x["broken"] and x.get("order_facts")]
            self.assertEqual({x["conditions"]["reply"] for x in found}, {"first", "later"})
            for x in found:
                self.assertEqual((x["order_facts"].get("start_c"), any("warmer" in e for e in x["for_order"])), (start, start is not None), x["id"])
                self.assertEqual([n for n in x["notes"] if "attery" in n], ["Battery at the start: 31.5 °C"] if start else [], x["id"])

    def test_an_answer_that_nobody_checked_is_still_said(self):
        for words, order in told(".busy", "text_screen.json")[0]:
            self.assertIn(OPEN, words)
            self.assertIn(OPEN, order)


if __name__ == "__main__":
    unittest.main()

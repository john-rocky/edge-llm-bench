"""Check which launches count toward execution order, including cache builds that produced no usable speed.

fixtures/sequence = the records of two launches of one set on a phone's GPU: the first of LiteRT-LM, which built its cache, and the next one, of llama.cpp."""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from next.read import read
from next.tests.test_read import modern


def told(root):
    """{runtime or name of the file: (does the launch give a number, its field)}"""
    return {x["runtime"] if "app-path" in x["records"][0]["source"] else x["records"][0]["source"].split("/")[-1]: (x["broken"] is None, x.get("in_sequence")) for x in read(root, {})[0]}


class Sequence(unittest.TestCase):
    def test_a_launch_that_built_its_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp, "results/raw")
            shutil.copytree(HERE / "fixtures/sequence", raw)
            built, = raw.rglob("litert-lm*.json")
            text = json.loads(built.read_text(encoding="utf-8"))
            text["conditions"]["launchFirstEver"] = True            # its own log said so; here the mark of the runner says it
            built.write_text(json.dumps(text), encoding="utf-8")
            self.assertEqual(told(Path(tmp)), {"litert-lm": (False, True), "llama.cpp": (True, None)})
            session = raw / "SESSION.json"
            session.write_text('{"admitted": false, "why": "other programs ran"}', encoding="utf-8")      # The legacy leaderboard excludes rejected sets from both the table and the launch sequence.
            self.assertEqual(told(Path(tmp))["litert-lm"], (False, None))
            session.unlink()
            compare = raw / "compare.json"
            compare.write_text("{}", encoding="utf-8")                  # The legacy leaderboard excludes comparison runs.
            self.assertEqual(told(Path(tmp))["litert-lm"], (False, None))
            compare.unlink()
            self.assertEqual(told(Path(tmp))["litert-lm"], (False, True))
            built.rename(built.with_name(built.name + ".busy"))         # The legacy reader skips files with the .busy suffix.
            self.assertEqual(told(Path(tmp)), {"litert-lm": (False, None), "llama.cpp": (True, None)})

    def test_records_of_the_new_form(self):
        failed = dict(passes=[], broken="The program exited with code 1.")
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp, "results/raw/example")
            folder.mkdir(parents=True)
            for name, more in (("counts", {}), ("failed", failed), ("timeless", dict(failed, start=None))):
                (folder / (name + ".json")).write_text(json.dumps(modern(id="example/" + name, **more)), encoding="utf-8")
            self.assertEqual(told(Path(tmp)), {"counts.json": (True, None), "failed.json": (False, True), "timeless.json": (False, None)})


if __name__ == "__main__":
    unittest.main()

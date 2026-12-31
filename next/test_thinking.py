"""What each model is told about thinking."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

import read_lists
import run
import test_run

DATA = Path(__file__).resolve().with_name("testdata") / "thinking"
LISTS = Path(run.__file__).with_name("lists")
PROGRAM = r'''
import json, sys
text = open(sys.argv[1], encoding="utf-8", newline="").read()
print("A phone can answer without a server, because the whole model runs on its own chip.", flush=True)
print(json.dumps(dict(prompt_tokens=len(text), reply_tokens=20, decode_tps=30.5, ttft_ms=5.5)), flush=True)
'''


def rows(name):
    return [line.split("\t") for line in (DATA / name).read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]


class Thinking(unittest.TestCase):
    setUpClass = classmethod(test_run.Runner.setUpClass.__func__)
    call, single, folder, records = test_run.Runner.call, test_run.Runner.single, test_run.Runner.folder, test_run.Runner.records

    def setUp(self):
        test_run.Runner.setUp(self)
        program = self.root / "program.py"
        program.write_text(PROGRAM, encoding="utf-8")
        reads = {"reply": r"\A(.*)\n\{", **{k: {"json": k} for k in ("prompt_tokens", "reply_tokens", "decode_tps", "ttft_ms")}}
        common = dict(kinds=["example"], reads=reads, programs={self.platform: {"program": str(program)}}, processors={"cpu": []})
        start, words = [sys.executable, "-B", "{program}"], {"thinking": ["--thinking", "{value}"]}
        self.book["runtimes"].clear()
        for name, place, settings in (("told", "{prompt_file}", words), ("other", "{prompt_file}", words), ("bare", "{chat_file}", {}), ("silent", "{prompt_file}", {})):
            self.book["runtimes"][name] = dict(common, id=name, label=name, run=start + [place], settings=settings)
        self.book["facts"]["thinking"] = {"id": "thinking", "label": "Thinking", "words": "with thinking", "usual": None, "apart": False}
        models = [json.loads(line) for line in (DATA / "models.jsonl").read_text(encoding="utf-8").splitlines()]
        self.book["models"] = {m["id"]: m for m in models}

    def one(self, model, engine, *args, code=0):
        self.files["4"]["model"] = model
        said = self.single("--runtime", engine, "--name", f"set {len(list(self.results.glob('*')))}", *args, code=code)
        return (self.records()[0] if not code else None), said

    def test_the_line_of_the_model_decides(self):
        """What each engine is told, what its record says, and which text an engine without a template of its own gets."""
        for model, asked, engine, told, form in rows("told.tsv"):
            with self.subTest(model, asked=asked, engine=engine):
                args = () if asked == "-" else ("--fact", "thinking=" + asked)
                if form in ("!", "refused"):
                    said = self.one(model, engine, *args, code=2)[1]
                    self.assertIn(f"nobody says whether {model} thinks by itself" if form == "!" else f"{engine} has no setting for thinking", said)
                    self.assertEqual(form == "!", '"thinking": {"itself":' in said, said)
                    continue
                record, _ = self.one(model, engine, *args)
                command, conditions, notes = record["command"], record["conditions"], " ".join(record["notes"])
                if engine in ("told", "other"):
                    self.assertEqual([told] if told != "-" else [], [b for a, b in zip(command, command[1:]) if a == "--thinking"])
                self.assertEqual(told, json.dumps(conditions["thinking"]) if "thinking" in conditions else "-")
                self.assertEqual(form == "note", 'The list of models says "thinking": true, and this program has no words for it' in notes, notes)
                if form in ("plain", "thinking", "one"):
                    chat = self.book["models"][model]["chat"]
                    text = (chat if form == "one" else chat[form]).replace("{prompt}", self.prompt.read_bytes().decode("utf-8"))
                    self.assertEqual("sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest(), record["way"]["chat_mark"])

    def test_an_engine_with_words_for_one_value(self):
        """Its switch says the other value by saying nothing. That is so where the model does it by itself, or where the entry says it with an empty "off"; else it is
        an engine without words."""
        self.book["models"].update({key: {"id": key, "label": key, "thinking": line} for key, line in (
            ("thinks", {"itself": True, "say": False}), ("does not", {"itself": False, "say": False}), ("nobody looked", {"say": False}))})
        for words in (["--think"], {"on": ["--think"], "off": []}, {"true": ["--think"]}):
            self.book["runtimes"]["told"]["settings"]["thinking"] = words
            for model in ("thinks", "does not", "nobody looked"):
                known = "off" in words or words == ["--think"] and model == "does not"
                with self.subTest(model, words=words):
                    record, _ = self.one(model, "told")
                    self.assertNotIn("--think", record["command"])
                    self.assertEqual({"thinking": False} if known else {}, {k: v for k, v in record["conditions"].items() if k == "thinking"})
                    self.assertEqual(not known, 'The list of models says "thinking": false, and this program has no words for it.' in record["notes"])
                    said = self.one(model, "told", "--fact", "thinking=false", code=0 if known else 2)[1]
                    self.assertEqual(not known, "told has no words for thinking=false. Remove --fact thinking=false" in said, said)
                    record, _ = self.one(model, "told", "--fact", "thinking=true")
                    self.assertEqual((True, True), (record["conditions"]["thinking"], "--think" in record["command"]))

    def test_the_line(self):
        """true or false for every engine, or an object of engines. A line with anything else is not there, and it is named."""
        for value, says in (({"itself": True}, None), ({"say": False}, None), ({"itself": True, "say": False}, None), ({"itself": False, "say": {"llama.cpp": False}}, None),
                            ({}, "thinking"), (True, "thinking"), ({"say": "off"}, "say"), ({"say": {}}, "say"), ({"say": {"llama.cpp": "off"}}, "llama.cpp"),
                            ({"itself": None}, "itself"), ({"itself": {"llama.cpp": True}}, "itself"), ({"told": True}, "told")):
            with self.subTest(value=value):
                folder = self.root / "lists"
                folder.mkdir(exist_ok=True)
                (folder / "models.jsonl").write_text(json.dumps(dict(id="m", label="M", thinking=value)) + "\n", encoding="utf-8")
                lists = self.read_folder(folder, broken="keep")
                self.assertEqual(says is None, "m" in lists["models"], lists.faults)
                self.assertEqual(says is None, not lists.faults, lists.faults)
                self.assertIn(says or "", "\n".join(lists.faults))
                self.assertFalse(lists.notes)

    def test_add_writes_the_line(self):
        """What add.py model writes for its options, read back from the file. A second call changes only what it names."""
        mine, script = self.root / "own/lists", Path(run.__file__).with_name("add.py")
        def add(*options):
            done = subprocess.run([sys.executable, "-B", str(script), "model", "example-2b", "--label", "Example 2B", *options], cwd=self.root, encoding="utf-8",
                                  env=dict(os.environ, BENCH_MINE=str(mine), PYTHONUTF8="1"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            return done.returncode, done.stdout
        def written():
            lines = (mine / "models.jsonl").read_text(encoding="utf-8").splitlines()
            return {m["id"]: m for m in map(json.loads, filter(str.strip, lines))}["example-2b"]
        rows_of = [line.split("\t") for line in (DATA / "add.tsv").read_text(encoding="utf-8").splitlines() if line and not line.startswith("#")]
        for options, stands in rows_of:
            with self.subTest(options):
                shutil.rmtree(mine, ignore_errors=True)
                code, said = add(*(options.split() if options != "-" else ()))
                if stands.startswith("refused: "):
                    self.assertEqual((2, True), (code, stands[9:] in said), said[-400:])
                    self.assertFalse((mine / "models.jsonl").exists())
                    continue
                self.assertEqual(0, code, said[-400:])
                self.assertEqual(None if stands == "-" else json.loads(stands), written().get("thinking"))
                self.assertFalse(self.read_folder(mine, broken="keep").faults)
        with self.subTest("a second call"):
            shutil.rmtree(mine, ignore_errors=True)
            self.assertEqual([0, 0], [add("--thinks", "on")[0], add("--say", "off")[0]])
            self.assertEqual({"itself": True, "say": False}, written().get("thinking"))
            self.assertEqual(0, add()[0])
            self.assertEqual({"itself": True, "say": False}, written().get("thinking"))

    def test_a_file_that_asks_for_it(self):
        """The line of a file asks as a command does, so an engine without words for it refuses it too."""
        self.files["4"]["facts"]["thinking"] = False
        record, _ = self.one("thinks-told-nothing", "told")
        self.assertEqual((False, True), (record["conditions"]["thinking"], "--thinking" in record["command"]))
        self.assertIn("silent has no setting for thinking. The line of 4 asks for it", self.one("thinks-told-nothing", "silent", code=2)[1])

    def test_a_name_that_no_list_has(self):
        """A slip in the name of a runtime would tell it nothing, so the reader names it."""
        folder = self.root / "lists"
        folder.mkdir()
        (folder / "models.jsonl").write_text(json.dumps(dict(id="m", label="M", thinking={"say": {"lama.cpp": False}})) + "\n", encoding="utf-8")
        (folder / "runtimes.jsonl").write_text(json.dumps(dict(id="llama.cpp", label="llama.cpp", kinds=["gguf"], runner="matrix")) + "\n", encoding="utf-8")
        lists = self.read_folder(folder)
        self.assertEqual(([], ["m"]), (lists.faults, list(lists["models"])))
        self.assertTrue(any("tells 'lama.cpp' something, and no list has this runtime" in note for note in lists.notes), lists.notes)

    def test_what_the_list_says(self):
        """Compare the model list with testdata/thinking/today.tsv, which records defaults and runtime overrides from the fairness rules and Android runner."""
        models = self.read_folder(LISTS)["models"]
        told = {name: (itself, say) for name, itself, say in rows("today.tsv")}
        found = {name: tuple(json.dumps(m["thinking"][k]) if k in m["thinking"] else "-" for k in ("itself", "say")) for name, m in models.items() if "thinking" in m}
        self.assertEqual(told, found)


if __name__ == "__main__":
    unittest.main()

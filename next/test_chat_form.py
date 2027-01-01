"""Test the chat template with python3 -B next/test_chat_form.py from the repository root.
To test another checkout, pass its root as the first argument."""
import hashlib
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

if len(sys.argv) > 1 and Path(sys.argv[1], "next/run.py").is_file():
    sys.path.insert(0, str(Path(sys.argv.pop(1)).resolve() / "next"))

import engines
import run
import test_run

PLAIN, THINKING = "<user>{prompt}<reply><think></think>", "<user>{prompt}<reply>"
PROGRAM = r'''
import argparse, json, sys
from pathlib import Path
p = argparse.ArgumentParser()
for name in "-m", "-f": p.add_argument(name)
p.add_argument("-n", type=int)
text = Path(p.parse_args().f).read_bytes().decode("utf-8")
sys.stdout.reconfigure(encoding="utf-8", newline="")
print(text + ("" if text.endswith(">") else "?") + "A phone can answer without a server, because the whole model runs on its own chip.", flush=True)
print(json.dumps(dict(prompt_tokens=len(text), reply_tokens=20, decode_tps=30.5, ttft_ms=5.5)), flush=True)
'''


def mark(text):
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


class Chat(unittest.TestCase):
    setUpClass = classmethod(test_run.Runner.setUpClass.__func__)
    call, single, plan_only = test_run.Runner.call, test_run.Runner.single, test_run.Runner.plan_only
    folder, records, events = test_run.Runner.folder, test_run.Runner.records, test_run.Runner.events

    def setUp(self):
        test_run.Runner.setUp(self)
        program = self.root / "bare.py"
        program.write_text(PROGRAM, encoding="utf-8")
        self.engine.update(run=[sys.executable, "-B", "{program}", "-m", "{file}", "-f", "{chat_file}", "-n", "{tokens}"], processors={"cpu": []}, settings={},
                           programs={self.platform: {"program": str(program)}},
                           reads={"reply": "\\A{chat}(.*)\\n\\{\"prompt_tokens\": ", **{k: {"json": k} for k in ("prompt_tokens", "reply_tokens", "decode_tps", "ttft_ms")}})
        self.book["facts"]["thinking"] = {"id": "thinking", "label": "Thinking", "words": {"true": "with thinking", "false": "without thinking"}, "usual": None, "apart": False}
        self.model = {"id": "example-2b", "label": "Example 2B"}
        self.book["models"] = {"example-2b": self.model}
        self.model.update(chat={"plain": PLAIN, "thinking": THINKING}, thinking={"itself": False})

    def one(self, *args, code=0):
        said = self.single("--name", f"set {len(list(self.results.glob('*')))}", *args, code=code)
        return (self.records()[0] if not code else None), said

    def question(self):
        return self.prompt.read_bytes().decode("utf-8")

    def test_the_condition_chooses_the_form(self):
        """Without a word the form of what the model does by itself, and no condition. What the program reads, what it counts and what the record says agree."""
        for args, itself, value, form in (((), False, None, PLAIN), ((), True, None, THINKING), (("--fact", "thinking=true"), False, True, THINKING),
                                          (("--fact", "thinking=false"), True, False, PLAIN)):
            with self.subTest(args, itself=itself):
                self.model["thinking"] = {"itself": itself}
                record, _ = self.one(*args)
                formed = form.replace("{prompt}", self.question())
                self.assertEqual((value, None), (record["conditions"].get("thinking"), record["broken"]))
                self.assertEqual(len(formed), record["passes"][0]["prompt_tokens"])
                self.assertEqual("A phone can answer without a server, because the whole model runs on its own chip.", record["reply"].strip())
                self.assertEqual((mark(self.question()), mark(formed)), (record["prompt_mark"], record["way"]["chat_mark"]))

    def test_a_model_with_one_form(self):
        """Nobody can say more or less thinking to it, so the record does not speak of it."""
        self.model["chat"] = THINKING
        record, _ = self.one()
        self.assertNotIn("thinking", record["conditions"])
        self.assertIn("one chat form", self.one("--fact", "thinking=true", code=2)[1])

    def test_a_model_without_the_form(self):
        """Told before anything starts, with the line to change. The other engines of the run are measured."""
        self.model["chat"] = {"thinking": THINKING}
        self.assertIn('Add "plain" to its "chat"', self.one(code=2)[1])
        del self.model["chat"]
        self.assertIn('Add "chat"', self.one(code=2)[1])
        self.book["runtimes"]["own-form"] = dict(self.engine, id="own-form", run=[w.replace("{chat_file}", "{prompt_file}") for w in self.engine["run"]],
                                                 reads=dict(self.engine["reads"], reply="\\?(.*)\\n\\{"))
        self.one()
        self.assertEqual(["own-form"], [record["runtime"] for record in self.records()])

    def test_the_question_stands_as_it_is(self):
        """Braces, a dollar and a backslash in it are letters."""
        question = r"What is {prompt}, {chat} or \1 worth in $?"
        self.prompt.write_text(question, encoding="utf-8")
        record, _ = self.one("--task", "chat")
        self.assertEqual(len(PLAIN) - len("{prompt}") + len(question), record["passes"][0]["prompt_tokens"])

    def test_the_plan_carries_the_form(self):
        """So that the rest of a set can be measured where the lists have changed since."""
        doc = json.loads(self.plan_only())
        self.assertEqual({"plain": PLAIN, "thinking": THINKING}, doc["lines"]["models"][self.model["id"]]["chat"])

    def test_the_line(self):
        whole = dict(id="m", label="M")
        for chat, says in (({"plain": PLAIN, "thinking": THINKING}, None), (THINKING, None), ({"plain": PLAIN}, None), ("no place", "{prompt}"), ("{prompt} {prompt}", "{prompt}"),
                           ({}, "chat"), ({"fast": PLAIN}, "fast"), (["{prompt}"], "chat"), ({"plain": "no place"}, "{prompt}"),
                           ({"thinking": THINKING}, None), ({"plain": PLAIN, "thinking": 1}, "{prompt}"), (None, "chat"), (4, "chat")):
            with self.subTest(chat=chat):
                folder = self.root / "lists"
                folder.mkdir(exist_ok=True)
                (folder / "models.jsonl").write_text(json.dumps(dict(whole, chat=chat)) + "\n", encoding="utf-8")
                lists = self.read_folder(folder, broken="keep")
                self.assertEqual(says is None, "m" in lists["models"] and not lists.faults, lists.faults)
                self.assertIn(says or "", "\n".join(lists.faults))
                self.assertFalse(lists.notes)
                if says:
                    self.assertNotIn("m", lists["models"])
                    self.assertIn("models.jsonl:1:", lists.faults[0])

    def test_the_words_of_a_command(self):
        whole = dict(self.engine, run=["{program}", "{chat_file}", "{chat}"])
        self.assertEqual([], engines.faults_of(whole, "entry"))

    def test_refused_before_lookup_or_download(self):
        self.engine["version"] = dict(run=["{program}", "--version"], read="version (.*)")
        self.files["4"]["from"] = "hf:org/model/file"
        nobody = 'nobody says whether example-2b thinks by itself. Add "thinking": {"itself": true} or false to its line, or --fact thinking=false'
        for form, args, why in (
            ({"plain": PLAIN, "thinking": THINKING}, [], nobody),
            ({"thinking": THINKING}, [], 'example-2b has no chat form for thinking=false. Add "plain" to its "chat"'),
            ({"plain": PLAIN}, ["--fact", "thinking=true"], 'example-2b has no chat form for thinking=true. Add "thinking" to its "chat"'),
            (PLAIN, ["--fact", "thinking=false"], 'example-2b has one chat form. Remove --fact thinking=false'),
            (PLAIN, ["--fact", "thinking=true"], 'example-2b has one chat form. Remove --fact thinking=true'),
            (None, [], 'example-engine reads bare text, and example-2b has no chat form. Add "chat" with {prompt} where the question goes'),
        ):
            with self.subTest(why):
                self.model["thinking"] = {"say": {"another-engine": True}} if why == nobody else {"itself": False}
                if form:
                    self.model["chat"] = form
                else:
                    del self.model["chat"]
                with patch.object(run.releases, "known", side_effect=AssertionError), patch.object(run.fetch, "fetch", side_effect=AssertionError), \
                        patch.object(run.Here, "start", side_effect=AssertionError):
                    self.assertIn("models.jsonl:7: " + why, self.single(*args, code=2))
                self.assertFalse(self.results.exists())

    def test_only_the_build_that_can_run_is_asked(self):
        spec = self.engine["programs"][self.platform]
        spec.update(archive="example-{release}.zip", program="engine.py", build="plain", builds={"other": dict(run=["{program}", "{prompt}"], reads=test_run.READS)})
        self.engine["releases"] = "github:example/example-engine"
        del self.model["chat"]
        there = dict(needed=Mock(return_value={}), fetch=Mock(return_value=self.root), program_of=Mock(return_value=test_run.ENGINE), mark=Mock(return_value="sha256:" + "0" * 64))
        with patch.multiple(run.releases, **there), patch.object(run.releases, "known", return_value=[run.releases.describe("v1")]) as lookup, \
                patch.object(run.Here, "start", return_value=test_run.output()) as start:
            record, said = self.one()
        self.assertIn('models.jsonl:7: example-engine reads bare text', said)
        self.assertEqual({"other"}, lookup.call_args.args[-1])
        self.assertEqual("other", record["settings"]["build"])
        self.assertNotIn("chat_mark", record["way"])
        start.assert_called_once()

    def test_only_the_build_that_can_run_tells_its_version(self):
        """Two programs of this computer: the one that needs a form that the model lacks is not even started for its version."""
        asked = []
        names = {name: str(Path(self.root, name).resolve()) for name in ("plain.py", "other.py")}
        for place in names.values():
            Path(place).write_text("", encoding="utf-8")
        spec = self.engine["programs"][self.platform]
        spec.update(program=names["plain.py"], build="plain", builds={"other": dict(program=names["other.py"], run=["{program}", "{prompt}"], reads=test_run.READS)})
        self.engine["version"] = dict(run=["{program}", "--version"], read="version (.*)")
        del self.model["chat"]
        def known(entry, *more):
            asked.append(entry["programs"][self.platform]["program"])
            return [run.releases.describe("v1")]
        with patch.object(run.releases, "known", side_effect=known), patch.object(run.Here, "start", return_value=test_run.output()):
            self.one()
        self.assertEqual([names["other.py"]], asked)

    def test_a_missing_form_skips_just_its_file(self):
        self.files["8"].update(model="example-4b", **{"from": "hf:org/model/file"})
        self.book["models"]["example-4b"] = dict(id="example-4b", chat={"thinking": THINKING}, thinking={"itself": False})
        with patch.object(run.fetch, "fetch", wraps=run.fetch.fetch) as get:
            self.call("--launches", "1")
        self.assertEqual(["4"], [c.args[0]["id"] for c in get.call_args_list])
        self.assertIn('example-4b has no chat form for thinking=false. Add "plain"', self.err)
        self.assertEqual(["example-2b"], [r["model"] for r in self.records()])

    def test_dry_run_and_switches(self):
        self.engine["run"] = ["{program}", "{file}"]
        self.engine["processors"] = dict(cpu=["--text={chat}"], gpu=[])
        self.engine["settings"] = dict(cache=["--cache={value}", "{chat_file}"])
        self.single("--dry-run", "--fact", "cache=1")
        words = json.loads(self.out.splitlines()[0])
        self.assertEqual(["--text=" + PLAIN.replace("{prompt}", self.question()), "--cache=1"], words[-3:-1])
        self.assertTrue(words[-1].endswith(".txt"))
        del self.model["chat"]
        lines = json.loads(self.call("--file", "4", "--processor", "gpu", "--plan-only"))["lines"]
        self.assertEqual({"example-2b": {"thinking": {"itself": False}}}, lines["models"])
        self.assertIn("has no chat form", self.call("--processor", "gpu", "--fact", "cache=1", "--dry-run", code=2))

    def test_what_the_list_says_and_explicit_false(self):
        self.model.update(chat={"thinking": THINKING}, thinking={"say": True})
        self.assertIs(True, self.one()[0]["conditions"]["thinking"])
        self.model["chat"] = {"plain": PLAIN}
        self.assertIs(False, self.one("--fact", "thinking=false")[0]["conditions"]["thinking"])
        del self.model["thinking"]
        self.assertNotIn("thinking", self.one()[0]["conditions"])       # the only form it has, and nothing was asked

    def test_two_engines_one_question(self):
        question = "<user>é $" + r"\1{chat}{prompt}{value}.*?" + "\n</user>\r\n"
        self.prompt.write_bytes(question.encode())
        self.model["chat"] = r"[$\1] {prompt}  {chat}" + "\n"
        formed = self.model["chat"].replace("{prompt}", question)
        self.engine.update(run=["{program}", "--text={chat}", "{prompt}"], reads=test_run.READS)
        self.book["runtimes"]["own-form"] = dict(self.engine, id="own-form", run=["{program}", "{prompt}"])
        with patch.object(run.Here, "start", return_value=test_run.output()) as start:
            self.single()
        self.assertEqual([["--text=" + formed, question], [question]], [c.args[0][1:] for c in start.call_args_list])
        chat, bare = self.records()
        self.assertEqual([mark(question)] * 2, [chat["prompt_mark"], bare["prompt_mark"]])
        self.assertEqual(mark(formed), chat["way"]["chat_mark"])
        self.assertNotIn("chat_mark", bare["way"])
        self.assertNotIn("thinking", bare["conditions"])

    def test_saved_and_older_plans(self):
        self.model["chat"]["thinking"] = str(self.root) + THINKING
        formed = self.model["chat"]["thinking"].replace("{prompt}", self.question())
        with patch.object(run.Here, "start", side_effect=KeyboardInterrupt):
            self.single("--fact", "thinking=true", code=130)
        folder = self.folder()
        self.model["chat"] = "different {prompt}"
        self.engine["run"] = ["{program}", "{prompt}"]
        for option, path in (("--again", folder), ("--plan", folder / "plan.json")):
            self.call(option, str(path))
            record, = self.records()
            self.assertEqual((True, mark(formed)), (record["conditions"]["thinking"], record["way"]["chat_mark"]))
        self.engine["reads"] = test_run.READS
        old = json.loads(self.plan_only())
        self.assertEqual({"example-2b": {"thinking": {"itself": False}}}, old["lines"].pop("models"))      # an older one has no lines of models
        path = self.root / "old.json"
        path.write_text(json.dumps(old), encoding="utf-8")
        with patch.object(run.Here, "start", return_value=test_run.output()):
            self.call("--plan", str(path))
        self.assertNotIn("chat_mark", self.records()[0]["way"])

    def test_phone_keeps_questions_and_forms_apart(self):
        other = self.root / "other.txt"
        other.write_bytes(b"Another question\n")
        self.book["tasks"]["other"] = dict(id="other", prompt=other.name)
        self.book["models"]["example-4b"] = dict(id="example-4b", chat=THINKING)
        self.files["8"]["model"] = "example-4b"
        phone = Mock()
        place = phone.Phone.return_value
        place.platform = "android-arm64"
        place.facts.return_value = test_run.FACTS
        place.state.return_value = {}
        place.apart.side_effect = lambda path, program, prepares: path
        place.start.return_value = test_run.output()
        self.engine["programs"][place.platform] = self.engine["programs"][self.platform]
        self.engine.update(reads=test_run.READS, run=["{program}", "{prompt_file}", "{chat_file}"])
        sent = {}

        def put(path):
            name = "/data/" + path.name
            if path.suffix == ".txt":
                sent[name] = path.read_bytes()
            return name

        place.put.side_effect = put
        with patch.dict(sys.modules, phone=phone):
            self.call("--on", "EXAMPLE001", "--launches", "1", "--rest", "0")
        names = [c.args[0][-1] for c in place.start.call_args_list]
        self.assertEqual(4, len(set(names)))
        self.assertEqual(6, len(sent))
        for call, record in zip(place.start.call_args_list, self.records()):
            _, prompt, chat = call.args[0]
            text = self.question() if record["task"] == "chat" else "Another question\n"
            form = PLAIN if record["model"] == self.model["id"] else THINKING
            self.assertEqual((text.encode(), form.replace("{prompt}", text).encode()), (sent[prompt], sent[chat]))
            self.assertEqual(mark(sent[chat].decode()), record["way"]["chat_mark"])

    def test_several_replies(self):
        self.engine["replies"] = dict(add=["--count", "{value}"], each="^reply [0-9]+$", anew="new conversation")
        formed = PLAIN.replace("{prompt}", self.question())
        text = "".join(f'reply {n}\n{formed}Answer {n}\n{{"prompt_tokens": 31, "reply_tokens": 2, "decode_tps": 5}}\n' for n in (1, 2))
        with patch.object(run.Here, "start", return_value=test_run.output(reply=text)) as start:
            record, _ = self.one("--replies", "2")
        start.assert_called_once()
        self.assertEqual(["Answer 1", "Answer 2"], [p["reply"] for p in record["passes"]])
        self.assertEqual([31, 31], [p["prompt_tokens"] for p in record["passes"]])


class Echo(unittest.TestCase):
    def setUp(self):
        self.here = Path(__file__).parent
        self.entry = json.loads((self.here / "lists/runtimes/executorch.json").read_bytes())

    def test_shipped_forms_and_outputs(self):
        models = [json.loads(line) for line in (self.here / "lists/models.jsonl").read_bytes().splitlines() if b'"chat"' in line]
        question = "Explain what on-device AI means in simple terms."
        qwen = "<|im_start|>user\n{prompt}<|im_end|>\n<|im_start|>assistant\n"
        gemma = "<|turn>user\n{prompt}<turn|>\n<|turn>model\n"
        for model in models:
            if model["id"] == "gemma-4-e2b-it":
                self.assertEqual(dict(plain="<bos>" + gemma, thinking="<bos><|turn>system\n<|think|>\n<turn|>\n" + gemma), model["chat"])
            else:
                self.assertEqual(dict(plain=qwen + "<think>\n\n</think>\n\n", thinking=qwen), model["chat"])
        self.assertEqual({"qwen3-0.6b", "qwen3-1.7b", "qwen3-4b", "gemma-4-e2b-it"}, {m["id"] for m in models})
        self.assertIn("{chat_file}", self.entry["run"])
        self.assertEqual("sha256:870aafb98e570e8fa1343ec051180237f4587233f49c0cc1391724e086d42d50", mark(question))
        self.assertEqual("sha256:55855e89ef4c3e2b35bbd8d295e774f84e36d157f190078faa59ca45af5abf31",
                         mark(models[0]["chat"]["plain"].replace("{prompt}", question)))
        formed = qwen.replace("{prompt}", question)
        for name, echo, tokens in (("raw", question, 11), ("formed", formed, 19)):
            out = (self.here / f"testdata/chat-form/{name}-question.out.txt").read_bytes()
            _, counts, reply, _ = engines.reads(self.entry, out, b"", question, echo)
            self.assertEqual(tokens, counts["prompt_tokens"])
            self.assertEqual(out.decode().split("\nPyTorchObserver ")[0], echo + reply)
            self.assertEqual(reply.strip().encode(), out[slice(*engines.where(self.entry, out, b"", question, echo))])
            self.assertEqual("", engines.reads(self.entry, out, b"", question, echo + "!")[2])

    def test_clock_starts_after_echo_even_if_answer_repeats_it(self):
        question = r"é ? {chat} {prompt} \1 $.*"
        formed = "User  " + question + "\nAnswer\n"
        end = b'\r\nPyTorchObserver {"generated_tokens":2}'
        out = (formed + question).encode() + end
        done = test_run.output()._replace(out=out, pieces=[(len(formed.encode()), 1.1), (2, 2), (len(question.encode()) - 2 + len(end), 4)])
        record = run.measure(self.entry, "cpu", done, 32, [], False, question=question, chat=formed)
        self.assertEqual(question, record["reply"])
        self.assertEqual(1000, record["passes"][0]["values"]["start_to_reply_ms"]["v"])
        for wrong in (formed.replace("\n", " "), formed.replace("  ", " "), formed.replace("?", ".")):
            self.assertEqual("", engines.reads(self.entry, out, b"", question, wrong)[2])


if __name__ == "__main__":
    unittest.main()

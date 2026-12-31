"""Run with python3 -B next/tools/test_chat_forms.py."""
import io
from importlib.util import find_spec
import json
from contextlib import redirect_stderr
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chat_forms as tool

TEMPLATE = """{{ bos_token }}{{ messages[0].role }}: {{ messages[0].content }}
{% if add_generation_prompt %}reply{% if enable_thinking %}...{% endif %}{% endif %}"""
CONFIG = dict(bos_token={"content": "<bos>"}, chat_template=TEMPLATE)


class Forms(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.models = self.root / "models.jsonl"
        self.original = b'# unchanged\r\n{"id":"m","label":"Example 2B","base":"org/model"}\r\n\n{"id": "other"}'
        self.models.write_bytes(self.original)

    def call(self, *args, code=0):
        with patch.object(tool, "MODELS", self.models), redirect_stderr(io.StringIO()) as err:
            self.assertEqual(code, tool.main(args), err.getvalue())
        return err.getvalue()

    def test_missing_dependency(self):
        with patch.dict(sys.modules, {"jinja2": None}):
            self.assertIn("chat_forms.py:1: missing Jinja. Run python3 -m pip install jinja2", self.call("m", code=2))

    def test_sources(self):
        for other in (b"new template", None):
            absent = ValueError("file returned HTTP 404. Check the address and retry.")
            with patch.object(tool.fetch, "look", side_effect=[json.dumps(CONFIG).encode(), other or absent]) as look:
                self.assertEqual((other.decode() if other else TEMPLATE, CONFIG), tool.source("org/model", None))
                self.assertEqual([f"{tool.fetch.HUB}/org/model/resolve/main/{file}" for file in ("tokenizer_config.json", "chat_template.jinja")],
                                 [call.args[0] for call in look.call_args_list])

    def test_render(self):
        calls = []
        class Template:
            def render(self, **args):
                calls.append(args)
                return "<bos>{prompt}" + ("..." if args.get("enable_thinking", by_itself) else "")
        env = Mock()
        env.from_string.return_value = Template()
        # The first token of the text is a part of the form: a program that reads bare text adds none.
        for config, by_itself in ((CONFIG, False), (dict(CONFIG, add_bos_token=True), True)):
            calls.clear()
            self.assertEqual((dict(plain="<bos>{prompt}", thinking="<bos>{prompt}..."), by_itself), tool.render(env, TEMPLATE, config))
        self.assertNotIn("enable_thinking", calls.pop())
        for thinking, args in enumerate(calls):
            self.assertEqual([dict(role="user", content="{prompt}")], args["messages"])
            self.assertIs(args["enable_thinking"], bool(thinking))
            self.assertTrue(args["add_generation_prompt"])
            self.assertEqual("<bos>", args["bos_token"])

    @unittest.skipUnless(find_spec("jinja2"), "needs jinja2")
    def test_command(self):
        local = self.root / "org_model"
        local.mkdir()
        (local / "tokenizer_config.json").write_text(json.dumps(CONFIG), encoding="utf-8")
        args = ("m", "--from", str(self.root))
        with patch.object(tool.fetch, "look", side_effect=AssertionError):
            self.assertIn("models.jsonl:2: m chat differs. Run python3 next/tools/chat_forms.py m", self.call(*args, "--check", code=1))
            self.assertEqual(self.original, self.models.read_bytes())
            self.call(*args)
            self.call(*args, "--check")
            forms = {"plain": "<bos>user: {prompt}\nreply", "thinking": "<bos>user: {prompt}\nreply..."}
            field = b',"chat":' + json.dumps(forms, separators=(",", ":")).encode() + b',"thinking":{"itself":false}'
            self.assertEqual(self.original.replace(b'}\r\n', field + b'}\r\n'), self.models.read_bytes())
            template = local / "chat_template.jinja"
            template.write_text("{{ messages[0].content }}!", encoding="utf-8")
            self.call(*args, "--check", code=1)
            self.call(*args)
            self.assertEqual("{prompt}!", json.loads(self.models.read_bytes().splitlines()[1])["chat"])
            template.write_text("no place for it", encoding="utf-8")
            self.assertIn("models.jsonl:2: invalid chat. Put {prompt} exactly once in each text. Check the model", self.call(*args, code=2))
            template.unlink()
            (local / "tokenizer_config.json").unlink()
            self.assertIn("models.jsonl:2: org/model has no chat template", self.call(*args, code=2))


if __name__ == "__main__":
    unittest.main()

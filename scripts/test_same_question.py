"""Prompt counts for the same task across file formats and runtimes."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

import same_question


class TheCount(unittest.TestCase):

    def record(self, model, task, tokens, version=None):
        return {"model": {"id": model}, "task": task, "conditions": {"promptVersion": version} if version else None,
                "metrics": {} if tokens is None else {"promptTokenCount": tokens}}

    def test_it_finds_the_unlike_questions(self):
        long, new = "long-context-1024-gen256", "noref-2026-10-19"
        for model, task, tokens, version, wrong in (
                ("litert-community/gemma-4-E2B-it-litert-lm", "short-chat", 20, None, None),
                ("mlx-community/gemma-4-e2b-it-4bit", "short-chat", 21, None, "21 tokens, expected 20"),
                ("mlx-community/gemma-4-e2b-it-4bit", long, 1124, new, "1,124 tokens, expected 1,123"),
                ("litert-community/Qwen3.8-27B/Qwen3.8-27B_wi4b32_32k", "short-chat", 21, None, "21 tokens, expected 63"),
                ("mlx-community/Qwen3.8-27B-4bit", "short-chat", 63, None, None),
                ("openbmb/MiniCPM5-2B-GGUF/Q8_0", long, 1619, new, "1,619 tokens, expected 1,621"),
                ("litert-community/MiniCPM5-2B/MiniCPM5-2B_int8_v0200", long, 1623, new, "1,623 tokens, expected 1,621"),
                ("litert-community/Qwen3.5-9B/int8", long, 1359, new, "1,359 tokens, expected 1,357"),
                ("litert-community/Qwen3.5-4B-3D-Coder/x_ekv16384", long, 1359, new, None),
                ("unsloth/Qwen3-0.6B-GGUF/Q4_K_M", "short-chat", None, None, "no count of the prompt (expected 19)"),
                ("unsloth/Qwen3-0.6B-GGUF/Q4_K_M", long, 1338, None, None),  # the text before 2026-10-19: not in the table
                ("somebody/Another-1B", "short-chat", 12, None, None)):
            self.assertEqual(same_question.check(self.record(model, task, tokens, version)), wrong, (model, task))

    def test_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = dict(self.record("unsloth/Qwen3-0.6B-GGUF", "short-chat", 19), runtime="llama.cpp")
            (root / "answer.json").write_text(json.dumps(record))
            (root / "SESSION.json").write_text('{"model": "a label", "task": "short-chat"}')
            with redirect_stdout(io.StringIO()):
                self.assertEqual(same_question.main([root]), 0)
            record["metrics"] = {}
            (root / "answers.jsonl").write_text((json.dumps(record) + "\n") * 2)
            (root / "log.json").write_text("unfinished")
            with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
                self.assertEqual(same_question.main([root]), 1)
            self.assertIn("log.json", err.getvalue())
            self.assertIn("no count of the prompt (expected 19)", out.getvalue())
            self.assertIn("3 records read, 2", out.getvalue())


if __name__ == "__main__":
    unittest.main()

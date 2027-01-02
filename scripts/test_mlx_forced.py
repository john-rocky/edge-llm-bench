#!/usr/bin/env python3
"""Run mlx_forced.py with the stand-in MLX packages from the Mac driver tests."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from test_mlxlm_mac import MODEL, REV, entry, fake_venv, hf_snapshot, stage_repo


FORCED = '''
from itertools import islice
import json

_load, _generate = load, stream_generate
run = 0

def log(call):
    with open(os.environ["CALLS"], "a") as out:
        print(json.dumps(call), file=out)

def load(path):
    log({"load": path})
    return _load(path)

def stream_generate(model, tokenizer, prompt, *, prompt_progress_callback, **options):
    global run
    run += 1
    log(dict(options, _eos_token_ids=sorted(tokenizer.eos_token_ids),
             HF_HUB_OFFLINE=os.getenv("HF_HUB_OFFLINE"), TRANSFORMERS_OFFLINE=os.getenv("TRANSFORMERS_OFFLINE")))
    for done in (0, 0 if run == 1 else 512, len(prompt) - 1, len(prompt)):
        prompt_progress_callback(done, len(prompt))
    replies = _generate(model, tokenizer, prompt, **options)
    limit = os.getenv(f"STUB_LIMIT_{run}")
    return islice(replies, int(limit)) if limit is not None else replies
'''


def read_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


class Forced(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        venv, libs = fake_venv(root, "mlx", "0.32.5", "0.32.5", "0.32.2", 1.0)
        cls.python = venv / "bin/python"
        cls.repo = stage_repo(root, entry(venv, "0.32.5", libs), {"engine_version": "unused"})
        package = venv / "site/mlx_lm"
        (package / "utils.py").touch()
        (package / "models").mkdir()
        (package / "models/test.py").touch()
        with (package / "__init__.py").open("a") as out:
            out.write(FORCED)

    def setUp(self):
        root = self.root / self._testMethodName
        self.folder = hf_snapshot(root)
        config = self.folder / "config.json"
        config.write_text(json.dumps(dict(json.loads(config.read_text()), vocab_size=32000)))
        self.calls = root / "calls.jsonl"
        self.output = root / "capture/result.jsonl"
        self.env = dict(PATH=str(self.python.parent), HOME=str(root), HF_HUB_CACHE=str(root / "hub"), CALLS=str(self.calls))

    def instrument(self, *args, spec="1024x256", runs=2, code=0, **env):
        cmd = [self.python, self.repo / "scripts/mlx_forced.py", "--bench", self.repo, "--model-id", MODEL,
               "--revision", REV, "--spec", spec, "--runs", str(runs), "--output", self.output, *args]
        proc = subprocess.run(cmd, env=dict(self.env, **env), capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        return proc

    def test_two_passes(self):
        self.instrument()
        records = read_lines(self.output)
        self.assertEqual(len(records), 2)
        load, *calls = read_lines(self.calls)
        self.assertEqual(load, {"load": str(self.folder)})
        expected = [(1, True, "cold", "first pass", "1023+1"), (2, False, "warm", "after a full pass", "512+511+1")]
        for rec, call, (run, cold, regime, state, split) in zip(records, calls, expected, strict=True):
            m, c = rec["metrics"], rec["conditions"]
            self.assertEqual(rec["status"], "ok")
            self.assertEqual((c["runIndex"], m["coldRun"], c["warm"], c["regime"], c["passState"]), (run, cold, not cold, regime, state))
            self.assertEqual((m["promptTokenCount"], m["generatedTokenCount"]), (1024, 256))
            self.assertEqual(c["mlxPrefillSplit"], split)
            self.assertIs(c["stopTokensIgnored"], True)
            self.assertEqual(c["engineSettings"], call)
            self.assertEqual(call, dict(max_tokens=256, prefill_step_size=2048, _eos_token_ids=[],
                                        HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1"))
            self.assertEqual((c["maxOutputTokens"], c["prefillStepSize"]), (call["max_tokens"], call["prefill_step_size"]))

    def test_short_reply(self):
        self.instrument(code=1, STUB_LIMIT_1="7")
        records = read_lines(self.output)
        self.assertEqual([r["status"] for r in records], ["failed", "ok"])
        first, second = records
        self.assertEqual(first["conditions"]["protocolFlags"], ["decode-token-count-mismatch"])
        self.assertEqual(first["metrics"]["generatedTokenCount"], 7)
        self.assertEqual(second["conditions"]["runIndex"], 2)
        self.assertEqual(second["metrics"]["generatedTokenCount"], 256)
        self.assertAlmostEqual(second["metrics"]["wallSeconds"], 1024 / 1000 + 256 / 100)

    def test_no_token(self):
        proc = self.instrument(code=1, runs=3, STUB_LIMIT_2="0")
        self.assertEqual(proc.stderr.strip(), "mlx-lm: run=2 gave no token")
        self.assertEqual([(r["conditions"]["runIndex"], r["status"]) for r in read_lines(self.output)], [(1, "ok")])
        self.assertEqual(len(read_lines(self.calls)), 3, "one load and two passes")

    def test_missing_weights(self):
        (self.folder / "model.safetensors").unlink()
        proc = self.instrument(code=75)
        self.assertIn("no *.safetensors", proc.stderr)
        self.assertFalse(self.output.exists())

    def test_bad_spec(self):
        proc = self.instrument(spec="0x256", code=2)
        self.assertIn("error: --spec:", proc.stderr)
        self.assertFalse(self.output.exists())

    def test_check(self):
        proc = self.instrument("--check")
        self.assertIn("CHECK mlx-lm", proc.stdout)
        self.assertFalse(self.calls.exists())
        self.assertFalse(self.output.parent.exists())


if __name__ == "__main__":
    unittest.main()

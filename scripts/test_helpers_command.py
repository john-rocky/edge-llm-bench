"""./bench helpers with the weekly runner's stand-in Mac, offline."""
import contextlib
import io
import json
import os
from pathlib import Path
from datetime import date
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

import helpers
import test_this_mac as standin
import this_mac
import llama_server_mac

MODEL = "gemma-4-e2b-it"
OTHER = "gemma-4-e4b-it"


def command(*args):
    said = io.StringIO()
    with patch.object(helpers, "platform", "darwin"), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
        code = helpers.main(list(args))
    return code, said.getvalue()


class Menu(unittest.TestCase):
    def test_list(self):
        code, text = command()
        self.assertEqual(code, 0)
        self.assertEqual(command("--list"), (code, text))
        self.assertRegex(text, r"(?m)^lfm3-1\.7b ")
        self.assertIn("LFM3-1.7B-DFlash2-Q4_0.gguf", text)
        self.assertRegex(text, r"gemma-4-E2B-it(-gpu)?\.litertlm \(2\.\d+ GB\) \+ helper inside")
        self.assertIn("mlx-community/Qwen3.5-4B-MTP-4bit", text)
        self.assertIn(f"./bench helpers {text.split()[0]} --dry-run", text.splitlines()[-1])
        code, text = command("--program", "litert-lm")
        self.assertIn(MODEL, text)
        self.assertNotIn("llama.cpp", text)

    def test_bad_model(self):
        for name in ("missing", "granite-4.2-3b"):
            code, text = command(name, "--plain")
            self.assertEqual((code, len(text.splitlines())), (1, 1))
            self.assertIn(name, text)
            self.assertIn("./bench helpers --list", text)


class Mac(unittest.TestCase):
    def setUp(self):
        data, bits = standin.model_list.load(), standin.model_files.BITS_FILE
        self.fixture = standin.WeekTest()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.fixture.data = data
        self.out = self.fixture.top / "result"
        self.calls = []
        for change in (patch.object(standin.model_files, "BITS_FILE", bits),
                       patch.object(this_mac.quiet_mac, "Mac", return_value=self.fixture.mac),
                       patch.object(llama_server_mac, "prepare", return_value="b12345"),
                       patch.dict(os.environ, MLXVLM_PYTHON=sys.executable)):
            change.start()
            self.addCleanup(change.stop)

    def ready(self):
        """Use tiny local files for the chosen targets and helpers, retaining the real list and catalog."""
        read = this_mac.read_list
        def files(path, newest=False):
            anchor, items, catalog = read(path, newest)
            for item in items:
                for f in item.files:
                    folder = standin.compare.snapshot(f)
                    folder.mkdir(parents=True, exist_ok=True)
                    (folder / (f["file"] or "model.safetensors")).write_bytes(f["ref"].encode())
                    if not f["file"]:
                        for name in ("config.json", "tokenizer_config.json", "tokenizer.json"):
                            (folder / name).write_text('{"model_type":"gemma4"}')
                    f["sha256"] = standin.compare.answer_check.content_key(folder / f["file"])
            return anchor, items, catalog

        # All three programs speak the stand-in's command line. Give them different reply speeds.
        program = standin.PROGRAM.replace(' / runtime / ', ' / ("mlx-swift" if runtime == "mlx-vlm" else runtime) / ')
        program = program.replace("speeds[i]", "speeds[min(i, 3)] + ({'litert-lm':20, 'llama.cpp':-15}.get(runtime, 0) if half == 'on' else 0)")
        program = program.replace('"outputSample": text', '''"decodedText": ("端末上で人工知能を使うと、データを外部に送らずに処理できます。たとえば、携帯電話の中で写真を整理することができます。" if "japanese" in task else "On-device AI runs on a phone. " + text)''')
        Path(os.environ["YS_BIN"]).write_text(program)

        def launch(session, row, env):
            _, runtime, mid, task, *_ = row.split()
            half = this_mac.options(row).get("drafter", "")
            # The Python drivers record a first pass before the four counted ones.
            passes = "5" if runtime == "mlx-vlm" or (runtime == "llama.cpp" and half) else "4"
            self.calls.append(row)
            dest = session.folder / f"{runtime}-{task}-{half}.jsonl"
            subprocess.run([env["YS_BIN"], "run", "--runtime", runtime, "--model-id", mid, "--task", task,
                            "--litert-drafter", half, "--runs", passes, "--output", str(dest)], env=env, check=True)
            self.fixture.mac.pass_time(20)
            return self.fixture.mac.read()
        for change in (patch.object(this_mac, "read_list", files), patch.object(this_mac.Session, "start_runner", launch)):
            change.start()
            self.addCleanup(change.stop)

    def test_dry_run(self):
        code, text = command(MODEL, "--out", str(self.out), "--dry-run")
        self.assertEqual(code, 0, text)
        for word in ("36 launches", "minutes", "download", "disk", "memory", "mtp-gemma-4-E2B-it"):
            self.assertIn(word, text)
        self.assertFalse(self.out.exists())
        self.assertFalse(this_mac.WORK.exists())
        llama_server_mac.prepare.assert_not_called()

    def test_missing_program(self):
        with patch.dict(os.environ, MLXVLM_PYTHON="absent"):
            code, text = command(MODEL, "--dry-run")
        self.assertEqual(code, 0, text)
        self.assertIn("Skipping mlx-vlm", text)
        self.assertIn("pip install --no-deps --only-binary=:all: -r tools/python-envs/mlxvlm086.requirements.txt", text)
        self.assertIn("24 launches", text)
        self.ready()
        with patch.dict(os.environ, MLXVLM_PYTHON="absent"):
            code, text = command(MODEL, "--program", "litert-lm", "--program", "mlx-vlm")
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.calls), 12)
        self.assertTrue(all("litert-lm" in row for row in self.calls))

    def test_fetch(self):
        with patch.object(this_mac, "fetch", return_value="") as fetch:
            code, text = command(MODEL, "--fetch", "--out", str(self.out))
        self.assertEqual(code, 0, text)
        self.assertEqual(len(fetch.call_args.args[0]), 5)
        self.assertFalse(self.out.exists())
        self.assertFalse(self.fixture.calls())

    def test_plain_and_a_failed_row(self):
        self.ready()
        (self.fixture.fake / "litert-lm").write_text("missing\n" + "ok\n" * 11 + "missing\n")
        code, text = command(MODEL, "--plain", "--program", "litert-lm", "--program", "mlx-swift")
        self.assertEqual(code, 1, text)
        self.assertIn("lines show none at work", text)
        self.assertEqual(text.count("  mlx-swift  "), 6, text)
        self.assertNotIn("llama.cpp", text)

    def test_run(self):
        self.ready()
        args = [MODEL, "--out", str(self.out)]
        code, text = command(*args)
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.calls), 36)
        html = (self.out / "page/index.html").read_text().replace("\xa0", " ")
        self.assertTrue(text.strip().endswith(str(self.out / "page/index.html")))
        for question in helpers.HELPER_QUESTIONS.values():
            self.assertIn(question, text)
        tables = re.findall(r"With and without a helper model\.</b>.*?<tbody>(.*?)</tbody>", html, re.S)
        self.assertEqual(len(tables), 6, text)
        self.assertIn("short-chat with the helper\n", text)
        self.assertIn("short-chat without the helper\n", text)
        text = re.sub(" {2,}", " | ", text)
        for ratio in ("1.20", "0.85", "1.00"):
            self.assertEqual(text.count(f" | {ratio} | 50 %"), 6, text)
        for table in tables:
            records = table.split("<tr>")[1:]
            self.assertEqual(len(records), 3, table)
            for record in records:
                values = re.findall(r"<td>(.*?)</td>", record)
                program = re.search(r'<td class="left">(.+?)<small>', record)[1]
                values[1] = re.sub(r" <small>(.*?)</small>", r" (\1)", values[1])
                self.assertIn(" | ".join([program, *values[:4], *values[6:8]]), text)
                self.assertEqual(values[6:8], ["yes", "100 / 100"])
        self.assertEqual(command(*args)[0], 0)
        self.assertEqual(len(self.calls), 36)

    def test_a_server_that_could_not_be_fetched_is_asked_for_again(self):
        self.ready()
        args = [MODEL, "--program", "llama.cpp", "--out", str(self.out)]
        with patch.object(llama_server_mac, "prepare", side_effect=llama_server_mac.mac.NotStaged("download failed")):
            code, text = command(*args)
        self.assertEqual((code, self.calls), (1, []), text)
        self.assertIn("download failed", text)
        code, text = command(*args)
        self.assertEqual((code, len(self.calls)), (0, 12), text)

    def test_the_server_is_asked_for_again_even_when_other_pairs_can_run(self):
        self.ready()
        args = [MODEL, "--out", str(self.out)]
        with patch.object(llama_server_mac, "prepare", side_effect=llama_server_mac.mac.NotStaged("download failed")):
            code, text = command(*args)
        self.assertEqual((code, self.calls), (1, []), text)
        code, text = command(*args)
        self.assertEqual((code, len(self.calls)), (0, 36), text)

    def test_resume(self):
        self.ready()
        args = [MODEL, OTHER, "--program", "litert-lm"]
        original = this_mac.Session.start_runner
        def cut(session, row, env):
            if len(self.calls) == 13:
                raise KeyboardInterrupt
            return original(session, row, env)
        with patch.object(this_mac.Session, "start_runner", cut), patch.object(helpers, "date") as day:
            day.today.return_value = date(2026, 1, 1)
            self.assertEqual(command(*args)[0], 1)
        self.assertEqual(len(self.calls), 13)
        code, text = command(*args)
        self.assertEqual(code, 0, text)
        self.assertEqual(len(self.calls), 25)
        self.assertEqual(len(set(self.calls)), 24)
        page, = Path.home().rglob("page/index.html")
        self.assertIn(f"2026-01-01-helpers-{MODEL}", str(page))


if __name__ == "__main__":
    unittest.main()

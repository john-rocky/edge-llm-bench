#!/usr/bin/env python3
"""Offline checks for staging the pinned ExecuTorch files from a stand-in Hub."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "executorch"))
import fetch_models as fetch  # noqa: E402

REPO = fetch.REPO
NAME = "Qwen3-Tiny-ET1.5.1-xnnpack-8da4w-g32-emb4g32-ctx2048"
PTE, TOKENIZER = b"stand-in pte", b"stand-in tokenizer"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pin(file, data):
    return {"file": file, "sha256": sha(data), "bytes": len(data)}


class FetchModels(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root / "stage here"
        self.entry = {**pin(f"Tiny folder/{NAME}.pte", PTE), "repo": "org/exports", "revision": "1" * 40,
                      "recipe": "et1.5.1-xnnpack-8da4w-g32-emb4",
                      "made_from": {"repo": "org/Qwen3-Tiny", "revision": "2" * 40},
                      "tokenizer": pin("Tiny folder/tokenizer.json", TOKENIZER)}
        (self.root / "models").mkdir()
        (self.root / "models/executorch-files.json").write_text(json.dumps({NAME: self.entry}))
        self.hub = f"https://huggingface.co/org/exports/resolve/{self.entry['revision']}/Tiny%20folder/"
        self.blobs = {f"{self.hub}{NAME}.pte": PTE, self.hub + "tokenizer.json": TOKENIZER}
        self.calls = []
        self.pte = self.directory / f"{NAME}.pte"
        self.recipe = self.directory / f"{NAME}.recipe.json"
        self.tokenizer = self.directory / f"{NAME}.tokenizer.json"

    def opener(self, request, timeout):
        self.assertEqual(request.get_header("User-agent"), "edge-llm-bench/1.0")
        self.calls.append(request.full_url)
        return io.BytesIO(self.blobs[request.full_url])

    def fetch(self, *args, opener=None):
        with patch.object(fetch, "REPO", self.root), patch.dict(os.environ, ET_MODEL_DIR=str(self.directory)), \
             contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            code = fetch.main(args, opener=opener or self.opener)
        return code, out.getvalue(), err.getvalue()

    def inputs(self, task):
        return fetch.parsers.executorch_inputs(self.directory, self.pte.name, task, self.entry["recipe"], self.root)

    def test_pins_match_tracked_models(self):
        tracked = json.loads((REPO / "models/tracked-models.json").read_text())
        listed = {entry["file"]: entry for model in tracked["models"] if isinstance(model.get("week"), dict)
                  for entry in model["week"].get("also", {}).get("android", []) if entry["runtime"] == "executorch"}
        catalog = fetch.parsers.executorch_files(REPO)
        self.assertEqual(set(listed), {entry["file"] for entry in catalog.values() if entry["file"] in listed})
        for name, entry in catalog.items():
            self.assertEqual(Path(entry["file"]).stem, name)
            if entry["file"] in listed:
                self.assertEqual(entry, {key: value for key, value in listed[entry["file"]].items()
                                         if key not in ("runtime", "set", "backend", "how")})

    def test_download_and_runner_inputs(self):
        self.assertEqual(self.fetch()[0], 0)
        self.assertCountEqual(self.calls, self.blobs)
        self.assertEqual((self.pte.read_bytes(), self.tokenizer.read_bytes()), (PTE, TOKENIZER))
        self.assertCountEqual(self.directory.iterdir(), [self.pte, self.tokenizer, self.recipe])
        task = "native-benchmark-1024x256"
        local = self.inputs(task)
        named = {**self.entry, "how": {"file": "Tiny folder/HOW_MADE.md", "sha256": "3" * 64}}
        cloud = fetch.parsers.executorch_listed(named, self.pte.name, task, self.entry["recipe"])
        for key in ("contextTokens", "hfRepo", "hfRevision", "pteSha256", "tokenizerSha256", "published", "native"):
            self.assertEqual(local[key], cloud[key], key)
        self.assertEqual(local["contextTokens"], 2048)
        self.assertEqual(Path(local["tokenizer"]), self.tokenizer)

    def test_an_emb8_entry_works_with_a_rendered_text_task(self):
        name = NAME.replace("-g32-emb4g32", "-emb8")
        entry = {**self.entry, "file": f"Tiny folder/{name}.pte", "recipe": "et1.5.1-xnnpack-8da4w-g128-emb8"}
        (self.root / "models/executorch-files.json").write_text(json.dumps({name: entry}))
        self.blobs[f"{self.hub}{name}.pte"] = PTE
        self.assertEqual(self.fetch(name)[0], 0)
        task = "short-chat"
        source = self.root / "prompts/text/short-chat.txt"
        source.parent.mkdir(parents=True)
        source.write_text("A test prompt.\n")
        prompts = self.directory / f"{name}.prompts"
        prompts.mkdir()
        rendered = "<|im_start|>user\nA test prompt.\n<|im_end|>\n<|im_start|>assistant\n"
        (prompts / "short-chat.chat.txt").write_text(rendered)
        (prompts / "prompts.json").write_text(json.dumps({"snapshot": entry["made_from"]["revision"], "tasks": {
            task: {"sourceSha256": sha(source.read_bytes()), "renderedSha256": sha(rendered.encode())}}}))
        inputs = fetch.parsers.executorch_inputs(self.directory, f"{name}.pte", task, entry["recipe"], self.root)
        self.assertEqual((inputs["runner"], inputs["promptText"], inputs["contextTokens"]), ("llama_main", rendered, 2048))

    def test_mlx_fetch_writes_a_recipe_for_the_mlx_delegate(self):
        name = NAME.replace("xnnpack-8da4w-g32-emb4g32", "mlx-4w-g64-bf16")
        entry = {**self.entry, "file": f"Tiny folder/{name}.pte", "recipe": "et1.5.1-mlx-4w-g64-bf16",
                 "model_class": "qwen3_0_6b"}
        (self.root / "models/executorch-files.json").write_text(json.dumps({name: entry}))
        self.blobs[f"{self.hub}{name}.pte"] = PTE
        self.assertEqual(self.fetch(name)[0], 0)
        sidecar = json.loads((self.directory / f"{name}.recipe.json").read_text())
        self.assertEqual(sidecar["config_yaml_path"], "examples/models/lfm2/config/lfm2_mlx_4w.yaml")
        self.assertEqual(sidecar["model_class"], entry["model_class"])
        self.assertEqual(fetch.parsers.executorch_recipe_problems(entry["recipe"], sidecar), [])
        self.assertIn("mlx:\n    enabled: true", sidecar["resolved_config_yaml"])

    def test_wrong_sha_or_size_keeps_the_stage_empty(self):
        for url, data in self.blobs.copy().items():
            for bad in (b"!" * len(data), data[:-1]):
                with self.subTest(url=url, bad=bad):
                    self.blobs[url] = bad
                    code, _, err = self.fetch(NAME)
                    self.assertEqual(code, 1, err)
                    self.assertIn("sha256", err)
                    self.assertEqual(list(self.directory.iterdir()), [])
                    self.blobs[url] = data

    def test_existing_model_is_left_alone(self):
        self.directory.mkdir()
        self.pte.write_bytes(PTE)
        before = self.pte.stat()
        code, out, err = self.fetch(self.pte.name)
        self.assertEqual(code, 0, err)
        self.assertIn(f"Already staged: {self.pte}", out)
        self.assertEqual(self.calls, [self.hub + "tokenizer.json"])
        after = self.pte.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        self.calls.clear()
        self.assertEqual(self.fetch(NAME)[0], 0)
        self.assertEqual(self.calls, [])

    def test_the_exports_own_recipe_stays(self):
        self.assertEqual(self.fetch(NAME)[0], 0)
        own = {**json.loads(self.recipe.read_text()), "host": "the computer that exported it"}
        self.recipe.write_text(json.dumps(own))
        self.assertEqual(self.fetch(NAME)[0], 0)
        self.assertEqual(json.loads(self.recipe.read_text()), own)
        for other in ({**own, "pte_sha256": "0" * 64}, {**own, "executorch": "0.1.0"}, []):
            self.recipe.write_text(json.dumps(other))
            code, _, err = self.fetch(NAME)
            self.assertEqual(code, 1)
            self.assertIn("is not the recipe of this file", err)
            self.assertEqual(json.loads(self.recipe.read_text()), other)

    def test_existing_different_file_is_left_alone(self):
        self.directory.mkdir()
        self.pte.write_bytes(b"!" * len(PTE))
        code, _, err = self.fetch(NAME)
        self.assertEqual(code, 1, err)
        self.assertIn("already exists with different content", err)
        self.assertEqual(self.pte.read_bytes(), b"!" * len(PTE))
        self.assertEqual(list(self.directory.iterdir()), [self.pte])
        self.assertEqual(self.calls, [])

    def test_file_created_during_download_is_left_alone(self):
        def racing_opener(request, timeout):
            if request.full_url.endswith(".pte"):
                self.pte.write_bytes(b"a local export")
            return self.opener(request, timeout)

        code, _, err = self.fetch(NAME, opener=racing_opener)
        self.assertEqual(code, 1, err)
        self.assertEqual(self.pte.read_bytes(), b"a local export")
        self.assertEqual(list(self.directory.glob("*.part")), [])

    def test_cells_reports_unlisted_file_and_fetches_public_one_once(self):
        cells = self.root / "mixed.cells"
        cells.write_text(f"mac executorch own-export/{NAME} short-chat local=1 file={NAME}.pte # comment\n"
                         f"#executorch: android executorch own-export/{NAME} native-benchmark-1x1 file={NAME}.pte\n"
                         "ios executorch own-export/private short-chat file=private.pte\n"
                         "android llama.cpp org/other short-chat file=ignored.gguf\n")
        code, _, err = self.fetch("--cells", str(cells))
        self.assertEqual(code, 0, err)
        self.assertIn("private.pte is not public", err)
        self.assertIn("docs/executorch-arm-v1.md#recipes", err)
        self.assertNotIn("ignored.gguf", err)
        self.assertCountEqual(self.calls, self.blobs)

    def test_dry_run_and_missing_model_hint(self):
        code, out, err = self.fetch(NAME, "--dry-run")
        self.assertEqual(code, 0, err)
        for url in self.blobs:
            self.assertIn(url, out)
        self.assertIn(f"Would write {self.recipe}", out)
        self.assertEqual(self.calls, [])
        self.assertFalse(self.directory.exists())
        with self.assertRaisesRegex(ValueError, f"is not staged.*scripts/executorch/fetch_models.py {NAME}"):
            self.inputs("short-chat")
        with self.assertRaises(ValueError) as missing:
            fetch.parsers.executorch_inputs(self.directory, "unknown.pte", "short-chat", "unused", self.root)
        self.assertNotIn("fetch_models.py", str(missing.exception))


if __name__ == "__main__":
    unittest.main()

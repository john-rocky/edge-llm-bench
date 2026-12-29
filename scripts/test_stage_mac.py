import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import stage_mac as stage


class Staging(unittest.TestCase):
    def test_python_pin(self):
        repo, name, rev = "org/model", "gpu.litertlm", "b" * 40
        row = f"mac litert-lm-python {repo} short-chat file={name} revision={rev}"
        resolve = stage.inventory()
        pin = dict(repo=repo, file=name, revision=rev, sha256="c" * 64, bytes=123)
        with patch.object(stage.measured_files, "content_at", return_value=pin) as known:
            self.assertEqual(resolve(row)["sha256"], pin["sha256"])
            known.assert_called_once_with(repo, name, rev)
            known.return_value = None
            with self.assertRaises(ValueError):
                resolve(row)

    def test_lists(self):
        matrices = stage.ROOT / "matrices"
        with patch.dict(os.environ, BENCH_EXTRA_CATALOG=str(matrices / "new-mac-forms.catalog.json")):
            resolve = stage.inventory()
            for name, count in (("new-mac-forms", 67), ("new-mac-forms-large", 17), ("sampler-mac", 30)):
                rows = stage.run_mac_matrix.mac_rows(matrices / (name + ".cells"))
                self.assertEqual(count, len(rows))
                for row in rows:
                    f = resolve(row)
                    self.assertEqual(len(f["revision"]), 40)
                    if f["runtime"] == "onnxruntime-genai":
                        pins = stage.measured_files.names_at(f["repo"], f["revision"])
                        self.assertIn(f["file"] + "/model.onnx", pins)
                    else:
                        self.assertEqual(len(f["sha256"]), 64)

    def test_extra_forms_lists_catalog_and_pins_agree(self):
        import forms
        import forms_mac

        extra = json.loads(forms_mac.CATALOG.read_text())
        for entries in extra.values():
            self.assertEqual(len(entries), len({entry["id"] for entry in entries}))
        catalog = stage.prefetch_models.catalogs(forms_mac.CATALOG)
        with patch.dict(os.environ, BENCH_EXTRA_CATALOG=str(forms_mac.CATALOG)):
            resolve = stage.inventory()

        groups = list(forms_mac.groups([forms.REST_LIST], ""))
        self.assertEqual(len(groups), 60)
        self.assertEqual(len({forms_mac.short_name(label) for _, label, _ in groups}), 21)
        files = {}
        for _, label, rows in groups:
            key, task = label.rsplit("-", 1)
            ids = []
            for row in rows:
                _, runtime, mid, task_id, *options = row.split()
                with self.subTest(model=mid, task=task_id):
                    self.assertEqual(task_id, {"native": forms.NATIVE, "text": forms.TEXT}[task])
                    self.assertIn("runs=4", options)
                    self.assertIn("context-tokens=2048", options)
                    entry = catalog[runtime, mid]
                    pin = resolve(row)
                    self.assertEqual((entry["hfRepoId"], entry["primaryFile"]), (pin["repo"], pin["file"]))
                    known = stage.measured_files.content_at(pin["repo"], pin["file"], pin["revision"])
                    self.assertEqual((known["sha256"], known["bytes"]), (pin["sha256"], pin["bytes"]))
                    self.assertRegex(pin["sha256"], r"^[0-9a-f]{64}$")
                    self.assertRegex(pin["revision"], r"^[0-9a-f]{40}$")
                    self.assertGreater(pin["bytes"], 0)
                    ids.append(mid)
            self.assertEqual(len(ids), len(set(ids)))
            files.setdefault(key, {})[task] = ids
        for key, tasks in files.items():
            with self.subTest(group=key):
                self.assertEqual(tasks["native"], tasks["text"])

    def test_shared_folder_and_corruption(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HF_HUB_CACHE=tmp + "/hub"):
            root = Path(tmp)
            for name in ("one.gguf", "nested/two.gguf"):
                f = dict(runtime="llama.cpp", repo="a/b", revision="1" * 40, file=name,
                         shards=1, sha256=hashlib.sha256(name.encode()).hexdigest())
                source = stage.compare.snapshot(f) / name
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_text(name)
                stage.stage(root, f)
            self.assertTrue((root / "models/llama.cpp/a__b/one.gguf").exists())
            stage.stage(root, f, True)
            source.write_text("wrong")
            with self.assertRaises(ValueError):
                stage.stage(root, f, True)

    def test_export(self):
        main = "macos/demo.aimodel/main.mlirb"
        key = hashlib.sha256(b"test").hexdigest()
        f = dict(repo="demo/model", revision="1" * 40, file=main, folder="demo", runtime="core-ai", sha256=key)
        info = dict(sha=f["revision"], siblings=[
            dict(rfilename=main, size=4, lfs=dict(sha256=key)),
            dict(rfilename="macos/metadata.json", size=2, blobId=hashlib.sha1(b"blob 2\0{}").hexdigest())])
        with tempfile.TemporaryDirectory() as tmp, patch.object(stage.model_bits, "hub_json", return_value=info), \
                patch.object(stage.model_bits, "open_hub", side_effect=[io.BytesIO(b"test"), io.BytesIO(b"{}")]), \
                patch.object(stage, "require_room"):
            root = Path(tmp)
            stage.stage(root, f)
            stage.stage(root, f, True)
            (root / "core-ai/demo/metadata.json").write_text("[]")
            with self.assertRaises(ValueError):
                stage.stage(root, f, True)

    def test_reserve(self):
        with patch.object(stage.shutil, "disk_usage") as usage:
            usage.return_value.free = 26_000_000_000
            with self.assertRaisesRegex(OSError, "disk reserve"):
                stage.require_room(Path.cwd(), 2_000_000_000)


if __name__ == "__main__":
    unittest.main()

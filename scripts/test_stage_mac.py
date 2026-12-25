import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import stage_mac as stage


class Staging(unittest.TestCase):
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

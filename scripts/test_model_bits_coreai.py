"""Core AI reader checks. Only the real export tests need Apple's Python package."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_bits as mb
import model_files as mf


FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
W4H8 = FIXTURES / "Qwen3-0.6B-CoreAI-macOS-w4h8-ctx2048"
W8 = FIXTURES / "Qwen3-0.6B-CoreAI-macOS-w8-ctx2048"


class Summary:
    function_names = ["main", "prefill"]

    def __init__(self, width=4):
        self.storage_types = ([("Int4", 440500224), ("Int8", 155582464)] if width == 4
                              else [("Int8", 596082688)])
        self.storage_types += [("Float16", 23630851), ("Int32", 359), ("Float32", 66),
                               ("UInt32", 25), ("UInt64", 1)]
        self.outputs = {"main": [("logits", "NDArray (Float16, 1 × ? × 151936)")], "prefill": []}

    def function_inputs(self, name):
        return [(key, "NDArray (Int32, 1 × ?)") for key in ("input_ids", "position_ids")]

    def function_outputs(self, name):
        return self.outputs[name]


class Synthetic(unittest.TestCase):
    def setUp(self):
        layer = [(4096, 1024), (1024, 2048), (3072, 1024), (3072, 1024), (1024, 3072)]
        self.main = [((151936, 1024), 8, "table", "table_scale", 0)]
        self.main.extend((shape, 4, f"w{i}", f"s{i}", i) for i, shape in enumerate(layer * 28, 1))

    def inventory(self, prefill=None, zero=(1024, 96), summary=None):
        graphs = {"main": (self.main, zero), "prefill": (self.main[:-4] if prefill is None else prefill, zero)}
        return mb._coreai_inventory(graphs, summary or Summary())

    def test_graph_census_disagreement(self):
        self.inventory()
        with self.assertRaisesRegex(ValueError, "Int8 count"):
            self.inventory(summary=Summary(8))

    def test_wrong_decoder_shape_same_count(self):
        self.main[1] = ((2048, 2048), *self.main[1][1:])
        with self.assertRaisesRegex(ValueError, "decoder .*inventory"):
            self.inventory()

    def test_prefill_copy(self):
        prefill = self.main[:-4]
        prefill[0] = (*prefill[0][:2], "other_table", *prefill[0][3:])
        with self.assertRaisesRegex(ValueError, "prefill weights differ"):
            self.inventory(prefill)

    def test_aliased_projections(self):
        self.main[4] = self.main[3]
        with self.assertRaisesRegex(ValueError, "aliased"):
            self.inventory()

    def test_mixed_decoder(self):
        self.main[1] = (self.main[1][0], 8, *self.main[1][2:])
        with self.assertRaisesRegex(ValueError, "mixed decoder"):
            self.inventory()

    def test_wrong_zero_shape_same_count(self):
        with self.assertRaisesRegex(ValueError, "first zero point"):
            self.inventory(zero=(3072, 32))

    def test_exact_census(self):
        for width in (4, 8):
            mb._coreai_summary(Summary(width), width, (1024, 96))

    def test_embedding_must_be_exact(self):
        for delta in (-1, 1):
            s = Summary()
            s.storage_types[1] = ("Int8", 155582464 + delta)
            with self.subTest(delta=delta), self.assertRaisesRegex(ValueError, "Int8 count"):
                mb._coreai_summary(s, 4, (1024, 96))

    def test_body_and_zero_point_counts(self):
        for width, count in [(4, 440401920), (4, 440500225), (8, 595984384), (8, 596082689)]:
            s = Summary(width)
            s.storage_types[0] = (f"Int{width}", count)
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, f"Int{width} count"):
                mb._coreai_summary(s, width, (1024, 96))

    def test_other_integer_weights(self):
        for dtype in ("UInt4", "Int16", "UInt8"):
            s = Summary()
            s.storage_types.append((dtype, 65536))
            with self.subTest(dtype=dtype), self.assertRaisesRegex(ValueError, "unaccounted.*" + dtype):
                mb._coreai_summary(s, 4, (1024, 96))

    def test_index_counts_cannot_hide_weights(self):
        s = Summary()
        s.storage_types[3] = ("Int32", 359 + 65536)
        with self.assertRaisesRegex(ValueError, "unaccounted.*Int32"):
            mb._coreai_summary(s, 4, (1024, 96))

    def test_duplicate_dtype(self):
        s = Summary()
        s.storage_types.insert(0, ("Int8", 1))
        with self.assertRaisesRegex(ValueError, "repeated storage"):
            mb._coreai_summary(s, 4, (1024, 96))

    def test_missing_or_wrong_head(self):
        for outputs in ([], [("logits", "NDArray (Float16, 1 × ? × 151935)")]):
            s = Summary()
            s.outputs["main"] = outputs
            with self.subTest(outputs=outputs), self.assertRaisesRegex(ValueError, "logits head"):
                mb._coreai_summary(s, 4, (1024, 96))

    def test_missing_main(self):
        s = Summary()
        s.function_names = ["prefill"]
        with self.assertRaisesRegex(ValueError, "decoder functions"):
            mb._coreai_summary(s, 4, (1024, 96))

    def test_table_must_feed_both_roles(self):
        def use(name, slot, **fields):
            op = SimpleNamespace(name="coreai." + name, **fields)
            return SimpleNamespace(owner=SimpleNamespace(operation=op), operand_number=slot)

        tokens, logits = object(), object()
        ids = SimpleNamespace(owner=SimpleNamespace(name="coreai.expand_dims", operands=[tokens]))
        lookup = use("gather_nd", 0, operands=[None, ids])
        product = use("decomposable.broadcasting_batch_matmul", 1, result=logits)
        transpose = use("transpose", 0, result=SimpleNamespace(uses=[product]))
        table = SimpleNamespace(uses=[lookup, transpose])
        mb._coreai_consumers(table, tokens, logits, True)
        with self.assertRaisesRegex(ValueError, "tied logits head"):
            mb._coreai_consumers(table, tokens, object(), True)
        with self.assertRaisesRegex(ValueError, "token lookup"):
            mb._coreai_consumers(table, object(), logits, True)
        with self.assertRaisesRegex(ValueError, "missing projection"):
            mb._coreai_consumers(SimpleNamespace(uses=[lookup]), tokens, logits, True)

    def test_manifest_controls_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "unused.aimodel").mkdir()
            meta = {"assets": {"main": "chosen.aimodelc"}, "language": {"vocab_size": 151936}}
            manifest = root / "metadata.json"
            manifest.write_text(json.dumps(meta))
            with self.assertRaisesRegex(ValueError, "compiled-opaque"):
                mb.read_model(tmp)
            meta["assets"]["main"] = "missing.aimodel"
            manifest.write_text(json.dumps(meta))
            with self.assertRaisesRegex(ValueError, "missing source"):
                mb.read_model(tmp)
            meta["auxiliary_assets"] = {"per_layer_embeddings": "extra.safetensors"}
            manifest.write_text(json.dumps(meta))
            with self.assertRaisesRegex(ValueError, "per-layer"):
                mb.read_model(tmp)

    def test_missing_package_and_invalid_hash(self):
        with tempfile.TemporaryDirectory(suffix=".aimodel") as tmp:
            root = Path(tmp)
            (root / "main.mlirb").write_bytes(b"placeholder")
            with patch.dict(sys.modules, {"coreai.authoring.asset": None}):
                with self.assertRaisesRegex(ValueError, "requires coreai-core"):
                    mb.read_model(tmp)
                (root / "main.hash").write_bytes(bytes(32))
                with self.assertRaisesRegex(ValueError, "main.hash mismatch"):
                    mb.read_model(tmp)


class RealBundles(unittest.TestCase):
    def check_bundle(self, path, width, expected_set, bpw):
        result = mb.read_model(str(path))
        self.assertEqual(result["format"], "coreai")
        self.assertEqual(result["set"], expected_set)
        self.assertEqual(mf.set_of(result), expected_set)
        self.assertEqual(result["bpw"], bpw)
        self.assertTrue(result["tied_head"])
        self.assertEqual(set(result["groups"]), {"body", "embedding"})
        self.assertEqual(mb.group_width(result, "head"), "8")
        self.assertIsNone(mb.group_width(result, "ple"))
        for role, n, bits in [("body", 440401920, width), ("embedding", 155582464, 8)]:
            g = result["groups"][role]
            self.assertEqual((g["weights"], g["width"], g["bpw"]), (n, str(bits), bits + 0.5))
            self.assertEqual(g["widths"], {str(bits): 1.0})
        self.assertEqual(len(result["audit"]), 141)
        self.assertEqual(len({r["storage"] for r in result["audit"]}), 141)
        self.assertEqual(result["storage_types"], dict(Summary(width).storage_types))

    @unittest.skipUnless(W4H8.is_dir(), "missing w4h8 export")
    def test_w4h8(self):
        self.check_bundle(W4H8, 4, "w4h8", 5.544)

    @unittest.skipUnless(W8.is_dir(), "missing w8 export")
    def test_w8(self):
        self.check_bundle(W8, 8, "w8", 8.5)

    @unittest.skipUnless(W4H8.is_dir(), "missing w4h8 export")
    def test_misleading_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "w8"
            path.mkdir()
            (path / "w8.aimodel").symlink_to(next(W4H8.glob("*/*.aimodel")), target_is_directory=True)
            meta = {"assets": {"main": "w8.aimodel"}, "compression": "w8", "language": {"vocab_size": 151936}}
            (path / "metadata.json").write_text(json.dumps(meta))
            self.check_bundle(path, 4, "w4h8", 5.544)


if __name__ == "__main__":
    unittest.main()

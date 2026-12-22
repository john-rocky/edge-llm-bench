"""Core AI source-bytecode checks using small, generated resources (stdlib only)."""
import hashlib
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path

import coreai_bytecode as cb
import model_bits as mb
import model_files as mf


FIXTURES = Path(os.environ.get("COREAI_FIXTURES", Path(__file__).resolve().parents[2] / "fixtures"))
W4H8 = FIXTURES / "Qwen3-0.6B-CoreAI-macOS-w4h8-ctx2048"
W8 = FIXTURES / "Qwen3-0.6B-CoreAI-macOS-w8-ctx2048"


def var(value):
    for size in range(1, 9):
        if value < 1 << (7 * size):
            return ((value << size) | (1 << (size - 1))).to_bytes(size, "little")
    return b"\0" + value.to_bytes(8, "little")


def vector(values):
    return b"".join(map(var, values))


def section(tag, data):
    return bytes([tag]) + var(len(data)) + data


class Fixture:
    """One fused-QKV layer, 256-wide hidden state and a shared vocabulary table."""
    def __init__(self, embedding=8, width=4, group=32):
        self.strings = ["aicode"]
        self.names, self.attrs, self.types, self.properties, self.resources = [], [b"\x5d"], [], [], []
        self.perm = self.inline(struct.pack("<II", 1, 0), False)
        self.zero = self.inline(b"\0", True)
        self.bias = self.inline(b"\0\0", True)
        self.group = group
        self.weights = []
        for i, shape in enumerate([(256, 256), (512, 256), (256, 256), (256, 256), (256, 256), (256, 256)]):
            bits = embedding if i == 0 else width
            codes = self.resource(mb.numel(shape) * bits // 8)
            scales = self.resource(shape[0] * shape[1] // group * 2)
            self.weights.append((shape, bits, codes, scales))
        self.prefill_weights = self.weights[:2]
        self.prefill_zero = self.zero
        self.cache_layers = 1
        self.disconnect = False
        self.wrong_head = False
        self.bad_perm = False
        self.extra_constant = False
        self.extra_projection = False

    @staticmethod
    def intern(items, value):
        if value not in items:
            items.append(value)
        return items.index(value)

    def typ(self, shape, dtype):
        scalar = self.intern(self.types, var(dtype))
        return self.intern(self.types, vector([2, len(shape), *(2 * d for d in shape), scalar]))

    def attr(self, data):
        return self.intern(self.attrs, data)

    def inline(self, data, splat):
        return self.attr(var(6) + bytes([splat]) + var(len(data)) + data)

    def resource(self, size):
        i = len(self.resources)
        self.resources.append(size)
        return self.attr(vector([7, i]))

    def op(self, name, args=(), types=(), props=None, region=None):
        self.intern(self.strings, name)
        index = self.intern(self.names, name)
        mask = 2 * bool(types) + 4 * bool(args) + 16 * (region is not None) + 64 * (props is not None)
        data = var(index) + bytes([mask]) + var(0)
        if props is not None:
            data += var(self.intern(self.properties, tuple(props)))
        if types:
            data += vector([len(types), *types])
        if args:
            data += vector([len(args), *args])
        if region is not None:
            data += var(3) + section(4, region)
        return data

    def graph(self, main):
        token = self.typ((1, 1), 18)
        cache_type = self.typ((self.cache_layers, 1, 1, 16, 128), 7)
        handle = self.intern(self.types, vector([31, cache_type]))
        args = [token, token, handle, handle]
        activation = self.typ((1, 1, 256), 7)
        ops, values = [], len(args)

        def add(name, args=(), typ=None, props=None):
            nonlocal values
            ops.append(self.op(name, args, [] if typ is None else [typ], props))
            if typ is not None:
                values += 1
                return values - 1

        def constant(shape, dtype, attr):
            return add(cb.CONST, typ=self.typ(shape, dtype), props=[attr])

        def projection(weight, source):
            value, shape = weight
            transposed = add("primitive.transpose_v1", [value, perm], self.typ(shape[::-1], 7))
            return add(cb.MATMUL, [source, transposed], self.typ((1, 1, shape[0]), 7))

        perm = constant((2,), 24, self.inline(bytes(8), False) if self.bad_perm else self.perm)
        for i, (shape, bits, codes, scales) in enumerate(self.weights if main else self.prefill_weights):
            dtype, group_shape = (20 if bits == 8 else 21), (shape[0], shape[1] // self.group)
            operands = [constant(shape, dtype, codes), constant(group_shape, 7, scales),
                        constant(group_shape, dtype, self.zero if main else self.prefill_zero), constant(group_shape, 7, self.bias)]
            weight = add(cb.QUANT, operands, self.typ(shape, 7))
            if i == 0:
                table = (weight, shape)
                ids = add("primitive.expand_dims_v1", [1 if self.disconnect else 0], self.typ((1, 1, 1), 18))
                lookup = add("primitive.gather_nd_v1", [weight, ids], activation)
                current = add("dataflow.invoke_v1", [lookup], activation)
            else:
                current = projection((weight, shape), current)
                # The short synthetic graph uses a typed activation between projections.
                if shape[0] != 256:
                    current = add("primitive.reshape_v2", [current], activation)
                if i == 1:
                    current = add("primitive.reshape_v2", [current], activation)
        if self.extra_constant and main:
            constant((256, 256), 21, self.zero)
        state = [add("dataflow.write_handle_v1", [h], handle) for h in (2, 3)]
        if main:
            if self.extra_projection:
                flat = constant((65536,), 7, self.resource(65536 * 2))
                matrix = add("primitive.reshape_v2", [flat], self.typ((256, 256), 7))
                current = projection((matrix, (256, 256)), current)
            logits = projection(table, current)
            state.append(current if self.wrong_head else logits)
        add(cb.OUTPUT, state)
        region = vector([1, values, len(ops) * 2 + 1, len(args)])
        region += b"".join(vector([t * 2 + 1, 0]) for t in args) + b"\0" + b"".join(ops)
        name = self.intern(self.strings, "main" if main else "prefill")
        props = [0] * 9
        props[5] = self.attr(vector([1, name]))
        return self.op(cb.GRAPH, props=props, region=region)

    def bytes(self):
        graphs = self.graph(True) + self.graph(False)
        root = var(2) + self.op("serialization.asset", props=[0, 0], region=vector([1, 0, 4]) + graphs)
        resource_data, offsets = b"", b""
        for i, size in enumerate(self.resources):
            name = self.intern(self.strings, f"resource_{i}")
            payload = vector([1, size]) + bytes(size)
            resource_data += payload
            offsets += vector([name, len(payload)]) + b"\0"
        names = vector([1, 1, 3, 1, 2, len(self.names), 0, len(self.names),
                        *(self.strings.index(n) * 2 + 1 for n in self.names)])
        attr_types = vector([len(self.attrs), len(self.types)])
        for entries in (self.attrs, self.types):
            attr_types += vector([0, len(entries), *(len(x) * 2 + 1 for x in entries)])
        properties = [vector(p) for p in self.properties]
        strings = [n.encode() + b"\0" for n in self.strings]
        return b"ML\xefR" + var(6) + b"fixture\0" + b"".join([
            section(1, names), section(3, attr_types), section(2, b"".join(self.attrs + self.types)),
            section(4, root), section(6, vector([0, 0, len(self.resources)]) + offsets),
            section(5, resource_data), section(0, vector([len(strings), *(len(x) for x in strings[::-1])]) + b"".join(strings)),
            section(8, var(len(properties)) + b"".join(var(len(x)) + x for x in properties)),
        ])


class Synthetic(unittest.TestCase):
    def test_group_widths_and_tied_head(self):
        for width, embedding, group in [(4, 4, 32), (4, 8, 32), (8, 8, 32), (4, 8, 64), (8, 8, 16)]:
            with self.subTest(width=width, embedding=embedding, group=group), tempfile.TemporaryDirectory(suffix=".aimodel") as tmp:
                path = Path(tmp) / "main.mlirb"
                path.write_bytes(Fixture(embedding, width, group).bytes())
                result = mb.read_model(tmp)
                self.assertTrue(result["tied_head"])
                self.assertEqual(result["groups"]["embedding"]["bpw"], embedding + 16 / group)
                self.assertEqual(result["groups"]["body"]["bpw"], width + 16 / group)
                self.assertEqual(result["groups"]["body"]["weights"], 6 * 256 * 256)

    def test_invalid_resources_and_graphs(self):
        for change, reason in [
            (lambda f: f.resources.__setitem__(0, f.resources[0] - 1), "resource .* bytes"),
            (lambda f: f.resources.__setitem__(2, f.resources[2] + 1), "resource .* bytes"),
            (lambda f: f.resources.__setitem__(1, f.resources[1] - 2), "resource .* bytes"),
            (lambda f: setattr(f, "zero", f.inline(b"\x01", True)), "nonzero or nonuniform"),
            (lambda f: setattr(f, "bad_perm", True), "projection transpose"),
            (lambda f: setattr(f, "disconnect", True), "token lookup"),
            (lambda f: setattr(f, "wrong_head", True), "tied logits head"),
            (lambda f: setattr(f, "extra_constant", True), "unattributed decoder constant"),
            (lambda f: setattr(f, "cache_layers", 2), "cache inventory"),
            (lambda f: f.resources.append(1), "unreferenced AICode resources"),
            (lambda f: f.prefill_weights.__setitem__(0, f.weights[2]), "prefill weights differ"),
        ]:
            with self.subTest(reason=reason):
                fixture = Fixture()
                change(fixture)
                with self.assertRaisesRegex(ValueError, reason):
                    cb.Bytecode(fixture.bytes()).inventory()

    def test_flattened_fp16_projection(self):
        fixture = Fixture()
        fixture.extra_projection = True
        with tempfile.TemporaryDirectory(suffix=".aimodel") as tmp:
            (Path(tmp) / "main.mlirb").write_bytes(fixture.bytes())
            with self.assertRaisesRegex(ValueError, "unattributed decoder constant"):
                mb.read_model(tmp)

    def test_shared_inline_payload(self):
        _, census = cb.Bytecode(Fixture(8, 4).bytes()).inventory()
        self.assertEqual(census["Int4"], 6 * 256 * 256)
        self.assertEqual(census["Int8"], 256 * 256 + 1)

    def test_distinct_prefill_offset_payload(self):
        fixture = Fixture()
        rows, _ = cb.Bytecode(fixture.bytes()).inventory()
        before = sum(r["metadata_bits"] for r in rows)
        fixture = Fixture()
        fixture.prefill_zero = len(fixture.attrs)
        fixture.attrs.append(fixture.attrs[fixture.zero])
        rows, census = cb.Bytecode(fixture.bytes()).inventory()
        self.assertEqual(sum(r["metadata_bits"] for r in rows), before + 8)
        self.assertEqual(census["Int8"], 256 * 256 + 2)

    def test_aliased_projections(self):
        fixture = Fixture()
        fixture.weights[4] = fixture.weights[3]
        with self.assertRaisesRegex(ValueError, "aliased decoder resources|unreferenced AICode resources"):
            cb.Bytecode(fixture.bytes()).inventory()

    def test_manifest_controls_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "unused.aimodel").mkdir()
            meta = {"assets": {"main": "chosen.aimodelc"}, "language": {"vocab_size": 256}}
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

    def test_hash_and_truncation(self):
        with tempfile.TemporaryDirectory(suffix=".aimodel") as tmp:
            root = Path(tmp)
            path = root / "main.mlirb"
            data = Fixture().bytes()
            path.write_bytes(data)
            (root / "main.hash").write_bytes(hashlib.sha256(data).digest())
            mb.read_model(tmp)
            path.write_bytes(data[:-1])
            with self.assertRaisesRegex(ValueError, "main.hash mismatch"):
                mb.read_model(tmp)
            (root / "main.hash").write_bytes(hashlib.sha256(data[:-1]).digest())
            with self.assertRaisesRegex(ValueError, "truncated"):
                mb.read_model(tmp)

    def test_manifest_vocabulary_and_misleading_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            asset = root / "w8.aimodel"
            asset.mkdir()
            (asset / "main.mlirb").write_bytes(Fixture().bytes())
            manifest = root / "metadata.json"
            meta = {"assets": {"main": asset.name}, "compression": "w8", "language": {"vocab_size": 256}}
            manifest.write_text(json.dumps(meta))
            self.assertEqual(mb.read_model(tmp)["set"], "w4h8")
            meta["language"]["vocab_size"] = 257
            manifest.write_text(json.dumps(meta))
            with self.assertRaisesRegex(ValueError, "vocabulary"):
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
        # The bytecode census counts the physically stored splat once, rather than
        # the logical expanded shape reported by coreai-core's old storage census.
        counts = result["storage_types"]
        self.assertEqual(counts[f"Int{width}"], 440401920 if width == 4 else 595984385)

    @unittest.skipUnless(W4H8.is_dir(), "missing w4h8 export")
    def test_w4h8(self):
        self.check_bundle(W4H8, 4, "w4h8", 5.544)

    @unittest.skipUnless(W8.is_dir(), "missing w8 export")
    def test_w8(self):
        self.check_bundle(W8, 8, "w8", 8.5)

    def test_other_pilot_bundles(self):
        # Complement the two 0.6B formats above with the newly admitted
        # all-INT4 and larger mixed-width layouts. The real-file checker covers all ten bundles.
        for model, variant, body, table, table_width in (
                ("Qwen3-1.7B", "w4", 1409286144, 311164928, 4),
                ("Qwen3-4B", "w4h8", 3633315840, 388956160, 8)):
            with self.subTest(model=model, variant=variant):
                path = FIXTURES / f"{model}-CoreAI-macOS-{variant}-ctx2048"
                if not path.is_dir():
                    self.skipTest(f"missing pilot bundle {path.name}")
                result = mb.read_model(str(path))
                for role, count, bits in (("body", body, 4), ("embedding", table, table_width)):
                    g = result["groups"][role]
                    self.assertEqual((g["weights"], g["width"], g["bpw"]),
                                     (count, str(bits), bits + 0.5))
                expected = round((body * 4.5 + table * (table_width + 0.5)) / (body + table), 3)
                self.assertEqual(result["bpw"], expected)
                self.assertTrue(result["tied_head"])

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

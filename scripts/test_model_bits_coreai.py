"""Core AI source-bytecode checks using small, generated resources (stdlib only)."""
import hashlib
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import coreai_bytecode
import model_bits as mb
import model_files as mf

# One layer, 256 wide: two query heads and one key and value head of 128.
TINY = {"model_type": "qwen3", "hidden_size": 256, "intermediate_size": 256, "num_attention_heads": 2, "num_key_value_heads": 1,
        "head_dim": 128, "num_hidden_layers": 1, "vocab_size": 256, "tie_word_embeddings": True}
PRODUCER = {"producer": "coreai-core 1.0.0b3"}
CONST, QUANT, MATMUL = "primitive.constant_v1", "primitive.blockwise_shift_scale_v2", "broadcasting_batch_matmul_v1"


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
    """One fused-QKV layer, 256-wide hidden state and a shared vocabulary table. `change` alters one thing in it."""
    GRAPHS = 2

    def __init__(self, embedding=8, width=4, group=32, change="", cache=16, cache_layout=None):
        self.cache = cache  # tokens the caches hold, None = open
        self.cache_layout = cache_layout
        self.strings = ["aicode"]
        self.names, self.attrs, self.types, self.properties, self.resources = [], [b"\x5d"], [], [], []
        self.perm = self.inline(struct.pack("<II", 1, 0), False)
        self.zero = self.inline(b"\0", True)
        self.bias = self.inline(b"\0\0", True)
        self.group, self.change = group, change
        self.weights = [self.weight(shape, embedding if i == 0 else 8 if i == 5 and change == "thrown away" else width) for i, shape in enumerate(
            [(256, 256), (512, 256), (256, 256), (256, 256), (256, 256), (256, 256)])]
        self.norms = [(shape, self.resource(2 * mb.numel(shape))) for shape in ((256,), (3, 1, 128), (256,), (256,))]
        self.halves = [self.resource(256 * 128 * 2) for _ in range(2)] if change == "pieces" else []
        self.extra = self.weight((256, 256), 4) if change in ("one more", "own prefill weights") else None

    def weight(self, shape, bits):
        return shape, bits, self.resource(mb.numel(shape) * bits // 8), self.resource(mb.numel(shape) // self.group * 2)

    @staticmethod
    def intern(items, value):
        if value not in items:
            items.append(value)
        return items.index(value)

    def typ(self, shape, dtype, layout=None):
        scalar = self.intern(self.types, var(dtype))
        dims = [2 ** 64 - 1 if d is None else 2 * d for d in shape]
        tensor = [2, len(dims), *dims, scalar] if layout is None else [3, len(dims), *dims, scalar, layout]
        return self.intern(self.types, vector(tensor))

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
        token, activation = self.typ((1, 1), 18), self.typ((1, 1, 256), 7)
        handle = self.intern(self.types, vector([31, self.typ((1, 1, 1, self.cache, 128), 7, self.cache_layout)]))
        args = [token, token, handle, handle]
        ops, values = [], len(args)

        def add(name, args=(), typ=None, props=None):
            nonlocal values
            ops.append(self.op(name, args, [] if typ is None else [typ], props))
            if typ is not None:
                values += 1
                return values - 1

        def constant(shape, dtype, attr, layout=None):
            return add(CONST, typ=self.typ(shape, dtype, layout), props=[attr])

        def matrix(weight):
            shape, bits, codes, scales = weight
            dtype, blocks = 20 if bits == 8 else 21, (shape[0], shape[1] // self.group)
            scale = constant(blocks, 7, scales)
            if self.change == "computed scales":
                scale = add("primitive.reshape_v2", [scale], self.typ(blocks, 7))
            layout = 0 if self.change == "weight layout" else None
            return add(QUANT, [constant(shape, dtype, codes, layout), scale, constant(blocks, dtype, self.zero),
                               constant(blocks, 7, self.bias)], self.typ(shape, 7)), shape

        def projection(weight, source):
            value, shape = weight
            transposed = add("primitive.transpose_v1", [value, perm], self.typ(shape[::-1], 7))
            return add(MATMUL, [source, transposed], self.typ((1, 1, shape[0]), 7))

        perm = constant((2,), 24, self.perm)
        table = matrix(self.weights[0])
        current = add("primitive.gather_nd_v1", [table[0], add("primitive.expand_dims_v1", [0], self.typ((1, 1, 1), 18))], activation)
        for shape, attr in self.norms:
            current = add("dataflow.invoke_v1", [current, constant(shape, 7, attr)], activation)
        weights = self.weights[1:] if main else [self.extra if self.change == "own prefill weights" else self.weights[1]]
        for i, weight in enumerate(weights[:-1] if self.change == "shape only" else weights):
            product = projection(matrix(weight), current)
            if self.change != "thrown away" or i < 4:
                current = product
        if main:
            if self.change == "pieces":  # a further 256x256 projection, put together from two stored halves
                halves = [constant((256, 128), 7, attr) for attr in self.halves]
                current = projection((add("primitive.concat_v1", halves, self.typ((256, 256), 7)), (256, 256)), current)
            elif self.change == "one more":
                current = projection(matrix(self.extra), current)
            elif self.change == "shape only":
                shape = add("primitive.get_shape_v2", [projection(matrix(self.weights[-1]), current)], self.typ((3,), 24))
                current = add("primitive.reshape_v2", [current, shape], activation)
            elif self.change == "splat":
                current = projection((constant((256, 256), 7, self.bias), (256, 256)), current)
        logits = projection(table, current) if main else current
        state = [add("dataflow.write_handle_v1", [h], handle) for h in (2, 3)]
        add("dataflow.output_v1", [*state, *([current if self.change == "no head" else logits] if main else [])])
        region = vector([1, values, len(ops) * 2 + 1, len(args)])
        region += b"".join(vector([t * 2 + 1, 0]) for t in args) + b"\0" + b"".join(ops)
        name = self.intern(self.strings, "main" if main else "prefill")
        props = [0] * 9
        props[5] = self.attr(vector([1, name]))
        return self.op("dataflow.graph_v1", props=props, region=region)

    def bytes(self):
        graphs = self.graph(True) + self.graph(False)
        root = var(2) + self.op("serialization.asset", props=[0, 0], region=vector([1, 0, 2 * self.GRAPHS]) + graphs)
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


class Static(Fixture):
    """The static form: the vocabulary table stands in a graph of its own, and each length and chunk has a graph. `widths`: of the seven
    matrices of the body, whose codes have a table of values for 8 outputs, or one for the matrix at 8 bits."""
    SHAPES = [(256, 256), (128, 256), (128, 256), (256, 256), (256, 256), (256, 256), (256, 256)]
    CODES = {4: 27, 6: 36, 8: 26}
    GRAPHS = 3

    def __init__(self, widths=(4,) * 7, change=""):
        super().__init__(change=change)
        self.resources = []
        self.attrs = self.attrs[:4]
        self.table = self.resource(256 * 256)
        self.body = []
        for i, ((n, cols), width) in enumerate(zip(self.SHAPES, widths)):
            groups = 1 if width == 8 else n // 8
            said = 8 if change == "said wrongly" and i == 0 else width  # codes of 4 bits under the type of 8, or the other way round
            self.body.append(((n, cols), said, groups, self.resource(n * cols * width // 8), self.resource(2 * groups * 2 ** said)))
        self.norms = [(shape, self.resource(2 * shape[0])) for shape in ((256,), (128,), (128,), (256,), (256,))]
        self.rotary = [self.resource(2 * 2048 * 128) for _ in range(2)]
        self.other = self.resource(256 * 256 // 2)
        self.codebook = self.resource(2 * 32 * 16)

    def graph_of(self, name, args, build):
        ops, types = [], [self.typ(*a) for a in args]

        def add(op, operands=(), typ=None, props=None):
            ops.append(self.op(op, operands, [] if typ is None else [self.typ(*typ)], props))
            if typ is not None:
                types.append(typ)
                return len(types) - 1
        build(add, lambda shape, dtype, attr: add(CONST, typ=(shape, dtype), props=[attr]))
        region = vector([1, len(types), len(ops) * 2 + 1, len(args)]) + b"".join(vector([t * 2 + 1, 0]) for t in types[:len(args)]) + b"\0" + b"".join(ops)
        props = [0] * 9
        props[5] = self.attr(vector([1, self.intern(self.strings, name)]))
        return self.op("dataflow.graph_v1", props=props, region=region)

    def load(self, add, constant):
        add("dataflow.output_v1", [constant((256, 1, 256), 20, self.table)])

    def step(self, add, constant, logits=True, own=False):
        x = 1
        rotary = [constant((2048, 128), 7, r) for r in self.rotary]
        add("dataflow.invoke_v1", [0, *rotary], ((1, 128), 7))
        for (shape, attr) in self.norms:
            x = add("primitive.broadcasting_mul_v1", [x, constant(shape, 7, attr)], ((1, 256, 1, 8), 7))
        for i, ((n, cols), width, groups, codes, values) in enumerate(self.body):
            if not logits and i > 3:
                break
            if own and i == 0:
                codes, values = self.other, self.codebook
            weights = add("primitive.lut_to_dense_v1", [constant((n, cols, 1, 1), self.CODES[width], codes), constant((groups, 1, 1, 1, 2 ** width, 1), 7, values)],
                          ((n, cols, 1, 1), 7))
            y = add("primitive.conv2d_v1", [x, weights], ((1, n, 1, 8), 7))
            x = y if not (self.change == "thrown away" and i == 6) else x
        if logits:
            whole = add("dataflow.copy_discarding_constraints_v1", [2], ((256, 1, 256), 20))
            scaled = add(QUANT, [whole, constant((), 7, self.bias), constant((), 20, self.zero), constant((), 7, self.bias)], ((256, 1, 256), 7))
            x = add("primitive." + MATMUL, [scaled, x], ((1, 256, 1, 8), 7))
        add("dataflow.output_v1", [x])

    def graph(self, main):
        args = [((1, 8), 18), ((1, 256, 1, 8), 7), ((256, 1, 256), 20)]
        if main:
            return self.graph_of("load_embeddings", [], self.load) + self.graph_of("extend_256_8", args, self.step)
        return self.graph_of("prompt_opt_256_8", args[:2], lambda *a: self.step(*a, logits=False, own=self.change == "own prompt weights"))

    def bytes(self):
        if self.change != "own prompt weights":
            del self.resources[-2:]
        return super().bytes()


class ClosedCount(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.asset = self.root / "tiny.aimodel"
        self.asset.mkdir()
        (self.asset / "metadata.json").write_text(json.dumps(PRODUCER))
        self.manifest = {"assets": {"main": "tiny.aimodel"}, "source": {"hf_model_id": "org/base"}}
        (self.root / "metadata.json").write_text(json.dumps(self.manifest))

    def read(self, fixture, config=TINY):
        (self.asset / "main.mlirb").write_bytes(fixture.bytes())
        return mb.read_coreai(self.root, config)

    def test_group_widths_and_tied_head(self):
        for width, embedding, group, s in [(4, 4, 32, "w4"), (4, 8, 32, "w4h8"), (8, 8, 32, "w8"), (4, 8, 64, "w4h8"), (8, 8, 16, "w8")]:
            with self.subTest(width=width, embedding=embedding, group=group):
                r = self.read(Fixture(embedding, width, group))
                self.assertEqual({g: (x["weights"], x["width"], x["bpw"]) for g, x in r["groups"].items()}, {
                    "body": (6 * 256 * 256, str(width), width + 16 / group), "embedding": (256 * 256, str(embedding), embedding + 16 / group)})
                self.assertTrue(r["tied_head"])
                self.assertEqual(mf.set_of(r), s)

    def test_the_shape_of_the_caches(self):
        """An open dimension is INT64_MIN in the file. Two caches in each graph; token and position are no state."""
        for cache, size in ((16, 16), (None, -2 ** 63)):
            (self.asset / "main.mlirb").write_bytes(Fixture(cache=cache).bytes())
            graphs, _ = coreai_bytecode.read(self.asset / "main.mlirb")
            self.assertEqual({g.name: g.states for g in graphs}, dict.fromkeys(("main", "prefill"), [(1, 1, 1, size, 128)] * 2))
            self.assertEqual(mf.set_of(mb.read_coreai(self.root, TINY)), "w4h8")

    def test_caches_with_layouts(self):
        def measured(fixture):
            bits = self.read(fixture)
            graphs, _ = coreai_bytecode.read(self.asset / "main.mlirb")
            return bits, {g.name: g.states for g in graphs}

        for cache in (16, None):
            with self.subTest(cache=cache):
                self.assertEqual(measured(Fixture(cache=cache, cache_layout=0)), measured(Fixture(cache=cache)))

    def test_a_cache_layout_must_exist(self):
        with self.assertRaisesRegex(ValueError, "invalid AICode tensor layout"):
            self.read(Fixture(cache_layout=1000))

    def test_constants_with_layouts_are_refused(self):
        with self.assertRaisesRegex(ValueError, "unsupported AICode tensor layout on a constant"):
            self.read(Fixture(change="weight layout"))

    def test_changed_graphs_are_refused(self):
        for change, reason in {
            "pieces": "Core AI: stored constants that are no weight of config.json: 2 of 256x128",
            "thrown away": "Core AI: the matrices in use are not those of config.json: 1 body 256x256 missing",
            "shape only": "1 body 256x256 missing",
            "one more": "1 body 256x256 too many",
            "own prefill weights": "no weight of config.json: 1 of 256x256",
            "splat": "no weight of config.json: 1 of 256x256",
            "computed scales": "Core AI: missing or invalid field or operand",
            "no head": "1 embedding and head 256x256 missing, 1 embedding 256x256 too many",
        }.items():
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, reason):
                self.read(Fixture(change=change))

    def test_static_form(self):
        r = self.read(Static())
        self.assertEqual({g: (x["weights"], x["width"], x["bpw"]) for g, x in r["groups"].items()},
                         {"body": (5 * 65536, "4", 4.125), "embedding": (65536, "8", 8.0)})  # 16 values of 16 bits for 8 x 256 codes; key and value are too small to count
        self.assertTrue(r["tied_head"])
        r = self.read(Static(widths=(6, 4, 4, 8, 6, 6, 6)))
        self.assertEqual(r["groups"]["body"]["widths"], {"6": 0.8, "8": 0.2})
        self.assertEqual(r["groups"]["body"]["width"], "mixed")

    def test_static_form_changed(self):
        for change, reason in {"said wrongly": "resource .* bytes, expected", "thrown away": "1 body 256x256 missing",
                               "own prompt weights": "a graph that reads the prompt has weights of its own"}.items():
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, reason):
                self.read(Static(change=change))

    def test_constants_that_do_not_fit(self):
        for change, reason in [
            (lambda f: f.resources.__setitem__(0, f.resources[0] - 1), "resource .* bytes"),
            (lambda f: f.resources.append(5000), "no weight of config.json: 1 of 5000"),
            (lambda f: f.norms.pop(), "missing vectors of config.json"),
            (lambda f: f.weights.__setitem__(4, f.weights[3]), "share one stored constant"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                fixture = Fixture()
                change(fixture)
                self.read(fixture)

    def test_another_config_or_exporter(self):
        for config, reason in (({**TINY, "num_hidden_layers": 2}, "missing"), ({**TINY, "tie_word_embeddings": False}, "1 head 256x256 missing"),
                               ({**TINY, "vocab_size": 257}, "257x256 missing"), ({**TINY, "model_type": "gemma4"}, "no known export")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.read(Fixture(), config)
        (self.asset / "metadata.json").write_text(json.dumps({"producer": "coreai-core 2.0"}))
        with self.assertRaisesRegex(ValueError, "exported by coreai-core 2.0: only exports of"):
            self.read(Fixture())

    def test_base_model_of_the_manifest(self):
        with patch.object(mb, "repo_json", return_value=TINY) as config:
            self.read(Fixture())
            config.assert_not_called()
            self.assertEqual(mb.read_model(str(self.root))["groups"]["body"]["bpw"], 4.5)
        config.assert_called_once_with("org/base")
        with self.assertRaisesRegex(ValueError, "names no base model"):
            mb.read_model(str(self.asset))

    def test_manifest_controls_dispatch(self):
        for changes, reason in (({"assets": {"main": "chosen.aimodelc"}}, "compiled-opaque"), ({"assets": {"main": "gone.aimodel"}}, "missing source"),
                                ({"auxiliary_assets": {"per_layer_embeddings": "extra.safetensors"}}, "per-layer")):
            (self.root / "metadata.json").write_text(json.dumps({**self.manifest, **changes}))
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                mb.read_model(str(self.root))

    def test_hash_and_truncation(self):
        data = Fixture().bytes()
        (self.asset / "main.hash").write_bytes(hashlib.sha256(data).digest())
        self.read(Fixture())
        (self.asset / "main.mlirb").write_bytes(data[:-1])
        with self.assertRaisesRegex(ValueError, "main.hash mismatch"):
            mb.read_coreai(self.root, TINY)
        (self.asset / "main.hash").write_bytes(hashlib.sha256(data[:-1]).digest())
        with self.assertRaisesRegex(ValueError, "truncated"):
            mb.read_coreai(self.root, TINY)


# Real bundles are large: COREAI_FIXTURES names a folder that holds some of them, as NAME-CoreAI-macOS-SET-ctx2048/.
FIXTURES = Path(os.environ.get("COREAI_FIXTURES", Path(__file__).resolve().parents[2] / "fixtures"))


class RealBundles(unittest.TestCase):
    # The numbers of weights of the base models' body and table, from their own safetensors.
    WEIGHTS = {"Qwen3-0.6B": (440401920, 155582464), "Qwen3-1.7B": (1409286144, 311164928), "Qwen3-4B": (3633315840, 388956160)}

    def test_real_bundles(self):
        from test_model_bits_pte import CONFIGS
        found = [(FIXTURES / f"{m}-CoreAI-macOS-{s}-ctx2048", m, s) for m in self.WEIGHTS for s in ("w4", "w4h8", "w8")]
        found = [x for x in found if x[0].is_dir()]
        if not found:
            self.skipTest("no real Core AI bundle here")
        for path, model, s in found:
            with self.subTest(bundle=path.name):
                r = mb.read_coreai(path, CONFIGS[model])
                self.assertEqual((mf.set_of(r), r["tied_head"]), (s, True))
                for group, n, width in zip(("body", "embedding"), self.WEIGHTS[model], {"w4": (4, 4), "w4h8": (4, 8), "w8": (8, 8)}[s]):
                    g = r["groups"][group]
                    self.assertEqual((g["weights"], g["bpw"]), (n, width + 0.5))  # blocks of 32 with an FP16 scale


class Flat:
    """A FlatBuffer of tables: {slot: whole number, text, bytes, or a list of tables}. Every field takes eight bytes."""
    def __init__(self, root, mark):
        self.data = bytearray(4) + mark
        self.data[:4] = struct.pack("<I", self.table(root))

    def table(self, fields):
        place = {slot: 4 + 8 * i for i, slot in enumerate(fields)}
        start = len(self.data)
        self.data += struct.pack(f"<{3 + max(fields)}H", 6 + 2 * max(fields), 4 + 8 * len(fields), *(place.get(slot, 0) for slot in range(max(fields) + 1)))
        at = len(self.data)
        self.data += struct.pack("<i", at - start) + bytes(8 * len(fields))
        for slot, value in fields.items():
            here = at + place[slot]
            self.data[here:here + 8] = struct.pack("<Q", value if isinstance(value, int) else self.vector(value) - here)
        return at

    def vector(self, value):
        at = len(self.data)
        if isinstance(value, (str, bytes)):
            value = value.encode() if isinstance(value, str) else value
            self.data += struct.pack("<I", len(value)) + value
            return at
        self.data += struct.pack("<I", len(value)) + bytes(4 * len(value))
        for i, one in enumerate(value):
            here = at + 4 + 4 * i
            self.data[here:here + 4] = struct.pack("<I", self.table(one) - here)
        return at


def told(name, at, size, step=8):
    """What an operator that hands a graph to a chip is told: where its program stands, and which part of it to run. A FlexBuffers map,
    whose numbers take `step` bytes each."""
    form, kind = {1: "B", 2: "H", 4: "I", 8: "Q"}[step], {1: 0, 2: 1, 4: 2, 8: 3}[step]
    data, keys = bytearray(), []
    for key in (b"bytecode_offset", b"bytecode_size", b"name"):
        keys.append(len(data))
        data += key + b"\0"
    data += bytes([len(name)])
    text = len(data)
    data += name.encode() + b"\0"
    data += struct.pack("<" + form, 3)
    first = len(data)
    for key in keys:
        data += struct.pack("<" + form, len(data) - key)
    data += struct.pack("<3" + form, len(data) - first, step, 3)
    values = len(data)
    data += struct.pack("<2" + form, at, size)
    data += struct.pack("<" + form, len(data) - text) + bytes([8 + kind, 8 + kind, 20])
    return bytes(data + bytes([len(data) - values, 36 + kind, 1]))


class Bytes:
    """A file in memory, read as model_bits reads one."""
    def __init__(self, data):
        self.data, self.size = data, len(data)

    def read(self, pos, size):
        if pos + size > self.size:
            raise ValueError(f"short read at {pos}")
        return self.data[pos:pos + size]

    def prefetch(self, positions):
        pass


class PrefillFirst(Fixture):
    """The graph that only fills the caches stands before the one that answers. It uses none of the matrices that it holds."""
    def graph(self, main):
        return super().graph(not main)


class InsideLiteRtLm(unittest.TestCase):
    """A decoder whose graphs hold no weight: one operator of each hands everything to a Core AI program that stands behind them."""
    def section(self, program, names=("main", "prefill"), producer="coreai-core 1.0.0", mark=b"LCAI", tell=told, without=()):
        """`tell`: what each operator is told. `without`: files that the program does not have."""
        files = {"main.hash": bytes(32), "main.mlirb": program, "metadata.json": json.dumps({"producer": producer}).encode()}
        files = {k: v for k, v in files.items() if k not in without}
        data, places = b"".join(files.values()), []
        for name, text in files.items():
            places.append({0: name, 1: sum(p[2] for p in places), 2: len(text)})
        size = len(Flat({0: 1, 1: 0, 2: places}, mark).data)
        data = struct.pack("<I", size) + Flat({0: 1, 1: 4 + size, 2: places}, mark).data + data

        def graphs(at):
            return bytes(Flat({1: [{1: "DISPATCH_OP", 3: 32}, {1: "OF_ANOTHER", 3: 32}],
                               2: [{3: [{0: 0, 5: tell(name, at, len(data))}, {0: 1, 5: told("third", at + 1, 1)}]} for name in names]}, b"TFL3").data)
        return Bytes(graphs(len(graphs(0))) + data)

    def weights(self, *args, **more):
        source = self.section(*args, **more)
        return mb.program_weights(source, 0, source.size)

    def test_its_matrices(self):
        """Each once, however many graphs read it, with its width and with the bytes of its scales."""
        for group, form in ((32, "block 32"), (256, "per channel")):
            found = self.weights(Fixture(group=group).bytes())
            self.assertEqual([([256, 256], 4, "INT4 " + form)] * 4 + [([256, 256], 8, "INT8 " + form), ([512, 256], 4, "INT4 " + form)],
                             sorted((w["shape"], w["width"], w["form"]) for w in found))
            self.assertEqual(8 * (512 * 256 // 2 + 512 * 256 // group * 2) + 24, next(w["bits"] for w in found if w["shape"] == [512, 256]))
        self.assertEqual(found, self.weights(PrefillFirst(group=256).bytes()))
        self.assertEqual(found, self.weights(Fixture(group=256).bytes(), names=("main",)))
        self.assertEqual([], mb.tflite_weights(self.section(Fixture().bytes()), 0, 2 ** 30))

    def test_what_each_is_for(self):
        """As in a graph of TFLite: a table is looked up, a matrix is multiplied, and the table of a tied model is both."""
        both, multiplied = {mb.OP_GATHER, mb.OP_FULLY_CONNECTED}, {mb.OP_FULLY_CONNECTED}
        for change, table in (("", both), ("no head", {mb.OP_GATHER})):
            self.assertEqual([table] + [multiplied] * 5, [w["readers"] for w in self.weights(Fixture(change=change).bytes())])

    def test_a_small_program(self):
        """A matrix can be what a graph gives itself, and a program can have none."""
        def op(name, operands, results=()):
            return SimpleNamespace(name=name, operands=operands, results=results)

        def weights(constants, *ops):
            graph = SimpleNamespace(name="main", constants=constants, nested=[], ops=ops)
            with patch.object(coreai_bytecode, "read", return_value=([graph], {c.key: c.bytes for c in constants.values()})):
                return self.weights(b"", names=("main",))
        stored = {0: SimpleNamespace(key="codes", shape=(256, 256), dtype=21, bytes=32768), 1: SimpleNamespace(key="scales", shape=(256, 8), dtype=7, bytes=4096)}
        self.assertEqual([("codes", 4, {mb.OP_FULLY_CONNECTED})],
                         [(w["name"], w["width"], w["readers"]) for w in weights(stored, op(QUANT, (0, 1), (2,)), op("dataflow.output_v1", (2,)))])
        with self.assertRaisesRegex(ValueError, "a program without a matrix with stored scales"):
            weights({}, op("dataflow.output_v1", ()))

    def test_numbers_of_any_size(self):
        for step in (1, 2, 4, 8):
            self.assertEqual({"bytecode_offset": 90, "bytecode_size": 200, "name": "main"}, mb.flex_map(told("main", 90, 200, step)))
        whole = told("main", 90, 200)
        for at, kind in ((-4, 24), (-5, 16), (-2, 0x2b)):       # a number behind an address, a name, a list in place of the map
            with self.subTest(at), self.assertRaisesRegex(ValueError, "kind|no FlexBuffers map"):
                mb.flex_map(whole[:at] + bytes([kind]) + whole[at + 1:])

    def test_a_part_of_a_file(self):
        """It ends where it ends, before and behind."""
        part = mb.Part(Bytes(b"0123456789"), 3, 4)
        self.assertEqual((4, b"3456", b"56", 1, -1, ord("6")), (len(part), part[:], part[2:9], part.find(b"4", 0, 4), part.find(b"7", 0, 9), part[3]))
        for at in (-1, 4):
            with self.assertRaises(IndexError):
                part[at]
        with self.assertRaises(ValueError):
            part[::2]

    def test_the_whole_file(self):
        """The table that looks up tokens stands in a section of its own, and tells which matrix is the head."""
        decoder = self.section(Fixture().bytes())
        table = dict(name="t", shape=[512, 256], n=512 * 256, width=2, bits=2 * 512 * 256, form="INT2", readers={mb.OP_GATHER}, key=("buf", 1), group="", helper=False)
        sections = [dict(begin=0, end=decoder.size, kind=3, items={"model_type": kind}) for kind in ("tf_lite_embedder", "tf_lite_prefill_decode")]
        with patch.object(mb, "litertlm_sections", return_value=sections), patch.object(mb, "tflite_weights", side_effect=[[table], []]), \
                patch.object(mb, "program_weights", side_effect=[[], mb.program_weights(decoder, 0, decoder.size)]):
            groups = mb.read_litertlm(decoder)["groups"]
        self.assertEqual({"body": {"4": .8, "8": .2}, "embedding": {"2": 1}, "head": {"4": 1}}, {k: g["widths"] for k, g in groups.items()})
        beside = dict(table, name="mask", shape=[256, 256], n=65536, width=32, bits=2 ** 21, form="FLOAT32", readers={9}, key=("buf", 2))
        with patch.object(mb, "litertlm_sections", return_value=sections), patch.object(mb, "tflite_weights", side_effect=[[table], [beside]]), \
                patch.object(mb, "program_weights", side_effect=[[], mb.program_weights(decoder, 0, decoder.size)]), \
                self.assertRaisesRegex(ValueError, "section tf_lite_prefill_decode holds large weights beside a Core AI program"):
            mb.read_litertlm(decoder)

    def test_no_place_is_told(self):
        """The places of the weights are asked to say whether two files hold the same ones."""
        decoder = self.section(Fixture().bytes())
        with self.assertRaisesRegex(ValueError, "their places are not told"):
            mb.weight_places(decoder, [dict(begin=0, end=decoder.size, kind=3, items={"model_type": "tf_lite_prefill_decode"})])

    def test_what_is_not_read(self):
        """A number is given only where all of it is accounted for."""
        self.assertEqual([], self.weights(b"", mark=b"QNNC"))       # compiled for a chip
        for tell in (lambda *_: b"", lambda *_: b"for its maker", lambda name, at, size: told(name, 10 ** 9, size),
                     lambda name, at, size: told(name, at, size).replace(b"name", b"mane")):
            self.assertEqual([], self.weights(Fixture().bytes(), tell=tell))        # another maker's words, or a place outside the file
        spare = Fixture()
        spare.resource(mb.LEFT_OVER)
        self.assertEqual(6, len(self.weights(spare.bytes())))
        spare.resource(1)
        odd = Fixture(group=85)     # three scales for 256 columns
        for i, (shape, *_) in enumerate(odd.weights):
            odd.resources[2 * i + 1] = 2 * shape[0] * 3
        for said, program, more in (
                ("exported by coreai-core 9", Fixture(), dict(producer="coreai-core 9")),
                ("a program without its source", Fixture(), dict(without=("main.mlirb",))),
                ("a program without its source", Fixture(), dict(without=("metadata.json",))),
                ("the scales do not match their matrix", odd, {}),
                ("more than one program in a section", Fixture(), dict(tell=lambda name, at, size: told(name, at, size - (name == "main")))),
                ("runs a graph that the program does not have", Fixture(), dict(names=("main", "prefill", "third"))),
                ("a stored constant of 256x256 that is no matrix in use with stored scales", Fixture(change="thrown away"), {}),
                ("a stored constant of .* that is no matrix in use with stored scales", Fixture(change="computed scales"), {}),
                ("stored constants that no graph reads", Fixture(change="own prefill weights"), dict(names=("main",))),
                ("stored constants that no graph reads", spare, {})):
            with self.subTest(said), self.assertRaisesRegex(ValueError, said):
                self.weights(program.bytes(), **more)

    def test_a_folder_of_the_newest_maker(self):
        """Its form is known inside a LiteRT-LM file alone."""
        with self.assertRaisesRegex(ValueError, "exported by coreai-core 1.0.0: only exports of .* 1.0.0b3 are read"):
            mb._known("coreai-core 1.0.0")

    def test_the_network_fails(self):
        """That is no word on the file, which can be read a minute later."""
        program = Fixture().bytes()
        source = self.section(program)
        first = source.data.index(program)

        def read(pos, size):
            if first <= pos < first + len(program):
                raise ConnectionError("no answer")
            return Bytes.read(source, pos, size)
        with patch.object(source, "read", read), self.assertRaisesRegex(ConnectionError, "no answer"):
            mb.program_weights(source, 0, source.size)
        with self.assertRaisesRegex(ValueError, "malformed or unsupported"):
            coreai_bytecode.read(Path("no such file"))


if __name__ == "__main__":
    unittest.main()

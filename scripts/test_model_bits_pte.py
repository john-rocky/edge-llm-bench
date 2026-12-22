"""PTE reader checks. No network, runtime package or fixture copies required."""
import os
import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_bits as mb
import model_files as mf


# The two real exports are large. PTE_FIXTURES can override the local fixture folder;
# tests are skipped when their export is absent.
FIXTURES = Path(os.environ.get("PTE_FIXTURES", Path(__file__).resolve().parents[2] / "fixtures"))
TESTDATA = Path(__file__).resolve().parent / "testdata"
XNN = FIXTURES / "Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte"
MLX = FIXTURES / "Qwen3-0.6B-ET1.5.1-mlx-4w-emb8-ctx2048.pte"


class Memory:
    def __init__(self, data):
        self.data, self.size = data, len(data)

    def read(self, pos, size):
        return self.data[pos:pos + size]

    def prefetch(self, positions):
        pass


def overlay_read(src, changes):
    read = src.read

    def edited(pos, size):
        data = read(pos, size)
        for offset, replacement in changes:
            left, right = max(pos, offset), min(pos + size, offset + len(replacement))
            if left < right:
                data = data[:left-pos] + replacement[left-offset:right-offset] + data[right-pos:]
        return data

    return edited


class DelegateProgram(mb._Pte):
    """Supply just the storage map normally resolved from the outer Program."""
    def __init__(self, data, named=None):
        self.src = Memory(data)
        self.named = named or {}
        self.used = set()
        self.audit = []


class ProgramFixture:
    """Small ET12 Program with inline constants and serialized kernel operands."""

    def __init__(self):
        self.data = bytearray(b"\0\0\0\0ET12")
        self.values = []
        self.buffers = [b""]
        self.ops = []
        self.calls = []
        self.tokens = self.tensor([1, 1], 4)
        self.position = self.tensor([1], 4)
        self.logits = self.tensor([1, 1, 320], 6)
        self.codes = self.tensor([320, 256], 1, self.storage(320 * 256))
        self.scales = self.tensor([320], 6, self.storage(320 * 4))
        self.activation = self.tensor([1, 1, 256], 6)
        self.kernel("quantized_decomposed::embedding_byte", "dtype_out",
                    [self.codes, self.scales, self.value(1), self.integer(-128),
                     self.integer(127), self.tokens, self.integer(6),
                     self.activation, self.activation])

    def append(self, data):
        pos = len(self.data)
        self.data.extend(data)
        return pos

    def align(self):
        self.data.extend(bytes((-len(self.data)) % 8))

    def reference(self, pos, create):
        target = create()
        struct.pack_into("<I", self.data, pos, target - pos)

    def table(self, fields):
        def create():
            self.align()
            slots = max(fields, default=-1) + 1
            size = 8 * (slots + 1)
            vt = self.append(struct.pack("<HH", 4 + 2 * slots, size))
            self.append(struct.pack("<" + "H" * slots,
                                    *(8 * (i + 1) if i in fields else 0 for i in range(slots))))
            self.align()
            pos = self.append(bytes(size))
            struct.pack_into("<i", self.data, pos, pos - vt)
            for slot, value in fields.items():
                offset = pos + 8 * (slot + 1)
                if callable(value):
                    self.reference(offset, value)
                else:
                    self.data[offset:offset + len(value)] = value
            return pos
        return create

    def vector(self, values, fmt=None):
        def create():
            self.align()
            pos = self.append(struct.pack("<I", len(values)))
            if fmt:
                self.append(struct.pack("<" + fmt * len(values), *values))
            else:
                self.append(bytes(4 * len(values)))
                for i, value in enumerate(values):
                    self.reference(pos + 4 + 4 * i, value)
            return pos
        return create

    def string(self, value):
        return self.vector(value.encode(), "B")

    def storage(self, n):
        self.buffers.append(bytes(n))
        return len(self.buffers) - 1

    def value(self, tag, fields=None):
        self.values.append(self.table({0: bytes([tag]), 1: self.table(fields or {})}))
        return len(self.values) - 1

    def integer(self, n):
        return self.value(2, {0: struct.pack("<q", n)})

    def tensor(self, shape, dtype, idx=0):
        return self.value(5, {0: bytes([dtype]), 2: self.vector(shape, "i"),
                              3: self.vector(list(range(len(shape))), "B"),
                              5: struct.pack("<I", idx)})

    def kernel(self, name, overload, args):
        self.ops.append(self.table({0: self.string(name), 1: self.string(overload)}))
        self.calls.append(self.table({0: b"\x01", 1: self.table({
            0: struct.pack("<i", len(self.ops) - 1), 1: self.vector(args, "i")})}))

    def source(self):
        plan = self.table({0: self.string("forward"), 2: self.vector(self.values),
                           3: self.vector([self.tokens, self.position], "i"),
                           4: self.vector([self.logits], "i"),
                           5: self.vector([self.table({2: self.vector(self.calls)})]),
                           6: self.vector(self.ops),
                           7: self.vector([self.table({0: self.string("XnnpackBackend")})])})
        root = self.table({1: self.vector([plan]), 2: self.vector([
            self.table({0: self.vector(data, "B")}) for data in self.buffers])})
        struct.pack_into("<I", self.data, 0, root())
        return Memory(self.data)


class Synthetic(unittest.TestCase):
    def test_embedding_scale_buffer_alias(self):
        f = ProgramFixture()
        alias = f.tensor([320], 6, 2)
        out = f.tensor([], 6)
        f.kernel("aten::mean", "out", [alias, f.value(1), f.value(3), f.value(1), out, out])
        with self.assertRaisesRegex(ValueError, "ambiguous PTE embedding or rotary constant consumers"):
            mb.read_pte(f.source())

    def test_extra_flat_packed_projection(self):
        f = ProgramFixture()
        packed = f.tensor([32768], 0, f.storage(32768))
        reshaped = f.tensor([256, 128], 0)
        matrix = f.tensor([256, 256], 6)
        out = f.tensor([1, 1, 256], 6)
        f.kernel("executorch_prim::et_view", "default",
                 [packed, f.value(7, {0: f.vector([256, 128], "i")}), reshaped])
        f.kernel("quantized_decomposed::unpack", "out", [reshaped, matrix, matrix])
        f.kernel("aten::matmul", "out", [f.activation, matrix, out, out])
        with self.assertRaisesRegex(ValueError, "unclassified PTE constant matrix"):
            mb.read_pte(f.source())

    def test_rotary_shaped_constant_used_elsewhere(self):
        f = ProgramFixture()
        table = f.tensor([2048, 32], 6, f.storage(2048 * 32 * 4))
        indices = f.value(11, {0: f.vector([f.position], "i")})
        indexed = f.tensor([1, 32], 6)
        f.kernel("aten::index", "Tensor_out", [table, indices, indexed, indexed])
        out = f.tensor([], 6)
        f.kernel("aten::mean", "out",
                 [indexed, f.value(1), f.value(3), f.value(1), out, out])
        with self.assertRaisesRegex(ValueError, "unclassified rotary table path"):
            mb.read_pte(f.source())

    def test_packed_embedding_shapes_and_bpw(self):
        for packed, scales, width, expected, form in (
                ([256, 128], [256, 8], 4, [256, 256], "INT4 group 32"),
                ([256, 128], [256, 4], 4, [256, 256], "INT4 group 64"),
                ([256, 256], [256], 8, [256, 256], "INT8 per row")):
            with self.subTest(width=width, scales=scales):
                shape, actual_form = mb._pte_embedding_shape(packed, scales, width)
                self.assertEqual((shape, actual_form), (expected, form))
                codes = mb.numel(packed)
                metadata = mb.numel(scales) * 4
                pte = DelegateProgram(bytes(codes + metadata))
                pte.add("embedding", shape, width, form, (0, codes), [(codes, metadata)], "lookup", 0)
                row, = pte.audit
                self.assertEqual((row["code_bits"] + row["metadata_bits"]) / mb.numel(shape),
                                 width + 32 * mb.numel(scales) / mb.numel(shape))
        for packed, scales, width in (([256, 128], [256, 7], 4), ([256, 128], [255, 8], 4),
                                      ([256, 128], [256], 4), ([256, 256], [256, 1], 8)):
            with self.subTest(packed=packed, scales=scales), self.assertRaisesRegex(ValueError, "embedding"):
                mb._pte_embedding_shape(packed, scales, width)

    def test_scalar_alignment(self):
        pte = DelegateProgram(struct.pack("<f", 0.000001) + bytes(12))
        pte.constants = [(0, 0), (0, 16)]
        self.assertEqual(mb._pte_constant_extent(pte, 1, [], 6), (0, 16))
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            mb._pte_constant_extent(pte, 1, [1], 6)
        pte.src = Memory(pte.src.data[:-1] + b"\x01")
        with self.assertRaisesRegex(ValueError, "size mismatch"):
            mb._pte_constant_extent(pte, 1, [], 6)

    def inventory(self, body, layers, vocab=320, hidden=256, hybrid=0):
        pte = DelegateProgram(b"")
        pte.hybrid_layers = hybrid
        pte.full_attention_layers = layers - hybrid
        pte.depthwise_filters = [768] * hybrid
        pos = 0
        for role, shape in [("embedding", [vocab, hidden])] + [("body", s) for s in body] + [("head", [vocab, hidden])]:
            size = mb.numel(shape) // 2
            pte.add(role, shape, 4, "group 32", (pos, size), [], "projection", pos)
            pos += size
        return pte.result("XnnpackBackend", layers, vocab)

    def test_dense_inventory_from_shapes(self):
        layer = [[128, 256], [128, 256], [512, 256], [256, 512], [768, 256], [768, 256], [256, 768]]
        model = self.inventory(layer * 2, 2)
        self.assertEqual(model["groups"]["embedding"]["weights"], 320 * 256)
        with self.assertRaisesRegex(ValueError, "inventory"):
            self.inventory(layer, 2)
        with self.assertRaisesRegex(ValueError, "inventory"):
            self.inventory(layer + [[256, 512]] + layer[1:], 2)

    def test_hybrid_inventory_from_shapes(self):
        tail = [[512, 256], [512, 256], [256, 512]]
        delta = [[768, 256], [256, 256], [4, 256], [4, 256], [256, 256]] + tail
        attention = [[512, 256], [128, 256], [128, 256], [256, 256]] + tail
        model = self.inventory(delta + attention, 2, hybrid=1)
        self.assertEqual(len(model["audit"]), 17)
        # The two tiny gate projections participate in inventory verification but not bpw.
        self.assertEqual(model["groups"]["body"]["weights"], sum(mb.numel(s) for s in delta + attention if mb.numel(s) >= mb.MIN_WEIGHTS))
        with self.assertRaisesRegex(ValueError, "inventory|full-attention"):
            self.inventory(delta + attention[:-1], 2, hybrid=1)

    def test_bad_headers(self):
        for data, reason in [
            (b"\x00" * 8, "identifier"),
            (struct.pack("<I4s4s", 64, b"ET12", b"eh01"), "extended header"),
            (struct.pack("<I4s4sIQQQ", 64, b"ET12", b"eh00", 32, 128, 128, 1), "truncated"),
            (struct.pack("<I4sI", 4096, b"ET12", 0), "outside"),
            (struct.pack("<I4sHHi", 12, b"ET12", 3, 4, 4), "vtable"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                mb.read_pte(Memory(data))

    def test_empty_program(self):
        # ET12 Program with only a constant_buffer vector and its empty index 0.
        data = (struct.pack("<I4s6H", 20, b"ET12", 10, 8, 0, 0, 4, 0)
                + struct.pack("<4I", 12, 4, 1, 12)
                + struct.pack("<4H3I", 6, 8, 4, 0, 8, 4, 0))
        with self.assertRaisesRegex(ValueError, "missing PTE decoder"):
            mb.read_pte(Memory(data))

    def test_invalid_delegate_regions(self):
        for reader, data, reason in [
            (mb._pte_xnn, struct.pack("<4x4sHIIIQ", b"XH00", 30, 32, 16, 40, 0), "wrapper offsets"),
            (mb._pte_mlx, struct.pack("<4x4sQQ", b"MLX0", 24, 64), "format-unverified"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                reader(DelegateProgram(data), (0, len(data)), [], {}, 0)

    def test_xnn_channel_filter(self):
        # v1.5.1 XN01 graph and XH00 header. Append the two constant ranges.
        data = bytearray((TESTDATA / "et151_xnn_channel_header.bin").read_bytes()) + bytes(65536 + 1024)
        program = DelegateProgram(data)
        args = (program, (0, len(data)), [0, 1], [[1, 256], [1, 256]], 1)
        mb._pte_xnn(*args)
        row, = program.audit
        self.assertEqual((row["role"], row["width"], row["shape"]), ("head", 8, [256, 256]))
        self.assertEqual(row["metadata"], [(544 + 65536, 1024)])
        struct.pack_into("<Q", data, 136, 65537)  # scales extend one byte past the constant region
        with self.assertRaisesRegex(ValueError, "outside data region"):
            mb._pte_xnn(*args)

    def test_mlx_linear(self):
        # v1.5.1 serialize_mlx_graph output. Constant slots 0..3 are stored separately.
        data = bytearray((TESTDATA / "et151_mlx_linear.bin").read_bytes())
        named = {}
        for name, blob in [("w", bytes(32768)), ("scale", bytes(8192)),
                           ("offset", struct.pack("<f", -8)), ("bias", bytes(4))]:
            named[name] = len(data), len(blob)
            data.extend(blob)
        program = DelegateProgram(data, named)
        args = (program, (0, 864), [0, 1], [[1, 256], [1, 256]], 1)
        mb._pte_mlx(*args)
        row, = program.audit
        self.assertEqual((row["role"], row["width"], row["shape"]), ("head", 4, [256, 256]))
        self.assertIn("group 32", row["form"])
        self.assertEqual(row["metadata_bits"], (8192 + 4) * 8)
        struct.pack_into("<i", data, 820, 8)
        with self.assertRaisesRegex(ValueError, "packed shape"):
            mb._pte_mlx(*args)
        del named["scale"]
        with self.assertRaisesRegex(ValueError, "pte-external-data-unresolved"):
            mb._pte_mlx(*args)

    def test_overlapping_storage(self):
        for ranges in ([(0, 32), (0, 32)], [(0, 32), (31, 16)]):
            with self.assertRaisesRegex(ValueError, "overlapping"):
                mb._disjoint(ranges)

    def test_hub_dispatch(self):
        name = "subdir/unrelated-name.pte"
        files = {name: {"size": 16, "sha256": None}}
        with patch.object(mb, "hub_files", return_value=("pinned", files)), \
                patch.object(mb, "HubFile", return_value=Memory(bytes(16))) as hub, \
                self.assertRaisesRegex(ValueError, "PTE identifier"):
            mb.read_model("org/repo/" + name)
        hub.assert_called_once_with("org/repo", name, "pinned", 16)


class RealExports(unittest.TestCase):
    def fixture(self, path):
        if not path.is_file():
            self.skipTest(f"missing ExecuTorch fixture {path.name}")
        return str(path)

    def check_model(self, path, backend, projection_bpw, bpw, embedding, head):
        model = mb.read_model(self.fixture(path))
        self.assertEqual((model["format"], model["backend"]), ("pte", backend))
        self.assertEqual(model["bpw"], bpw)
        self.assertFalse(model["tied_head"])
        self.assertEqual(mf.set_of(model), "w4e8")
        self.assertEqual(set(model["groups"]), {"body", "embedding", "head"})
        for role, count, width, effective in (
            ("body", 440401920, "4", projection_bpw),
            ("embedding", 155582464, "8", 8.031),
            ("head", 155582464, "4", projection_bpw),
        ):
            group = model["groups"][role]
            self.assertEqual((group["weights"], group["bpw"], group["width"]), (count, effective, width))
            self.assertEqual(group["widths"], {width: 1.0})
            if role != "embedding":
                self.assertIn("group 128", next(iter(group["forms"])))
        audit = model["audit"]
        self.assertEqual(len(audit), 198)
        self.assertEqual(audit[0]["storage"], (embedding, 155582464))
        self.assertEqual(audit[-1]["storage"], (head, 77791232))
        self.assertEqual(len({r["storage"] for r in audit}), len(audit))
        self.assertEqual(sum(r["metadata_bits"] for r in audit), 151936 * 32 +
                         (440401920 + 155582464) // 128 * (16 if path == XNN else 32) + (32 if path == MLX else 0))
        return model

    def test_xnnpack(self):
        self.check_model(XNN, "XnnpackBackend", 4.125, 4.934, 558336, 388411264)

    def test_mlx(self):
        self.check_model(MLX, "MLXBackend", 4.250, 5.033, 80128, 395530112)

    def test_comparison(self):
        a, b = [mb.read_model(self.fixture(path)) for path in (XNN, MLX)]
        self.assertTrue(mf.same_shape(a, b))
        self.assertEqual(mb.differences(a, b), [])

    def check_edit(self, path, changes, reason):
        # Apply all changes together, overlaying bytes on reads from the original file.
        src = mb.LocalFile(self.fixture(path))
        with src.fh, patch.object(src, "read", overlay_read(src, changes)), self.assertRaisesRegex(ValueError, reason):
            mb.read_pte(src)

    def check_edits(self, path, edits):
        self.fixture(path)
        for offset, replacement, reason in edits:
            with self.subTest(offset=offset):
                self.check_edit(path, [(offset, replacement)], reason)

    def test_xnnpack_unread(self):
        self.check_edits(XNN, [
            (57080, bytes(8), "overlapping"),                   # delegate aliases the constant segment
            (285663, b"\x06", "size mismatch"),                  # embedding scalar type
            (160944260, b"XH99", "wrapper offsets"),
            (160945558, b"\x63", "unknown-packing"),             # first filter datatype
            (160945516, b"\x20", "scale count"),                 # group 128 -> 32
            (160945520, b"\x01", "buffer size"),                 # scale index points at codes
            (160946096, b"\x00", "fully connected operands"),    # filter ID points at input
        ])

    def test_mlx_unread(self):
        self.check_edits(MLX, [
            (78756, b"?", "unsupported PTE delegate"),
            (78808, b"?", "unclassified PTE constant"),          # embedding consumer
            (156270340, b"MLX9", "format-unverified"),
            (156291395, b"\x06", "packed shape"),               # packed dtype is no longer UINT32
            (156442056, b"\x08", "packed shape"),               # inconsistent bits
            (156442060, b"\x20", "packed shape"),               # inconsistent group size
            (156390716, struct.pack("<I", 765), "separate logits head"),
        ])

    def test_mlx_bias_overwrites_offset(self):
        self.check_edit(MLX, [(156385028, struct.pack("<I", 311)),
                              (156442064, struct.pack("<I", 311))],
                        "bias destination overlaps offset factor")

    def test_mlx_incompatible_temporary_input(self):
        self.check_edit(MLX, [(156442012, struct.pack("<I", 766))],
                        "temporary input feature dimension mismatch")

    def test_xnnpack_aliased_outputs(self):
        self.check_edit(XNN, [(125148, struct.pack("<i", 650))], "aliased PTE delegate output bindings")

    def test_xnnpack_repeated_output_binding(self):
        # This tensor is already the output of a different delegate call.
        self.check_edit(XNN, [(125148, struct.pack("<i", 466))], "aliased PTE delegate output bindings")

    def test_xnnpack_indirect_constant_consumer(self):
        self.check_edit(XNN, [(266208, struct.pack("<i", 169))],
                        "unclassified PTE constant matrix in tensor list")

    def test_xnnpack_invalid_tensor_list_member(self):
        self.check_edit(XNN, [(266208, struct.pack("<i", -2))], "invalid PTE tensor list member")

    def test_mlx_bias_offset(self):
        self.check_edit(MLX, [(176377472, struct.pack("<f", -7))], "MLX bias offset mismatch")

    def test_mlx_bias_pairing(self):
        # Swap two biases, so both are still consumed once and only their pairing is wrong.
        self.check_edit(MLX, [(156442064, struct.pack("<I", 314)),
                              (156441996, struct.pack("<I", 312))], "MLX bias does not match scales")

    def test_xnnpack_named_buffer_size(self):
        self.check_edit(XNN, [(160944920, struct.pack("<Q", 1048577))],
                        "XNNPACK named buffer offset or size mismatch")

    def test_embedding_quantization_bounds(self):
        self.check_edits(XNN, [
            (280648, struct.pack("<q", -127), "invalid PTE embedding_byte operands"),
            (280616, struct.pack("<q", 126), "invalid PTE embedding_byte operands"),
        ])


PILOT = Path(os.environ.get("PTE_PILOT_FIXTURES", Path.home() / "runs/et-pilot-from-102/out"))


class PilotExports(unittest.TestCase):
    # Independent logical matrix counts from the serialized export recipes.
    COUNTS = {
        "Qwen3-0.6B": (440401920, 155582464, 1024),
        "Qwen3-1.7B": (1409286144, 311164928, 2048),
        "Qwen3-4B": (3633315840, 388956160, 2560),
        "Qwen3.5-0.8B": (497025024, 254279680, 1024),
        "Qwen3.5-2B": (1371537408, 508559360, 2048),
    }

    def check_export(self, model, variant, overall, body_bpw):
        path = (PILOT if model.startswith("Qwen3-") else PILOT / model) / (
            f"{model}-ET1.5.1-xnnpack-{variant}-ctx2048.pte")
        if not path.is_file():
            self.skipTest(f"missing pilot export {path.name}")
        r = mb.read_model(str(path))
        body, table, hidden = self.COUNTS[model]
        width = 8 if variant.startswith("dyn8") else 4
        emb = 4 if variant.endswith("emb4g32") else 8
        embedding_bpw = 5 if emb == 4 else round(8 + 32 / hidden, 3)
        head_bpw = 4.5 if width == 4 else round(8 + 32 / hidden, 3)
        for role, count, bits, bpw in (
                ("body", body, width, body_bpw), ("embedding", table, emb, embedding_bpw),
                ("head", table, width, head_bpw)):
            g = r["groups"][role]
            self.assertEqual((g["weights"], g["width"], g["bpw"]), (count, str(bits), bpw))
        self.assertEqual(r["bpw"], overall)
        self.assertFalse(r["tied_head"])

    def test_pilot_exports(self):
        # Totals and dynamic body BPW from the grouped/channelwise recipe arithmetic.
        cases = {
            "Qwen3-0.6B": (4.604, 5.231, 8.028, 8.025),
            "Qwen3-1.7B": (4.577, 5.038, 8.014, 8.013),
            "Qwen3-4B": (4.544, 4.810, 8.010, 8.010),
            "Qwen3.5-0.8B": (4.626, 5.393, 8.029, 8.026),
            "Qwen3.5-2B": (4.606, 5.248, 8.014, 8.013),
        }
        for model, (packed, embedding8, dynamic, dynamic_body) in cases.items():
            for variant, overall, body in (
                    ("8da4w-g32-emb4g32", packed, 4.5),
                    ("8da4w-g32-emb8", embedding8, 4.5),
                    ("dyn8-emb8", dynamic, dynamic_body)):
                with self.subTest(model=model, variant=variant):
                    self.check_export(model, variant, overall, body)

    def test_unverified_expanded_keys(self):
        for variant in ("8da4w-g32-emb4g32", "8da4w-g32-emb8", "dyn8-emb8"):
            path = PILOT / "Qwen3.5-4B" / f"Qwen3.5-4B-ET1.5.1-xnnpack-{variant}-ctx2048.pte"
            with self.subTest(variant=variant):
                if not path.is_file():
                    self.skipTest(f"missing pilot export {path.name}")
                with self.assertRaisesRegex(ValueError, "expand_copy|gated-delta projection features"):
                    mb.read_model(str(path))

    def test_depthwise_filter_disconnected(self):
        path = PILOT / "Qwen3.5-0.8B" / "Qwen3.5-0.8B-ET1.5.1-xnnpack-8da4w-g32-emb4g32-ctx2048.pte"
        if not path.is_file():
            self.skipTest(f"missing pilot export {path.name}")
        src = mb.LocalFile(path)
        with src.fh:
            pte = mb._Pte(src)
            f = pte.fb
            plan = next(t for t in f.tables(pte.program, 1) if f.string(t, 0) == "forward")
            operators = f.tables(plan, 6)
            delta = next(i for i, t in enumerate(operators) if f.string(t, 0) == "llama::gated_delta_rule")
            calls = [f.table(ins, 1) for ins in f.tables(f.tables(plan, 5)[0], 2)
                     if f.scalar(ins, 0, "B") == 1 and f.scalar(f.table(ins, 1), 0, "i") == delta]
            self.assertGreater(len(calls), 1)
            offset, _ = f.vector(calls[0], 1, 4)
            # Replace Q with an equally shaped tensor from a later layer.
            later_q = f.ints(calls[1], 1)[0]
            edit = [(offset, struct.pack("<i", later_q))]
            with patch.object(src, "read", overlay_read(src, edit)), self.assertRaisesRegex(
                    ValueError, "depthwise filter does not feed gated-delta Q/K/V"):
                mb.read_pte(src)

    def test_legacy_context_method_optional(self):
        path = PILOT / "Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-g32-emb8-ctx2048.pte"
        if not path.is_file():
            self.skipTest(f"missing pilot export {path.name}")
        src = mb.LocalFile(path)
        try:
            pte = mb._Pte(src)
            f = pte.fb
            plan = next(t for t in f.tables(pte.program, 1)
                        if f.string(t, 0) == "get_max_context_len")
            offset = f.deref(plan[0]) + 4
            with patch.object(src, "read", overlay_read(src, [(offset, b"x")])):
                r = mb.read_pte(src)
            self.assertEqual(r["bpw"], 5.231)
        finally:
            src.fh.close()


if __name__ == "__main__":
    unittest.main()

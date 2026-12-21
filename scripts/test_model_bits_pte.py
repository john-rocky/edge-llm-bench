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


# The two real exports are large and not in the repo: point PTE_FIXTURES at a folder holding them,
# otherwise their tests are skipped.
FIXTURES = Path(os.environ.get("PTE_FIXTURES", "/nonexistent"))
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


class DelegateProgram(mb._Pte):
    """Supply just the storage map normally resolved from the outer Program."""
    def __init__(self, data, named=None):
        self.src = Memory(data)
        self.named = named or {}
        self.used = set()
        self.audit = []


class Synthetic(unittest.TestCase):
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

    def check_edits(self, path, edits):
        # Overlay a few bytes at known schema offsets. All other reads use the original file.
        src = mb.LocalFile(self.fixture(path))
        read = src.read
        with src.fh:
            for offset, replacement, reason in edits:
                def edited(pos, size):
                    data = read(pos, size)
                    left, right = max(pos, offset), min(pos + size, offset + len(replacement))
                    if left >= right:
                        return data
                    return data[:left-pos] + replacement[left-offset:right-offset] + data[right-pos:]

                with self.subTest(offset=offset), patch.object(src, "read", edited), \
                        self.assertRaisesRegex(ValueError, reason):
                    mb.read_pte(src)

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
            (156442064, struct.pack("<I", 314), "bias does not match"),
            (156390716, struct.pack("<I", 765), "separate logits head"),
        ])


if __name__ == "__main__":
    unittest.main()

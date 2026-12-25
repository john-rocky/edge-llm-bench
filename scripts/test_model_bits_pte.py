"""PTE reader checks. No network, runtime package or fixture copies required."""
import contextlib
import io
import json
import os
import struct
import sys
import tempfile
import unittest
import urllib.error
import warnings
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_bits as mb
import model_files as mf

TESTDATA = Path(__file__).resolve().parent / "testdata"


def qwen3(hidden, ff, heads, kv, layers, vocab=151936):
    return {"model_type": "qwen3", "hidden_size": hidden, "intermediate_size": ff, "num_attention_heads": heads,
            "num_key_value_heads": kv, "head_dim": 128, "num_hidden_layers": layers, "vocab_size": vocab, "tie_word_embeddings": True}


def qwen35(hidden, ff, heads, layers, value_heads):
    return {"model_type": "qwen3_5", "tie_word_embeddings": True, "text_config": {
        "model_type": "qwen3_5_text", "hidden_size": hidden, "intermediate_size": ff, "num_attention_heads": heads,
        "num_key_value_heads": heads // 4, "head_dim": 256, "num_hidden_layers": layers, "vocab_size": 248320,
        "layer_types": (["linear_attention"] * 3 + ["full_attention"]) * (layers // 4), "attn_output_gate": True,
        "linear_conv_kernel_dim": 4, "linear_num_key_heads": 16, "linear_key_head_dim": 128, "linear_num_value_heads": value_heads,
        "linear_value_head_dim": 128, "rope_parameters": {"partial_rotary_factor": 0.25}}}


# The base models' config.json, the keys the count reads.
CONFIGS = {"Qwen3-0.6B": qwen3(1024, 3072, 16, 8, 28), "Qwen3-1.7B": qwen3(2048, 6144, 16, 8, 28),
           "Qwen3-4B": qwen3(2560, 9728, 32, 8, 36),
           "Qwen3.5-0.8B": qwen35(1024, 3584, 8, 24, 16), "Qwen3.5-2B": qwen35(2048, 6144, 8, 24, 16),
           "Qwen3.5-4B": qwen35(2560, 9216, 16, 32, 32)}
TINY = qwen3(256, 512, 2, 2, 1, vocab=320)


def gemma4(hidden, ff, kv, layers, shared, full, vocab=262144, wide=False, **more):
    """`full`: every how many layers one looks at the whole text."""
    return {"model_type": "gemma4", "text_config": {
        "model_type": "gemma4_text", "hidden_size": hidden, "intermediate_size": ff, "num_attention_heads": 8, "num_key_value_heads": kv,
        "head_dim": 256, "global_head_dim": 512, "num_hidden_layers": layers, "num_kv_shared_layers": shared, "vocab_size": vocab,
        "vocab_size_per_layer_input": vocab, "hidden_size_per_layer_input": 256, "use_double_wide_mlp": wide, "tie_word_embeddings": True,
        "layer_types": ["full_attention" if i % full == full - 1 else "sliding_attention" for i in range(layers)], **more}}


class Memory:
    def __init__(self, data):
        self.data, self.size = data, len(data)

    def read(self, pos, size):
        return self.data[pos:pos + size]

    def prefetch(self, positions):
        pass


def recipe(size, version="1.5.1"):
    return {"executorch": version, "pte_bytes": size, "checkpoint": {"hf_repo": "org/base", "revision": "0" * 40}}


class Flat:
    """A FlatBuffer writer: every field takes eight bytes."""
    def __init__(self, identifier):
        self.data = bytearray(b"\0\0\0\0" + identifier)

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
            if fmt == "raw":
                self.append(values)
            elif fmt:
                self.append(struct.pack("<" + fmt * len(values), *values))
            else:
                self.append(bytes(4 * len(values)))
                for i, value in enumerate(values):
                    self.reference(pos + 4 + 4 * i, value)
            return pos
        return create

    def string(self, value):
        return self.vector(value.encode(), "raw")

    def finish(self, fields):
        struct.pack_into("<I", self.data, 0, self.table(fields)())
        return bytes(self.data)


def u32(n):
    return struct.pack("<I", n)


def linear_delegate(rows, cols, width):
    """One XNNPACK fully connected node: INT4 in blocks of 32 with FP16 scales, or INT8 with an FP32 scale a row."""
    f = Flat(b"XN01")
    codes, scales = rows * cols * width // 8, rows * cols // 32 * 2 if width == 4 else rows * 4
    tensor = lambda dtype, dims, i, idx=0, arg=0, flags=0: f.table({
        0: struct.pack("<h", dtype), 1: u32(len(dims)), 2: f.vector(dims, "i"), 3: u32(idx), 4: u32(arg), 5: u32(flags), 6: u32(i)})
    q = {2: struct.pack("<i", 32), 4: u32(2), 5: u32(rows * cols // 32)} if width == 4 else {2: u32(2), 3: u32(rows)}
    values = [f.table({0: b"\1", 1: tensor(1, [1, cols], 0, arg=0, flags=1)}),
              f.table({0: b"\2", 1: f.table({0: tensor(10 if width == 4 else 6, [rows, cols], 1, idx=1),
                                             1: b"\4" if width == 4 else b"\1", 2: f.table(q)})}),
              f.table({0: b"\1", 1: tensor(1, [1, rows], 2, arg=1, flags=2)})]
    node = f.table({0: b"\2", 1: f.table({0: u32(0), 1: u32(1), 2: u32(0xffffffff), 3: u32(2)})})
    graph = f.finish({0: f.string("0"), 1: f.vector([node]), 2: f.vector(values), 3: u32(2), 4: f.vector([0], "i"), 5: f.vector([2], "i"),
                      8: f.vector([f.table({0: struct.pack("<Q", at), 1: struct.pack("<Q", n)})
                                   for at, n in ((0, 0), (0, codes), (codes, scales))])})
    return struct.pack("<4x4sHIIIQ", b"XH00", 30, 32, len(graph), 32 + len(graph), codes + scales) + bytes(2) + graph + bytes(codes + scales)


class Decoder(Flat):
    """An ET12 Program of one Qwen3 layer: 256 wide, two heads of 128, a table of 320 rows. A test changes one thing in it."""
    def __init__(self, width=4, change="", table=8):
        super().__init__(b"ET12")
        self.values, self.buffers, self.ops, self.calls, self.blobs = [], [bytes(9000) if change == "first buffer" else b""], [], [], []
        self.tokens, self.position = self.tensor([1, 1], 4), self.tensor([1], 4)
        x = self.kernel("quantized_decomposed::embedding_" + ("byte" if table == 8 else "4bit"),
                        [self.tensor([320, 32 * table], 1 if table == 8 else 0, bytes(320 * 32 * table)), self.tensor([320], 6, bytes(1280)), self.tokens])
        for value in (1, 0) if change != "rotary" else (1, 1):
            self.kernel("aten::index", [self.tensor([8, 128], 6, struct.pack("<f", value) * 128 + bytes(7 * 512)), self.position])
        x = self.kernel("aten::mean", [x, self.tensor([256], 6, bytes(8192))]) if change == "long norm" else self.norm(x)
        q, k = (self.norm(self.linear(x, 256, 256, width), 128) for _ in range(2))
        v, cache = self.linear(x, 256, 256, width), self.tensor([1, 256], 6)
        self.kernel("llama::update_cache", [k, cache])
        x = self.norm(self.linear(self.kernel("llama::custom_sdpa", [q, cache, v]), 256, 256, width))
        gate, up = self.linear(x, 512, 256, width), self.linear(x, 512, 256, width)
        product = self.kernel("aten::where", [gate, up])
        last = self.linear(product, 256, 512, 8 if change else width)
        if change == "pieces":  # a further 256x256 projection, put together from two stored halves
            halves = [self.tensor([256, 128], 6, bytes(256 * 128 * 4)) for _ in range(2)]
            whole = self.kernel("aten::cat", [self.value(10, {0: self.vector(halves, "i")})])
            last = self.kernel("aten::where", [last, whole])
        elif change == "thrown away":  # the last projection is computed, and what came before it goes on
            last = product
        elif change == "id used twice":  # its value is overwritten before the only step that reads its id
            self.kernel("aten::copy_", [last, product], out=last)
        elif change == "copy goes on":  # the same, and what goes on is the result of the copy, under an id of its own
            last = self.kernel("aten::copy_", [last, product])
        elif change == "shape only":
            last = self.kernel("aten::where", [product, self.kernel("aten::sym_size", [last, self.value(2)])])
        elif change == "one more":
            last = self.linear(last, 256, 256, width)
        elif change == "unknown kernel":
            last = self.kernel("aten::mystery", [last])
        self.logits = self.linear(self.norm(last), 320, 256, width)

    def value(self, tag, fields=None):
        self.values.append(self.table({0: bytes([tag]), 1: self.table(fields or {})}))
        return len(self.values) - 1

    def tensor(self, shape, dtype, data=None):
        if data is not None:
            self.buffers.append(data)
        return self.value(5, {0: bytes([dtype]), 2: self.vector(shape, "i"), 5: u32(len(self.buffers) - 1 if data is not None else 0)})

    def call(self, kind, index, args):
        self.calls.append(self.table({0: bytes([kind]), 1: self.table({0: struct.pack("<i", index), 1: self.vector(args, "i")})}))

    def kernel(self, name, args, out=None):
        """An .out kernel: its last two arguments are the tensor it writes and what it returns, one id."""
        out = self.tensor([1, 256], 6) if out is None else out
        self.ops.append(self.table({0: self.string(name), 1: self.string("")}))
        self.call(1, len(self.ops) - 1, [*args, out, out])
        return out

    def norm(self, x, width=256):
        return self.kernel("aten::mean", [x, self.tensor([width], 6, bytes(4 * width))])

    def linear(self, x, rows, cols, width):
        out = self.tensor([1, rows], 6)
        self.blobs.append(linear_delegate(rows, cols, width))
        self.call(2, len(self.blobs) - 1, [x, out])
        return out

    def source(self):
        plan = self.table({0: self.string("forward"), 2: self.vector(self.values), 3: self.vector([self.tokens, self.position], "i"),
                           4: self.vector([self.logits], "i"), 5: self.vector([self.table({2: self.vector(self.calls)})]),
                           6: self.vector(self.ops), 7: self.vector([self.table({
                               0: self.string("XnnpackBackend"), 1: self.table({1: u32(i)})}) for i in range(len(self.blobs))])})
        held = lambda some: self.vector([self.table({0: self.vector(data, "raw")}) for data in some])
        return Memory(self.finish({1: self.vector([plan]), 2: held(self.buffers), 3: held(self.blobs)}))


class GemmaDecoder(Decoder):
    """The matrices of a Gemma 4 decoder one behind the other: no real decoder, but the forms its export adds to that of Qwen3."""
    def __init__(self, config, change=""):
        Flat.__init__(self, b"ET12")
        self.values, self.buffers, self.ops, self.calls, self.blobs = [], [b""], [], [], []
        self.tokens, self.position = self.tensor([1, 1], 4), self.tensor([1], 4)
        text, head = config["text_config"], None
        for (role, (rows, cols)), n in mb.decoder_shapes(config, fused=False, head=True)[0].items():
            for i in range(n):
                if role in ("embedding", "ple"):
                    y = self.kernel("quantized_decomposed::embedding_byte", [self.tensor([rows, cols], 1, bytes(rows * cols)),
                                                                             self.tensor([rows], 6, bytes(4 * rows)), self.tokens])
                    x = y if role == "embedding" else self.kernel("aten::add", [x, y])
                elif role == "head":
                    head = rows, cols
                elif not (change == "one less" and i == 0 and rows == text["intermediate_size"]):
                    x = self.linear(x, rows, cols, 4)
        for i in range(5 * text["num_hidden_layers"] + 1):
            x = self.norm(x, text["hidden_size"])
        for width in (256, 512, 512, 256):  # the norm of the per-layer values, and three different ones of queries and keys
            x = self.norm(x, width)
        for _ in range(2):
            x = self.kernel("aten::where", [x, self.tensor([128, 128], 6, bytes(4 * 128 * 128))])
        self.logits = self.kernel("aten::mean", [self.linear(x, *head, 8 if change == "eight" else 4)])  # capped after the product


class ClosedCount(unittest.TestCase):
    def read(self, config=TINY, version="1.5.1", **decoder):
        src = Decoder(**decoder).source()
        return mb.read_pte(src, recipe(src.size, version), config)

    def test_tiny_decoder(self):
        for width, bpw, head in ((4, 4.5, 4.5), (8, round((4 * 8.125 * 2 ** 16 + 2 * 8.125 * 2 ** 17 + 8.0625 * 2 ** 17) / (10 * 2 ** 16), 3), 8.125)):
            with self.subTest(width=width):
                r = self.read(width=width)
                self.assertEqual({g: (x["weights"], x["width"], x["bpw"]) for g, x in r["groups"].items()}, {
                    "body": (4 * 256 * 256 + 3 * 512 * 256, str(width), bpw), "embedding": (320 * 256, "8", 8.125),
                    "head": (320 * 256, str(width), head)})
                self.assertFalse(r["tied_head"])

    def test_table_with_one_scale_a_row(self):
        for table, bpw in ((8, 8.125), (4, 4.125)):
            with self.subTest(table=table):
                g = self.read(table=table)["groups"]["embedding"]
                self.assertEqual((g["weights"], g["width"], g["bpw"], g["forms"]), (320 * 256, str(table), bpw, {f"INT{table} per row": 1.0}))

    def test_changed_graphs_are_refused(self):
        for change, reason in {
            "pieces": "PTE: stored constants that are no weight of config.json: 2 of 256x128",
            "thrown away": "PTE: the matrices in use are not those of config.json: 1 body 256x512 missing",
            "id used twice": "PTE: the matrices in use are not those of config.json: 1 body 256x512 missing",
            "copy goes on": "PTE: the matrices in use are not those of config.json: 1 body 256x512 missing",
            "shape only": "1 body 256x512 missing",
            "one more": "1 body 256x256 too many",
            "unknown kernel": "aten::mystery is not a kernel of the known exports",
            "rotary": "no pair of rotary tables",
            "long norm": "8192 bytes stored for .256. at 32 bits",
            "first buffer": "no weight of config.json: 1 of 9000",
        }.items():
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, reason):
                self.read(change=change)

    def test_another_config_or_exporter(self):
        for config, reason in (({**TINY, "num_hidden_layers": 2}, "missing"), ({**TINY, "vocab_size": 321}, "1 embedding 321x256 missing"),
                               ({**TINY, "head_dim": 64}, "no pair of rotary tables"), ({**TINY, "model_type": "lfm2"}, "no known export of a lfm2 model")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.read(config)
        with self.assertRaisesRegex(ValueError, "exported by ExecuTorch 1.4.0: only exports of"):
            self.read(version="1.4.0")
        src = Decoder().source()
        with self.assertRaisesRegex(ValueError, "describes another"):
            mb.read_pte(src, recipe(src.size + 1), TINY)
        with self.assertRaisesRegex(ValueError, "'executorch'"):
            mb.read_pte(src, {}, TINY)

    def test_small_table_stays_in_the_tally(self):
        shapes = [("embedding", (256, 128)), ("head", (256, 128)), ("body", (512, 256)), ("body", (128, 256))]
        rows = [dict(role=r, shape=s, width=8, form="INT8", storage=[i], bits=8 * mb.numel(s)) for i, (r, s) in enumerate(shapes)]
        r = mb.close_count(rows, {}, (mb.collections.Counter(shapes), mb.collections.Counter()), "pte")
        self.assertFalse(r["tied_head"])
        self.assertEqual({g: x["weights"] for g, x in r["groups"].items()}, {"body": 131072, "embedding": 32768, "head": 32768})

    def test_shapes_of_the_base_models(self):
        # The numbers of large weights in the models' own safetensors.
        for model, body in {"Qwen3-0.6B": 440401920, "Qwen3-1.7B": 1409286144, "Qwen3-4B": 3633315840, "Qwen3.5-0.8B": 497025024,
                            "Qwen3.5-2B": 1371537408, "Qwen3.5-4B": 3569090560}.items():
            with self.subTest(model=model):
                matrices, _ = mb.decoder_shapes(CONFIGS[model], fused=False, head=True)
                self.assertEqual(sum(mb.numel(s) * n for (role, s), n in matrices.items()
                                     if role == "body" and mb.numel(s) >= mb.MIN_WEIGHTS), body)

    def test_shapes_of_gemma4(self):
        # The numbers of large weights in mlx-community/gemma-4-e2b-it-4bit and gemma-4-e4b-it-4bit (models/file-bits.json).
        for config, sizes in ((gemma4(1536, 6144, 1, 35, 20, 5, wide=True), (1876819968, 402653184, 2348810240)), (gemma4(2560, 10240, 2, 42, 18, 6), (3972792320, 671088640, 2818572288))):
            matrices, _ = mb.decoder_shapes(config, fused=False, head=False)
            self.assertEqual(tuple(sum(mb.numel(s) * n for (role, s), n in matrices.items() if role == r) for r in ("body", "embedding and head", "ple")), sizes)

    def test_gemma4_form(self):
        config = gemma4(384, 768, 1, 2, 1, 2, vocab=320)
        def read(change=""):
            data = GemmaDecoder(config, change).source()
            return mb.read_pte(data, {**recipe(data.size), "export_args": {"max_seq_len": 128}}, config)
        r = read()
        self.assertEqual({g: x["width"] for g, x in r["groups"].items()}, {"body": "4", "embedding": "8", "head": "4", "ple": "8"})
        self.assertEqual(read("eight")["groups"]["head"]["width"], "8")
        with self.assertRaisesRegex(ValueError, "body 768x384 missing"):
            read("one less")

    def test_model_reference(self):
        data = Decoder().source().data
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tiny.pte"
            path.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "no .recipe.json beside the .pte"):
                mb.read_model(str(path))
            path.with_name("tiny.recipe.json").write_text(json.dumps(recipe(len(data))))
            with patch.object(mb, "repo_json", return_value=TINY) as config:
                self.assertEqual(mb.read_model(str(path))["groups"]["body"]["bpw"], 4.5)
            config.assert_called_once_with("org/base", revision="0" * 40)
            with patch.object(mb, "repo_json", side_effect=AssertionError("asked the Hub")):
                self.assertEqual(mb.read_model(str(path), config=TINY)["groups"]["body"]["bpw"], 4.5)

    def test_hub_reference(self):
        blobs = {"a/tiny.pte": Decoder().source().data}
        blobs["a/tiny.recipe.json"] = json.dumps(recipe(len(blobs["a/tiny.pte"]))).encode()
        files = {n: {"size": len(b), "sha256": None} for n, b in blobs.items()}
        served = {f"{mb.HUB}/org/repo/resolve/pinned/a/tiny.recipe.json": blobs["a/tiny.recipe.json"],
                  mb.HUB + "/org/base/resolve/" + "0" * 40 + "/config.json": json.dumps(TINY).encode()}
        with patch.object(mb, "open_hub", side_effect=lambda url: io.BytesIO(served[url])), \
                patch.object(mb, "hub_files", return_value=("pinned", files)), \
                patch.object(mb, "HubFile", side_effect=lambda repo, name, commit, size: Memory(blobs[name])):
            r = mb.read_model("org/repo/a/tiny.pte")
            self.assertEqual((r["groups"]["body"]["bpw"], list(r["files"])), (4.5, ["a/tiny.pte"]))
            del files["a/tiny.recipe.json"]
            with self.assertRaisesRegex(ValueError, "no .recipe.json"):
                mb.read_model("org/repo/a/tiny.pte")

    def test_exit_code_of_a_file_not_read(self):
        def run(ref):
            with patch.object(sys, "argv", ["model_bits.py", str(ref)]), contextlib.redirect_stderr(io.StringIO()) as err, \
                    warnings.catch_warnings(action="ignore", category=ResourceWarning):  # the MLX reader leaves its files open
                self.assertEqual(mb.main(), 2)
            return err.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "config.json").write_text("{}")
            head = json.dumps({"model.layers.0.mlp.up_proj.weight": {"dtype": "F8_E4M3", "shape": [256, 256]}}).encode()
            (folder / "model.safetensors").write_bytes(struct.pack("<Q", len(head)) + head)
            self.assertEqual(run(folder), f"{folder}: not read: KeyError: 'F8_E4M3'\n")
            (folder / "tiny.pte").write_bytes(b"")
            self.assertEqual(run(folder / "tiny.pte"), f"{folder / 'tiny.pte'}: not read: {mb.NO_RECIPE}\n")
        for error, text, tries in ((urllib.error.HTTPError("url", 401, "Unauthorized", None, None),
                                    "HTTPError: HTTP Error 401: Unauthorized", 1), (ConnectionError("reset"), "ConnectionError: reset", 4)):
            with self.subTest(error=text), patch.object(mb, "open_hub", side_effect=error) as asked, patch.object(mb.time, "sleep"):
                *told, last = run("org/gone").splitlines()
                self.assertEqual((last, asked.call_count), (f"org/gone: not read: {text}", tries))
                self.assertEqual(len(told), tries if tries > 1 else 0)


class Bytes(unittest.TestCase):
    def test_bad_headers(self):
        for data, reason in [
            (b"\x00" * 8, "identifier"),
            (struct.pack("<I4s4s", 64, b"ET12", b"eh01"), "extended header"),
            (struct.pack("<I4s4sIQQQ", 64, b"ET12", b"eh00", 32, 128, 128, 1), "truncated"),
            (struct.pack("<I4sI", 4096, b"ET12", 0), "outside"),
            (struct.pack("<I4sHHi", 12, b"ET12", 3, 4, 4), "vtable"),
            # ET12 Program with only a constant_buffer vector and its empty index 0.
            (struct.pack("<I4s6H", 20, b"ET12", 10, 8, 0, 0, 4, 0) + struct.pack("<4I", 12, 4, 1, 12)
             + struct.pack("<4H3I", 6, 8, 4, 0, 8, 4, 0), "no decoder method"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                mb.read_pte(Memory(data), recipe(len(data)), TINY)

    def delegate(self, data, named=()):
        """Supply just the storage map normally resolved from the outer Program."""
        pte = mb._Pte.__new__(mb._Pte)
        pte.src, pte.named, pte.stored, pte.steps, pte.rows = Memory(data), dict(named), {}, [], {}
        return pte

    def test_xnn_channel_filter(self):
        # v1.5.1 XN01 graph and XH00 header. Append the two constant ranges.
        data = bytearray((TESTDATA / "et151_xnn_channel_header.bin").read_bytes()) + bytes(65536 + 1024)
        pte = self.delegate(data)
        mb._pte_xnn(pte, (0, len(data)), [7, 8])
        self.assertEqual(mb.reaching(pte.steps, [8]) & pte.rows.keys(), pte.rows.keys())
        row, = pte.rows.values()
        self.assertEqual((row["width"], row["shape"], row["bits"]), (8, [256, 256], 8 * (65536 + 1024)))
        self.assertEqual(row["storage"], [(544, 65536), (544 + 65536, 1024)])
        struct.pack_into("<Q", data, 136, 65537)  # scales extend one byte past the constant region
        with self.assertRaisesRegex(ValueError, "outside data region"):
            mb._pte_xnn(self.delegate(data), (0, len(data)), [7, 8])

    def test_mlx_linear(self):
        # v1.5.1 serialize_mlx_graph output. Constant slots 0..3 are stored separately.
        data = bytearray((TESTDATA / "et151_mlx_linear.bin").read_bytes())
        named = {}
        for name, blob in [("w", bytes(32768)), ("scale", bytes(8192)), ("offset", struct.pack("<f", -8)), ("bias", bytes(4))]:
            named[name] = len(data), len(blob)
            data.extend(blob)
        pte = self.delegate(data, named)
        mb._pte_mlx(pte, (0, 864), [7, 8])
        row, = pte.rows.values()
        self.assertEqual((row["width"], row["shape"], row["form"]), (4, [256, 256], "affine uint32 4-bit group 32"))
        self.assertEqual((row["storage"], row["bits"]), ([named["w"], named["scale"]], (32768 + 8192) * 8))
        self.assertEqual(mb.reaching(pte.steps, [8]) & pte.rows.keys(), pte.rows.keys())
        struct.pack_into("<i", data, 820, 8)
        with self.assertRaisesRegex(ValueError, "packed shape"):
            mb._pte_mlx(self.delegate(data, named), (0, 864), [7, 8])


    @staticmethod
    def mlx_graph(scales, table=None, group=64, packed=0, loose=False):
        """Tokens, a look-up in `table` where there is one, and a product with a 4-bit 128x256 matrix: (the delegate, its constants).
        `scales` and `table`: ExecuTorch's number of their type and the bytes of one value. packed: the table is one of 4 bits with a scale for
        so many of them, `table` is the type of the scales, and the rows of both are looked up and joined."""
        f = Flat(b"MLX0")
        blobs = {"w": bytes(128 * 256 // 2), "scale": bytes(128 * 256 // group * scales[1])}
        meta = [([128, 32], 28), ([128, 256 // group], scales[0])]
        if packed:
            blobs.update(codes=bytes(320 * 256 // 2), steps=bytes(320 * 256 // packed * table[1]))
            meta += [([320, 32], 28), ([320, 256 // packed], table[0])]
        elif table:
            blobs["table"] = bytes(320 * 256 * table[1])
            meta.append(([320, 256], table[0]))
        n = len(meta)  # the constants, then the tokens, the result and what stands between them
        ids = lambda *slots: {i: u32(v) for i, v in enumerate(slots)}
        steps = [(8, ids(2, n + 2, n))] if table else []
        if packed:
            steps = [(8, ids(2, n + 3, n)), (8, ids(3, n + 4, n)), (53, {**ids(2 if loose else n + 3, n + 4, n + 2), 4: struct.pack("<i", packed), 5: struct.pack("<i", 4)})]
        steps.append((121, {**ids(n + 2 if table else n, 0, 1, n + 1), 5: struct.pack("<i", group), 6: struct.pack("<i", 4)}))
        tensors = meta + [([1, 1], 4), ([1, 128], 15), ([1, 256], 15)] + ([([1, 32], 28), ([1, 256 // packed], table[0])] if packed else [])
        code = f.finish({
            0: f.string("1"), 1: u32(n), 2: u32(1), 3: u32(1), 4: u32(len(tensors) - n - 2),
            7: f.vector([f.table({0: f.vector([f.table({0: bytes([op]), 1: f.table(fields)}) for op, fields in steps])})]), 8: u32(0),
            13: f.vector([f.table({0: f.string(name), 1: f.table({0: u32(i)})}) for i, name in enumerate(blobs)]),
            14: f.vector([f.table({0: f.vector([f.table({0: struct.pack("<i", d)}) for d in shape]), 1: bytes([dtype])}) for shape, dtype in tensors])})
        data, named = bytearray(struct.pack("<4x4sQQ", b"MLX0", len(code) + 24, 0) + code), {}
        size = len(data)
        for name, blob in blobs.items():
            named[name] = len(data), len(blob)
            data.extend(blob)
        return data, named, size

    def test_an_output_that_is_the_token_table_counts_once(self):
        def close(head):
            rows = [dict(role=role, shape=[640, 256], width=4, form="4-bit", storage=storage, bits=640 * 256 * 4.5)
                    for role, storage in (("embedding", [(0, 81920), (81920, 10240)]), ("body", [(100000, 81920), (181920, 10240)]), ("head", head))]
            shapes = mb.collections.Counter((r["role"], (640, 256)) for r in rows)
            return mb.close_count(rows, {}, (shapes, mb.collections.Counter()), "pte")
        tied = close([(0, 81920), (81920, 10240)])
        self.assertEqual((tied["tied_head"], sorted(tied["groups"]), tied["bpw"]), (True, ["body", "embedding"], 4.5))
        self.assertFalse(close([(200000, 81920), (281920, 10240)])["tied_head"])
        with self.assertRaisesRegex(ValueError, "share one stored constant"):       # the same codes with other scales
            close([(0, 81920), (281920, 10240)])

    def test_mlx_token_table_of_four_bits(self):
        """Codes and scales are looked up each by itself and joined by a DequantizeNode: one table of 4 bits, and none of the scales."""
        data, named, size = self.mlx_graph((15, 2), (15, 2), 32, packed=32)
        pte = self.delegate(data, named)
        mb._pte_mlx(pte, (0, size), [7, 8])
        rows = [pte.rows[i] for i in sorted(mb.reaching(pte.steps, [8]) & pte.rows.keys())]
        self.assertEqual([(r["role"], r["width"], r["shape"], r["form"], r["storage"]) for r in rows],
                         [("embedding", 4, [320, 256], "affine uint32 4-bit group 32, BF16 scales", [named["codes"], named["steps"]]),
                          ("body", 4, [128, 256], "affine uint32 4-bit group 32, BF16 scales", [named["w"], named["scale"]])])
        self.assertEqual(rows[0]["bits"] / (320 * 256), 4.5)
        data, named, size = self.mlx_graph((15, 2), (15, 2), 32, packed=32, loose=True)      # the whole table made numbers, no look-up
        with self.assertRaisesRegex(ValueError, "something else than looked-up rows"):
            mb._pte_mlx(self.delegate(data, named), (0, size), [7, 8])

    def test_mlx_scales_and_token_table(self):
        for scales, table, words in (((15, 2), (15, 2), ", BF16 scales"), ((5, 2), (15, 2), ", FP16 scales"), ((6, 4), None, ""), ((6, 4), (6, 4), "")):
            with self.subTest(scales=scales, table=table):
                data, named, size = self.mlx_graph(scales, table)
                pte = self.delegate(data, named)
                mb._pte_mlx(pte, (0, size), [7, 8])
                rows = [pte.rows[i] for i in sorted(mb.reaching(pte.steps, [8]) & pte.rows.keys())]
                self.assertEqual((rows[-1]["width"], rows[-1]["shape"], rows[-1]["form"]), (4, [128, 256], "affine uint32 4-bit group 64" + words))
                self.assertEqual(rows[-1]["bits"] / (128 * 256), 4 + 8 * scales[1] / 64)
                self.assertEqual([(r["role"], r["width"], r["shape"], r["bits"]) for r in rows[:-1]],
                                 [("embedding", 8 * table[1], [320, 256], 320 * 256 * 8 * table[1])] if table else [])

    def test_mlx_scales_of_another_type(self):
        for said, stored, reason in ((15, 4, "bytes stored for"), (6, 2, "bytes stored for"), (28, 4, "scale groups disagree")):
            with self.subTest(said=said, stored=stored), self.assertRaisesRegex(ValueError, reason):
                data, named, size = self.mlx_graph((said, stored), (15, 2))
                mb._pte_mlx(self.delegate(data, named), (0, size), [7, 8])


# Real exports are large: PTE_FIXTURES names a folder that holds some of them (at any depth), each with its recipe file.
FIXTURES = Path(os.environ.get("PTE_FIXTURES", Path(__file__).resolve().parents[2] / "fixtures"))


class RealExports(unittest.TestCase):
    # Bits per weight from the recipe: INT4 in blocks of N is 4 + 16/N (+ 32/N in MLX), an INT4 table in blocks of 32 is 5,
    # INT8 is 8 + 32 / columns.
    BPW = {"xnnpack-8da4w-emb8": (4.125, None), "mlx-4w-emb8": (4.25, None), "xnnpack-8da4w-g32-emb8": (4.5, None),
           "xnnpack-8da4w-g32-emb4g32": (4.5, 5), "xnnpack-dyn8-emb8": (None, None)}

    def test_real_exports(self):
        paths = sorted(FIXTURES.rglob("*.pte")) if FIXTURES.is_dir() else []
        known = [(p, m, v) for p in paths for m in CONFIGS for v in self.BPW if p.name == f"{m}-ET1.5.1-{v}-ctx2048.pte"]
        if not known:
            self.skipTest("no real ExecuTorch export here")
        for path, model, variant in known:
            with self.subTest(file=path.name):
                src = mb.LocalFile(path)
                with src.fh:
                    r = mb.read_pte(src, json.loads(path.with_name(mb.pte_recipe(path.name)).read_text()), CONFIGS[model])
                body, table = self.BPW[variant]
                c = CONFIGS[model].get("text_config") or CONFIGS[model]
                self.assertEqual(r["groups"]["embedding"]["weights"], c["vocab_size"] * c["hidden_size"])
                self.assertEqual(r["groups"]["embedding"]["bpw"], table or round(8 + 32 / c["hidden_size"], 3))
                self.assertEqual(r["groups"]["head"]["bpw"], body or round(8 + 32 / c["hidden_size"], 3))
                if body:
                    self.assertEqual(r["groups"]["body"]["bpw"], body)
                self.assertEqual(mf.set_of(r), "w8" if not body else "w4" if table else "w4e8")


if __name__ == "__main__":
    unittest.main()

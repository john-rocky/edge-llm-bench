"""ONNX reader checks on small files made here (stdlib only, no network)."""
import contextlib
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_files
import ortgenai_recipe as recipe
import model_bits as mb
from test_model_bits_pte import Memory, qwen3

# One layer, 256 wide: two heads of 128 with keys and values of their own, a vocabulary of 320.
TINY = qwen3(256, 512, 2, 2, 1, vocab=320)
MATRICES = [("q", 256, 256), ("k", 256, 256), ("v", 256, 256), ("o", 256, 256), ("gate", 512, 256), ("up", 512, 256), ("down", 256, 512)]
FLOAT, UINT8, FLOAT16 = 1, 2, 10
# where a node can hold more than settings: AttributeProto's fields; and what a file can hold beside its main graph: ModelProto's
INSIDE = {"a constant in a node": 5, "a list of constants in a node": 10, "a graph in a node": 6, "a sparse constant in a node": 22, "numbers in a node": 7}


def number(n):
    out = b""
    while n > 127:
        out, n = out + bytes([n & 127 | 128]), n >> 7
    return out + bytes([n])


def field(n, value):
    """A protobuf field: a number, or bytes with their length."""
    return number(n << 3) + number(value) if isinstance(value, int) else number(n << 3 | 2) + number(len(value)) + value


BESIDE = {"a function": field(25, field(1, b"f")), "a training graph": field(20, field(1, b"t"))}


class Model:
    """A decoder as onnxruntime-genai writes it. `widths`: of the body's matrices, by name; `table`: of the vocabulary table;
    `head`: the width of an output head of its own, None = the table; `change` alters one thing; `outside`: weights in a file beside it."""
    def __init__(self, widths=(), table=8, head=None, block=32, change="", outside=False, maker="onnxruntime-genai"):
        self.block, self.change, self.outside, self.maker = block, change, outside, maker
        self.nodes, self.tensors, self.data = [], [], 0
        widths = {**dict.fromkeys((n for n, *_ in MATRICES), 4), **dict(widths)}
        if head is None:
            self.node("Reshape", ["table.w", "shape"], "table.flat")
        looked_up = "table.w" if change != "table in blocks" else "table.flat"
        self.tensor("shape", [3], 7, bytes(24))
        self.quantized("table", 320, 256, table, flat=change != "table in blocks")
        x = self.node("GatherBlockQuantized", [looked_up, "ids", "table.s", "table.z"], "x", bits=table, block_size=block)
        x = self.norm("in", x)
        q, k, v = (self.product(n, r, c, widths[n], x) for n, r, c in MATRICES[:3])
        for name in ("cos", "sin"):
            self.tensor(name, [900, 64], FLOAT, bytes(900 * 64 * 4))
        x = self.node("GroupQueryAttention", [self.norm("qn", q, 128), self.norm("kn", k, 128), v, "", "", "", "", "cos", "sin"], "a")
        x = self.norm("mid", self.product(*MATRICES[3], widths["o"], x))
        x = self.node("Mul", [self.product(n, r, c, widths[n], x) for n, r, c in MATRICES[4:6]], "m")
        last = self.product(*MATRICES[6], widths["down"], x)
        x = last if change != "thrown away" else x
        if change == "one more":
            x = self.product("more", 256, 256, 4, x)
        elif change == "plain matrix":
            self.tensor("plain", [256, 256], FLOAT16, bytes(2 * 65536))
            x = self.node("MatMul", [x, "plain"], "p")
        elif change == "left over":
            self.tensor("left", [70, 100], FLOAT16, bytes(14000))
        elif change == "one long row":
            self.tensor("row", [131072], FLOAT16, bytes(262144))
            self.node("Reshape", ["row", "shape"], "rows")
            x = self.node("MatMul", [x, "rows"], "p")
        elif change == "looked up twice":
            x = self.node("Add", [x, self.node("GatherBlockQuantized", [looked_up, "ids", "table.s", "table.z"], "x2", bits=table, block_size=block)], "sum")
        elif change in INSIDE:
            big = self.stored("big", [256, 512], FLOAT16, bytes(262144)) if INSIDE[change] in (5, 10) else bytes(262144) if INSIDE[change] == 7 else field(1, b"g")
            self.nodes.append(field(3, b"big") + field(4, b"Constant") + field(5, field(1, b"value") + field(INSIDE[change], big)))
        x = self.norm("out", x)
        if head is None:
            self.node("MatMulNBits", [x, "table.flat", "table.s", "table.z"], "logits", bits=table, block_size=block, N=320, K=256)
        else:
            self.product("head", 320, 256, head, x, out="logits")

    def tensor(self, *of):
        self.tensors.append(self.stored(*of))

    def stored(self, name, shape, kind, raw):
        t = b"".join(field(1, d) for d in shape) + field(2, kind) + field(8, name.encode())
        if self.outside and len(raw) > 100:
            for key, value in (("location", "model.onnx.data"), ("offset", self.data), ("length", len(raw))):
                t += field(13, field(1, key.encode()) + field(2, str(value).encode()))
            t, self.data = t + field(14, 1), self.data + len(raw)
        else:
            t += field(9, raw)
        return t

    def quantized(self, name, rows, cols, width, flat=False):
        blocks, stored, scales = cols // self.block, width, 1
        if name == "o":
            stored, scales = width // 2 if self.change == "half the codes" else width, 2 if self.change == "more scales" else 1
        self.tensor(name + ".w", [rows, cols * stored // 8] if flat else [rows, blocks, self.block * stored // 8], UINT8, bytes(rows * cols * stored // 8))
        self.tensor(name + ".s", [rows, blocks * scales], FLOAT16, bytes(2 * rows * blocks * scales))
        self.tensor(name + ".z", [rows, (blocks * width + 7) // 8], UINT8, bytes(rows * ((blocks * width + 7) // 8)))

    def node(self, op, inputs, out, **attributes):
        a = b"".join(field(5, field(1, k.encode()) + field(3, v) + field(20, 2)) for k, v in attributes.items())
        self.nodes.append(b"".join(field(1, i.encode()) for i in inputs) + field(2, out.encode()) + field(3, out.encode()) + field(4, op.encode()) + a)
        return out

    def norm(self, name, x, width=256):
        self.tensor(name, [width], FLOAT, bytes(4 * width))
        return self.node("SimplifiedLayerNormalization", [x, name], name + ".out")

    def product(self, name, rows, cols, width, x, out=None):
        self.quantized(name, rows, cols, width)
        said = 12 - width if self.change == "said wrongly" and name == "o" else width  # 4 where 8 is stored, 8 where 4 is
        return self.node("MatMulNBits", [x, name + ".w", name + ".s", name + ".z"], out or name + ".out", bits=said, block_size=self.block, N=rows, K=cols)

    def bytes(self):
        graph = b"".join(field(1, n) for n in self.nodes) + b"".join(field(5, t) for t in self.tensors)
        graph += field(12, field(1, b"logits" if self.change != "no logits" else b"hidden"))
        return field(1, 8) + field(2, self.maker.encode()) + field(7, graph) + BESIDE.get(self.change, b"")

    def read(self, config=TINY):
        return mb.read_onnx(Memory(self.bytes()), config, self.data if self.outside else None)


class Widths(unittest.TestCase):
    def groups(self, r):
        return {g: (x["weights"], x["width"], x["bpw"]) for g, x in r["groups"].items()}

    def test_one_table_for_embedding_and_output(self):
        for outside in (False, True):
            r = Model(outside=outside).read()
            self.assertTrue(r["tied_head"])
            self.assertEqual(self.groups(r), {"body": (10 * 65536, "4", 4.625), "embedding": (81920, "8", 8.75)})

    def test_a_table_that_two_lookups_read_counts_once(self):
        for own in (None, 4):       # the output is the table, or a matrix of its own
            self.assertEqual(Model(head=own, change="looked up twice").read()["groups"], Model(head=own).read()["groups"])

    def test_table_stored_as_the_output_reads_it(self):
        r = Model(table=4, change="table in blocks").read()
        self.assertEqual(self.groups(r)["embedding"], (81920, "4", 4.625))
        self.assertTrue(r["tied_head"])

    def test_widths_of_the_body(self):
        r = Model(widths={"gate": 8, "o": 8}).read()
        self.assertEqual(r["groups"]["body"]["widths"], {"4": 0.7, "8": 0.3})
        self.assertEqual(mb.group_width(r, "body"), "mixed")
        self.assertEqual(r["groups"]["body"]["bpw"], round(.7 * 4.625 + .3 * 8.75, 3))
        self.assertEqual(self.groups(Model(widths=dict.fromkeys((n for n, *_ in MATRICES), 8), block=128).read())["body"], (655360, "8", 8.188))

    def test_head_of_its_own(self):
        r = Model(head=4).read()
        self.assertFalse(r["tied_head"])
        self.assertEqual({g: x["width"] for g, x in r["groups"].items()}, {"body": "4", "embedding": "8", "head": "4"})

    def test_config_of_a_quantized_folder_may_deny_the_shared_table(self):
        self.assertTrue(Model().read({**TINY, "tie_word_embeddings": False})["tied_head"])


class Refused(unittest.TestCase):
    def test_a_wrong_width_is_no_number(self):
        for width in (4, 8):
            with self.subTest(stored=width), self.assertRaisesRegex(ValueError, "do not hold 256 x 256 at"):
                Model(widths={"o": width}, change="said wrongly").read()
        with self.assertRaisesRegex(ValueError, "do not hold 256 x 256 at 4 bits"):
            Model(change="half the codes").read()

    def test_changed_graphs(self):
        for change, reason in {"thrown away": "1 body 256x512 missing", "one more": "1 body 256x256 too many", "plain matrix": "1 body 256x256 too many",
                               "left over": "no weight of config.json: 1 of 70x100", "more scales": "scales for 256 x 8 blocks",
                               "no logits": "no output named logits"}.items():
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, reason):
                Model(change=change).read()

    def test_weights_in_other_places_are_not_passed_over(self):
        """Wherever a file can hold a weight besides the list of the main graph: it is seen, and the file is refused."""
        for change, reason in {"a constant in a node": "no weight of config.json: 1 of 256x512", "a list of constants in a node": "no weight of config.json: 1 of 256x512",
                               "a graph in a node": "a graph of its own", "a sparse constant in a node": "sparse", "numbers in a node": "262144 bytes of its own",
                               "a function": "beside the graph", "a training graph": "beside the graph", "one long row": "no weight of config.json: 1 of 131072"}.items():
            for outside in (False, True):       # in the file, or in the one beside it
                with self.subTest(change=change, outside=outside), self.assertRaisesRegex(ValueError, reason):
                    Model(change=change, outside=outside).read()

    def test_another_maker_or_model(self):
        with self.assertRaisesRegex(ValueError, "made by pytorch: only files of onnxruntime-genai"):
            Model(maker="pytorch").read()
        for config in ({**TINY, "num_hidden_layers": 2}, {**TINY, "vocab_size": 321}):
            with self.assertRaisesRegex(ValueError, "not those of config.json"):
                Model().read(config)

    def test_cut_off(self):
        data = Model().bytes()
        for end in (len(data) - 1, len(data) // 2, 40):
            with self.subTest(end=end), self.assertRaises(ValueError):
                mb.read_onnx(Memory(data[:end]), TINY)


class Reference(unittest.TestCase):
    def test_cpu_folder_mixes_blocks_and_plain_matrices(self):
        class Mixed(Model):
            def product(self, name, rows, cols, width, x, out=None):
                if name != "k":
                    return super().product(name, rows, cols, width, x, out)
                self.tensor(name, [cols, rows], FLOAT16, bytes(2 * rows * cols))
                return self.node("MatMul", [x, name], "k.out")

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "config.json").write_text(json.dumps(TINY))
            for outside in (False, True):
                model = Mixed(widths={"gate": 8}, block=128, head=8, outside=outside)
                (path / "model.onnx").write_bytes(model.bytes())
                if outside:
                    (path / "model.onnx.data").write_bytes(bytes(model.data))
                entry = mb.read_model(tmp)
                body = entry["groups"]["body"]
                self.assertEqual(body["widths"], {"4": 0.7, "8": 0.2, "16": 0.1})
                self.assertEqual(body["bpw"], round(.7 * 4.15625 + .2 * 8.1875 + .1 * 16, 3))
                self.assertEqual(entry["groups"]["embedding"]["width"], "8")
                self.assertEqual(entry["groups"]["head"]["width"], "8")

    def test_command_writes_the_full_folder_key(self):
        import answer_check
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "cpu-int4-kld-block-128"
            path.mkdir()
            bits = root / "file-bits.json"
            (path / "config.json").write_text(json.dumps(TINY))
            (path / "model.onnx").write_bytes(Model(block=128).bytes())
            (path / "genai_config.json").write_text("{}")
            (path / "tokenizer.json").write_text("{}")
            key = answer_check.content_key(path, "onnxruntime-genai")
            old = {"other": {"read_from": "old"}, key: {"run_as": ["alias"]}}
            bits.write_text(json.dumps(old))
            with mock.patch.object(model_files, "BITS_FILE", bits), mock.patch.object(sys, "argv", ["model_files", "--onnx", str(path)]), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(model_files.main(), 0)
                saved = json.loads(bits.read_bytes())
                self.assertEqual(set(saved), set(old))
                self.assertEqual(saved["other"], old["other"])
                self.assertEqual(saved[key]["run_as"], ["alias"])
                self.assertTrue(saved[key]["read_from"].endswith("cpu-int4-kld-block-128/model.onnx"))
                self.assertNotIn(tmp, saved[key]["read_from"])
                expected = Model(block=128).read()
                for field in ("format", "groups", "tied_head", "bpw"):
                    self.assertEqual(saved[key][field], expected[field])
                (path / "model.onnx").write_bytes(b"broken")
                with self.assertRaises((ValueError, SystemExit)):
                    model_files.main()
                self.assertEqual(json.loads(bits.read_bytes()), saved)

    def test_register_reads_the_graph_and_preserves_other_folders_and_aliases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model, graph = Model(outside=True), root / "model.onnx"
            graph.write_bytes(model.bytes())
            key = recipe.sha256(graph)
            (root / "config.json").write_text(json.dumps(TINY))
            bits, registry = root / "bits.json", root / "recipes.json"
            alias = ["org/m/genai_config.json"]
            other = {"model_id": "org/another", "folder": "gpu"}
            registry.write_text(json.dumps({"recipes": [other]}))
            bits.write_text(json.dumps({"other": {"read_from": "old"}, key: {"run_as": alias}}))
            args = ["recipe", tmp, "--model-id", "org/m", "--folder", "cpu/tiny", "--revision", "abc", "--register"]
            with mock.patch.object(recipe, "REGISTRY", str(registry)), mock.patch.object(model_files, "BITS_FILE", bits), \
                    mock.patch.object(recipe, "describe", return_value={}), mock.patch.object(recipe, "label", return_value="tiny"), \
                    mock.patch.object(recipe, "source_commit", return_value={"id": "abc", "date": "2026-01-01"}), mock.patch.object(sys, "argv", args), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                original = bits.read_bytes(), registry.read_bytes()
                with self.assertRaises(ValueError):
                    recipe.main()
                self.assertEqual((bits.read_bytes(), registry.read_bytes()), original)
                (root / "model.onnx.data").write_bytes(bytes(model.data))
                self.assertEqual(recipe.main(), 0)
            self.assertIn(other, recipe.load_registry(registry)["recipes"])
            self.assertTrue(recipe.lookup("org/m", "cpu/tiny", key, registry))
            saved = json.loads(bits.read_text())
            self.assertEqual(saved["other"], {"read_from": "old"})
            self.assertEqual(saved[key]["run_as"], alias)
            self.assertEqual(saved[key]["read_from"], "org/m/cpu/tiny/model.onnx")
            self.assertEqual(saved[key]["groups"], mb.read_model(str(graph))["groups"])

    def test_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            model, path = Model(outside=True), Path(tmp) / "model.onnx"
            path.write_bytes(model.bytes())
            with self.assertRaisesRegex(ValueError, "no config.json beside"):
                mb.read_model(str(path))
            (Path(tmp) / "config.json").write_text(json.dumps(TINY))
            with self.assertRaisesRegex(ValueError, "of the data file do not hold"):
                mb.read_model(str(path))
            path.with_name("model.onnx.data").write_bytes(bytes(model.data))
            r = mb.read_model(str(path))
            self.assertEqual((r["format"], mb.group_width(r, "body"), mb.group_width(r, "head")), ("onnx", "4", "8"))
            path.with_name("model.onnx.data").write_bytes(bytes(model.data - 1))
            with self.assertRaisesRegex(ValueError, "of the data file do not hold"):
                mb.read_model(str(path))


if __name__ == "__main__":
    unittest.main()

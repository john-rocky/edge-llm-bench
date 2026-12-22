"""Selftest of model_bits.py: the decoder stored without its graph (Gemma 4's *-gpu.litertlm)."""
import unittest
from unittest import mock

import model_bits as mb

F32, I32, I4, I8, U8 = 0, 2, 17, 9, 3


def weight(name, rows, cols, width, kind, scales=None):
    n = rows * cols
    return {name + ".w": (kind, n * width // 8), name + ".w.sum_i": (I32, rows * 4),
            name + ".w_quantized_scale": (F32, (scales or rows) * 4)}


def dense(embed_width=4, embed_kind=I4, hidden=64, ffn=256, q=128, layers=2, block=32):
    t = {"transformer.final_norm.scale": (F32, hidden * 4)}
    t |= weight("transformer.embedder.input_embedding", 1024, hidden, embed_width, embed_kind)
    for i in range(layers):
        p = f"transformer.layer_{i}."
        t |= weight(p + "attn.q", q, hidden, 4, I4, q * hidden // block)
        t |= weight(p + "attn.k", q // 2, hidden, 4, I4, q // 2 * hidden // block)
        t |= weight(p + "attn.v", q // 2, hidden, 4, I4, q // 2 * hidden // block)
        t |= weight(p + "attn.attn_vec_einsum", hidden, q, 4, I4, q * hidden // block)
        t |= weight(p + "mlp.ff_gate", ffn, hidden, 4, I4, ffn * hidden // block)
        t |= weight(p + "mlp.ff1", ffn, hidden, 4, I4, ffn * hidden // block)
        t |= weight(p + "mlp.linear", hidden, ffn, 4, I4, ffn * hidden // block)
        t[p + "pre_attention_norm.scale"] = (F32, hidden * 4)
    return t


def per_layer(scale_bytes):
    """A per-layer table of 1024 rows of 8, whose scales are typed as their bytes."""
    name = "transformer.layer_0.per_layer_embeddings"
    return {"transformer.embedder.per_layer_projection_norm.scale": (F32, 8 * 4),
            name + ".w": (U8, 1024 * 8 // 2), name + ".w_quantized_scale": (U8, scale_bytes)}


def groups(t):
    tally = mb.Tally()
    for g, w in mb.artisan_weights(t):
        tally.add(g, w["n"], w["width"], w["bits"], w["form"])
    return tally.result("litertlm")


class Artisan(unittest.TestCase):
    def test_dense_is_four_bits_with_its_scales(self):
        r = groups(dense())
        self.assertEqual({g: v["width"] for g, v in r["groups"].items()}, {"body": "4", "embedding": "4"})
        self.assertEqual(r["groups"]["body"]["bpw"], 5.0)  # one FLOAT32 scale per 32 weights
        self.assertEqual(list(r["groups"]["body"]["forms"]), ["INT4 block 32"])
        self.assertEqual(list(r["groups"]["embedding"]["forms"]), ["INT4 per channel"])
        self.assertTrue(r["tied_head"])

    def test_two_bit_table_typed_int8(self):
        self.assertEqual(groups(dense(2, I8))["groups"]["embedding"]["width"], "2")

    def test_experts_count_once_per_expert(self):
        t = dense()
        p = "transformer.layer_0.mlp1."
        t |= weight(p + "router_logits", 8, 64, 4, I4)
        for role, rows, cols in (("ff_gate", 32, 64), ("ff1", 32, 64), ("linear", 64, 32)):
            t |= weight(p + role, rows, cols * 8, 4, I4)
        got = {w["name"]: w["n"] for _, w in mb.artisan_weights(t)}
        self.assertEqual(got[p + "ff_gate.w"], 32 * 64 * 8)
        self.assertEqual(got[p + "linear.w"], 64 * 32 * 8)

    def test_drafter_is_left_out(self):
        t = dense()
        before = groups(t)
        t |= weight("eevee.pre_proj", 64, 128, 8, I8)
        self.assertEqual(groups(t), before)

    def test_per_layer_scales_typed_as_bytes(self):
        ple = groups(dense() | per_layer(1024 * 4))["groups"]["ple"]
        self.assertEqual((ple["weights"], ple["width"], list(ple["forms"])), (8192, "4", ["INT4 per channel"]))

    def test_a_token_table_is_needed(self):
        t = {k: v for k, v in dense().items() if k != "transformer.embedder.input_embedding.w"}
        t["transformer.embedder.per_layer_projection_norm.scale"] = (F32, 8 * 4)
        t |= weight("transformer.embedder.per_layer_embeddings", 1024, 8, 4, I4)
        with self.assertRaisesRegex(ValueError, "no token embedding"):
            groups(t)

    def test_what_is_not_known_is_refused(self):
        cases = {"an unknown role": weight("transformer.layer_0.attn.extra", 64, 64, 4, I4),
                 "a weight outside the decoder": weight("encoder.proj", 64, 64, 4, I4),
                 "row sums of 2 bytes": {"transformer.embedder.input_embedding.w.sum_i": (7, 1024 * 2)},
                 "a weight of an unknown type": {"transformer.layer_0.attn.q.w": (99, 128 * 64 // 2)},
                 "a float weight": {"transformer.layer_0.attn.q.w": (F32, 128 * 64)},
                 "scales of 2 bytes": {"transformer.layer_0.attn.q.w_quantized_scale": (1, 128 * 2)},
                 "per-layer scales of one byte per row": per_layer(1024),
                 "three scales": {"transformer.layer_0.attn.q.w_quantized_scale": (F32, 12)},
                 "a large float tensor named as a scale": {"transformer.layer_0.other.scale": (F32, 1 << 20)},
                 "a name with no known role": {"transformer.layer_0.attn.lora_a": (I4, 1 << 20)},
                 "a size that fits no width": {"transformer.layer_0.attn.q.w": (I4, 1000)},
                 "a 4-bit type stored at 8 bits": {"transformer.layer_0.attn.q.w": (I4, 128 * 64)}}
        for what, extra in cases.items():
            with self.subTest(what), self.assertRaises(ValueError):
                groups(dense() | extra)
        for gone in ("transformer.layer_0.attn.q.w.sum_i", "transformer.layer_0.attn.q.w_quantized_scale",
                     "transformer.final_norm.scale"):
            t = dense()
            del t[gone]
            with self.subTest(gone), self.assertRaises(ValueError):
                groups(t)


class SharedTables(unittest.TestCase):
    """Two graphs of one .litertlm that read the same table (the weights of each section are given, not parsed)."""
    VOCAB, HIDDEN = 1000, 64
    LOOKUP, DENSE = 7, 9  # TFLite operator codes: EMBEDDING_LOOKUP, FULLY_CONNECTED

    def read(self, decoder, embedder, homes=("tf_lite_prefill_decode", "tf_lite_embedder")):
        """Each weight: (name, rows, width, operator, external group, offset)."""
        sections, begin = [], 0
        for kind, model_type in [(3, "tf_lite_prefill_decode"), (3, "tf_lite_embedder"), *((7, x) for x in homes)]:
            begin += 1_000_000
            sections.append({"begin": begin, "end": begin + 1_000_000, "kind": kind, "items": {"model_type": model_type}})

        def weights(_, start, __):
            for name, rows, width, op, group, offset in (decoder if start == 1_000_000 else embedder):
                n = rows * self.HIDDEN
                yield {"name": name, "shape": [rows, self.HIDDEN], "n": n, "width": width, "bits": n * width, "form": f"INT{width}",
                       "readers": {op}, "key": ("ext", 1, offset, n * width // 8), "group": group}

        class Source:
            def read(self, pos, _):
                return b"TFL3" if pos < 3_000_000 else b"\0\0\0\0"  # the weights sections hold no graph

        with mock.patch.object(mb, "litertlm_sections", lambda src: sections), \
                mock.patch.object(mb, "tflite_weights", lambda *a: list(weights(*a))):
            return mb.read_litertlm(Source())

    def body(self):
        return ("layer", 5000, 4, self.DENSE, "tflite_weights", 500_000)

    def table(self, group="tflite_weights", offset=0, width=8, op=None):
        return ("table", self.VOCAB, width, op or self.LOOKUP, group, offset)

    def test_a_table_two_graphs_read_counts_once(self):
        got = self.read([self.body(), self.table("tflite_weights:tf_lite_embedder")], [self.table()])["groups"]
        self.assertEqual(got["embedding"]["weights"], self.VOCAB * self.HIDDEN)
        self.assertEqual(got["embedding"]["width"], "8")

    def test_two_stored_tables_count_twice(self):
        got = self.read([self.body(), self.table()], [self.table()])["groups"]  # each in its own weights section
        self.assertEqual(got["embedding"]["weights"], 2 * self.VOCAB * self.HIDDEN)
        got = self.read([self.body(), self.table("tflite_weights:tf_lite_embedder", 64_000)], [self.table()])["groups"]
        self.assertEqual(got["embedding"]["weights"], 2 * self.VOCAB * self.HIDDEN)

    def test_a_head_of_its_own_stays_a_head(self):
        got = self.read([self.body(), self.table(op=self.DENSE, width=4)], [self.table()])
        self.assertEqual((got["groups"]["head"]["width"], got["groups"]["embedding"]["width"]), ("4", "8"))
        self.assertFalse(got["tied_head"])

    def test_a_head_without_the_padding_rows_is_a_head(self):
        for rows, group in ((995, "head"), (980, "body"), (1005, "body")):
            got = self.read([self.body(), ("lm_head", rows, 4, self.DENSE, "tflite_weights", 0)], [self.table()])["groups"]
            self.assertEqual(got[group]["weights"], rows * self.HIDDEN + (5000 * self.HIDDEN if group == "body" else 0))

    def test_a_head_that_reads_the_embedding_is_tied(self):
        got = self.read([self.body(), self.table("tflite_weights:tf_lite_embedder", op=self.DENSE)], [self.table()])
        self.assertTrue(got["tied_head"])
        self.assertEqual(got["groups"]["embedding"]["weights"], self.VOCAB * self.HIDDEN)

    def test_an_unclear_home_is_not_merged(self):
        for homes in (("tf_lite_prefill_decode",), ("tf_lite_embedder", "tf_lite_embedder")):
            got = self.read([self.body(), self.table("tflite_weights:tf_lite_embedder")], [self.table()], homes)["groups"]
            self.assertEqual(got["embedding"]["weights"], 2 * self.VOCAB * self.HIDDEN)

    def test_one_table_read_at_two_widths_is_refused(self):
        with self.assertRaisesRegex(ValueError, "different weights"):
            self.read([self.body(), ("table", self.VOCAB * 2, 4, self.LOOKUP, "tflite_weights:tf_lite_embedder", 0)], [self.table()])


if __name__ == "__main__":
    unittest.main()

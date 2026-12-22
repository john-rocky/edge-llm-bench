"""Selftest of model_bits.py: the decoder stored without its graph (Gemma 4's *-gpu.litertlm)."""
import unittest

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


if __name__ == "__main__":
    unittest.main()

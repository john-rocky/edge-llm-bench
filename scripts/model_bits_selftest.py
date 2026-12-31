"""Selftest of model_bits.py: the decoder stored without its graph (Gemma 4's *-gpu.litertlm), and a Hub that does not answer."""
import contextlib
import http.server
import io
import json
import socket
import ssl
import struct
import threading
import time
import types
import unittest
import urllib.error
import warnings
from unittest import mock

import model_bits as mb

F32, I32, I4, I8, U8 = 0, 2, 17, 9, 3


class Counted(io.BytesIO):
    """A file that counts how often it is read."""
    def __init__(self, data):
        super().__init__(data)
        self.size, self.reads = len(data), 0

    def read(self, pos, size):
        self.reads += 1
        if pos + size > self.size:
            raise ValueError("outside the file")
        return self.getvalue()[pos:pos + size]


def gguf_with_words(words, count=None):
    """The head of a GGUF file whose tokenizer holds these words, with a fact behind them and no tensor."""
    def text(value):
        return struct.pack("<Q", len(value)) + value
    listed = struct.pack("<IIQ", 9, 8, len(words) if count is None else count) + b"".join(map(text, words))
    return (struct.pack("<4sIQQ", b"GGUF", 3, 0, 2) + text(b"tokenizer.ggml.tokens") + listed
            + text(b"general.architecture") + struct.pack("<I", 8) + text(b"qwen3"))


class LongLists(unittest.TestCase):
    """A tokenizer is a list of hundreds of thousands of strings that no reader here needs."""
    def test_what_stands_behind_the_list_is_found_with_few_reads(self):
        words = [b"", b"a", "\u00e9".encode(), b"x" * 300_000, b"", *(b"%d" % n for n in range(200_000)), b"y" * mb.BLOCK]
        file = Counted(gguf_with_words(words))
        self.assertEqual(mb.gguf_facts(mb.Cursor(file)), (0, {"tokenizer.ggml.tokens": None, "general.architecture": "qwen3"}))
        self.assertLess(file.reads, 60)

    def test_every_length_of_the_last_word_ends_at_its_place(self):
        for size in (0, 1, 7, 8, 9, mb.BLOCK - 9, mb.BLOCK - 8, mb.BLOCK - 7, mb.BLOCK, mb.BLOCK + 1):
            for words in ([b"z" * size], [b"z" * size, b"end"], [b"z" * size] * 3, []):
                self.assertEqual(mb.gguf_facts(mb.Cursor(Counted(gguf_with_words(words))))[1]["general.architecture"], "qwen3", (size, len(words)))

    def test_a_list_that_goes_past_the_end_of_the_file_is_refused(self):
        for file in (Counted(gguf_with_words([b"a", b"b"], count=1 << 40)), Counted(gguf_with_words([b"abc" * 9] * 5)[:-90])):
            with self.assertRaises(ValueError):
                mb.gguf_facts(mb.Cursor(file))
        length = (2).to_bytes(8, "little")
        whole = mb.Cursor(Counted(length + b"ab"))
        whole.pass_strings(1)
        self.assertEqual(whole.pos, 10)
        shrinking = types.SimpleNamespace(size=100, read=lambda pos, size: b"abc")       # cut while it is read
        for file in (Counted(length + b"a"), shrinking):
            with self.assertRaises(ValueError):
                mb.Cursor(file).pass_strings(1)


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


class ExpertCount(unittest.TestCase):
    def test_the_number_of_experts_by_the_names_of_the_families(self):
        for config, count in (({"model_type": "qwen3"}, 0), ({"num_experts": 128, "num_experts_per_tok": 8}, 128), ({"n_routed_experts": 64, "n_shared_experts": 1}, 64),
                              ({"model_type": "mixtral", "num_local_experts": 8}, 8), ({"model_type": "granitemoehybrid", "num_local_experts": 0}, 0),
                              ({"model_type": "gemma4", "text_config": {"enable_moe_block": False, "num_experts": None}}, 0),
                              ({"model_type": "gemma4", "text_config": {"enable_moe_block": True, "num_experts": 128}}, 128),
                              ({"moe_num_experts": [64, 32]}, 64), ({"vision_config": {"num_experts": 4}}, 0),
                              ({"model_type": "new_moe", "hidden_size": 9}, None), ({"moe_intermediate_size": 512}, None)):
            self.assertEqual(mb.expert_count(config), count, config)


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
                mock.patch.object(mb, "tflite_weights", lambda *a: list(weights(*a))), mock.patch.object(mb, "program_weights", lambda *a: []):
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


def flat(fields):
    """(vtable, table) of one FlatBuffers table {slot: number, text, numbers, tables or one table}. Every number takes 8 bytes."""
    slots = {slot: 4 + 8 * i for i, slot in enumerate(fields)}
    head = struct.pack("<HH", 6 + 2 * max(fields), 4 + 8 * len(fields)) + b"".join(struct.pack("<H", slots.get(s, 0)) for s in range(max(fields) + 1))
    inline, tail = struct.pack("<i", len(head)), b""
    for slot, value in fields.items():
        if isinstance(value, int):
            inline += struct.pack("<q", value)
            continue
        behind = 4 + 8 * len(fields) + len(tail) - slots[slot]
        if isinstance(value, dict):
            vtable, table = flat(value)
            behind, value = behind + len(vtable), vtable + table
        elif isinstance(value, str):
            value = struct.pack("<I", len(value)) + value.encode() + b"\0"
        elif value and isinstance(value[0], dict):
            offsets, tables = b"", b""
            for i, (vtable, table) in enumerate(map(flat, value)):
                offsets += struct.pack("<I", 4 * (len(value) - i) + len(tables) + len(vtable))
                tables += vtable + table
            value = struct.pack("<I", len(value)) + offsets + tables
        else:
            value = struct.pack(f"<I{len(value)}i", len(value), *value)
        inline += struct.pack("<q", behind)
        tail += value
    return head, inline + tail


class HelperInTheGraph(unittest.TestCase):
    """A helper model whose weights lie in the decoder's own section: a real, small graph is parsed."""
    TABLE, LAYER = ("table", 2000, I4), ("layer", 6000, I4)
    HELPER = [("draft.kv", 1500, I8), ("d0.qkv", 3000, I8)]

    def read(self, graphs):
        """`graphs`: {signature: [(name, rows, type), ...]}; the table is looked up, everything else multiplied, a "both ..." too."""
        names = list(dict.fromkeys(w for weights in graphs.values() for w in weights))
        ids = {w: i + 1 for i, w in enumerate(names)}
        model = {1: [{3: 7}, {3: 9}], 4: [{0: []}], 8: [{0: "tflite_weights"}],
                 2: [{0: [{0: [w[1], 64], 1: w[2], 2: 0, 3: w[0], 4: {2: [0] * w[1]}, 10: ids[w]} for w in weights],
                      3: [{0: k, 1: [i]} for i, w in enumerate(weights) for k in (0, 1) if k == (w[0] != "table") or w[0].startswith("both")], 4: key} for key, weights in graphs.items()],
                 7: [{2: key, 4: i} for i, key in enumerate(graphs)],
                 9: [{0: i, 1: 0, 2: 1_000_000 * i, 3: w[1] * 64} for w, i in ids.items()]}
        vtable, table = flat(model)
        data = struct.pack("<I", 8 + len(vtable)) + b"TFL3" + vtable + table
        sections = [{"begin": 0, "end": len(data), "kind": 3, "items": {"model_type": "tf_lite_prefill_decode"}},
                    {"begin": len(data), "end": len(data) + 1, "kind": 7, "items": {"model_type": "tf_lite_prefill_decode"}}]
        source = types.SimpleNamespace(read=lambda pos, size: data[pos:pos + size].ljust(size, b"\0"), prefetch=lambda at: None)
        with mock.patch.object(mb, "litertlm_sections", lambda src: sections):
            return mb.read_litertlm(source)["groups"]

    def test_a_helper_in_the_graph_is_left_out(self):
        own = [self.TABLE, self.LAYER]
        plain = self.read({"prefill_128": own, "decode": own})
        self.assertEqual((plain["body"]["weights"], plain["body"]["width"], plain["embedding"]["width"]), (6000 * 64, "4", "4"))
        # The ordinary signatures fill the helper's own cache, so they read draft.kv too.
        with_helper = {"prefill_128": own + self.HELPER[:1], "decode": own + self.HELPER[:1], "verify": own + self.HELPER}
        self.assertEqual(self.read(with_helper), plain)

    def test_a_head_that_the_helper_looks_up_too(self):
        got = self.read({"decode": [self.TABLE, self.LAYER, ("both head", 2000, I4)]})
        self.assertEqual({g: got[g]["weights"] for g in got}, {"body": 6000 * 64, "embedding": 2000 * 64, "head": 2000 * 64})
        tied = self.read({"decode": [("both tables", 2000, I4), self.LAYER]})
        self.assertEqual({g: tied[g]["weights"] for g in tied}, {"body": 6000 * 64, "embedding": 2000 * 64})

    def test_what_an_ordinary_reply_reads_is_counted(self):
        own = [self.TABLE, self.LAYER]
        self.assertEqual(self.read({"decode": own, "verify": own})["body"]["weights"], 6000 * 64)
        self.assertEqual(self.read({"decode": own + self.HELPER})["body"]["weights"], 10500 * 64)     # no verify: no helper


class StandIn(http.server.ThreadingHTTPServer):
    """The Hub and its storage host on this machine. `answer(call, path, span)` serves a request; `asked` holds all of them."""
    daemon_threads = True
    request_queue_size = 64
    data = bytes(range(256)) * 512 * 40  # 40 blocks

    def __init__(self, answer):
        super().__init__(("127.0.0.1", 0), Call)
        self.answer, self.asked, self.over = answer, [], threading.Event()


class Call(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        span = tuple(map(int, self.headers["Range"][6:].split("-"))) if self.headers["Range"] else None
        self.server.asked.append((self.path, span))
        self.server.answer(self, self.path, span)

    def send(self, code, data=b"", pause=None, **headers):
        self.send_response(code)
        for name, value in {**headers, "Content-Length": len(data)}.items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        for i in range(0, len(data), 1 << 16):
            if pause:
                time.sleep(pause)
            self.wfile.write(data[i:i + (1 << 16)])

    def part(self, span, **how):
        self.send(206, self.server.data[span[0]:span[1] + 1], **how)

    def hang(self):
        self.server.over.wait(30)
        self.close_connection = True


class HubTrouble(unittest.TestCase):
    def setUp(self):
        quiet = warnings.catch_warnings()
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        warnings.simplefilter("ignore", ResourceWarning)  # urllib leaves the socket of a call that failed to Python

    def hub(self, answer, wait=mb.WAIT):
        server = StandIn(answer)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.over.set)
        self.pauses = []
        clock = types.SimpleNamespace(monotonic=time.monotonic, sleep=self.pauses.append)
        for name, value in (("HUB", f"http://127.0.0.1:{server.server_port}"), ("WAIT", wait), ("time", clock)):
            patched = mock.patch.object(mb, name, value)
            patched.start()
            self.addCleanup(patched.stop)
        return server

    def said(self, ask, error=None):
        """(what ask() gave or raised, the lines it told)"""
        with contextlib.redirect_stderr(io.StringIO()) as err:
            if error is None:
                out = ask()
            else:
                with self.assertRaises(error) as caught:
                    ask()
                out = caught.exception
        return out, err.getvalue().splitlines()

    def file(self):
        return mb.HubFile("org/repo", "a.gguf", "main", len(StandIn.data))

    def asked(self, server, count):
        """How often the Hub was asked, with every call that is still in its line: a caller that has given up does not wait for it."""
        end = time.monotonic() + 60
        while len(server.asked) < count and time.monotonic() < end:
            time.sleep(0.01)
        return len(server.asked)

    def told(self, lines, what, end):
        self.assertEqual(lines[:-1], [f"Hugging Face {what}, try {n} of 4" for n in (2, 3, 4)])
        self.assertRegex(lines[-1], rf"^Hugging Face {what}: 4 tries failed\. {end}.*, then run the same command again\.$")

    def test_a_silent_hub_is_told_from_the_second_try_on(self):
        first, whole = mb.WAIT, mb.TRIES * mb.WAIT
        server = self.hub(lambda call, path, span: call.hang(), wait=0.25)
        _, lines = self.said(lambda: mb.hub_json("models/org/name"), OSError)
        self.told(lines, "does not answer", "Check the network")
        self.assertEqual(self.asked(server, 4), 4)
        self.assertLessEqual(first, 65)  # the first line
        self.assertLess(whole + sum(self.pauses), 300)  # the end

    def test_a_silent_storage_host_is_told_once_for_all_ranges(self):
        def answer(call, path, span):
            if path.startswith("/org/"):
                call.send(302, Location="/store" + path)
            elif span == (0, 0):
                mb.WAIT = 0.25  # only what comes after this answer hangs, and only there is the waiting short
                call.part(span)
            else:
                call.hang()
        server = self.hub(answer)
        error, lines = self.said(lambda: self.file().prefetch(range(0, len(server.data), 2 * mb.BLOCK)), ConnectionError)
        self.told(lines, "does not answer", "Check the network")
        self.assertIn("/org/repo/resolve/main/a.gguf: ", str(error))
        # 20 ranges over 12 connections: those in line do not wait once more for a host that is silent
        self.assertLessEqual(sum(span != (0, 0) for _, span in server.asked), 4 * 12)

    def test_a_silent_hub_holds_up_no_thread_after_another(self):
        server = self.hub(lambda call, path, span: call.hang(), wait=0.25)
        _, lines = self.said(lambda: self.file().prefetch(range(0, len(server.data), 2 * mb.BLOCK)), ConnectionError)
        self.told(lines, "does not answer", "Check the network")
        self.assertEqual(self.asked(server, 4), 4)

    def test_the_code_of_an_overloaded_hub_is_named(self):
        self.hub(lambda call, path, span: call.send(503))
        for ask in (lambda: mb.hub_json("models/org/name"), lambda: mb.open_hub(f"{mb.HUB}/org/repo/resolve/main/LICENSE")):
            error, lines = self.said(ask, urllib.error.HTTPError)
            self.assertEqual(error.code, 503)
            self.told(lines, "answers with HTTP 503", "Look at https://status")
        _, lines = self.said(lambda: self.file().read(0, 8), ConnectionError)
        self.told(lines, "answers with HTTP 503", "Look at https://status")

    def test_a_short_request_shares_its_wait_with_the_answer(self):
        done = threading.Event()

        class Answer(io.BytesIO):
            headers = {}

            def read(self, *args):
                time.sleep(0.18)
                return super().read(*args)

            def close(self):
                super().close()
                done.set()

        def open_page(request, timeout):
            time.sleep(0.18)
            return Answer(b'{"sha": "commit", "siblings": []}')

        door = types.SimpleNamespace(open=open_page)
        with mock.patch.object(mb, "opener", return_value=door), mock.patch.object(mb, "QUICK", 0.25):
            with self.assertRaises(TimeoutError):
                mb.hub_files("org/repo", patient=False)
            self.assertTrue(done.wait(2), "the answer was not closed")

    def test_a_rate_limit_is_named_and_waited_out(self):
        limits = [{"Retry_After": 7}, {}]
        self.hub(lambda call, path, span: call.send(429, **limits.pop(0)) if limits else call.send(200, b"[1]"))
        out, lines = self.said(lambda: mb.hub_json("models"))
        self.assertEqual((out, self.pauses), ([1], [7, 75]))
        self.assertEqual(lines, [f"Hugging Face answers with HTTP 429, too many requests: waiting {s} s, then try {n} of 6"
                                 for s, n in ((7, 2), (75, 3))])

    def test_a_rate_limit_that_stays_ends_after_one_round(self):
        server = self.hub(lambda call, path, span: call.send(429, Retry_After=1))
        for ask, error in ((lambda: mb.hub_json("models"), urllib.error.HTTPError), (lambda: self.file().read(0, 8), ConnectionError)):
            server.asked.clear()
            _, lines = self.said(ask, error)
            self.assertEqual((len(server.asked), len(lines)), (6, 6))
            self.assertRegex(lines[-1], "still answers with HTTP 429.* Wait ten minutes, then run the same command again")

    def test_a_closed_file_is_no_trouble_of_the_hub(self):
        for code in (401, 403, 404):
            server = self.hub(lambda call, path, span, code=code: call.send(code))
            for ask in (lambda: mb.hub_json("models/org/name"), lambda: self.file().read(0, 8)):
                server.asked.clear()
                error, lines = self.said(ask, urllib.error.HTTPError)
                self.assertEqual((error.code, lines, len(server.asked)), (code, [], 1))

    def test_a_slow_line_gets_its_file(self):
        for wait in (1, 5, 25):  # a busy computer may be silent for a whole second itself, and then the next pace counts
            server = self.hub(lambda call, path, span: call.part(span, pause=0.15 * mb.WAIT), wait=wait)
            file, began, size = self.file(), time.monotonic(), 9 << 16
            out, lines = self.said(lambda: file.read(0, size))
            self.assertGreater(time.monotonic() - began, mb.WAIT)
            if not lines:
                break
        self.assertEqual((out == server.data[:size], lines), (True, []))

    def test_only_what_is_missing_is_asked_for_again(self):
        seen = []

        def answer(call, path, span):
            bad = span[0] == 6 * mb.BLOCK and span not in seen
            seen.append(span)
            if bad:
                call.send(500)
            else:
                call.part(span)
        server = self.hub(answer)
        file = self.file()
        _, lines = self.said(lambda: file.prefetch(range(0, len(server.data), 2 * mb.BLOCK)))
        self.assertEqual(lines, ["Hugging Face answers with HTTP 500, try 2 of 4"])
        spans = [span for _, span in server.asked if span != (0, 0)]
        self.assertEqual((len(spans), len(set(spans))), (21, 20))
        self.assertEqual({b: data == server.data[b * mb.BLOCK:(b + 1) * mb.BLOCK] for b, data in file.blocks.items()},
                         dict.fromkeys(range(0, 40, 2), True))

    def test_an_answer_that_stops_half_way_is_asked_for_again(self):
        def answer(call, path, span):
            if len(server.asked) > 1:
                return call.send(200, json.dumps({"id": "org/name"}).encode())
            call.send_response(200)
            call.send_header("Content-Length", "100")
            call.end_headers()
            call.wfile.write(b'{"id"')
            call.close_connection = True
        server = self.hub(answer)
        self.assertEqual(self.said(lambda: mb.hub_json("models/org/name")),
                         ({"id": "org/name"}, ["Hugging Face closed the connection, try 2 of 4"]))

    def test_a_link_that_has_expired_is_asked_for_again(self):
        def answer(call, path, span):
            links = sum(asked.startswith("/org/") for asked, _ in server.asked)
            if path.startswith("/org/"):
                call.send(302, Location=f"/store/{links}")
            elif span == (0, 0) or path != "/store/1":
                call.part(span)
            else:
                call.send(403)
        server = self.hub(answer)
        out, lines = self.said(lambda: self.file().read(0, 8))
        self.assertEqual((out, lines), (server.data[:8], ["Hugging Face answers with HTTP 403, try 2 of 4"]))
        self.assertEqual(server.asked[-1][0], "/store/2")

    def test_a_range_that_came_short_is_asked_for_again(self):
        def answer(call, path, span):
            short = sum(asked != (0, 0) for _, asked in server.asked) == 1 and span != (0, 0)
            call.send(206, server.data[span[0]:span[1] + 1][:1000 if short else None])
        server = self.hub(answer)
        (out,), lines = self.said(lambda: self.file()._get([(0, 2000)]))
        self.assertEqual((out == server.data[:2000], lines),
                         (True, ["Hugging Face answers with 1000 bytes for a range of 2000, try 2 of 4"]))

    def test_a_certificate_that_is_not_trusted_is_not_tried_again(self):
        fault = ssl.SSLCertVerificationError(1, "certificate verify failed")
        for error in (fault, urllib.error.URLError(fault)):
            with mock.patch.object(mb, "ask", side_effect=error) as asked:
                caught, lines = self.said(lambda: mb.hub_json("models"), type(error))
            self.assertEqual((caught, asked.call_count, lines), (error, 1, []))

    def test_the_next_address_is_tried_and_reading_keeps_its_own_wait(self):
        with socket.socket() as closed, socket.socket() as living:
            for one in (closed, living):
                one.bind(("127.0.0.1", 0))
            living.listen()
            places = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", one.getsockname()) for one in (closed, closed, living, living)]
            with mock.patch.object(mb.socket, "getaddrinfo", return_value=places), mb.connect(("hub", 443), 40) as conn:
                self.assertEqual((conn.getpeername(), conn.gettimeout()), (living.getsockname(), 40))

    def test_all_addresses_share_one_wait(self):
        now = [0.0]

        class Dead:
            def __init__(self, *_):
                pass

            def settimeout(self, seconds):
                self.wait = seconds

            def connect(self, place):
                now[0] += self.wait
                raise TimeoutError("timed out")

            def close(self):
                pass

        places = [(2, 1, 6, "", (f"192.0.2.{n}", 443)) for n in range(12)]
        with mock.patch.object(mb.socket, "getaddrinfo", return_value=places), mock.patch.object(mb.socket, "socket", Dead), \
                mock.patch.object(mb, "time", types.SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: None)), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(OSError):
                mb.hub_json("models/org/name")
        self.assertEqual(err.getvalue().splitlines()[0], "Hugging Face does not answer, try 2 of 4")
        self.assertLessEqual(now[0], 4 * mb.WAIT)


if __name__ == "__main__":
    unittest.main()

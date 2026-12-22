#!/usr/bin/env python3
"""Read the stored bits per weight of a model file from the file itself, never from its card or name.

    python3 scripts/model_bits.py litert-community/Qwen3.5-0.8B/Qwen3.5-0.8B_mixed48_h1024.litertlm
    python3 scripts/model_bits.py unsloth/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-Q4_0.gguf
    python3 scripts/model_bits.py mlx-community/Qwen3.5-0.8B-MLX-4bit          # a safetensors folder
    python3 scripts/model_bits.py /local/path/model.gguf
    python3 scripts/model_bits.py /local/path/model.pte
    python3 scripts/model_bits.py /local/path/coreai-bundle
    python3 scripts/model_bits.py --compare A B [C ...]                        # group by group; exit 1 = they differ

Hub files are read by HTTP range requests for headers and metadata, without a full download.
Five formats, one output. Each large weight (rank >= 2, at least 65,536 elements) falls in one group:

    embedding   the token embedding table (a tied table is also the output head)
    head        the output projection, when it is stored on its own
    ple         a per-layer embedding table
    body        every other weight of the text decoder

Per group: the number of weights, the share stored at each element width (`widths`), and `bpw`, the average
bits per weight with scales and zero points. Vision, audio and drafter tensors are left out. All readers use the Python standard library.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import hashlib
import http.client
import json
import os
import re
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HUB = "https://huggingface.co"
MIN_WEIGHTS = 65536
BLOCK = 1 << 17
NEAR = 4  # blocks
AGENT = "edge-llm-bench/1.0"
# A group counts as stored at one width when at least this share of its weights is: a few small
# projections kept at another type do not change what a decode step streams.
ONE_WIDTH = 0.98


# ---------------------------------------------------------------- byte sources
class LocalFile:
    def __init__(self, path: str | Path):
        self.fh = open(path, "rb", buffering=0)
        self.size = os.fstat(self.fh.fileno()).st_size

    def read(self, pos: int, size: int) -> bytes:
        data = os.pread(self.fh.fileno(), size, pos)
        if len(data) != size:
            raise ValueError(f"short read at {pos}")
        return data

    def prefetch(self, positions) -> None:
        pass


def open_hub(url: str, headers: dict | None = None):
    """urlopen on the Hub that waits out a rate limit (HTTP 429), so a limit never reads as a missing file."""
    for attempt in range(6):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": AGENT, **(headers or {})}),
                                          timeout=60)
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 5:
                raise
            wait = e.headers.get("Retry-After", "")
            time.sleep(min(int(wait), 320) if wait.isdigit() else 75)
    raise AssertionError("not reached")


class HubFile:
    """One Hub file at a fixed revision, read in cached blocks over one kept-alive connection.

    Reads near the last one double the span fetched, forward or backward (a GGUF tokenizer and a TFLite graph's
    tables are megabytes in one piece); a jump goes back to one block (metadata between large weight buffers)."""

    def __init__(self, repo: str, name: str, revision: str, size: int):
        self.url = f"{HUB}/{repo}/resolve/{revision}/{urllib.parse.quote(name)}"
        self.size = size
        self.blocks: dict[int, bytes] = {}
        self.target = None
        self.local = threading.local()  # one connection per thread
        self.resolving = threading.Lock()
        self.last_span, self.span = (0, 0), 1

    def _get(self, start: int, end: int) -> bytes:
        error = ""
        for attempt in range(4):
            try:
                with self.resolving:  # follow the Hub's redirect to the storage host once, not once per thread
                    if self.target is None:
                        with open_hub(self.url, {"Range": "bytes=0-0"}) as r:
                            self.target = urllib.parse.urlsplit(r.url)
                    target = self.target
                if getattr(self.local, "conn", None) is None:
                    self.local.conn = http.client.HTTPSConnection(target.netloc, timeout=60)
                path = target.path + ("?" + target.query if target.query else "")
                self.local.conn.request("GET", path, headers={"Range": f"bytes={start}-{end - 1}", "User-Agent": AGENT})
                r = self.local.conn.getresponse()
                if r.status == 206 or (r.status == 200 and start == 0 and end == self.size):
                    data = r.read()
                    if len(data) == end - start:
                        return data
                    error = f"{len(data)} bytes for a range of {end - start}"
                else:
                    error = f"HTTP {r.status}"
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 404):
                    raise  # the file is closed or gone: not a fault of the network
                error = repr(e)
            except (OSError, http.client.HTTPException) as e:
                error = repr(e)
            self.target = self.local.conn = None  # a signed link can expire: resolve it again
            time.sleep(2 ** attempt)
        raise ConnectionError(f"{self.url}: {error}")  # never taken for an unreadable file

    def prefetch(self, positions) -> None:
        """Fetch the blocks that hold `positions`, several at a time."""
        need = sorted({p // BLOCK for p in positions if 0 <= p < self.size} - self.blocks.keys())
        runs: list[list[int]] = []
        for b in need:
            if runs and b - runs[-1][1] <= 1 and b - runs[-1][0] < 64:
                runs[-1][1] = b
            else:
                runs.append([b, b])
        if len(runs) < 2:
            return
        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            got = pool.map(lambda r: self._get(r[0] * BLOCK, min((r[1] + 1) * BLOCK, self.size)), runs)
            for (first, last), data in zip(runs, got):
                for b in range(first, last + 1):
                    self.blocks[b] = data[(b - first) * BLOCK:(b - first + 1) * BLOCK]

    def read(self, pos: int, size: int) -> bytes:
        if size == 0:
            return b""
        if pos < 0 or pos + size > self.size:
            raise ValueError(f"read of {size} bytes at {pos} is outside the file")
        first, last = pos // BLOCK, (pos + size - 1) // BLOCK
        need = [b for b in range(first, last + 1) if b not in self.blocks]
        if need:
            start, stop = need[0], need[-1] + 1
            near = start <= self.last_span[1] + NEAR and stop >= self.last_span[0] - NEAR
            self.span = min(self.span * 2, 64) if near else 1
            if start >= self.last_span[0]:
                stop = max(stop, start + self.span)
            else:
                start = min(start, stop - self.span)
            start, stop = max(start, 0), min(stop, (self.size - 1) // BLOCK + 1)
            data = self._get(start * BLOCK, min(stop * BLOCK, self.size))
            for b in range(start, stop):
                self.blocks[b] = data[(b - start) * BLOCK:(b - start + 1) * BLOCK]
            self.last_span = (start, stop)
        data = b"".join(self.blocks[b] for b in range(first, last + 1))
        return data[pos - first * BLOCK:pos - first * BLOCK + size]


def hub_json(path: str):
    with open_hub(f"{HUB}/api/{path}") as r:
        return json.load(r)


def hub_pages(path: str) -> list:
    """Every page of a Hub listing."""
    out, url = [], f"{HUB}/api/{path}"
    while url:
        with open_hub(url) as r:
            out += json.load(r)
            m = re.search(r'<([^>]+)>;\s*rel="next"', r.headers.get("Link") or "")
        url = m and m[1]
    return out


def hub_files(repo: str, revision: str = "main") -> tuple[str, dict[str, dict]]:
    """(commit, {file name: {size, sha256 or None}}) of a model repo."""
    info = hub_json(f"models/{repo}/revision/{urllib.parse.quote(revision, safe='')}?blobs=true")
    return info["sha"], {s["rfilename"]: {"size": s.get("size"), "sha256": (s.get("lfs") or {}).get("sha256")}
                         for s in info["siblings"]}


# ---------------------------------------------------------------- the tally all formats share
def numel(shape) -> int:
    n = 1
    for d in shape:
        n *= d
    return n


class Tally:
    def __init__(self):
        self.groups: dict[str, dict] = {}

    def add(self, group: str, weights: int, width, stored_bits: float, form: str) -> None:
        g = self.groups.setdefault(group, {"weights": 0, "bits": 0.0, "widths": collections.Counter(),
                                           "forms": collections.Counter()})
        g["weights"] += weights
        g["bits"] += stored_bits
        g["widths"][width] += weights
        g["forms"][form] += weights

    def result(self, fmt: str, **extra) -> dict:
        if not self.groups:
            raise ValueError("no large weight found in the file")
        out = {"format": fmt, **extra, "groups": {}}
        for name in ("body", "embedding", "head", "ple"):
            if name in self.groups:
                g = self.groups[name]
                n = g["weights"]
                top, most = g["widths"].most_common(1)[0]
                out["groups"][name] = {
                    "weights": n, "bpw": round(g["bits"] / n, 3),
                    "width": str(top) if most >= ONE_WIDTH * n else "mixed",  # from the counts, before rounding
                    "widths": {str(w): round(c / n, 4) for w, c in g["widths"].most_common()},
                    "forms": {f: round(c / n, 4) for f, c in g["forms"].most_common()}}
        total = sum(g["weights"] for g in self.groups.values())
        out["bpw"] = round(sum(g["bits"] for g in self.groups.values()) / total, 3)
        out["tied_head"] = "head" not in self.groups
        return out


def other_modality(name: str) -> bool:
    n = name.lower()
    return any(w in n for w in ("vision", "visual", "audio", "mtp", "drafter", "multi_modal", "mm_proj"))


# ---------------------------------------------------------------- GGUF
# ggml type id: (name, element width, bits per weight with scales)
GGML = {0: ("F32", 32, 32), 1: ("F16", 16, 16), 2: ("Q4_0", 4, 4.5), 3: ("Q4_1", 4, 5), 6: ("Q5_0", 5, 5.5),
        7: ("Q5_1", 5, 6), 8: ("Q8_0", 8, 8.5), 10: ("Q2_K", 2, 2.625), 11: ("Q3_K", 3, 3.4375),
        12: ("Q4_K", 4, 4.5), 13: ("Q5_K", 5, 5.5), 14: ("Q6_K", 6, 6.5625), 16: ("IQ2_XXS", 2, 2.0625),
        17: ("IQ2_XS", 2, 2.3125), 18: ("IQ3_XXS", 3, 3.0625), 19: ("IQ1_S", 1, 1.5625), 20: ("IQ4_NL", 4, 4.5),
        21: ("IQ3_S", 3, 3.4375), 22: ("IQ2_S", 2, 2.5625), 23: ("IQ4_XS", 4, 4.25), 28: ("F64", 64, 64),
        29: ("IQ1_M", 1, 1.75), 30: ("BF16", 16, 16)}
GGUF_SCALAR = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}


class Cursor:
    def __init__(self, src):
        self.src, self.pos = src, 0

    def take(self, n: int) -> bytes:
        data = self.src.read(self.pos, n)
        self.pos += n
        return data

    def num(self, fmt: str):
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self) -> str:
        return self.take(self.num("<Q")).decode("utf-8", "replace")

    def value(self, kind: int):
        if kind in GGUF_SCALAR:
            return self.num(GGUF_SCALAR[kind])
        if kind == 8:
            return self.string()
        if kind != 9:
            raise ValueError(f"unknown GGUF value type {kind}")
        inner, count = self.num("<I"), self.num("<Q")
        if inner in GGUF_SCALAR:
            self.pos += struct.calcsize(GGUF_SCALAR[inner]) * count
        else:
            for _ in range(count):
                self.value(inner)
        return None  # arrays are skipped: no reader here needs one


def gguf_group(name: str) -> str:
    if name.startswith("per_layer_token_embd"):
        return "ple"
    if name.startswith("token_embd"):
        return "embedding"
    return "head" if name == "output.weight" else "body"


def read_gguf(sources: list) -> dict:
    """`sources`: the shards of one model, in any order."""
    tally, kv, entries = Tally(), {}, []
    for src in sources:
        c = Cursor(src)
        if c.take(4) != b"GGUF":
            raise ValueError("not a GGUF file")
        c.num("<I")
        n_tensors, n_kv = c.num("<Q"), c.num("<Q")
        for _ in range(n_kv):
            key = c.string()
            value = c.value(c.num("<I"))
            kv.setdefault(key, value)  # the model's metadata stands in one shard
        for _ in range(n_tensors):
            name = c.string()
            shape = [c.num("<Q") for _ in range(c.num("<I"))]
            entries.append((name, shape, c.num("<I")))
            c.num("<Q")
    arch, expected, tensors = kv.get("general.architecture"), kv.get("split.tensors.count"), len(entries)
    if (kv.get("split.count") or 1) != len(sources):
        raise ValueError(f"{len(sources)} shard(s), the file names {kv['split.count']}")
    # the last `nextn` blocks are a next-token drafter, not the decoder
    drafts = kv.get(f"{arch}.nextn_predict_layers") or 0
    first_draft = (kv.get(f"{arch}.block_count") or 0) - drafts
    # the last `shared` blocks use an earlier block's keys and values; the file still holds their own projections, which
    # no engine reads and the other formats leave out
    # (checked on Gemma 4 only: another architecture's are counted as they stand)
    shared, first_shared = 0, 0
    if arch == "gemma4":
        shared, blocks = kv.get("gemma4.attention.shared_kv_layers") or 0, kv.get("gemma4.block_count")
        if shared and (drafts or type(shared) is not int or type(blocks) is not int or not 0 < shared < blocks):
            raise ValueError(f"{shared} shared key and value layers of {blocks} blocks, {drafts} drafting: not read")
        first_shared = (blocks or 0) - shared
    for name, shape, kind in entries:
        n = numel(shape)
        blk = re.match(r"blk\.(\d+)\.", name)
        if shared and blk and int(blk[1]) >= first_shared and re.fullmatch(r"blk\.\d+\.attn_[kv]\.weight", name):
            continue
        if len(shape) < 2 or n < MIN_WEIGHTS or other_modality(name) or ".nextn." in name:
            continue
        if drafts and blk and int(blk[1]) >= first_draft:
            continue
        if kind not in GGML:
            raise ValueError(f"{name}: unknown ggml type {kind}")
        label, width, bpw = GGML[kind]
        tally.add(gguf_group(name), n, width, n * bpw, label)
    if expected and expected != tensors:
        raise ValueError(f"{tensors} tensors in {len(sources)} shard(s), the split names {expected}")
    return tally.result("gguf", architecture=arch)


# ---------------------------------------------------------------- MLX (safetensors + config.json)
ST_BITS = {"F32": 32, "F16": 16, "BF16": 16, "U32": 32, "I8": 8, "U8": 8, "I32": 32}


def mlx_group(name: str) -> str:
    if "per_layer" in name and "embed" in name or ".ple.ple_embedding.ngram_embedding." in name:  # Gemma 4; Qwen4
        return "ple"
    if ("embed_tokens" in name or name.endswith("word_embeddings") or name.endswith(".wte")
            or name.endswith("backbone.embeddings")):  # nemotron_h names its embedding backbone.embeddings
        return "embedding"
    return "head" if name.endswith("lm_head") else "body"


def read_mlx(config: dict, sources: list, index: dict | None = None) -> dict:
    """`index`: the folder's model.safetensors.index.json; every tensor it names must be in the shards."""
    heads = {}
    for src in sources:
        n = struct.unpack("<Q", src.read(0, 8))[0]
        if not 0 < n < 100_000_000:
            raise ValueError(f"safetensors header of {n} bytes")
        head = json.loads(src.read(8, n))
        head.pop("__metadata__", None)
        heads.update(head)
    gone = {n for n in (index or {}).get("weight_map", {}) if n.endswith(".weight")
            and not other_modality(n)} - set(heads)
    if gone:
        raise ValueError(f"{len(gone)} tensors of the index are in no shard, first {min(gone)}")
    quant = config.get("quantization") or config.get("quantization_config") or {}
    tally = Tally()
    for name, t in sorted(heads.items()):
        if not name.endswith(".weight") or len(t["shape"]) < 2 or other_modality(name):
            continue
        module = name[:-len(".weight")]
        bits, n = numel(t["shape"]) * ST_BITS[t["dtype"]], numel(t["shape"])
        scales = heads.get(module + ".scales")
        if scales:
            own = quant.get(module) if isinstance(quant.get(module), dict) else {}
            group = own.get("group_size", quant.get("group_size"))
            if not group:
                raise ValueError(f"{module}: scales without a group size in the config")
            n = numel(scales["shape"]) * group
            width = bits / n
            if width != int(width) or int(width) != own.get("bits", quant.get("bits")):
                raise ValueError(f"{module}: {width} bits stored, the config says {own.get('bits', quant.get('bits'))}")
            width = int(width)
            for extra in (scales, heads.get(module + ".biases")):
                if extra:
                    bits += numel(extra["shape"]) * ST_BITS[extra["dtype"]]
            form = f"{width}-bit group {group}"
        else:
            width, form = ST_BITS[t["dtype"]], t["dtype"]
        if n >= MIN_WEIGHTS:
            tally.add(mlx_group(module), n, width, bits, form)
    text = config.get("text_config") or {}
    if config.get("tie_word_embeddings", text.get("tie_word_embeddings")) is False and "head" not in tally.groups:
        raise ValueError("the config says the head is not tied, and no shard holds one")
    return tally.result("mlx", architecture=config.get("model_type"))


# ---------------------------------------------------------------- LiteRT-LM (.litertlm)
TFL_TYPES = {0: ("FLOAT32", 32), 1: ("FLOAT16", 16), 3: ("UINT8", 8), 7: ("INT16", 16), 9: ("INT8", 8),
             17: ("INT4", 4), 18: ("BFLOAT16", 16), 19: ("INT2", 2), 20: ("UINT4", 4)}
TFL_NOT_WEIGHTS = (2, 4, 6)  # INT32, INT64, BOOL: indices, masks and row sums
OP_GATHER, OP_EMBEDDING_LOOKUP, OP_COMPOSITE = 36, 7, 206
# any other name, or none, is not guessed at
DECODER_SECTIONS = ("tf_lite_prefill_decode", "tf_lite_embedder", "tf_lite_per_layer_embedder")
SKIP_SECTIONS = ("vision", "audio", "mtp", "draft", "end_of", "aux")


class FlatBuffer:
    def __init__(self, src, start: int, end: int):
        self.src, self.start, self.end = src, start, end

    def num(self, pos: int, fmt: str = "I"):
        if not self.start <= pos < self.end:
            raise ValueError(f"offset {pos} is outside the section")
        return struct.unpack("<" + fmt, self.src.read(pos, struct.calcsize("<" + fmt)))[0]

    def root(self) -> dict:
        return self.fields(self.start + self.num(self.start))

    def fields(self, table: int) -> dict[int, int]:
        vt = table - self.num(table, "i")
        length = self.num(vt, "H")
        offs = struct.unpack("<" + "H" * ((length - 4) // 2), self.src.read(vt + 4, length - 4))
        return {i: table + o for i, o in enumerate(offs) if o}

    def scalar(self, f: dict, slot: int, fmt: str = "I", default=0):
        return self.num(f[slot], fmt) if slot in f else default

    def deref(self, pos: int) -> int:
        return pos + self.num(pos)

    def count(self, f: dict, slot: int) -> int:
        return self.num(self.deref(f[slot])) if slot in f else 0

    def tables(self, f: dict, slot: int) -> list[dict]:
        if slot not in f:
            return []
        p = self.deref(f[slot])
        offs = struct.unpack(f"<{self.num(p)}I", self.src.read(p + 4, 4 * self.num(p)))
        at = [p + 4 + 4 * i + o for i, o in enumerate(offs)]
        self.src.prefetch(at)
        return [self.fields(t) for t in at]

    def ints(self, f: dict, slot: int) -> list[int]:
        if slot not in f:
            return []
        p = self.deref(f[slot])
        return list(struct.unpack(f"<{self.num(p)}i", self.src.read(p + 4, 4 * self.num(p))))

    def string(self, f: dict, slot: int) -> str:
        if slot not in f:
            return ""
        p = self.deref(f[slot])
        return self.src.read(p + 4, self.num(p)).decode("utf-8", "replace")


def litertlm_sections(src) -> list[dict]:
    if src.read(0, 8) != b"LITERTLM":
        raise ValueError("not a .litertlm file")
    header_end = struct.unpack("<Q", src.read(24, 8))[0]
    fb = FlatBuffer(src, 32, header_end)
    out = []
    for s in fb.tables(fb.fields(fb.deref(fb.root()[1])), 0):
        items = {}
        for kv in fb.tables(s, 0):
            if 2 in kv:
                try:
                    items[fb.string(kv, 0)] = fb.string(fb.fields(fb.deref(kv[2])), 0)
                except (ValueError, struct.error):
                    pass  # a value that is not a string
        out.append({"begin": fb.scalar(s, 1, "Q"), "end": fb.scalar(s, 2, "Q"),
                    "kind": fb.scalar(s, 3, "B"), "items": items})
    return out


def tflite_weights(src, begin: int, end: int) -> list[dict]:
    """The stored large weights of one TFLite section, one entry per stored location."""
    fb = FlatBuffer(src, begin, end)
    model = fb.root()
    codes = [fb.scalar(c, 3, "i", fb.scalar(c, 0, "b")) for c in fb.tables(model, 1)]
    buffers = [(fb.count(b, 0), fb.scalar(b, 2, "Q")) for b in fb.tables(model, 4)]
    external = {fb.scalar(b, 0): (fb.scalar(b, 1), fb.scalar(b, 2, "Q"), fb.scalar(b, 3, "Q"))
                for b in fb.tables(model, 9)}
    found: dict[tuple, dict] = {}
    for graph in fb.tables(model, 2):
        tensors = fb.tables(graph, 0)
        readers = collections.defaultdict(set)
        for op in fb.tables(graph, 3):
            for t in fb.ints(op, 1):
                readers[t].add(codes[fb.scalar(op, 0)])
        rows, scale_tensors = [], set()
        for i, t in enumerate(tensors):
            quant = fb.fields(fb.deref(t[4])) if 4 in t else {}
            block = None
            if fb.scalar(quant, 4, "B") == 2 and 5 in quant:  # blockwise: scales tensor, zero points, block size
                d = fb.fields(fb.deref(quant[5]))
                meta = [fb.scalar(d, k, "i") for k in (0, 1) if k in d and fb.scalar(d, k, "i") >= 0]
                if 0 in d:
                    if max(meta) >= len(tensors):
                        raise ValueError(f"{fb.string(t, 3)}: its scales are outside the tensor list")
                    # zero points default to tensor 0 in a writer that leaves the slot at its default: not metadata
                    meta = [k for k in meta if k == meta[0] or k != 0]
                    scale_tensors.update(meta)
                    block = (meta, fb.scalar(d, 2, "i"))
            rows.append((i, t, fb.count(quant, 2), block))
        for i, t, n_scales, block in rows:
            shape, buf, ext = fb.ints(t, 0), fb.scalar(t, 2), fb.scalar(t, 10)
            stored = ext in external if ext else buf < len(buffers) and any(buffers[buf])
            if i in scale_tensors or len(shape) < 2 or numel(shape) < MIN_WEIGHTS or not stored:
                continue
            kind = fb.scalar(t, 1, "b")
            if kind in TFL_NOT_WEIGHTS:
                continue
            if kind not in TFL_TYPES:
                raise ValueError(f"{fb.string(t, 3)}: unknown TFLite type {kind}")
            label, width = TFL_TYPES[kind]
            n = numel(shape)
            if block:
                bits, n_scales = n * width, 0
                for k in block[0]:  # scales, then zero points: counted by stored bytes, not by shape
                    buf_s, ext_s = fb.scalar(tensors[k], 2), fb.scalar(tensors[k], 10)
                    stored_bits = 8 * (external[ext_s][2] if ext_s in external else max(buffers[buf_s]))
                    bits += stored_bits
                    n_scales = n_scales or stored_bits // TFL_TYPES[fb.scalar(tensors[k], 1, "b")][1]
                form = f"{label} block {block[1] or n // max(n_scales, 1)}"
            else:
                bits = n * width + n_scales * 32
                form = label + (" per channel" if n_scales > 1 else " per tensor" if n_scales
                                else "" if label.endswith(("16", "32")) else " (scales stored elsewhere, not counted)")
            key = ("ext",) + external[ext] if ext else ("buf", buf)
            w = found.setdefault(key, {"name": fb.string(t, 3), "shape": shape, "n": n, "width": width,
                                       "bits": bits, "form": form, "readers": set()})
            w["readers"] |= readers[i]
    return list(found.values())


ARTISAN_SECTION = "tf_lite_artisan_text_decoder"
# what stands beside the weights there, each FLOAT32 or, for the row sums, INT32
ARTISAN_ASIDE = re.compile(r"\.(scale|(input|output)_activation_static_scale|[kv]_cache_static_quantized_scale|"
                           r"w_quantized_scale\.f16_rescale_inv)$")


def artisan_shape(name: str, size: dict[str, int]) -> tuple[str, int, int]:
    """(group, outputs, weights) of one weight of a decoder stored without its graph, from the tensors around it:
    a row sum per output, a norm scale per hidden unit. A name with no rule here is refused, not guessed at."""
    def rows(x: str) -> int:
        if x + ".w.sum_i" not in size:
            raise ValueError(f"{x}: no row sums, so its shape is not known: this form is not read")
        return size[x + ".w.sum_i"] // 4

    root = "transformer."
    hidden = size.get(root + "final_norm.scale", 0) // 4
    per_layer = size.get(root + "embedder.per_layer_projection_norm.scale", 0) // 4
    parent, _, role = name.rpartition(".")
    module = parent.rpartition(".")[2]
    if name == root + "embedder.input_embedding":
        return "embedding", rows(name), rows(name) * hidden
    if role == "per_layer_embeddings":
        vocab = rows(root + "embedder.input_embedding")
        return "ple", vocab, vocab * per_layer
    if role == "per_layer_embedding_projection":
        return "body", rows(name), rows(name) * per_layer
    if role in ("per_layer_model_projection", "per_layer_embedding_gate", "router_logits") or \
            module == "attn" and role in ("q", "k", "v"):
        return "body", rows(name), rows(name) * hidden
    if module == "attn" and role == "attn_vec_einsum":
        return "body", rows(name), rows(name) * rows(parent + ".q")
    if module.startswith("mlp") and role in ("ff_gate", "ff1", "linear"):
        router = parent + ".router_logits"
        experts = rows(router) if router + ".w" in size else 1
        inputs = rows(parent + ".ff_gate") if role == "linear" else hidden
        return "body", rows(name), rows(name) * inputs * experts
    raise ValueError(f"{name}: a weight with no known role: this form is not read")


def artisan_weights(tensors: dict[str, tuple[int, int]]) -> list[tuple[str, dict]]:
    """The weights of {name: (TFLite type, stored bytes)}. Every tensor is a flat byte array there, and the type does
    not prove the width (a 2-bit token table is typed INT8): each width comes from the bytes and the shape, has to be
    2, 4 or 8, and has to agree with a 4-bit type. The drafter's own weights ("eevee.") are left out, as the
    drafter sections of the other files are."""
    size = {n: b for n, (_, b) in tensors.items()}
    hidden = size.get("transformer.final_norm.scale", 0)
    out = []
    for full, (kind, stored) in tensors.items():
        if full.startswith("eevee."):
            continue
        if not full.startswith("transformer."):
            raise ValueError(f"{full}: a tensor outside the decoder: this form is not read")
        if not full.endswith(".w"):
            # the shapes are worked out from these, so a type or a name not seen before stops the reading
            if full.endswith(".w.sum_i"):
                known = (2,)  # INT32
            elif full.endswith(".per_layer_embeddings.w_quantized_scale"):
                known = (0, 3)  # FLOAT32, typed as its bytes in the files read
            elif full.endswith(".w_quantized_scale") or ARTISAN_ASIDE.search(full):
                known = (0,)
            else:
                raise ValueError(f"{full}: a tensor with no known role: this form is not read")
            if kind not in known or stored % 4 or ARTISAN_ASIDE.search(full) and stored > hidden:
                raise ValueError(f"{full}: type {kind}, {stored} bytes: this form is not read")
            continue
        if kind not in (3, 9, 17):  # UINT8, INT8 and INT4 hold packed weights
            raise ValueError(f"{full}: a weight of type {kind}: this form is not read")
        name = full[:-2]
        group, outputs, n = artisan_shape(name, size)
        width = stored * 8 / n if n else 0
        if width not in (2, 4, 8):
            raise ValueError(f"{full}: {stored} bytes for {n} weights is no 2, 4 or 8 bits: this form is not read")
        width = int(width)
        if kind == 17 and width != 4:
            raise ValueError(f"{full}: typed INT4, stored at {width} bits")
        scales = size.get(full + "_quantized_scale", 0)
        # FLOAT32, one per row or one per 32 weights; those typed as their bytes, one per row only
        fits = (outputs * 4,) if tensors.get(full + "_quantized_scale", (0, 0))[0] == 3 else (outputs * 4, n // 32 * 4)
        if not scales or scales not in fits:
            raise ValueError(f"{full}: {scales} bytes of scales for {outputs} rows of {n} weights: this form is not read")
        form = f"INT{width} " + ("per channel" if scales == outputs * 4 else "block 32")
        out.append((group, {"name": full, "n": n, "width": width, "bits": n * width + scales * 8, "form": form}))
    if not {"body", "embedding"} <= {g for g, _ in out}:
        raise ValueError("no decoder weight or no token embedding in the section: this form is not read")
    return out


def artisan_tensors(src, begin: int, end: int) -> dict[str, tuple[int, int]]:
    fb = FlatBuffer(src, begin, end)
    model = fb.root()
    graphs = fb.tables(model, 2)
    if len(graphs) != 1 or fb.count(graphs[0], 3):
        raise ValueError(f"section {ARTISAN_SECTION} with a graph: this form is not read")
    buffers = [max(fb.count(b, 0), fb.scalar(b, 2, "Q")) for b in fb.tables(model, 4)]
    return {fb.string(t, 3): (fb.scalar(t, 1, "b"), buffers[fb.scalar(t, 2)]) for t in fb.tables(graphs[0], 0)}


def read_litertlm(src) -> dict:
    tally, lookups, others, sections = Tally(), [], [], []
    for s in litertlm_sections(src):
        if src.read(s["begin"] + 4, 4) != b"TFL3":
            continue
        kind = s["items"].get("model_type", "").lower()
        sections.append(kind or "unnamed")
        if any(w in kind for w in SKIP_SECTIONS):
            continue
        if kind == ARTISAN_SECTION:
            for group, w in artisan_weights(artisan_tensors(src, s["begin"], s["end"])):
                tally.add(group, w["n"], w["width"], w["bits"], w["form"])
            continue
        weights = tflite_weights(src, s["begin"], s["end"])
        if weights and kind not in DECODER_SECTIONS:
            raise ValueError(f"section {kind or 'without a model_type'} holds large weights: its role is not known")
        for w in weights:
            w["section"] = kind
            if not w["readers"]:
                raise ValueError(f"{w['name']}: a stored weight no operator reads")
            if "per_layer" in kind:
                tally.add("ple", w["n"], w["width"], w["bits"], w["form"])
            elif "embedder" in kind or w["readers"] & {OP_GATHER, OP_EMBEDDING_LOOKUP}:
                lookups.append(w)
            else:
                others.append(w)
    if ARTISAN_SECTION in sections:
        if others or lookups:
            raise ValueError(f"two decoders in sections {sections}: this form is not read")
        return tally.result("litertlm", sections=sections)
    if not others:
        raise ValueError(f"no decoder weight with a reader in sections {sections}: this form is not read")
    if not lookups:
        raise ValueError(f"no token embedding in sections {sections}: this form is not read")
    own = [w for w in lookups if "embedder" in w["section"]]  # the embedder's table before any other looked-up one
    vocab = max(max(own or lookups, key=lambda w: w["n"])["shape"])
    for w in lookups:  # a small looked-up table (positions) is no token embedding
        tally.add("embedding" if vocab in w["shape"] else "body", w["n"], w["width"], w["bits"], w["form"])
    for w in others:
        tally.add("head" if vocab in w["shape"] else "body", w["n"], w["width"], w["bits"], w["form"])
    return tally.result("litertlm", sections=sections)


# ---------------------------------------------------------------- ExecuTorch (.pte), v1.5.1
# Slot numbers below are zero-based, including both slots of a FlatBuffer union.
# Storage is always (absolute file offset, byte count), even for inline buffers.
def _require(ok, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def _disjoint(ranges) -> None:
    end = 0
    for start, size in sorted(ranges):
        _require(start >= end and size > 0, f"overlapping or empty PTE storage at {start}")
        end = start + size


class _PteSection:
    """Bound every FlatBuffer read (including vectors and vtables) to its own payload."""
    def __init__(self, src, start, size):
        self.src, self.start, self.end = src, start, start + size
        _require(0 <= start < self.end <= src.size, f"invalid PTE section at {start}")

    def check(self, pos, size):
        _require(self.start <= pos and 0 <= size <= self.end - pos, f"outside PTE section at {pos}")

    def read(self, pos, size):
        self.check(pos, size)
        _require(size <= 4_000_000, "oversized PTE metadata vector")
        return self.src.read(pos, size)

    def prefetch(self, positions):
        for pos in positions:
            self.check(pos, 4)
        self.src.prefetch(positions)


class _PteFB(FlatBuffer):
    def __init__(self, src, start, size):
        super().__init__(_PteSection(src, start, size), start, start + size)

    def table(self, fields, slot):
        _require(slot in fields, f"missing table in slot {slot} at {self.start}")
        return self.fields(self.deref(fields[slot]))

    def fields(self, table):
        vt = table - self.num(table, "i")
        length, size = self.num(vt, "H"), self.num(vt + 2, "H")
        _require(4 <= length <= 128 and not length % 2 and size >= 4, "invalid PTE vtable")
        self.src.check(table, size)
        fields = super().fields(table)
        _require(all(table + 4 <= p < table + size for p in fields.values()), "invalid PTE field offset")
        return fields

    def vector(self, fields, slot, item_size=1):
        pos = self.deref(fields[slot])
        size = self.num(pos) * item_size
        self.src.check(pos + 4, size)
        return pos + 4, size

    def layout(self, fields, slot, rank):
        _require(rank <= 8 and self.count(fields, slot) == rank and
                 (not rank or self.src.read(*self.vector(fields, slot)) == bytes(range(rank))),
                 "unsupported PTE tensor dimension order")


class _Pte:
    """Resolve Program storage before interpreting any weights. See schema/program.fbs."""
    def __init__(self, src):
        self.src = src
        root, magic = struct.unpack("<I4s", src.read(0, 8))
        _require(magic == b"ET12", "unsupported PTE identifier (expected ET12)")
        length, base = src.size, 0
        extended = src.read(8, 4)
        _require(not extended.startswith(b"eh") or extended == b"eh00", "unsupported PTE extended header")
        if extended == b"eh00":
            header, length, base, span = struct.unpack("<IQQQ", src.read(12, 28))
            _require(header == 32 and 40 <= root < length <= base and base + span == src.size,
                     "invalid PTE extended header or truncated segment data")
        f = self.fb = _PteFB(src, 0, length)
        p = self.program = f.root()
        _require(f.scalar(p, 0) == 0 and not f.count(p, 6), "unsupported PTE version or mutable storage")
        segments = [(base + f.scalar(t, 0, "Q"), f.scalar(t, 1, "Q")) for t in f.tables(p, 4)]
        _require(not segments or base and all(a + n <= src.size for a, n in segments),
                 "PTE segment outside file or missing extended header")
        self.segments = segments
        self.constant_segment = set()
        self.inline = [f.vector(t, 0) for t in f.tables(p, 3)]
        self.constants = [f.vector(t, 0) for t in f.tables(p, 2)]
        _disjoint(segments + self.inline + self.constants[1:])
        cs = f.table(p, 5) if 5 in p else {}
        if f.count(cs, 1):
            _require(not self.constants, "ambiguous inline and segmented PTE constants")
            start, size = segments[f.scalar(cs, 0)]
            self.constant_segment.add((start, size))
            pos, n = f.vector(cs, 1, 8)
            offsets = [v for v, in struct.iter_unpack("<Q", f.src.read(pos, n))] + [size]
            _require(offsets[:2] == [0, 0], "invalid PTE constant segment offsets")
            self.constants = [(start + a, b - a) for a, b in zip(offsets, offsets[1:])]
            _disjoint(self.constants[1:])
        _require(self.constants and self.constants[0][1] == 0, "missing PTE constant buffer sentinel")
        self.named = {}
        for t in f.tables(p, 7):
            key = f.string(t, 0)
            _require(key and key not in self.named and "\ufffd" not in key, "invalid or duplicate PTE named key")
            self.named[key] = segments[f.scalar(t, 1)]
        _require(not self.constant_segment.intersection(self.named.values()), "aliased PTE constant segment")
        self.used = set()
        self.audit = []

    def named_range(self, key):
        _require(key in self.named, f"pte-external-data-unresolved: {key}")
        self.used.add(key)
        return self.named[key]

    def add(self, role, shape, width, form, codes, metadata, consumer, evidence):
        _require(len(shape) == 2 and min(shape) > 0
                 and codes[1] * 8 == numel(shape) * width, f"{consumer}: inconsistent shape or packed size")
        self.audit.append(dict(role=role, shape=shape, width=width, form=form, storage=codes,
                               code_bits=codes[1] * 8, metadata=metadata, metadata_bits=sum(n * 8 for _, n in metadata),
                               consumer=consumer, evidence=evidence))

    def result(self, backend, layers, vocab):
        _require(self.used == self.named.keys(), "unresolved or unused PTE named constants")
        _disjoint([r for row in self.audit for r in [row["storage"], *row["metadata"]]] +
                  list(getattr(self, "depthwise_ranges", ())))
        # Qwen3 dense decoder in execution order: Q, K, V, O, gate, up, down.
        # Check the checkpoint inventory independently of all encoded types and byte lengths.
        _require(isinstance(layers, int) and layers > 0 and isinstance(vocab, int) and vocab > 0
                 and len(self.audit) >= 9 and self.audit[0]["role"] == "embedding",
                 "missing PTE decoder dimensions or embedding")
        hidden = self.audit[0]["shape"][1]
        table = [vocab, hidden]
        _require(self.audit[0]["shape"] == self.audit[-1]["shape"] == table and
                 self.audit[-1]["role"] == "head" and all(r["role"] == "body" for r in self.audit[1:-1]),
                 "incomplete or ambiguous PTE decoder inventory, including embedding and separate logits head")
        body = [r["shape"] for r in self.audit[1:-1]]
        hybrid = getattr(self, "hybrid_layers", 0)
        if hybrid:
            # Gated-delta layers have four input projections and one output projection;
            # full-attention layers have three input projections and one output projection.
            _require(0 < hybrid < layers and self.full_attention_layers == layers - hybrid and
                     len(self.depthwise_filters) == hybrid and len(body) == 8 * hybrid + 7 * (layers - hybrid),
                     "incomplete PTE hybrid decoder inventory")
            first = body[:8]
            ff = first[5][0]
            tail = [[ff, hidden], [ff, hidden], [hidden, ff]]
            linear = (sorted(tuple(s) for s in first[:4]), first[4])
            a, b, gate, fused = sorted(s[0] for s in first[:4])
            _require(first[5:] == tail and all(s[1] == hidden for s in first[:4]) and
                     first[4] == [hidden, gate] and a == b and gate % a == 0 and fused > gate and
                     (fused - gate) % (2 * a) == 0 and all(n == fused for n in self.depthwise_filters),
                     "ambiguous PTE gated-delta layer")
            if hasattr(self, "delta_shapes"):
                _require(all((fused, gate, a) == (2 * key + value, value, heads)
                             for key, value, heads in self.delta_shapes), "gated-delta projection features disagree")
            # Walk complete layer boundaries. Validate the repeated attention shapes
            # independently of the order in which the backend schedules Q, K and V.
            offset, seen, attention = 0, 0, None
            for _ in range(layers):
                if body[offset + 5:offset + 8] == tail and (
                        sorted(tuple(s) for s in body[offset:offset + 4]), body[offset + 4]) == linear:
                    offset += 8
                    seen += 1
                    continue
                block = body[offset:offset + 7]
                _require(len(block) == 7 and block[4:] == tail and block[3][0] == hidden and
                         all(s[1] == hidden for s in block[:3]), "ambiguous PTE full-attention layer")
                k, v, q = sorted(s[0] for s in block[:3])
                _require(k == v and q == 2 * block[3][1], "ambiguous gated full-attention projections")
                if hasattr(self, "attention_shapes"):
                    _require(all((q, k) == (2 * query, kv) for query, kv, _ in self.attention_shapes),
                             "full-attention projection features disagree")
                signature = (sorted(tuple(s) for s in block[:3]), block[3])
                _require(attention in (None, signature), "inconsistent PTE full-attention layers")
                attention = signature
                offset += 7
            _require(offset == len(body) and seen == hybrid, "incomplete PTE hybrid decoder inventory")
        else:
            _require(not getattr(self, "depthwise_filters", []), "unexpected PTE depthwise filters")
            first = body[:7]
            _require(len(first) == 7, "incomplete PTE decoder inventory")
            query, kv, ff = first[3][1], min(s[0] for s in first[:3]), first[4][0]
            _require(sorted(first[:3]) == sorted([[query, hidden], [kv, hidden], [kv, hidden]])
                     and kv <= query and first[3:] == [[hidden, query], [ff, hidden], [ff, hidden], [hidden, ff]]
                     and body == first * layers, "incomplete or ambiguous PTE decoder inventory")
            if backend == "XnnpackBackend" and hasattr(self, "full_attention_layers"):
                _require(self.full_attention_layers == layers, "PTE attention count differs from layer metadata")
                if hasattr(self, "attention_shapes"):
                    _require(all((query, kv) == (q, k) for q, k, _ in self.attention_shapes),
                             "PTE attention projection features disagree")
        tally = Tally()
        for r in self.audit:
            if numel(r["shape"]) < MIN_WEIGHTS:
                continue
            tally.add(r["role"], numel(r["shape"]), r["width"], r["code_bits"] + r["metadata_bits"], r["form"])
        return tally.result("pte", backend=backend, audit=self.audit)


def _pte_xnn(pte, payload, args, shapes, logits):
    """XH00 wrapper and XN01 graph, backends/xnnpack/serialization/schema.fbs."""
    start, size = payload
    _require(size >= 30, "short XNNPACK header")
    magic, header, off, length, data, span = struct.unpack("<4x4sHIIIQ", pte.src.read(start, 30))
    _require(magic == b"XH00" and header == 30 and off >= header and off + length <= data
             and data + span == size, "invalid XNNPACK wrapper offsets")
    f = _PteFB(pte.src, start + off, length)
    _require(f.src.read(f.start + 4, 4) == b"XN01", "unknown XNNPACK graph identifier")
    g = f.root()
    _require(f.string(g, 0) == "0" and not (g.keys() & {6, 7}), "unsupported XNNPACK graph version or buffers")
    buffers = []
    for t in f.tables(g, 8):
        offset, n, name = f.scalar(t, 0, "Q"), f.scalar(t, 1, "Q"), f.string(t, 2)
        if name:
            loc = pte.named_range(name)
            _require(offset == 2**64 - 1 and n == loc[1], "XNNPACK named buffer offset or size mismatch")
        else:
            _require(offset + n <= span, "XNNPACK constant outside data region")
            loc = start + data + offset, n
        buffers.append(loc)
    _require(buffers and buffers[0][1] == 0, "invalid XNNPACK constant sentinel")
    _disjoint(buffers[1:])
    used = set()

    def buffer(idx, size):
        _require(0 < idx < len(buffers) and idx not in used and buffers[idx][1] == size,
                 "XNNPACK constant buffer size, index or shared storage")
        used.add(idx)
        return buffers[idx]

    inputs, outputs = f.ints(g, 4), f.ints(g, 5)
    external = inputs + outputs
    _require(len(set(external)) == len(external) == f.scalar(g, 3) == len(args) and min(external) >= 0,
             "ambiguous XNNPACK external IDs")
    values, constants = [], set()
    for i, value in enumerate(f.tables(g, 2)):
        kind, union = f.scalar(value, 0, "B"), f.table(value, 1)
        _require(kind in (1, 2), "unknown XNNPACK value union")
        tensor = f.table(union, 0) if kind == 2 else union
        quant = f.scalar(union, 1, "B") if kind == 2 else 0
        dtype, dims, idx = f.scalar(tensor, 0, "h"), f.ints(tensor, 2), f.scalar(tensor, 3)
        _require(f.scalar(tensor, 6) == i and len(dims) == f.scalar(tensor, 1) and dims and min(dims) > 0,
                 "invalid XNNPACK tensor ID or dimensions")
        if i in external:
            pos = external.index(i)
            _require(not idx and f.scalar(tensor, 4) == pos and f.scalar(tensor, 5) == (1 if i in inputs else 2)
                     and dims == (shapes[args[pos]] or [1]), "XNNPACK delegate argument mismatch")
        else:
            _require(not f.scalar(tensor, 5), "unmapped XNNPACK external tensor")
        if idx:
            constants.add(i)
        else:
            _require((kind, dtype, quant) in ((1, 1, 0), (1, 2, 0), (2, 9, 3)),
                     "unsupported XNNPACK activation or missing constant")
        values.append((dims, idx, dtype, quant, union, kind))
    _require(max(external) < len(values), "missing XNNPACK external value")
    # Tensor ID slots for nodes other than FullyConnected, including Concatenate2 (32).
    operands = {1: (0, 1, 2), 4: (0, 1), 5: (2, 3), 15: (0, 1, 2), 16: (0, 1, 2),
                18: (0, 1), 20: (2, 3), 27: (0, 1), 28: (0, 1), 32: (1, 2, 5),
                35: (3, 4), 40: (0, 1), 44: (0, 1)}
    projected = set()
    dependencies = {i: {args[external.index(i)]} for i in inputs}
    raw_rotary = getattr(pte, "raw_rotary", {})
    rotary = {i: {raw_rotary[args[external.index(i)]]} for i in inputs
              if args[external.index(i)] in raw_rotary}
    rotary_inputs = set(rotary)
    rotary_used = set()
    # Canonical source identities for the rotate-half expression. Some exports
    # slice the half-head tensors in the outer Program; others do so here.
    def source_id(i):
        return args[external.index(i)] if i in inputs else -i - 1

    outer_slices = getattr(pte, "rotary_slices", {})
    slices = {i: outer_slices[source_id(i)] for i in inputs if source_id(i) in outer_slices}
    negated, rotated, products = {}, {}, {}
    filters = {}
    filter_inputs = {}
    for node in f.tables(g, 1):
        op = f.scalar(node, 0, "B")
        params = f.table(node, 1)
        if op == 13:  # depthwise convolution in the hybrid decoder's short causal filter
            x, weight, bias, out, flags = (f.scalar(params, k) for k in range(15, 20))
            shape, idx, dtype, quant, _, kind = values[weight]
            _require(weight in constants and not values[x][1] and not values[out][1] and
                     bias == 0xffffffff and not flags and kind == 1 and dtype == 1 and not quant
                     and len(shape) == 4 and numel(shape) < MIN_WEIGHTS and
                     f.scalar(params, 10) == f.scalar(params, 11) == 1 and
                     shape == [1, f.scalar(params, 4), f.scalar(params, 5), f.scalar(params, 12)],
                     "unsupported XNNPACK depthwise filter")
            _require(len(values[x][0]) == len(values[out][0]) == 4 and
                     values[x][0][-1] == values[out][0][-1] == shape[-1],
                     "XNNPACK depthwise channel mismatch")
            loc = buffer(idx, numel(shape) * 4)
            pte.depthwise_filters.append(shape[-1])
            _require(x not in rotary, "rotary table used as convolution input")
            dependencies[out] = set(dependencies[x])
            filters[out] = {loc}
            filter_inputs[loc] = (shape[-1], set(dependencies[x]))
            constants.remove(weight)
            continue
        if op != 2:  # elementwise, concatenate and dynamic activation conversion
            _require(op in operands, f"unknown XNNPACK node {op}")
            if op == 32:
                _require(all(f.scalar(params, k, default=0xffffffff) == 0xffffffff for k in (3, 4, 7)),
                         "unverified XNNPACK concatenate operands")
            ids = [f.scalar(params, k) for k in operands[op]]
            sources, dest = ids[:-1], ids[-1]
            _require(all(not values[i][1] for i in ids),
                     "XNNPACK filter used outside fully connected")
            _require(all(i in dependencies for i in sources) and dest not in dependencies,
                     "unresolved XNNPACK node dataflow")
            dependencies[dest] = set().union(*(dependencies[i] for i in sources))
            if rotary_inputs:
                if op == 35:  # static slice
                    src = sources[0]
                    starts, sizes = f.ints(params, 1), f.ints(params, 2)
                    dims = values[src][0]
                    if (len(starts) == len(sizes) == len(dims) and starts[:-1] == [0] * (len(dims) - 1)
                            and sizes[:-1] == dims[:-1] and sizes == values[dest][0]
                            and 0 <= starts[-1] < starts[-1] + sizes[-1] <= dims[-1]):
                        slices[dest] = (source_id(src), starts[-1], starts[-1] + sizes[-1])
                elif op == 27:  # negate
                    negated[dest] = sources[0]
                elif op == 32 and sources[0] in negated:  # concatenate(-second_half, first_half)
                    second = slices.get(negated[sources[0]])
                    first = slices.get(sources[1])
                    if first and second and f.scalar(params, 0) == len(values[dest][0]) - 1:
                        base, start, half = first
                        if start == 0 and second == (base, half, 2 * half):
                            rotated[dest] = base
            filters[dest] = set().union(*(filters.get(i, set()) for i in sources))
            roots = set().union(*(rotary.get(i, set()) for i in sources))
            if roots:
                rotary_used.update(i for i in sources if i in rotary)
                direct = rotary_inputs.intersection(sources)
                if direct:
                    _require(op == 15 and len(direct) == 1 and len(roots) == 1,
                             "rotary table must feed a multiply")
                    table = next(iter(direct))
                    activation = next(i for i in sources if i != table)
                    _require(values[table][0][-1] == values[activation][0][-1] and
                             values[dest][0] == values[activation][0],
                             "rotary multiply feature dimensions disagree")
                    products[dest] = (source_id(activation), rotated.get(activation))
                else:
                    branches = [rotary.get(i, set()) for i in sources]
                    if op == 1:
                        _require(len(roots) == 2 and all(i in products for i in sources),
                                 "unverified rotary application")
                        a, b = (products[i] for i in sources)
                        _require((a[1] is None and b[1] == a[0]) or
                                 (b[1] is None and a[1] == b[0]),
                                 "rotary multiply pair lacks rotate-half")
                    else:
                        _require(op == 32 and len(roots) == 2 and
                                 sum(bool(b) for b in branches) == 1,
                                 "unverified rotary application")
                rotary[dest] = roots
            continue
        x, weight, bias, out, flags = (f.scalar(params, k) for k in range(5))
        _require(weight in constants and not values[x][1] and out in outputs and out not in projected
                 and bias == 0xffffffff and not flags,
                 "ambiguous XNNPACK fully connected operands")
        _require(x in dependencies and out not in dependencies and x not in rotary,
                 "unresolved XNNPACK projection input")
        dependencies[out] = set(dependencies[x])
        filters[out] = set(filters.get(x, ()))
        projected.add(out)
        constants.remove(weight)
        shape, idx, dtype, quant, union, kind = values[weight]
        _require(len(shape) == 2 and values[x][0][-1] == shape[1]
                 and values[out][0] == values[x][0][:-1] + shape[:1], "XNNPACK linear shape mismatch")
        rows, cols = shape
        meta = []
        if (dtype, quant) in ((10, 4), (8, 1), (6, 1)):
            q = f.table(union, 2)
            width = 8 if dtype == 6 else 4
            grouped = quant == 4
            group = f.scalar(q, 2, "i") if grouped else cols
            _require(not f.scalar(q, 1) and group > 0 and cols % group == 0 and cols * width % 8 == 0
                     and not (grouped and 3 in q), "invalid XNNPACK group size, packing or axis")
            count = rows * (cols // group)
            scale_idx = f.scalar(q, 4 if grouped else 2)
            declared = f.scalar(q, 5 if grouped else 3)
            if scale_idx:
                _require(declared == count and not f.count(q, 0), "XNNPACK scale count mismatch")
                meta.append(buffer(scale_idx, count * (2 if grouped else 4)))
            else:
                _require(f.count(q, 0) == count and declared in (0, count), "XNNPACK inline scale count mismatch")
                meta.append(f.vector(q, 0, 4))
            form = f"qbint4 group {group}" if grouped else f"qcint{width} per channel"
        elif dtype in (1, 2) and kind == 1:
            width, form = (32, "FP32") if dtype == 1 else (16, "FP16")
        else:
            raise ValueError(f"xnnpack-unknown-packing: datatype {dtype}, quantization {quant}")
        role = "head" if args[external.index(out)] == logits else "body"
        pte.add(role, shape, width, form, buffer(idx, rows * cols * width // 8), meta,
                "XNNFullyConnected", node[1])
    _require(not constants and used == set(range(1, len(buffers))), "unconsumed XNNPACK constants")
    _require(set(rotary) <= rotary_used | set(outputs) and all(i in dependencies for i in outputs),
             "unused rotary input or unresolved XNNPACK output")
    pte.delegate_dependencies = {args[external.index(i)]: dependencies[i] for i in outputs}
    pte.delegate_projections = {args[external.index(i)] for i in projected}
    pte.delegate_filters = {args[external.index(i)]: filters.get(i, set()) for i in outputs}
    pte.filter_inputs = filter_inputs
    pte.delegate_rotary = {args[external.index(i)]: rotary[i] for i in outputs if i in rotary}
    _require(all(len(roots) == 2 for roots in pte.delegate_rotary.values()) and
             (not rotary_inputs or len(pte.delegate_rotary) == 2), "incomplete rotary application")
    return args[len(inputs):]


def _pte_mlx(pte, payload, args, shapes, logits):
    """MLXGraph v1. Tid is an inline uint32 struct, not a table offset."""
    start, size = payload
    _require(size >= 24, "short MLX header")
    magic, data, span = struct.unpack("<4x4sQQ", pte.src.read(start, 24))
    _require(magic == b"MLX0" and data == size and not span, "mlx-delegate-format-unverified: header")
    f = _PteFB(pte.src, start + 24, data - 24)
    g = f.root()
    nc, ni, no, nm, nt = (f.scalar(g, i) for i in range(1, 6))
    meta = f.tables(g, 14)
    _require(f.string(g, 0) == "1" and len(meta) == nc + ni + no + nm and no == 1
             and ni + no == len(args) and args[-1] == logits, "unsupported MLX graph version or I/O")

    def slot(t):
        _require(not f.scalar(t, 1, "B"), "MLX non-tensor slot")
        return f.scalar(t, 0)

    names = {}
    for t in f.tables(g, 13):
        i = slot(f.table(t, 1))
        name = f.string(t, 0)
        _require(i < len(meta) and i not in names and name, "invalid MLX named slot")
        names[i] = name
    _require(len(set(names.values())) == len(meta), "ambiguous or missing MLX slot name")
    io = [slot(t) for k in (10, 11, 12) for t in f.tables(g, k)]
    _require(io == list(range(nc, len(meta))) and [f.count(g, k) for k in (10, 11, 12)] == [ni, no, nm],
             "ambiguous MLX slot map")
    constants = {}
    for i, t in enumerate(meta):
        shape = [f.scalar(d, 0, "i", -1) for d in f.tables(t, 0)]
        dtype = f.scalar(t, 1, "b")
        f.layout(t, 2, len(shape))
        if i < nc:
            loc = pte.named_range(names[i])
            _require(dtype in (6, 28) and all(d > 0 for d in shape) and loc[1] == numel(shape) * 4,
                     f"MLX tensor {i}: inconsistent dtype, shape or segment size")
            constants[i] = dtype, shape, loc
        elif i < nc + ni + no:
            outer = shapes[args[i - nc]]
            _require(len(shape) == len(outer) and all(a in (-1, b) for a, b in zip(shape, outer)),
                     "MLX argument shape mismatch")
    chains = f.tables(g, 7)
    main, init = f.scalar(g, 8), f.scalar(g, 9, "i", -1)
    _require(len(chains) == 2 and {main, init} == {0, 1}, "unverified MLX instruction chains")

    def operations(index):
        for ins in f.tables(chains[index], 0):
            yield f.scalar(ins, 0, "B"), f.table(ins, 1), ins[1]

    # emit_quantized_biases writes a scalar placeholder, then an init-chain
    # Multiply(scales, -offset) builds the real biases in memory.
    biases, factor_slots = {}, set()
    for op, t, _ in operations(init):
        _require(op == 19 and {0, 1, 2} <= t.keys(), "unknown MLX bias initialization")
        scales, factor, dest = (f.num(t[k]) for k in range(3))
        _require(dest not in biases and constants[dest][:2] == constants[factor][:2] == (6, []),
                 "ambiguous MLX bias slots")
        biases[dest] = scales, constants[factor][2]
        factor_slots.add(factor)
    _require(not factor_slots.intersection(biases), "MLX bias destination overlaps offset factor")
    # Tensor slots on the other supported ops. A packed matrix or scales
    # used by a second kind of consumer would make its role ambiguous.
    tensors = {2: (0, 1), 4: (0,), 8: (0, 1), 9: (0, 1, 2), 11: (0, 1, 4), 12: (0, 1, 2, 3, 5),
               13: (0, 1, 2), 14: (), 18: (0,), 19: (0, 1, 2), 27: (0, 1), 40: (0, 1),
               41: (0, 1), 45: (0, 1), 51: (0, 1, 2)}
    matrices = {i for i, (dtype, shape, _) in constants.items()
                if len(shape) >= 2 or numel(shape) * (16 if dtype == 28 else 1) >= MIN_WEIGHTS}
    factors, consumed = {}, set()
    temporary_features = {}
    for op, t, evidence in operations(main):
        if op != 121:  # QuantizedMatmulNode
            _require(op in tensors, f"mlx-delegate-format-unverified: op {op}")
            slots = {f.num(t[k]) for k in tensors[op] if k in t}
            _require(not matrices.intersection(slots), "MLX matrix has another consumer")
            # Temporary slots are reused. Without shape inference for these ops,
            # discard dimensions that they may have changed.
            for i in slots:
                temporary_features.pop(i, None)
            continue
        x, w, scales, out, bias = (f.num(t[k]) for k in range(5))
        group, bits = f.scalar(t, 5, "i"), f.scalar(t, 6, "i")
        _require(f.string(t, 7) == "affine" and f.scalar(t, 8, "B", 1) == 1
                 and group in (32, 64, 128) and bits in (2, 3, 4, 5, 6, 8), "unsupported MLX quantized matmul")
        _require((x in io[:ni] or len(meta) <= x < len(meta) + nt)
                 and (out == io[ni] or len(meta) <= out < len(meta) + nt),
                 "invalid MLX matmul input or output slot")
        wt, packed, codes = constants[w]
        st, scale_shape, scale_loc = constants[scales]
        _require(wt == 28 and st == 6 and len(packed) == len(scale_shape) == 2
                 and packed[0] == scale_shape[0] and packed[1] * 32 == scale_shape[1] * group * bits,
                 "MLX packed shape, bits and scale groups disagree")
        shape = [packed[0], scale_shape[1] * group]
        if x in io[:ni]:
            _require(shapes[args[io.index(x)]][-1] == shape[1], "MLX input feature dimension mismatch")
        _require(x not in temporary_features or temporary_features[x] == shape[1],
                 "MLX temporary input feature dimension mismatch")
        _require(out != io[ni] or shapes[logits][-1] == shape[0], "MLX logits dimension mismatch")
        if out != io[ni]:
            temporary_features[out] = shape[0]
        _require(bias in biases and biases[bias][0] == scales, "MLX bias does not match scales")
        _, factor = biases.pop(bias)
        metadata = [scale_loc]
        if factor not in factors:  # charge the shared scalar only on its first use
            metadata.append(factor)
            factors[factor] = struct.unpack("<f", pte.src.read(*factor))[0]
        _require(factors[factor] == -(1 << (bits - 1)), "MLX bias offset mismatch")
        consumed.update((w, scales))
        pte.add("head" if out == io[ni] else "body", shape, bits, f"affine uint32 {bits}-bit group {group}",
                codes, metadata, "QuantizedMatmulNode", evidence)
    _require(not biases and consumed == matrices, "unconsumed MLX matrix or bias initialization")
    return args[-1:]


def _pte_constant_extent(pte, idx, shape, dtype):
    loc = pte.constants[idx]
    expected = numel(shape) * (4 if dtype == 6 else 1)
    # Segmented scalar buffers can be rounded up to 16 bytes by the writer.
    padded_scalar = (not shape and dtype == 6 and loc[1] == 16 and
                     pte.src.read(loc[0] + 4, 12) == bytes(12))
    _require(loc[1] == expected or padded_scalar, f"PTE constant {idx} size mismatch")
    return loc


def _pte_embedding_shape(packed, scale_shape, width):
    _require(len(packed) == 2 and min(packed) > 0 and width in (4, 8), "invalid PTE embedding code shape")
    shape = [packed[0], packed[1] * (8 // width)]
    if width == 8:
        _require(scale_shape == shape[:1], "invalid PTE embedding_byte operands: scale shape")
        return shape, "INT8 per row"
    _require(len(scale_shape) == 2 and scale_shape[0] == shape[0] and scale_shape[1] > 0 and
             shape[1] % scale_shape[1] == 0, "invalid PTE embedding group size or scale shape")
    return shape, f"INT4 group {shape[1] // scale_shape[1]}"


def _pte_forward(pte, plan, context):
    f = pte.fb
    inputs, outputs = f.ints(plan, 3), f.ints(plan, 4)
    _require(len(outputs) == 1 and inputs and min(inputs + outputs) >= 0, "unsupported PTE decoder I/O")
    logits = outputs[0]
    values = f.tables(plan, 2)
    tags = [f.scalar(v, 0, "B") for v in values]
    vals = [f.table(v, 1) for v in values]
    shapes, types, stored = {}, {}, {}
    for i, (tag, t) in enumerate(zip(tags, vals)):
        if tag != 5:  # KernelTypes.Tensor
            continue
        shape, dtype, idx = f.ints(t, 2), f.scalar(t, 0, "b"), f.scalar(t, 5)
        shapes[i], types[i] = shape, dtype
        if 9 in t:
            extra = f.table(t, 9)
            _require(not f.scalar(extra, 2, "B"), f"pte-external-data-unresolved: {f.string(extra, 1)}")
        if not idx:
            continue
        _require(6 not in t and not any(f.scalar(t, k, "b") for k in (7, 8)) and not f.scalar(t, 1)
                 and all(d > 0 for d in shape) and dtype in (0, 1, 6), "unsupported PTE constant or allocation")
        f.layout(t, 3, len(shape))
        stored[i] = _pte_constant_extent(pte, idx, shape, dtype)
    _require(set(stored.values()) == set(pte.constants[1:]), "unreferenced PTE constant buffers")
    _require(not stored.keys() & set(inputs + outputs), "PTE constant aliases decoder I/O")
    ops = [(f.string(t, 0), f.string(t, 1)) for t in f.tables(plan, 6)]
    delegates = f.tables(plan, 7)
    backends = {f.string(d, 0) for d in delegates}
    _require(len(backends) == 1, "missing or mixed PTE delegates")
    backend = backends.pop()
    reader = {"XnnpackBackend": _pte_xnn, "MLXBackend": _pte_mlx}.get(backend)
    _require(reader, f"unsupported PTE delegate {backend}")
    called, payloads, lookups, rotary = set(), set(), set(), set()
    lookup_output, delegated, delegate_outputs = None, set(), set()
    pte.hybrid_layers = pte.full_attention_layers = 0
    pte.depthwise_filters = []
    pte.attention_shapes, pte.delta_shapes = [], []
    constant_uses = collections.Counter()
    embedding_operands = set()
    # Resolve role and usage by physical range, including aliases of EValues.
    identities = {}
    for i, loc in stored.items():
        descriptor = (types[i], tuple(shapes[i]))
        _require(identities.setdefault(loc, descriptor) == descriptor,
                 "PTE constant buffer aliases inconsistent tensor types")
    large_ranges = {loc for loc, (dtype, shape) in identities.items()
                    if len(shape) >= 2 or numel(shape) >= MIN_WEIGHTS or dtype in (0, 1)}
    large = {i for i, loc in stored.items() if loc in large_ranges}
    pte.raw_rotary = {}
    pte.rotary_slices = {}
    applied_rotary = {}
    rotary_consumed = set()
    ancestry = collections.defaultdict(set)
    projections = set()
    filter_outputs, filter_sources, checked_filters = {}, {}, set()
    filter_channels, filter_splits = {}, {}
    filter_ranges = set()
    pte.depthwise_ranges = filter_ranges
    cache_rotary = {}
    used_rotary_caches = set()

    def connect(result, sources):
        _require(result not in stored, "PTE operation writes constant storage")
        ancestry[result] = set(sources).union(*(ancestry[i] for i in sources))

    supported = {
        ("aten::sym_size", "int"), ("quantized_decomposed::embedding_byte", "dtype_out"),
        ("quantized_decomposed::embedding_4bit", "dtype_out"), ("aten::select_copy", "int_out"),
        ("aten::_local_scalar_dense", ""), ("executorch_prim::add", "Scalar"),
        ("aten::slice_copy", "Tensor_out"), ("aten::mean", "out"),
        ("aten::unsqueeze_copy", "out"), ("executorch_prim::et_view", "default"),
        ("llama::update_cache", "out"), ("aten::alias_copy", "out"), ("aten::cat", "out"),
        ("llama::custom_sdpa", "out"), ("aten::index", "Tensor_out"), ("aten::eq", "Scalar_out"),
        ("aten::_to_copy", "out"), ("aten::slice_scatter", "out"), ("aten::split_with_sizes_copy", "out"),
        ("aten::gt", "Scalar_out"), ("aten::log1p", "out"), ("aten::sum", "IntList_out"),
        ("aten::where", "self_out"), ("llama::gated_delta_rule", "out"),
        ("aten::copy", "out"), ("aten::copy_", ""),
    }
    chains = f.tables(plan, 5)
    _require(len(chains) == 1, "unsupported PTE decoder control flow")
    for ins in f.tables(chains[0], 2):
        kind, call = f.scalar(ins, 0, "B"), f.table(ins, 1)
        idx, args = f.scalar(call, 0, "i"), f.ints(call, 1)
        _require(idx >= 0 and args and min(args) >= 0 and max(args) < len(vals), "invalid PTE call indices")
        matrices = set(args) & large
        constant_uses.update(stored[i] for i in args if i in stored)
        members_all = []
        for i in args:
            if tags[i] in (10, 11):  # TensorList, OptionalTensorList
                members = f.ints(vals[i], 0)
                _require(all((tags[i] == 11 and j == -1) or
                             (0 <= j < len(vals) and (tags[j] == 5 or tags[i] == 11 and tags[j] == 1))
                             for j in members), "invalid PTE tensor list member")
                members_all.extend(j for j in members if j >= 0)
                constant_uses.update(stored[j] for j in members if j in stored)
                _require(not large.intersection(members),
                         "unclassified PTE constant matrix in tensor list")
        _require(all(constant_uses[stored[i]] == 1 for i in embedding_operands | rotary),
                 "ambiguous PTE embedding or rotary constant consumers")
        if kind == 2:  # DelegateCall
            _require(not matrices and idx not in called, "ambiguous PTE delegate constant or repeated call")
            ref = f.table(delegates[idx], 1)
            location, index = f.scalar(ref, 0, "B"), f.scalar(ref, 1)
            _require(location in (0, 1), "pte-external-data-unresolved: delegate")
            payload = (pte.inline if not location else pte.segments)[index]
            called.add(idx)
            payloads.add(payload)
            delegated.update(args)
            _require(not (applied_rotary.keys() & set(args)), "rotary result used outside attention")
            bindings = reader(pte, payload, args, shapes, logits)
            delegate_inputs = args[:-len(bindings)]
            _require(not set(bindings).intersection(stored), "PTE delegate writes constant storage")
            if backend == "XnnpackBackend":
                for out in bindings:
                    connect(out, pte.delegate_dependencies[out])
                    if pte.delegate_filters[out]:
                        filter_outputs[out] = pte.delegate_filters[out]
                for loc, (channels, sources) in pte.filter_inputs.items():
                    _require(loc not in filter_ranges, "shared depthwise filter")
                    filter_ranges.add(loc)
                    filter_channels[loc] = channels
                    filter_sources[loc] = set(sources).union(*(ancestry[i] for i in sources))
                projections.update(pte.delegate_projections)
                applied_rotary.update({i: idx for i in pte.delegate_rotary})
                rotary_consumed.update(i for i in delegate_inputs if i in pte.raw_rotary)
            else:
                for out in bindings:
                    connect(out, delegate_inputs)
                projections.update(bindings)
            _require(len(set(bindings)) == len(bindings) and not delegate_outputs.intersection(bindings),
                     "aliased PTE delegate output bindings")
            delegate_outputs.update(bindings)
            continue
        _require(kind == 1, f"unsupported PTE instruction {kind}")
        op, overload = ops[idx]
        raw = set(args + members_all) & pte.raw_rotary.keys()
        applied = set(args + members_all) & applied_rotary.keys()
        if raw:
            _require(op == "aten::unsqueeze_copy" and raw == {args[0]} and
                     len(args) == 4 and tags[args[1]] == 2 and args[-1] == args[-2],
                     "unclassified rotary table path")
            dim = f.scalar(vals[args[1]], 0, "q")
            shape = shapes[args[0]]
            dim = dim if dim >= 0 else dim + len(shape) + 1
            _require(0 <= dim <= len(shape) and shapes[args[-1]] == shape[:dim] + [1] + shape[dim:],
                     "invalid rotary table unsqueeze")
            pte.raw_rotary[args[-1]] = pte.raw_rotary[args[0]]
            rotary_consumed.add(args[0])
        if applied:
            _require(op in ("aten::cat", "llama::update_cache", "llama::custom_sdpa"),
                     "rotary result used outside attention")
            if op == "aten::cat":
                _require(len(applied) == 1 and members_all == list(applied),
                         "unexpected rotary result concatenation")
                applied_rotary[args[-1]] = applied_rotary[next(iter(applied))]
            elif op == "llama::update_cache":
                _require(applied == {args[0]}, "invalid rotary cache update")
                _require(args[1] not in cache_rotary, "repeated rotary cache update")
                cache_rotary[args[1]] = applied_rotary[args[0]]
            else:
                _require(applied == {args[0]}, "invalid rotary attention query")
            rotary_consumed.update(applied)
        # Only the decoded kernel layouts can establish projection connectivity.
        _require((op, overload) in supported, f"unclassified PTE kernel {op}.{overload}")
        # Decode the output bindings of the supported kernel calls.
        if op == "llama::gated_delta_rule":
            dests, sources = args[-3:-1], args[:-3]
        elif op == "aten::split_with_sizes_copy":
            dests, sources = f.ints(vals[args[-1]], 0), args[:-2]
        elif op == "executorch_prim::et_view" or op == "aten::copy_":
            dests, sources = args[-1:], args[:-1]
        elif len(args) >= 2 and args[-1] == args[-2]:
            dests, sources = args[-1:], args[:-2] + members_all
        else:
            dests, sources = args[-1:], args[:-1] + members_all
        if op == "llama::update_cache":
            connect(args[1], [args[0]])
        elif op == "aten::copy_":
            connect(args[0], [args[1]])
        for dest in dests:
            connect(dest, sources)
        if (op, overload) == ("aten::slice_copy", "Tensor_out") and not matrices and len(args) == 7:
            src, axis, start, end, step, dest, result = args
            if (dest == result and all(tags[i] == 2 for i in (axis, start, end, step))
                    and shapes[src] and len(shapes[src]) == len(shapes[dest])):
                dim, lo, hi, stride = (f.scalar(vals[i], 0, "q") for i in (axis, start, end, step))
                hi = min(hi, shapes[src][-1])
                if (dim in (-1, len(shapes[src]) - 1) and stride == 1 and 0 <= lo < hi
                        and shapes[dest] == shapes[src][:-1] + [hi - lo]):
                    pte.rotary_slices[dest] = (src, lo, hi)
        if (op, overload) == ("aten::split_with_sizes_copy", "out"):
            incoming = ancestry[args[0]] | {args[0]}
            pending = set().union(*(filter_outputs.get(i, set()) for i in incoming)) - checked_filters
            if pending:
                _require(len(pending) == 1, "ambiguous depthwise filter split")
                loc = next(iter(pending))
                _require(loc not in filter_splits and len(dests) == 3 and
                         tags[args[2]] == 2 and f.scalar(vals[args[2]], 0, "q") == -1 and
                         shapes[args[0]][-1] == filter_channels[loc] and
                         all(shapes[i][:-1] == shapes[args[0]][:-1] for i in dests) and
                         sum(shapes[i][-1] for i in dests) == filter_channels[loc],
                         "depthwise filter does not feed a complete Q/K/V split")
                filter_splits[loc] = tuple(dests)
        if (op, overload) == ("llama::gated_delta_rule", "out"):
            pte.hybrid_layers += 1
            q, k, v = (shapes[i] for i in args[:3])
            _require(len(q) == len(k) == len(v) == 4 and q == k and q[:3] == v[:3],
                     "unsupported PTE gated-delta operand shapes")
            pte.delta_shapes.append((k[1] * k[-1], v[1] * v[-1], v[1]))
            # Each Q/K/V must depend on the same new filter, whose input
            # depends on a fused projection of the declared channel count.
            paths = [set().union(*(filter_outputs.get(i, set()) for i in ancestry[arg]))
                     - checked_filters for arg in args[:3]]
            _require(len(paths[0]) == 1 and paths[0] == paths[1] == paths[2],
                     "depthwise filter does not feed gated-delta Q/K/V")
            loc = next(iter(paths[0]))
            channels = filter_channels[loc]
            _require(any(i in projections and shapes[i][-1] == channels for i in filter_sources[loc]),
                     "depthwise filter missing fused input projection")
            _require(loc in filter_splits, "depthwise filter missing Q/K/V split")
            split = filter_splits[loc]
            paths = [set(split) & (ancestry[arg] | {arg}) for arg in args[:3]]
            _require(all(len(path) == 1 for path in paths) and
                     paths[0] | paths[1] == set(split[:2]) and paths[2] == {split[2]},
                     "depthwise split does not feed gated-delta operands")
            checked_filters.add(loc)
        elif (op, overload) == ("llama::custom_sdpa", "out"):
            pte.full_attention_layers += 1
            _require(backend != "XnnpackBackend" or (args[0] in applied_rotary and args[1] in cache_rotary
                     and applied_rotary[args[0]] == cache_rotary[args[1]]),
                     "attention missing paired rotary application")
            if backend == "XnnpackBackend":
                _require(args[1] not in used_rotary_caches, "reused rotary cache")
                used_rotary_caches.add(args[1])
            q, k, v = (shapes[i] for i in args[:3])
            _require(len(q) == len(k) == len(v) == 4 and k == v and q[-1] == k[-1] and k[1] == context,
                     "unsupported PTE attention cache shapes")
            pte.attention_shapes.append((q[-2] * q[-1], k[-2] * k[-1], q[-1]))
        if op in ("quantized_decomposed::embedding_byte", "quantized_decomposed::embedding_4bit") and overload == "dtype_out":
            _require(len(args) == 9 and not lookups, "ambiguous PTE embedding")
            w, s, z, lo, hi, tokens, dtype, out, result = args
            width = 8 if op.endswith("byte") else 4
            grouped = width == 4
            shape, form = _pte_embedding_shape(shapes[w], shapes[s], width)
            _require(matrices == ({w, s} & large) and w in matrices
                     and types[w] == (0 if grouped else 1) and types[s] == 6
                     and tags[z] == 1 and tokens in inputs and types[tokens] == 4
                     and out == result and types[out] == 6 and shapes[out] == shapes[tokens] + shape[1:]
                     and shapes[logits][-1] == shape[0] and s in stored
                     and all(tags[i] == 2 and f.scalar(vals[i], 0, "q") == n
                             for i, n in ((lo, -(1 << (width - 1))), (hi, (1 << (width - 1)) - 1), (dtype, 6))),
                     f"invalid PTE {op.split('::')[-1]} operands")
            pte.add("embedding", shape, width, form, stored[w], [stored[s]], op, ins[1])
            lookups.update(matrices)
            embedding_operands.update((w, s))
            lookup_output = out
        elif matrices:
            _require(matrices == {args[0]} and types[args[0]] == 6 and len(shapes[args[0]]) == 2 and
                     args[-1] == args[-2] and shapes[args[-1]][-1] == shapes[args[0]][1],
                     "unclassified PTE constant matrix")
            if (op, overload) == ("aten::slice_copy", "Tensor_out"):
                _require(len(args) == 7 and shapes[args[0]][0] == 2 * context and
                         len(inputs) >= 2 and inputs[1] in ancestry[args[2]] and
                         all(tags[i] == 2 and f.scalar(vals[i], 0, "q") == n for i, n in ((args[1], 0), (args[4], 1))),
                         "invalid PTE rotary slice")
            elif (op, overload) == ("aten::index", "Tensor_out"):
                _require(len(args) == 4 and shapes[args[0]][0] == context and tags[args[1]] == 11 and
                         len(inputs) >= 2 and f.ints(vals[args[1]], 0) == [inputs[1]] and
                         shapes[args[-1]] == shapes[inputs[1]] + shapes[args[0]][1:],
                         "invalid PTE rotary index")
            else:
                raise ValueError("unclassified PTE constant matrix")
            rotary.add(args[0])
            pte.raw_rotary[args[-1]] = args[0]
    _require(lookup_output in delegated and {stored[i] for i in lookups | rotary} == large_ranges
             and len(rotary) == (2 if backend == "XnnpackBackend" else 0), "unresolved PTE lookup or rotary constants")
    _require(all(constant_uses[stored[i]] == 1 for i in embedding_operands | rotary), "ambiguous PTE embedding constant consumers")
    _require(pte.raw_rotary.keys() | applied_rotary.keys() <= rotary_consumed,
             "unused rotary table or application result")
    _require(cache_rotary.keys() == used_rotary_caches, "rotary cache does not feed attention")
    _require(checked_filters == filter_ranges, "unconnected depthwise filter")
    _require(projections <= ancestry[logits] | {logits} and lookup_output in ancestry[logits] and
             all(lookup_output in ancestry[i] for i in projections),
             "decoder projection does not feed logits")
    if rotary:
        _require(len({tuple(shapes[i]) for i in rotary}) == 1 and pte.attention_shapes,
                 "ambiguous PTE rotary tables")
        width = shapes[next(iter(rotary))][1]
        _require(all(head_dim % width == 0 and (pte.hybrid_layers or width == head_dim)
                     for _, _, head_dim in pte.attention_shapes), "PTE rotary and attention dimensions disagree")
    _require(len(called) == len(delegates) and len(payloads) == len(called) and set(pte.inline) <= payloads,
             "unused or aliased PTE delegate")
    data = pte.constant_segment | set(pte.named.values())
    _require(not (data & payloads) and data | payloads == set(pte.segments + pte.inline),
             "unresolved or aliased PTE segments")
    return backend


def read_pte(src) -> dict:
    """Read verified ET12 decoder layouts. Raise ValueError for the bench's whole-file unread path."""
    try:
        pte = _Pte(src)
        f = pte.fb
        decoder, metadata = None, {}
        for plan in f.tables(pte.program, 1):
            name = f.string(plan, 0)
            if name in ("forward", "text_decoder"):
                _require(decoder is None, "multiple PTE decoder methods")
                decoder = plan
                continue
            values = f.tables(plan, 2)
            _require(not f.count(plan, 3) and not f.count(plan, 7) and values
                     and (len(values) == 1 or name == "get_eos_ids")
                     and f.ints(plan, 4) == list(range(len(values)))
                     and all(f.scalar(v, 0, "B") in (2, 3) for v in values)
                     and not any(f.count(c, 2) for c in f.tables(plan, 5)) and name not in metadata,
                     f"unverified PTE method {name}")
            if f.scalar(values[0], 0, "B") == 2:
                metadata[name] = f.scalar(f.table(values[0], 1), 0, "q")
        _require(decoder is not None, "missing PTE decoder method")
        # Legacy fixed-context exports omit this method. Their tables and
        # attention caches must still prove the original 2048-token layout.
        backend = _pte_forward(pte, decoder, metadata.get("get_max_context_len", 2048))
        return pte.result(backend, metadata.get("get_n_layers"), metadata.get("get_vocab_size"))
    except (IndexError, KeyError, struct.error) as e:
        raise ValueError(f"PTE: missing or invalid field or index ({e})") from e


# ---------------------------------------------------------------- Core AI source assets
def _coreai_asset(path):
    vocab = None
    if path.suffix in (".aimodel", ".aimodelc"):
        asset = path
    else:
        manifests = [path / "metadata.json"] if (path / "metadata.json").is_file() else list(path.glob("*/metadata.json"))
        _require(len(manifests) == 1, "Core AI: missing or ambiguous bundle manifest")
        meta = json.loads(manifests[0].read_text())
        _require(set(meta["assets"]) == {"main"} and not meta.get("auxiliary_assets"),
                 "Core AI: unresolved extra assets or per-layer embeddings")
        vocab = meta["language"]["vocab_size"]
        _require(type(vocab) is int and vocab > 0, "Core AI: invalid manifest vocabulary")
        main = meta["assets"]["main"]
        _require(Path(main).name == main, "Core AI: invalid main asset path")
        asset = manifests[0].parent / main
    _require(asset.suffix != ".aimodelc", "coreai-compiled-opaque: compiled main asset")
    source = asset / "main.mlirb"
    _require(asset.suffix == ".aimodel" and source.is_file(), "Core AI: missing source asset")
    digest = asset / "main.hash"
    if digest.exists():
        with source.open("rb") as f:
            _require(hashlib.file_digest(f, "sha256").digest() == digest.read_bytes(), "Core AI: main.hash mismatch")
    return asset, vocab


def read_coreai(path: str | Path) -> dict:
    """Read the source asset's bytecode and verify all weight resource sizes and consumers."""
    try:
        source, vocab = _coreai_asset(Path(path))
        if __package__:
            from .coreai_bytecode import read
            from .model_files import set_of
        else:
            from coreai_bytecode import read
            from model_files import set_of
        weights, census = read(source / "main.mlirb", vocab)
    except (AttributeError, IndexError, KeyError, OSError, RuntimeError, TypeError) as e:
        raise ValueError(f"Core AI: unreadable source bundle ({e})") from e

    tally = Tally()
    for row in weights:
        shape, width, group = row["shape"], row["width"], row["group"]
        form = row["form"] = f"INT{width} group {group}"
        if numel(shape) >= MIN_WEIGHTS:
            tally.add(row["role"], numel(shape), width, row["code_bits"] + row["metadata_bits"], form)
    result = tally.result("coreai", audit=weights, storage_types=census)
    result["set"] = set_of(result)
    return result


# ---------------------------------------------------------------- one entry for every format
def shard_names(name: str, names) -> list[str]:
    """Every shard of a split GGUF (x-00001-of-00003.gguf), or the file alone."""
    m = re.fullmatch(r"(.*)-\d{5}-of-(\d{5})\.gguf", name)
    if not m:
        return [name]
    want = [f"{m[1]}-{i:05d}-of-{m[2]}.gguf" for i in range(1, int(m[2]) + 1)]
    gone = sorted(set(want) - set(names))
    if gone:
        raise ValueError(f"shards missing: {', '.join(gone)}")
    return want


# What an MLX folder's answers depend on beside its weights.
MLX_INDEX = "model.safetensors.index.json"
MLX_SIDE_FILES = ("config.json", MLX_INDEX, "generation_config.json", "tokenizer.json", "tokenizer_config.json", "tokenizer.model",
                  "chat_template.jinja", "chat_template.json", "special_tokens_map.json", "added_tokens.json",
                  "vocab.json", "merges.txt")


def content_key(shas: dict[str, str]) -> str:
    """One hash for a set of files {name: sha256}: the file's own hash when it is one file."""
    if len(shas) == 1:
        return next(iter(shas.values()))
    return hashlib.sha256("\n".join(f"{n} {s}" for n, s in sorted(shas.items())).encode()).hexdigest()


def mlx_shards(names) -> list[str]:
    """The weight files of an MLX folder; a numbered shard without its siblings is an error."""
    out = sorted(n for n in names if n.endswith(".safetensors") and "/" not in n)
    for n in out:
        m = re.fullmatch(r"(.*)-\d{5}-of-(\d{5})\.safetensors", n)
        gone = {f"{m[1]}-{i:05d}-of-{m[2]}.safetensors" for i in range(1, int(m[2]) + 1)} - set(out) if m else None
        if gone:
            raise ValueError(f"shards missing: {', '.join(sorted(gone))}")
    if not out or "config.json" not in names:
        raise ValueError("no safetensors file or no config.json in the folder")
    return out


def read_model(ref: str, revision: str = "main") -> dict:
    """`ref`: a local file, MLX folder or Core AI bundle, or ORG/REPO[/FILE] on the Hub."""
    path = Path(ref).expanduser()
    if path.exists():
        if path.is_dir():
            if path.suffix in (".aimodel", ".aimodelc") or (not (path / "config.json").exists() and
                    ((path / "metadata.json").is_file() or any(path.glob("*/metadata.json")))):
                return {"ref": ref, **read_coreai(path)}
            shards, index = [LocalFile(path / n) for n in mlx_shards([p.name for p in path.iterdir()])], path / MLX_INDEX
            return {"ref": ref, **read_mlx(json.loads((path / "config.json").read_text()), shards,
                                           json.loads(index.read_text()) if index.exists() else None)}
        if path.suffix == ".pte":
            src = LocalFile(path)
            with src.fh:
                return {"ref": ref, **read_pte(src)}
        if path.suffix == ".gguf":
            names = shard_names(path.name, [p.name for p in path.parent.iterdir()])
            return {"ref": ref, **read_gguf([LocalFile(path.parent / n) for n in names])}
        return {"ref": ref, **read_litertlm(LocalFile(path))}
    parts = ref.split("/")
    if len(parts) < 2:
        raise ValueError(f"{ref}: no such file, and not ORG/REPO[/FILE]")
    repo, name = "/".join(parts[:2]), "/".join(parts[2:])
    commit, files = hub_files(repo, revision)

    def opened(n: str) -> HubFile:
        return HubFile(repo, n, commit, files[n]["size"])

    if not name:
        weights = mlx_shards(files)
        config, index = (opened(n) if n in files else None for n in ("config.json", MLX_INDEX))
        out = read_mlx(json.loads(config.read(0, config.size)), [opened(n) for n in weights],
                       json.loads(index.read(0, index.size)) if index else None)
    else:
        if name not in files:
            raise ValueError(f"{repo} has no file {name}")
        if name.endswith(".pte"):
            weights, out = [name], read_pte(opened(name))
        else:
            weights = shard_names(name, files)
            out = read_gguf([opened(n) for n in weights]) if name.endswith(".gguf") else read_litertlm(opened(name))
    return {"ref": ref, "repo": repo, "revision": commit,
            "files": {n: files[n] for n in sorted(weights)}, **out}


def group_width(model: dict, name: str) -> str | None:
    """The width of a group ('mixed' when no single one holds it); a tied head is the embedding table."""
    groups = model["groups"]
    g = groups.get(name) or (groups.get("embedding") if name == "head" else None)
    return None if g is None else g["width"]


def differences(a: dict, b: dict) -> list[str]:
    """The groups in which two files are not stored at the same single width, as text; empty = same bits."""
    out = []
    for name in ("body", "head", "embedding", "ple"):
        wa, wb = group_width(a, name), group_width(b, name)
        if wa is None and wb is None:
            continue
        if wa != wb or wa == "mixed":
            out.append(f"{name} {wa} vs {wb}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("refs", nargs="+")
    ap.add_argument("--revision", default="main")
    ap.add_argument("--compare", action="store_true", help="compare every file with the first; exit 1 when one differs")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    models = [read_model(r, a.revision) for r in a.refs]
    if a.json:
        print(json.dumps(models if len(models) > 1 else models[0], indent=1))
    else:
        for m in models:
            print(f"{m['ref']}  {m['bpw']} bits/weight{'  tied head' if m['tied_head'] else ''}")
            for name, g in m["groups"].items():
                forms = ", ".join(f"{f} {100 * s:.1f}%" for f, s in g["forms"].items())
                print(f"  {name:10} {g['weights']:>15,}  {g['bpw']:6.3f}  {forms}")
    rc = 0
    if a.compare:
        for m in models[1:]:
            d = differences(models[0], m)
            print(f"{m['ref']}: {'same bits' if not d else '; '.join(d)}")
            rc |= bool(d)
    return rc


if __name__ == "__main__":
    sys.exit(main())

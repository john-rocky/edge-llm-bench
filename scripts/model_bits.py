#!/usr/bin/env python3
"""Read the stored bits per weight of a model file from the file itself, never from its card or name.

    python3 scripts/model_bits.py litert-community/Qwen3.5-0.8B/Qwen3.5-0.8B_mixed48_h1024.litertlm
    python3 scripts/model_bits.py unsloth/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-Q4_0.gguf
    python3 scripts/model_bits.py mlx-community/Qwen3.5-0.8B-MLX-4bit          # a safetensors folder
    python3 scripts/model_bits.py /local/path/model.gguf
    python3 scripts/model_bits.py --compare A B [C ...]                        # group by group; exit 1 = they differ

Hub files are read by HTTP range requests: headers and metadata only, no weight bytes, no full download.
Three formats, one output. Each large weight (rank >= 2, at least 65,536 elements) falls in one group:

    embedding   the token embedding table (a tied table is also the output head)
    head        the output projection, when it is stored on its own
    ple         a per-layer embedding table
    body        every other weight of the text decoder

Per group: the number of weights, the share stored at each element width (`widths`), and `bpw`, the average
bits per weight with scales and zero points. Vision, audio and drafter tensors are left out. Stdlib only.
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


# ---------------------------------------------------------------- the tally all three formats share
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
    for name, shape, kind in entries:
        n = numel(shape)
        blk = re.match(r"blk\.(\d+)\.", name)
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
    if "per_layer" in name and "embed" in name:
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


def read_litertlm(src) -> dict:
    tally, lookups, others, sections = Tally(), [], [], []
    for s in litertlm_sections(src):
        if src.read(s["begin"] + 4, 4) != b"TFL3":
            continue
        kind = s["items"].get("model_type", "").lower()
        sections.append(kind or "unnamed")
        if any(w in kind for w in SKIP_SECTIONS):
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
    """`ref`: a local file or MLX folder, or ORG/REPO[/FILE] on the Hub."""
    path = Path(ref).expanduser()
    if path.exists():
        if path.is_dir():
            shards, index = [LocalFile(path / n) for n in mlx_shards([p.name for p in path.iterdir()])], path / MLX_INDEX
            return {"ref": ref, **read_mlx(json.loads((path / "config.json").read_text()), shards,
                                           json.loads(index.read_text()) if index.exists() else None)}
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

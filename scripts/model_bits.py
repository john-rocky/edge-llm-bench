#!/usr/bin/env python3
"""Read the stored bits per weight of a model file from the file itself, never from its card or name.

    python3 scripts/model_bits.py litert-community/Qwen3.5-0.8B/Qwen3.5-0.8B_mixed48_h1024.litertlm
    python3 scripts/model_bits.py unsloth/Qwen3.5-0.8B-GGUF/Qwen3.5-0.8B-Q4_0.gguf
    python3 scripts/model_bits.py mlx-community/Qwen3.5-0.8B-MLX-4bit          # a safetensors folder
    python3 scripts/model_bits.py /local/path/model.gguf
    python3 scripts/model_bits.py /local/path/model.pte
    python3 scripts/model_bits.py /local/path/coreai-bundle
    python3 scripts/model_bits.py onnx-community/Qwen3-0.6B-ONNX/onnxruntime/webgpu/webgpu-int4-kld-block-32/model.onnx
    python3 scripts/model_bits.py --compare A B [C ...]                        # group by group; exit 1 = they differ, 2 = one is not read

Hub files are read by HTTP range requests for headers and metadata, without a full download.
Six formats, one output. Each large weight (rank >= 2, at least 65,536 elements) falls in one group:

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
import contextlib
import functools
import hashlib
import http.client
import json
import os
import re
import socket
import ssl
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HUB = "https://huggingface.co"
HUB_STATUS = "https://status.huggingface.co"
TRIES = 4
WAIT = 45  # seconds without a byte after which one try has failed; a slow line that goes on sending is never cut
QUICK = 10  # seconds for a whole request where the caller can go on without the answer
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
        self.lock = threading.Lock()

    def read(self, pos: int, size: int) -> bytes:
        if hasattr(os, "pread"):
            data = os.pread(self.fh.fileno(), size, pos)
        else:
            with self.lock:
                self.fh.seek(pos)
                data = self.fh.read(size)
        if len(data) != size:
            raise ValueError(f"short read at {pos}")
        return data

    def prefetch(self, positions) -> None:
        pass


@contextlib.contextmanager
def local_files(paths):
    """The files, closed when the block ends."""
    files = []
    try:
        for path in paths:
            files.append(LocalFile(path))
        yield files
    finally:
        for file in files:
            file.fh.close()


SILENT = (TimeoutError, socket.timeout)  # one class since Python 3.10


class Unserved(ConnectionError):
    """The storage host answered a range request with something else than the range."""


def tell(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def connect(address, timeout=WAIT, source=None):
    """socket.create_connection with one waiting time for all addresses of a host together. The Hub has a dozen, and in
    a network that drops the packets each of them would take the whole time."""
    end, error = time.monotonic() + timeout, None
    places = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
    for left, (family, kind, proto, _, place) in zip(range(len(places), 0, -1), places):
        conn = None
        try:
            conn = socket.socket(family, kind, proto)
            conn.settimeout(max((end - time.monotonic()) / left, 1))
            conn.connect(place)
            conn.settimeout(timeout)
            return conn
        except OSError as e:
            if not isinstance(error, SILENT):
                error = e
            if conn is not None:
                conn.close()
    raise error


@functools.lru_cache(None)
def certificates() -> ssl.SSLContext:
    """The trusted certificates, read once: that takes longer than many an answer of the Hub."""
    context = ssl.create_default_context()
    context.set_alpn_protocols(["http/1.1"])
    return context


class Https(http.client.HTTPSConnection):
    def __init__(self, host, **kwargs):
        super().__init__(host, context=certificates(), **kwargs)
        self._create_connection = connect


class HttpsHandler(urllib.request.HTTPSHandler):
    def https_open(self, request):
        return self.do_open(Https, request)


@functools.lru_cache(None)
def opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(HttpsHandler)


def ask(url: str, headers: dict | None = None, patient: bool = True):
    """One request to the Hub. A rate limit (HTTP 429) is waited out, so a limit never reads as a missing file. Who can go on without the answer is not patient."""
    for attempt in range(1, 7):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": AGENT, **(headers or {})})
            return opener().open(request, timeout=WAIT if patient else QUICK)
        except urllib.error.HTTPError as e:
            if e.code != 429 or attempt == 6 or not patient:
                raise
            wait = e.headers.get("Retry-After", "")
            wait = min(int(wait), 320) if wait.isdigit() else 75
            tell(f"Hugging Face answers with HTTP 429, too many requests: waiting {wait} s, then try {attempt + 1} of 6")
            time.sleep(wait)
    raise AssertionError("not reached")


def lasting(e: Exception) -> bool:
    """True for a failure that another try does not change: a file that is closed or gone, a certificate that is not trusted."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code < 500 and e.code != 429
    return any(isinstance(x, ssl.SSLCertVerificationError) for x in (e, getattr(e, "reason", None)))


def trouble(e: Exception) -> str:
    """What went wrong, as the rest of a sentence that begins with the Hub's name."""
    if isinstance(e, urllib.error.HTTPError):
        return f"answers with HTTP {e.code}"
    if isinstance(e, Unserved):
        return f"answers with {e}"
    reason = getattr(e, "reason", None) or e
    if isinstance(reason, SILENT):
        return "does not answer"
    if isinstance(reason, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, http.client.IncompleteRead)):
        return "closed the connection"
    return f"cannot be reached ({str(reason) or type(reason).__name__})"


def patiently(once):
    """once(), up to TRIES times while the Hub fails. Every failed try is told, so nobody waits before a silent screen; the
    last failure is raised."""
    for attempt in range(1, TRIES + 1):
        try:
            return once()
        except (OSError, http.client.HTTPException) as e:
            if lasting(e):
                raise
            if getattr(e, "code", None) == 429:  # ask() has waited already
                tell("Hugging Face still answers with HTTP 429, too many requests from this network. Wait ten minutes, then run "
                     "the same command again.")
                raise
            if attempt == TRIES:
                look = "Look" if isinstance(e, (urllib.error.HTTPError, Unserved)) else "Check the network of this computer and look"
                tell(f"Hugging Face {trouble(e)}: {TRIES} tries failed. {look} at {HUB_STATUS}, then run the same command again.")
                if isinstance(e, OSError):
                    raise
                raise ConnectionError(f"{type(e).__name__}: {e}") from e
            tell(f"Hugging Face {trouble(e)}, try {attempt + 1} of {TRIES}")
            time.sleep(2 ** (attempt - 1))
    raise AssertionError("not reached")


def open_hub(url: str, headers: dict | None = None, patient: bool = True):
    """The Hub's answer to one request: the one door to the Hub. `patient=False` is for a caller that counts the tries itself,
    because it reads the answer within them."""
    return patiently(lambda: ask(url, headers)) if patient else ask(url, headers)


class HubFile:
    """One Hub file at a fixed revision, read in cached blocks over one kept-alive connection.

    Reads near the last one double the span fetched, forward or backward (a GGUF tokenizer and a TFLite graph's
    tables are megabytes in one piece); a jump goes back to one block (metadata between large weight buffers)."""

    def __init__(self, repo: str, name: str, revision: str, size: int):
        self.name = name
        self.url = f"{HUB}/{repo}/resolve/{revision}/{urllib.parse.quote(name)}"
        self.size = size
        self.blocks: dict[int, bytes] = {}
        self.target = None
        self.local = threading.local()  # one connection per thread
        self.last_span, self.span = (0, 0), 1

    def _range(self, start: int, end: int) -> bytes:
        """One try for one range, over the connection of this thread."""
        try:
            if getattr(self.local, "conn", None) is None:
                kind = Https if self.target.scheme == "https" else http.client.HTTPConnection
                self.local.conn = kind(self.target.netloc, timeout=WAIT)
            path = self.target.path + ("?" + self.target.query if self.target.query else "")
            self.local.conn.request("GET", path, headers={"Range": f"bytes={start}-{end - 1}", "User-Agent": AGENT})
            r = self.local.conn.getresponse()
            if r.status != 206 and not (r.status == 200 and start == 0 and end == self.size):
                raise Unserved(f"HTTP {r.status}")
            data = r.read()
            if len(data) != end - start:
                raise Unserved(f"{len(data)} bytes for a range of {end - start}")
            return data
        except (OSError, http.client.HTTPException):
            self.local.conn.close()
            self.local.conn = None
            raise

    def _get(self, spans: list[tuple[int, int]]) -> list[bytes]:
        """The bytes of every (start, end), several at a time. A try asks only for the spans that have not come yet."""
        got: dict[tuple[int, int], bytes] = {}

        def once() -> None:
            if self.target is None:  # follow the Hub's redirect to the storage host once, not once per thread
                with open_hub(self.url, {"Range": "bytes=0-0"}, patient=False) as r:
                    self.target = urllib.parse.urlsplit(r.url)
            failed: list[Exception] = []

            def one(span: tuple[int, int]) -> None:
                if any(isinstance(e, SILENT) for e in failed):
                    return  # the host is silent: the spans still in line would only wait as long again
                try:
                    got[span] = self._range(*span)
                except (OSError, http.client.HTTPException) as e:
                    failed.append(e)

            left = [span for span in spans if span not in got]
            if len(left) == 1:
                one(left[0])
            else:
                with concurrent.futures.ThreadPoolExecutor(12) as pool:
                    list(pool.map(one, left))
            if failed:
                self.target, self.local = None, threading.local()  # a signed link can expire: resolve it again
                raise failed[0]

        try:
            patiently(once)
        except OSError as e:
            if isinstance(e, urllib.error.HTTPError) and lasting(e):
                raise  # the file is closed or gone: not a fault of the network
            raise ConnectionError(f"{self.url}: {e}") from e  # never taken for an unreadable file
        return [got[span] for span in spans]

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
        got = self._get([(first * BLOCK, min((last + 1) * BLOCK, self.size)) for first, last in runs])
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
            data, = self._get([(start * BLOCK, min(stop * BLOCK, self.size))])
            for b in range(start, stop):
                self.blocks[b] = data[(b - start) * BLOCK:(b - start + 1) * BLOCK]
            self.last_span = (start, stop)
        if first == last:  # most reads take a few bytes: the block is not copied for them
            return self.blocks[first][pos - first * BLOCK:pos - first * BLOCK + size]
        data = b"".join(self.blocks[b] for b in range(first, last + 1))
        return data[pos - first * BLOCK:pos - first * BLOCK + size]


def hub_page(url: str, patient: bool = True) -> tuple:
    """(the JSON of a Hub address, its Link header). An answer that stops half way is asked for again. `patient=False` gives one try up to QUICK seconds."""
    def once() -> tuple:
        with (open_hub(url, patient=False) if patient else ask(url, patient=False)) as r:
            return json.load(r), r.headers.get("Link") or ""
    if patient:
        return patiently(once)

    # the time limit of a socket holds for each read, not for the whole answer
    answer = concurrent.futures.Future()

    def read():
        try:
            answer.set_result(once())
        except BaseException as e:
            answer.set_exception(e)

    threading.Thread(target=read, daemon=True).start()
    try:
        return answer.result(timeout=QUICK)
    except concurrent.futures.TimeoutError:     # before Python 3.11 this is no OSError
        raise TimeoutError(f"{url}: no whole answer within {QUICK} seconds") from None


_EXPERT_COUNT = re.compile(r"(^|_)(num|n)_(local_|routed_|total_)?experts$")
_NOT_THE_TEXT = re.compile(r"vision|visual|image|audio|speech|talker")


def _settings_of_text(config: dict):
    """(name, value) of every setting of a config.json that is not about pictures or sound, those inside text_config too."""
    for key, value in config.items():
        if not isinstance(value, dict):
            yield key, value
        elif not _NOT_THE_TEXT.search(key):
            yield from _settings_of_text(value)


def expert_count(config: dict) -> int | None:
    """How many experts a layer of this model has to choose from, by its config.json: 0 = it is no mixture of experts. The families have
    different names for the number. None = the config speaks of experts and has no number under a name known here."""
    settings = list(_settings_of_text(config))
    counts = [n or 0 for key, value in settings if _EXPERT_COUNT.search(key) for n in (value if isinstance(value, list) else [value])]
    if not counts and any(value and ("expert" in key or "moe" in f"{key} {value if key == 'model_type' else ''}".lower()) for key, value in settings):
        return None
    return max(counts, default=0)


def hub_json(path: str):
    return hub_page(f"{HUB}/api/{path}")[0]


def hub_pages(path: str) -> list:
    """Every page of a Hub listing."""
    out, url = [], f"{HUB}/api/{path}"
    while url:
        page, link = hub_page(url)
        out += page
        m = re.search(r'<([^>]+)>;\s*rel="next"', link)
        url = m and m[1]
    return out


def hub_files(repo: str, revision: str = "main", patient: bool = True) -> tuple[str, dict[str, dict]]:
    """(commit, {file name: {size, sha256 or None}}) of a model repo."""
    path = f"models/{repo}/revision/{urllib.parse.quote(revision, safe='')}?blobs=true"
    info = hub_json(path) if patient else hub_page(f"{HUB}/api/{path}", patient=False)[0]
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

    def pass_strings(self, count: int) -> None:
        """Go behind `count` strings by their lengths, a block of the file at a time: a tokenizer holds hundreds of thousands."""
        while count:
            data, at = self.src.read(self.pos, max(8, min(BLOCK, self.src.size - self.pos))), 0
            if len(data) < 8:
                raise ValueError(f"short read at {self.pos}")
            while count and at + 8 <= len(data):
                at += 8 + int.from_bytes(data[at:at + 8], "little")
                count -= 1
            self.pos += at
            if self.pos > self.src.size:
                raise ValueError(f"a string ends at {self.pos}, behind the end of the file")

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
        elif inner == 8:
            self.pass_strings(count)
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


def gguf_facts(c: Cursor) -> tuple:
    """The number of tensors, and what the head of a GGUF file says of the model. The cursor then stands at the first tensor."""
    if c.take(4) != b"GGUF":
        raise ValueError("not a GGUF file")
    c.num("<I")
    n_tensors, n_kv, facts = c.num("<Q"), c.num("<Q"), {}
    for _ in range(n_kv):
        key = c.string()
        facts[key] = c.value(c.num("<I"))
    return n_tensors, facts


def gguf_tensors(c, count):
    """Read the tensor directory after gguf_facts, without touching the weights."""
    for _ in range(count):
        name = c.string()
        shape = [c.num("<Q") for _ in range(c.num("<I"))]
        kind = c.num("<I")
        c.num("<Q")  # offset
        yield name, shape, kind


def gguf_dimensions(values):
    arch = values.get("general.architecture")
    # An assistant can be narrower than the backbone it projects back to.
    width = values.get(f"{arch}.embedding_length_out", values.get(f"{arch}.embedding_length"))
    return {k: v for k, v in (("embedding_length", width), ("vocab_size", values.get(f"{arch}.vocab_size"))) if v}


def draft_layers(values):
    arch = values.get("general.architecture")
    layers = values.get(f"{arch}.nextn_predict_layers")
    return layers if arch and type(layers) is int and layers > 0 else 0


def gguf_where(values, name="", tensors=()):
    arch = values.get("general.architecture") or ""
    if arch.endswith("-assistant") or arch == "dflash" or Path(name).name.startswith("mtp-"):
        return "beside"
    # A converter can copy the layer count without copying the draft weights.
    if draft_layers(values) and any(".nextn." in tensor for tensor, _, _ in tensors):
        return "inside"


def source_name(src):
    name = src.fh.name if isinstance(src, LocalFile) else getattr(src, "name", "")
    return name if isinstance(name, (str, Path)) else ""


def read_gguf(sources: list) -> dict:
    """`sources`: the shards of one model, in any order."""
    tally, kv, entries = Tally(), {}, []
    for src in sources:
        c = Cursor(src)
        n_tensors, facts = gguf_facts(c)
        kv = {**facts, **kv}  # the model's metadata stands in one shard
        entries.extend(gguf_tensors(c, n_tensors))
    arch, expected, tensors = kv.get("general.architecture"), kv.get("split.tensors.count"), len(entries)
    if (kv.get("split.count") or 1) != len(sources):
        raise ValueError(f"{len(sources)} shard(s), the file names {kv['split.count']}")
    # the last `nextn` blocks are a next-token drafter, not the decoder
    location = gguf_where(kv, source_name(sources[0]), entries)
    drafts = draft_layers(kv) if location else 0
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
    result = tally.result("gguf", architecture=arch, **gguf_dimensions(kv))
    if location == "inside":
        result["helper"] = "inside"
    return result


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
OP_GATHER, OP_EMBEDDING_LOOKUP, OP_FULLY_CONNECTED, OP_COMPOSITE = 36, 7, 9, 206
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
    """The stored large weights of one TFLite section, one entry per stored location. "helper": the weight belongs to a small model that
    guesses the next tokens and was built into this graph. Only the signature "verify", which checks the guesses, reads it, or its name
    begins with "draft."."""
    fb = FlatBuffer(src, begin, end)
    model = fb.root()
    codes = [fb.scalar(c, 3, "i", fb.scalar(c, 0, "b")) for c in fb.tables(model, 1)]
    buffers = [(fb.count(b, 0), fb.scalar(b, 2, "Q")) for b in fb.tables(model, 4)]
    external = {fb.scalar(b, 0): (fb.scalar(b, 1), fb.scalar(b, 2, "Q"), fb.scalar(b, 3, "Q"))
                for b in fb.tables(model, 9)}
    external_groups = [fb.string(g, 0) if 0 in g else "" for g in fb.tables(model, 8)]
    verify = {fb.scalar(s, 4) for s in fb.tables(model, 7) if fb.string(s, 2) == "verify"}  # graph numbers
    found: dict[tuple, dict] = {}
    for number, graph in enumerate(fb.tables(model, 2)):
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
                                       "bits": bits, "form": form, "readers": set(), "key": key, "helper": bool(verify),
                                       "group": external_groups[key[1]] if ext and key[1] < len(external_groups) else ""})
            w["readers"] |= readers[i]
            w["helper"] &= number in verify or w["name"].startswith("draft.")
    return list(found.values())


class Part:
    """A part of a file, read like bytes. Only what is asked for is fetched."""
    def __init__(self, src, start: int, size: int):
        self.src, self.start, self.size = src, start, size

    def __len__(self) -> int:
        return self.size

    def __getitem__(self, at):
        if isinstance(at, int):
            if not 0 <= at < self.size:
                raise IndexError(f"byte {at} of a part of {self.size}")
            return self.src.read(self.start + at, 1)[0]
        start, stop, step = at.indices(self.size)
        if step != 1:
            raise ValueError("a part of a file is read in one piece")
        return self.src.read(self.start + start, max(0, stop - start))

    def find(self, what: bytes, start: int, stop: int) -> int:
        n = self[start:stop].find(what)
        return n if n < 0 else start + n


def flex_map(raw: bytes) -> dict:
    """{name: whole number or text} of a small FlexBuffers map: what a TFLite operator of a maker's own is told. An offset in it points backwards."""
    def num(at: int, width: int) -> int:
        return int.from_bytes(raw[at:at + width], "little")
    if raw[-2] >> 2 != 9:
        raise ValueError("no FlexBuffers map")
    end, step, out = len(raw) - 2 - raw[-1], 1 << (raw[-2] & 3), {}
    values = end - num(end, raw[-1])
    keys, width = values - 3 * step, num(values - 2 * step, step)
    keys -= num(keys, step)
    count = num(values - step, step)
    for i in range(count):
        key, at, kind = keys + i * width, values + i * step, raw[values + count * step + i]
        key -= num(key, width)
        if kind >> 2 == 5:      # a text, its length before it
            at -= num(at, step)
            value = raw[at:at + num(at - (1 << (kind & 3)), 1 << (kind & 3))].decode()
        elif kind >> 2 in (1, 2):
            value = num(at, step)
        else:
            raise ValueError(f"a value of kind {kind >> 2} in a FlexBuffers map")
        out[raw[key:raw.index(0, key)].decode()] = value
    return out


def program_weights(src, begin: int, end: int) -> list[dict]:
    """The stored matrices with scales, small ones too, of a TFLite section whose graphs hand everything to one Core AI program behind them, as
    tflite_weights gives the large weights of its own. How each is used is told as in a graph of TFLite.
    Empty where no such program stands there: what another maker compiled for a chip does not say its weights."""
    fb = FlatBuffer(src, begin, end)
    model = fb.root()
    makers = [fb.string(c, 1) for c in fb.tables(model, 1)]
    if "DISPATCH_OP" not in makers:
        return []
    said = []
    for graph in fb.tables(model, 2):
        for op in fb.tables(graph, 3):
            if makers[fb.scalar(op, 0)] == "DISPATCH_OP" and 5 in op:
                p = fb.deref(op[5])
                with contextlib.suppress(IndexError, ValueError):       # what another maker tells its own operator
                    said.append(flex_map(src.read(p + 4, fb.num(p))))
    said = [s for s in said if {"bytecode_offset", "bytecode_size", "name"} <= s.keys()]
    places = {(s["bytecode_offset"], s["bytecode_size"]) for s in said}
    at = begin + min(places)[0] if places else 0
    if not places or at + 12 > src.size or src.read(at + 8, 4) != b"LCAI":
        return []
    _require(len(places) == 1, "Core AI: more than one program in a section")
    head = FlatBuffer(src, at + 4, at + 4 + struct.unpack("<I", src.read(at, 4))[0])      # the names of the files behind it
    table = head.root()
    behind = at + head.scalar(table, 1)
    files = {head.string(f, 0): Part(src, behind + head.scalar(f, 1, "Q"), head.scalar(f, 2, "Q")) for f in head.tables(table, 2)}
    _require({"main.mlirb", "metadata.json"} <= files.keys(), "Core AI: a program without its source: its weights are not told")
    _known(json.loads(files["metadata.json"][:])["producer"], "coreai-core 1.0.0")
    graphs, resources = _bytecode().read(files["main.mlirb"])
    names = {s["name"] for s in said}
    _require(names <= {g.name for g in graphs}, "Core AI: an operator runs a graph that the program does not have")
    graphs = [g for g in graphs if g.name in names]
    found, beside = {}, set()
    for g in graphs:
        live = [g.ops[i] for i in reaching([(op.results, op.operands) for op in g.ops[:-1]], g.ops[-1].operands)]
        uses = {}       # of each value: a table is looked up, a matrix is multiplied, some are both
        for op in [*live, g.ops[-1]]:
            for v in op.operands:
                uses.setdefault(v, set()).add(OP_GATHER if op.name == "primitive.gather_nd_v1" else OP_FULLY_CONNECTED)
        for op in live:
            if op.name == "primitive.blockwise_shift_scale_v2" and g.constants.keys() >= set(op.operands):
                codes, scales, *offsets = (g.constants[v] for v in op.operands)
                width, (n, cols) = _bytecode().DTYPES[codes.dtype], codes.shape
                _require(codes.bytes * 8 == n * cols * width and scales.shape[0] == n and cols % scales.shape[1] == 0, "Core AI: the scales do not match their matrix")
                beside.update(c.key for c in (codes, scales, *offsets))
                group = cols // scales.shape[1]
                one = found.setdefault(codes.key, {
                    "name": codes.key, "shape": list(codes.shape), "n": n * cols, "width": width, "key": ("Core AI", codes.key), "helper": False,
                    "bits": 8 * sum(c.bytes for c in (codes, scales, *offsets)), "readers": set(), "group": "",
                    "form": f"INT{width} " + ("per channel" if group == cols else f"block {group}")})
                one["readers"] |= uses[op.results[0]]
    constants = [c for g in graphs for c in [*g.constants.values(), *g.nested]]     # one graph can hold what only another one uses
    for c in constants:
        _require(c.key in beside or numel(c.shape) < MIN_WEIGHTS, f"Core AI: a stored constant of {'x'.join(map(str, c.shape))} that is no matrix in use with stored scales")
    _require(found, "Core AI: a program without a matrix with stored scales")
    _require(sum(resources[name] for name in resources.keys() - {c.key for c in constants}) <= LEFT_OVER, "Core AI: stored constants that no graph reads")
    return list(found.values())


ARTISAN_SECTION = "tf_lite_artisan_text_decoder"
ARTISAN_HELPER = "eevee."  # the names of the tensors of a helper model in that section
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
    2, 4 or 8, and has to agree with a 4-bit type. The drafter's own weights (ARTISAN_HELPER) are left out, as the
    drafter sections of the other files are."""
    size = {n: b for n, (_, b) in tensors.items()}
    hidden = size.get("transformer.final_norm.scale", 0)
    out = []
    for full, (kind, stored) in tensors.items():
        if full.startswith(ARTISAN_HELPER):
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


WEIGHTS_SECTION = 7  # the section kind that holds the weights of the TFLite section of the same model_type


def stored_at(w: dict, s: dict, sections: list[dict]) -> tuple:
    """Where in the file a weight's bytes are. The external group "tflite_weights" is the weights section of the graph's
    own model_type, "tflite_weights:TYPE" that of another one: two graphs can read one table. Anything else, or a type
    with no weights section or with two, stays a location of its own section."""
    group, _, owner = w["group"].partition(":")
    owner = (owner or s["items"].get("model_type", "")).lower()
    homes = [x for x in sections if x["kind"] == WEIGHTS_SECTION and x["items"].get("model_type", "").lower() == owner]
    if w["key"][0] == "ext" and group == "tflite_weights" and len(homes) == 1:
        return homes[0]["begin"] + w["key"][2], w["key"][3]
    return s["begin"], w["key"]


def weight_places(src, sections: list[dict]) -> list[tuple]:
    """[(first byte in the file, bytes)] of the large weights of the text decoder, one per stored location."""
    out = set()
    for s in sections:
        if src.read(s["begin"] + 4, 4) != b"TFL3" or s["items"].get("model_type", "").lower() not in DECODER_SECTIONS:
            continue
        fb = FlatBuffer(src, s["begin"], s["end"])
        buffers = fb.tables(fb.root(), 4)
        _require(not program_weights(src, s["begin"], s["end"]), "the weights stand in a Core AI program: their places are not told")
        for w in tflite_weights(src, s["begin"], s["end"]):
            if w["key"][0] == "ext":
                begin, size = stored_at(w, s, sections)
                if not isinstance(size, int):
                    raise ValueError(f"{w['name']}: a weight outside the file's weights section: this form is not read")
                out.add((begin, size))
            else:
                b = buffers[w["key"][1]]      # in the graph itself, or behind it in the same section
                inside = fb.count(b, 0)
                out.add((fb.deref(b[0]) + 4, inside) if inside else (s["begin"] + fb.scalar(b, 1, "Q"), fb.scalar(b, 2, "Q")))
    return sorted(out)


def litertlm_helper(src, sections: list[dict]) -> str | None:
    """"inside" when the file holds a helper model: as a section of its own or among the tensors of an Artisan decoder."""
    if any("mtp_drafter" in str(value).lower() for section in sections for value in section["items"].values()):
        return "inside"
    for s in sections:
        if s["items"].get("model_type", "").lower() == ARTISAN_SECTION and src.read(s["begin"] + 4, 4) == b"TFL3":
            if any(name.startswith(ARTISAN_HELPER) for name in artisan_tensors(src, s["begin"], s["end"])):
                return "inside"
    return None


def read_litertlm(src) -> dict:
    tally, stored, sections = Tally(), {}, []
    everything = litertlm_sections(src)
    extra = {"helper": helper} if (helper := litertlm_helper(src, everything)) else {}
    for s in everything:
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
        weights, program = (read(src, s["begin"], s["end"]) for read in (tflite_weights, program_weights))
        _require(not (weights and program), f"section {kind or 'without a model_type'} holds large weights beside a Core AI program: this form is not read")
        weights = weights or program
        if weights and kind not in DECODER_SECTIONS:
            raise ValueError(f"section {kind or 'without a model_type'} holds large weights: its role is not known")
        for w in weights:
            if not w["readers"]:
                raise ValueError(f"{w['name']}: a stored weight no operator reads")
            if w.get("helper"):     # left out, as a drafter section is
                continue
            one = stored.setdefault(stored_at(w, s, everything), {**w, "readers": set(), "sections": set()})
            if (one["n"], one["width"]) != (w["n"], w["width"]):
                raise ValueError(f"{w['name']}: two graphs read the same bytes as different weights")
            one["readers"] |= w["readers"]
            one["sections"].add(kind)
    # a head whose rows a next-token drafter looks up as well: another table of its shape is looked up and never multiplied
    tables = {tuple(w["shape"]) for w in stored.values() if w["readers"] & {OP_GATHER, OP_EMBEDDING_LOOKUP}
              and OP_FULLY_CONNECTED not in w["readers"] and not any("per_layer" in x for x in w["sections"])}
    lookups, others = [], []
    for w in stored.values():  # one entry per stored table, however many graphs read it
        if any("per_layer" in x for x in w["sections"]):
            tally.add("ple", w["n"], w["width"], w["bits"], w["form"])
        elif OP_FULLY_CONNECTED in w["readers"] and tuple(w["shape"]) in tables:
            others.append(w)
        elif any("embedder" in x for x in w["sections"]) or w["readers"] & {OP_GATHER, OP_EMBEDDING_LOOKUP}:
            lookups.append(w)
        else:
            others.append(w)
    if ARTISAN_SECTION in sections:
        if others or lookups:
            raise ValueError(f"two decoders in sections {sections}: this form is not read")
        return tally.result("litertlm", sections=sections, **extra)
    if not others:
        raise ValueError(f"no decoder weight with a reader in sections {sections}: this form is not read")
    if not lookups:
        raise ValueError(f"no token embedding in sections {sections}: this form is not read")
    own = [w for w in lookups if any("embedder" in x for x in w["sections"])]  # the embedder's table before any other looked-up one
    vocab = max(max(own or lookups, key=lambda w: w["n"])["shape"])
    for w in lookups:  # a small looked-up table (positions) is no token embedding
        tally.add("embedding" if vocab in w["shape"] else "body", w["n"], w["width"], w["bits"], w["form"])
    hidden = {d for w in (own or lookups) if vocab in w["shape"] for d in w["shape"] if d != vocab}
    for w in others:
        # a head can leave out the padding rows of the token table: up to 1 % fewer rows, each of the hidden size
        trimmed = len(w["shape"]) == 2 and any(0.99 * vocab <= a < vocab and b in hidden
                                               for a, b in (w["shape"], w["shape"][::-1]))
        tally.add("head" if vocab in w["shape"] or trimmed else "body", w["n"], w["width"], w["bits"], w["form"])
    return tally.result("litertlm", sections=sections, **extra)


# ---------------------------------------------------------------- compiled exports: the count has to close
# A .pte and a Core AI asset hold a compiled graph, not a list of named weights. A number is given only for an export whose
# maker and version are known here, and only when the count closes: the matrices whose product reaches the logits are the
# ones the base model's config.json asks for, no more and no fewer, and every other stored constant is one of the
# decoder's known vectors. What is then left (shapes, indices, scalars) is too little to hold a weight.
# A Core AI program inside a LiteRT-LM file names no base model. There every large constant of a graph that the file runs has to be a matrix
# in use with stored scales, and nothing that holds a weight may be left (program_weights).
KNOWN_MAKERS = ("ExecuTorch 1.5.1", "coreai-core 1.0.0b2", "coreai-core 1.0.0b3")
LEFT_OVER = 4096  # elements, in all; bytes in program_weights


def _require(ok, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def _known(maker: str, *also: str) -> None:
    known = (*KNOWN_MAKERS, *also)
    _require(maker in known, f"exported by {maker}: only exports of {', '.join(known)} are read")


def repo_json(repo: str, name: str = "config.json", revision: str = "main", info=None) -> dict:
    with open_hub(f"{HUB}/{repo}/resolve/{revision}/{urllib.parse.quote(name)}") as r:
        data = r.read()
    if info is not None and not info.get("sha256"):
        info["sha256"] = hashlib.sha256(data).hexdigest()
    return json.loads(data)


def decoder_shapes(config: dict, fused: bool, head: bool) -> tuple[collections.Counter, collections.Counter]:
    """({(role, shape): count} of the weight matrices, {shape: count} of the vectors) of one decoder, from its config.json.
    `fused`: Q, K and V are one matrix. `head`: the output table is stored on its own even when the config ties it."""
    c = config.get("text_config") or config
    kind = c.get("model_type")
    if kind == "gemma4_text":
        return _gemma4_shapes(c, head)
    _require(kind in ("qwen3", "qwen3_5_text"), f"no known export of a {kind} model")
    hidden, ff, heads, d = (c[k] for k in ("hidden_size", "intermediate_size", "num_attention_heads", "head_dim"))
    query, kv = heads * d, c["num_key_value_heads"] * d
    layers = c.get("layer_types") or ["full_attention"] * c["num_hidden_layers"]
    _require(len(layers) == c["num_hidden_layers"], "config.json: layer_types and num_hidden_layers disagree")
    body, other = [], [(hidden,)] * (2 * len(layers) + 1)  # two norms a layer and the last one
    for layer in layers:
        if layer == "full_attention":
            if fused:
                body.append((query + 2 * kv, hidden))
                other.append((heads + c["num_key_value_heads"], 1, d))
            else:
                body += [(query * (2 if c.get("attn_output_gate") else 1), hidden), (kv, hidden), (kv, hidden)]
                other += [(d,), (d,)]
            body.append((hidden, query))
        elif layer == "linear_attention":
            n = c["linear_num_value_heads"]
            key, value = c["linear_num_key_heads"] * c["linear_key_head_dim"], n * c["linear_value_head_dim"]
            body += [(2 * key + value, hidden), (value, hidden), (n, hidden), (n, hidden), (hidden, value)]
            other += [(1, c["linear_conv_kernel_dim"], 1, 2 * key + value), (c["linear_value_head_dim"],), (n,), (n,)]
        else:
            raise ValueError(f"no known export of a {layer} layer")
        body += [(ff, hidden), (ff, hidden), (hidden, ff)]
    table = (c["vocab_size"], hidden)
    tied = config.get("tie_word_embeddings", c.get("tie_word_embeddings"))
    tables = [("embedding", table), ("head", table)] if head or not tied else [("embedding and head", table)]
    return collections.Counter(tables + [("body", s) for s in body]), collections.Counter(other)


def _gemma4_shapes(c: dict, head: bool) -> tuple[collections.Counter, collections.Counter]:
    """The same for a Gemma 4 decoder with per-layer embeddings. The last layers use the keys and values of earlier ones, so they
    have no matrices for them. The norms of queries and keys are not listed: an export keeps equal ones once."""
    _require(c.get("tie_word_embeddings") and c.get("hidden_size_per_layer_input") and not c.get("num_experts"), "no known export of this Gemma 4 model")
    hidden, layers, per = c["hidden_size"], c["layer_types"], c["hidden_size_per_layer_input"]
    own = len(layers) - c["num_kv_shared_layers"]
    _require(len(layers) == c["num_hidden_layers"], "config.json: layer_types and num_hidden_layers disagree")
    body = [(per * len(layers), hidden)]
    for i, layer in enumerate(layers):
        full = layer == "full_attention"
        d = c.get("global_head_dim") if full and c.get("global_head_dim") else c["head_dim"]
        kv = d * (c.get("num_global_key_value_heads") if full and c.get("num_global_key_value_heads") else c["num_key_value_heads"])
        ff = c["intermediate_size"] * (2 if i >= own and c.get("use_double_wide_mlp") else 1)
        query = d * c["num_attention_heads"]
        body += [(query, hidden), (hidden, query), (ff, hidden), (ff, hidden), (hidden, ff), (per, hidden), (hidden, per)]
        body += [(kv, hidden), (kv, hidden)] if i < own else []
    table = (c["vocab_size"], hidden)
    tables = [("embedding", table), ("head", table)] if head else [("embedding and head", table)]
    tables.append(("ple", (c["vocab_size_per_layer_input"], per * len(layers))))
    return collections.Counter(tables + [("body", s) for s in body]), collections.Counter([(hidden,)] * (5 * len(layers) + 1) + [(per,)])


def _head_norms(stored: dict, config: dict) -> None:
    """Drop the norms of Gemma 4's queries and keys from what is stored: an export keeps equal ones once, so their number is not known."""
    c = config.get("text_config") or config
    if c.get("model_type") == "gemma4_text":
        for d in {c["head_dim"], c.get("global_head_dim") or c["head_dim"]}:
            found = [key for key, shape in stored.items() if tuple(shape) == (d,)]
            for key in found[int(d == c["hidden_size_per_layer_input"]):]:  # one more norm of that width stays on the list
                del stored[key]


def reaching(steps: list, wanted) -> set[int]:
    """The steps, as (written values, read values), whose result is still in one of the `wanted` values at the end. A value
    written again no longer holds what an earlier step put there."""
    wanted, live = set(wanted), set()
    for i in reversed(range(len(steps))):
        writes, reads = steps[i]
        if wanted.intersection(writes):
            live.add(i)
            wanted = wanted.difference(writes).union(reads)
    return live


def close_count(rows: list[dict], stored: dict, expected: tuple, fmt: str, **extra) -> dict:
    """The tally of `rows`, the matrices in use, when they and the other `stored` constants ({bytes: shape}) are the expected ones."""
    label, (matrices, vectors) = {"pte": "PTE", "coreai": "Core AI", "onnx": "ONNX"}[fmt], expected
    found = collections.Counter((r["role"], tuple(r["shape"])) for r in rows)
    wrong = [f"{n} {role} {'x'.join(map(str, shape))} {word}" for word, some in (
        ("missing", matrices - found), ("too many", found - matrices)) for (role, shape), n in some.items()]
    _require(not wrong, f"{label}: the matrices in use are not those of config.json: {', '.join(wrong[:4])}")
    tables = [r["storage"] for r in rows if r["role"] == "embedding"]     # an output that is the token table itself, codes and scales, is a tied head
    rows = [r for r in rows if r["role"] != "head" or r["storage"] not in tables]
    counted = {x for r in rows for x in r["storage"]}
    _require(len(counted) == sum(len(r["storage"]) for r in rows), f"{label}: two matrices share one stored constant")
    rest = collections.Counter(tuple(shape) for x, shape in stored.items() if x not in counted)
    _require(not vectors - rest, f"{label}: missing vectors of config.json: {dict(vectors - rest)}")
    rest -= vectors
    _require(sum(numel(s) * n for s, n in rest.items()) <= LEFT_OVER,
             f"{label}: stored constants that are no weight of config.json: "
             + ", ".join(f"{n} of {'x'.join(map(str, s))}" for s, n in sorted(rest.items(), key=lambda x: -numel(x[0]) * x[1])[:4]))
    tally = Tally()
    for r in rows:
        if r["role"] != "body" or numel(r["shape"]) >= MIN_WEIGHTS:
            tally.add(r["role"].split()[0], numel(r["shape"]), r["width"], r["bits"], r["form"])
    return tally.result(fmt, **extra, audit=rows)


# ---------------------------------------------------------------- ExecuTorch (.pte)
# Slot numbers below are zero-based, including both slots of a FlatBuffer union.
# Storage is always (absolute file offset, byte count), even for inline buffers.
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
        self.inline = [f.vector(t, 0) for t in f.tables(p, 3)]
        self.constants = [f.vector(t, 0) for t in f.tables(p, 2)]
        # Every stored range and the shape of what it holds: its bytes until a tensor of the graph names it.
        self.stored = {loc: (loc[1],) for loc in segments + self.inline}
        cs = f.table(p, 5) if 5 in p else {}
        if f.count(cs, 1):
            _require(not self.constants, "ambiguous inline and segmented PTE constants")
            start, size = segments[f.scalar(cs, 0)]
            del self.stored[start, size]
            pos, n = f.vector(cs, 1, 8)
            offsets = [v for v, in struct.iter_unpack("<Q", f.src.read(pos, n))] + [size]
            _require(offsets[:2] == [0, 0], "invalid PTE constant segment offsets")
            self.constants = [(start + a, b - a) for a, b in zip(offsets, offsets[1:])]
        self.stored.update({loc: (loc[1],) for loc in self.constants if loc[1]})
        end = 0
        for start, size in sorted(self.stored):
            _require(start >= end and size > 0, f"overlapping or empty PTE storage at {start}")
            end = start + size
        self.named = {f.string(t, 0): segments[f.scalar(t, 1)] for t in f.tables(p, 7)}
        # What the plan and its delegates do, in order: (values written, values read), and the matrix a step multiplies by.
        self.steps, self.rows = [], {}

    def hold(self, loc, shape, bits):
        """The range holds a tensor of this shape and element width, and nothing else but padding to 16 bytes."""
        _require(0 <= 8 * loc[1] - numel(shape) * bits < 128, f"PTE: {loc[1]} bytes stored for {shape} at {bits} bits")
        self.stored[loc] = shape

    def matrix(self, role, shape, width, form, codes, scales, evidence):
        """The weight matrix of the next step."""
        self.rows[len(self.steps)] = dict(role=role, shape=shape, width=width, form=form, storage=[codes, *scales],
                                          bits=8 * (codes[1] + sum(n for _, n in scales)), evidence=evidence)


# Bits per element: ExecuTorch ScalarType (uint8, int8, int32, int64, half, float, bool, bfloat16, uint32), XNNPACK datatype (FP32, FP16, per-channel INT8 and INT4, INT4 per block).
_ET_BITS = {0: 8, 1: 8, 3: 32, 4: 64, 5: 16, 6: 32, 11: 8, 15: 16, 28: 32}
_ET_FLOAT = {5: "FP16", 6: "FP32", 15: "BF16"}
_XNN_BITS = {1: 32, 2: 16, 6: 8, 8: 4, 10: 4}
# XNNPACK node: the slots of its tensors, the output last.
_XNN = {1: (0, 1, 2), 2: (0, 1, 2, 3), 4: (0, 1), 5: (2, 3), 13: (15, 16, 17, 18), 15: (0, 1, 2), 16: (0, 1, 2), 18: (0, 1),
        20: (2, 3), 27: (0, 1), 28: (0, 1), 32: (1, 2, 5), 35: (3, 4), 40: (0, 1), 44: (0, 1),
        **dict.fromkeys((8, 37), (0, 1, 2)), **dict.fromkeys((6, 42, 43, 45, 47), (0, 1))}
_XNN_LINEAR = 2


def _pte_xnn(pte, payload, args):
    """XH00 wrapper and XN01 graph, backends/xnnpack/serialization/schema.fbs."""
    start, size = payload
    magic, header, off, length, data, span = struct.unpack("<4x4sHIIIQ", pte.src.read(start, 30))
    _require(magic == b"XH00" and header == 30 and off >= header and off + length <= data
             and data + span == size, "invalid XNNPACK wrapper offsets")
    f = _PteFB(pte.src, start + off, length)
    g = f.root()
    _require(f.src.read(f.start + 4, 4) == b"XN01" and f.string(g, 0) == "0" and not g.keys() & {6, 7},
             "unknown XNNPACK graph version or buffers")
    buffers = []
    for t in f.tables(g, 8):
        offset, n, name = f.scalar(t, 0, "Q"), f.scalar(t, 1, "Q"), f.string(t, 2)
        loc = pte.named[name] if name else (start + data + offset, n)
        _require(n == loc[1] and (name or offset + n <= span), "XNNPACK constant size mismatch or outside data region")
        buffers.append(loc)
        if n:
            pte.stored.setdefault(loc, (n,))
    tensors, ids = [], []
    for i, value in enumerate(f.tables(g, 2)):
        union = f.table(value, 1)
        tensor = f.table(union, 0) if f.scalar(value, 0, "B") == 2 else union
        dims, idx, dtype = f.ints(tensor, 2), f.scalar(tensor, 3), f.scalar(tensor, 0, "h")
        if idx:
            pte.hold(buffers[idx], dims, _XNN_BITS[dtype])
        ids.append(args[f.scalar(tensor, 4)] if f.scalar(tensor, 5) else (start, i))  # an argument, or a value of this graph
        tensors.append((dims, idx, dtype, union, union is not tensor))
    for node in f.tables(g, 1):
        op, params = f.scalar(node, 0, "B"), f.table(node, 1)
        _require(op in _XNN, f"unknown XNNPACK node {op}")
        *reads, out = (f.scalar(params, k) for k in _XNN[op])
        if op == _XNN_LINEAR and tensors[reads[1]][1]:
            (rows, cols), idx, dtype, union, quantized = tensors[reads[1]]
            kind, scales, width = (dtype, f.scalar(union, 1, "B") if quantized else 0), [], 4
            if kind in ((10, 4), (8, 1), (6, 1)):  # INT4 per block, INT4 and INT8 per channel
                q, grouped = f.table(union, 2), kind == (10, 4)
                width, group = 8 if dtype == 6 else 4, f.scalar(q, 2, "i") if grouped else cols
                _require(group > 0 and cols % group == 0, "invalid XNNPACK group size")
                count, scale_idx = rows * (cols // group), f.scalar(q, 4 if grouped else 2)
                scales = [buffers[scale_idx] if scale_idx else f.vector(q, 0, 4)]
                _require(scales[0][1] == count * (2 if grouped and scale_idx else 4), "XNNPACK scale count mismatch")
                form = f"qbint4 group {group}" if grouped else f"qcint{width} per channel"
            elif kind in ((1, 0), (2, 0)):
                width, form = (32, "FP32") if dtype == 1 else (16, "FP16")
            else:
                raise ValueError(f"xnnpack-unknown-packing: datatype {dtype}, quantization {kind[1]}")
            pte.matrix("body", [rows, cols], width, form, buffers[idx], scales, f"XNNFullyConnected at {node[1]}")
        pte.steps.append(([ids[out]], [ids[i] for i in reads if i != 0xffffffff]))


# MLX node: the slots of the tensors it reads, and of the one it writes.
_MLX = {2: ((0,), 1), 4: ((0,), None), 8: ((0,), 1), 9: ((0, 1), 2), 11: ((0, 4), 1), 12: ((0, 1, 2, 5), 3), 13: ((0, 1), 2),
        14: ((), None), 18: ((0,), None), 19: ((0, 1), 2), 27: ((0,), 1), 40: ((0,), 1), 41: ((0,), 1), 45: ((0,), 1),
        51: ((0, 1), 2), 53: ((0, 1, 3), 2), 121: ((0, 1, 2), 3)}
_MLX_LINEAR, _MLX_TAKE, _MLX_DEQUANTIZE = 121, 8, 53


def _mlx_packed(codes, scales, group, bits):
    """(shape, form) of a matrix that MLX keeps as codes and scales; each of the two = (shape, type, where)."""
    (packed, dtype, _), (scale_shape, scale_dtype, _) = codes, scales
    _require(dtype == 28 and scale_dtype in _ET_FLOAT and packed[0] == scale_shape[0] and packed[1] * 32 == scale_shape[1] * group * bits,
             "MLX packed shape, bits and scale groups disagree")
    return [packed[0], scale_shape[1] * group], f"affine uint32 {bits}-bit group {group}" + (f", {_ET_FLOAT[scale_dtype]} scales" if scale_dtype != 6 else "")


def _pte_mlx(pte, payload, args):
    """MLXGraph v1. Tid is an inline uint32 struct, not a table offset."""
    start, size = payload
    magic, data, span = struct.unpack("<4x4sQQ", pte.src.read(start, 24))
    _require(magic == b"MLX0" and data == size and not span, "mlx-delegate-format-unverified: header")
    f = _PteFB(pte.src, start + 24, data - 24)
    g = f.root()
    constants, inputs, outputs, buffers = (f.scalar(g, i) for i in range(1, 5))
    meta = f.tables(g, 14)
    _require(f.string(g, 0) == "1" and len(meta) == constants + inputs + outputs + buffers and inputs + outputs == len(args),
             "unsupported MLX graph version or I/O")
    names = {f.scalar(f.table(t, 1), 0): f.string(t, 0) for t in f.tables(g, 13)}
    tensors = []
    for i, t in enumerate(meta[:constants]):
        loc = pte.named[names[i]]
        tensors.append(([f.scalar(d, 0, "i", -1) for d in f.tables(t, 0)], f.scalar(t, 1, "b"), loc))
        pte.hold(loc, tensors[-1][0], _ET_BITS[tensors[-1][1]])
    # Tensors are numbered constants first, then the arguments, the state and the temporary ones.
    name = lambda i: args[i - constants] if constants <= i < constants + len(args) else (start, i)
    taken = {}      # rows looked up in a constant: {the tensor they went to: (that constant, the step)}
    for ins in f.tables(f.tables(g, 7)[f.scalar(g, 8)], 0):
        op, t = f.scalar(ins, 0, "B"), f.table(ins, 1)
        _require(op in _MLX, f"mlx-delegate-format-unverified: op {op}")
        reads, out = _MLX[op]
        if op == _MLX_LINEAR:
            codes, scales, bits = tensors[f.num(t[1])], tensors[f.num(t[2])], f.scalar(t, 6, "i")
            shape, form = _mlx_packed(codes, scales, f.scalar(t, 5, "i"), bits)
            pte.matrix("body", shape, bits, form, codes[2], [scales[2]], f"QuantizedMatmulNode at {ins[1]}")
        elif op == _MLX_TAKE and f.num(t[0]) < constants and len(tensors[f.num(t[0])][0]) == 2:
            shape, dtype, table = tensors[f.num(t[0])]
            taken[f.num(t[1])] = tensors[f.num(t[0])], len(pte.steps)
            if dtype in _ET_FLOAT:      # a token table inside the graph, not quantized, unless the rows are the scales of one (_MLX_DEQUANTIZE)
                pte.matrix("embedding", shape, _ET_BITS[dtype], _ET_FLOAT[dtype], table, [], f"TakeNode at {ins[1]}")
        elif op == _MLX_DEQUANTIZE:     # a quantized token table: the rows of its codes and those of its scales, made numbers here
            _require(all(f.num(t[k]) in taken for k in (0, 1)), "mlx-delegate-format-unverified: a DequantizeNode of something else than looked-up rows")
            (codes, _), (scales, step) = (taken[f.num(t[k])] for k in (0, 1))
            bits = f.scalar(t, 5, "i")
            shape, form = _mlx_packed(codes, scales, f.scalar(t, 4, "i"), bits)
            pte.rows.pop(step)
            pte.matrix("embedding", shape, bits, form, codes[2], [scales[2]], f"DequantizeNode at {ins[1]}")
        pte.steps.append(([] if out is None else [name(f.num(t[out]))], [name(f.num(t[k])) for k in reads if k in t]))


# The kernels of the known exports, with the argument each changes in place; its last argument is what it returns.
_PTE_KERNELS = {"aten::copy_": 0, "llama::update_cache": 1, **dict.fromkeys(
    ["executorch_prim::add", "executorch_prim::et_view", "llama::custom_sdpa", "llama::gated_delta_rule"] + [
        f"quantized_decomposed::embedding_{k}" for k in ("byte", "4bit")] + [
        f"aten::{k}" for k in ("sym_size", "select_copy", "_local_scalar_dense", "slice_copy", "mean", "unsqueeze_copy",
                               "alias_copy", "cat", "index", "eq", "_to_copy", "slice_scatter", "split_with_sizes_copy", "gt",
                               "log1p", "sum", "where", "copy", "expand_copy", "bitwise_or", "ge", "lt", "full_like", "logical_and", "add",
                               "permute_copy")] + [f"dim_order_ops::{k}" for k in ("_clone_dim_order", "_to_dim_order_copy")])}


def _pte_plan(pte, plan) -> tuple[str, int]:
    """Read the decoder's plan into pte.steps; (the delegate's name, the logits value)."""
    f = pte.fb
    vals = [(f.scalar(v, 0, "B"), f.table(v, 1)) for v in f.tables(plan, 2)]
    shapes, where = {}, {}
    for i, (tag, t) in enumerate(vals):
        if tag == 5:  # KernelTypes.Tensor
            shapes[i], idx = f.ints(t, 2), f.scalar(t, 5)
            _require(9 not in t or not f.scalar(f.table(t, 9), 2, "B"), "pte-external-data-unresolved")
            if idx and 6 not in t:
                where[i] = pte.constants[idx]
                pte.hold(where[i], shapes[i], _ET_BITS[f.scalar(t, 0, "b")])
    lists = {i: [j for j in f.ints(t, 0) if j >= 0] for i, (tag, t) in enumerate(vals) if tag in (10, 11)}  # of tensors
    ops, delegates = [f.string(t, 0) for t in f.tables(plan, 6)], f.tables(plan, 7)
    backends, chains, outputs = {f.string(d, 0) for d in delegates}, f.tables(plan, 5), f.ints(plan, 4)
    _require(len(backends) == len(chains) == len(outputs) == 1, "PTE: more than one delegate kind, chain or output")
    backend = backends.pop()
    reader = {"XnnpackBackend": _pte_xnn, "MLXBackend": _pte_mlx}.get(backend)
    _require(reader, f"unsupported PTE delegate {backend}")
    for ins in f.tables(chains[0], 2):
        kind, call = f.scalar(ins, 0, "B"), f.table(ins, 1)
        idx, args = f.scalar(call, 0, "i"), f.ints(call, 1)
        if kind == 2:  # DelegateCall
            ref = f.table(delegates[idx], 1)
            payload = (pte.segments if f.scalar(ref, 0, "B") else pte.inline)[f.scalar(ref, 1)]
            _require(pte.stored.pop(payload, None), "PTE: a delegate is called twice")
            reader(pte, payload, args)
            continue
        op = ops[idx] if kind == 1 else f"instruction {kind}"
        _require(op in _PTE_KERNELS, f"PTE: {op} is not a kernel of the known exports")
        writes = [*lists.get(args[-1], []), args[-1]]
        reads = [j for i in args[:-1] for j in [i, *lists.get(i, [])] if j not in writes]
        if _PTE_KERNELS[op] is not None:
            writes.append(args[_PTE_KERNELS[op]])
        if op == "aten::copy_" or op == "aten::sym_size":  # the old value goes; only the shape is read
            reads = [i for i in reads if i != args[0]]
        if op.startswith("quantized_decomposed::embedding_"):
            width, codes, scales = 8 if op.endswith("byte") else 4, shapes[args[0]], shapes[args[1]]
            shape = [codes[0], codes[1] * 8 // width]
            _require(scales[0] == shape[0], "PTE: embedding scales do not match its rows")
            form = f"INT{width} per row" if len(scales) == 1 else f"INT{width} group {shape[1] // scales[1]}"
            pte.matrix("embedding", shape, width, form, where[args[0]], [where[args[1]]], f"{op} at {ins[1]}")
        pte.steps.append((writes, reads))
    return backend, outputs[0]


def _rotary_tables(pte, config) -> None:
    """Drop the cosine and sine tables from what is stored: known by position 0, all ones in one and all zeros in the other."""
    c = config.get("text_config") or config
    width = int(c["head_dim"] * (c.get("rope_parameters") or {}).get("partial_rotary_factor", 1))
    first = {loc: pte.src.read(loc[0], 4 * width) for loc, shape in pte.stored.items()
             if len(shape) == 2 and shape[1] == width and loc[1] == 4 * numel(shape)}
    ones, zeros = ([loc for loc, row in first.items() if row == struct.pack("<f", v) * width] for v in (1, 0))
    pair = next(((a, b) for a in ones for b in zeros if pte.stored[a] == pte.stored[b]), None)
    _require(pair, "PTE: no pair of rotary tables")
    for loc in pair:
        del pte.stored[loc]


NO_CONFIG = "no config.json beside the .onnx: its base model is not named"
NO_RECIPE = "no .recipe.json beside the .pte: its exporter, version and base model are not named"


def pte_recipe(name: str) -> str:
    return name.removesuffix(".pte") + ".recipe.json"


def read_pte(src, recipe: dict, config: dict | None = None) -> dict:
    """`recipe`: the file's .recipe.json, which names its exporter and its base model; `config`: that model's config.json."""
    try:
        _known(f"ExecuTorch {recipe['executorch']}")
        _require(recipe["pte_bytes"] == src.size, "the recipe file describes another .pte")
        base = recipe["checkpoint"]
        config = config or repo_json(base["hf_repo"], revision=base["revision"])
        expected = decoder_shapes(config, fused=False, head=True)
        pte = _Pte(src)
        plans = [p for p in pte.fb.tables(pte.program, 1) if pte.fb.count(p, 3)]  # the others only return a constant
        _require(len(plans) == 1, "PTE: no decoder method, or more than one")
        backend, logits = _pte_plan(pte, plans[0])
        text = config.get("text_config") or config
        gemma = text["model_type"] == "gemma4_text"
        if backend == "XnnpackBackend" and not gemma:  # MLX and the Gemma 4 export compute them
            _rotary_tables(pte, config)
        rows = [pte.rows[i] for i in sorted(reaching(pte.steps, [logits]) & pte.rows.keys())]
        if gemma:
            n = recipe["export_args"]["max_seq_len"]
            for loc in [loc for loc, shape in pte.stored.items() if tuple(shape) == (n, n)]:
                del pte.stored[loc]  # which position may look at which: the two kinds of attention
            _head_norms(pte.stored, config)
            for row in rows:
                if tuple(row["shape"]) == (text["vocab_size"], text["hidden_size"]) and row["role"] == "body":
                    row["role"] = "head"  # the logits are capped after it, so it does not write them itself
                elif row["role"] == "embedding" and tuple(row["shape"]) == (text["vocab_size_per_layer_input"], text["hidden_size_per_layer_input"] * text["num_hidden_layers"]):
                    row["role"] = "ple"
        for i, row in pte.rows.items():
            if logits in pte.steps[i][0]:
                row["role"] = "head"
        return close_count(rows, pte.stored, expected, "pte", backend=backend)
    except (IndexError, KeyError, TypeError, struct.error) as e:
        raise ValueError(f"PTE: missing or invalid field or index ({e!r})") from e


# ---------------------------------------------------------------- ONNX (.onnx with its .onnx.data)
# protobuf field numbers of onnx.proto; large byte fields are skipped by their length
# TensorProto.DataType: (name, bits)
ONNX_TYPES = {1: ("FLOAT", 32), 2: ("UINT8", 8), 3: ("INT8", 8), 5: ("INT16", 16), 6: ("INT32", 32), 7: ("INT64", 64), 9: ("BOOL", 8),
              10: ("FLOAT16", 16), 11: ("DOUBLE", 64), 12: ("UINT32", 32), 13: ("UINT64", 64), 16: ("BFLOAT16", 16), 21: ("UINT4", 4), 22: ("INT4", 4)}
ONNX_MAKERS = ("onnxruntime-genai",)
_PASS_ON = ("Cast", "Reshape", "Identity", "Squeeze", "Unsqueeze")  # between the output matrix and the logits
_ROTARY = {"GroupQueryAttention": (7, 8), "RotaryEmbedding": (2, 3)}  # the inputs that hold the cosine and sine tables


def _varint(src, pos: int, end: int) -> tuple[int, int]:
    value = shift = 0
    for b in src.read(pos, min(10, end - pos)):
        pos += 1
        value |= (b & 127) << shift
        if b < 128:
            return value, pos
        shift += 7
    raise ValueError(f"ONNX: a number cut off at {pos}")


def _message(src, pos: int, end: int):
    """(field, value) of one protobuf message; a field of bytes is (begin, end)."""
    while pos < end:
        key, pos = _varint(src, pos, end)
        kind = key & 7
        if kind == 0:
            value, pos = _varint(src, pos, end)
        elif kind in (1, 5):
            value, pos = (pos, pos + (8 if kind == 1 else 4)), pos + (8 if kind == 1 else 4)
        elif kind == 2:
            size, pos = _varint(src, pos, end)
            value, pos = (pos, pos + size), pos + size
        else:
            raise ValueError(f"ONNX: unknown wire type {kind}")
        _require(pos <= end, "ONNX: a field runs past its message")
        yield key >> 3, value


def _text(src, at: tuple) -> str:
    return src.read(at[0], at[1] - at[0]).decode()


def _onnx_tensor(src, at: tuple, data_size) -> dict:
    """Name, shape, type and stored place of one TensorProto; its bytes must be as many as shape and type ask for."""
    t, outside = {"name": "", "shape": [], "type": 0, "where": None}, {}
    for field, v in _message(src, *at):
        if field == 1 and isinstance(v, tuple):  # packed
            pos = v[0]
            while pos < v[1]:
                d, pos = _varint(src, pos, v[1])
                t["shape"].append(d)
        elif field == 1:
            t["shape"].append(v)
        elif field == 2:
            t["type"] = v
        elif field == 8:
            t["name"] = _text(src, v)
        elif field == 9:
            t["where"] = v
        elif field == 13:
            pair = {f: _text(src, x) for f, x in _message(src, *v)}
            outside[pair[1]] = pair.get(2, "")
        elif field in (4, 5, 7, 10, 11):  # numbers written out one by one: small tables only
            t["listed"] = True
    _require(t["type"] in ONNX_TYPES, f"ONNX: {t['name']}: unknown data type {t['type']}")
    t["label"], t["width"] = ONNX_TYPES[t["type"]]
    t["bytes"] = (numel(t["shape"]) * t["width"] + 7) // 8
    if outside:
        location = outside["location"]
        limit = data_size(location) if callable(data_size) else data_size
        begin = int(outside.get("offset") or 0)
        size = int(outside["length"]) if "length" in outside else (limit or 0) - begin
        _require(limit is not None and begin >= 0 and size == t["bytes"] and begin + size <= limit,
                 f"ONNX: {t['name']}: {size} bytes at {begin} of the data file do not hold {t['shape']} at {t['width']} bits")
        t["key"] = ("data", location, begin, size)
    elif t["where"]:
        _require(t["where"][1] - t["where"][0] == t["bytes"],
                 f"ONNX: {t['name']}: {t['where'][1] - t['where'][0]} bytes stored for {t['shape']} at {t['width']} bits")
        t["key"] = ("file", *t["where"])
    else:
        _require(t.get("listed") or not t["bytes"], f"ONNX: {t['name']}: no bytes stored")
        t["key"] = ("listed", *at)
    return t


def _onnx_node(src, at: tuple, data_size) -> dict:
    n = {"in": [], "out": [], "op": "", "name": "", "set": {}, "held": []}
    for field, v in _message(src, *at):
        if field in (1, 2):
            n["in" if field == 1 else "out"].append(_text(src, v))
        elif field == 3:
            n["name"] = _text(src, v)
        elif field == 4:
            n["op"] = _text(src, v)
        elif field == 5:
            a, loose = {}, 0
            for f, x in _message(src, *v):
                if f == 1:
                    name = _text(src, x)
                elif f == 3:
                    a["i"] = x
                elif f in (5, 10):  # one constant, or a list of them
                    n["held"].append(_onnx_tensor(src, x, data_size))
                elif f in (6, 11):
                    raise ValueError(f"ONNX: {n['op']} holds a graph of its own: this form is not read")
                elif f in (22, 23):
                    raise ValueError("ONNX: sparse weights: this form is not read")
                else:  # numbers or bytes written into the node
                    loose += x[1] - x[0] if isinstance(x, tuple) else 1
            _require(loose < MIN_WEIGHTS // 2, f"ONNX: {n['op']} holds {loose} bytes of its own: this form is not read")
            n["set"][name] = a.get("i")
    return n


def _onnx_blocks(n: dict, table: dict, scales: dict, zeros: dict | None, rows: int, cols: int) -> tuple[int, int, str]:
    """(width, stored bits, words) of one matrix in blocks: codes, scales and zero points have to fit its rows, columns and block."""
    width, block = n["set"].get("bits") or 4, n["set"]["block_size"]
    blocks = -(-cols // block)
    packed = table["bytes"] * 8 / width
    _require(width in (2, 4, 8) and packed in (rows * blocks * block, rows * cols),
             f"ONNX: {table['name']}: {table['bytes']} bytes do not hold {rows} x {cols} at {width} bits in blocks of {block}")
    _require(numel(scales["shape"]) == rows * blocks, f"ONNX: {table['name']}: {scales['shape']} scales for {rows} x {blocks} blocks")
    if zeros:
        _require(zeros["bytes"] in (rows * -(-blocks * width // 8), -(-rows * blocks * width // 8), rows * blocks),
                 f"ONNX: {table['name']}: {zeros['bytes']} bytes of zero points for {rows} x {blocks} blocks")
    form = f"INT{width} block {block}, {'zero points' if zeros else 'symmetric'}, {scales['label']} scales"
    return width, 8 * (table["bytes"] + scales["bytes"] + (zeros["bytes"] if zeros else 0)), form


def read_onnx(src, config: dict | None, data_size=None) -> dict | None:
    """data_size is a size or a lookup by external location. With no config only inspect the graph's storage."""
    try:
        maker, graph = "", None
        for field, v in _message(src, 0, src.size):
            if field == 2:
                maker = _text(src, v)
            elif field == 7:
                graph = v
            elif field in (20, 25):
                raise ValueError("ONNX: functions or a training graph beside the graph: this form is not read")
        _require(graph, "ONNX: no graph in the file")
        if config is not None:
            _require(maker in ONNX_MAKERS, f"ONNX: made by {maker or 'an unnamed program'}: only files of {', '.join(ONNX_MAKERS)} are read")
        nodes, tensors, outputs = [], {}, []
        for field, v in _message(src, *graph):
            if field == 1:
                nodes.append(_onnx_node(src, v, data_size))
            elif field == 5:
                t = _onnx_tensor(src, v, data_size)
                tensors[t["name"]] = t
            elif field == 12:
                outputs += [_text(src, x) for f, x in _message(src, *v) if f == 1]
            elif field == 15:
                raise ValueError("ONNX: sparse weights: this form is not read")
        if config is None:
            return
        _require("logits" in outputs, "ONNX: no output named logits")
        stored = {t["key"]: tuple(t["shape"]) for t in tensors.values()}
        stored.update({t["key"]: tuple(t["shape"]) for n in nodes for t in n["held"]})
        rotary = {tensors[n["in"][i]]["key"] for n in nodes for i in _ROTARY.get(n["op"], ()) if len(n["in"]) > i and n["in"][i] in tensors}
        steps = [(n["out"], n["in"]) for n in nodes]
        for n in nodes:  # one table for the embedding and the output head: the head reads it in another shape
            if n["op"] == "Reshape" and n["in"][0] in tensors:
                tensors[n["out"][0]] = tensors[n["in"][0]]
        rows, last = {}, {"logits"}
        for i in sorted(reaching(steps, ["logits"]), reverse=True):
            n = nodes[i]
            at_the_end = bool(last.intersection(n["out"]))
            if at_the_end and n["op"] in _PASS_ON:
                last.add(n["in"][0])
            held = [tensors.get(x) for x in n["in"]]
            if n["op"] == "MatMulNBits":
                table, scales, zeros = held[1], held[2], held[3] if len(held) > 3 else None
                shape = (n["set"]["N"], n["set"]["K"])
            elif n["op"] == "GatherBlockQuantized":
                table, scales, zeros = held[0], held[2], held[3] if len(held) > 3 else None
                rows_of, width = table["shape"][0], n["set"].get("bits") or 4  # its columns may stand in blocks, as the output head reads them
                shape = (rows_of, table["bytes"] * 8 // (width * rows_of))
                _require(not n["set"].get("gather_axis"), f"ONNX: {table['name']}: not a table of rows")
            elif n["op"] in ("MatMul", "Gemm", "Gather") and any(t and len(t["shape"]) == 2 and numel(t["shape"]) >= MIN_WEIGHTS for t in held[:2]):
                table = next(t for t in held[:2] if t and len(t["shape"]) == 2)
                shape = tuple(table["shape"]) if n["op"] == "Gather" else tuple(table["shape"][::-1])  # stored as inputs x outputs
                rows[i] = dict(role="embedding" if n["op"] == "Gather" else "head" if at_the_end else "body", shape=shape, width=table["width"],
                               form=table["label"], storage=[table["key"]], bits=8 * table["bytes"], evidence=n["name"])
                continue
            else:
                continue
            _require(table and scales and (zeros or len(n["in"]) < 4 or not n["in"][3]), f"ONNX: {n['name']}: its weights are not stored in the file")
            width, bits, form = _onnx_blocks(n, table, scales, zeros, *shape)
            rows[i] = dict(role="embedding" if n["op"] != "MatMulNBits" else "head" if at_the_end else "body", shape=shape, width=width, form=form,
                           storage=[t["key"] for t in (table, scales, zeros) if t], bits=bits, evidence=n["name"])
        half = (config.get("text_config") or config)["head_dim"] // 2
        for key in rotary:
            _require(len(stored[key]) == 2 and stored[key][1] == half, f"ONNX: a rotary table of the shape {stored[key]}")
            del stored[key]
        found, rows, tables = [rows[i] for i in sorted(rows)], [], {}
        for r in found:  # a table counts once, whoever reads it: a look-up, a second one, the output head
            table = tables.setdefault((*r["storage"], r["width"], r["form"]), r)
            if table is r or r["role"] == "body" or not table["role"].startswith("embedding"):
                rows.append(r)
            elif r["role"] == "head":
                table["role"] = "embedding and head"
        own = any(r["role"] == "head" for r in rows)
        # Whether one table serves both is read here from the graph: the config.json of a quantized folder can say "not tied" of one that is.
        return close_count(rows, stored, decoder_shapes({**config, "tie_word_embeddings": not own}, fused=False, head=own), "onnx")
    except (IndexError, KeyError, TypeError, UnicodeDecodeError, struct.error) as e:
        raise ValueError(f"ONNX: missing or invalid field or index ({e!r})") from e


# ---------------------------------------------------------------- Core AI source assets
def _bytecode():
    """The reader of a Core AI program, from the folder of this file."""
    if __package__:
        from . import coreai_bytecode
    else:
        import coreai_bytecode
    return coreai_bytecode


def coreai_graph(metadata):
    """The graph named by the bundle, even when other assets contain a main.mlirb too."""
    assets = metadata.get("assets") if isinstance(metadata, dict) else None
    main = assets.get("main") if isinstance(assets, dict) else None
    _require(isinstance(main, str) and main.endswith(".aimodel") and not Path(main).is_absolute()
             and ".." not in Path(main).parts, "Core AI: metadata.json needs a relative assets.main .aimodel")
    return (Path(main) / "main.mlirb").as_posix()


def _coreai_asset(path):
    """(the source asset, the base model its bundle names, the file with the per-layer embeddings or None)"""
    base = per_layer = None
    if path.suffix in (".aimodel", ".aimodelc"):
        asset = path
    else:
        manifests = [path / "metadata.json"] if (path / "metadata.json").is_file() else list(path.glob("*/metadata.json"))
        _require(len(manifests) == 1, "Core AI: missing or ambiguous bundle manifest")
        meta = json.loads(manifests[0].read_text())
        _require(set(meta["assets"]) == {"main"} and set(meta.get("auxiliary_assets") or ()) <= {"per_layer_embeddings"}, "Core AI: unresolved extra assets")
        main = meta["assets"]["main"]
        _require(Path(main).name == main, "Core AI: invalid main asset path")
        asset, base = manifests[0].parent / main, (meta.get("source") or {}).get("hf_model_id")
        beside = (meta.get("auxiliary_assets") or {}).get("per_layer_embeddings")
        if beside:
            _require(Path(beside).name == beside and (asset.parent / beside).is_file(), "Core AI: no file with the per-layer embeddings")
            per_layer = asset.parent / beside
    _require(asset.suffix != ".aimodelc", "coreai-compiled-opaque: compiled main asset")
    source = asset / "main.mlirb"
    _require(asset.suffix == ".aimodel" and source.is_file(), "Core AI: missing source asset")
    digest = asset / "main.hash"
    if digest.exists():
        found = hashlib.sha256()        # hashlib.file_digest is new in Python 3.11
        with source.open("rb") as f:
            for block in iter(lambda: f.read(1 << 22), b""):
                found.update(block)
        _require(found.digest() == digest.read_bytes(), "Core AI: main.hash mismatch")
    return asset, base, per_layer


def _per_layer_table(path: Path) -> dict:
    """The one table of a safetensors file beside a Core AI asset."""
    with local_files([path]) as (f,):
        n = struct.unpack("<Q", f.read(0, 8))[0]
        head = {k: v for k, v in json.loads(f.read(8, n)).items() if k != "__metadata__"}
        _require(len(head) == 1, "Core AI: the per-layer embeddings are not one table")
        t = next(iter(head.values()))
        begin, end = t["data_offsets"]
        width = ST_BITS[t["dtype"]]
        _require(begin == 0 and end == numel(t["shape"]) * width // 8 and f.size == 8 + n + end, "Core AI: the per-layer embeddings do not fill their file")
    return dict(role="ple", shape=tuple(t["shape"]), width=width, storage=[path.name], bits=8 * end, form=f"INT{width} one scale")


def _coreai_static(graphs: list, stored: dict, config: dict, dtypes: dict, per_layer: Path | None) -> dict:
    """The static form for the Neural Engine: one graph for every length and chunk. The body's matrices are codes with small tables of
    values (lut_to_dense); `load_embeddings` hands the vocabulary table, INT8 with one scale, to the graphs that look up tokens and to
    those that write the logits."""
    from_table = [c for g in graphs if g.name == "load_embeddings" for c in g.constants.values()]
    _require(len(from_table) == 1 and len(from_table[0].shape) == 3, "Core AI: load_embeddings does not hold one table")
    table = from_table[0]
    whole = {tuple(d for d in table.shape if d != 1)}  # vocabulary x hidden
    found = []
    for g in [g for g in graphs if g.name.startswith(("extend", "prompt"))]:
        made = {v: op for op in g.ops for v in op.results}
        live = [g.ops[i] for i in sorted(reaching([(op.results, op.operands) for op in g.ops[:-1]], g.ops[-1].operands))]
        rows, tables, used = [], 0, collections.defaultdict(set)
        for op in live:
            for i, v in enumerate(op.operands):
                used[v].add((op.name, i))
        for op in live:
            uses = set().union(*(used[v] for v in op.results))
            if op.name == "primitive.lut_to_dense_v1":
                codes, values = (g.constants[v] for v in op.operands[:2])
                width, (n, cols, *ones) = dtypes[codes.dtype], codes.shape
                groups = values.shape[0]
                _require(set(ones) == {1} and codes.bytes * 8 == n * cols * width and values.shape[-2:] == (2 ** width, 1)
                         and numel(values.shape) == groups * 2 ** width and n % groups == 0, "Core AI: the lookup tables do not match their matrix")
                _require(uses == {("primitive.conv2d_v1", 1)}, f"Core AI: a matrix with lookup tables used by {sorted(uses)}")
                rows.append(dict(role="body", shape=(n, cols), width=width, storage=[codes.key, values.key], bits=8 * (codes.bytes + values.bytes),
                                 form=f"UINT{width} codes, one table of {2 ** width} for " + (f"{n // groups} outputs" if groups > 1 else "the matrix")))
            elif op.name == "primitive.conv2d_v1" and op.operands[1] in g.constants:
                c = g.constants[op.operands[1]]
                n, cols, *ones = c.shape
                _require(set(ones) == {1}, "Core AI: a convolution that is not a matrix product")
                rows.append(dict(role="body", shape=(n, cols), width=dtypes[c.dtype], storage=[c.key], bits=8 * c.bytes, form=f"FLOAT{dtypes[c.dtype]}"))
            elif op.name == "primitive.blockwise_shift_scale_v2" and op.operands[0] in made:  # else the tokens' per-layer values, given to the graph
                source = made.get(op.operands[0])
                _require(source.name.endswith(".copy_discarding_constraints_v1") and source.operands[0] not in made
                         and {n.split(".")[-1] for n, _ in uses} == {"broadcasting_batch_matmul_v1"}, "Core AI: a scaled table that is not the vocabulary's")
                tables += 1
        found.append((g.name, tables, sorted(rows, key=lambda r: r["storage"])))
    heads = [f for f in found if f[0].startswith("extend")]
    _require(heads and all(t == 1 for _, t, _ in heads) and all(r == heads[0][2] for _, _, r in heads), "Core AI: the graphs that write logits differ in their weights")
    first = {r["storage"][0] for r in heads[0][2]}
    _require(all(r["storage"][0] in first for _, _, rows in found for r in rows), "Core AI: a graph that reads the prompt has weights of its own")
    width = dtypes[table.dtype]
    embedding = dict(role="embedding and head", shape=next(iter(whole)), width=width, storage=[table.key], bits=8 * table.bytes, form=f"INT{width} one scale")
    text = config.get("text_config") or config
    widths = {text["head_dim"], text.get("global_head_dim") or text["head_dim"]}
    for g in graphs:
        for op in g.ops:
            if op.name == "dataflow.invoke_v1":  # the cosine and sine tables: positions x head width, handed to a look-up
                for c in (g.constants.get(v) for v in op.operands):
                    if c and len(c.shape) == 2 and c.shape[1] in widths:
                        stored.pop(c.key, None)
    for g in graphs:  # written into the graph: the zeros of a chunk of prompt, and the masks of the attention
        for c in g.constants.values():
            if isinstance(c.key, tuple) and (g.name.startswith("gather_embeddings") or len(c.shape) == 4 and c.shape[:2] == (1, 1)):
                stored.pop(c.key, None)
    _head_norms(stored, config)
    beside = [_per_layer_table(per_layer)] if per_layer else []
    return close_count([embedding, *heads[0][2], *beside], stored, decoder_shapes(config, fused=False, head=False), "coreai")


def read_coreai(path: str | Path, config: dict | None = None) -> dict:
    """`config`: the base model's config.json; the bundle's manifest names the model. An output head stored on its own is refused:
    it is not told from the body's matrices, so only a model whose head is its embedding table is read."""
    coreai_bytecode = _bytecode()
    try:
        asset, base, per_layer = _coreai_asset(Path(path))
        _known(json.loads((asset / "metadata.json").read_text())["producer"])
        _require(config or base, "Core AI: the bundle names no base model")
        expected = decoder_shapes(config or repo_json(base), fused=True, head=False)
        graphs, resources = coreai_bytecode.read(asset / "main.mlirb")
        stored = {name: (size,) for name, size in resources.items()}
        if any(g.name == "load_embeddings" for g in graphs):
            stored.update({c.key: c.shape for g in graphs for c in [*g.constants.values(), *g.nested]})
            return _coreai_static(graphs, stored, config or repo_json(base), coreai_bytecode.DTYPES, per_layer)
        _require(not per_layer, "Core AI: per-layer embeddings beside a graph with states")
        quantized = {}  # the codes of a matrix: every constant used with them, in any graph
        for g in graphs:
            stored.update({c.key: c.shape for c in [*g.constants.values(), *g.nested]})
            for op in g.ops:
                if op.name == "primitive.blockwise_shift_scale_v2":
                    parts = [g.constants[v].key for v in op.operands]
                    quantized.setdefault(parts[0], set()).update(parts)
        mains = [g for g in graphs if g.name == "main"]
        _require(len(mains) == 1, "Core AI: no main graph, or more than one")
        ops, constants = mains[0].ops, mains[0].constants
        steps = [(op.results, () if op.name == "primitive.get_shape_v2" else op.operands) for op in ops[:-1]]  # only the shape is read
        live = [ops[i] for i in sorted(reaching(steps, ops[-1].operands))]
        rows = []
        for op in live:
            if op.name != "primitive.blockwise_shift_scale_v2":
                continue
            codes, scales, *offsets = (constants[v] for v in op.operands)
            width, (n, cols) = coreai_bytecode.DTYPES[codes.dtype], codes.shape
            _require(codes.bytes * 8 == n * cols * width and scales.shape[0] == n and cols % scales.shape[1] == 0,
                     "Core AI: the scales do not match their matrix")
            uses = {o.name for o in live if op.results[0] in o.operands}
            role = {("primitive.transpose_v1",): "body", ("primitive.gather_nd_v1",): "embedding",
                    ("primitive.gather_nd_v1", "primitive.transpose_v1"): "embedding and head"}.get(tuple(sorted(uses)), "unknown")
            rows.append(dict(role=role, shape=codes.shape, width=width, form=f"INT{width} group {cols // scales.shape[1]}",
                             storage=[codes.key, scales.key], bits=8 * sum(c.bytes for c in (codes, scales, *offsets))))
        # The offsets are shared by matrices of one shape: they belong to those in use, and count for each.
        for row in rows:
            for key in quantized[row["storage"][0]]:
                if isinstance(key, tuple):  # bytes in the graph; a resource stays on the list
                    stored.pop(key, None)
        return close_count(rows, stored, expected, "coreai")
    except urllib.error.URLError:
        raise  # the Hub, not the bundle
    except (AttributeError, IndexError, KeyError, OSError, TypeError) as e:
        raise ValueError(f"Core AI: missing or invalid field or operand ({e!r})") from e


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


def read_ortgenai(path: str | Path, config: dict | None = None) -> dict:
    """Read the decoder in a GenAI folder. Large exports keep tensor bytes outside the protobuf."""
    path = Path(path)
    graph = path / "model.onnx" if path.is_dir() else path
    beside, data = graph.with_name("config.json"), graph.with_name(graph.name + ".data")
    _require(config or beside.is_file(), NO_CONFIG)
    with local_files([graph]) as (src,):
        return read_onnx(src, config or json.loads(beside.read_text()), data.stat().st_size if data.exists() else None)


def read_model(ref: str, revision: str = "main", config: dict | None = None) -> dict:
    """`ref`: a local file, GenAI or MLX folder, Core AI bundle, or ORG/REPO[/FILE] on the Hub. `config`: the config.json of the base
    model of a local .pte or Core AI bundle, where the caller has it; else it comes from the Hub."""
    path = Path(ref).expanduser()
    if path.exists():
        if (path / "model.onnx").is_file() or path.suffix == ".onnx":
            return {"ref": ref, **read_ortgenai(path, config)}
        if path.is_dir():
            if path.suffix in (".aimodel", ".aimodelc") or (not (path / "config.json").exists() and
                    ((path / "metadata.json").is_file() or any(path.glob("*/metadata.json")))):
                return {"ref": ref, **read_coreai(path, config)}
            index = path / MLX_INDEX
            with local_files(path / n for n in mlx_shards([p.name for p in path.iterdir()])) as shards:
                return {"ref": ref, **read_mlx(json.loads((path / "config.json").read_text()), shards,
                                               json.loads(index.read_text()) if index.exists() else None)}
        if path.suffix == ".pte":
            recipe, src = path.with_name(pte_recipe(path.name)), LocalFile(path)
            with src.fh:
                _require(recipe.is_file(), NO_RECIPE)
                return {"ref": ref, **read_pte(src, json.loads(recipe.read_text()), config)}
        if path.suffix == ".gguf":
            names = shard_names(path.name, [p.name for p in path.parent.iterdir()])
            with local_files(path.parent / n for n in names) as shards:
                return {"ref": ref, **read_gguf(shards)}
        with local_files([path]) as (file,):
            return {"ref": ref, **read_litertlm(file)}
    return read_remote(ref, revision)


def read_remote(ref: str, revision: str) -> dict:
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
            _require(pte_recipe(name) in files, NO_RECIPE)
            weights, out = [name], read_pte(opened(name), repo_json(repo, pte_recipe(name), commit))
        elif name.endswith(".onnx"):
            beside, data = name.rpartition("/")[0] + "/config.json", name + ".data"
            beside = beside if beside in files else "config.json"
            _require(beside in files, NO_CONFIG)
            weights = [n for n in (name, data) if n in files]
            out = read_onnx(opened(name), repo_json(repo, beside, commit), files[data]["size"] if data in files else None)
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


def size_class(model: dict) -> int:
    """The size a file is sold as, by the width of the middle one of its body's weights: 4 for 4 bits or fewer, else that width. A file with 69 % of
    its body in 4 bits and 31 % in 8 is a 4-bit file, one with 60 % in 2 bits too."""
    share = 0
    for width, part in sorted(((int(w), p) for w, p in model["groups"]["body"]["widths"].items())):
        share += part
        if share >= .5:
            break
    return max(4, width)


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


UNREADABLE = (ValueError, KeyError, TypeError, IndexError, struct.error)  # what a file in a form not known here raises


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("refs", nargs="+")
    ap.add_argument("--revision", default="main")
    ap.add_argument("--compare", action="store_true", help="compare every file with the first; exit 1 when one differs")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    models = []
    for ref in a.refs:
        try:
            models.append(read_model(ref, a.revision))
        except (*UNREADABLE, OSError) as e:  # OSError: the Hub's HTTPError, the network, a local file that cannot be opened
            print(f"{ref}: not read: {e if isinstance(e, ValueError) else f'{type(e).__name__}: {e}'}", file=sys.stderr)
            return 2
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

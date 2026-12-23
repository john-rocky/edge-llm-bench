#!/usr/bin/env python3
"""Read how long a context a .litertlm file can hold, from the file itself, never from its card or name.

    python3 scripts/litertlm_context.py litert-community/Qwen3-1.7B/Qwen3-1.7B_dynamic_wi4b32_afp32.litertlm
    python3 scripts/litertlm_context.py /local/path/model.litertlm
    python3 scripts/litertlm_context.py --sets                # every LiteRT-LM file of a complete same-bits set
    python3 scripts/litertlm_context.py --need 8448 REF ...   # exit 1 when a file cannot hold that many tokens

Hub files are read by HTTP range requests (scripts/model_bits.py), without a full download. Per file:

    limit      the most tokens (prompt and answer together) the file can be asked to hold
    form       fixed: the cache has the length it was exported with, whatever --max_num_tokens asks for
               sized at load: the length is a prime placeholder (32771) or an open dimension, and LiteRT-LM
               puts --max_num_tokens there (magic_number_configs_helper.cc: a prime of 11 or more)
    default    the file's own max_num_tokens, used when the command names no length
    prefill    the prompt lengths its prefill signatures take; a longer prompt runs as several of them
    kv         the bytes one token of context takes at the types the file states (a GPU may store it narrower)
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import model_bits as mb  # noqa: E402

LLM_METADATA = 5  # AnySectionDataType.LlmMetadataProto
MAX_NUM_TOKENS = 5  # field number in runtime/proto/llm_metadata.proto
TYPE_BYTES = {0: 4, 1: 2, 2: 4, 3: 1, 4: 8, 6: 1, 7: 2, 9: 1, 17: 0.5}  # TFLite TensorType
KV = ("kv_cache_k", "kv_cache_v", "kv_cache_c", "kv_cache_r", "kv_cache_s")


def prime(n: int) -> bool:
    """LiteRT-LM's own test of a placeholder length (IsMagicNumber)."""
    return n >= 11 and n % 2 == 1 and all(n % i for i in range(3, int(n ** 0.5) + 1, 2))


def varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        b = data[at]
        value |= (b & 0x7F) << shift
        at, shift = at + 1, shift + 7
        if b < 0x80:
            return value, at


def metadata_tokens(data: bytes) -> int | None:
    """max_num_tokens of a serialized LlmMetadata; None when the file does not state it."""
    at, found = 0, None
    while at < len(data):
        key, at = varint(data, at)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, at = varint(data, at)
            if field == MAX_NUM_TOKENS:
                found = value
        elif wire == 1:
            at += 8
        elif wire == 5:
            at += 4
        elif wire == 2:
            size, at = varint(data, at)
            at += size
        else:
            raise ValueError(f"wire type {wire} in the metadata")
    return found


def signatures(src, begin: int, end: int) -> list[dict]:
    fb = mb.FlatBuffer(src, begin, end)
    model = fb.root()
    graphs = fb.tables(model, 2)
    out = []
    for sig in fb.tables(model, 7):
        tensors = fb.tables(graphs[fb.scalar(sig, 4)], 0)
        inputs = {}
        for m in fb.tables(sig, 0):
            t = tensors[fb.scalar(m, 1)]
            inputs[fb.string(m, 0)] = {"shape": fb.ints(t, 0), "open": fb.ints(t, 7), "type": fb.scalar(t, 1, "b")}
        out.append({"key": fb.string(sig, 2), "inputs": inputs})
    return out


def read(src) -> dict:
    default, sigs = None, []
    for s in mb.litertlm_sections(src):
        if s["kind"] == LLM_METADATA:
            default = metadata_tokens(src.read(s["begin"], s["end"] - s["begin"]))
        elif src.read(s["begin"] + 4, 4) == b"TFL3" and "prefill_decode" in s["items"].get("model_type", "").lower():
            sigs = signatures(src, s["begin"], s["end"])
    decode = next((s for s in sigs if s["key"].startswith("decode")), None)
    if decode is None:
        raise ValueError("no decode signature: this form is not read")
    masks = {n: i for n, i in decode["inputs"].items() if "mask" in n}
    lengths = collections.Counter(i["shape"][-1] for i in masks.values() if i["shape"])
    open_mask = any(i["open"] and i["open"][-1] < 0 for i in masks.values())
    prefill = {}
    for s in sigs:
        if s["key"].startswith("prefill"):
            prefill[s["key"]] = next((i["shape"][-1] for n, i in s["inputs"].items() if "pos" in n and i["shape"]), None)
    kv = {n: i for n, i in decode["inputs"].items() if n.startswith("kv_cache") or "cache" in n}
    return {"default": default, "mask": dict(lengths), "open_mask": open_mask, "prefill": prefill,
            "kv": [[n, i["shape"], i["open"], i["type"]] for n, i in sorted(kv.items())],
            "inputs": sorted(decode["inputs"])}


def summary(raw: dict) -> dict:
    kv_shapes = collections.Counter()
    for name, shape, opened, kind in raw["kv"]:
        kv_shapes[(tuple(shape), tuple(opened), kind)] += 1
    # the context length is the mask's; a file with several masks (a sliding window) holds the longest
    length = max(raw["mask"]) if raw["mask"] else 0
    opened = raw["open_mask"] or any(-1 in o for _, _, o, _ in raw["kv"])
    if not length and not opened:
        length = max((d for _, s, _, _ in raw["kv"] for d in s), default=0)
    sized = opened or prime(length)
    per_token = 0.0
    for name, shape, o, kind in raw["kv"]:
        if length and length in shape:
            per_token += mb.numel(shape) / length * TYPE_BYTES.get(kind, 4)
        elif -1 in o:
            n = 1
            for d, q in zip(shape, o):
                n *= 1 if q < 0 else d
            per_token += n * TYPE_BYTES.get(kind, 4)
    return {"limit": None if opened else length - 1 if prime(length) else length,
            "form": "sized at load" if sized else "fixed", "default": raw["default"],
            "prefill": sorted(v for v in raw["prefill"].values() if v), "kv_bytes_per_token": round(per_token),
            "kv_shapes": [[list(s), list(o), k, n] for (s, o, k), n in kv_shapes.items()], "masks": raw["mask"]}


def open_ref(ref: str):
    if Path(ref).is_file():
        return mb.LocalFile(ref), "local"
    org, repo, name = ref.split("/", 2)
    commit, files = mb.hub_files(f"{org}/{repo}")
    if name not in files:
        raise FileNotFoundError(ref)
    return mb.HubFile(f"{org}/{repo}", name, commit, files[name]["size"]), commit


def one(ref: str) -> dict:
    try:
        src, commit = open_ref(ref)
        return {"file": ref, "revision": commit, **summary(read(src))}
    except (ValueError, struct.error, IndexError, FileNotFoundError, OSError) as e:
        return {"file": ref, "error": f"{type(e).__name__}: {e}"}


def set_files() -> list[str]:
    out = []
    for m in json.loads((HERE.parent / "models/tracked-models.json").read_text())["models"]:
        for runtimes in m["sets"].values():
            if all(isinstance(v, list) for v in runtimes.values()):
                out += [f for f in runtimes["litert-lm"] if f not in out]
    return out


def line(r: dict, as_json: bool) -> str:
    if as_json:
        return json.dumps(r)
    if "error" in r:
        return f"{r['file']}\tnot read: {r['error']}"
    limit = "as asked" if r["limit"] is None else r["limit"]
    return (f"{r['file']}\t{limit}\t{r['form']}\tdefault {r['default']}\tprefill {r['prefill']}\t"
            f"kv {r['kv_bytes_per_token']} B/token")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("refs", nargs="*")
    ap.add_argument("--sets", action="store_true", help="every LiteRT-LM file of a complete same-bits set")
    ap.add_argument("--need", type=int, help="tokens the file must hold; exit 1 when one does not")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    refs = a.refs + (set_files() if a.sets else [])
    if not refs:
        ap.error("name a file, or --sets")
    bad = 0
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for r in pool.map(one, refs):
            print(line(r, a.json), flush=True)
            short = a.need and r.get("limit") is not None and r["limit"] < a.need
            bad += bool("error" in r or short)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

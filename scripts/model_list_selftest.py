#!/usr/bin/env python3
"""Selftest of scripts/model_bits.py, model_files.py and model_list.py: no network, no model, no device.

Small GGUF and safetensors files with known bits are written to a temporary folder and read back; the set rule, the
name rule and the list's checks are run on cases made to fail. Exit 1 on the first wrong answer.
"""
from __future__ import annotations

import copy
import json
import struct
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_bits as mb  # noqa: E402
import model_files as mf  # noqa: E402
import model_list as ml  # noqa: E402


def eq(got, want, what: str) -> None:
    if got != want:
        sys.exit(f"FAIL {what}: got {got!r}, want {want!r}")
    print(f"ok   {what}")


def gguf(path: Path, tensors: list[tuple[str, list[int], int]]) -> None:
    def s(t: str) -> bytes:
        return struct.pack("<Q", len(t)) + t.encode()

    kv = [s("general.architecture") + struct.pack("<I", 8) + s("toy"),
          s("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 2) + s("a") + s("b"),
          s("tokenizer.ggml.scores") + struct.pack("<IIQ", 9, 6, 2) + struct.pack("<2f", 0, 1)]
    body = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(kv)) + b"".join(kv)
    for name, shape, kind in tensors:
        body += s(name) + struct.pack("<I", len(shape)) + struct.pack(f"<{len(shape)}Q", *shape)
        body += struct.pack("<IQ", kind, 0)
    path.write_bytes(body)


def mlx(folder: Path, bits: int, group: int, overrides: dict[str, int], config_bits: int | None = None) -> None:
    folder.mkdir()
    tensors = {}
    for module, shape in (("model.embed_tokens", (1024, 512)), ("model.layers.0.mlp.up_proj", (2048, 512)),
                          ("vision_tower.proj", (2048, 512))):
        b = overrides.get(module, bits)
        tensors[module + ".weight"] = {"dtype": "U32", "shape": [shape[0], shape[1] * b // 32], "data_offsets": [0, 0]}
        for extra in (".scales", ".biases"):
            tensors[module + extra] = {"dtype": "F16", "shape": [shape[0], shape[1] // group], "data_offsets": [0, 0]}
    head = json.dumps(tensors).encode()
    (folder / "model.safetensors").write_bytes(struct.pack("<Q", len(head)) + head)
    quant = {"bits": config_bits or bits, "group_size": group,
             **{m: {"bits": b, "group_size": group} for m, b in overrides.items()}}
    (folder / "config.json").write_text(json.dumps({"model_type": "toy", "quantization": quant}))


def main() -> int:
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        q4, q6, q8, f32 = 2, 14, 8, 0
        gguf(tmp / "pure.gguf", [("token_embd.weight", [512, 1024], q4), ("blk.0.ffn_up.weight", [512, 2048], q4),
                                 ("blk.0.attn_norm.weight", [512], f32)])
        gguf(tmp / "named-Q4_0.gguf", [("token_embd.weight", [512, 1024], q6), ("blk.0.ffn_up.weight", [512, 2048], q4)])
        gguf(tmp / "q8.gguf", [("token_embd.weight", [512, 1024], q8), ("output.weight", [512, 1024], q8),
                               ("blk.0.ffn_up.weight", [512, 2048], q8)])
        mlx(tmp / "m4", 4, 64, {})
        mlx(tmp / "m4mixed", 4, 64, {"model.layers.0.mlp.up_proj": 8})
        mlx(tmp / "mlies", 4, 64, {}, config_bits=8)
        pure, named, full8, m4, mixed = (mb.read_model(str(tmp / n)) for n in
                                         ("pure.gguf", "named-Q4_0.gguf", "q8.gguf", "m4", "m4mixed"))
        eq((pure["bpw"], pure["tied_head"]), (4.5, True), "GGUF Q4_0: 4.5 bits with scales, tied head")
        eq(full8["groups"]["head"]["bpw"], 8.5, "GGUF Q8_0 output tensor is the head")
        eq(m4["bpw"], 4.5, "MLX 4-bit group 64: 4.5 bits with scales and biases")
        eq(m4["groups"]["body"]["weights"], 2048 * 512, "a vision tensor is not counted")
        eq([mf.set_of(x) for x in (pure, named, full8, m4, mixed)], ["w4", None, "w8", "w4", None],
           "the set comes from the stored bits, not from the file name or the config's one number")
        eq(mb.differences(pure, m4), [], "pure Q4_0 and MLX 4-bit are the same bits")
        eq(mb.differences(named, m4), ["head 6 vs 4", "embedding 6 vs 4"], "a Q4_0 file with a 6-bit embedding is not")
        try:
            mb.read_model(str(tmp / "mlies"))
        except ValueError as e:
            eq("bits stored" in str(e), True, "a config that disagrees with the tensors stops the read")
        else:
            sys.exit("FAIL a config that disagrees with the tensors was read")
    eq(mb.shard_names("m-00001-of-00002.gguf", ["m-00001-of-00002.gguf", "m-00002-of-00002.gguf", "n-00001-of-00002.gguf"]),
       ["m-00001-of-00002.gguf", "m-00002-of-00002.gguf"], "the shards of a split GGUF")

    base = "Qwen/Qwen3.5-2B"
    eq([mf.same_model(r, base, r"[-_]gguf$") for r in
        ("unsloth/Qwen3.5-2B-GGUF", "bartowski/Qwen_Qwen3.5-2B-GGUF", "turintech/Qwen3.5-2B-Artemis-GGUF",
         "unsloth/Qwen3.5-2B-MTP-GGUF")], [True, True, False, False], "a derivative's repo is not the model's")

    d = ml.load()
    eq(ml.check(d), [], "the committed list passes its check")
    if d["models"]:
        with_file = next(i for i, m in enumerate(d["models"]) if m["files"])

        def broken(edit) -> bool:
            c = copy.deepcopy(d)
            edit(c["models"][with_file])
            return bool(ml.check(c))

        eq(broken(lambda m: m["files"][0].update(set="w4" if m["files"][0]["set"] != "w4" else "w8")), True,
           "a set the bits do not support is an error")
        eq(broken(lambda m: m["files"][0].update(sha256="0" * 64)), True, "a file whose bits were never read is an error")
        eq(broken(lambda m: m.update(why=[])), True, "a model with no reason is an error")
        eq(broken(lambda m: m["sets"]["w4"].update({"llama.cpp": {}, "mlx-swift": {}, "litert-lm": {}})), True,
           "an empty place in a set is an error")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Which model files hold a small helper model that guesses the next tokens for the large one (speculative decoding, MTP).

    scripts/drafters.py add litert-lm litert-community/gemma-4-E2B-it-litert-lm gemma-4-E2B-it.litertlm
    scripts/drafters.py add llama.cpp unsloth/gemma-4-E2B-it-GGUF mtp-gemma-4-E2B-it.gguf
    scripts/drafters.py add mlx-swift mlx-community/Qwen3.5-4B-4bit mlx-community/Qwen3.5-4B-MTP-4bit

reads the header of a file on the Hub (no download) and writes its line into models/drafters.json; a file without a helper is refused.
The list check (scripts/validate_cells.py) asks this table for every row with drafter=.

    {runtime: {repository: {file: {"where": "inside" or "beside", "revision": commit, "sha256": of the file}}}}

inside: the model's own file holds the helper (a .litertlm section named tf_lite_mtp_drafter; a GGUF with nextn_predict_layers).
beside: the file is the helper of the model files of its repository (a GGUF of the architecture <model>-assistant), named by drafter-file=.
For MLX the helper is a repository of its own: {"where": "beside", "revision", "sha256", "bytes", "shards"} as in models/tracked-models.json.
"""
import argparse
import json
import os
import re
import sys

import model_bits
import model_files

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = os.path.join(ROOT, "models", "drafters.json")
WEEK_TABLE = "BENCH_WEEK_MAC_DRAFTER_TABLE"
# The text MTP families used here, by mlx-vlm 0.8.6's speculative/drafters and models.
VLM_MTP_TARGETS = {
    "qwen3_5_mtp": {"qwen3_5", "qwen3_5_text", "qwen3_5_moe", "qwen3_5_moe_text", "qwen3_next"},
    "gemma4_assistant": {"gemma4", "gemma4_text"},
}


def load_table(path=None):
    with open(path or os.environ.get(WEEK_TABLE) or TABLE, encoding="utf-8") as fh:
        return json.load(fh)


def where(source):
    """"inside" or "beside" for an open model file, None for one without a helper model."""
    if source.read(0, 8) == b"LITERTLM":
        return "inside" if any("mtp_drafter" in str(value).lower() for section in model_bits.litertlm_sections(source)
                               for value in section["items"].values()) else None
    cursor = model_bits.Cursor(source)
    if cursor.take(4) != b"GGUF":
        raise ValueError("neither a .litertlm nor a GGUF file")
    cursor.num("<I")
    cursor.num("<Q")
    values = {}
    for _ in range(cursor.num("<Q")):
        key = cursor.string()
        values[key] = cursor.value(cursor.num("<I"))
    arch = values.get("general.architecture") or ""
    if arch.endswith("-assistant"):
        return "beside"
    return "inside" if values.get(f"{arch}.nextn_predict_layers") else None


def mlx_entry(target, helper, revision, runtime="mlx-swift"):
    if not all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*", repo) for repo in (target, helper)):
        raise ValueError("MLX target and helper must each be OWNER/NAME")
    commit, weights, files = model_files.weight_files(helper, "", revision)
    config = model_bits.repo_json(target)
    draft = model_bits.repo_json(helper, revision=commit)
    kind, helper_kind = config.get("model_type", ""), draft.get("model_type", "")
    if runtime == "mlx-swift" and any(t.startswith(("gemma4", "gemma_4")) for t in (kind, helper_kind)):
        raise ValueError("Gemma 4 helpers require MLXVLM and its Gemma 4 target. The Mac program links MLXLLM.")
    qwen = helper_kind in ("qwen3_5_mtp", "qwen3_8_mtp") and kind in (
        "qwen3_5", "qwen3_5_text", "qwen3_5_moe", "qwen3_8", "qwen3_8_text", "qwen3_8_moe")
    dspark = (runtime == "mlx-swift" and kind in ("lfm2", "lfm2_moe") and helper_kind == "qwen3"
              and "Lfm2DSparkDraftModel" in draft.get("architectures", []))
    fits = kind in VLM_MTP_TARGETS.get(helper_kind, ()) if runtime == "mlx-vlm" else qwen or dspark
    if not fits:
        raise ValueError(f"MLX helper model_type {helper_kind!r} is incompatible with {kind!r}")
    config = config.get("text_config", config)
    backbone = draft.get("backbone_hidden_size")
    draft = draft.get("text_config", draft)
    hidden = draft.get("hidden_size")
    if dspark:
        hidden = draft.get("target_hidden_size", hidden)
    if helper_kind == "gemma4_assistant":
        hidden = backbone
    for key, value in (("hidden_size", hidden), ("vocab_size", draft.get("vocab_size"))):
        if type(value) is not int or value <= 0 or value != config.get(key):
            raise ValueError(f"MLX helper {key} {value!r} does not match the target's {config.get(key)!r}")
    return {"where": "beside", "revision": commit, "bytes": sum(f["size"] for f in weights.values()),
            "shards": len(weights), "sha256": model_files.identity(helper, commit, weights, files)["sha256"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["add"])
    ap.add_argument("runtime", choices=["litert-lm", "llama.cpp", "mlx-swift", "mlx-vlm"])
    ap.add_argument("repo")
    ap.add_argument("file")
    ap.add_argument("--revision", default="main")
    ap.add_argument("--block-size", type=int, help="mlx-vlm: the --draft-block-size that the helper's own page asks for; without it the helper's config decides")
    args = ap.parse_args(argv)
    if args.runtime in ("mlx-swift", "mlx-vlm"):
        try:
            entry = mlx_entry(args.repo, args.file, args.revision, args.runtime)
            if args.block_size:
                if args.runtime != "mlx-vlm" or args.block_size < 2:
                    raise ValueError("--block-size is for mlx-vlm, two tokens or more")
                entry["blockSize"] = args.block_size
        except ValueError as exc:
            sys.exit(str(exc))
    else:
        commit, files = model_bits.hub_files(args.repo, args.revision)
        if args.file not in files:
            sys.exit(f"{args.repo} has no file {args.file} at {commit}")
        found = where(model_bits.HubFile(args.repo, args.file, commit, files[args.file]["size"]))
        if not found:
            sys.exit(f"{args.repo} {args.file}: its header names no helper model")
        entry = {"where": found, "revision": commit, "sha256": files[args.file]["sha256"]}
    with open(TABLE, encoding="utf-8") as fh:
        table = json.load(fh)
    table.setdefault(args.runtime, {}).setdefault(args.repo, {})[args.file] = entry
    with open(TABLE, "w", encoding="utf-8") as fh:
        json.dump(table, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(f"{args.repo} {args.file}: {entry['where']}")


if __name__ == "__main__":
    main()

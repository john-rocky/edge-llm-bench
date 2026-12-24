#!/usr/bin/env python3
"""Which model files hold a small helper model that guesses the next tokens for the large one (speculative decoding, MTP).

    scripts/drafters.py add litert-lm litert-community/gemma-4-E2B-it-litert-lm gemma-4-E2B-it.litertlm
    scripts/drafters.py add llama.cpp unsloth/gemma-4-E2B-it-GGUF mtp-gemma-4-E2B-it.gguf

reads the header of a file on the Hub (no download) and writes its line into models/drafters.json; a file without a helper is refused.
The list check (scripts/validate_cells.py) asks this table for every row with drafter=.

    {runtime: {repository: {file: {"where": "inside" or "beside", "revision": commit, "sha256": of the file}}}}

inside: the model's own file holds the helper (a .litertlm section named tf_lite_mtp_drafter; a GGUF with nextn_predict_layers).
beside: the file is the helper of the model files of its repository (a GGUF of the architecture <model>-assistant), named by drafter-file=.
"""
import argparse
import json
import os
import sys

import model_bits

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLE = os.path.join(ROOT, "models", "drafters.json")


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


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["add"])
    ap.add_argument("runtime", choices=["litert-lm", "llama.cpp"])
    ap.add_argument("repo")
    ap.add_argument("file")
    ap.add_argument("--revision", default="main")
    args = ap.parse_args(argv)
    commit, files = model_bits.hub_files(args.repo, args.revision)
    if args.file not in files:
        sys.exit(f"{args.repo} has no file {args.file} at {commit}")
    found = where(model_bits.HubFile(args.repo, args.file, commit, files[args.file]["size"]))
    if not found:
        sys.exit(f"{args.repo} {args.file}: its header names no helper model")
    with open(TABLE, encoding="utf-8") as fh:
        table = json.load(fh)
    table.setdefault(args.runtime, {}).setdefault(args.repo, {})[args.file] = {
        "where": found, "revision": commit, "sha256": files[args.file]["sha256"]}
    with open(TABLE, "w", encoding="utf-8") as fh:
        json.dump(table, fh, indent=1, sort_keys=True)
        fh.write("\n")
    print(f"{args.repo} {args.file}: {found}")


if __name__ == "__main__":
    main()

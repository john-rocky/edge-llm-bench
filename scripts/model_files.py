#!/usr/bin/env python3
"""Find the public files of one model for each runtime, read their bits from the files, and line up those stored at the
same bits in every group.

    python3 scripts/model_files.py Qwen/Qwen3.5-2B                # print what exists and which sets are complete
    python3 scripts/model_files.py Qwen/Qwen3.5-2B --json out.json

Looks in: litert-community, then mlboydaisuke (LiteRT-LM), the model's own publisher, ggml-org, unsloth, bartowski and lmstudio-community
(GGUF), the model's own publisher and mlx-community (MLX). Only a repo whose name is the model's name plus a format or
bit suffix counts, so a fine-tune or a merge that lists the model as its base is not taken for it.

Two sets: w4 (every group of the text decoder stored at 4 bits) and w8 (every group at 8 bits), groups as in
scripts/model_bits.py. A set is complete when LiteRT-LM, llama.cpp and MLX each have a file. A runtime without one gets
the reason, with the nearest file and the groups in which it differs. Bits already read are kept in
models/file-bits.json under the content hash, so a file is read once.

This script decides nothing about a licence and checks no answer: both are separate fields of the model list.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_bits  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BITS_FILE = ROOT / "models" / "file-bits.json"
RUNTIMES = ("litert-lm", "llama.cpp", "mlx-swift")
LITERT_ORGS = ("litert-community", "mlboydaisuke")
GGUF_ORGS = ("ggml-org", "unsloth", "bartowski", "lmstudio-community")
SETS = {"w4": "4", "w8": "8"}
# .litertlm files built for one chip or for the browser: not files a CPU or GPU row can run
TARGETED = ("qualcomm", "sm8", "tensor_g", "google_tensor", "mediatek", "mt6", "intel", "npu", "web", "coreai", "-vl_",
            "-vl.", "_vl_", "_vl.")


def norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def search(author: str, text: str) -> list[str]:
    q = urllib.parse.urlencode({"author": author, "search": text, "limit": 100})
    return [m["id"] for m in model_bits.hub_json(f"models?{q}")]


def same_model(repo: str, base: str, suffix: str) -> bool:
    """True when the repo's name is the base model's name plus a suffix that says format or bits only."""
    org, name = base.split("/")
    own = re.sub(suffix, "", repo.split("/")[1], flags=re.I)
    return norm(own) in {norm(name), norm(f"{org}_{name}")}


def candidates(base: str) -> dict[str, list[tuple[str, str]]]:
    """{runtime: [(repo, file)]}; the file is '' for an MLX folder."""
    org, name = base.split("/")
    found: dict[str, list[tuple[str, str]]] = {r: [] for r in RUNTIMES}
    for author in LITERT_ORGS:
        if found["litert-lm"]:
            break  # the second account mirrors files of the first
        for repo in search(author, name):
            if same_model(repo, base, r"(-litert(-lm)?)+$"):
                _, files = model_bits.hub_files(repo)
                found["litert-lm"] += [(repo, f) for f in sorted(files) if f.endswith(".litertlm")
                                       and not any(w in f.lower() for w in TARGETED)]
    for author in dict.fromkeys((org, *GGUF_ORGS)):
        for repo in search(author, name):
            if not same_model(repo, base, r"[-_]gguf$") or "gguf" not in repo.lower():
                continue
            _, files = model_bits.hub_files(repo)
            for f in sorted(files):
                m = re.search(r"[-_.](q4_0|q8_0)(-00001-of-\d+)?\.gguf$", f, re.I)
                if m and not re.search(r"mmproj|mtp|draft", f, re.I):
                    found["llama.cpp"].append((repo, f))
    for author in dict.fromkeys((org, "mlx-community")):
        for repo in search(author, name):
            if re.search(r"[48]-?bit$", repo, re.I) and same_model(repo, base, r"([-_](mlx|[48]-?bit))+$"):
                found["mlx-swift"].append((repo, ""))
    return found


def content_key(files: dict[str, dict]) -> str:
    shas = sorted(f["sha256"] or "" for f in files.values())
    if not all(shas):
        raise ValueError("a weight file without a content hash on the Hub")
    return shas[0] if len(shas) == 1 else hashlib.sha256("\n".join(shas).encode()).hexdigest()


def weight_files(repo: str, name: str) -> tuple[str, dict[str, dict]]:
    commit, files = model_bits.hub_files(repo)
    if name:
        wanted = model_bits.shard_names(name, files)
    else:
        wanted = [f for f in files if f.endswith(".safetensors") and "/" not in f]
    return commit, {f: files[f] for f in sorted(wanted)}


def read_candidate(repo: str, name: str, known: dict) -> dict:
    commit, files = weight_files(repo, name)
    key = content_key(files)
    if key not in known:
        m = model_bits.read_model(f"{repo}/{name}" if name else repo, commit)
        known[key] = {"read_from": f"{repo}/{name}".rstrip("/"), "format": m["format"], "bpw": m["bpw"],
                      "tied_head": m["tied_head"], "groups": m["groups"]}
    return {"repo": repo, "file": name, "revision": commit, "sha256": key, "shards": len(files),
            "bytes": sum(f["size"] for f in files.values())}


def set_of(bits: dict) -> str | None:
    """The set a file belongs to: one width in every group."""
    widths = {model_bits.group_width(bits, g) for g in ("body", "head", "embedding", "ple")} - {None}
    return next((s for s, w in SETS.items() if widths == {w}), None)


def describe(bits: dict) -> str:
    return ", ".join(f"{g} {model_bits.group_width(bits, g)}" for g in bits["groups"])


def line_up(base: str, known: dict, log=lambda s: None) -> dict:
    files, unread = [], []
    for runtime, found in candidates(base).items():
        for repo, name in found:
            ref = f"{repo}/{name}".rstrip("/")
            log(f"reading {ref}")
            try:
                f = read_candidate(repo, name, known)
            except (ValueError, KeyError) as e:
                unread.append({"runtime": runtime, "ref": ref, "error": str(e)[:200]})
                continue
            files.append({"runtime": runtime, **f, "set": set_of(known[f["sha256"]])})
    sets = {}
    for s in SETS:
        sets[s] = {}
        for r in RUNTIMES:
            mine = [f for f in files if f["runtime"] == r]
            hits = [f"{f['repo']}/{f['file']}".rstrip("/") for f in mine if f["set"] == s]
            if hits:
                sets[s][r] = hits
            else:
                near = [f"{f['repo']}/{f['file']}".rstrip("/") + f" ({describe(known[f['sha256']])})"
                        for f in mine if f["set"] is None]
                sets[s][r] = {"missing": "no public file at these bits in every group" if mine else "no public file",
                              **({"other_files": near} if near else {})}
    return {"base": base, "files": files, "unread": unread, "sets": sets,
            "complete": [s for s in SETS if all(isinstance(v, list) for v in sets[s].values())]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("base", nargs="+", help="the model's own Hub repo, ORG/NAME")
    ap.add_argument("--json", type=Path, help="write the whole result here")
    a = ap.parse_args()
    known = json.loads(BITS_FILE.read_text()) if BITS_FILE.exists() else {}
    out = []
    for base in a.base:
        r = line_up(base, known, lambda s: print(s, file=sys.stderr, flush=True))
        out.append(r)
        BITS_FILE.write_text(json.dumps(dict(sorted(known.items())), indent=1) + "\n")
        print(f"{base}: complete sets: {', '.join(r['complete']) or 'none'}")
        for s, slots in r["sets"].items():
            for runtime, v in slots.items():
                if isinstance(v, list):
                    print(f"  {s} {runtime:10} {'; '.join(v)}")
                else:
                    print(f"  {s} {runtime:10} MISSING: {v['missing']}; has {'; '.join(v.get('other_files', [])) or '-'}")
        for u in r["unread"]:
            print(f"  NOT READ {u['runtime']} {u['ref']}: {u['error']}")
        if a.json:
            a.json.write_text(json.dumps(out, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

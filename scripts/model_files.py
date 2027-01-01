#!/usr/bin/env python3
"""Find the public files of one model for each runtime, read their bits from the files, and line up those stored at the
same bits in every group.

    python3 scripts/model_files.py Qwen/Qwen3.5-2B                # print what exists and which sets are complete
    python3 scripts/model_files.py Qwen/Qwen3.5-2B --json out.json
    python3 scripts/model_files.py --propose out.tsv              # GGUF files that the name rule passes over, for a person to decide on
    python3 scripts/model_files.py --onnx FOLDER                  # record a local GenAI folder's widths

Looks in: litert-community and mlboydaisuke (LiteRT-LM), the model's own publisher, ggml-org, unsloth, bartowski and
lmstudio-community (GGUF), the model's own publisher and mlx-community (MLX), mlboydaisuke (made MLX, ExecuTorch and
Core AI) and public ExecuTorch repos. Only a repo whose name is the model's name plus a format or
bit suffix counts, so a fine-tune or a merge that lists the model as its base is not taken for it.

Four sets, by the width of the decoder's body, its output head and its token embedding (groups as in
scripts/model_bits.py): w4 = 4/4/4, w8 = 8/8/8, w4e8 = 4/4/8, w4h8 = 4/8/8 (also a 4-bit body with a tied 8-bit
table). The files of a set must also hold the same number of weights per group. A set is complete when LiteRT-LM,
llama.cpp and MLX each have a file. A runtime without one gets the reason, with the nearest file and the groups in which it differs. Bits already read are kept in
models/file-bits.json under the content hash, so a file is read once.

This script decides nothing about a licence and checks no answer: both are separate fields of the model list.
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import json
import re
import sys
import tempfile
import urllib.error
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_bits  # noqa: E402
import public_files  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BITS_FILE = ROOT / "models" / "file-bits.json"
TRACKED = ROOT / "models" / "tracked-models.json"
MLX_TYPES = ROOT / "models" / "mlx-swift-types.json"    # the types of model that the pinned mlx-swift-lm has code for
RUNTIMES = ("litert-lm", "llama.cpp", "mlx-swift")
EXTRA_RUNTIMES = ("executorch", "core-ai")
LITERT_ORGS = ("litert-community", "mlboydaisuke")
GGUF_ORGS = ("ggml-org", "unsloth", "bartowski", "lmstudio-community")
MORE_GGUF_ORGS = ("prithivMLmods",)  # asked for proposals only, and only for a model without a GGUF file in the list
MADE_REPO = "mlboydaisuke/edge-llm-bench-files"  # GGUF files made for this bench, a folder per model
MADE_PTE_REPO = "mlboydaisuke/edge-llm-bench-executorch"  # ExecuTorch files made for this bench, a folder per model
MADE_MLX_OWNER = "mlboydaisuke"
MADE_FORMATS = {"mlx-swift": "MLX", "executorch": "ExecuTorch", "core-ai": "CoreAI"}
SETS = {"w4": ("4", "4", "4"), "w8": ("8", "8", "8"), "w4e8": ("4", "4", "8"), "w4h8": ("4", "8", "8")}
# .litertlm files built for one chip or for the browser: not files a CPU or GPU row can run
TARGETED = re.compile(r"(?<![a-z])(qualcomm|sm\d{4}|tensor_g\d|google_tensor|mediatek|mt\d{4}|intel|npu|web|coreai"
                      r"|draft|drafter|dflash|mtp|mmproj)(?![a-z])", re.I)
# a .litertlm file that also holds the part that reads pictures; its text part alone is asked (litert_files)
PICTURES = re.compile(r"(?<![a-z])vl(?![a-z])", re.I)
FORMATS = {"litert-lm": "litertlm", "llama.cpp": "gguf", "mlx-swift": "mlx", "executorch": "pte", "core-ai": "coreai"}
PTE_BACKENDS = {"XnnpackBackend": "xnnpack", "MLXBackend": "mlx"}


@functools.lru_cache(None)
def norm(name: str) -> str:
    """Letters and digits only; the point of a number stays a letter, so 1.5B is not 15B."""
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"(?<=\d)\.(?=\d)", "p", name.lower()))


def search(author: str, text: str, base: str = "", declared: bool = False) -> list[str]:
    """Repos found by name, optionally within one account. With `base`, skip cards naming other bases only; with
    `declared` too, skip cards that name no base."""
    q = urllib.parse.urlencode({**({"author": author} if author else {}), "search": text, "limit": 100})
    out = []
    for m in model_bits.hub_json(f"models?{q}"):
        named = {t.split(":")[-2] + "/" + t.split(":")[-1] if t.count(":") > 1 and "/" not in t.split(":")[-1] else
                 t.split(":")[-1] for t in m.get("tags", []) if t.startswith("base_model:")}
        if base and (named or declared) and base.lower() not in {n.lower() for n in named}:
            continue  # its card names another model: a fine-tune of the same name, or another base
        out.append(m["id"])
    return out


@functools.lru_cache(None)
def repos_of(author: str) -> list[str]:
    """Every model repo of an account: a search by the model's name misses a repo that spells it another way."""
    return [m["id"] for m in model_bits.hub_pages(f"models?author={author}&limit=1000&expand[]=sha")]


def listing(repo: str, hub_files=None) -> dict[str, dict]:
    """The files of a repo; none when it is closed to us. A repo that answers 404 stops the reading: a person removes a
    repo that is gone for good from the list."""
    try:
        return (hub_files or model_bits.hub_files)(repo)[1]
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            return {}
        raise


@functools.lru_cache(None)
def short_name(base: str) -> str:
    """The model's name without its publisher in front and without -BF16, the number format of the source weights:
    nvidia/NVIDIA-Nemotron-3-Nano-4B-BF16 is published as Nemotron-3-Nano-4B by others. -FP8 stays: another file."""
    org, name = base.split("/")
    return re.sub(r"-BF16$", "", re.sub(rf"^{re.escape(org)}[-_]", "", name, flags=re.I), flags=re.I)


@functools.lru_cache(None)
def same_model(repo: str, base: str, suffix: str) -> bool:
    """True when the repo's name is the base model's name plus a suffix that says format or bits only."""
    org, name = base.split("/")
    own = re.sub(suffix, "", repo.split("/")[1], flags=re.I)
    short = short_name(base)
    return norm(own) in {norm(x) for n in (name, short) for x in (n, f"{org}_{n}")}


def write_text(path: Path, text: str) -> None:
    """Replace a file in one step: a write that fails leaves the old one."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def own_name(runtime: str, repo: str, base: str) -> bool:
    """True when the repo's name is the model's name plus this runtime's format or bit suffix."""
    if runtime in EXTRA_RUNTIMES:
        if repo.startswith(MADE_MLX_OWNER + "/"):
            return repo in {made_name(base, runtime, s) for s in SETS}
        return runtime == "executorch" and repo.count("/") == 1 and bool(re.fullmatch(
            re.escape(base.split("/")[1]) + r"-ExecuTorch(?:-(" + "|".join(SETS) + r"))?", repo.split("/")[1], re.I))
    return same_model(repo, base, {"litert-lm": r"(-litert(-lm)?)+$", "llama.cpp": r"[-_]gguf$",
                                   "mlx-swift": r"([-_](mlx|[48]-?bit))+$"}[runtime])


def litert_files(names) -> list[str]:
    """The .litertlm files of one repo that a CPU or GPU row can run. One that also reads pictures (vl in its name) counts only
    where the repo has no other: a model published in that form alone is not hidden, and no text model gets a second file."""
    runs = sorted(n for n in names if n.endswith(".litertlm") and not TARGETED.search(n))
    return [n for n in runs if not PICTURES.search(n)] or runs


def gguf_name(file: str, base: str) -> bool:
    """True for a GGUF named as one quantization of the base model: its name, an optional bits word (-INT4, -8bit),
    then Q4_0, Q8_0 or Q4_K, the first shard of a split file included. Not a drafter or a projector. The name only
    picks a file to read: its bits, read from the file, decide its set."""
    m = re.fullmatch(r"(?:(.*)[-_.])?(q4_0|q8_0|q4_k)(-00001-of-\d+)?\.gguf", Path(file).name, re.I)
    if not m or TARGETED.search(file):
        return False
    if not m[1]:  # a bare quantization name names no model: only at the repo's root
        return "/" not in file
    # the exact name first, so a model whose own name ends in a bits word keeps it
    return same_model(f"x/{m[1]}", base, "$") or same_model(f"x/{m[1]}", base, r"[-_](int[48]|[48]-?bit)$")


def spelled(name: str) -> str:
    """MiniCPM-OCR-1_0 -> MiniCPM-OCR-1.0: some accounts write the point of a version as an underscore."""
    return re.sub(r"(?<=\d)_(?=\d)", ".", name)


def proposed_gguf(file: str, base: str) -> bool:
    """True for a GGUF that may be the base model's although gguf_name() passes over it: the point of a version written as
    an underscore, a word like VL that the model's own name has too, or a word for training at few bits (-QAD, -QAT)."""
    m = re.fullmatch(r"(.+)[-_.](q4_0|q8_0|q4_k)(-00001-of-\d+)?\.gguf", Path(file).name, re.I)
    words = [{w[1].lower() for w in TARGETED.finditer(x)} for x in (file, base.split("/")[1])]
    if not m or words[0] - words[1]:
        return False
    return any(same_model(f"x/{spelled(m[1])}", base, s) for s in ("$", r"[-_](int[48]|[48]-?bit)$", r"[-_]qa[dt]$"))


PROPOSAL = ("model", "runtime", "repo", "file", "revision", "sha256", "bytes", "picture_part", "state")


def proposals(base: str, refs=(), shas=(), more=True) -> list[dict]:
    """The GGUF files of a model that candidates() does not find, one row each. `refs` and `shas`: what the model list has
    already; `more`: ask MORE_GGUF_ORGS too. A row is a question to a person: nothing here writes to a list, and no file's bits,
    answer or licence was read."""
    org, name = base.split("/")
    short, out = short_name(base), []
    for author in dict.fromkeys((org, *GGUF_ORGS, *(MORE_GGUF_ORGS if more else ()))):
        # as in candidates(): the card has to name this base when the name was shortened; in the further accounts it may not name another
        for repo in search(author, short, **({"base": base, "declared": short != name} if short != name or author in MORE_GGUF_ORGS else {})):
            if "gguf" not in repo.lower() or not same_model(spelled(repo), base, r"[-_]gguf$"):
                continue
            try:
                commit, files = model_bits.hub_files(repo)
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    continue
                raise
            for f in sorted(files):
                if not proposed_gguf(f, base):
                    continue
                if author in (org, *GGUF_ORGS) and own_name("llama.cpp", repo, base) and gguf_name(f, base):
                    continue
                parts = {n: files[n] for n in model_bits.shard_names(f, files)}
                key = identity(repo, commit, parts, files)["sha256"]
                if f"{repo}/{f}" not in refs and key not in shas:
                    out.append(dict(zip(PROPOSAL, (base, "llama.cpp", repo, f, commit, key, sum(x["size"] for x in parts.values()),
                                                   " ".join(n for n in sorted(files) if "mmproj" in n.lower()), "not in a list yet"))))
    return out


def propose(bases: list[str], out: Path) -> int:
    """Write the proposals for these models, or for every model of the list, into a file of their own."""
    listed = {m["base"]: m for m in json.loads(TRACKED.read_text(encoding="utf-8"))["models"]}
    rows = []
    for base in bases or listed:
        m = listed.get(base, {})
        rows += proposals(base, {f"{f['repo']}/{f['file']}" for f in m.get("files", [])} | {u["ref"] for u in m.get("unread", [])},
                          {f["sha256"] for f in m.get("files", [])}, not any(f["runtime"] == "llama.cpp" for f in m.get("files", [])))
    write_text(out, "".join("\t".join(map(str, line)) + "\n" for line in (PROPOSAL, *(r.values() for r in rows))))
    print(f"{len(rows)} files proposed for {len({r['model'] for r in rows})} of {len(bases or listed)} models: {out}. No list was changed.")
    return 0


def made_file(path: str, base: str) -> bool:
    """True for a GGUF of MADE_REPO in the folder named as the base model's own name, one level deep."""
    folder, _, file = path.partition("/")
    return folder == base.split("/")[1] and file.endswith(".gguf") and "/" not in file and file != ".gguf"


def made_name(base: str, runtime: str, s: str) -> str:
    return f"{MADE_MLX_OWNER}/{base.split('/')[1]}-{MADE_FORMATS[runtime]}-{s}"


def made_mlx(repo: str, base: str) -> bool:
    """True for an MLX repo made for this bench for the base model: MADE_MLX_OWNER/<the base's own name>-MLX-<a set>."""
    return repo in {made_name(base, "mlx-swift", s) for s in SETS}


def made_repo(repo: str) -> bool:
    """A repo made for this bench that holds no LiteRT-LM file."""
    owner, _, name = repo.partition("/")
    return repo == MADE_REPO or (owner == MADE_MLX_OWNER and
                                 name.endswith(tuple(f"-{fmt}-{s}" for fmt in MADE_FORMATS.values() for s in SETS)))


MLX_NAME = re.compile(r"[-_](mlx|[48]-?bit)$", re.I)


def named_mlx(repo: str, base: str) -> bool:
    """True for ORG/NAME of an MLX repo that a person may name for the base: the model's name plus a format or bit suffix,
    and not a repo made for this bench."""
    return bool(re.fullmatch(r"[\w.-]+/[\w.-]+", repo) and MLX_NAME.search(repo)) and not made_repo(repo) \
        and own_name("mlx-swift", repo, base)


def candidates(base: str, litert_repos=(), mlx_repos=(), hub_files=None) -> dict[str, list[tuple[str, str]]]:
    """{runtime: [(repo, file)]}; the file is '' for an MLX folder. `litert_repos`: repos known to hold this model
    under another name. `mlx_repos`: MLX repos of other accounts a person read; the name rule holds for them too.
    `hub_files`: reads one repo's listing, for a caller that keeps the listings of its run."""
    files_of = functools.partial(listing, hub_files=hub_files) if hub_files else listing
    org, name = base.split("/")
    found: dict[str, list[tuple[str, str]]] = {r: [] for r in RUNTIMES + EXTRA_RUNTIMES}
    short = short_name(base)
    # a shortened name could be another publisher's model too: then the card has to name this base
    by_name = functools.partial(search, text=short, **({"base": base, "declared": True} if short != name else {}))
    named = [r for a in LITERT_ORGS for r in repos_of(a) if own_name("litert-lm", r, base)
             and (short == name or r in by_name(a))]
    for repo in dict.fromkeys((*named, *litert_repos)):
        found["litert-lm"] += [(repo, f) for f in litert_files(files_of(repo))]
    for author in dict.fromkeys((org, *GGUF_ORGS)):
        for repo in by_name(author):
            if not own_name("llama.cpp", repo, base) or "gguf" not in repo.lower():
                continue
            found["llama.cpp"] += [(repo, f) for f in sorted(files_of(repo)) if gguf_name(f, base)]
    # the GGUF files made for this bench when no public one matched (docs/model-list.md): one folder per model, named
    # as the base's own name
    found["llama.cpp"] += [(MADE_REPO, f) for f in sorted(files_of(MADE_REPO)) if made_file(f, base)]
    for author in dict.fromkeys((org, "mlx-community")):
        for repo in by_name(author):
            if MLX_NAME.search(repo) and own_name("mlx-swift", repo, base):
                found["mlx-swift"].append((repo, ""))
    have = {r.lower() for r, _ in found["mlx-swift"]}
    found["mlx-swift"] += [(r, "") for r in mlx_repos if named_mlx(r, base) and r.lower() not in have]
    made = search(MADE_MLX_OWNER, name)
    found["mlx-swift"] += [(r, "") for r in made if made_mlx(r, base)]
    for repo in dict.fromkeys([*made, *search("", f"{name}-ExecuTorch", base)]):
        if own_name("executorch", repo, base):
            found["executorch"] += [(repo, f) for f in sorted(files_of(repo)) if f.endswith(".pte")]
    for repo in made:
        if own_name("core-ai", repo, base):
            # The tracked file is the bundle folder, not the asset or its manifest.
            folders = [n.split("/")[0] for n in files_of(repo) if re.fullmatch(r"[^/]+/metadata\.json", n)]
            if len(folders) == 1:
                found["core-ai"].append((repo, folders[0]))
    return found


def identity(repo: str, commit: str, weights: dict[str, dict], files: dict[str, dict]) -> dict[str, str]:
    """The content keys of a candidate. An MLX folder's key covers its config, tokenizer and template too. The lists
    fetch the same folder without merges.txt."""
    shas = {Path(n).name: f["sha256"] for n, f in weights.items()}
    if not all(shas.values()):
        raise ValueError("a weight file without a content hash on the Hub")
    if any(n.endswith(".safetensors") for n in shas):
        for n in model_bits.MLX_SIDE_FILES:
            if n in files:
                shas[n] = files[n]["sha256"]
                if not shas[n]:  # a small file the Hub gives no sha256 for
                    with model_bits.open_hub(f"{model_bits.HUB}/{repo}/resolve/{commit}/{n}") as r:
                        shas[n] = hashlib.sha256(r.read()).hexdigest()
    keys = {"sha256": model_bits.content_key(shas)}
    if "merges.txt" in shas:
        del shas["merges.txt"]
        keys["fetched_sha256"] = model_bits.content_key(shas)
    return keys


def published_key(f: dict) -> str:
    """The content key a listed file has on the Hub now."""
    if f.get("runtime") == "core-ai":
        return coreai_bundle(f["repo"], f["file"], None)["sha256"]
    try:
        commit, weights, files = weight_files(f["repo"], f["file"])
    except KeyError:
        weights = {}
    if not weights:
        raise ValueError(f"{f['repo']}/{f['file']}: no such file on the Hub now")
    return identity(f["repo"], commit, weights, files)["sha256"]


def weight_files(repo: str, name: str, revision: str = "main") -> tuple[str, dict[str, dict], dict[str, dict]]:
    """The commit, its weight files and its whole listing."""
    commit, files = model_bits.hub_files(repo, revision)
    return commit, weights_of(name, files), files


def weights_of(name, files):
    if name:
        wanted = model_bits.shard_names(name, files)
    else:
        wanted = model_bits.mlx_shards(files)
    return {f: files[f] for f in sorted(wanted)}


def remember(known: dict, key: str, ref: str, bits: dict) -> None:
    fields = ("format", "bpw", "tied_head", "groups")
    fields += tuple(k for k in ("helper", "embedding_length", "vocab_size") if k in bits)
    if bits["format"] == "pte":
        fields += ("backend",)
    known[key] = {"read_from": ref, **{k: bits[k] for k in fields}}
    if bits["format"] == "mlx":
        known[key]["model_type"] = bits["architecture"]     # of its config.json: which code of the runtime loads it


def keep_bits(known: dict) -> None:
    write_text(BITS_FILE, json.dumps(dict(sorted(known.items())), indent=1) + "\n")


@functools.lru_cache(maxsize=None)
def pinned_mlx_types() -> frozenset[str]:
    return frozenset(json.loads(MLX_TYPES.read_text(encoding="utf-8"))["model_types"])


def mlx_runs(model_type: str | None, types=None) -> bool:
    """Does the pinned MLX (mlx-swift-lm) know this type of model? The one answer for ./bench compare and for the lists.
    `types`: what a source of it on this computer names; None: the list in this repository."""
    return isinstance(model_type, str) and model_type in (pinned_mlx_types() if types is None else types)


def coreai_bundle(repo: str, folder: str, known: dict | None) -> dict:
    """Hash all files relative to the bundle. The source reader needs a local directory only on a cache miss."""
    commit, files = model_bits.hub_files(repo)
    bundle = {n[len(folder) + 1:]: f for n, f in files.items() if n.startswith(folder + "/")}
    if "metadata.json" not in bundle or any(part in ("", ".", "..") for n in bundle for part in n.split("/")):
        raise ValueError("invalid Core AI bundle paths or missing metadata.json")
    with tempfile.TemporaryDirectory() as tmp:
        def fetch(name: str) -> str:
            path = Path(tmp) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            url = f"{model_bits.HUB}/{repo}/resolve/{commit}/{urllib.parse.quote(folder + '/' + name)}"
            digest = hashlib.sha256()
            with model_bits.open_hub(url) as src, path.open("wb") as dst:
                while chunk := src.read(1 << 22):
                    digest.update(chunk)
                    dst.write(chunk)
            return digest.hexdigest()

        # Small files (metadata, tokenizer, etc.) often have no LFS hash.
        shas = {n: f["sha256"] or fetch(n) for n, f in bundle.items()}
        key = model_bits.content_key(shas)
        if known is not None and key not in known:
            for n, f in bundle.items():
                if f["sha256"] and fetch(n) != f["sha256"]:
                    raise ValueError(f"Core AI: {n} differs from its Hub hash")
            remember(known, key, f"{repo}/{folder}", model_bits.read_coreai(tmp))
    return {"repo": repo, "file": folder, "revision": commit, "sha256": key, "shards": 1,
            "bytes": sum(f["size"] for f in bundle.values())}


def executorch_options(repo: str, name: str, commit: str, key: str, bits: dict) -> dict:
    sidecar = name.removesuffix(".pte") + ".recipe.json"
    if sidecar not in model_bits.hub_files(repo, commit)[1]:
        raise ValueError("no ExecuTorch recipe sidecar")
    with model_bits.open_hub(f"{model_bits.HUB}/{repo}/resolve/{commit}/{urllib.parse.quote(sidecar)}") as src:
        recipe = json.load(src)
    return recipe_options(recipe, name, key, bits)


def recipe_options(recipe: dict, name: str, key: str, bits: dict) -> dict:
    """The delegate comes from the PTE. The runner also needs the matching export recipe's alias."""
    if recipe["pte_sha256"] != key:
        raise ValueError("ExecuTorch recipe does not describe this .pte")
    backend = PTE_BACKENDS[bits["backend"]]
    args = recipe.get("export_args", {})
    body = model_bits.group_width(bits, "body")
    emb = model_bits.group_width(bits, "embedding")
    mode = args.get("quantization.qmode", ("8da" if backend == "xnnpack" else "") + body + "w")
    group = args.get("quantization.group_size")
    if not group:
        group = next((m[1] for form in bits["groups"]["body"]["forms"] if (m := re.search(r"group (\d+)", form))), None)
    recipe_name = f"{mode}-g{group}" if group else None
    if args.get("quantization.pt2e_quantize") == "xnnpack_dynamic" and mode in (None, "null"):
        recipe_name = f"dyn{body}"  # one scale per output channel, so no group
    family = "gemma4-" if "gemma4" in recipe.get("model_class", "") else ""
    alias = f"et{recipe['executorch']}-{family}{backend}-{recipe_name}-emb{emb}"
    if not recipe_name or not re.fullmatch(r"[\w.-]+", alias):
        raise ValueError("unsupported ExecuTorch recipe")
    # The runner needs the export's fixed allocation in the cell id, even if the file was renamed.
    context = re.search(r"(?m)^\s*max_context_length:\s*(\d+)", recipe.get("resolved_config_yaml", ""))
    suffix = re.search(r"-ctx(\d+)\.pte$", name)
    if {x[1] for x in (context, suffix) if x} != {"2048"}:
        raise ValueError("the tracked rows need an ExecuTorch export with context 2048")
    return {"backend": backend, "recipe": alias}


def read_candidate(repo: str, name: str, known: dict) -> dict:
    commit, weights, files = weight_files(repo, name)
    keys = identity(repo, commit, weights, files)
    key = keys["sha256"]
    if key not in known or not name and not known[key].get("model_type"):     # an MLX folder that was read before its type was kept
        ref = f"{repo}/{name}".rstrip("/")
        remember(known, key, ref, model_bits.read_model(ref, commit))
    opts = executorch_options(repo, name, commit, key, known[key]) if name.endswith(".pte") else {}
    return {"repo": repo, "file": name, "revision": commit, **keys, "shards": len(weights) if name else 1,
            "bytes": sum(f["size"] for f in weights.values()), **opts}


def set_of(bits: dict) -> str | None:
    """The set a file belongs to: one width per group, the widths of that set. A file without a body or a token
    embedding belongs to none; a per-layer embedding table must be stored at the embedding's width."""
    if not {"body", "embedding"} <= set(bits["groups"]):
        return None
    body, head, embedding, ple = (model_bits.group_width(bits, g) for g in ("body", "head", "embedding", "ple"))
    if ple not in (None, embedding):
        return None
    return next((s for s, w in SETS.items() if w == (body, head, embedding)), None)


def same_shape(a: dict, b: dict) -> bool:
    """Two files hold the same model only when their groups hold the same number of weights (1% apart at most). A file
    that lacks a table or a shard, or one read wrongly, stops here. A tied head counts as the embedding it is tied to."""
    for g in ("body", "head", "embedding", "ple"):
        x, y = ((f["groups"].get(g) or (f["groups"]["embedding"] if g == "head" else {})).get("weights", 0) for f in (a, b))
        if abs(x - y) > 0.01 * max(x, y):
            return False
    return True


def agreed(files: list[dict], known: dict) -> dict[str, dict[str, list[dict]]]:
    """{set: {runtime: files}}. The files of a set all have the shape of one of them; of the possible choices the one
    that covers the most required runtimes, then the most of their files. Extras can match the winning shape
    but never change it."""
    out = {}
    for s in SETS:
        mine = [f for f in files if f["sha256"] in known and set_of(known[f["sha256"]]) == s]
        required = [f for f in mine if f["runtime"] in RUNTIMES]
        best, best_rank = [], (0, 0, "")
        for lead in required:
            like = [f for f in required if same_shape(known[f["sha256"]], known[lead["sha256"]])]
            rank = (len({f["runtime"] for f in like}), len(like), lead["sha256"])
            if rank > best_rank:
                best, best_rank, shape = like, rank, known[lead["sha256"]]
        out[s] = {r: [f for f in best if f["runtime"] == r] for r in RUNTIMES}
        if best:
            for f in mine:
                if f["runtime"] in EXTRA_RUNTIMES and same_shape(known[f["sha256"]], shape):
                    out[s].setdefault(f["runtime"], []).append(f)
    return out


def describe(bits: dict) -> str:
    return ", ".join(f"{g} {model_bits.group_width(bits, g)}" for g in bits["groups"])


UNREADABLE = model_bits.UNREADABLE
# Why a runtime has no file in a set. The search reads the accounts named above, so a reason speaks of the list alone.
NO_FILE = "no file of this runtime is in the model list"
OTHER_BITS = "no file with these bits in every group is in the model list"


def sets_of(files: list[dict], known: dict) -> dict:
    """{set: {runtime: [refs] or {"missing": why}}}; marks each file's "set"."""
    for f in files:
        f["set"] = None
    in_set = agreed(files, known)
    for s, slots in in_set.items():
        for f in (f for v in slots.values() for f in v):
            f["set"] = s
    sets = {}
    for s in SETS:
        sets[s] = {}
        for r in in_set[s]:
            mine = [f for f in files if f["runtime"] == r]
            hits = [f"{f['repo']}/{f['file']}".rstrip("/") for f in mine if f["set"] == s]
            if hits:
                sets[s][r] = hits
            else:
                near = [f"{f['repo']}/{f['file']}".rstrip("/") + f" ({describe(known[f['sha256']])})"
                        for f in mine if f["set"] is None]
                sets[s][r] = {"missing": OTHER_BITS if mine else NO_FILE,
                              **({"other_files": near} if near else {})}
    return sets


def line_up(base: str, known: dict, log=lambda s: None, litert_repos=(), keep=(), exclude=frozenset(), mlx_repos=(),
            runtimes=RUNTIMES + EXTRA_RUNTIMES, own_run=False) -> dict:
    """`exclude`: refs left out by a rule. Of two LiteRT-LM files with one content the smaller name stays. `runtimes`: whose
    files are read."""
    files, unread = [], []
    for runtime, found in candidates(base, litert_repos, mlx_repos).items():
        for repo, name in found if runtime in runtimes else ():
            ref = f"{repo}/{name}".rstrip("/")
            if ref in exclude or not own_run and public_files.test_file(repo):
                continue
            if re.search(r"[\s,#]", ref):
                unread.append({"runtime": runtime, "ref": ref, "error": "ValueError: a name a table line cannot hold"})
                continue
            log(f"reading {ref}")
            try:
                f = coreai_bundle(repo, name, known) if runtime == "core-ai" else read_candidate(repo, name, known)
                if runtime in EXTRA_RUNTIMES:
                    bits = known[f["sha256"]]
                    if bits["format"] != FORMATS[runtime]:
                        raise ValueError("unexpected file format")
                    if made_repo(repo) and repo != made_name(base, runtime, set_of(bits)):
                        raise ValueError("the made repo's set differs from the file's bits")
            except (*UNREADABLE, urllib.error.HTTPError) as e:
                if isinstance(e, urllib.error.HTTPError) and e.code not in (401, 403, 404):
                    raise  # the Hub is down, not the file
                text = str(e)  # the reason stands at the end of a long tensor name
                unread.append({"runtime": runtime, "ref": ref,
                               "error": type(e).__name__ + ": " + (text if len(text) < 200 else "..." + text[-190:])})
                continue
            twin = next((x for x in files if x["runtime"] == runtime == "litert-lm" and x["sha256"] == f["sha256"]), None)
            if twin is not None:  # the second account mirrors files of the first
                if ref < f"{twin['repo']}/{twin['file']}".rstrip("/"):  # one rule, whatever was read before
                    files[files.index(twin)] = {"runtime": runtime, **f, "set": None}
                continue
            files.append({"runtime": runtime, **f, "set": None, **({"model_type": known[f["sha256"]]["model_type"]} if runtime == "mlx-swift" else {})})
    sets = sets_of(files, known)
    return {"base": base, "files": files, "unread": unread, "sets": sets,
            "complete": [s for s in SETS if all(isinstance(sets[s][r], list) for r in RUNTIMES)]}


def register_onnx(folder: Path) -> str:
    """School maths counts use the entire folder, while older speeds name only the graph."""
    from answer_check import content_key
    import ortgenai_recipe

    if not folder.is_dir():
        raise ValueError(f"expected a GenAI folder: {folder}")
    bits = model_bits.read_ortgenai(folder)
    key = content_key(folder, "onnxruntime-genai")
    ref = f"local/{folder.resolve().name}/model.onnx"
    for recipe in ortgenai_recipe.load_registry()["recipes"]:
        if key == model_bits.content_key({name: f["sha256"] for name, f in recipe["files"].items()}):
            ref = f"{recipe['model_id']}/{recipe['folder']}/model.onnx"
            break
    known = json.loads(BITS_FILE.read_text()) if BITS_FILE.exists() else {}
    old = known.get(key, {})
    remember(known, key, ref, bits)
    if "run_as" in old:
        known[key]["run_as"] = old["run_as"]
    keep_bits(known)
    return key


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("base", nargs="*", help="the model's own Hub repo, ORG/NAME")
    output = ap.add_mutually_exclusive_group()
    output.add_argument("--propose", type=Path, metavar="OUT.tsv",
                        help="list other GGUF files for review (default: all tracked models)")
    output.add_argument("--json", type=Path, help="write the whole result here")
    output.add_argument("--onnx", type=Path, metavar="FOLDER", help="read one local ONNX Runtime GenAI folder into models/file-bits.json")
    a = ap.parse_args()
    if a.onnx:
        if a.base:
            ap.error("--onnx takes just one folder")
        try:
            print(register_onnx(a.onnx))
        except (ValueError, OSError) as exc:
            ap.error(str(exc))
        return 0
    if a.propose:
        if any(p.resolve().is_relative_to(BITS_FILE.parent.resolve())
               for p in (a.propose, a.propose.parent, a.propose.with_name(a.propose.name + ".tmp"))):
            ap.error("--propose writes no file under models/, where the lists are")
        return propose(a.base, a.propose)
    if not a.base:
        ap.error("name a model, or --propose")
    return list_models(a)


def list_models(a):
    known = json.loads(BITS_FILE.read_text()) if BITS_FILE.exists() else {}
    out = []
    for base in a.base:
        r = line_up(base, known, lambda s: print(s, file=sys.stderr, flush=True))
        out.append(r)
        keep_bits(known)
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

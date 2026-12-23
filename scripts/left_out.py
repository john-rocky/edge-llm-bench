#!/usr/bin/env python3
"""The public files of the listed models that no list takes, each with the reason. scripts/newest_files.py reads them once a day.

It reads the accounts whose files the lists take, onnx-community, the publishers of the listed models, and every repository
that the Hub tags as ExecuTorch: one request for a thousand repositories. A repository counts when its card names a listed
model as the one it was made from, or, when the card names none, when its name is the model's name with words for a format
or a width. The files of a repository are read again only when its commit has changed, PER_START repositories a start.

Repositories of other accounts are not looked at. docs/model-list.md, "Every day, without a person".
"""
from __future__ import annotations

import collections
import http.client
import re
import urllib.error

import model_bits
import model_files

PER_START = 200
ACCOUNTS = (*model_files.LITERT_ORGS, *model_files.GGUF_ORGS, "onnx-community", "mlx-community")
RUNTIME = {".litertlm": "litert-lm", ".gguf": "llama.cpp", ".pte": "executorch", ".onnx": "onnxruntime-genai"}
WORDS = re.compile(r"([-_.](gguf|mlx|litert|lm|onnx|genai|web|executorch|optiq|dwq|fp16|bf16|\d+-?bits?|q\d\w*|int\d+|w\d\w*))+$", re.I)
SHARD = re.compile(r"-(\d{5})-of-\d{5}\.gguf$")


def ref_of(f: dict) -> str:
    return f"{f['repo']}/{f['file']}".rstrip("/")


def names(base: str) -> set[str]:
    org, name = base.split("/")
    return {model_files.norm(x) for n in (name, model_files.short_name(base)) for x in (n, f"{org}_{n}")}


def carries(repo: str, base: str) -> bool:
    return model_files.norm(WORDS.sub("", repo.split("/")[1])) in names(base)


def base_of(repo: str, tags: list[str], bases: dict[str, str], by_name: dict[str, str]) -> str | None:
    """The listed model a repository holds in another form, None for a fine-tune, a merge or another model."""
    said = [t.split(":")[1:] for t in tags if t.startswith("base_model:")]
    if said:
        related = [x for x in said if len(x) > 1]
        # the Hub writes "finetune" by itself where a card does not say what the repository is
        return next((bases[x[-1].lower()] for x in related or said if x[-1].lower() in bases and (
            len(x) == 1 or x[0] == "quantized" or x[0] == "finetune" and carries(repo, bases[x[-1].lower()]))), None)
    return by_name.get(model_files.norm(WORDS.sub("", repo.split("/")[1])))


def files_of(repo: str, commit: str) -> list[list]:
    """[name, sha256 or None, day of its last commit, bytes] of the model files; one entry with no name for an MLX folder."""
    out, weights = [], []
    for x in model_bits.hub_pages(f"models/{repo}/tree/{commit}?recursive=true&expand=true"):
        name, day = x["path"], ((x.get("lastCommit") or {}).get("date") or "")[:10]
        size = (x.get("lfs") or {}).get("size") or x.get("size") or 0
        if name.endswith(tuple(RUNTIME)) and not (SHARD.search(name) and SHARD.search(name)[1] != "00001"):
            out.append([name, (x.get("lfs") or {}).get("oid"), day, size])
        elif name.endswith(".safetensors"):
            weights.append((day, size))
    if weights and re.search(r"(?<![a-z])mlx(?![a-z])", repo, re.I):
        out.append(["", None, max(day for day, _ in weights), sum(size for _, size in weights)])
    return out


def reason(m: dict, repo: str, name: str, sha: str | None, most: float) -> str:
    """Why no list takes a file, "" when one does."""
    ref = f"{repo}/{name}".rstrip("/")
    listed = next((f for f in m["files"] if ref_of(f) == ref), None)
    if listed:
        if sha and listed["runtime"] in ("litert-lm", "llama.cpp") and listed["shards"] == 1 and sha != listed["sha256"]:
            return "the list holds older content of it: the answers of this one are not checked"
        return f"larger than the {most / 1e9:g} GB that the Mac of the lists takes" if listed["bytes"] > most else ""
    if unread := next((u for u in m.get("unread", []) if u["ref"] == ref), None):
        return f"it could not be read: {unread['error'][:100]}"
    if name and (word := model_files.TARGETED.search(name)):
        return f"made for one chip or the browser, or a part of a model, by its name ({word[1]})"
    if not carries(repo, m["base"]):
        return "its repository does not carry the model's name"
    return {".gguf": "a quantization the lists do not take", ".pte": "an ExecuTorch file the lists do not take",
            ".onnx": "the model list holds no ONNX files", "": "an MLX folder at a width the lists do not take"}.get(
                re.sub(r"^.*(?=\.)", "", name), "a form the lists have not taken in")


def entries(d: dict, repos: dict[str, dict]) -> list[dict]:
    most = d["devices"].get("m4max", {}).get("max_file_bytes", float("inf"))
    models, out = {m["base"]: m for m in d["models"] if not m.get("retired")}, []
    for repo, r in sorted(repos.items()):
        for name, sha, day, _ in r["files"] if r["base"] in models else ():
            if why := reason(models[r["base"]], repo, name, sha, most):
                out.append({"ref": f"{repo}/{name}".rstrip("/"), "sha256": sha, "day": day, "base": r["base"], "reason": why,
                            "runtime": RUNTIME.get(re.sub(r"^.*(?=\.)", "", name), "mlx-swift")})
    return out


def read(d: dict, kept: dict, today: str) -> dict:
    """What `kept` becomes today: `files`, what was `not_read` as sentences, and the repositories as they were read."""
    bases = {m["base"].lower(): m["base"] for m in d["models"] if not m.get("retired")}
    by_name = {n: b for b in bases.values() for n in names(b)}
    repos, not_read, found = dict(kept.get("repos", {})), [], {}
    faults = (OSError, ValueError, http.client.HTTPException)
    for query in dict.fromkeys([*(f"author={a}" for a in ACCOUNTS), "filter=executorch", *sorted(f"author={b.split('/')[0]}" for b in bases.values())]):
        try:
            listing = model_bits.hub_pages(f"models?{query}&limit=1000&expand[]=sha&expand[]=tags")
        except faults as e:
            not_read.append(f"{query.split('=')[1]}: its repositories were not listed ({type(e).__name__}: {str(e)[:80]})")
            found.update({r: (x["commit"], x["base"], query) for r, x in repos.items() if x["from"] == query and r not in found})
            continue
        for x in listing:
            if x.get("sha") and x["id"] not in found and (base := base_of(x["id"], x.get("tags") or [], bases, by_name)):
                found[x["id"]] = (x["sha"], base, query)
    repos = {r: {**repos[r], "base": found[r][1], "from": found[r][2]} for r in found if r in repos}
    waits = [r for r in found if r not in repos or repos[r]["commit"] != found[r][0]]
    for repo in waits[:PER_START]:
        commit, base, query = found[repo]
        try:
            files = files_of(repo, commit)
        except faults as e:
            if not (isinstance(e, urllib.error.HTTPError) and e.code in (401, 403)):
                not_read.append(f"{repo}: its files were not read ({type(e).__name__}: {str(e)[:80]})")
                continue
            files = []      # closed to us
        repos[repo] = {"commit": commit, "base": base, "from": query, "files": files}
    if len(waits) > PER_START:
        not_read.append(f"{len(waits) - PER_START} repositories wait for the next starts, {PER_START} a start")
    return {"read_on": today, "since": kept.get("since", today), "files": entries(d, repos), "not_read": not_read, "waiting": max(0, len(waits) - PER_START), "repos": repos}


def news(before: dict, now: dict) -> list[str]:
    """One line for the files of a repository that came since the first reading; the first reading is one line in all."""
    if not before:
        kinds = collections.Counter(re.sub(r" \(.*|: .*", "", x["reason"]) for x in now["files"])
        so_far = f" so far, {now['waiting']} repositories are not read yet" if now["waiting"] else ""
        return [f"left out: {len(now['files'])} public files of the listed models are in no list{so_far} (" + "; ".join(f"{n} {k}" for k, n in kinds.most_common())
                + "); each later one gets a line"] if now["files"] else []
    old, groups = {(x["ref"], x["sha256"]) for x in before["files"]}, collections.defaultdict(list)
    for x in now["files"]:
        if x["day"] >= now["since"] and (x["ref"], x["sha256"]) not in old:
            groups[x["base"], "/".join(x["ref"].split("/")[:2]), x["reason"]].append(x["ref"].split("/", 2)[2] if x["ref"].count("/") > 1 else "the folder")
    return [f"left out: {base}: {repo}: {', '.join(files[:3])}{f' and {len(files) - 3} more' if len(files) > 3 else ''}: {why}"
            for (base, repo, why), files in groups.items()]

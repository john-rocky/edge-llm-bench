"""Local school maths plans for folders named by next/lists/files.jsonl."""
import json
from pathlib import Path
import re

import answer_check


def listed(root):
    path = Path(root) / "next/lists/files.jsonl"
    if not path.is_file():
        return
    for row in map(json.loads, path.read_bytes().splitlines()):
        if row["kind"] not in ("coreai", "mlx") or not row["mark"].startswith("sha256:"):
            continue
        source = row["from"]
        if source.startswith("hf:"):
            ref = source[3:].rstrip("/")
        else:
            # Local exports have a public model ID. Never put a home directory in a record.
            ref = next((name[5:] for name in row.get("also", []) if name.startswith("name:core-ai/")), row["id"])
        pin = dict(sha256=row["mark"][7:], ref=ref, repo="/".join(ref.split("/")[:2]), revision=row.get("revision", ""),
                   model=row["model"], runtime="mlx-swift")
        if row["kind"] == "coreai":
            if row.get("mark_of") != "main.mlirb":
                continue
            processor, = row["made_for"]
            pin.update(runtime="core-ai", backend=processor["processor"])
        yield pin


def core_pin(root, sha):
    return next((p for p in listed(root) if p["runtime"] == "core-ai" and p["sha256"] == sha), None)


def make(root, mark, folder):
    folder = Path(folder).expanduser().resolve()
    if not folder.is_dir():
        raise ValueError(f"expected a model folder: {folder}")
    prefix = mark.removeprefix("sha256:")
    matches = [p for p in listed(root) if p["sha256"].startswith(prefix)]
    if len(matches) != 1 or not re.fullmatch("[0-9a-f]{8,64}", prefix):
        raise ValueError(f"give one Core AI or MLX mark, at least eight digits: {mark}")
    pin, = matches
    mark_of = answer_check.graph_key if pin["runtime"] == "core-ai" else answer_check.content_key
    if mark_of(folder) != pin["sha256"]:
        raise ValueError(f"model contents do not match {mark}")
    plan = dict(pin, source_directory=str(folder), file="", shards=1,
                bytes=sum(p.stat().st_size for p in folder.rglob("*") if p.is_file()))
    if pin["runtime"] == "core-ai":
        plan["bundle_sha256"] = answer_check.folder_key(folder)
    if pin["runtime"] == "mlx-swift":
        plan["model_type"] = answer_check.mlx_type(folder)
    return plan

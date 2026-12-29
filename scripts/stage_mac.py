"""Stage the public models of the new Mac lists. Use a folder reserved for this command."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import quote

import compare
import measured_files
import model_bits
import model_list
import prefetch_models
import public_files
import run_mac_matrix
from bench_common import atomic_write

ROOT = prefetch_models.ROOT


def inventory():
    """The compiled catalog and additions give names. The model list and earlier measurements give content."""
    catalog = prefetch_models.catalogs()
    tracked = {(f["repo"], f["file"]): f for m in model_list.load()["models"] for f in m["files"]}
    swift = (ROOT / "ios/BenchmarkApp/Sources/Models/ModelCatalog.swift").read_text()
    folders = dict(re.findall(r'ModelInfo\(id: "(core-ai/[^"]+)",.*?coreAIAppleExport: "([^"]+)"', swift))
    exports = public_files.load(public_files.TABLE)[2]

    def resolve(row):
        _, runtime, mid, task, *options = row.split()
        opts = dict(word.split("=", 1) for word in options)
        if runtime == "core-ai":
            item = exports[mid]
            return dict(repo=item["repository"], revision=item["revision"], file=item["file"],
                        sha256=item["sha256"], runtime=runtime, model_id=mid, folder=folders[mid])
        if runtime == "onnxruntime-genai":
            return dict(repo=mid, revision=opts["revision"], file=opts["file"], runtime=runtime, model_id=mid)
        if runtime == "litert-lm-python":
            f = measured_files.content_at(mid, opts["file"], opts["revision"])
            if not f:
                raise ValueError("no matching pin")
            return dict(f, model_id=mid, runtime=runtime, ref=mid, shards=1)
        arm = "mlx-swift" if runtime == "mlx-lm" else runtime
        entry = catalog[arm, mid]
        repo, name = entry["hfRepoId"], entry.get("primaryFile", "")
        f = tracked.get((repo, name))
        if not f and name:
            f = dict(measured_files.recorded(repo, name), shards=1)
        if not f and arm == "mlx-swift":
            rev = measured_files.recorded(repo, "config.json")["revision"]
            members = measured_files.names_at(repo, rev)
            hashes = {n: p["sha256"] for n, p in members.items()
                      if n.endswith(".safetensors") or n in model_bits.MLX_SIDE_FILES}
            f = dict(repo=repo, file="", revision=rev, sha256=model_bits.content_key(hashes),
                     bytes=sum(p["bytes"] for p in members.values()))
        if not f or opts.get("revision", f["revision"]) != f["revision"] or opts.get("file"):
            raise ValueError("no matching pin")
        return dict(f, model_id=mid, runtime=arm, ref=mid)
    return resolve


def require_room(root, size):
    if shutil.disk_usage(root).free < 25_100_000_000 + size:
        raise OSError("disk reserve")


def export_files(root, f, check):
    """Keep a manifest of the exact Hub commit. Small Git files have a blob ID instead of an LFS digest."""
    manifest = root / (f["folder"] + "-" + f["revision"] + ".json")
    if manifest.exists():
        files = json.loads(manifest.read_text())
    elif check:
        raise ValueError("missing export manifest")
    else:
        info = model_bits.hub_json(f"models/{f['repo']}/revision/{f['revision']}?blobs=true")
        if info["sha"] != f["revision"]:
            raise ValueError("wrong Core AI revision")
        prefix = str(Path(f["file"]).parent.parent) + "/"
        files = {}
        for item in info["siblings"]:
            name = item["rfilename"]
            if name.startswith(prefix):
                files[name] = dict(bytes=item["size"], sha256=(item.get("lfs") or {}).get("sha256"),
                                   git=item.get("blobId"))
    if files[f["file"]]["sha256"] not in (None, f["sha256"]):
        raise ValueError("Core AI file differs from the public table")
    files[f["file"]]["sha256"] = f["sha256"]
    return manifest, files


def matches(path, pin):
    if not path.is_file() or path.stat().st_size != pin["bytes"]:
        return False
    if not pin["sha256"]:
        # Git names a small file by the contents of its blob, including the header.
        data = path.read_bytes()
        if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != pin["git"]:
            return False
        pin["sha256"] = hashlib.sha256(data).hexdigest()
        return True
    return measured_files.sha256_of(path) == pin["sha256"]


def folder(root, f, check):
    core = f["runtime"] == "core-ai"
    if core:
        manifest, files = export_files(root, f, check)
        prefix = Path(f["file"]).parent.parent
        dest = root / "core-ai" / f["folder"]
    else:
        prefix = Path(f["file"])
        dest = compare.snapshot(f) / prefix
        files = {name: pin for name, pin in measured_files.names_at(f["repo"], f["revision"]).items()
                 if name.startswith(str(prefix) + "/")}
    for name, pin in files.items():
        relative = Path(name).relative_to(prefix)
        if ".." in relative.parts or relative.is_absolute():
            raise ValueError("invalid model path")
        target = dest / relative
        if matches(target, pin):
            continue
        if check:
            raise ValueError("missing or changed " + name)
        require_room(root, pin["bytes"])
        target.parent.mkdir(parents=True, exist_ok=True)
        url = f"{model_bits.HUB}/{f['repo']}/resolve/{f['revision']}/{quote(name)}"
        with model_bits.open_hub(url) as source, atomic_write(target, "wb") as out:
            shutil.copyfileobj(source, out, 2**20)
        if not matches(target, pin):
            raise ValueError("wrong content " + name)
    needed = ["metadata.json", Path(f["file"]).relative_to(prefix)] if core else ["genai_config.json", "model.onnx"]
    if not all(str(prefix / n) in files and (dest / n).is_file() for n in needed):
        raise ValueError("incomplete folder")
    if core and not check:
        with atomic_write(manifest) as out:
            json.dump(files, out)


def stage(root, f, check=False):
    if f["runtime"] in ("core-ai", "onnxruntime-genai"):
        return folder(root, f, check)
    source = compare.snapshot(f)
    dest = run_mac_matrix.artifact_directory(root / "models", f)
    if check:
        if not compare.verified_source(f, dest):
            raise ValueError("missing or changed model")
    else:
        if not compare.verified_source(f, source):
            require_room(root, f["bytes"] + 100_000_000)
            compare.fetch_published(f)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not f["file"]:
            if not dest.exists():
                dest.unlink(missing_ok=True)
                dest.symlink_to(source)
        else:
            for name in model_list.shards(f):
                path = dest / name
                path.parent.mkdir(parents=True, exist_ok=True)
                if not path.exists() or not path.samefile(source / name):
                    path.unlink(missing_ok=True)
                    compare.link_file(source / name, path)
    if not f["file"] and not dest.samefile(source):
        raise ValueError("missing or changed model")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cells", nargs="+", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--check", action="store_true", help="check the staged files offline")
    parser.add_argument("--report", type=Path, help="write each Mac row and any problem as JSON")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not args.check:
        root.mkdir(parents=True, exist_ok=True)
    os.environ.update(HF_HUB_CACHE=str(root / "hub"), BENCH_MODELS_DIR=str(root / "models"))
    resolve = inventory()
    done, report = {}, {}
    for path in args.cells:
        for row in run_mac_matrix.mac_rows(path):
            try:
                f = resolve(row)
                key = f["runtime"], f["model_id"], f["revision"], f["file"]
                if key not in done:
                    print(*key, flush=True)
                    try:
                        stage(root, f, args.check)
                        done[key] = ""
                    except Exception as exc:
                        print(f"{row}: {exc}", file=sys.stderr)
                        done[key] = "disk reserve" if str(exc) == "disk reserve" else "missing or changed file"
                report[row] = done[key]
            except (KeyError, ValueError, TypeError) as exc:
                print(f"{row}: {exc}", file=sys.stderr)
                report[row] = "unknown pin"
    if args.report:
        with atomic_write(args.report) as out:
            json.dump(report, out)
    return int(not report or any(report.values()))


if __name__ == "__main__":
    sys.exit(main())

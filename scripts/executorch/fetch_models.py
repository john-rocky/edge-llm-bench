#!/usr/bin/env python3
"""Stage pinned ExecuTorch models in ET_MODEL_DIR (default: models/executorch)."""
import argparse
from contextlib import ExitStack
import hashlib
from http.client import HTTPException
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import quote
from urllib.request import Request, urlopen

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "android/bench"))
import parsers  # noqa: E402

DOC = "docs/executorch-arm-v1.md"


def cells_names(path):
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        # The cloud week enables these rows on request.
        cols = line.removeprefix("#executorch:").partition("#")[0].split()
        if cols[1:2] != ["executorch"]:
            continue
        file = next((option[5:] for option in cols[4:] if option.startswith("file=")), "")
        if not file.endswith(".pte"):
            raise ValueError(f"{path}:{number}: ExecuTorch row needs file=<name>.pte")
        yield Path(file).stem


def existing(path, pin):
    if not path.exists() and not path.is_symlink():
        return False
    if not path.is_file():
        raise ValueError(f"{path} already exists and is not a regular file. It was left alone.")
    size, digest = path.stat().st_size, parsers._sha256(path)
    if (size, digest) != (pin["bytes"], pin["sha256"]):
        raise ValueError(f"{path} already exists with different content ({size} bytes, sha256 {digest}). It was left alone.")
    return True


def has_recipe(path, alias, entry):
    """A recipe that an export wrote for the same .pte says more than the one from the list, and stays."""
    if not path.exists() and not path.is_symlink():
        return False
    try:
        recipe = json.loads(path.read_text(encoding="utf-8"))
        same = recipe["pte_sha256"] == entry["sha256"] and not parsers.executorch_recipe_problems(alias, recipe)
    except (OSError, ValueError, KeyError, TypeError):
        same = False
    if not same:
        raise ValueError(f"{path} already exists and is not the recipe of this file. It was left alone.")
    return True


def verified_copy(path, source, pin, temps):
    digest, size = hashlib.sha256(), 0
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".part", delete=False) as out:
        temp = Path(out.name)
        temps.callback(temp.unlink, missing_ok=True)
        while chunk := source.read(1 << 20):
            size += len(chunk)
            digest.update(chunk)
            out.write(chunk)
            if size > pin["bytes"]:
                raise ValueError(f"{path.name}: expected {pin['bytes']} bytes, received more")
    if size != pin["bytes"] or digest.hexdigest() != pin["sha256"]:
        raise ValueError(f"{path.name}: expected {pin['bytes']} bytes and sha256 {pin['sha256']}, "
                         f"got {size} bytes and sha256 {digest.hexdigest()}")
    return temp


def hub_url(entry, file):
    return f"https://huggingface.co/{quote(entry['repo'])}/resolve/{quote(entry['revision'], safe='')}/{quote(file)}"


def stage(name, entry, directory, dry_run, opener):
    pte = f"{name}.pte"
    if Path(entry["file"]).name != pte:
        raise ValueError(f"{name}: the catalog path must end in {pte}")
    tokenizer = f"{name}.{Path(entry['tokenizer']['file']).name}"
    alias = entry["recipe"]
    recipe = parsers.executorch_published_recipe(entry, pte, parsers.EXECUTORCH_RECIPES[alias], tokenizer)
    problems = parsers.executorch_recipe_problems(alias, recipe)
    if problems:
        raise ValueError(", ".join(problems))
    sidecar = (json.dumps(recipe, indent=2) + "\n").encode("utf-8")
    sidecar_pin = {"sha256": hashlib.sha256(sidecar).hexdigest(), "bytes": len(sidecar)}
    files = [(directory / tokenizer, entry["tokenizer"], hub_url(entry, entry["tokenizer"]["file"])),
             (directory / f"{name}.recipe.json", sidecar_pin, None),
             (directory / pte, entry, hub_url(entry, entry["file"]))]
    missing = []
    for path, pin, url in files:
        if existing(path, pin) if url else has_recipe(path, alias, entry):
            print(f"Already staged: {path}")
        else:
            missing.append((path, pin, url))
    if dry_run:
        for path, pin, url in missing:
            print(f"Would fetch {url} ({pin['bytes']} bytes) to {path}" if url else f"Would write {path}")
        return
    if not missing:
        return
    directory.mkdir(parents=True, exist_ok=True)
    with ExitStack() as temps:
        ready = []
        for path, pin, url in missing:
            source = (opener(Request(url, headers={"User-Agent": "edge-llm-bench/1.0"}), timeout=120)
                      if url else io.BytesIO(sidecar))
            with source:
                ready.append((verified_copy(path, source, pin, temps), path, pin))
        for temp, path, pin in ready:
            # An atomic link also refuses a destination created while the download ran.
            try:
                os.link(temp, path)
            except FileExistsError:
                if not existing(path, pin):
                    raise
            print(f"Staged: {path}")


def main(argv=None, opener=urlopen):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("names", nargs="*", metavar="NAME", help=".pte stems or filenames (default: all public files)")
    ap.add_argument("--cells", type=Path, metavar="FILE", help="take the ExecuTorch files named in this cells list")
    ap.add_argument("--dry-run", action="store_true", help="show the plan without downloading or writing")
    args = ap.parse_args(argv)
    try:
        catalog = parsers.executorch_files(REPO)
        listed = list(cells_names(args.cells)) if args.cells else []
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    explicit = [name.removesuffix(".pte") for name in args.names]
    names = explicit + listed if args.names or args.cells else catalog
    directory = Path(os.environ.get("ET_MODEL_DIR") or REPO / "models/executorch").expanduser()
    failed = False
    for name in dict.fromkeys(names):
        if name not in catalog:
            print(f"{name}.pte is not public in the file list. Export it using {DOC}#recipes.", file=sys.stderr)
            failed |= name in explicit
            continue
        try:
            stage(name, catalog[name], directory, args.dry_run, opener)
        except (OSError, HTTPException, KeyError, ValueError) as exc:
            print(f"Error staging {name}: {exc}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())

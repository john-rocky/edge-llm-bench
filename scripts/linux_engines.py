#!/usr/bin/env python3
"""Fetch the published Linux x86-64 builds of the engines and run only SHA-256 verified files.

  python3 scripts/linux_engines.py                        # the pinned releases and the others on record
  python3 scripts/linux_engines.py --register llama.cpp b13368
  python3 scripts/linux_engines.py --register litert-lm v0.21.0

The pin registry (environment.lock.json, android/engine-pins.json) names the pinned tag; ops/linux-engines.json
names each tag's Linux file and its SHA-256. --register adds a release there with the size and the digest its publisher lists (GitHub's
for the llama.cpp archive, PyPI's for the LiteRT-LM wheel): no pin moves. The weekly list (scripts/run_linux_week.py)
measures a registered release beside the pin where the list has a beside=TAG row for it. A pin bump to a tag that is not
registered stops the Linux arm.
"""
import argparse
import contextlib
from http.client import HTTPException
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen
import zipfile

from answer_check import sha256

ROOT = Path(__file__).resolve().parents[1]
LLAMA = "llama.cpp"
LITERT = "litert-lm"
REGISTRY = ROOT / "ops/linux-engines.json"
# {release tag: its Linux x86-64 file}, of each engine. LiteRT-LM is the wheel of its Python package: the release's own
# litert_lm_main.linux_x86_64 is not used (v0.21.0's lists --num_iterations and --benchmark_prefill_tokens but ignores
# them, and answers its default prompt once).
_FILES = json.loads(REGISTRY.read_text())
LLAMA_LINUX, LITERT_LINUX = _FILES[LLAMA], _FILES[LITERT]
LITERT_PYTHON = (3, 11)  # the package's Requires-Python
# a library that llama.cpp's file takes from the system and a small system lacks -> its package in Ubuntu and Debian
LIBRARIES = {"libgomp.so.1": "libgomp1"}
NAMES = {LITERT: "LiteRT-LM", LLAMA: "llama.cpp"}


def releases():
    """{runtime: published Linux x86-64 file} at the tags the registry pins."""
    arms = json.loads((ROOT / "environment.lock.json").read_text())["arms"]
    tags = json.loads((ROOT / "android/engine-pins.json").read_text())["android_pins"]
    if not (arms[LLAMA]["tag"] == tags[LLAMA] and arms[LITERT]["mac"]["tag"] == tags[LITERT]):
        raise ValueError("the pin registries disagree on the llama.cpp or LiteRT-LM tag")
    found = {}
    for runtime, table in ((LLAMA, LLAMA_LINUX), (LITERT, LITERT_LINUX)):
        tag = tags[runtime]
        if tag not in table:
            raise ValueError(f"{runtime} {tag}: no Linux x86-64 file in ops/linux-engines.json "
                             f"(scripts/linux_engines.py --register {runtime} {tag})")
        found[runtime] = dict(tag=tag, **table[tag])
    return found


def version_key(tag):
    """b13368 -> (13368,), v0.21.0 -> (0, 21, 0)."""
    if not re.fullmatch(r"b\d+|v\d+\.\d+\.\d+", tag):
        raise ValueError(f"not a release tag: {tag}")
    return tuple(map(int, re.findall(r"\d+", tag)))


def beside(runtime, tag):
    """The Linux file of a release that a list names beside the pinned one."""
    table = LLAMA_LINUX if runtime == LLAMA else LITERT_LINUX
    if tag not in table:
        raise ValueError(f"{runtime} {tag} is not in ops/linux-engines.json")
    if tag == releases()[runtime]["tag"]:
        raise ValueError(f"{runtime} {tag} is the pinned release")
    return dict(tag=tag, **table[tag])


def read_json(url):
    with urlopen(url, timeout=60) as source:
        return json.load(source)


def published(runtime, tag):
    """The Linux x86-64 file of a release as its publisher lists it: name, size, SHA-256, address."""
    version_key(tag)
    if runtime == LLAMA:
        name = f"llama-{tag}-bin-ubuntu-x64.tar.gz"
        assets = read_json(f"https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/{tag}")["assets"]
        found = [(a["name"], a["size"], a["browser_download_url"], (a.get("digest") or "").removeprefix("sha256:"))
                 for a in assets if a["name"] == name]
    else:
        files = read_json(f"https://pypi.org/pypi/litert-lm-api/{tag.removeprefix('v')}/json")["urls"]
        found = [(f["filename"], f["size"], f["url"], f["digests"]["sha256"]) for f in files
                 if re.search(r"manylinux\w*_x86_64\.whl$", f["filename"]) and not f.get("yanked")]
    if len(found) != 1:
        raise ValueError(f"{runtime} {tag}: {len(found)} Linux x86-64 files published, one expected")
    name, size, url, digest = found[0]
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError(f"{runtime} {tag}: its publisher lists no SHA-256 for {name}")
    return dict(artifact=name, bytes=size, artifact_sha256=digest, url=url)


def register(runtime, tag, registry=REGISTRY):
    """Add a release; the registry changes whole or not at all. A tag on record never changes its digest."""
    files = json.loads(registry.read_text())
    asset = published(runtime, tag)
    old = files[runtime].get(tag)
    if old and old["artifact_sha256"] != asset["artifact_sha256"]:
        raise ValueError(f"{runtime} {tag}: on record with SHA-256 {old['artifact_sha256']}, published now with "
                         f"{asset['artifact_sha256']}")
    if old:
        return False
    files[runtime][tag] = asset
    part = registry.with_name(registry.name + ".part")
    part.write_text(json.dumps(files, indent=2) + "\n")
    os.replace(part, registry)
    return True


def cache_folder():
    return Path.home() / ".cache/edge-llm-bench/linux-cpu"


def missing(assets):
    """Those of the published files that are not on this computer yet."""
    return [asset for asset in assets if not (cache_folder() / asset["tag"] / asset["artifact"]).is_file()]


def damaged(asset):
    """The published file on this computer, when it is not whole."""
    path = cache_folder() / asset["tag"] / asset["artifact"]
    return path if path.is_file() and sha256(path) != asset["artifact_sha256"] else None


def fetch(runtimes, again, say=print):
    """Download the engines that are not here, check every one and see that it starts on this system -> its names. `again`:
    the command that comes here. What stops it is one line that says what to do."""
    import bench_setup
    assets, names = releases(), []
    if LITERT in runtimes:
        require_python(again)
    if LLAMA in runtimes:
        require_libraries(again)
    for runtime in runtimes:
        asset = assets[runtime]
        name = f"{NAMES[runtime]} {asset['tag']}"
        try:
            if broken := damaged(asset):
                say(f"The program {name} on this computer is damaged.")
                broken.unlink()
            if missing([asset]):
                say(f"Downloading the program {name} ({bench_setup.megabytes(asset['bytes'])})")
            download(asset, cache_folder())
        except (OSError, HTTPException) as exc:
            if getattr(exc, "errno", None) in bench_setup.FULL:
                raise ValueError(f"The disk is full: free some space, then run {again} again.") from exc
            raise ValueError(bench_setup.network_reason(exc, asset["artifact"], again)) from exc
        try:
            with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()):
                install(runtime, asset, Path(temp), again)
        except OSError as exc:
            if exc.errno not in bench_setup.FULL:
                raise
            raise ValueError(f"The folder for temporary files, {tempfile.gettempdir()}, is full. Free some space there, or put "
                             f"TMPDIR=/another/folder in front of the command, then run {again} again.") from exc
        names.append(name)
    return names


def download(asset, cache):
    name, url = asset["artifact"], asset["url"]
    folder = cache / asset["tag"]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if not path.exists():
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            part = Path(temp) / name
            with urlopen(url, timeout=120) as source, part.open("wb") as target:
                shutil.copyfileobj(source, target)
            if sha256(part) != asset["artifact_sha256"]:
                raise ValueError(f"{url}: release SHA-256 mismatch")
            part.replace(path)
    if sha256(path) != asset["artifact_sha256"]:
        raise ValueError(f"{path} is damaged. To load it again: ./bench setup")
    return path


def engine_env(runtime, program):
    """The engine's environment, independent of shell overrides: the libraries shipped beside llama-server, or the
    unpacked LiteRT-LM package and no other installed one."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("LLAMA_ARG_", "GGML_", "LD_", "PYTHON", "OMP_", "GOMP_", "KMP_"))}
    if runtime == LITERT:
        return dict(env, PYTHONPATH=str(program), PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
    return dict(env, LD_LIBRARY_PATH=str(program.parent))


def require_python(command="the command"):
    if sys.version_info < LITERT_PYTHON:
        needed = ".".join(map(str, LITERT_PYTHON))
        raise ValueError(f"LiteRT-LM on Linux needs Python {needed} or newer and this is {'.'.join(map(str, sys.version_info[:2]))}. "
                         f"Install a newer one and put its name first: python{needed} {command}")


def library_reason(name, again):
    package = f" (Ubuntu, Debian: sudo apt install {LIBRARIES[name]})" if name in LIBRARIES else ""
    return (f"llama.cpp needs the library {name}, which this computer does not have: install the package that holds it{package}, "
            f"then run {again} again.")


def require_libraries(again):
    """Stop when this system's loader does not find one of LIBRARIES. Told to load them into a shell, it names on stderr
    those it cannot open."""
    asked = subprocess.run(["/bin/sh", "-c", ":"], env={"LD_PRELOAD": " ".join(LIBRARIES)}, stderr=subprocess.PIPE, text=True)
    for name in LIBRARIES:
        if f"object '{name}' from LD_PRELOAD cannot be preloaded" in asked.stderr:
            raise ValueError(library_reason(name, again))


def install(runtime, asset, directory, again="./bench setup"):
    """(llama-server or the LiteRT-LM package's folder, version it reports), unpacked from the verified file."""
    if runtime == LITERT:
        require_python()
    path = download(asset, cache_folder())
    tag = asset["tag"]
    if runtime == LITERT:
        package = directory / "litert-lm-package"
        with zipfile.ZipFile(path) as archive:
            archive.extractall(package)
        metadata, = package.glob("*.dist-info/METADATA")
        version = re.search(r"^Version: (\S+)$", metadata.read_text(), re.M)
        if not version or "v" + version[1] != tag:
            raise ValueError(f"unexpected LiteRT-LM package version: {version and version[1]}")
        return package, tag
    with tarfile.open(path) as archive:     # Python has the filter from 3.11.4 on, and Debian 12 has 3.11.2
        archive.extractall(directory, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    binary = directory / f"llama-{tag}" / "llama-server"
    try:
        output = subprocess.check_output([binary, "--version"], env=engine_env(runtime, binary),
                                         text=True, errors="replace", stderr=subprocess.STDOUT, timeout=30)
    except subprocess.CalledProcessError as exc:  # a small system without a library, or one that is too old
        said = (exc.output or str(exc)).strip()
        if lacks := re.search(r"error while loading shared libraries: (\S+): cannot open shared object file", said):
            raise ValueError(library_reason(lacks[1], again)) from exc
        raise ValueError(f"llama.cpp {tag} does not start on this system: {said}") from exc
    match = re.search(r"\bbuild (\d+), commit ([0-9a-f]+)", output)
    if not match or "b" + match[1] != tag:
        raise ValueError(f"unexpected llama-server version: {output.strip()}")
    print(f"llama-server {tag} commit {match[2]}")
    return binary, "b" + match[1]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--register", nargs=2, metavar=("ENGINE", "TAG"))
    args = parser.parse_args(argv)
    try:
        if args.register:
            runtime, tag = args.register
            if runtime not in (LLAMA, LITERT):
                raise ValueError(f"{runtime}: {LLAMA} or {LITERT}")
            print(f"{runtime} {tag}: " + ("registered" if register(runtime, tag) else "on record already"))
            return 0
        for runtime, pinned in releases().items():
            others = sorted(set(_FILES[runtime]) - {pinned["tag"]}, key=version_key)
            print(f"{runtime}: pinned {pinned['tag']}" + (f", also on record {', '.join(others)}" if others else ""))
    except (OSError, ValueError, KeyError) as exc:
        print(f"linux_engines: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

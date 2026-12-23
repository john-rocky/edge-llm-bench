"""Fetch the pinned engines' published Linux x86-64 builds and run only SHA-256 verified files.

The pin registry (environment.lock.json, android/engine-pins.json) names the tag. The digest of each
tag's Linux file is recorded here, so a pin bump stops the Linux arm until the new digest is added.
"""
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
# llama.cpp release tag -> its Ubuntu x64 archive and the SHA-256 GitHub publishes for it
# (read from the release's asset digest on 2026-12-22).
LLAMA_LINUX = {
    "b13368": {"artifact": "llama-b13368-bin-ubuntu-x64.tar.gz", "bytes": 24_501_903,
               "artifact_sha256": "20bc773e5520fd593df1cd7f51d9845f4b7e565296fbda940db739727358ba83",
               "url": "https://github.com/ggml-org/llama.cpp/releases/download/b13368/"
                      "llama-b13368-bin-ubuntu-x64.tar.gz"},
}
# LiteRT-LM tag -> the wheel of its Python package for Linux x86-64 and the SHA-256 PyPI publishes for it (read on
# 2026-12-22). The release's own litert_lm_main.linux_x86_64 is not used: v0.21.0's lists --num_iterations and
# --benchmark_prefill_tokens but ignores them, and answers its default prompt once.
LITERT_LINUX = {
    "v0.21.0": {"artifact": "litert_lm_api-0.21.0-py3-none-manylinux_2_27_x86_64.whl", "bytes": 31_594_965,
                "artifact_sha256": "abd1741a9236016f6d43d0ee64a5bc9e40752181021a314eaac48e2879656709",
                "url": "https://files.pythonhosted.org/packages/b8/47/"
                       "c273b02d2f0bd97fc90707d18ed99918ade660f8d5d5a7a7142a25c6c223/"
                       "litert_lm_api-0.21.0-py3-none-manylinux_2_27_x86_64.whl"},
}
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
            raise ValueError(f"{runtime} {tag}: no Linux x86-64 file recorded in scripts/linux_engines.py")
        found[runtime] = dict(tag=tag, **table[tag])
    return found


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
           if not k.startswith(("LLAMA_ARG_", "GGML_", "LD_", "PYTHON", "OMP_", "GOMP_"))}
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
                                         text=True, stderr=subprocess.STDOUT, timeout=30)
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

#!/usr/bin/env python3
"""Which yardstick program a Mac run uses, and which engine versions its records name.

compare.py, doctor.py and bench_matrix_mac.sh all ask here. The order:

  1. $YS_BIN
  2. this checkout's own build: $DD_MAC, else .build/dd-mac (scripts/build_yardstick_mac.sh)
  3. the released program that `./bench setup mac` unpacked: .build/downloaded/<archive name>/

A record's engine versions come from the program that ran: the engine-pins.json beside it. A release has it there, and
build_yardstick_mac.sh puts it there. For a build without one it is ios/BenchmarkApp/Vendored/engine-pins.json of the
checkout the program lies in, which need not be this one. With neither, the records name no version.
BENCH_ENGINE_PINS_FILE, when set, names the file for any program.

A second program, the one a beside=<tag> line runs in the same session (scripts/mac_beside.py), lies under .build/beside/,
a folder the order above never reads, so that it can never be taken for the pinned program. For LiteRT-LM it is a released
one (`./bench setup mac --beside <tag>`), for MLX Swift one built here (scripts/build_mac_beside.py), for llama.cpp either.

  python3 scripts/mac_program.py     # two lines for the shell runner: the program, its engine-pins.json (or empty)
  python3 scripts/mac_program.py --litert-build PINS     # the LiteRT-LM of an engine-pins.json: v0.21.0, or v0.21.0-metal
"""
import contextlib
import json
import mmap
import os
from pathlib import Path
import re
import sys
from typing import NamedTuple, Optional

ROOT = Path(__file__).resolve().parents[1]
SETUP = "./bench setup mac"
PLATFORM = "macos-arm64"
# The program's engine-pins.json keys, as the reports name them.
NAMES = {"litert-lm": "LiteRT-LM", "llama.cpp": "llama.cpp", "mlx-swift": "mlx-swift-lm"}
# The runtimes whose second program can be built here (scripts/build_mac_beside.py), each with the key of its entries in
# ops/beside-pins.json. A plain "llama.cpp" there would speak for the phones too: session_check.py then wants every release
# that an Android line runs beside the pin in this file.
OWN_BUILDS = {"mlx-swift": "mlx-swift", "llama.cpp": "llama.cpp-mac"}


class Program(NamedTuple):
    path: Path
    pins: Optional[Path]  # None: no file says which engines it was built with
    source: str  # "YS_BIN", "own build" or "release"


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def release_root(root=ROOT):
    return Path(root) / ".build" / "downloaded"


def beside_root(root=ROOT):
    """Where the second programs lie: apart from release_root(), which unpacked() reads for the pinned one."""
    return Path(root) / ".build" / "beside"


def pinned_tag(root=ROOT):
    """The LiteRT-LM version this checkout measures on a Mac."""
    return read_json(Path(root) / "environment.lock.json")["arms"]["litert-lm"]["mac"]["tag"]


def version_key(tag):
    return [int(part) for part in re.findall(r"\d+", tag)]


def release_index(root=ROOT):
    index = read_json(Path(root) / "releases" / "index.json")
    if index["schema"] != 1:
        raise ValueError(f"releases/index.json has schema {index['schema']}, this checkout reads 1")
    return index


def released_archive(root=ROOT):
    """(version, release, archive) of releases/index.json for the pinned LiteRT-LM version; when no release carries it
    yet, for the newest older one."""
    index = release_index(root)
    pinned = pinned_tag(root)
    builds = {tag: variants["standard"] for tag, variants in index["latest"].get(PLATFORM, {}).items()
              if "standard" in variants and version_key(tag) <= version_key(pinned)}
    if not builds:
        raise ValueError(f"releases/index.json names no Mac program for LiteRT-LM {pinned} or older")
    version = max(builds, key=version_key)
    release = next(r for r in index["releases"] if r["tag"] == builds[version]["tag"])
    archives = [a for a in release["archives"] if a["name"] in builds[version]["archives"]]
    return version, release, next((a for a in archives if a.get("default")), archives[0])


def runtime_of_tag(tag):
    """The runtime a beside=<tag> of the Mac program names: v0.21.0 LiteRT-LM, b13368 llama.cpp, 0.33.0 MLX Swift."""
    return "llama.cpp" if tag.startswith("b") else "litert-lm" if tag.startswith("v") else "mlx-swift"


def own_builds(version, root=ROOT):
    """(folder, its BUILD.json) of every program with this release of MLX Swift or llama.cpp that scripts/build_mac_beside.py
    built, the newest first."""
    found, runtime = [], runtime_of_tag(version)
    for folder in sorted(beside_root(root).glob(f"own-{runtime}-{version}-*"), key=lambda f: f.stat().st_mtime, reverse=True):
        try:
            said = read_json(folder / "BUILD.json")
        except (OSError, ValueError):
            continue
        if said.get(runtime) == version:
            found.append((folder, said))
    return found


def registered(version, root=ROOT):
    """What ops/beside-pins.json says of the program with this release that was built here, or {}."""
    try:
        return read_json(Path(root) / "ops/beside-pins.json").get(OWN_BUILDS.get(runtime_of_tag(version)), {}).get(version) or {}
    except (OSError, ValueError):
        return {}


def beside_archive(runtime, tag, root=ROOT, index=None):
    """(release, archive) of the newest published Mac program that holds LiteRT-LM or llama.cpp at exactly `tag`. LiteRT-LM
    is the engine library's version, which the index names per archive ("latest"); llama.cpp is the release's."""
    if index is None:
        local = os.environ.get("BENCH_RELEASES_INDEX")
        index = read_json(local) if local and Path(local).is_file() else release_index(root)
    if runtime == "litert-lm":
        choice = index["latest"].get(PLATFORM, {}).get(tag, {}).get("standard")
        found = [(r, a) for r in index["releases"] if choice and r["tag"] == choice["tag"]
                 for a in r["archives"] if a["name"] in choice["archives"]]
    else:
        found = [(r, a) for r in sorted(index["releases"], key=lambda r: r["tag"], reverse=True)
                 if r["platform"] == PLATFORM and r["engines"].get(runtime, {}).get("version") == tag
                 for a in r["archives"]]
        found = [(r, a) for r, a in found if r is found[0][0]]
    if not found:
        raise ValueError(f"releases/index.json names no Mac program with {NAMES[runtime]} {tag}")
    default = next((pair for pair in found if pair[1].get("default")), None)
    if default is None and runtime == "litert-lm" and len(found) > 1:
        # one engine version built for two GPU backends (v0.20.2): which one the pair compares is no choice of a script
        raise ValueError(f"releases/index.json names several Mac programs with LiteRT-LM {tag} and none as the default: "
                         + ", ".join(a["name"] for _, a in found))
    return default or found[0]


def folder_name(archive):
    return archive["name"][:-len(".tar.gz")]


def unpacked(root=ROOT):
    """The released program to run: the archive this checkout's index names, else the one set up last (a checkout
    that moved on keeps running the program it has). None without one."""
    folders = [f for f in release_root(root).glob("[!.]*") if (f / "yardstick").is_file()]
    if not folders:
        return None
    try:
        wanted = release_root(root) / folder_name(released_archive(root)[2])
    except (OSError, ValueError, KeyError, StopIteration, IndexError):
        wanted = None
    return wanted if wanted in folders else max(folders, key=lambda f: f.stat().st_mtime)


def pins_of(program):
    """The engine-pins.json of a program: the file beside it, else that of the checkout it lies in, else None."""
    beside = program.parent / "engine-pins.json"
    if beside.is_file():
        return beside
    checkout = next((folder for folder in program.parents if (folder / "environment.lock.json").is_file()), None)
    vendored = checkout and checkout / "ios" / "BenchmarkApp" / "Vendored" / "engine-pins.json"
    return vendored if vendored and vendored.is_file() else None


def find(root=ROOT, env=None):
    """The Program a Mac run uses, or None when there is none. A $YS_BIN that names no file is an error."""
    env = os.environ if env is None else env
    root = Path(root)
    given = env.get("YS_BIN")
    if given:
        path, source = Path(given).expanduser(), "YS_BIN"
        if not path.is_file():
            raise ValueError(f"YS_BIN names no file: {path}. Correct it, or unset it and run {SETUP}")
    else:
        path = Path(env.get("DD_MAC") or root / ".build" / "dd-mac") / "Build" / "Products" / "Release" / "yardstick"
        source = "own build"
        if not path.is_file():
            folder = unpacked(root)
            if folder is None:
                return None
            path, source = folder / "yardstick", "release"
    path = path.resolve()
    named = env.get("BENCH_ENGINE_PINS_FILE")
    return Program(path, Path(named) if named else pins_of(path), source)


def released(program):
    """A program out of a published archive, wherever it lies. It puts LiteRT-LM's caches into $BENCH_LITERT_CACHE_DIR;
    an own build does not read that name (MediaPipeRuntime.swift, YARDSTICK_MAC_RELEASE)."""
    return (program.path.parent / "BUNDLE.sha256").is_file()


def keeps_the_model(program):
    """Does LiteRT-LM's own benchmark keep its model loaded from run to run in this program, as the other engines' do? Such a
    program writes that into its records, with a word that stands in its file. None = the file cannot be read."""
    import prompt_clock  # here, not above: the shell runners take this file alone
    word = prompt_clock.ONE_ENGINE.lstrip("+").encode()
    try:
        with program.path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return data.find(word) >= 0
    except (OSError, ValueError):  # ValueError: an empty file
        return None


def knows(program, option):
    """Does a program know an option? False where the file cannot be read."""
    try:
        with program.path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return data.find(option.encode()) >= 0
    except (OSError, ValueError):  # ValueError: an empty file
        return False


def temporary_folder():
    """Where a Mac program writes without another word: macOS's folder for this user, whatever $TMPDIR says."""
    with contextlib.suppress(OSError):  # not a Mac
        folder = os.confstr(65537)      # _CS_DARWIN_USER_TEMP_DIR, which Python has no name for
        if folder:
            return folder
    return os.environ.get("TMPDIR") or "/tmp"


def runner_env(program):
    """NAME=VALUE for the shell runner, so that it runs this program with its own versions. The runner finds this
    checkout's build itself."""
    if program is None or program.source == "own build":
        return []
    return [f"YS_BIN={program.path}", *([f"BENCH_ENGINE_PINS_FILE={program.pins}"] if program.pins else [])]


def versions(pins_file):
    """{engine: version} of an engine-pins.json for the engines a comparison runs; {} when it cannot be read."""
    try:
        pins = read_json(pins_file)
        return {engine: pins[engine]["version"] for engine in NAMES if engine in pins}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def litert_build(pins_file):
    """The LiteRT-LM of a program as a cells file names it: the release, with -metal where its engine-pins.json says that the library is the
    build of the release's source with the Metal backend. "" when the file cannot be read."""
    from bench_common import METAL_FLAG
    try:
        pin = read_json(pins_file)["litert-lm"]
        return pin["version"] + ("-metal" if METAL_FLAG.search(pin.get("artifact_mac") or pin.get("artifact") or "") else "")
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def checkout_versions(root=ROOT):
    """{engine: version} this checkout pins for the Mac; {} when its lock file cannot be read."""
    try:
        arms = read_json(Path(root) / "environment.lock.json")["arms"]
        return {"litert-lm": arms["litert-lm"]["mac"]["tag"], "llama.cpp": arms["llama.cpp"]["tag"],
                "mlx-swift": arms["mlx-swift-lm"]["mac"]["revision"]}
    except (OSError, ValueError, KeyError):
        return {}


def text(found):
    return ", ".join(f"{NAMES[engine]} {version[:9] if re.fullmatch('[0-9a-f]{40}', version) else version}"
                     for engine, version in found.items())


def other_pins(found, root=ROOT):
    """"This checkout expects …" with the engines it pins at another version than `found`, or ""."""
    pinned = checkout_versions(root)
    other = {engine: version for engine, version in pinned.items() if found.get(engine) and found[engine] != version}
    return f"This checkout expects {text(other)}." if other else ""


def engines_line(found, root=ROOT):
    """One line: the engine versions of a program or of its records, and what this checkout pins otherwise."""
    named = {engine: found[engine] for engine in NAMES if found.get(engine)}
    return f"{text(named) or 'not named'}. {other_pins(named, root)}".rstrip()


def main():
    if sys.argv[1:2] == ["--litert-build"]:
        print(litert_build(sys.argv[2]))
        return 0
    try:
        program = find()
    except ValueError as exc:
        print(f"mac_program: {exc}", file=sys.stderr)
        return 1
    if program is None:
        print(f"mac_program: no benchmark program here yet: run {SETUP}", file=sys.stderr)
        return 1
    print(program.path)
    print(program.pins or "")
    return 0


if __name__ == "__main__":
    sys.exit(main())

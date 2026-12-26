#!/usr/bin/env python3
"""Build the Mac program with a newer release of MLX Swift or llama.cpp, for the beside=<version> lines
(docs/dashboard-cells-v1.md, "Two Mac programs in one session").

  python3 scripts/build_mac_beside.py 0.33.1               # -> .build/beside/own-mlx-swift-0.33.1-<commit>-<hash>/
  python3 scripts/build_mac_beside.py b13642               # -> .build/beside/own-llama.cpp-b13642-<commit>-<hash>/
  python3 scripts/build_mac_beside.py 0.33.1 --register    # and its entry in ops/beside-pins.json, which a run needs

  python3 scripts/build_mac_beside.py VERSION --record     # send the facts to the release road through release_programs
  python3 scripts/build_mac_beside.py --for LIST.cells     # every program that this list's pairs need, where one does not fit any more

The pair is this checkout's own Mac program (scripts/build_yardstick_mac.sh) and a second one from the same commit, by the
same script and the same Xcode, with that one engine moved and nothing else. The commit is the one the pinned program was
built from (scripts/mac_build.py). No pin of this checkout moves.

MLX Swift is compiled into the program. mlx-swift-lm stays at the pinned commit when it takes the new mlx-swift; when it
does not, its newest release goes with it, and while that does not take it either there is nothing to build yet (exit 75).

llama.cpp is the project's own binary on both sides, the framework of its release, checked against the digest GitHub gives
for it. Never put a new framework beside the old program instead of building: the program is compiled against the
framework's header, and a structure that it passes by value (llama_context_params) changed between b13368 and b13642, and in
three of the five moves of the pin before that. The two would read each other's memory wrongly and give a wrong number, not
an error.

It takes some gigabytes below --work while it builds (default: .build/beside) and about ten minutes. The program's
folder appears whole, after the program has started once, or not at all. Exit 0: it is there; 1: the build failed; 75:
nothing to build now (this checkout's own program has to be built first or has the release, or GitHub did not answer).
"""
import argparse
import contextlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import bench_setup
import mac_build
import mac_program
import pin_bump
import release_programs
import release_watch

ROOT = Path(__file__).resolve().parents[1]
WAITS = 75
SWIFT, LM, LLAMA = "mlx-swift", "mlx-swift-lm", "llama.cpp"
FORM = {SWIFT: r"\d+\.\d+\.\d+", LLAMA: r"b\d+"}    # what a release looks like
LIBRARY = "llama.framework/Versions/A/llama"        # in the program's folder, and in the framework's part for the Mac:
MAC_PART = "macos-arm64_x86_64"
OLDER = re.compile(r"\.[bv]\d[^/]*$")               # an older engine kept in Vendored: LiteRT-LM.v0180, llama.xcframework.b12986
PRODUCTS = ".build/dd-mac/Build/Products/Release"
VENDORED = f"{mac_build.APP}/Vendored"
PINS = "ops/beside-pins.json"


class Stop(Exception):
    """What a person reads when there is no program; `code` is the exit code."""

    def __init__(self, text, code=1):
        super().__init__(text)
        self.code = code


def key(version):
    return tuple(int(part) for part in version.split("."))


def takes(manifest, version):
    """Does an mlx-swift-lm with this Package.swift take mlx-swift `version`?"""
    found = re.search(r'"https://github\.com/ml-explore/mlx-swift(?:\.git)?"\s*,\s*'
                      r'(exact|from|\.upToNextMinor|\.upToNextMajor)[^"]*"(\d+\.\d+\.\d+)"', manifest)
    if not found:
        raise Stop("the Package.swift of mlx-swift-lm names mlx-swift in a form this script does not know")
    same = {"exact": 3, ".upToNextMinor": 2}.get(found[1], 1)  # so many parts of the number have to be the same
    return key(version) >= key(found[2]) and key(version)[:same] == key(found[2])[:same]


def commit_of(package, tag):
    """The commit of a release tag, from GitHub."""
    said = release_watch.said_by(["git", "ls-remote", "--tags", f"https://github.com/ml-explore/{package}", tag, f"{tag}^{{}}"],
                                 f"the tags of {package}")
    found = dict(reversed(line.split("\t")) for line in said.splitlines())
    sha = found.get(f"refs/tags/{tag}^{{}}") or found.get(f"refs/tags/{tag}")
    if not re.fullmatch(r"[0-9a-f]{40}", str(sha)):
        raise Stop(f"{package} has no release {tag}")
    return sha


def manifest_of(commit):
    """Package.swift of mlx-swift-lm at a commit."""
    return release_watch.said_by(["curl", "-fsSL", "--max-time", "60",
                                  f"https://raw.githubusercontent.com/ml-explore/{LM}/{commit}/Package.swift"],
                                 f"the Package.swift of {LM} {commit[:9]}")


def moves_for(version, pinned):
    """{package: (what project.yml says, its commit)} to move for this release; `pinned` = {package: what it says now}."""
    if key(version) <= key(pinned[SWIFT]):
        raise Stop(f"the pinned program already has MLX Swift {pinned[SWIFT]}", WAITS)
    moves = {SWIFT: (version, commit_of(SWIFT, version))}
    if not takes(manifest_of(pinned[LM]), version):
        tag = release_watch.newest_release(f"ml-explore/{LM}")[0]
        commit = commit_of(LM, tag)
        if not takes(manifest_of(commit), version):
            raise Stop(f"no release of {LM} takes mlx-swift {version} yet (the newest is {tag})", WAITS)
        moves[LM] = (commit, commit)
    return moves


def move(checkout, moves):
    """The two files that pin MLX for the Xcode build, in the scratch checkout."""
    project, resolved = checkout / mac_build.PROJECT, checkout / mac_build.RESOLVED
    text, data = project.read_text(encoding="utf-8"), json.loads(resolved.read_text(encoding="utf-8"))
    for package, (value, commit) in moves.items():
        _, start, end = mac_build.requirement(text, package)
        text = text[:start] + value + text[end:]
        entry, = (pin for pin in data["pins"] if pin["identity"] == package)
        # a package pinned by its commit has no version in this file
        entry["state"] = {"revision": commit, **({"version": value} if value != commit else {})}
    project.write_text(text, encoding="utf-8")
    resolved.write_text(json.dumps(data, indent=2, separators=(",", " : ")) + "\n", encoding="utf-8")


def archive_of(version):
    """The archive of a llama.cpp release that both the pinned and the second program link."""
    return f"llama-{version}-xcframework.zip"


def fetch_llama(version, target, work):
    """The release's framework into the folder `target` (Vendored), checked against the digest GitHub has for the archive.
    -> what it is, for BUILD.json."""
    name = archive_of(version)
    page = release_watch.ask(f"{release_watch.LLAMA}/releases/tags/{version}")
    asset = next((a for a in page.get("assets") or [] if a.get("name") == name), None)
    if asset is None:
        raise Stop(f"llama.cpp {version} has no {name}")
    digest = re.fullmatch("sha256:([0-9a-f]{64})", str(asset.get("digest")))
    if not digest:
        raise Stop(f"GitHub gives no digest for {name}")
    archive = work / name
    # a connection can end before the file is whole: what stopped halfway is fetched again
    for left in (2, 1, 0) if not archive.is_file() or mac_build.sha256(archive) != digest[1] else ():
        archive.unlink(missing_ok=True)
        try:
            pin_bump.download(f"https://github.com/{release_watch.LLAMA}/releases/download/{version}/{name}", name,
                              asset.get("size"), digest[1], archive)
            break
        except (OSError, HTTPException) as exc:
            if not left:
                raise release_watch.NotRead(f"{name}: {' '.join(str(exc).split()) or type(exc).__name__}") from exc
        except ValueError as exc:
            if archive.stat().st_size >= (asset.get("size") or 0):      # whole, and not the file that GitHub describes
                raise Stop(str(exc)) from exc
            if not left:
                raise release_watch.NotRead(str(exc)) from exc
    unpacked = work / f"llama-{version}"
    if unpacked.is_dir():
        shutil.rmtree(unpacked)
    subprocess.run(["unzip", "-q", str(archive), "-d", str(unpacked)], check=True, stdin=subprocess.DEVNULL)
    found = next((p for p in (unpacked / "build-apple/llama.xcframework", unpacked / "llama.xcframework") if p.is_dir()), None)
    if not found:
        raise Stop(f"{name} holds no llama.xcframework")
    for old in (target / "llama.xcframework", target / "llama.xcframework.tag", target / "llama.xcframework.source"):
        shutil.rmtree(old) if old.is_dir() and not old.is_symlink() else old.unlink(missing_ok=True)
    found.rename(target / "llama.xcframework")
    (target / "llama.xcframework.tag").write_text(version + "\n", encoding="utf-8")
    return {"archive": name, "archive_sha256": digest[1]}


def pinned_build(root):
    """What the Mac program that this checkout runs was built from."""
    program = mac_program.find(root)
    said = mac_build.read(program.path) if program else {}
    if not said.get("commit"):
        raise Stop(f"this checkout has no Mac program that says what it was built from: run {mac_build.RECIPE} first", WAITS)
    return said


def pinned_llama(root):
    """The llama.cpp release of that program: the project's own binary, or there is nothing to compare the new one with."""
    try:
        its = mac_program.read_json(mac_program.find(root).pins)[LLAMA]
    except (OSError, ValueError, KeyError, TypeError):
        its = {}
    version, artifact = its.get("version"), its.get("artifact")
    if not re.fullmatch(FORM[LLAMA], str(version)) or artifact != archive_of(version):
        raise Stop(f"the pinned program's llama.cpp is not a release's own binary ({version}, {artifact})", WAITS)
    return version


def scratch(root, commit, folder):
    """The commit in a clone of its own, with this checkout's vendored packages."""
    git = lambda *args, at=folder: subprocess.run(["git", "-C", str(at), *args], check=True, stdout=subprocess.DEVNULL)
    git("clone", "-q", "--shared", "--no-checkout", str(root), str(folder), at=root)
    git("sparse-checkout", "set", "ios", "apple", "scripts")
    git("checkout", "-q", "--detach", commit)
    target = folder / VENDORED
    target.mkdir(parents=True, exist_ok=True)
    for path in sorted((Path(root) / VENDORED).iterdir()):
        if path.name == "engine-pins.json" or OLDER.search(path.name) or (target / path.name).exists():
            continue
        # a package can be a link to a clone elsewhere: the build patches and stamps files, never those of the clone
        if path.is_dir():
            shutil.copytree(path.resolve(), target / path.name, symlinks=True)
        else:
            shutil.copy2(path, target / path.name)


def compile_it(checkout, log):
    env = {k: v for k, v in os.environ.items() if k != "YS_SWIFT_CONDITIONS"}
    with open(log, "w", encoding="utf-8") as stream:
        ran = subprocess.run(["bash", str(checkout / mac_build.RECIPE)], stdout=stream, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, env={**env, "DD_MAC": str(checkout / ".build/dd-mac")})
    if ran.returncode:
        said = [line for line in Path(log).read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
        raise Stop(f"the build failed: {next((x for x in said if 'error:' in x), said[-1] if said else 'nothing said')}")
    return checkout / PRODUCTS


def name_release(path, said):
    """The program's records take their versions from the engine-pins.json beside it, whatever BENCH_ENGINE_PINS_FILE says
    (EnginePins.swift). The build's own names mlx-swift-lm alone, which can stay the same when MLX moves: this one names the
    release, and how to build both programs of the pair again."""
    runtime = said["runtime"]
    engine = {SWIFT: lambda its: f"mlx-swift {its[SWIFT]} with mlx-swift-lm {its[LM]}, built",
              LLAMA: lambda its: f"{archive_of(its[LLAMA])}, in a program built"}[runtime]
    text = lambda its: f"{engine(its)} by {said['recipe']} at {its['commit']}, program sha256:{its['program_sha256']}"
    pins = mac_program.read_json(path)
    pins[runtime] = {"version": said[runtime], "artifact": f"{text(said)}; beside {text(said['pinned'])}"}
    path.write_text(json.dumps(pins, indent=2) + "\n", encoding="utf-8")


def pack(products, dest, said):
    """What the program runs with, in a folder of its own, with a list of every file."""
    dest.mkdir()
    for path in sorted(products.iterdir()):
        if path.name in ("yardstick", "engine-pins.json", "Package.resolved") or path.suffix in (".dylib", ".framework", ".bundle"):
            if path.is_dir():
                shutil.copytree(path, dest / path.name, symlinks=True)
            else:
                shutil.copy2(path, dest / path.name)
    name_release(dest / "engine-pins.json", said)
    (dest / mac_build.NAME).write_text(json.dumps(said, indent=1) + "\n", encoding="utf-8")
    files = sorted(p for p in dest.rglob("*") if p.is_file() and not p.is_symlink())
    (dest / mac_build.FILES).write_text("".join(
        f"{pin_bump.sha256_file(p)}  {p.relative_to(dest).as_posix()}\n" for p in files), encoding="utf-8")


def entry_of(said):
    """The program's entry in ops/beside-pins.json."""
    pinned, version = said["pinned"], said[said["runtime"]]
    if said["runtime"] == SWIFT:
        its, old = {"mlx_swift_revision": said["mlx-swift-revision"], "mlx_swift_lm_revision": said[LM]}, {"mlx_swift_lm_revision": pinned[LM]}
    else:
        its, old = {name: said[name] for name in ("archive", "archive_sha256", "library_sha256")}, {}
    return {"engine_version": version, "recipe": f"python3 scripts/build_mac_beside.py {version}", **its,
            "commit": said["commit"], "program_sha256": said["program_sha256"], "code": said["code"],
            "xcode": said["xcode"], "sdk": said["sdk"],
            "pinned": {"engine_version": pinned[said["runtime"]], **old,
                       "commit": pinned["commit"], "program_sha256": pinned["program_sha256"]},
            "built": said["built"]}


def register(root, said):
    """The entry into this checkout's ops/beside-pins.json; an entry of the same release is replaced."""
    path = Path(root) / PINS
    data = path.read_bytes()
    pins = json.loads(data)
    pins.setdefault(mac_program.OWN_BUILDS[said["runtime"]], {})[said[said["runtime"]]] = entry_of(said)
    path.write_bytes(pin_bump.json_edit(pins, data))


def record(path, root, folder, said):
    """Write the same entry as --register with the evidence from both programs, without editing the checkout."""
    runtime = said["runtime"]
    version = said[runtime]
    pinned = pinned_build(root)
    files = {"yardstick": mac_build.sha256(folder / "yardstick"), "pinned": pinned["program_sha256"]}
    if runtime == LLAMA:
        files[LIBRARY] = mac_build.sha256(folder / LIBRARY)
        pinned[LLAMA] = pinned_llama(root)
    release_programs.write_record(path, "mac", runtime, version, {
        "runtime": runtime, "tag": version, "entries": {version: entry_of(said)}, "build": said,
        "pinned": pinned, "files": {version: {name: {"sha256": digest} for name, digest in files.items()}}})


def build(version, root=ROOT, work=None):
    """The program's folder. One that is there and fits the pinned program is not built again."""
    runtime = next((name for name, form in FORM.items() if re.fullmatch(form, version)), None)
    if not runtime:
        raise Stop(f"{version} is no release of MLX Swift (0.33.1) or llama.cpp (b13642)")
    root = Path(root)
    pinned = pinned_build(root)
    place = mac_program.beside_root(root)
    for folder, said in mac_program.own_builds(version, root):
        if (all(said.get("pinned", {}).get(k) == pinned[k] for k in ("commit", "program_sha256"))
                and not mac_build.differs(said, pinned) and not bench_setup.damaged(folder, mac_build.FILES)
                and mac_program.versions(folder / "engine-pins.json").get(runtime) == version):
            return folder, said
    if runtime == SWIFT:
        moves = moves_for(version, pinned)
        its, old = {"mlx-swift-revision": moves[SWIFT][1]}, {name: pinned[name] for name in (SWIFT, LM)}
    else:
        old = {LLAMA: pinned_llama(root)}
        if int(version[1:]) <= int(old[LLAMA][1:]):
            raise Stop(f"the pinned program already has llama.cpp {old[LLAMA]}", WAITS)
    folders = lambda parent: bench_setup.staging(parent, "build", "scripts/build_mac_beside.py")
    with folders(place) as stage, folders(work) if work else contextlib.nullcontext(stage) as wide:
        checkout = wide / "checkout"
        scratch(root, pinned["commit"], checkout)
        # Xcode takes a package that nothing uses out of the project's list, and git puts it back: what is in the program, its own list says
        program = mac_program.find(root).path
        if (program.parent / "Package.resolved").is_file():
            shutil.copyfile(program.parent / "Package.resolved", checkout / mac_build.RESOLVED)
        if (program.parents[3] / "SourcePackages").is_dir():        # and the packages themselves, so that Xcode fetches none of them again
            shutil.copytree(program.parents[3] / "SourcePackages", checkout / ".build/dd-mac/SourcePackages", symlinks=True)
        if mac_build.code(checkout) != pinned["code"]:
            raise Stop(f"the pinned program has code that its commit {pinned['commit'][:9]} does not have: run "
                       f"{mac_build.RECIPE} in a clean checkout first", WAITS)
        if runtime == SWIFT:
            move(checkout, moves)
        else:
            its = {LLAMA: version, **fetch_llama(version, checkout / VENDORED, wide)}
            its["library_sha256"] = mac_build.sha256(checkout / VENDORED / "llama.xcframework" / MAC_PART / LIBRARY)
        for _ in range(3):      # when Xcode changed the list of packages meanwhile, nothing says what was built: again, from the list it left
            products = compile_it(checkout, place / f"build-{version}.log")
            said = mac_build.read(products / "yardstick")
            if said:
                break
        else:
            raise Stop(f"nothing says what the build was made from, see {place / f'build-{version}.log'}")
        if runtime == SWIFT and said.get(SWIFT) != version:
            raise Stop(f"the build has MLX Swift {said.get(SWIFT)}")
        if runtime == LLAMA:
            named = mac_program.versions(products / "engine-pins.json").get(LLAMA)
            if named != version or mac_build.sha256(products / LIBRARY) != its["library_sha256"]:
                raise Stop(f"the build has another llama.cpp than the release's own binary (it names {named})")
        listed = program.parent / "Package.resolved"
        if listed.is_file() and mac_build.agree(products / "Package.resolved", listed) and mac_build.code(checkout, listed) == pinned["code"]:
            said = {**said, "code": pinned["code"]}     # how many unused packages Xcode lists does not make it another program
        differs = mac_build.differs(said, pinned)
        if differs:
            raise Stop(f"the new program differs from the pinned one in {', '.join(differs)}: run {mac_build.RECIPE}, "
                       "then this again")
        fresh = stage / "program"
        said = {**said, "runtime": runtime, **its,
                "pinned": {**{name: pinned[name] for name in ("commit", "program_sha256")}, **old}}
        pack(products, fresh, said)
        bench_setup.program_version(fresh / "yardstick", fresh / "engine-pins.json")
        folder = place / f"own-{runtime}-{version}-{said['commit'][:12]}-{said['program_sha256'][:12]}"
        if folder.exists():
            folder = folder.with_name(f"{folder.name}-{pinned['program_sha256'][:12]}")
        fresh.rename(folder)
    return folder, said


def releases_of(cells, root):
    """The releases that this list runs beside the pinned program, in a program that is built here (ops/beside-pins.json names it)."""
    found = []
    for line in Path(cells).read_text(encoding="utf-8").splitlines():
        words = line.split()
        tag = next((word[len("beside="):] for word in words if word.startswith("beside=")), "")
        if words[:1] == ["mac"] and tag and tag not in found and words[1] == mac_program.runtime_of_tag(tag) and mac_program.registered(tag, root):
            found.append(tag)
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("version", nargs="?", help="the release: 0.33.1 of mlx-swift, or b13642 of llama.cpp")
    parser.add_argument("--for", dest="cells", type=Path, metavar="LIST", help="in place of a release: every one that this list runs beside the pinned program")
    parser.add_argument("--root", type=Path, default=ROOT, help="the checkout whose own Mac program is the pinned side")
    parser.add_argument("--work", type=Path, help="where the build may use some gigabytes")
    parser.add_argument("--register", action="store_true", help=f"write the program's entry into {PINS}")
    parser.add_argument("--record", action="store_true", help="write the record for the release road")
    args = parser.parse_args(argv)
    if (args.version is None) == (args.cells is None) or args.cells and (args.record or args.register):
        parser.error("name one release, or a list with --for alone")
    if args.cells:
        try:
            versions = releases_of(args.cells, args.root.resolve())
        except (OSError, UnicodeDecodeError) as exc:
            print(f"build_mac_beside: {exc}", file=sys.stderr)
            return 1
        more = ["--root", str(args.root), *(["--work", str(args.work)] if args.work else [])]
        return max((main([version, *more]) for version in versions), default=0)      # what one release lacks does not hold the other up
    try:
        if args.record:
            runtime = mac_program.runtime_of_tag(args.version)
            path = release_programs.destination(args.root, "mac", runtime, args.version)
        folder, said = build(args.version, args.root.resolve(), args.work)
        if args.record:
            record(path, args.root, folder, said)
        if args.register:
            register(args.root, said)
    except Stop as exc:
        print(f"build_mac_beside: {exc}", file=sys.stderr)
        return exc.code
    except (release_watch.NotRead, bench_setup.Stop, OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"build_mac_beside: {' '.join(str(exc).split())}", file=sys.stderr)
        return WAITS if isinstance(exc, release_watch.NotRead) else 1
    print(folder)
    return 0


if __name__ == "__main__":
    sys.exit(main())

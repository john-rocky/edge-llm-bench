#!/usr/bin/env python3
"""MLX Swift programs for Macs without Xcode: GitHub's own Mac builds them, and next/releases.py takes them from there.

  look                 the newest settled releases whose program is not in the release yet, as a matrix (.github/workflows/mlx-swift-programs.yml)
  build TAG FOLDER     on a Mac with Xcode: fetch, pack, and put the licences of all its sources beside it
  publish TAG FOLDER   on another machine: read the files without starting any, then add them to the release
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

TOP = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path[:0] = [str(TOP / "next"), str(TOP / "scripts/executorch")]
import engines, read_lists, releases

RUNTIME, PLATFORM, NEWEST = "mlx-swift", "mac-arm64", 2
MLX = "Source/Cmlx/mlx/"
NOTES = ("MLX Swift programs of this benchmark for Macs without Xcode. GitHub's own Mac built each file from next/programs/mlx_swift. "
         "A name holds the release of MLX Swift, the oldest macOS it runs on and the sources. next/releases.py takes the one that fits. "
         "The .licences.txt beside a program holds the licences of everything in it.")


def require(ok, why):
    if not ok: raise SystemExit(f"error: {why}")


def run(*command, **kw):
    return subprocess.run([str(c) for c in command], check=True, **kw)


def listed():
    book = read_lists.read(TOP / "next/lists")
    entry = engines.on(book["runtimes"][RUNTIME], PLATFORM)
    spec = entry["programs"][PLATFORM]
    repo, tag = spec["built_from"]["hosted"].removeprefix("github:").split(":")
    return book, entry, spec, repo, tag


def known(name):
    require(re.fullmatch(r"\d+\.\d+\.\d+", name), f"No release of MLX Swift: {name}")
    return name


def assets(repo, tag):
    """What the release holds by name, or None when there is no such release. Any other answer of GitHub ends the job."""
    done = subprocess.run(["gh", "api", f"repos/{repo}/releases/tags/{tag}"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if done.returncode:
        require("HTTP 404" in done.stderr, done.stderr.strip() or "GitHub gave no answer")
        return None
    return {a["name"]: a for a in json.loads(done.stdout)["assets"]}


def whole(asset):
    """GitHub keeps the name of an upload that broke off. Such a file helps nobody and is sent again."""
    return asset.get("state", "uploaded") == "uploaded"


def look():
    book, entry, spec, repo, tag = listed()
    wanted = os.environ.get("TAG", "").strip()
    names = [known(wanted)] if wanted else sorted(releases.settled(entry, book), key=engines.release_number)[-NEWEST:]
    for name in names: require((RUNTIME, name) in book["packages"], f"MLX Swift {name} is not settled in next/lists/packages.jsonl")
    there = {n: a for n, a in (assets(repo, tag) or {}).items() if whole(a)}
    todo = [name for name in names if releases.hosted_name(spec, name) not in there]
    print("to build: " + (", ".join(todo) or "nothing"))
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a") as f: f.write(f"tags={json.dumps(todo)}\n")


def licences(pins):
    """The text of every licence and notice in the sources, each with the commit it was read at."""
    import release_package
    text = []
    for pin in sorted(pins, key=lambda p: (p["identity"] != RUNTIME, p["identity"])):
        place, commit = pin["location"], pin["state"]["revision"]
        require(re.fullmatch(r"https://[\w./-]+", place) and re.fullmatch("[0-9a-f]{40}", commit), f"No fixed source for {pin['identity']}")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            run("git", "init", "-q", root)
            run("git", "-C", root, "fetch", "-q", "--depth", "1", place, commit)
            run("git", "-C", root, "checkout", "-q", "FETCH_HEAD")
            run("git", "-C", root, "submodule", "update", "-q", "--init", "--recursive", "--depth", "1")
            found = dict(release_package.source_licences(root))
            require(found, f"{pin['identity']} has no licence file")
            if pin["identity"] == RUNTIME:
                require(MLX + "LICENSE" in found, "No licence of MLX in the sources of MLX Swift")
                for path in sorted((root / MLX / "mlx/backend/metal/kernels").rglob("*")):
                    if path.is_file() and (notice := release_package.kernel_notice(path.read_text(errors="replace"))):
                        found.setdefault(path.relative_to(root).as_posix(), notice)
            text += [f"==== {pin['identity']} {commit} {name}\n\n{body}\n" for name, body in sorted(found.items())]
    return "\n".join(text)


def sidecar(archive):
    return archive.removesuffix(".tar.gz") + ".licences.txt"


def build(name, folder):
    _, entry, spec, *_ = listed()
    folder.mkdir(parents=True)
    archive = folder / releases.hosted_name(spec, known(name))
    made = releases.fetch(entry, name, PLATFORM)
    digest = releases.pack(entry, name, PLATFORM, archive)
    pins = json.loads((made / "Package.resolved").read_text())["pins"]
    (folder / sidecar(archive.name)).write_text(licences(pins))
    print(digest, archive.name)


def inside(archive, name, spec, book):
    """Read a program of another machine. Nothing of it is unpacked or started here."""
    with tarfile.open(archive, "r:gz") as tar:
        members = {m.name: m for m in tar}
        require(all(not m.issym() and not m.islnk() and (m.isfile() or m.isdir()) and ".." not in Path(n).parts and not n.startswith("/")
                    for n, m in members.items()), "Unexpected paths in the archive")
        read = lambda n: tar.extractfile(members[n]).read().decode() if n in members and members[n].isfile() else ""
        require(read(".said") == name, f"The archive holds {read('.said') or 'no release'}, not {name}")
        require(read(".code").startswith(releases.source_prefix(spec)), "The archive was built from other sources")
        require("replies" in members and any(n.endswith(".metallib") for n in members), "The archive has no program or no shaders")
        pins = json.loads(read("Package.resolved") or "{}").get("pins", [])
    commits = {p["identity"]: p["state"]["revision"] for p in pins}
    pair = book["packages"][RUNTIME, name]["commits"]
    require(pair.items() <= commits.items(), f"The archive was built from other commits than {pair}")
    return commits


def publish(name, folder):
    book, _, spec, repo, tag = listed()
    archive = folder / releases.hosted_name(spec, known(name))
    texts = folder / sidecar(archive.name)
    require({p.name for p in folder.iterdir()} == {archive.name, texts.name}, "The build sent other files than these two")
    commits, said = inside(archive, name, spec, book), texts.read_text()
    for identity, commit in commits.items():
        require(f"==== {identity} {commit} " in said, f"No licence of {identity} at {commit}")
    there = assets(repo, tag)
    if there is None:
        run("gh", "release", "create", tag, "--repo", repo, "--target", os.environ["GITHUB_SHA"], "--latest=false",
            "--title", "MLX Swift programs for Macs without Xcode", "--notes", NOTES)
        there = {}
    for broken in [n for n in (texts.name, archive.name) if n in there and not whole(there[n])]:
        run("gh", "release", "delete-asset", tag, broken, "--repo", repo, "--yes")
        del there[broken]
    require(archive.name not in there, f"{archive.name} is there already")
    # The licences go first: a program is never there without them.
    for path in (texts, archive):
        digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
        if path.name in there:
            require(there[path.name].get("digest") == digest, f"{path.name} is there with other bytes")
            continue
        run("gh", "release", "upload", tag, path, "--repo", repo)
        require((assets(repo, tag) or {}).get(path.name, {}).get("digest") == digest, f"GitHub holds other bytes for {path.name}")
        print(digest, path.name)


if __name__ == "__main__":
    if sys.argv[1:] == ["look"]: look()
    elif len(sys.argv) == 4 and sys.argv[1] in ("build", "publish"): globals()[sys.argv[1]](sys.argv[2], Path(sys.argv[3]).resolve())
    else: sys.exit(__doc__)

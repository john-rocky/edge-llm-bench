#!/usr/bin/env python3
"""Compare upstream engine releases against this repo's pins and print the drift
table plus the exact next command (`./bench release-watch`).

  ./bench release-watch --json FILE    # the newest versions as a file, for `./bench version-trigger ... --upstream FILE`

Uses `gh` for the GitHub API, signed in (`gh auth login`). Read-only: bumping a
pin stays a human decision — the flow is documented in docs/OPERATIONS.md.

Exit codes: 0 every engine was looked up (a drift is marked in the table); 2 at least one could not be asked, so
nothing says that the pins are current.

--json writes one object: the newest named release of llama.cpp, ExecuTorch, MLX Swift and MLX Swift LM under the runtime's
name (llama.cpp: the build b<number> of the same commit, which has the binaries); "releases": {"llama.cpp": {"release":
"v1.2.0", "published_at": ..., "archives": {asset name: {"bytes", "sha256"} as GitHub states them}}}; "not_read": {runtime:
why}. A runtime that could not be read stands there alone, never with an older version. The file is written whole or not at
all. Exit codes with --json: 0 every runtime was read, 1 one was not (the file has the others), 2 nothing was written.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


FAILED = []    # one sentence for each engine of the table that could not be looked up
ASK_S = 60     # a server that has not answered by then counts as not answering
NO_GH = "gh is not installed or not on PATH; install it (https://cli.github.com), then run gh auth login"
LLAMA = "ggml-org/llama.cpp"
# the runtimes of --json: their names in scripts/version_trigger.py --upstream, and where their releases are
FOLLOWED = {"llama.cpp": LLAMA, "executorch": "pytorch/executorch", "mlx-swift": "ml-explore/mlx-swift",
            "mlx-swift-lm": "ml-explore/mlx-swift-lm"}


class NotRead(Exception):
    """Why a runtime's newest version is not known."""


def said_by(cmd, what):
    """What a read-only command prints; NotRead when it fails or does not end in ASK_S."""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=ASK_S, stdin=subprocess.DEVNULL,
                           env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))
    except FileNotFoundError:
        raise NotRead(NO_GH if cmd[0] == "gh" else f"{cmd[0]} is not installed here") from None
    except subprocess.TimeoutExpired:
        raise NotRead(f"{what}: no answer in {ASK_S} s") from None
    if p.returncode != 0:
        last = next((ln.strip() for ln in reversed(p.stderr.splitlines()) if ln.strip()), "nothing said")
        raise NotRead(f"{what}: {cmd[0]} exit {p.returncode}: {last[:200]}")
    return p.stdout


def ask(path):
    """The GitHub API's answer to repos/<path>."""
    try:
        return json.loads(said_by(["gh", "api", f"repos/{path}"], path))
    except json.JSONDecodeError:
        raise NotRead(f"{path}: the answer is not JSON") from None


def newest_release(repo):
    """The repository's newest release (GitHub's releases/latest: no draft, no prerelease) -> (tag, when it was published)."""
    d = ask(f"{repo}/releases/latest")
    tag = d.get("tag_name") if isinstance(d, dict) else None
    if not isinstance(tag, str) or not tag:
        raise NotRead(f"{repo}/releases/latest names no release")
    return tag, d.get("published_at")


def latest_release(repo):
    try:
        return newest_release(repo)[0]
    except NotRead as e:
        FAILED.append(str(e))
        return None


# the llama.cpp release assets the bench runs (iPhone + Mac, Android) and the Mac CLI tar
LLAMA_ASSETS = ("llama-{tag}-xcframework.zip", "llama-{tag}-bin-android-arm64.tar.gz",
                "llama-{tag}-bin-macos-arm64.tar.gz")
# its plain (CPU) archive for each platform, as releases/index.json lists a build (scripts/upstream_index.py)
LLAMA_ARCHIVES = {"android-arm64": "llama-{tag}-bin-android-arm64.tar.gz", "linux-x64": "llama-{tag}-bin-ubuntu-x64.tar.gz",
                  "macos-arm64": "llama-{tag}-bin-macos-arm64.tar.gz", "windows-x64": "llama-{tag}-bin-win-cpu-x64.zip"}


def llama_build():
    """(build, what "releases" says of it) for the newest named release of llama.cpp. It publishes two kinds: several
    b-builds a day, prereleases with the binaries, and named releases (v0.7.0, 2026-10-15) with notes and nothing to install. The named release is followed; its build is the b-tag on the same commit. It is not there yet while
    that build's page lacks one of LLAMA_ASSETS: the binaries come some minutes after the tags."""
    name, published = newest_release(LLAMA)
    commit = ask(f"{LLAMA}/commits/{name}")
    sha = commit.get("sha") if isinstance(commit, dict) else None
    if not re.fullmatch(r"[0-9a-f]{40}", str(sha)):
        raise NotRead(f"{name} names no commit")
    tags = said_by(["git", "ls-remote", "--tags", f"https://github.com/{LLAMA}", "b*"], f"the tags of {LLAMA}")
    builds = [int(m[1]) for m in re.finditer(rf"(?m)^{sha}\s+refs/tags/b(\d+)(?:\^\{{\}})?$", tags)]
    if not builds:
        raise NotRead(f"{name} has no build on its commit yet (no b-tag on {sha[:9]})")
    build = f"b{max(builds)}"
    page = ask(f"{LLAMA}/releases/tags/{build}")
    there = {a.get("name"): a for a in page.get("assets") or [] if a.get("state", "uploaded") == "uploaded"}
    lacks = [n for n in (x.format(tag=build) for x in LLAMA_ASSETS) if n not in there]
    if lacks:
        raise NotRead(f"{name} is {build}, whose release page lacks {', '.join(lacks)}")
    named = dict.fromkeys(x.format(tag=build) for x in (*LLAMA_ASSETS, *LLAMA_ARCHIVES.values()))
    return build, {"release": name, "published_at": published, "archives": {
        n: {"bytes": there[n].get("size"), "sha256": there[n]["digest"][7:]} for n in named
        if n in there and re.fullmatch(r"sha256:[0-9a-f]{64}", str(there[n].get("digest")))}}


def newest():
    """What --json writes: only what was read now."""
    out, not_read = {"releases": {}}, {}
    for runtime, repo in FOLLOWED.items():
        try:
            if runtime == "llama.cpp":
                out[runtime], out["releases"][runtime] = llama_build()
                continue
            tag, _ = newest_release(repo)
            if not re.fullmatch(r"v?\d+\.\d+\.\d+", tag):
                raise NotRead(f"its newest release is called {tag!r}, not a version")
            out[runtime] = tag
        except NotRead as e:
            not_read[runtime] = str(e)
        except (AttributeError, KeyError, TypeError, ValueError) as e:      # one runtime's answer never costs the others
            not_read[runtime] = f"an answer of another shape than expected ({type(e).__name__}: {e})"
    return {**out, "not_read": not_read}


def write_newest(path):
    """--json: PATH whole, or as it was -> the exit code."""
    found = newest()
    for runtime in FOLLOWED:
        name = found["releases"].get(runtime, {}).get("release")
        print(f"{runtime}: {found[runtime]}{f' ({name})' if name else ''}" if runtime in found
              else f"{runtime}: not read: {found['not_read'][runtime]}")
    path = os.path.abspath(path)
    try:
        fd, new = tempfile.mkstemp(prefix=f".{os.path.basename(path)}.", dir=os.path.dirname(path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(found, indent=1) + "\n")
            os.chmod(new, 0o644)
            os.replace(new, path)
        except BaseException:
            os.unlink(new)
            raise
    except OSError as e:
        print(f"{path}: not written: {e}", file=sys.stderr)
        return 2
    return 1 if found["not_read"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", metavar="FILE", help="write the newest versions into FILE instead of printing the table")
    args = ap.parse_args(argv)
    if args.json:
        return write_newest(args.json)
    lock = json.load(open(os.path.join(ROOT, "environment.lock.json")))
    arms = lock["arms"]
    rows = []

    litert = arms.get("litert-lm", {})
    litert_pinned = sorted({c.get("tag") for c in litert.get("captures", {}).values()
                            if c.get("tag")})[-1] if litert.get("captures") else litert.get("default_tag")
    rows.append(("litert-lm", "google-ai-edge/LiteRT-LM",
                 latest_release("google-ai-edge/LiteRT-LM"), litert_pinned,
                 "./bench regress matrices/release-regression-litert.cells --engine litert-lm "
                 f"--baseline engine:{litert_pinned}  (bump LITERTLM_TAG in bootstrap.sh first)"))

    try:
        llama_newest = llama_build()[0]
    except NotRead as e:
        FAILED.append(str(e))
        llama_newest = None
    rows.append(("llama.cpp", LLAMA, llama_newest,
                 arms.get("llama.cpp", {}).get("tag"),
                 "docs/OPERATIONS.md 'An engine shipped a release', llama.cpp: the lock, "
                 "android/engine-pins.json, the Vendored xcframework + .tag, "
                 "android/scripts/fetch_llama_android.sh"))

    coreai = arms.get("coreai-models", {})
    rows.append(("core-ai", "apple/coreai-models",
                 latest_release("apple/coreai-models"),
                 coreai.get("tag"),
                 "best-effort arm: PLE models still need the unpublished "
                 "COREAI_STATIC_INPUTS patch"))

    # the Mac's pin is a release (arms.mlx-swift-lm.mac.tag); the iPhones' revision is not one, so the
    # row compares the Mac's tag when the lock has it
    mlx = arms.get("mlx-swift-lm", {})
    rows.append(("mlx-swift-lm", "ml-explore/mlx-swift-lm",
                 latest_release("ml-explore/mlx-swift-lm"),
                 (mlx.get("mac") or {}).get("tag") or (mlx.get("revision") or "")[:8],
                 "pinned BY REVISION in project.yml (floating-branch incident), with mlx-swift at the "
                 "newest release in its range; the lock's mac block (tag, revision, since) — "
                 "bump deliberately, never track main"))

    unknown = [arm for arm, _, latest, _, _ in rows if latest is None]
    print(f"{'arm':14} {'pinned':12} {'latest':12}  action")
    print("-" * 100)
    drift = False
    for arm, repo, latest, pinned, action in rows:
        mark = ""
        if latest is None:
            latest = "(unknown)"  # API miss is not drift
        elif pinned and str(latest) != str(pinned):
            mark = "  <-- DRIFT"
            drift = True
        print(f"{arm:14} {str(pinned):12} {str(latest):12}{mark}")
        if mark:
            print(f"{'':14} next: {action}")
    if unknown:
        print(f"\nCould not look up {', '.join(unknown)}: {FAILED[0]}. Nothing says these pins are current.")
        return 2
    if not drift:
        print("\nall pins current.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

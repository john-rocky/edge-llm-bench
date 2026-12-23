#!/usr/bin/env python3
"""Compare upstream engine releases against this repo's pins and print the drift
table plus the exact next command (`./bench release-watch`).

Uses `gh` for the GitHub API, signed in (`gh auth login`). Read-only: bumping a
pin stays a human decision — the flow is documented in docs/OPERATIONS.md.

Exit codes: 0 every engine was looked up (a drift is marked in the table); 2 at least one could not be asked, so
nothing says that the pins are current.
"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


FAILED = []    # one sentence for each call of gh that gave no answer


def gh_json(args):
    try:
        done = subprocess.run(["gh", *args], text=True, capture_output=True)
    except FileNotFoundError:
        FAILED.append("gh is not installed or not on PATH; install it (https://cli.github.com), then run gh auth login")
        return None
    if done.returncode == 0:
        try:
            return json.loads(done.stdout)
        except json.JSONDecodeError:
            pass
    words = (done.stderr.strip() or done.stdout.strip() or "no answer").splitlines()
    FAILED.append(f"gh says: {words[0][:200]}")
    return None


def latest_release(repo):
    d = gh_json(["api", f"repos/{repo}/releases/latest"])
    return d.get("tag_name") if d else None


# the llama.cpp release assets the bench runs (iPhone + Mac, Android) and the Mac CLI tar
LLAMA_ASSETS = ("llama-{tag}-xcframework.zip", "llama-{tag}-bin-android-arm64.tar.gz",
                "llama-{tag}-bin-macos-arm64.tar.gz")


def latest_with_assets(repo, names):
    """The newest release (published_at) that carries every asset in `names` (with {tag} filled in).
    llama.cpp publishes two kinds: the b-builds, prereleases with the binaries, and versioned
    releases (v0.7.0, 2026-10-15) with release notes and a nightly-tag.txt naming the b-build they
    are (b11669); releases/latest returns the versioned one, which has nothing to install."""
    d = gh_json(["api", f"repos/{repo}/releases?per_page=40"])
    if not isinstance(d, list):
        return None
    full = [r for r in d if {n.format(tag=r.get("tag_name")) for n in names}
            <= {a.get("name") for a in r.get("assets") or []}]
    return max(full, key=lambda r: r.get("published_at") or "")["tag_name"] if full else None


def main():
    lock = json.load(open(os.path.join(ROOT, "environment.lock.json")))
    arms = lock["arms"]
    rows = []

    litert = arms.get("litert-lm", {})
    litert_pinned = sorted({c.get("tag") for c in litert.get("captures", {}).values()
                            if c.get("tag")})[-1] if litert.get("captures") else litert.get("default_tag")
    rows.append(("litert-lm", "google-ai-edge/LiteRT-LM",
                 latest_release("google-ai-edge/LiteRT-LM"), litert_pinned,
                 "./bench regress matrices/release-regression-litert.cells "
                 "--engine litert-lm  (bump LITERTLM_TAG in bootstrap.sh first)"))

    rows.append(("llama.cpp", "ggml-org/llama.cpp",
                 latest_with_assets("ggml-org/llama.cpp", LLAMA_ASSETS),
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
        why = FAILED[0] if FAILED else "GitHub named no release"
        print(f"\nCould not look up {', '.join(unknown)}: {why}. Nothing says these pins are current.")
        return 2
    if not drift:
        print("\nall pins current.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Pin the macOS and iOS release builds to one LiteRT-LM tag.

Usage: python3 -I pin_litert_lm.py vX.Y.Z

Reads the tag's commit and its Package.swift from GitHub, then rewrites the LITERT_* lines of
release_common.sh and the version line of project-ddp.yml. The two zips and their SHA-256 come from
Package.swift, and each SHA-256 must equal the digest GitHub publishes for that release asset. A tag
without zips of its own names an earlier release's. LITERT_ZIPS_TAG records which release that is.
"""
import json
from pathlib import Path
import re
import subprocess
import sys

REPO = "google-ai-edge/LiteRT-LM"
HERE = Path(__file__).resolve().parent
COMMON = HERE / "release_common.sh"
PROJECT = HERE.parent.parent / "project-ddp.yml"


def fetch(url):
    return subprocess.run(["/usr/bin/curl", "--disable", "--fail", "--silent", "--show-error", "--location",
                           "--retry", "2", "--connect-timeout", "30", url],
                          check=True, capture_output=True, text=True).stdout


def replace_once(text, pattern, value):
    text, count = re.subn(pattern, lambda _: value, text, flags=re.M)
    if count != 1:
        sys.exit(f"Expected one line matching {pattern!r}, found {count}")
    return text


def main():
    if len(sys.argv) != 2 or not re.fullmatch(r"v\d+\.\d+\.\d+", sys.argv[1]):
        sys.exit(__doc__)
    tag = sys.argv[1]
    refs = dict(reversed(line.split("\t")) for line in subprocess.run(
        ["git", "ls-remote", f"https://github.com/{REPO}.git", f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"],
        check=True, capture_output=True, text=True).stdout.splitlines())
    commit = refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")
    if not commit or not re.fullmatch(r"[0-9a-f]{40}", commit):
        sys.exit(f"No commit for tag {tag}")
    package = fetch(f"https://raw.githubusercontent.com/{REPO}/{commit}/Package.swift")
    zips = {name: (release, checksum) for release, name, checksum in re.findall(
        rf'"https://github\.com/{re.escape(REPO)}/releases/download/(v[\d.]+)/(CLiteRTLM(?:_mac)?)\.xcframework\.zip"'
        r',\s*checksum:\s*"([0-9a-f]{64})"', package)}
    if set(zips) != {"CLiteRTLM", "CLiteRTLM_mac"}:
        sys.exit(f"Package.swift at {tag} does not name the two release zips: {sorted(zips)}")
    releases = {release for release, _ in zips.values()}
    if len(releases) != 1:
        sys.exit(f"Package.swift at {tag} takes its zips from different releases: {sorted(releases)}")
    zips_tag = releases.pop()
    published = {asset["name"]: asset.get("digest") for asset in json.loads(
        fetch(f"https://api.github.com/repos/{REPO}/releases/tags/{zips_tag}"))["assets"]}
    for name, (_, checksum) in zips.items():
        if published.get(f"{name}.xcframework.zip") != f"sha256:{checksum}":
            sys.exit(f"{name}.xcframework.zip of {zips_tag}: the Package.swift checksum is not the published digest")

    text = COMMON.read_text()
    for key, value in (("LITERT_TAG", tag), ("LITERT_REV", commit), ("LITERT_ZIPS_TAG", zips_tag),
                       ("LITERT_IOS_SUM", zips["CLiteRTLM"][1]), ("LITERT_MAC_SUM", zips["CLiteRTLM_mac"][1])):
        text = replace_once(text, rf"^{key}=\S+$", f"{key}={value}")
    project = replace_once(PROJECT.read_text(), r"^# The release stages Vendored/LiteRT-LM at v\S+ \([0-9a-f]{40}\)$",
                           f"# The release stages Vendored/LiteRT-LM at {tag} ({commit})")
    COMMON.write_text(text)
    PROJECT.write_text(project)
    print(f"LiteRT-LM {tag} {commit}, zips of {zips_tag}")


if __name__ == "__main__":
    main()

"""Prepare the Swift sources and verified binary targets for build_yardstick_mac_side.sh."""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path


def fetch(url, path, sha256=None):
    # Recheck cached bytes. Promote only a complete, verified download.
    def digest(file):
        with file.open("rb") as stream:
            h = hashlib.sha256()
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(block)
            return h.hexdigest()

    if sha256 and path.exists() and digest(path) == sha256:
        return
    tmp = path.with_suffix(".download")
    subprocess.run(["curl", "-q", "-fLsS", url, "-o", tmp], check=True)
    if sha256 and digest(tmp) != sha256:
        sys.exit(f"Digest mismatch for {url}")
    tmp.replace(path)
    print(f"Downloaded {path.name}" + (f" sha256:{sha256}" if sha256 else ""), flush=True)


def prepare(repo, tag, app, cache):
    block = json.loads((repo / "environment.lock.json").read_text())["mac_side_builds"][tag]
    arms = block["arms"]
    lite, llama, mlx = (arms[k] for k in ("litert-lm", "llama.cpp", "mlx-swift"))
    vendor = app / "Vendored"
    package = vendor / "LiteRT-LM"
    package.mkdir()
    rev = lite["revision"]
    # The full LiteRT-LM repository contains large non-Swift test inputs.
    # Use its Git tree to fetch and authenticate only the Swift package.
    tree = cache / "litert-tree.json"
    fetch(f"https://api.github.com/repos/google-ai-edge/LiteRT-LM/git/trees/{rev}?recursive=1", tree)
    listing = json.loads(tree.read_text())
    if listing["truncated"]:
        sys.exit("Incomplete LiteRT-LM source tree")
    for entry in listing["tree"]:
        path = entry["path"]
        if entry["type"] != "blob" or not (path == "Package.swift" or path.startswith("swift/")):
            continue
        target = package / path
        target.parent.mkdir(parents=True, exist_ok=True)
        fetch(f"https://raw.githubusercontent.com/google-ai-edge/LiteRT-LM/{rev}/{path}", target)
        data = target.read_bytes()
        if hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() != entry["sha"]:
            sys.exit(f"Unexpected LiteRT-LM source at {path}")
    manifest = (package / "Package.swift").read_text()
    # Read the exact Mac target; a changed upstream manifest must stop the build.
    pattern = r'\.binaryTarget\(\s*name: "CLiteRTLM_mac",\s*url:\s*"([^"]+)",\s*checksum: "([0-9a-f]+)"\s*\)'
    match = re.search(pattern, manifest)
    if not match or match.groups() != (lite["artifact_url"], lite["artifact_sha256"]):
        sys.exit("Nightly Mac binary target differs from the side registry")
    release = cache / "llama-release.json"
    fetch("https://api.github.com/repos/ggml-org/llama.cpp/releases/tags/" + llama["version"], release)
    metadata = json.loads(release.read_text())
    if metadata["tag_name"] != llama["version"] or not any(
        a["browser_download_url"] == llama["artifact_url"] and a["digest"] == "sha256:" + llama["artifact_sha256"]
        for a in metadata["assets"]
    ):
        sys.exit("llama.cpp release asset differs from the side registry")
    for arm, destination in ((lite, package), (llama, vendor)):
        archive = cache / arm["artifact_url"].rsplit("/", 1)[1]
        fetch(arm["artifact_url"], archive, arm["artifact_sha256"])
        subprocess.run(["ditto", "-x", "-k", archive, destination], check=True)
    # Some llama releases put the xcframework under build-apple/.
    nested = vendor / "build-apple/llama.xcframework"
    if nested.exists():
        nested.rename(vendor / "llama.xcframework")
    mac_fw, = package.rglob("CLiteRTLM_mac.xcframework")
    manifest = manifest[:match.start()] + (
        f'.binaryTarget(name: "CLiteRTLM_mac", path: "{mac_fw.relative_to(package)}")'
    ) + manifest[match.end():]
    # This project is Mac-only. SwiftPM otherwise downloads the unused iOS binary.
    manifest = re.sub(r'    \.binaryTarget\(\s*name: "CLiteRTLM",.*?\n    \),\n', '', manifest, flags=re.S)
    manifest = manifest.replace('        .target(name: "CLiteRTLM", condition: .when(platforms: [.iOS])),\n', '')
    (package / "Package.swift").write_text(manifest)
    patches = repo / "ios/BenchmarkApp/patches"
    subprocess.run(["patch", "--batch", "-F", "0", "-p1", "-i",
                    patches / "litert-lm-nightly-20261208-benchmarkinfo-turns.patch"], cwd=package, check=True)

    fetch(mlx["artifact_url"], cache / "mlx-swift-lm.tar.gz", mlx["artifact_sha256"])
    # Compile the witness into the executable. Renaming or copying the binary,
    # or setting BENCH_ENGINE_PINS_FILE, cannot turn it into a pinned yardstick.
    lines = [f'    static let tag = "{tag}"', '    static let pins: [String: [String: String]] = [']
    for arm, pin in arms.items():
        version = pin["version"] + f" [engine-build={tag}]"
        artifact = f'{pin["artifact_url"]} sha256:{pin["artifact_sha256"]}'
        lines.append(f'        "{arm}": ["version": "{version}", "artifact": "{artifact}"],')
    (app / "Sources/Models/MacSideBuild.swift").write_text("enum MacSideBuild {\n" + "\n".join(lines) + "\n    ]\n}\n")
    (app.parents[1] / "mlx.revision").write_text(mlx["version"] + "\n")

    # Inherit the existing three-engine project; use the dashboard's locked MLX
    # packages and its current prefill implementation. The generated project lives here.
    resolved = repo / "ios/BenchmarkApp/BenchmarkApp.xcodeproj/project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
    pins = {p["identity"]: p["state"] for p in json.loads(resolved.read_text())["pins"]}
    if pins["mlx-swift-lm"]["revision"] != mlx["version"]:
        sys.exit("The resolved MLX revision differs from this side build")
    (app / "project-side.yml").write_text(f"""include:
  - project-yardstick-release.yml
packages:
  mlx-swift:
    exactVersion: "{pins['mlx-swift']['version']}"
  mlx-swift-lm:
    revision: {mlx['version']}
targets:
  yardstick:
    sources:
      - path: Sources/Models/MLXNativePrefill.swift
    settings:
      base:
        SWIFT_ACTIVE_COMPILATION_CONDITIONS: "$(inherited) YARDSTICK_MAC_RELEASE YARDSTICK_MAC_SIDE"
""")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))

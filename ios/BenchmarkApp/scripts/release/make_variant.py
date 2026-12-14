#!/usr/bin/env python3
"""Derive a bundle whose LiteRT-LM library is built from the tag, from the bundle with the Swift package's library.

make_variant.py RELEASE_DIR WORK_ROOT OFFICIAL_ARCHIVE LIB_DIR webgpu|metal

RELEASE_DIR is the worktree's scripts/release (for release_files). Every dylib of LIB_DIR
replaces or joins the bundle's files; engine-pins.json, BUNDLE.json and BUNDLE.sha256 are
rewritten to name what the bundle now holds. Nothing else changes.
"""
import shutil
import sys
import tempfile
from pathlib import Path

release_dir, work, official, lib_dir, arm = sys.argv[1:]
sys.path.insert(0, release_dir)
sys.dont_write_bytecode = True
import release_files as rf  # noqa: E402

work, official, lib_dir = Path(work), Path(official), Path(lib_dir)
backend = {"webgpu": "WebGPU", "metal": "Metal"}[arm]

info = dict(line.split("=", 1) for line in (lib_dir / "BUILD_INFO").read_text().splitlines() if "=" in line)
sums = {name: sha for sha, name in (l.split() for l in (lib_dir / "SHA256SUMS").read_text().splitlines())}
dylibs = sorted(p.name for p in lib_dir.glob("*.dylib"))
rf.require(dylibs == sorted(sums), f"SHA256SUMS does not list exactly the dylibs: {dylibs}")
for name in dylibs:
    rf.require(rf.digest(lib_dir / name) == sums[name], f"SHA-256 differs from SHA256SUMS: {name}")
rf.require(("gpu_accelerator=metal" in info["flags"]) == (arm == "metal"),
           f"BUILD_INFO flags do not match {arm}: {info['flags']}")

staging = Path(tempfile.mkdtemp(prefix=f"arm-{arm}.", dir=work / "cache"))
unpacked = staging / "unpack"
unpacked.mkdir()
bundle = staging / "payload"
with tempfile.TemporaryFile("w+") as quiet:
    real, sys.stdout = sys.stdout, quiet
    try:
        rf.extract(official, unpacked)
    finally:
        sys.stdout = real
[source] = unpacked.iterdir()
base_name = source.name
source.rename(bundle)

for name in dylibs:
    target = bundle / name
    target.unlink(missing_ok=True)
    shutil.copyfile(lib_dir / name, target)
    target.chmod(0o755)

manifest = rf.read_json(bundle / "BUNDLE.json")
description = (f"built from LiteRT-LM tag {info['tag']} ({info['commit']}), target {info['target']}, "
               f"flags {info['flags']}; one test rule's attribute line removed from swift/BUILD so that the package "
               f"loads (no library source changed); GPU backend {backend}; "
               + ", ".join(f"{name} sha256:{sums[name]}" for name in dylibs))
pins = rf.read_json(bundle / "engine-pins.json")
rf.require(info["tag"] == manifest["litertlm"], "The library tag is not the bundle's LiteRT-LM tag")
pins["litert-lm"] = {"version": info["tag"], "artifact_mac": description}
rf.write_json(bundle / "engine-pins.json", pins)
manifest["engine_pins"] = pins
manifest["deviations"] = [d for d in manifest["deviations"] if not d.startswith("LiteRT-LM")] + [
    f"LiteRT-LM: engine {info['tag']}, GPU backend {backend}. The Swift package's binary "
    f"(libCLiteRTLM_mac.dylib) is replaced by a library {description}. This is not a Google release asset."
]
rf.write_json(bundle / "BUNDLE.json", manifest)

(bundle / "BUNDLE.sha256").unlink()
payload = rf.payload(bundle)
(bundle / "BUNDLE.sha256").write_text("".join(f"{rf.digest(p)}  ./{n}\n" for n, p in payload.items()))
manifest_sum = rf.digest(bundle / "BUNDLE.sha256")

date = base_name.split("-", 1)[0]
name = (f"{date}-yardstick-{manifest['bench_commit'][:12]}-llama_{manifest['llama_tag']}-"
        f"{manifest['litertlm']}-{arm}-{manifest_sum[:12]}")
bundle = bundle.rename(staging / name)
archive = work / "exports" / f"{name}.tar.gz"
rf.require(not archive.exists(), f"Archive exists: {archive}")
rf.archive_bundle(bundle, archive)
(work / "exports" / f"{name}.tar.gz.sha256").write_text(f"{rf.digest(archive)}  {archive.name}\n")
shutil.rmtree(staging)
print(archive)

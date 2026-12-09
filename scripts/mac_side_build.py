"""Bind a Mac side campaign to the engine libraries beside its capture executable."""
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
WITNESS = "mac-side-build.json"
# project-yardstick-release.yml searches @executable_path, then its Frameworks directory.
LIBRARIES = {"litert-lm": "libCLiteRTLM_mac.dylib",
             "llama.cpp": "llama.framework/Versions/Current/llama"}


def binary_witness(tag, yardstick, lock):
    block = lock.get("mac_side_builds", {}).get(tag)
    if not block:
        raise ValueError(f"unknown Mac side build {tag!r}")
    if not Path(yardstick).is_file():
        raise ValueError(f"missing side yardstick: {yardstick}")
    products = Path(yardstick).parent
    digests = {}
    for arm, library in LIBRARIES.items():
        path = products / library
        if not path.exists():
            path = products / "Frameworks" / library
        digest = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                digest.update(chunk)
        actual = digest.hexdigest()
        expected = block["arms"].get(arm, {}).get("macos_binary_sha256")
        if actual != expected:
            raise ValueError(f"{tag} {library}: sha256 {actual}, expected {expected}")
        digests[arm] = actual
    return {"engine_build": tag, "binary_sha256": digests}


def campaign_witness(tag, yardstick, omlx_tag, lock):
    witness = binary_witness(tag, yardstick, lock) if tag else {}
    if omlx_tag:
        pin = lock.get("mac_side_builds", {}).get(omlx_tag, {}).get("arms", {}).get("omlx")
        if not pin:
            raise ValueError(f"unknown oMLX build {omlx_tag!r}")
        witness["omlx_build"] = omlx_tag
    return witness


def start_campaign(directory, tag=None, yardstick=None, omlx_tag=None):
    import fcntl  # Mac campaign startup only

    pending = directory.parent.parent / ".mac-side-pending" / directory.name
    witness = None
    if tag or omlx_tag:
        lock = json.loads((ROOT / "environment.lock.json").read_text())
        witness = campaign_witness(tag, yardstick, omlx_tag, lock)
    # Serialize just directory creation and the marker, including racing regular starts.
    directory.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(directory.parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if witness:
            if pending.exists() or directory.exists():
                raise ValueError(f"choose a fresh campaign name: {directory.name} already exists")
            pending.mkdir(parents=True)
            (pending / WITNESS).write_text(json.dumps(witness, indent=2) + "\n")
            return pending
        if pending.exists() or (directory / WITNESS).exists():
            raise ValueError(f"{directory.name} belongs to a Mac side build")
        directory.mkdir(exist_ok=True)
        return directory
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        print(start_campaign(Path(sys.argv[1]), *sys.argv[2:]))
    except (OSError, ValueError) as error:
        sys.exit(f"refusing capture: {error}")

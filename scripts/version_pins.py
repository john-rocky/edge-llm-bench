"""Which version of an engine this tree pins for a platform: android/engine-pins.json, windows/engine-pins.json and
environment.lock.json. The tables and the session check read it here. This file loads nothing of the weekly job: results are
summed up and sent also on a day when the job itself does not start."""
import datetime
import json
import os
import re


# a LiteRT-LM release tag (v0.18.0); main@1dadd00c, main-20260821-selfbuilt and the like are not
RELEASE_TAG_RE = re.compile(r"v?(\d+)\.(\d+)(?:\.(\d+))?")


def block_applies(block, day):
    """A registry block with a tag applies to a sitting on or after its `since` day (YYYY-MM-DD);
    without a since, or a sitting day, always."""
    if not block or not block.get("tag"):
        return False
    try:
        since = datetime.date.fromisoformat(str(block.get("since")))
    except ValueError:
        return True
    return day is None or day >= since


def llama_before(arms, day):
    """(pin, registry key) of llama.cpp for a sitting before arms.llama.cpp.since: the pin it
    replaced (previous.tag), on every platform; None from the since day on, or without one."""
    llama = arms.get("llama.cpp") or {}
    prev = (llama.get("previous") or {}).get("tag")
    if prev and not block_applies(llama, day):
        return prev, f"environment.lock.json arms.llama.cpp.previous.tag (before {llama.get('since')})"
    return None


def registry_pin(platform, runtime, pins, lock, day=None):
    """(pin, registry key) the registry names for a record's arm, or (None, why). The Mac's LiteRT-LM
    (Linux too) is arms.litert-lm.mac and the iPhone's arms.litert-lm.ios when the lock has that block and the
    sitting's day (sitting_day) is on or after its since day; without it, default_tag. llama.cpp
    reads the same way: the Mac's and the iPhones' arms.llama.cpp.mac / .ios when the block applies
    (block_applies; a block without since always does), else arms.llama.cpp.tag from the lock's
    since day on and its previous.tag before it (llama_before); Android, android_pins from that
    since day on and previous.tag before it. MLX: the Mac's and the iPhones' arms.mlx-swift-lm.mac /
    .ios revision when that block applies, else arms.mlx-swift-lm.revision."""
    arms = (lock or {}).get("arms") or {}
    if platform == "android":
        ap = (pins or {}).get("android_pins") or {}
        if runtime in ("llama.cpp-npu", "llama.cpp-gpu", "litert-lm-npu"):
            return None, "side build (engine-build=, its own tag)"
        for prefix, key in (("litert-lm", "litert-lm"), ("llama.cpp", "llama.cpp"),
                            ("onnxruntime-genai", "onnxruntime-genai"), ("executorch", "executorch")):
            if runtime == prefix or runtime.startswith(prefix + "-"):
                if key == "llama.cpp" and llama_before(arms, day):
                    return llama_before(arms, day)
                if ap.get(key):
                    # An Android record names the engine version in the entry. For ONNX this includes both library versions.
                    entry = (pins.get(key) or {}).get(ap[key]) or {}
                    return entry.get("engine_version", ap[key]), f"android/engine-pins.json android_pins.{key}"
                # before android_pins (2026-10-15, d33ffa53) the lock carried the Android pins
                arm = arms.get(key) or {}
                droid = arm.get("android") or {}
                aar = re.search(r"/download/v?([0-9][^/]*)/", (droid.get("release_aar") or {}).get("url", ""))
                pin = (droid.get("tag") or droid.get("tag_built") if key == "litert-lm" else
                       arm.get("tag") if key in ("llama.cpp", "executorch") else
                       aar.group(1) if aar else None)
                return pin, f"environment.lock.json arms.{key} (android)"
        return None, "no registry entry"
    windows = ((pins or {}).get("windows_pins") or {}).get(re.sub(r"^(litert-lm|llama\.cpp).*", r"\1", runtime))
    if platform == "windows" and windows:
        return windows, "windows/engine-pins.json windows_pins"
    built = [tag for tag in (pins or {}).get("windows_litert") or [] if release_of(tag)]
    if platform == "windows" and runtime.startswith("litert-lm") and built:
        # before windows_pins named LiteRT-LM a list ran the newest release built for the PC; the lock's tag is the other machines'
        return max(built, key=release_of), "windows/engine-pins.json litert-lm, its newest release"
    if platform == "mac" and runtime == "litert-lm-npu":
        return None, "side build (LiteRT-LM Python package with Apple CoreAI dispatch)"
    if platform == "mac" and runtime == "mlx-lm":
        # Python MLX: the pinned core release (scripts/mlxlm_mac.py checks the venv and libraries against it)
        block = (arms.get("mlx-lm") or {}).get("mac") or {}
        if not block.get("engine_version"):
            return None, "no environment.lock.json arms.mlx-lm.mac"
        return block["engine_version"], f"environment.lock.json arms.mlx-lm.mac.engine_version (since {block.get('since')})"
    if runtime in ("litert-lm", "litert-lm-cpu"):
        litert = arms.get("litert-lm") or {}
        # the Linux package is the release the Mac's block pins (linux_engines.releases)
        block = (litert.get({"linux": "mac"}.get(platform, platform)) or {}) if platform in ("mac", "ios", "linux") else {}
        if block_applies(block, day):
            at = f", registered at {block['registered_at']}" if block.get("registered_at") else ""
            return block["tag"], f"environment.lock.json arms.litert-lm.{platform}.tag (since {block.get('since')}{at})"
        return litert.get("default_tag"), "environment.lock.json arms.litert-lm.default_tag"
    if runtime == "llama.cpp" or (platform == "mac" and runtime == "llama.cpp-cpu"):
        llama = arms.get("llama.cpp") or {}
        block = (llama.get(platform) or {}) if platform in ("mac", "ios") else {}
        if block_applies(block, day):
            since = f" (since {block['since']})" if block.get("since") else ""
            at = f", registered at {block['registered_at']}" if block.get("registered_at") else ""
            return block["tag"], f"environment.lock.json arms.llama.cpp.{platform}.tag{since}{at}"
        since = f" (since {llama['since']})" if llama.get("since") else ""
        return llama_before(arms, day) or (llama.get("tag"), "environment.lock.json arms.llama.cpp.tag" + since)
    if runtime == "mlx-swift":
        mlx = arms.get("mlx-swift-lm") or {}
        block = (mlx.get(platform) or {}) if platform in ("mac", "ios") else {}
        if block_applies(block, day) and block.get("revision"):
            at = f", registered at {block['registered_at']}" if block.get("registered_at") else ""
            return block["revision"], (f"environment.lock.json arms.mlx-swift-lm.{platform}.revision "
                                       f"(since {block.get('since')}{at})")
        return mlx.get("revision"), "environment.lock.json arms.mlx-swift-lm.revision"
    if runtime == "core-ai":
        return (arms.get("coreai-models") or {}).get("tag"), "environment.lock.json arms.coreai-models.tag"
    if runtime == "core-ai-ane":
        return ((arms.get("coreai-models") or {}).get("stock-v1") or {}).get("describe"), \
            "environment.lock.json arms.coreai-models.stock-v1.describe"
    if runtime.startswith("onnxruntime-genai") and platform == "mac":
        return (((arms.get("onnxruntime-genai") or {}).get("mac") or {}).get("packages") or {}).get(
            "onnxruntime-genai"), "environment.lock.json arms.onnxruntime-genai.mac.packages"
    if runtime.startswith("onnxruntime-genai"):
        url = (((arms.get("onnxruntime-genai") or {}).get(platform) or {}).get("release_zip") or {}).get("url", "")
        m = re.search(r"/download/v?([0-9][^/]*)/", url)
        return (m.group(1) if m else None), f"environment.lock.json arms.onnxruntime-genai.{platform}.release_zip"
    if runtime.startswith("executorch") and platform == "mac":
        return (arms.get("executorch") or {}).get("tag"), "environment.lock.json arms.executorch.tag"
    for arm, key in (("cactus", "commit"), ("uzu", "tag")):
        if runtime == arm:
            return (arms.get(arm) or {}).get(key), f"environment.lock.json arms.{arm}.{key}"
    return None, "no registry entry"


def release_of(tag):
    """A LiteRT-LM release tag (v0.18.0, 0.18.0, v0.18) -> (0, 18, 0), compared as numbers; None for a
    stamp that is not one (main@1dadd00c, main-20260821-selfbuilt, litertlm-android:0.17.0)."""
    m = RELEASE_TAG_RE.fullmatch(str(tag or "").strip())
    return tuple(int(g or 0) for g in m.groups()) if m else None


def registry_files(load):
    """(android pins with windows_pins, environment.lock.json). load: a path in the tree -> its JSON, {} without the file."""
    windows = load("windows/engine-pins.json")
    return (dict(load("android/engine-pins.json"), windows_pins=windows.get("windows_pins") or {}, windows_litert=list(windows.get("litert-lm") or {})),
            load("environment.lock.json"))


def on_disk(root):
    """registry_files of the tree at `root`, as its files are now."""
    def load(rel):
        try:
            with open(os.path.join(root, rel), encoding="utf-8") as stream:
                return json.load(stream)
        except (OSError, ValueError):
            return {}
    return registry_files(load)

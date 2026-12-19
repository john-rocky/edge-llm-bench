"""Read the current LiteRT-LM pin shared by the weekly benchmark commands."""

import re

from release_manifest import VERSION, require


LOCK = "environment.lock.json"
ANDROID_PINS = "android/engine-pins.json"
BOOTSTRAP = "ios/BenchmarkApp/scripts/bootstrap.sh"
LOCK_BLOCKS = ("mac", "ios", "android")
DEFAULT_TAG = re.compile(r'^(LITERTLM_TAG="\$\{LITERTLM_TAG:-)(' + VERSION + r')(\}")$', re.M)


def coherent_tag(litert, pins, bootstrap):
    matches = list(DEFAULT_TAG.finditer(bootstrap))
    require(len(matches) == 1, f"{BOOTSTRAP}: expected one LiteRT-LM default")
    tags = {f"{LOCK} {block}": litert[block]["tag"] for block in LOCK_BLOCKS}
    tags[ANDROID_PINS] = pins["android_pins"]["litert-lm"]
    tags[BOOTSTRAP] = matches[0][2]
    for field in ("tag_built", "observed"):
        if field in litert["android"]:
            tags[f"{LOCK} android.{field}"] = litert["android"][field]
    if len(set(tags.values())) != 1:
        raise ValueError("old pin mismatch: " + ", ".join(f"{path}={tag}" for path, tag in tags.items()))
    return tags[BOOTSTRAP]

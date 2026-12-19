#!/usr/bin/env python3
"""Check whether published benchmark bundles cover a newer weekly LiteRT-LM pin."""

import argparse
from datetime import date
from http.client import HTTPException
import json
from pathlib import Path
import re
import sys
from urllib.request import urlopen

if __name__ == "__main__":
    sys.dont_write_bytecode = True  # The command also works in a read-only checkout.

from release_manifest import SHA256, VERSION, by_key, read_json, require
from validate_cells import parse_line

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_INDEX = "https://raw.githubusercontent.com/john-rocky/edge-llm-bench/main/releases/index.json"
LOCK = "environment.lock.json"
ANDROID_PINS = "android/engine-pins.json"
BOOTSTRAP = "ios/BenchmarkApp/scripts/bootstrap.sh"
SCHEDULE = "ops/dashboard-v1/schedule.json"
LITERT = "arms.litert-lm"
WEEKLY = {
    "android": ("android", "android-arm64", ("standard", "pregpu")),
    "macos-arm64": ("mac", "macos-arm64", ("standard",)),
    "ios": ("ios", "ios-arm64", ("standard",)),
}


def version_key(tag):
    return tuple(map(int, tag[1:].split(".")))


def read_index(source):
    if source.startswith(("https://", "http://")):
        with urlopen(source, timeout=30) as response:
            return json.load(response)
    return read_json(Path(source))


def indexed_bundles(index, platform, variants, releases):
    """Group the latest usable archives by actual library version and index variant."""
    versions = {}
    for tag, builds in index["latest"].get(platform, {}).items():
        if not re.fullmatch(VERSION, tag):
            continue  # The weekly set uses stable releases.
        for variant in variants:
            if variant not in builds:
                continue
            choice = builds[variant]
            release = releases[choice["tag"]]
            require(release["platform"] == platform, f"{release['tag']}: expected {platform}")
            if release["prerelease"]:
                continue
            archives = by_key(release["archives"], "name")
            release_version = release["engines"].get("litert-lm", {}).get("version")
            names = choice["archives"]
            require(isinstance(names, list), f"{release['tag']}: expected a list of latest archives")
            for name in names:
                archive = archives[name]
                if (archive.get("litert_lm_library_version") or release_version) == tag:
                    versions.setdefault(tag, {}).setdefault(variant, []).append({
                        "platform": platform, "variant": variant, "name": name, "sha256": archive["sha256"],
                    })
    return versions


def weekly_android_files(root):
    schedule = read_json(root / SCHEDULE)
    files = {schedule["anchors"], schedule["cells"]}
    for device in schedule["devices"].values():
        if device["platform"] in ("android", "ddp"):
            if device.get("cells"):
                files.add(device["cells"])
            for field in ("parts", "split", "extra_cells"):
                files.update(part["cells"] for part in device.get(field, []))
    return sorted(files)


def pin_edits(root, target, litert, android, bundles):
    edits = []

    def add(file, key, old, new, archives):
        if old != new:
            edits.append(dict(file=file, key=key, old_value=old, new_value=new, archives=archives))

    standard, pregpu = (bundles["android"][variant] for variant in ("standard", "pregpu"))
    for platform, (block, _, _) in WEEKLY.items():
        pin = litert[block]
        archives = bundles[platform]["standard"]
        prefix = f"{LITERT}.{block}"
        add(LOCK, f"{prefix}.tag", pin["tag"], target, archives)
        add(LOCK, f"{prefix}.since", pin["since"], "<weekly rollout date YYYY-MM-DD>", archives)
    add(ANDROID_PINS, "android_pins.litert-lm", android["android_pins"]["litert-lm"], target, standard)

    apple = bundles["macos-arm64"]["standard"] + bundles["ios"]["standard"]
    defaults = re.findall(rf'^LITERTLM_TAG="\$\{{LITERTLM_TAG:-({VERSION})\}}"$',
                          (root / BOOTSTRAP).read_text(encoding="utf-8"), re.MULTILINE)
    require(len(defaults) == 1, f"{BOOTSTRAP}: expected one LiteRT-LM default")
    add(BOOTSTRAP, "LITERTLM_TAG", defaults[0], target, apple)

    build_pins = android.get("litert-lm", {})
    for label, archives in ((target, standard), (f"{target}-pregpu", pregpu)):
        if label not in build_pins:
            add(ANDROID_PINS, f"litert-lm.{label}", None, "<build record from archive contents>", archives)

    for file in weekly_android_files(root):
        matches = {}
        for lineno, raw in enumerate((root / file).read_text(encoding="utf-8").splitlines(), 1):
            line = raw.partition("#")[0].strip()
            if not line:
                continue
            platform, runtime, _, _, opts = parse_line(line)
            label = opts.get("engine-build", "")
            if (platform == "android" and runtime == "litert-lm" and not opts.get("manual")
                    and not opts.get("exclude") and re.fullmatch(rf"{VERSION}-pregpu", label)):
                matches.setdefault(label, []).append(str(lineno))
        for label, lines in matches.items():
            add(file, f"engine-build at lines {', '.join(lines)}", label, f"{target}-pregpu", pregpu)
    return edits


def report(index, root):
    require(index["schema"] == 1, "unsupported release index schema")
    releases = by_key(index["releases"], "tag")
    android = read_json(root / ANDROID_PINS)
    litert = read_json(root / LOCK)["arms"]["litert-lm"]
    rows, available, complete = {}, {}, {}
    for platform, (block, index_platform, variants) in WEEKLY.items():
        # The Android flat build is pinned in android_pins. The lock mirrors it and records its date.
        lock_pin = litert[block]
        pinned = android["android_pins"]["litert-lm"] if platform == "android" else lock_pin["tag"]
        require(re.fullmatch(VERSION, pinned), f"{platform}: expected a stable LiteRT-LM pin, got {pinned!r}")
        require(re.fullmatch(VERSION, lock_pin["tag"]), f"{LOCK}: invalid LiteRT-LM tag for {block}")
        since = date.fromisoformat(lock_pin["since"]).isoformat()
        available[platform] = indexed_bundles(index, index_platform, variants, releases)
        required = set(variants)
        complete[platform] = {tag for tag, builds in available[platform].items() if builds.keys() >= required}
        rows[platform] = dict(pinned=pinned, since=since, variants=list(variants),
                              newest=max(complete[platform], key=version_key, default=None))
        if lock_pin["tag"] != pinned:
            rows[platform]["lock_pin"] = lock_pin["tag"]

    common = set.intersection(*complete.values())
    # The session checker requires the same move across platforms, above the newest registered pin.
    floor = max(version_key(row["pinned"]) for row in rows.values())
    floor = max(floor, version_key(litert["android"]["tag"]))
    target = max((tag for tag in common if version_key(tag) > floor), key=version_key, default=None)
    result = dict(platforms=rows, new_version=target, blocked_version=None, blocked_platforms=[], edits=[], notes=[])
    if target:
        bundles = {platform: versions[target] for platform, versions in available.items()}
        for builds in bundles.values():
            for archives in builds.values():
                for archive in archives:
                    require(SHA256.fullmatch(archive["sha256"] or ""), f"{archive['name']}: missing or invalid SHA-256")
        result["verdict"] = f"new version {target} on every platform"
        result["edits"] = pin_edits(root, target, litert, android, bundles)
        result["notes"] = [
            "The edits above are the pin values only, not the whole move (the lock's previous block, its "
            "captures entry and the Android build facts are left out).",
            f"The whole move: python3 scripts/pin_bump.py {target} --date <rollout date> --dry-run, then without --dry-run.",
        ]
    else:
        seen = set().union(*(versions.keys() for versions in available.values()))
        newest = max((tag for tag in seen if version_key(tag) > floor), key=version_key, default=None)
        if newest:
            blocked = [platform for platform, versions in complete.items() if newest not in versions]
        else:
            blocked = [platform for platform, versions in complete.items()
                       if not any(version_key(tag) > floor for tag in versions)]
        result.update(blocked_version=newest, blocked_platforms=blocked)
        missing = ", ".join(blocked)
        detail = (f"missing required bundles for {newest} on {missing}" if newest
                  else f"no newer complete bundle on {missing}")
        result["verdict"] = f"no version newer than the pins on every platform ({detail})"
    return result


def print_text(result):
    for platform, row in result["platforms"].items():
        newest = row["newest"] or "none"
        registered = f"lock pin {row['lock_pin']} since {row['since']}" if "lock_pin" in row else f"since {row['since']}"
        print(f"{platform}: pinned {row['pinned']} ({registered}), newest {newest} "
              f"({', '.join(row['variants'])})")
    print(result["verdict"])
    for edit in result["edits"]:
        print(f"{edit['file']} {edit['key']}: {json.dumps(edit['old_value'])} -> {json.dumps(edit['new_value'])}")
        for archive in edit["archives"]:
            print(f"  {archive['name']} sha256={archive['sha256']}")
    for note in result["notes"]:
        print(note)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", default=PUBLIC_INDEX, metavar="PATH_OR_URL",
                        help="release index JSON (default: the public raw index)")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    try:
        result = report(read_index(args.index), ROOT)
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"{parser.prog}: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print_text(result)
    return 10 if result["new_version"] else 0


if __name__ == "__main__":
    sys.exit(main())

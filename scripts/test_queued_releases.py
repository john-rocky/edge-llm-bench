#!/usr/bin/env python3
"""The weekly lists pass their own check with a new release beside the pin."""

from collections import Counter
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
from unittest.mock import patch

import hold_eta
import linux_engines
import validate_cells
import version_trigger as trigger
from release_manifest import read_json, write_json

RELEASES = {
    "litert-lm": ("v99.0.0", "v99.1.0"),
    "llama.cpp": ("b99990", "b99999"),
    "mlx-swift": ("99.0.0", "99.1.0"),
}
SCHEDULE = trigger.pin_watch.SCHEDULE
INDEX = "releases/index.json"
REGISTRIES = (trigger.PINS, trigger.MAC_PINS, *trigger.PROGRAM_PINS, INDEX)
# The iPhone measures with two apps and the validator refuses beside= on its lists.
PLATFORMS = ("android", "mac", "windows", "linux")


def digest(name):
    return hashlib.sha256(name.encode()).hexdigest()


def register(root, runtime, tag):
    """Give the copied registers a release with its own program on each machine that takes it."""
    android, mac, windows, linux, index = (read_json(root / name) for name in REGISTRIES)
    if runtime in android:
        pin = android["android_pins"][runtime]
        suffix = "-pregpu" if runtime == "litert-lm" else "-snapdragon"
        for kind in ("", suffix):
            label = tag + kind
            builds = android[runtime]
            source = builds.get(pin + kind) or next(entry for name, entry in reversed(list(builds.items()))
                                                   if name.endswith(kind))
            files = trigger.build_files(source)
            builds[label] = {**source, "engine_version": tag,
                             **{key: digest(f"{label}/{key}") for key in files if key != "so_files"}}
            if "so_files" in files:
                builds[label]["so_files"] = {name: digest(f"{label}/{name}") for name in files["so_files"]}
        windows_pin = windows["windows_pins"][runtime]
        for name, entry in list(windows[runtime].items()):
            if entry["tag"] == windows_pin:
                windows[runtime][name.replace(windows_pin, tag)] = {**entry, "tag": tag, "engine_version": tag}
        if runtime == "litert-lm":
            packages = windows["litert-lm-package"]
            package = packages[windows["windows_pins"]["litert-lm-package"]]
            packages[tag] = {**package, "tag": tag, "engine_version": tag, "folder": f"test-{tag}",
                             "sha256": digest(tag), "library_sha256": digest(f"{tag}/library")}
        source = next(iter(linux[runtime].values()))
        linux[runtime][tag] = {**source, "artifact_sha256": digest(f"linux/{tag}")}
    if runtime in trigger.mac_program.OWN_BUILDS:
        key = trigger.mac_program.OWN_BUILDS[runtime]
        mac.setdefault(key, {})[tag] = {"program_sha256": digest(f"mac/{tag}")}
    else:
        platform = trigger.mac_program.PLATFORM
        release, archive = f"test-mac-{tag}", f"test-mac-{tag}.tar.gz"
        index["latest"][platform][tag] = {"standard": {"tag": release, "archives": [archive]}}
        index["releases"].append({"tag": release, "platform": platform, "engines": {runtime: {"version": tag}},
                                  "archives": [{"name": archive, "sha256": digest(archive), "bytes": 1}]})
    for name, registry in zip(REGISTRIES, (android, mac, windows, linux, index)):
        write_json(root / name, registry)


def errors_in(root, name):
    """Count each error with its row text, since inserting a line moves the rows below it."""
    path = root / name
    errors, _ = validate_cells.validate_file(path, schedule_path=root / SCHEDULE)
    lines = path.read_text().splitlines()
    out = {}
    for error in errors:
        number, words = error[len(str(path)) + 1:].split(": ", 1)
        out.setdefault((lines[int(number) - 1], words), []).append(f"{name}:{number}: {words}")
    return out


def list_errors(root, names):
    linux = read_json(root / "ops/linux-engines.json")
    with patch.multiple(linux_engines, ROOT=root, LLAMA_LINUX=linux["llama.cpp"], LITERT_LINUX=linux["litert-lm"]):
        return {name: errors_in(root, name) for name in names}


def check(root):
    schedule = read_json(trigger.ROOT / SCHEDULE)
    files = trigger.weekly_lists(trigger.ROOT, schedule)
    inputs = {*files, *REGISTRIES, SCHEDULE, "environment.lock.json", schedule["anchors"]}
    for name in inputs:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(trigger.ROOT / name, target)

    before = {name: (root / name).read_bytes() for name in files}
    baseline = list_errors(root, files)
    weekly = {(words[1], words[0]) for data in before.values() for raw in data.decode().splitlines()
              if (words := raw.partition("#")[0].split()) and words[0] in PLATFORMS
              and not any(word.startswith("exclude=") for word in words[4:])}
    lock = read_json(root / "environment.lock.json")
    android_phones = [key for key, device in schedule["devices"].items() if device["platform"] == "android"]
    # Each phone measures by day too. This asks whether a release gets its lines, not whether the lists of today leave them a night.
    lengths = {key: {**hold_eta.history(os.devnull, key), "by_day": [[day, 24 * 3600, False] for day in range(7)]}
               for key in android_phones}
    problems = []
    for runtime, (first, second) in RELEASES.items():
        for tag in (first, second):
            register(root, runtime, tag)
            args = root, runtime, tag, trigger.mac_versions(lock)[runtime], "2000-01-01", root / "logs"
            if tag == first:
                stats, _, _, _, phones = trigger.queue_twins(*args, lengths=lengths, mac_pairs=True)
            else:
                # The Mac replaces the previous release beside each row. Elsewhere the release request makes room first.
                stats, _, _, _, _ = trigger.queue_twins(*args, on={"mac": None}, lengths=lengths)
                on = dict.fromkeys(p for p in PLATFORMS if p != "mac")
                (other, _, _, _, phones), _ = trigger.queue_in_place(*args, lengths, over=(first,), on=on)
                stats.update({p: other[p] for p in on if p in other})
            after = {name: (root / name).read_bytes() for name in files}
            counts = Counter()
            for name, data in after.items():
                for raw in data.decode().splitlines():
                    words = raw.partition("#")[0].split()
                    if f"beside={tag}" in words[4:] and words[1] == runtime:
                        counts[words[0]] += 1
                    if tag == second and words[:2] == ["mac", runtime] and f"beside={first}" in words[4:]:
                        problems.append(f"{name}: {tag} left the older Mac row in place: {raw}")
            by_phone = ", ".join(f"{p} {phones.get(p, {}).get('lines', 0)}" for p in android_phones)
            print(f"{runtime} {tag}: " + ", ".join(f"{p} {counts[p]}" for p in (*PLATFORMS, "ios")) +
                  f" (Android phones: {by_phone})", flush=True)
            for platform in PLATFORMS:
                if (runtime, platform) in weekly and not counts[platform]:
                    problems.append(f"{runtime} {tag}: no lines queued for {platform}: {stats.get(platform)}")
            changed = [name for name in files if before[name] != after[name]]
            for name, found in list_errors(root, changed).items():
                for key, errors in found.items():
                    problems.extend(errors[len(baseline[name].get(key, ())):])
            before = after
    return problems


def check_mac_executorch_threads(root):
    root.mkdir()
    matrix = "mac.cells"
    schedule = root / SCHEDULE
    schedule.parent.mkdir(parents=True)
    write_json(schedule, {"cells": matrix, "devices": {"mac": {"platform": "mac"}}, "anchors": "anchors.cells"})
    stem = "Qwen3-toy-ET1.5.1-xnnpack-dyn8-emb8-ctx2048"
    row = (f"mac executorch own-export/{stem} short-chat backend=xnnpack local=1 "
           f"file={stem}.pte recipe=et1.5.1-xnnpack-dyn8-emb8 threads=8")
    (root / matrix).write_text(row + "\n")
    registry = root / trigger.MAC_PINS
    registry.parent.mkdir(exist_ok=True, parents=True)
    write_json(registry, {"executorch": {"v9.0.0": {"mac_llama_main_sha256": digest("new")}}})
    write_json(root / "environment.lock.json", {"arms": {"executorch": {
        "mac": {"binaries": {"llama_main": {"sha256": digest("old")}}}}}})
    trigger.queue_twins(root, "executorch", "v9.0.0", "v1.5.1", "2000-01-01", root / "logs", lengths={})
    found = [line for line in (root / matrix).read_text().splitlines() if not line.startswith("#")]
    assert found == [row, row + " beside=v9.0.0"], found


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="queued-releases-") as folder:
        root = Path(folder)
        check_mac_executorch_threads(root / "mac-threads")
        with patch.object(validate_cells, "BESIDE_PINS_PATH", root / trigger.MAC_PINS), patch.dict(
                "os.environ", {"BENCH_RELEASES_INDEX": str(root / INDEX)}):
            errors = check(root)
    if errors:
        raise SystemExit("\n".join(errors))

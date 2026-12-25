#!/usr/bin/env python3
"""The llama.cpp releases this repository has checked: releases/index.json, "upstream" (the newest one's build tag, as
version_trigger.py --upstream reads it) and "upstream_releases" (what was checked of each).

  ./bench release-watch --json FILE
  python3 scripts/upstream_index.py add --from FILE [--index INDEX] [--out INDEX]    # the build that FILE names
  python3 scripts/upstream_index.py check [--index INDEX] [--before OLD]             # the form; nothing but additions

add downloads the release's own archive for each platform (scripts/release_watch.py LLAMA_ARCHIVES), takes its SHA-256 here
and compares size and sum with what GitHub states. Each archive then says what was checked: "hash", or "ran" with the devices
and the day of the first run on each. "ran" is read from the records in results/summary/device-runs.csv and from nothing
else: a record counts when its engine version is the build, which the Android and Windows runners write only after the
engine files on the device had the SHA-256 the registry has for that build (android/engine-pins.json,
windows/engine-pins.json), and when those registered files are the ones of this archive. The Mac's records name the framework
its program was built with, another archive, so they say nothing about the one listed here.

An entry is made once and kept word for word; a later add only turns "hash" into "ran" or adds a device. The file is written
whole or not at all. Exit codes: 10 something was added, 0 nothing to add (check: all well), 1 check found something, 2
nothing was written, the last line says why.
"""
import argparse
import copy
import csv
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tarfile
import tempfile
from http.client import HTTPException
from urllib.request import urlopen

sys.dont_write_bytecode = True

from release_manifest import SHA256, read_json, require, utc_date, write_json
from release_watch import LLAMA, LLAMA_ARCHIVES, LLAMA_SNAPDRAGON

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = "llama.cpp"
NEWEST, RELEASES = "upstream", "upstream_releases"      # their keys in the index
DOWNLOAD = f"https://github.com/{LLAMA}/releases/download"
GPU_ANDROID = "android-arm64-snapdragon"                # in "archives" when the build has one (LLAMA_SNAPDRAGON)
BUILD, RELEASE = re.compile(r"b[1-9][0-9]*"), re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
ERRORS = (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, EOFError, tarfile.TarError)


def archive_files(path):
    """{file name: SHA-256} of a .tar.gz, its folder left out."""
    with tarfile.open(path, "r:gz") as tar:
        return {os.path.basename(m.name): hashlib.sha256(tar.extractfile(m).read()).hexdigest() for m in tar if m.isfile()}


def label_of(root, build, platform, archive, path):
    """The engine version the runner of PLATFORM writes for this very archive (at PATH), by its registry; None when it has none."""
    if platform in ("android-arm64", GPU_ANDROID):
        label = label_guess(build, platform)
        entry = read_json(root / "android/engine-pins.json").get(RUNTIME, {}).get(label) or {}
        files = {"llama-bench": entry.get("llama_bench_sha256"), "llama-cli": entry.get("llama_cli_sha256"), **(entry.get("so_files") or {})}
        have = archive_files(path) if entry.get("so_files") else {}
        return label if have and all(have.get(name) == sum_ for name, sum_ in files.items()) else None
    if platform == "windows-x64":
        entries = read_json(root / "windows/engine-pins.json").get(RUNTIME, {})
        return next((label for label, entry in entries.items() if entry.get("sha256") == archive["sha256"]), None)
    return None


def ran(root, row):
    """The name that the registry has for the files a run ran, None where nobody knows. The stamp is that name, but for a phone's row beside
    the pinned one: it is stamped with its release alone, whichever of llama.cpp's two Android files it ran (validate_cells.stamped_release),
    and its record has the name of the file."""
    if row["platform"] != "android" or "__beside" not in os.path.basename(row.get("source") or ""):
        return row["engine_version"]
    try:
        return read_json(root / row["source"])["conditions"]["engineBuild"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def runs(root, platform, label):
    """{device: the day of its first run} of the records of LABEL's build on PLATFORM."""
    names = {d.get("identifier"): d.get("display") for d in read_json(root / "ops/dashboard-v1/schedule.json")["devices"].values()}
    days = {}
    with open(root / "results/summary/device-runs.csv", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            if (row["platform"] == platform.partition("-")[0] and row["runtime"].removesuffix("-gpu").removesuffix("-npu") == RUNTIME
                    and row["engine_version"] == row["engine_stamped"] and row["decode_tps"] and not row["text_check"].startswith("FAIL")
                    and row["engine_version"] in (label, label.removesuffix("-snapdragon")) and ran(root, row) == label):
                device, day = names.get(row["device"]) or row["device"], row["timestamp"][:10]
                days[device] = min(day, days.get(device, day))
    return days


def label_guess(build, platform):
    """The engine version the records of this build would have, before its archive is read (label_of decides)."""
    return {"android-arm64": build, GPU_ANDROID: f"{build}-snapdragon", "windows-x64": f"{build}-win-cpu-x64"}.get(platform)


def download(url, archive, path):
    """ARCHIVE from URL into PATH, by the size and SHA-256 GitHub states for it."""
    left, digest = archive["bytes"], hashlib.sha256()
    with urlopen(url, timeout=60) as response, path.open("xb") as stream:
        while chunk := response.read(1 << 20):
            left -= len(chunk)
            require(left >= 0, f"{archive['name']}: longer than the {archive['bytes']} bytes GitHub states")
            digest.update(chunk)
            stream.write(chunk)
    require(left == 0, f"{archive['name']}: the download ended {left} bytes early")
    require(digest.hexdigest() == archive["sha256"], f"{archive['name']}: its SHA-256 is {digest.hexdigest()}, GitHub states {archive['sha256']}")


def entry_of(found, build, day):
    """The new entry for BUILD from the finder's file, its archives not looked at yet."""
    release = (found.get("releases") or {}).get(RUNTIME)
    require(release, "the file does not say more of the release than its version: ./bench release-watch --json writes one that does")
    archives = []
    for platform, name in {**LLAMA_ARCHIVES, GPU_ANDROID: LLAMA_SNAPDRAGON}.items():
        name = name.format(tag=build)
        said = release["archives"].get(name)
        if platform == GPU_ANDROID and not said:
            continue
        require(said and isinstance(said["bytes"], int), f"{build}: its release page has no {name} with a size and a SHA-256 yet")
        archives.append({"platform": platform, "name": name, "bytes": said["bytes"], "sha256": said["sha256"], "checked": "hash"})
    return {"release": release["release"], "published": utc_date(release["published_at"]), "checked": day, "archives": archives}


def added(index, found, root, day):
    """INDEX with the build that FOUND names checked and entered -> (the new index, what was added in words, "" for nothing)."""
    require(found.get(RUNTIME), f"{RUNTIME} was not read: {(found.get('not_read') or {}).get(RUNTIME)}")
    build = found[RUNTIME]
    after = copy.deepcopy(index)
    table = after.setdefault(RELEASES, {}).setdefault(RUNTIME, {})
    new = build not in table
    entry = table.setdefault(build, entry_of(found, build, day) if new else None)
    words = [f"{RUNTIME} {build} ({entry['release'] or 'no named release'}), {len(entry['archives'])} archives checked"] if new else []
    for archive in entry["archives"]:
        platform = archive["platform"]
        listed = {run["device"] for run in archive.get("ran_on", ())}
        if not new and not runs(root, platform, label_guess(build, platform)).keys() - listed:
            continue
        with tempfile.TemporaryDirectory(prefix="upstream-index-") as folder:
            path = Path(folder) / archive["name"]
            download(f"{DOWNLOAD}/{build}/{archive['name']}", archive, path)
            label = label_of(root, build, platform, archive, path)
        days = {device: day_ for device, day_ in (runs(root, platform, label) if label else {}).items() if device not in listed}
        if days:
            archive["checked"] = "ran"
            archive["ran_on"] = archive.get("ran_on", []) + [{"device": d, "date": days[d]} for d in sorted(days)]
            words.append(f"{archive['name']} ran on {', '.join(sorted(days))}")
    after.setdefault(NEWEST, {})[RUNTIME] = newest(table)
    return after, "; ".join(words)


def newest(table):
    return max(table, key=lambda build: int(build[1:]), default=None)


def problems(index):
    """What is wrong with the form of the two keys, in words."""
    out = []

    def ask(ok, words):
        if not ok:
            out.append(words)
    table = index.get(RELEASES, {}).get(RUNTIME, {})
    strange = [build for build in table if not BUILD.fullmatch(build)]
    if strange:
        return [f"{build}: not a build tag" for build in strange]
    for key in (NEWEST, RELEASES):
        ask(set(index.get(key, {})) == ({RUNTIME} if table else set()), f"{key}: it is for {RUNTIME} and names a checked release")
    ask(index.get(NEWEST, {}).get(RUNTIME) == newest(table), f"{NEWEST}: it names {index.get(NEWEST, {}).get(RUNTIME)}, the "
        f"newest checked release is {newest(table)}")
    for build, entry in table.items():
        ask(set(entry) == {"release", "published", "checked", "archives"}, f"{build}: its fields are {sorted(entry)}")
        # null: a build of a day, which no named release belongs to
        ask("release" in entry and (entry["release"] is None or RELEASE.fullmatch(str(entry["release"]))), f"{build}: release {entry.get('release')!r}")
        days = [str(entry.get(key)) for key in ("published", "checked")]
        ask(all(map(DAY.fullmatch, days)) and days[0] <= days[1], f"{build}: published {days[0]}, checked {days[1]}")
        archives = entry.get("archives") or []
        want = {**LLAMA_ARCHIVES, **({GPU_ANDROID: LLAMA_SNAPDRAGON} if len(archives) > len(LLAMA_ARCHIVES) else {})}
        ask({a.get("platform"): a.get("name") for a in archives} == {p: n.format(tag=build) for p, n in want.items()}
            and len(archives) == len(want), f"{build}: not one archive for each of {', '.join(LLAMA_ARCHIVES)}")
        for a in archives:
            ask(isinstance(a.get("bytes"), int) and a["bytes"] > 0 and SHA256.fullmatch(str(a.get("sha256"))),
                f"{build}: {a.get('name')}: size or SHA-256")
            ran = a.get("ran_on", [])
            ask((a.get("checked"), bool(ran)) in (("hash", False), ("ran", True)), f"{build}: {a.get('name')}: checked "
                f"{a.get('checked')!r} with {len(ran)} runs")
            ask(all(set(r) == {"device", "date"} and r["device"] and DAY.fullmatch(str(r["date"])) for r in ran)
                and len({r.get("device") for r in ran}) == len(ran), f"{build}: {a.get('name')}: ran_on")
    return out


def more_than_added(before, after):
    """Why AFTER is more than BEFORE with checked releases or runs added; None when it is nothing else."""
    rest = [{key: value for key, value in index.items() if key not in (NEWEST, RELEASES)} for index in (before, after)]
    if json.dumps(rest[0]) != json.dumps(rest[1]):
        return f"it changes more of the index than {NEWEST} and {RELEASES}"
    old, new = (index.get(RELEASES, {}).get(RUNTIME, {}) for index in (before, after))
    for build, entry in old.items():
        now = copy.deepcopy(new.get(build))
        if now is None:
            return f"{build} is gone"
        for was, archive in zip(entry["archives"], now["archives"]):
            ran = was.get("ran_on", [])
            if archive.get("ran_on", [])[:len(ran)] == ran:     # runs added at the end: take them out again
                archive.pop("ran_on", None)
                archive.update({key: was[key] for key in ("checked", "ran_on") if key in was})
        if now != entry:
            return f"{build} changed"
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    adder, checker = commands.add_parser("add"), commands.add_parser("check")
    for command in (adder, checker):
        command.add_argument("--index", type=Path, default=ROOT / "releases/index.json")
    adder.add_argument("--from", dest="found", type=Path, required=True, help="the file ./bench release-watch --json wrote")
    adder.add_argument("--out", type=Path, help="where the new index goes (default: --index)")
    adder.add_argument("--root", type=Path, default=ROOT, help="the checkout whose records and registries are read")
    adder.add_argument("--date", default=datetime.datetime.now(datetime.timezone.utc).date().isoformat())
    checker.add_argument("--before", type=Path, help="an older index: this one may only add to it")
    args = parser.parse_args(argv)
    try:
        index = read_json(args.index)
        if args.command == "check":
            wrong = problems(index)
            more = more_than_added(read_json(args.before), index) if args.before else None
            for line in wrong + ([more] if more else []):
                print(line)
            return int(bool(wrong or more))
        after, words = added(index, read_json(args.found), args.root.resolve(), args.date)
        if not words:
            print("nothing to add")
            return 0
        wrong = problems(after) or [more_than_added(index, after)]
        require(wrong == [None], "; ".join(map(str, wrong)))
        write_json((args.out or args.index).resolve(), after)
        print(f"added: {words}")
        return 10
    except ERRORS as error:
        print(f"{parser.prog}: nothing written: {type(error).__name__ if isinstance(error, KeyError) else ''}{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

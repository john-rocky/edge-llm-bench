#!/usr/bin/env python3
"""release_programs — a release's program for the two machines whose lists can name a release only when its program is on record: the
Windows PC (windows/engine-pins.json) and the Linux machine (ops/linux-engines.json).

  programs(top, runtime, version)  ->  {"windows": {label: entry}, "linux": {label: entry}}

An entry is what goes under [runtime][label] of that machine's registry. The answer comes from records on this host, one file for each
machine and release, <machine>-<runtime>-<version>.json in the folder that ops/local-paths.json names under release_programs:

  {"runtime": "litert-lm", "tag": "v9.1.0",
   "entries": {"v9.1.0": {...}},
   "files": {"v9.1.0": {"<file>": {"sha256": "...", "bytes": 123}}}}

"files" is what was read from the files themselves on the Windows PC, where the program was built or unpacked and answered: every SHA-256
and size of an entry has to be that of the file that was read. The Linux file is the publisher's, its SHA-256 is in the publisher's
listing, and the machine checks it at the download; its record has no "files" and is made by

  python3 scripts/release_programs.py linux litert-lm v9.1.0

A machine without a record is not in the answer, nor is one whose registry has the release. A record that cannot be used gives one
sentence why in place of the entries: that machine waits, the others do not. programs() asks no network and changes nothing.
"""
import argparse
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = {"windows": "windows/engine-pins.json", "linux": "ops/linux-engines.json"}
LITERT, LLAMA = "litert-lm", "llama.cpp"
LITERT_PROGRAM = "litert_lm_advanced_main_windows.exe"
FLAVORS = {"cpu", "vulkan", "cuda"}
HEX = re.compile(r"[0-9a-f]{64}")
# {file: SHA-256} groups that an entry must have. A llama.cpp entry without its server's files has no short chats, and an entry on record
# never changes: such a record waits.
GROUPS = {LITERT: ("dll_files",), LLAMA: ("llama_bench_files", "llama_server_files", "dll_files")}


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def number(tag):
    """b13368 -> (13368,), v0.21.0 -> (0, 21, 0), None for anything else."""
    return tuple(map(int, re.findall(r"\d+", tag))) if re.fullmatch(r"b\d+|v\d+\.\d+\.\d+", str(tag)) else None


def record_path(top, platform, runtime, version):
    """Where a release's record lies on this host, None when ops/local-paths.json names no folder."""
    try:
        folder = read(Path(top) / "ops/local-paths.json").get("release_programs")
    except (OSError, ValueError, AttributeError):
        return None
    return Path(folder).expanduser() / f"{platform}-{runtime}-{version}.json" if folder else None


def published(entry, digest, version=None):
    """An entry's file, its SHA-256 and its address belong together."""
    name, url = str(entry.get("artifact")), str(entry.get("url"))
    if not (url.startswith("https://") and url.endswith(f"/{version}/{name}" if version else f"/{name}")):
        raise ValueError(f"{name} has the address {url}")
    if not HEX.fullmatch(str(digest)):
        raise ValueError(f"{name} has no SHA-256")


def windows_entry(runtime, version, label, entry, read_there):
    """ValueError unless every file the entry names was read on the PC with the same SHA-256 and size."""
    named = [(LITERT_PROGRAM, entry.get("litert_lm_advanced_main_windows_sha256"), None)]
    if runtime == LLAMA:
        zips = [entry] + ([entry["cudart"]] if entry.get("cudart") else [])
        for z in zips:
            published(z, z.get("sha256"), version)
        named = [("llama-cli.exe", entry.get("llama_cli_sha256"), None)] + [(z["artifact"], z["sha256"], z.get("size", "none")) for z in zips]
    for group in GROUPS[runtime]:
        if not entry.get(group):
            raise ValueError(f"{label} names no {group}")
        named += [(name, digest, None) for name, digest in entry[group].items()]
    for name, digest, size in named:
        if not HEX.fullmatch(str(digest)):
            raise ValueError(f"{label} has no SHA-256 for {name}")
        if name not in read_there:
            raise ValueError(f"{name} of {label} was not read")
        if read_there[name].get("sha256") != digest:
            raise ValueError(f"{name} of {label} has another SHA-256 than its entry")
        if size is not None and read_there[name].get("bytes") != size:
            raise ValueError(f"{name} of {label} has another size than its entry")


def entries_of(platform, runtime, version, record):
    """{label: entry} of a record. ValueError says what does not fit."""
    entries = record["entries"]
    if (record["runtime"], record["tag"]) != (runtime, version):
        raise ValueError(f"the record is of {record['runtime']} {record['tag']}")
    if not entries:
        raise ValueError("the record has no entry")
    if (platform, runtime) != ("windows", LLAMA) and list(entries) != [version]:
        raise ValueError(f"the record has the entries {', '.join(entries)}")
    if platform == "linux":
        published(entries[version], entries[version].get("artifact_sha256"))
        return entries
    if runtime == LLAMA:
        flavors = [e.get("flavor") for e in entries.values()]
        if len(set(flavors)) != len(flavors) or not set(flavors) <= FLAVORS:
            raise ValueError(f"the record has entries for {', '.join(map(str, flavors))}")
    for label, entry in entries.items():
        if entry.get("tag") != version:
            raise ValueError(f"{label} is of {entry.get('tag')}")
        windows_entry(runtime, version, label, entry, record["files"].get(label) or {})
    return entries


def programs(top, runtime, version):
    """{platform: {label: entry}, or why its record cannot be used}. Of a release that is not newer than the pinned one: {}."""
    top, out = Path(top), {}
    try:
        pin = number(read(top / "android/engine-pins.json")["android_pins"][runtime])
    except (OSError, ValueError, KeyError):
        pin = None
    if runtime not in GROUPS or pin is None or number(version) is None or number(version) <= pin:
        return out
    for platform, registry in REGISTRY.items():
        path = record_path(top, platform, runtime, version)
        if path is None or not path.is_file():
            continue
        words = f"no {platform} program of {runtime} {version}: "
        try:
            known = read(top / registry)[runtime]
            if any(label == version or entry.get("tag") == version for label, entry in known.items()):
                continue
            out[platform] = entries_of(platform, runtime, version, read(path))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            out[platform] = words + "its record or the registry cannot be read"      # no path of this host in these words
        except ValueError as exc:
            out[platform] = words + " ".join(str(exc).split())[:300]
        except (KeyError, TypeError, AttributeError):
            out[platform] = words + "its record has not the form that scripts/release_programs.py names"
    return out


def look_up_linux(top, runtime, version):
    """Write the Linux record of a release from its publisher's listing (network). The record's path."""
    import linux_engines
    path = record_path(top, "linux", runtime, version)
    if path is None:
        raise ValueError("ops/local-paths.json names no folder release_programs")
    record = {"runtime": runtime, "tag": version, "entries": {version: linux_engines.published(runtime, version)}}
    entries_of("linux", runtime, version, record)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    os.replace(part, path)
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Keep the record of a release's Linux file, from its publisher's listing.")
    ap.add_argument("platform", choices=("linux",))
    ap.add_argument("runtime", choices=(LITERT, LLAMA))
    ap.add_argument("version")
    args = ap.parse_args(argv)
    try:
        look_up_linux(ROOT, args.runtime, args.version)
    except (OSError, ValueError, KeyError) as exc:
        print(f"no linux program of {args.runtime} {args.version}: {type(exc).__name__}: {' '.join(str(exc).split())[:200]}")
        return 1
    print(f"{args.runtime} {args.version}: the record of its Linux file is written")
    return 0


if __name__ == "__main__":
    sys.exit(main())

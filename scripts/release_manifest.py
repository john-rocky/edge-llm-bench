#!/usr/bin/env python3
"""Build release manifests and index a local GitHub release snapshot."""

import argparse
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
import tarfile
from tempfile import NamedTemporaryFile

PLATFORMS = {name: f"{name}-arm64" for name in ("android", "macos", "ios")}
COMMIT = re.compile(r"[0-9a-f]{40}", re.IGNORECASE)
SHA256 = re.compile(r"[0-9a-f]{64}", re.IGNORECASE)
VERSION = r"v[0-9]+\.[0-9]+\.[0-9]+"
EXECUTORCH_TAG = re.compile(rf"(android|macos|linux)-executorch-({VERSION})(-mlx)?")
LICENCE_FILES = ("NOTICE.txt", "THIRD_PARTY_LICENSES.txt")
ARCHIVE_SUFFIXES = (".tar.gz", ".tar.xz", ".tar.zst", ".tar.bz2", ".tar", ".tgz", ".zip", ".7z", ".apk", ".ipa")
EARLIEST = datetime.min.replace(tzinfo=timezone.utc)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def android_litert_release(index, tag):
    """Look up the standard or GPU build of an Android LiteRT-LM release."""
    published = index["latest"].get(PLATFORMS["android"], {})
    return published.get(tag.removesuffix("-pregpu"), {}).get("pregpu" if tag.endswith("-pregpu") else "standard")


def write_json(path, data):
    payload = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(payload.encode("utf-8"))
            stream.close()
            temporary.replace(path)
        finally:
            if temporary.exists():
                temporary.unlink()


def build_time(value):
    if value is None:
        return EARLIEST
    if re.fullmatch(r"[0-9]{8}", value):
        return datetime.strptime(value, "%Y%m%d").replace(tzinfo=timezone.utc)
    if "T" in value:
        value = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", value)
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        require(stamp.tzinfo is not None, "build timestamp must include a UTC offset")
        return stamp.astimezone(timezone.utc)
    return datetime.combine(date.fromisoformat(value), datetime.min.time(), tzinfo=timezone.utc)


def utc_date(value):
    return build_time(value).date().isoformat() if value is not None else None


def merge(target, incoming):
    for key, value in incoming.items():
        if key not in target or target[key] is None:
            target[key] = value
        elif value is not None:
            require(target[key] == value, f"records disagree on {key}")


def core_ai_commit(pins, path):
    if "core-ai" not in pins:
        return None
    commit = pins["core-ai"].get("version")
    require(COMMIT.fullmatch(commit or ""), f"{path}: expected the coreai-models commit")
    return commit


def shared_core_ai_pin(archives):
    commits = {row.get("coreai_models_commit") for row in archives}
    for commit in commits - {None}:
        require(COMMIT.fullmatch(commit), "expected the archive's coreai-models commit")
    if len(commits) == 1 and None not in commits:
        return {"commit": commits.pop()}
    return None


def set_release_core_ai_pin(engines, archives):
    pin = shared_core_ai_pin(archives)
    if pin is None:
        engines.pop("coreai-models", None)
    else:
        engines["coreai-models"] = pin


def read_build_record(path, platform):
    text = path.read_text(encoding="utf-8")
    if platform == "android":
        record = {}
        for line in text.splitlines():
            key, sep, value = line.partition("=")
            require(sep and key and key not in record, f"{path}: invalid BUILD_INFO line")
            record[key] = value
        require("requested" in record, f"{path}: expected Android BUILD_INFO")
        commit = record.get("commit")
        return record.get("remote"), commit, record.get("built"), {
            "litert-lm": {"version": record["requested"], "commit": commit},
        }
    if platform == "macos" and not text.lstrip().startswith("{"):
        dates = re.findall(r"^Build date: (\S+)$", text, re.MULTILINE)
        require(len(dates) == 1, f"{path}: expected one Build date")
        return None, None, dates[0], {}
    record = json.loads(text)
    if platform == "macos":
        if "pins" in record:  # Packaged SwiftPM Package.resolved.
            pins = {pin["identity"]: pin["state"] for pin in record["pins"]}
            return None, None, None, mlx_engines(pins.get("mlx-swift", {}),
                                                 pins.get("mlx-swift-lm", {}).get("revision"))
        pins = record["engine_pins"]
        lite, mlx = pins.get("litert-lm", {}), pins.get("mlx-swift", {})
        version = lite.get("version") or record.get("litertlm")
        # The legacy Mac record names the LiteRT-LM source commit in artifact_mac.
        match = re.search(rf"\bLiteRT-LM tag {re.escape(version or '')} \(([0-9a-f]{{40}})\)",
                          lite.get("artifact_mac", ""))
        lm_commit = mlx.get("version")
        require(lm_commit is None or COMMIT.fullmatch(lm_commit), f"{path}: expected the MLX LM revision")
        engines = {
            "litert-lm": {"version": version, "commit": lite.get("commit") or (match[1] if match else None)},
            "llama.cpp": {"version": pins.get("llama.cpp", {}).get("version") or record.get("llama_tag")},
        }
        if "mlx-swift" in pins:
            engines.update(mlx_engines({}, lm_commit))
        commit = core_ai_commit(pins, path)
        if commit:
            engines["coreai-models"] = {"commit": commit}
        return record.get("bench_repo"), record.get("bench_commit"), record.get("date"), engines
    context = record.get("context", {})
    pairs = record.get("engines")
    if pairs is None:
        pairs = {record["engine"]: record["pins"]}
    engines = {}
    if "litert" in pairs:
        lite = pairs["litert"]
        engines["litert-lm"] = {"version": lite.get("tag"), "commit": lite.get("commit")}
    if "llamacpp" in pairs:
        engines["llama.cpp"] = {"version": pairs["llamacpp"].get("tag")}
    if "mlx" in pairs:
        mlx = pairs["mlx"]
        engines.update(mlx_engines(mlx, mlx.get("mlx-swift-lm_revision")))
    require(engines, f"{path}: expected iOS engine build information")
    return (record.get("bench_repo") or context.get("bench_repo"),
            context.get("bench_commit") or record.get("bench_commit"),
            context.get("date") or record.get("date"), engines)


def mlx_engines(core, lm_commit):
    return {"mlx-swift": {"version": core.get("version"), "commit": core.get("revision")},
            "mlx-swift-lm": {"commit": lm_commit}}


def archive_row(spec, default):
    fields = spec.split(":")
    require(len(fields) <= 3 and fields[0], f"invalid archive specification {spec!r}")
    file, variant, gpu = (fields + [None] * 3)[:3]
    variant = variant or "default"
    path = Path(file)
    digest, size = hashlib.sha256(), 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return dict(name=path.name, sha256=digest.hexdigest(), bytes=size,
                variant=variant, gpu=gpu or None, default=variant == default)


def add_macos_archive_record(row, path):
    """Use this archive's own BUNDLE.json for archive-specific metadata."""
    with tarfile.open(path) as archive:
        names = [name for name in archive.getnames() if name.rsplit("/", 1)[-1] == "BUNDLE.json"]
        require(len(names) == 1, f"{path}: expected one BUNDLE.json in the archive")
        record = json.loads(archive.extractfile(names[0]).read())
    version = record["engine_pins"]["litert-lm"]["version"]
    require(version, f"{path}: BUNDLE.json names no LiteRT-LM library version")
    row["litert_lm_library_version"] = version
    commit = core_ai_commit(record["engine_pins"], path)
    if commit:
        row["coreai_models_commit"] = commit
    if record.get("date") is not None:
        row["built"] = build_time(record["date"]).isoformat()


def checked_on(spec):
    fields = spec.split("|")
    require(len(fields) == 3 and all(fields), "expected --checked-on DEVICE|OS|DATE")
    device, os, day = fields
    return dict(device=device, os=os, date=utc_date(day))


def by_key(rows, key):
    result = {}
    for row in rows:
        name = row[key]
        require(isinstance(name, str) and name not in result, f"invalid or duplicate {key} {name!r}")
        result[name] = row
    return result


def make(args):
    source, build, engines = {}, {}, {}
    for path in args.record:
        repo, commit, built, pins = read_build_record(path, args.platform)
        merge(source, dict(repo=repo, commit=commit))
        merge(build, {"built": utc_date(built)})
        pins.pop("coreai-models", None)  # Only the packaged record can pin an archive.
        for engine, fields in pins.items():
            merge(engines.setdefault(engine, {}), fields)
    require(engines, "expected at least one engine build record")
    archives = [archive_row(spec, args.default) for spec in args.archive]
    for spec, row in zip(args.archive, archives):
        if args.platform == "macos":
            add_macos_archive_record(row, Path(spec.split(":", 1)[0]))
        else:
            row["litert_lm_library_version"] = engines.get("litert-lm", {}).get("version")
    set_release_core_ai_pin(engines, archives)
    by_key(archives, "name")
    require(sum(row["default"] for row in archives) == 1, "exactly one archive must be the default")
    write_json(args.out, dict(schema=1, tag=args.tag, platform=PLATFORMS[args.platform], source=source,
                              **build, engines=engines, archives=archives,
                              checked_on=[checked_on(spec) for spec in args.checked_on]))


def github_assets(release):
    rows = []
    for asset in release["assets"]:
        digest = asset.get("digest")
        if digest is not None:
            algorithm, _, digest = digest.partition(":")
            require(algorithm == "sha256" and SHA256.fullmatch(digest),
                    f"{release['tag_name']}: invalid digest for {asset['name']}")
        rows.append(dict(name=asset["name"], sha256=digest.lower() if digest else None,
                         bytes=asset.get("size")))
    return sorted(by_key(rows, "name").values(), key=lambda row: row["name"])


def archive_assets(assets):
    archives = []
    for row in assets:
        name = row["name"]
        if re.fullmatch(rf"executorch-{VERSION}-android-arm64-xnnpack-symbols\.tar\.gz", name):
            runner = name.removesuffix("-symbols.tar.gz") + ".tar.gz"
            require(any(a["name"] == runner for a in assets), f"{name}: missing runner archive {runner}")
        elif name.lower().endswith(ARCHIVE_SUFFIXES):
            archives.append(row)
    return archives


def explicit_version(pattern, names):
    versions = {match[1] for name in names for match in re.finditer(pattern, name)}
    return next(iter(versions)) if len(versions) == 1 else None


def legacy_litert_version(tag, archives, platform):
    names = [tag]
    for row in archives:
        name = row["name"]
        suffix = next(suffix for suffix in ARCHIVE_SUFFIXES if name.lower().endswith(suffix))
        names.append(name[:-len(suffix)])
    if platform == PLATFORMS["android"]:
        labels = [name.removesuffix("-android-arm64").removesuffix("-pregpu") for name in names]
        prerelease = r"(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?"
        return explicit_version(rf"^(?:android-)?litert-lm-({VERSION}{prerelease})$", labels)
    labels = [re.sub(r"(?:-metal|-webgpu)?-[0-9a-f]{7,40}$", "", name) for name in names]
    engine = r"(?:^|[-_])(?:litert-lm-|yardstick-[0-9a-f]+-llama_b\d+-)"
    return explicit_version(rf"{engine}({VERSION}(?:-(?:alpha|beta|rc)[.-]?\d+)?)$", labels)


def release_platform(tag):
    if tag.startswith("linux-executorch-") and EXECUTORCH_TAG.fullmatch(tag):
        return "linux-x64"
    return PLATFORMS.get(tag.partition("-")[0])


def derive(release, assets):
    tag = release["tag_name"]
    archives = archive_assets(assets)
    names = [tag, *(row["name"] for row in archives)]
    platform = release_platform(tag)
    executorch = EXECUTORCH_TAG.fullmatch(tag)
    if executorch:
        host, version, mlx = executorch.groups()
        require(not mlx or host == "macos", f"{tag}: MLX needs macOS")
        name = f"executorch-{version}-{platform}-{'mlx' if mlx else 'xnnpack'}.tar.gz"
        require(all(row["name"] == name for row in archives), f"{tag}: expected {name}")
        engines = {"executorch": {"version": version, "commit": None}}
    else:
        engines = {"litert-lm": {"version": legacy_litert_version(tag, archives, platform), "commit": None}}
    if platform != PLATFORMS["android"] and not executorch:
        engines["llama.cpp"] = {"version": explicit_version(r"(?:^|[-_])llama(?:\.cpp)?[-_](b\d+)(?=$|[-_.])", names)}
        engines["mlx-swift"] = {"version": explicit_version(r"(?:^|[-_])mlx-swift[-_]v?(\d+\.\d+\.\d+)(?=$|[-_.])", names),
                                "commit": None}
        engines["mlx-swift-lm"] = {"commit": None}
    target = release.get("target_commitish")
    if executorch:      # the tag can stand at a later commit of main: the text names the one that was built
        target = next(iter(re.findall(r"Source at https://github\.com/[^/\s]+/[^/\s]+/tree/([0-9a-f]{40})/", release.get("body") or "")), target)
    return dict(platform=platform, built=None, engines=engines, checked_on=None,
                build_source=dict(repo=None, commit=target if COMMIT.fullmatch(target or "") else None),
                archives=[dict(row, variant=None, gpu=None, default=None, litert_lm_library_version=None) for row in archives])


def add_bundle_records(entry, directory, platform):
    """Fill an older entry from DIRECTORY/ARCHIVE_STEM/, the build records inside each archive.

    An archive can hold a LiteRT-LM library of another version than its name says.
    The record decides litert_lm_library_version. The release's own version stays
    the one in its names, and its commit is set only when every library agrees.
    """
    named = entry["engines"]["litert-lm"]["version"]
    libraries = []
    build_dates = set()
    for row in entry["archives"]:
        folder = directory / row["name"].removesuffix(".tar.gz")
        require(folder.is_dir(), f"{folder}: no build records for this archive")
        engines = {}
        timestamps = []
        for path in sorted(folder.iterdir()):
            _, commit, built, pins = read_build_record(path, platform)
            merge(entry["build_source"], dict(commit=commit))
            if built is not None:
                timestamps.append(build_time(built))
            for engine, fields in pins.items():
                merge(engines.setdefault(engine, {}), fields)
        library = engines.pop("litert-lm")
        row["litert_lm_library_version"] = library["version"]
        libraries.append((library["version"], library["commit"]))
        core_ai = engines.pop("coreai-models", None)
        if core_ai:
            row["coreai_models_commit"] = core_ai["commit"]
        if timestamps:
            days = {stamp.date().isoformat() for stamp in timestamps}
            require(len(days) == 1, f"{folder}: records disagree on built")
            build_dates.update(days)
            stamp = max(timestamps)
            if len(entry["archives"]) > 1 or stamp.time() != datetime.min.time():
                row["built"] = stamp.isoformat()
        for engine, fields in engines.items():
            merge(entry["engines"].setdefault(engine, {}), fields)
    entry["built"] = build_dates.pop() if len(build_dates) == 1 else None
    if len(set(libraries)) == 1 and named in (None, libraries[0][0]):
        entry["engines"]["litert-lm"] = dict(zip(("version", "commit"), libraries[0]))


def add_executorch_records(entry, directory):
    """What an ExecuTorch archive holds, from the copies of its BUILD_INFO.json and SHA256SUMS in DIRECTORY/ARCHIVE_STEM/:
    the engine's commit, the delegate, and the sha256 of each program and licence text."""
    engine, built = entry["engines"]["executorch"], set()
    for row in entry["archives"]:
        folder = directory / row["name"].removesuffix(".tar.gz")
        require(folder.is_dir(), f"{folder}: no build records for this archive")
        info = read_json(folder / "BUILD_INFO.json")
        files = {}
        for line in (folder / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
            digest, _, name = line.partition("  ")
            require(SHA256.fullmatch(digest) and name and name not in files, f"{folder}/SHA256SUMS: invalid line {line!r}")
            files[name] = digest.lower()
        info_sha256 = hashlib.sha256((folder / "BUILD_INFO.json").read_bytes()).hexdigest()
        require(files.pop("BUILD_INFO.json", None) == info_sha256, f"{folder}: BUILD_INFO.json is not the archive's own")
        expected = {*info["runners"], *LICENCE_FILES}
        if entry["platform"] == "linux-x64":
            require(info["engine"] == "executorch" and info["tag"] == engine["version"]
                    and info["backend"] == "xnnpack" and COMMIT.fullmatch(info["commit"])
                    and set(info["runners"]) == {"llama_main", "et_llama_passes"}, f"{folder}: wrong Linux build")
        elif directory.name.endswith("-mlx"):
            require(info["engine"] == "executorch" and info["backend"] == "mlx" and info["tag"] == engine["version"]
                    and COMMIT.fullmatch(info["commit"]) and COMMIT.fullmatch(info["mlx_commit"])
                    and set(info["runners"]) == {"llama_main", "et_llama_passes"}, f"{folder}: wrong MLX build")
            require(files.get("mlx.metallib") == info["metallib"]["sha256"] and info["metallib"]["size_bytes"] > 0,
                    f"{folder}: records disagree on mlx.metallib")
            expected.add("mlx.metallib")
        else:
            require(info["backend"] == "xnnpack", f"{folder}: expected XNNPACK")
        require(set(files) == expected,
                f"{folder}: expected the programs of BUILD_INFO.json and {' and '.join(LICENCE_FILES)}, got {sorted(files)}")
        if info.get("commit"):
            require(all(r.get("commit", info["commit"]) == info["commit"] for r in info["runners"].values()), f"{folder}: records disagree on the commit")
        for name, runner in info["runners"].items():    # the Mac's record names tag and commit once, for all programs
            tag = runner.get("observed") or info.get("tag")
            require((runner.get("sha256") or runner.get(f"{name}_sha256")) == files[name], f"{folder}: records disagree on {name}")
            require(tag == engine["version"], f"{folder}: {name} was built from {tag}")
            merge(engine, {"commit": runner.get("commit") or info.get("commit")})
            built.add(utc_date(runner.get("built_at")))
        row.update(variant=info["backend"], default=len(entry["archives"]) == 1, files=files)
    entry["built"] = built.pop() if len(built) == 1 else None


def load_manifest(directory, tag, assets):
    require(directory is not None, f"{tag}: supply --manifests with the downloaded release.json")
    parts = tag.split("/")
    require(all(part not in ("", ".", "..") for part in parts), f"invalid release tag {tag!r}")
    path = directory.joinpath(*parts, "release.json")
    published = by_key(assets, "name")["release.json"]["sha256"]
    require(hashlib.sha256(path.read_bytes()).hexdigest() == published,
            f"{path}: differs from the published release.json")
    manifest = read_json(path)
    require(manifest.pop("schema") == 1 and manifest.pop("tag") == tag
            and manifest["platform"] == PLATFORMS.get(tag.partition("-")[0]), f"{tag}: invalid release manifest")
    manifest["build_source"] = manifest.pop("source")
    by_key(manifest["archives"], "name")
    require(sum(row["default"] is True for row in manifest["archives"]) == 1,
            f"{tag}: exactly one archive must be the default")
    return manifest


def published_time(release):
    value = release.get("published_at")
    return (datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
            if value else EARLIEST)


def archive_build_time(row, entry):
    if row.get("built") is not None:
        return build_time(row["built"])
    date_prefix = re.match(r"^([0-9]{8})-", row["name"])
    if date_prefix:
        try:
            return build_time(date_prefix[1])
        except ValueError:
            pass  # An eight-digit prefix is only a build date if it is a valid date.
    return build_time(entry.get("built")) if len(entry["archives"]) == 1 else EARLIEST


def latest_releases(entries):
    """Group compatible archives by library version and keep the newest publication and build."""
    latest = {platform: {} for platform in PLATFORMS.values()}
    ranks = {}
    for entry in entries:
        if entry["prerelease"]:
            continue
        platform, tag = entry["platform"], entry["tag"]
        published = published_time(entry)
        release_version = entry["engines"].get("litert-lm", {}).get("version")
        # Android publishes two builds of one version; keep them apart.
        variant = "pregpu" if tag.endswith("-pregpu") else "standard"
        for row in entry["archives"]:
            version = row["litert_lm_library_version"] or release_version
            if not version:
                continue
            key = (platform, version, variant)
            rank = (published, archive_build_time(row, entry), tag)
            current = ranks.get(key)
            if current is None or rank > current:
                ranks[key] = rank
                latest[platform].setdefault(version, {})[variant] = dict(tag=tag, archives=[row["name"]])
            elif rank == current:
                latest[platform][version][variant]["archives"].append(row["name"])
    return latest


def index(args):
    releases = by_key(read_json(args.releases), "tag_name")
    entries = []
    for tag in sorted(releases, key=lambda tag: (published_time(releases[tag]), tag), reverse=True):
        release = releases[tag]
        assets = github_assets(release)
        require(release_platform(tag), f"{tag}: expected a tag that starts with a platform name")
        has_manifest = any(row["name"] == "release.json" for row in assets)
        entry = load_manifest(args.manifests, tag, assets) if has_manifest else derive(release, assets)
        if has_manifest:
            differences = archive_differences(tag, assets, entry["archives"])
            require(not differences, "\n".join(differences))
        source = "manifest" if has_manifest else "derived"
        records = args.records / tag if args.records else None
        # The names of a macOS or iOS release do not say which library each archive holds.
        no_records_yet = entry["platform"] == PLATFORMS["android"] and "executorch" not in entry["engines"]
        require(has_manifest or records is None or records.is_dir() or no_records_yet
                or not entry["archives"], f"{tag}: add a release.json or build records in {records}")
        if not has_manifest and records is not None and records.is_dir():
            if "executorch" in entry["engines"]:
                add_executorch_records(entry, records)
            else:
                add_bundle_records(entry, records, entry["platform"].partition("-")[0])
            source = "bundle-records"
        set_release_core_ai_pin(entry["engines"], entry["archives"])
        entry.update(tag=tag, assets=assets, published_at=release.get("published_at"),
                     prerelease=bool(release.get("prerelease")), source=source)
        entries.append(entry)
    # the checked releases of other projects (scripts/upstream_index.py) are no releases of this repository: they stay
    kept = {key: value for key, value in (read_json(args.out) if args.out.exists() else {}).items() if key.startswith("upstream")}
    write_json(args.out, dict(schema=1, releases=entries, latest=latest_releases(entries), **kept))


def differences(tag, expected, indexed):
    current, saved = by_key(expected, "name"), by_key(indexed, "name")
    lines = [f"{tag}: asset missing from index: {name}" for name in sorted(current.keys() - saved.keys())]
    lines.extend(f"{tag}: indexed asset is gone: {name}" for name in sorted(saved.keys() - current.keys()))
    for name in sorted(saved.keys() & current.keys()):
        before, after = saved[name]["sha256"], current[name]["sha256"]
        if before != after:
            lines.append(f"{tag}: changed digest for {name}: {before} -> {after}")
        if saved[name]["bytes"] != current[name]["bytes"]:
            lines.append(f"{tag}: changed size for {name}: {saved[name]['bytes']} -> {current[name]['bytes']}")
    return lines


def archive_differences(tag, assets, archives):
    return differences(tag, archive_assets(assets), archives)


def check(args):
    releases = by_key(read_json(args.releases), "tag_name")
    index_data = read_json(args.index)
    require(index_data["schema"] == 1, "unsupported index schema")
    entries = by_key(index_data["releases"], "tag")
    lines = [f"{tag}: release missing from index" for tag in sorted(releases.keys() - entries.keys())]
    lines.extend(f"{tag}: indexed release is gone" for tag in sorted(entries.keys() - releases.keys()))
    for tag in sorted(entries.keys() & releases.keys()):
        assets = github_assets(releases[tag])
        for field, value in (("published_at", releases[tag].get("published_at")),
                             ("prerelease", bool(releases[tag].get("prerelease")))):
            if entries[tag][field] != value:
                lines.append(f"{tag}: changed {field}: {entries[tag][field]} -> {value}")
        lines.extend(differences(tag, assets, entries[tag]["assets"]))
        lines.extend(archive_differences(tag, assets, entries[tag]["archives"]))
    for tag, entry in entries.items():
        if entry["platform"] != release_platform(tag):
            lines.append(f"{tag}: platform {entry['platform']} does not match the tag")
        if entry["engines"].get("coreai-models") != shared_core_ai_pin(entry["archives"]):
            lines.append(f"{tag}: release-level Core AI pin does not match every archive")
    if not lines and index_data["latest"] != latest_releases(index_data["releases"]):
        lines.append("latest does not match the indexed releases")
    for line in dict.fromkeys(lines):
        print(line)
    return bool(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    make_parser = commands.add_parser("make", help="hash local archives and read their build records")
    make_parser.add_argument("--platform", choices=PLATFORMS, required=True)
    make_parser.add_argument("--tag", required=True)
    make_parser.add_argument("--record", action="append", type=Path, required=True)
    make_parser.add_argument("--archive", action="append", metavar="FILE[:VARIANT[:GPU]]", required=True)
    make_parser.add_argument("--default", metavar="VARIANT", required=True)
    make_parser.add_argument("--checked-on", action="append", default=[], metavar="DEVICE|OS|DATE")
    for command in ("index", "check"):
        sub = commands.add_parser(command)
        sub.add_argument("--releases", required=True, type=Path)
        if command == "index":
            sub.add_argument("--manifests", type=Path, help="directory of TAG/release.json downloads")
            sub.add_argument("--records", type=Path,
                             help="directory of TAG/ build records taken from older bundles")
        else:
            sub.add_argument("--index", required=True, type=Path)
    for sub in (make_parser, commands.choices["index"]):
        sub.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        return {"make": make, "index": index, "check": check}[args.command](args)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"{parser.prog}: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

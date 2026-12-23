#!/usr/bin/env python3
"""Prepare a weekly LiteRT-LM pin move in the current benchmark checkout."""

import argparse
from contextlib import contextmanager
from datetime import date
import fcntl
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from urllib.parse import quote
from urllib.request import urlopen
import zlib

sys.dont_write_bytecode = True

from release_manifest import PLATFORMS, SHA256, VERSION, by_key, read_json, require
import litert_weekly_pin
from litert_weekly_pin import DEFAULT_TAG, LOCK_BLOCKS, coherent_tag
from validate_cells import parse_line

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "android/scripts"))
from pins_add import Refused, TOOLS, build_entry, sha256_file, without_ndk_build
from release_litert_lm_android import LIBRARY, ReleaseError, checksums

PUBLIC_INDEX = "https://raw.githubusercontent.com/john-rocky/edge-llm-bench/main/releases/index.json"
RELEASE_DOWNLOAD = "https://github.com/john-rocky/edge-llm-bench/releases/download"
LOCK = Path(litert_weekly_pin.LOCK)
PINS = Path(litert_weekly_pin.ANDROID_PINS)
BOOTSTRAP = Path(litert_weekly_pin.BOOTSTRAP)
SCHEDULE = Path("ops/dashboard-v1/schedule.json")
# model_list.py writes this list with the build the weekly one names, and its check compares the two: they move together.
ONCHANGE = Path("matrices/dashboard-tracked-onchange-v1-android.cells")
# So are the parts it cuts the weekly Android list into (its CUT_GLOB), whether the schedule runs them yet or not.
PARTS = "dashboard-tracked-v1-android-[0-9]*.cells"
REPORT = Path("pin-bump-report.md")
BIN = Path("android/bin")
WEEKLY = {"macos": ("standard",), "ios": ("standard",), "android": ("standard", "pregpu")}
HISTORY_FIELDS = (
    "tag", "since", "note", "previous", "tag_built", "observed",
    "litert_lm_main_sha256", "gpu_so_count", "litert_lm_advanced_main_sha256",
)
REPORT_HEADER = "# LiteRT-LM pin move "
# version_trigger.py writes this note above the rows it adds beside the pinned ones
BESIDE_NOTE = "# beside twins ("


def read_index(path):
    if path is not None:
        return read_json(path)
    with urlopen(PUBLIC_INDEX, timeout=60) as stream:
        return json.load(stream)


def weekly_archives(index, target):
    require(index["schema"] == 1, "unsupported release index schema")
    releases = by_key(index["releases"], "tag")
    available, missing = {}, []
    for platform, variants in WEEKLY.items():
        key = PLATFORMS[platform]
        builds = index["latest"].get(key, {}).get(target, {})
        for variant in variants:
            choice = builds.get(variant)
            archives = []
            if choice:
                release = releases[choice["tag"]]
                release_variant = "pregpu" if release["tag"].endswith("-pregpu") else "standard"
                require(release["platform"] == key and release_variant == variant,
                        f"{release['tag']}: expected {key} {variant}")
                if not release["prerelease"]:
                    rows = by_key(release["archives"], "name")
                    version = release["engines"].get("litert-lm", {}).get("version")
                    for name in choice["archives"]:
                        row = rows[name]
                        if (row.get("litert_lm_library_version") or version) == target:
                            archives.append((release["tag"], row))
            if archives:
                available[platform, variant] = archives
            else:
                missing.append(f"{key} {variant}")
    require(not missing, f"{target} is missing from the weekly release index for: {', '.join(missing)}")
    for archives in available.values():
        for _, row in archives:
            require(SHA256.fullmatch(row["sha256"] or ""), f"{row['name']}: missing or invalid SHA-256")
    for variant in WEEKLY["android"]:
        archives = available["android", variant]
        require(len(archives) == 1, f"{target}: expected one Android {variant} archive, found {len(archives)}")
        tag, row = archives[0]
        require(re.fullmatch(r"android-litert-lm-[A-Za-z0-9][A-Za-z0-9._-]*", tag)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.tar\.gz", row["name"])
                and type(row["bytes"]) is int and row["bytes"] > 0,
                f"{target}: invalid Android {variant} archive entry")
    return available


def checkout_path(root, relative):
    path = root / relative
    require(path.resolve() == path, f"{relative}: expected a path inside this checkout without symlinks")
    return path


@contextmanager
def checkout_lock(root):
    # Lock the directory so that dry runs and refused moves leave no lock file.
    fd = os.open(root, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another pin move is using this checkout") from None
        yield
    finally:
        os.close(fd)


def current_tag(litert, pins, bootstrap, target, expected):
    old = coherent_tag(litert, pins, bootstrap)
    if old == target and expected:
        require(all(litert[block].get("previous", {}).get("tag") == expected for block in LOCK_BLOCKS),
                f"{target} is already pinned, but the previous platform pins do not all match {expected}")
    elif expected:
        require(old == expected, f"old pin mismatch: expected {expected}, found {old}")
    require(release_key(target) >= release_key(old),
            f"target {target} is older than the current pin {old}")
    return old


def weekly_matrix_files(root):
    schedule = read_json(checkout_path(root, SCHEDULE))
    # These are the default inputs to the dashboard job's anchor, payload and DDP phases.
    files = {schedule["anchors"], schedule["cells"]}
    for device in schedule["devices"].values():
        if device["platform"] == "ddp":
            files.add(device["cells"])
        else:
            for group in ("parts", "split", "extra_cells", "monthly"):
                files.update(entry["cells"] for entry in device.get(group, []))
    paths = sorted(map(Path, files))
    for path in paths:
        require(not path.is_absolute() and ".." not in path.parts and path.suffix == ".cells",
                f"{SCHEDULE}: invalid cells path {path}")
    return paths


def release_key(tag):
    return tuple(map(int, tag[1:].split(".")))


def without_beside(source, target):
    """The text of a cells file without the LiteRT-LM rows that ran TARGET or an older release beside the pin
    (beside=<tag>), and without the note above them -> (text, how many rows). With the pin on TARGET such a row
    would run the pinned release a second time."""
    lines, gone, tags = source.splitlines(keepends=True), set(), set()
    beside = re.compile(rf"(?<!\S)beside=({VERSION})(?!\S)")
    for number, line in enumerate(lines):
        row = line.partition("#")[0]
        tag = beside.search(row)
        if row.split()[1:2] == ["litert-lm"] and tag and release_key(tag[1]) <= release_key(target):
            gone.add(number)
            tags.add(tag[1])
    notes = {number for number, line in enumerate(lines)
             if line.startswith(BESIDE_NOTE) and (tag := beside.search(line)) and tag[1] in tags}
    kept = [line for number, line in enumerate(lines) if number not in gone | notes]
    if kept and lines[-1] == lines[-1].rstrip("\r\n"):
        kept[-1] = kept[-1].rstrip("\r\n")
    return "".join(kept), len(gone)


def matrix_edits(root, files, old, target):
    # Both builds of the old release a row can name: the GPU one, and the release's own (a CPU row that sets YNNPACK
    # on or off). session_check.py's pin-drift holds a session with any row left on the old release.
    pattern = re.compile(rf"(?<!\S)engine-build={re.escape(old)}(-pregpu)?(?!\S)")
    edits, counts = {}, {}
    for path in files:
        source, taken = without_beside(checkout_path(root, path).read_bytes().decode("utf-8"), target)
        lines, count = [], 0
        for raw in source.splitlines(keepends=True):
            row, mark, comment = raw.partition("#")
            if row.split(maxsplit=2)[:2] == ["android", "litert-lm"] and pattern.search(row):
                _, _, _, _, opts = parse_line(row)
                if not (opts.get("manual") or opts.get("exclude")):
                    row = pattern.sub(rf"engine-build={target}\1", row)
                    count += 1
            lines.append(row + mark + comment)
        if count or taken:
            edits[path] = "".join(lines).encode("utf-8")
            counts[path] = count, taken
    return edits, counts


def download(url, name, size, digest, path, progress=None, pause=lambda: None):
    """Write url to the new file `path` and check it. size None: the server's own Content-Length, if it sends one.
    progress(bytes so far, size) is called after each piece, pause() before the hash: it returns when that may start."""
    done = 0
    with urlopen(url, timeout=60) as response, path.open("xb") as dest:
        if size is None:
            size = int(response.headers.get("Content-Length") or 0) or None
        while chunk := response.read(1 << 20):
            done += len(chunk)
            require(size is None or done <= size, f"{name}: exceeds indexed size")
            dest.write(chunk)
            if progress:
                progress(done, size)
    require(size is None or done == size, f"{name}: the download stopped after {done} of {size} bytes")
    pause()
    require(sha256_file(path) == digest.lower(), f"{name}: SHA-256 differs from index")


def release_url(release_tag, name):
    return f"{RELEASE_DOWNLOAD}/{quote(release_tag, safe='')}/{quote(name, safe='')}"


def download_archive(release_tag, row, path, pause=lambda: None):
    download(release_url(release_tag, row["name"]), row["name"], row["bytes"], row["sha256"], path, pause=pause)


def stage_android(stage, archive, label, target, pregpu, pause=lambda: None):
    """Download, unpack and check an Android archive in STAGE. PAUSE is called before each step that keeps this computer
    busy (hashing, unpacking): it returns when the step may start."""
    release_tag, row = archive
    name = row["name"]
    compressed = stage / name
    download_archive(release_tag, row, compressed, pause)
    pause()
    directory = stage / label
    directory.mkdir()
    top = name.removesuffix(".tar.gz")
    members = set()
    with tarfile.open(compressed, "r|gz") as tar:
        for member in tar:
            if member.name == top and member.isdir():
                continue
            prefix, _, filename = member.name.partition("/")
            valid_name = filename in (*TOOLS, "SHA256SUMS") or LIBRARY.fullmatch(filename)
            require(prefix == top and valid_name and member.isfile() and filename not in members,
                    f"{name}: unexpected or duplicate archive member {member.name!r}")
            members.add(filename)
            dest = directory / filename
            with tar.extractfile(member) as source, dest.open("xb") as output:
                shutil.copyfileobj(source, output, length=1 << 20)
            dest.chmod(0o755 if filename in TOOLS else 0o644)
    require("SHA256SUMS" in members, f"{name}: missing SHA256SUMS")
    declared = checksums((directory / "SHA256SUMS").read_text(encoding="utf-8"))
    pause()
    entry = build_entry(label, directory, requested=target, observed=target,
                        note=f"Verified public benchmark release {release_tag}, archive {name}.",
                        engine_version=target if pregpu else None)
    actual = {**entry["so_files"], **{tool: entry[f"{tool}_sha256"] for tool in TOOLS}}
    require(declared == actual, f"{name}: archive members differ from SHA256SUMS")
    print(f"Verified {name} ({row['bytes']} bytes, sha256 {row['sha256']}); {len(actual)} payload files")
    return directory, entry, actual


def check_local_build(directory, actual):
    if not directory.exists():
        return
    require(directory.is_dir(), f"{directory}: expected a build directory")
    for name, digest in actual.items():
        file = directory / name
        require(not file.is_symlink() and file.is_file() and sha256_file(file) == digest,
                f"{file}: existing local build differs from the release archive")
        if name in TOOLS:
            require(file.stat().st_mode & 0o111, f"{file}: existing local tool is not executable")
    require({file.name for file in directory.glob("*.so")} == set(actual) - set(TOOLS),
            f"{directory}: existing shared libraries differ from the release archive")
    manifest = directory / "SHA256SUMS"
    require(not manifest.is_symlink() and manifest.is_file()
            and checksums(manifest.read_text(encoding="utf-8")) == actual,
            f"{manifest}: expected checksums for the release archive files")


def register_android(pins, label, entry):
    records = pins["litert-lm"]
    if label in records:
        existing = records[label]
        for key, value in entry.items():
            if key != "built":
                require(existing.get(key, value) == value,
                        f"{PINS}: existing {label} {key} differs from the release archive")
        records[label] = {**entry, **existing}  # Keep provenance already recorded for these bytes.
    else:
        records[label] = entry


def record_builds(stage, archives, target, pins):
    """The Android builds of TARGET from their public archives, checked and entered in PINS -> [(label, unpacked
    folder, {file: SHA-256})]."""
    builds = []
    for variant in WEEKLY["android"]:
        pregpu = variant == "pregpu"
        label = f"{target}-pregpu" if pregpu else target
        unpacked, entry, hashes = stage_android(stage, archives["android", variant][0], label, target, pregpu)
        register_android(pins, label, entry)
        lacking = without_ndk_build(pins["litert-lm"][label])
        if lacking:
            print(f"{PINS}: no NDK build number in {' and '.join(lacking)} of {label}: entered without it")
        builds.append((label, unpacked, hashes))
    return builds


def record_beside(root, args, archives):
    """Enter TARGET's Android builds in android/engine-pins.json for rows that run them beside the pin, which stays."""
    path = checkout_path(root, PINS)
    data = path.read_bytes()
    pins = json.loads(data)
    old = pins["android_pins"]["litert-lm"]
    require(args.old in (None, old), f"old pin mismatch: expected {args.old}, found {old}")
    require(release_key(args.target) > release_key(old), f"target {args.target} is not newer than the current pin {old}")
    print(f"{PINS}: record {args.target} and {args.target}-pregpu; the pin stays {old}")
    if args.dry_run:
        print("Dry run: no archives downloaded and no files written.")
        return
    with TemporaryDirectory(prefix=".pin-bump-", dir=root) as temporary:
        stage = Path(temporary)
        record_builds(stage, archives, args.target, pins)
        new = stage / "pins"
        new.write_bytes(json_edit(pins, data))
        shutil.copymode(path, new)
        new.replace(path)


def update_lock(litert, flat, archives, target, since):
    common = f"Weekly LiteRT-LM pin prepared for every platform from {since}."
    notes = {
        "mac": f"{common} macOS bootstrap defaults to {target}. Confirm the vendored build before rollout.",
        "ios": f"{common} iOS bootstrap defaults to {target}. Confirm the installed app before rollout.",
        "android": f"{common} The CPU build is {target} and the GPU side build is {target}-pregpu. "
                   "Hashes below are from the verified flat archive.",
    }
    for block in LOCK_BLOCKS:
        pin = litert[block]
        previous = {key: pin[key] for key in HISTORY_FIELDS if key in pin}
        pin.update(tag=target, since=since, previous=previous, note=notes[block])
    litert["android"].update(
        tag_built=target, observed=target, gpu_so_count=len(flat["so_files"]),
        **{f"{tool}_sha256": flat[f"{tool}_sha256"] for tool in TOOLS},
    )
    litert["captures"][f"{since} Android, Mac and iPhone dashboard pin"] = {
        "tag": target,
        "artifacts": {row["name"]: f"sha256:{row['sha256']}"
                      for platform in ("ios", "macos") for _, row in archives[platform, "standard"]},
        "note": "Indexed iOS and macOS benchmark archives for the weekly pin.",
    }


def json_edit(data, original):
    text = json.dumps(data, indent=2, ensure_ascii=b"\\u" in original)
    return text.encode("utf-8") + (b"\n" if original.endswith(b"\n") else b"")


def review_report(root, old, target, since, archives):
    patch_dir = checkout_path(root, Path("ios/BenchmarkApp/patches"))
    patches = sorted(patch_dir.glob("litert-lm-*.patch"))
    lines = [
        f"{REPORT_HEADER}{old} to {target}", "", f"Weekly rollout date: {since}.", "",
        "## Public benchmark archives", "",
    ]
    for (platform, variant), choices in archives.items():
        for _, row in choices:
            lines.append(f"- {platform} {variant}: `{row['name']}` (SHA-256 `{row['sha256']}`)")
    lines.extend([
        "", "## Review before rollout", "",
        "Run these checks before accepting the move. This script runs none of them.", "",
        "- Compare the command built by `android/bench/run_cell.py` with the new release's CLI on CPU and GPU. "
        "Check the executable, prompt arguments, output budget and native benchmark flags. "
        "Capture the new release's output and verify that `android/bench/parsers.py` reads the reply, "
        "thought channel and the intended turn's token counts and rates. "
        "Update fixtures in `android/bench/testdata/litert-lm/` as needed and run "
        "`android/bench/selftest.py` and `android/bench/test_longctx*.py`. "
        "Check the DDP command and parser in `android/ddp/` and run its selftest.",
        "- Verify the model filenames and SHA-256 of the files selected for the S26 CPU and GPU rows. "
        "Compare the weekly split with `matrices/dashboard-stress-v1-s26-android.cells` "
        "and the corresponding rows in `matrices/qwen35-protocol-s26-android.cells`. "
        "Review any file switch and confirm that the selected files and their caches fit the schedule's storage budget.",
        "- Review rows the new release cannot run in the weekly matrices. "
        "Check the Gemma 4 26B Mac short-chat context and Qwen3.5 thinking settings against the new output.",
        "- Check the macOS and iOS ZIP URLs and expected SHA-256 in the new tag's `Package.swift` "
        "and any release ZIP patch used by `ios/BenchmarkApp/scripts/bootstrap.sh`. "
        "Hash the actual `CLiteRTLM_mac.xcframework.zip` and `CLiteRTLM.xcframework.zip` bytes "
        "and record the verified framework ZIP hashes separately from the benchmark archive hashes above.",
        "- Review the LiteRT-LM Swift patches under `ios/BenchmarkApp/patches/` against the new tag. "
        "Check which fixes are upstream, run `git apply --check` for the patches still needed, "
        "and verify that BenchmarkInfo records the prefill and decode counts for each turn.",
    ])
    lines.extend(f"  - `{patch.relative_to(root)}`" for patch in patches)
    lines.extend([
        "- Run the Mac yardstick's small and large answer sets and the iPhone 18 Pro app's 12 answer rows "
        "using builds from the candidate checkout. Run the Android answer matrix on each phone "
        "(Galaxy S26, Pixel 8a and Pixel 11 Pro).",
        "- Read each device's replies, confirm that each answers its task and carries the new engine stamp, "
        "and investigate failed rows. Record the verified deployed builds and Apple framework ZIP hashes "
        "in `environment.lock.json`.", "",
    ])
    return "\n".join(lines).encode("utf-8")


def validate(root, files):
    regression = [path for path in files if path.match("release-regression-*.cells")]
    require(regression and Path("matrices/anchors.cells") in files,
            "expected release-regression matrices and matrices/anchors.cells")
    validator = checkout_path(root, Path("scripts/validate_cells.py"))
    checkout_path(root, SCHEDULE)
    sys.stdout.flush()
    for args in (files, ["--require-anchor", *regression, "matrices/anchors.cells"]):
        subprocess.run([sys.executable, "-B", str(validator.relative_to(root)), *map(str, args)],
                       cwd=root, check=True)


def apply(root, stage, edits, builds, files):
    replacements = []
    for number, (relative, updated) in enumerate(edits.items()):
        path = checkout_path(root, relative)
        new = stage / f"edit-{number}"
        backup = stage / f"backup-{number}" if path.exists() else None
        if backup is not None:
            shutil.copy2(path, backup)
        new.write_bytes(updated)
        if backup is not None:
            shutil.copymode(backup, new)
        replacements.append((new, path, backup))
    installed = []
    bin_path = checkout_path(root, BIN)
    made_bin = bool(builds) and not bin_path.exists()
    if made_bin:
        bin_path.mkdir()
    try:
        for new, path, backup in [*builds, *replacements]:
            new.replace(path)
            installed.append((path, backup))
        validate(root, files)
    except (Exception, KeyboardInterrupt):
        for path, backup in reversed(installed):
            if backup is not None:
                backup.replace(path)
            elif path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        if made_bin:
            bin_path.rmdir()
        raise


def move(root, args, archives):
    lock_path, pins_path, bootstrap_path = (checkout_path(root, path) for path in (LOCK, PINS, BOOTSTRAP))
    lock_bytes, pins_bytes, bootstrap = lock_path.read_bytes(), pins_path.read_bytes(), bootstrap_path.read_bytes()
    lock, pins = json.loads(lock_bytes), json.loads(pins_bytes)
    litert = lock["arms"]["litert-lm"]
    text = bootstrap.decode("utf-8")
    old = current_tag(litert, pins, text, args.target, args.old)
    if old == args.target:
        print(f"{args.target} is already pinned on every platform.")
        return
    require(all(args.date >= litert[block]["since"] for block in LOCK_BLOCKS),
            "--date precedes a current platform pin")
    capture = f"{args.date} Android, Mac and iPhone dashboard pin"
    require(capture not in litert["captures"], f"{LOCK}: already has a capture for {args.date}")
    weekly_files = weekly_matrix_files(root)
    files = sorted(set(weekly_files) | {
        path.relative_to(root) for path in checkout_path(root, Path("matrices")).glob("*.cells")
    })
    generated = [path for path in files if path == ONCHANGE or path.match(PARTS)]
    edits, counts = matrix_edits(root, sorted({*weekly_files, *generated}), old, args.target)
    report_path = checkout_path(root, REPORT)
    if report_path.exists():
        require(report_path.read_bytes().startswith(REPORT_HEADER.encode()),
                f"{REPORT}: existing file is not a pin move report")
    report = review_report(root, old, args.target, args.date, archives)
    print(f"{old} -> {args.target} on {args.date}")
    print(f"{LOCK}: update mac, ios and android tags and dates, preserve previous pins, add capture")
    print(f"{BOOTSTRAP}: update default LITERTLM_TAG")
    print(f"{PINS}: update the Android default and record the verified standard and pregpu member hashes")
    for variant in WEEKLY["android"]:
        label = args.target if variant == "standard" else f"{args.target}-pregpu"
        destination = BIN / label
        checkout_path(root, destination)
        _, row = archives["android", variant][0]
        print(f"{destination}: install {row['name']} (sha256 {row['sha256']})")
    for path, (count, taken) in counts.items():
        print(f"{path}: update engine-build in {count} row(s)"
              + (f", take out {taken} beside= row(s)" if taken else ""))
    print(f"{REPORT}: write rollout review checklist")
    if args.dry_run:
        print("Dry run: no archives downloaded and no files written.")
        return

    with TemporaryDirectory(prefix=".pin-bump-", dir=root) as temporary:
        stage, builds = Path(temporary), []
        for label, unpacked, hashes in record_builds(stage, archives, args.target, pins):
            destination = checkout_path(root, BIN / label)
            check_local_build(destination, hashes)
            if not destination.exists():
                builds.append((unpacked, destination, None))

        pins["android_pins"]["litert-lm"] = args.target
        update_lock(litert, pins["litert-lm"][args.target], archives, args.target, args.date)
        edits.update({
            LOCK: json_edit(lock, lock_bytes),
            PINS: json_edit(pins, pins_bytes),
            BOOTSTRAP: DEFAULT_TAG.sub(lambda m: m[1] + args.target + m[3], text).encode("utf-8"),
            REPORT: report,
        })
        apply(root, stage, edits, builds, files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="stable LiteRT-LM tag, e.g. v0.21.0")
    parser.add_argument("--date", required=True, help="weekly rollout date (YYYY-MM-DD)")
    parser.add_argument("--from", dest="old", metavar="TAG", help="require this current pin")
    parser.add_argument("--index", type=Path, help="read a local snapshot of the release index")
    parser.add_argument("--dry-run", action="store_true", help="print edits without writing or downloading archives")
    parser.add_argument("--beside", action="store_true",
                        help="move nothing: only record the release's Android builds in android/engine-pins.json, for "
                             "rows that run it beside the pinned release (beside=<tag>)")
    args = parser.parse_args(argv)
    try:
        for tag in (args.target,) if args.old is None else (args.target, args.old):
            require(re.fullmatch(VERSION, tag), f"invalid stable LiteRT-LM tag {tag!r}")
        require(date.fromisoformat(args.date).isoformat() == args.date, "--date must be YYYY-MM-DD")
        root = Path.cwd().resolve()
        shared = (Path.home() / "code/edge-llm-bench").resolve()
        require(not root.is_relative_to(shared), "use a separate checkout from ~/code/edge-llm-bench")
        require((root / "scripts/validate_cells.py").is_file(), "run from the benchmark checkout root")
        with checkout_lock(root):
            (record_beside if args.beside else move)(root, args, weekly_archives(read_index(args.index), args.target))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, HTTPException, EOFError, zlib.error,
            tarfile.TarError, subprocess.CalledProcessError, Refused, ReleaseError) as error:
        print(f"{parser.prog}: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

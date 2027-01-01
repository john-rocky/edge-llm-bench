#!/usr/bin/env python3
"""Prepare the CPU and pregpu Android releases of a LiteRT-LM tag."""
import argparse
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import difflib
import fcntl
import filecmp
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
from string import Template
import subprocess
import sys
import tarfile
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile
import zlib

from pins_add import TOOLS, is_lfs_pointer, sha256_file
import third_party_licenses

SCRIPTS = Path(__file__).resolve().parent
BENCH = SCRIPTS.parents[1]
REPO = "john-rocky/edge-llm-bench"
UPSTREAM = "https://github.com/google-ai-edge/LiteRT-LM"
REMOTE = UPSTREAM + ".git"
MAVEN = "https://dl.google.com/android/maven2/com/google/ai/edge"
BUILDER = Path("android/scripts/build_litert_lm_main.sh")
PIN_HELPER = Path("android/scripts/pins_add.py")
PINS = Path("android/engine-pins.json")
DASHBOARD_MATRIX = Path("matrices/dashboard-text-v1.cells")
# Attached to every release and packed inside every archive. The third one is made per tag.
LICENSES = ("LICENSE-LiteRT-LM.txt", "LICENSE-Dawn.txt", third_party_licenses.NAME)
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?")
COMMIT = re.compile(r"[0-9a-f]{40}")
LIBRARY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*\.so")
DIGEST = r"[0-9a-f]{64}"
MAVEN_VERSION = r"[0-9]+(?:\.[0-9]+)+(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?"
CHECKED = "<CHECKED>"
NATIVE_GPU = "libLiteRtGpuAccelerator.so"
MAVEN_GPU = "libLiteRtClGlAccelerator.so"
AAR_MEMBER = "jni/arm64-v8a/" + MAVEN_GPU
ML_DRIFT_FIX = "patches/ml-drift-gl-include.patch"
GH_ENV = {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1"}


NOTICES_HELD = 4  # the exit code when publishing waits for a person to read the third-party file
NOTICES_READ_FIRST = 6


class ReleaseError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


@dataclass(frozen=True)
class Fix:
    patch: Path
    reason: str


class NoticesHeld(ReleaseError):
    def __init__(self, message, code=NOTICES_HELD):
        super().__init__(message)
        self.code = code


def read_licenses(tag, built=None, scripts=SCRIPTS):
    """{name: bytes} of the licence files that go with the archives of a tag. The third-party file is the
    committed one, else the one the build step wrote into BUILT (the tag's build folder); with neither it
    is not among them, which only publishing waits for."""
    files = {}
    for name in LICENSES[:2]:
        path = scripts / "release_licenses" / name
        require(path.is_file() and path.stat().st_size, f"{path} is missing")
        files[name] = path.read_bytes()
    name = third_party_licenses.NAME
    for path in (scripts / "release_licenses" / tag / name, *((built / name,) if built else ())):
        if path.is_file() and path.stat().st_size:
            files[name] = path.read_bytes()
            break
    return files


def check_third_party(licenses, builds, tag, scripts=SCRIPTS):
    """Refuse a build that carries a library the third-party file does not name, or a GPU accelerator
    of another version than the one whose notices the file holds."""
    text = licenses[third_party_licenses.NAME].decode("utf-8")
    table = third_party_licenses.read_table(scripts / "release_licenses")
    for build in builds:
        problems = third_party_licenses.check(text, [build.directory / name for name in build.sums], table)
        names = {(found := re.search(r"'([^']+)' stands in it", problem)) and found[1] or problem
                 for problem in problems}
        require(not problems, f"{third_party_licenses.NAME} does not cover {build.label}: "
                + ", ".join(sorted(names)))
        if MAVEN_GPU in build.sums:
            _, version = accelerator_provenance(build.facts, build.sums, tag)
            held = third_party_licenses.accelerator_version(text)
            require(held == version, f"{third_party_licenses.NAME} holds the notices of litert-gpu "
                    f"{held or '(none)'}; {build.label} ships the accelerator of {version}")


def notice_holds(tag, licenses, builds, scripts=SCRIPTS, publish_args=None):
    """Why publishing the archives of TAG waits, [] when it does not. A committed file has been read by a person.
    The build's own file publishes by itself when nothing in it is new against the newest committed file of an
    earlier tag. When all that is new is plain, and nothing else holds, publishing ends with NOTICES_READ_FIRST."""
    name = third_party_licenses.NAME
    if name not in licenses:
        return [f"no {name}: the build step could not write it (its log: notices.{tag}.log)"]
    holds = []
    try:
        check_third_party(licenses, builds, tag, scripts)
    except (ReleaseError, third_party_licenses.LicenseError, UnicodeError) as exc:
        holds.append(str(exc))
    root = scripts / "release_licenses"
    if not (root / tag / name).is_file():
        unsettled = builds[0].directory / third_party_licenses.UNSETTLED
        if unsettled.is_file():
            paths = [line.partition(": ")[0] for line in unsettled.read_text(encoding="utf-8").splitlines()]
            holds.append("files that say they come from other code, not settled in release_licenses/provenance.json: "
                         + ", ".join(paths))
        previous = third_party_licenses.previous_file(tag, root)
        if previous is None:
            holds.append("no earlier tag's file to compare with")
        else:
            old, new = previous.read_text(encoding="utf-8"), licenses[name].decode("utf-8", errors="replace")
            try:
                found = third_party_licenses.news(old, new)
            except third_party_licenses.LicenseError as exc:      # a file that cannot be read has no news
                found = [] if str(exc) in holds else [str(exc)]
            if publish_args and found and not holds and third_party_licenses.plain(old, new):
                if publish_args.notices_read == hashlib.sha256(licenses[name]).hexdigest():
                    return []
                built = builds[0].directory / name
                diff = difflib.unified_diff(old.splitlines(True), new.splitlines(True), str(previous), str(built))
                built.with_suffix(".diff").write_text("".join(diff), encoding="utf-8")
                words = "plain news: " + "; ".join(found)      # night_report.py calls for a person at "waits"
                note_held(tag, words)
                raise NoticesHeld(f"NOTICES {tag} {words}. Read {built.with_suffix('.diff')}, then rerun with --notices-read and the file's SHA-256.",
                                  NOTICES_READ_FIRST)
            holds += found
    return holds


def notices_log():
    """Where a held publication is written for the morning check (scripts/night_report.py reads it)."""
    return Path(os.environ.get("BENCH_NOTICES_LOG")
                or Path.home() / ".cache/edge-llm-bench/release-notices.log")


def note_held(tag, words):
    path = notices_log()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as log:
        log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {tag} {words}\n")


def write_notices(args, source, scratch, ndk, built, env, log_path):
    """The build step's own third-party file, into the tag's build folder. A failure never stops the
    build or the measuring: publishing waits for a person instead."""
    command = [sys.executable, SCRIPTS / "third_party_licenses.py", "write", args.tag, "--workspace", source,
               "--ndk", ndk, "--bazelisk", scratch / "bin/bazelisk", "--out", built / third_party_licenses.NAME]
    if (built / "SHA256SUMS").is_file():
        command += ["--sums", built / "SHA256SUMS"]
    version = None
    pom, aar = scratch / "litertlm-android.pom", scratch / "litert-gpu.aar"
    if aar.is_file():
        version = direct_gpu_version(pom)
        command += ["--aar", aar, "--aar-version", version]
    print(f"Third-party notices log: {log_path}", flush=True)
    with log_path.open("x", encoding="utf-8") as log:
        status = subprocess.run(show(command), env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    if status:
        (built / third_party_licenses.NAME).unlink(missing_ok=True)
        print(f"NOTICES {args.tag}: {third_party_licenses.NAME} was NOT written (exit {status}, {log_path}); "
              "the build goes on, publishing will wait for a person", file=sys.stderr, flush=True)


def read_fixes(scripts=SCRIPTS):
    table = scripts / "litert_lm_build_fixes.tsv"
    fixes = {}
    for number, line in enumerate(table.read_text(encoding="utf-8").splitlines(), 1):
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        where = f"{table}:{number}"
        require(len(fields) == 3, f"{where}: expected tag, patch and reason")
        tag, patch, reason = fields
        path = (scripts / patch).resolve()
        require(TAG.fullmatch(tag) and reason.strip(), f"{where}: invalid tag or empty reason")
        require(path.is_relative_to((scripts / "patches").resolve()) and path.is_file()
                and path.suffix == ".patch", f"{where}: patch must exist below patches/")
        entries = fixes.setdefault(tag, [])
        require(all(fix.patch != path for fix in entries), f"{where}: duplicate patch for {tag}")
        entries.append(Fix(path, reason.strip()))
    return fixes


def direct_gpu_version(pom):
    root = ET.parse(pom).getroot()
    gpu = [dep for dep in root.findall("./{*}dependencies/{*}dependency")
           if dep.findtext("{*}groupId", "").strip() == "com.google.ai.edge.litert"
           and dep.findtext("{*}artifactId", "").strip() == "litert-gpu"]
    if not gpu:
        return None
    version = gpu[0].findtext("{*}version", "").strip()
    require(len(gpu) == 1 and re.fullmatch(MAVEN_VERSION, version),
            f"{pom}: expected one direct litert-gpu dependency with a concrete version")
    return version


def read_maven_versions(scripts=SCRIPTS):
    table = scripts / "litert_lm_maven_versions.tsv"
    versions = {}
    for number, line in enumerate(table.read_text(encoding="utf-8").splitlines(), 1):
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        where = f"{table}:{number}"
        require(len(fields) == 3, f"{where}: expected tag, Maven version and reason")
        tag, version, reason = fields
        require(TAG.fullmatch(tag) and re.fullmatch(MAVEN_VERSION, version) and reason.strip(),
                f"{where}: invalid tag, version or empty reason")
        require(tag not in versions, f"{where}: duplicate tag {tag}")
        versions[tag] = (version, reason.strip())
    return versions


def engine_version(tag):
    """The litertlm-android version on Google Maven whose GPU dependency this tag's -pregpu build takes."""
    return read_maven_versions().get(tag, (tag[1:], ""))[0]


def pom_url(tag):
    version = engine_version(tag)
    return f"{MAVEN}/litertlm/litertlm-android/{version}/litertlm-android-{version}.pom"


def aar_url(version):
    return f"{MAVEN}/litert/litert-gpu/{version}/litert-gpu-{version}.aar"


def gpu_pom_url(version):
    return aar_url(version).removesuffix(".aar") + ".pom"


def release_tag(label):
    return "android-litert-lm-" + label


def archive_root(label):
    return f"litert-lm-{label}-android-arm64"


def show(argv):
    command = [str(word) for word in argv]
    print("+", shlex.join(command), flush=True)
    return command


def run(argv, *, capture=False, env=None):
    command = show(argv)
    result = subprocess.run(command, text=True, env=env, stdout=subprocess.PIPE if capture else None)
    require(result.returncode == 0, f"{command[0]} exited {result.returncode}: {shlex.join(command)}")
    return result.stdout


def release_api_path(label):
    return f"repos/{REPO}/releases/tags/{release_tag(label)}"


def gh_lookup(label):
    return ["gh", "api", "--include", release_api_path(label)]


def release_exists(label):
    return github_release_exists(release_tag(label))


def github_release_exists(tag):
    lookup = ["gh", "api", "--include", f"repos/{REPO}/releases/tags/{tag}"]
    result = subprocess.run(show(lookup), env=GH_ENV, capture_output=True, text=True)
    status = re.match(r"HTTP/\S+ (\d{3})\b", result.stdout.lstrip())
    if result.returncode == 0 and status and status[1] == "200":
        return True
    if status and status[1] == "404":
        return False
    raise ReleaseError(f"could not check {tag}: "
                       f"{result.stderr.strip() or result.stdout.strip() or result.returncode}")


def release_command(label, out, target, *, not_latest=False):
    tag = label.removesuffix("-pregpu")
    gpu = label != tag
    title = f"LiteRT-LM {tag} Android arm64 binaries"
    if gpu:
        title += ", prebuilt GPU accelerator"
    latest = "false" if gpu or not_latest else "true"
    return ["gh", "release", "create", release_tag(label), "--repo", REPO, "--target", target,
            "--title", title, f"--latest={latest}",
            "--notes-file", out / f"body.{label}.md",
            out / (archive_root(label) + ".tar.gz"), *(out / name for name in LICENSES)]


def readback_release(label, work, *, existing_build=None):
    tag = release_tag(label)
    archive = work / (archive_root(label) + ".tar.gz")
    readback = Path(tempfile.mkdtemp(prefix=f"readback-{label}-", dir=work))
    run(["gh", "release", "download", tag, "--repo", REPO, "--dir", readback,
         "--pattern", archive.name], env=GH_ENV)
    downloaded = readback / archive.name
    notices = True
    if existing_build is not None:
        # A release made before the notices went inside has none; it still has to hold its binaries.
        notices = verified_tar(downloaded, archive_root(label), existing_build.sums, existing_build.manifest,
                               published=True)
        archive_check = "archive file list and SHA256SUMS"
    else:
        require(downloaded.is_file() and sha256_file(downloaded) == sha256_file(archive),
                f"{tag}: readback archive SHA-256 mismatch in {readback}")
        archive_check = "archive SHA-256"
    response = run(["gh", "api", release_api_path(label)], capture=True, env=GH_ENV)
    receipt = readback / "release.json"
    with receipt.open("x", encoding="utf-8") as stream:
        stream.write(response)
    try:
        metadata = json.loads(response)
    except ValueError as exc:
        raise ReleaseError(f"{tag}: invalid readback JSON in {receipt}") from exc
    require(isinstance(metadata, dict), f"{tag}: expected release metadata in {receipt}")
    expected_body = (work / f"body.{label}.md").read_bytes().decode("utf-8")
    require(metadata.get("body") == expected_body, f"{tag}: readback body differs; see {receipt}")
    assets = metadata.get("assets")
    require(isinstance(assets, list)
            and all(isinstance(asset, dict) and isinstance(asset.get("name"), str) for asset in assets),
            f"{tag}: readback assets differ; see {receipt}")
    names = sorted(asset["name"] for asset in assets)
    if existing_build is None or notices:
        differ = names != sorted((archive.name, *LICENSES))
    else:
        differ = (archive.name not in names or len(names) != len(set(names))
                  or not set(names) <= {archive.name, *LICENSES})
    require(not differ, f"{tag}: readback assets differ; see {receipt}")
    if not notices:
        print(f"{tag}: the published archive holds no licence files", flush=True)
    print(f"Readback verified {tag}: {archive_check}, body and asset names", flush=True)


def publish_releases(missing, work, target, *, not_latest=False, existing_builds=()):
    releases = [(build.label, build) for build in existing_builds]
    releases.extend((label, None) for label in reversed(missing))
    for label, existing_build in releases:
        if existing_build is None:
            run(release_command(label, work, target, not_latest=not_latest), env=GH_ENV)
        try:
            readback_release(label, work, existing_build=existing_build)
        except (ReleaseError, OSError, tarfile.TarError, EOFError, zlib.error) as exc:
            raise ReleaseError(f"{release_tag(label)} is already public and must be fixed or deleted before a rerun "
                               f"if its contents differ: {exc}") from exc


def tag_lookup(tag, remote=REMOTE):
    ref = f"refs/tags/{tag}"
    return ["git", "ls-remote", remote, ref, ref + "^{}"]


def resolve_tag(tag, remote=REMOTE, env=None):
    output = run(tag_lookup(tag, remote), capture=True, env=env)
    refs = dict((ref, sha) for sha, ref in (line.split() for line in output.splitlines()))
    ref = f"refs/tags/{tag}"
    commit = refs.get(ref + "^{}", refs.get(ref, ""))
    require(COMMIT.fullmatch(commit), f"{remote} has no commit for {tag}")
    print(f"{tag} resolves to {commit}", flush=True)
    return commit


def build_info(text):
    facts = {}
    for line in text.splitlines():
        key, delimiter, value = line.partition("=")
        require(delimiter and key and key not in facts, f"invalid BUILD_INFO line: {line!r}")
        facts[key] = value
    return facts


def checksums(text, expected=None):
    names = {}
    for line in text.splitlines():
        match = re.fullmatch(rf"({DIGEST}) [ *](\S+)", line)
        require(match is not None, f"invalid SHA256SUMS line: {line!r}")
        digest, name = match.groups()
        allowed = name in expected if expected is not None else name in TOOLS or LIBRARY.fullmatch(name)
        require(allowed and name not in names,
                f"unexpected or duplicate SHA256SUMS entry: {name!r}")
        names[name] = digest
    if expected is not None:
        require(names.keys() == set(expected), f"missing checksums for {set(expected) - names.keys()}")
    else:
        require(set(TOOLS) < names.keys(), "SHA256SUMS needs both tools and at least one library")
    return names


@dataclass(frozen=True)
class Build:
    directory: Path
    facts: dict
    manifest: bytes
    sums: dict

    @property
    def label(self):
        return self.facts["label"]


def read_build(directory, tag, label):
    files = [directory / name for name in ("BUILD_INFO", "SHA256SUMS")]
    require(all(path.is_file() and not path.is_symlink() for path in files),
            f"{directory}: BUILD_INFO and SHA256SUMS must be regular files")
    facts = build_info(files[0].read_text(encoding="utf-8"))
    require(facts.get("requested") == tag and facts.get("label") == label
            and COMMIT.fullmatch(facts.get("commit", "")),
            f"{directory}: BUILD_INFO does not identify {label} from {tag}")
    for field in ("describe", "bazelisk", "bazel", "ndk", "built"):
        require(facts.get(field), f"{directory}: BUILD_INFO is missing {field}")
    require(re.match(r"\d{4}-\d{2}-\d{2}T", facts["built"]),
            f"{directory}: expected UTC build time in BUILD_INFO")
    gpu = label.endswith("-pregpu")
    require(facts.get("gpu_accelerator") and (facts["gpu_accelerator"] == "prebuilt") == gpu,
            f"{directory}: BUILD_INFO has the wrong accelerator mode")
    if gpu:
        require(facts.get("gpu_sampler"), f"{directory}: BUILD_INFO is missing gpu_sampler")
    manifest = files[1].read_bytes()
    sums = checksums(manifest.decode("ascii"))
    require({p.name for p in directory.glob("*.so")} == sums.keys() - set(TOOLS),
            f"{directory}: shared libraries differ from SHA256SUMS")
    for name, digest in sums.items():
        path = directory / name
        require(path.is_file() and not path.is_symlink() and not is_lfs_pointer(path),
                f"{path}: expected a regular artifact, not an LFS pointer or symlink")
        require(sha256_file(path) == digest, f"{path}: SHA256SUMS mismatch")
    return Build(directory, facts, manifest, sums)


def count_word(count):
    words = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
    return words[count] if count < len(words) else str(count)


def require_maven_accelerator(names):
    for name in names:
        if re.fullmatch(r"libLiteRt.*Accelerator\.so", name):
            raise ReleaseError(f"The tag ships {name}; this script only supports a GPU accelerator from Google Maven.")


def accelerator_provenance(facts, sums, tag):
    source = facts.get("gpu_accelerator_file", "")
    if (name := source.partition(" ")[0]) != MAVEN_GPU:
        require_maven_accelerator((name,))
    match = re.fullmatch(rf"({re.escape(MAVEN_GPU)}) sha256 ({DIGEST}) \((.+)\)", source)
    require(match is not None, "BUILD_INFO: missing or unknown GPU accelerator provenance")
    name, digest, origin = match.groups()
    require(sums.get(name) == digest, f"BUILD_INFO digest for {name} differs from SHA256SUMS")
    url = re.fullmatch(rf"{re.escape(pom_url(tag))} -> ({re.escape(MAVEN)}/litert/litert-gpu/"
                       rf"({MAVEN_VERSION})/litert-gpu-\2\.aar) sha256 {DIGEST}, {AAR_MEMBER}", origin)
    coordinate = re.fullmatch(rf"com\.google\.ai\.edge\.litert:litert-gpu:({MAVEN_VERSION}) "
                              rf"\(Google Maven; AAR sha256 {DIGEST}\), its {AAR_MEMBER}: "
                              rf"the GPU accelerator that com\.google\.ai\.edge\.litertlm:"
                              rf"litertlm-android:{re.escape(engine_version(tag))} depends on", origin)
    require(url or coordinate, f"BUILD_INFO: unrecognized Maven provenance for {tag}")
    return name, url[2] if url else coordinate[1]


def release_template(name):
    return (SCRIPTS / "release_templates" / f"{name}.md").read_text(encoding="utf-8")


def dashboard_gpu_build():
    matrix = BENCH / DASHBOARD_MATRIX
    builds = set()
    for number, line in enumerate(matrix.read_text(encoding="utf-8").splitlines(), 1):
        fields = line.split("#", 1)[0].split()
        options = fields[4:]
        if fields[:2] == ["android", "litert-lm"] and "backend=gpu" in options:
            row = [field.partition("=")[2] for field in options if field.startswith("engine-build=")]
            require(len(row) == 1 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", row[0]),
                    f"{matrix}:{number}: expected one engine-build on the active GPU row")
            builds.add(row[0])
    require(len(builds) == 1, f"{matrix}: active GPU rows must select one engine-build, found {sorted(builds)}")
    return builds.pop()


def render_body(tag, cpu_sums, facts, sums, fixes, device_note=CHECKED):
    require_maven_accelerator(cpu_sums)
    label = facts["label"]
    gpu = label != tag
    lib_count = len(cpu_sums) - len(TOOLS)
    values = dict(facts, tag=tag, upstream=f"{UPSTREAM}/releases/tag/{tag}",
                  release_url=f"https://github.com/{REPO}/releases/tag",
                  archive_root=archive_root(label), file_count=count_word(len(sums)),
                  built=facts["built"][:10], device_note=device_note,
                  library_count=("one prebuilt `.so` file" if lib_count == 1
                                 else f"{count_word(lib_count)} prebuilt `.so` files"),
                  fix_suffix="")
    if fixes:
        if len(fixes) == 1 and fixes[0].patch.name == Path(ML_DRIFT_FIX).name:
            values["fix_suffix"] = ", after the one-line change to the tag's `WORKSPACE` below"
        else:
            values["fix_suffix"] = ", after applying the build fixes below"
    if gpu:
        name, version = accelerator_provenance(facts, sums, tag)
        dashboard_build = dashboard_gpu_build()
        values["dashboard_gpu_build"] = dashboard_build
        values["dashboard_build_note"] = (release_template("dashboard-other-build").rstrip("\n")
                                          if dashboard_build != label else "")
        values["accelerator_paragraph"] = Template(release_template("maven-accelerator")).substitute(
            aar_member=AAR_MEMBER, gpu_version=version, engine_version=engine_version(tag)).rstrip("\n")
        if reason := read_maven_versions().get(tag, ("", ""))[1]:
            values["accelerator_paragraph"] += " " + reason
        values["accelerator_name"] = name
        values["license_sentence"] = release_template("maven-license").rstrip("\n")
    kind = "pregpu" if gpu else "cpu"
    body = Template(release_template(kind)).substitute(values)
    if fixes:
        body += "\n" + release_template("build-fixes")
        for fix in fixes:
            if len(fixes) > 1 or fix.patch.name != Path(ML_DRIFT_FIX).name:
                body += f"\n{fix.reason}\n"
            body += "\n```diff\n" + fix.patch.read_text(encoding="utf-8").rstrip("\n") + "\n```\n"
    return body


def verified_tar(path, top, sums, manifest, licenses=None, *, published=False):
    """Check an archive's members. LICENSES: {name: bytes} that have to be inside. PUBLISHED: an archive
    already on GitHub, which holds all the licence files or (the older form) none; their bytes are not
    compared. Returns whether the licence files are inside."""
    expected = {f"{top}/{name}": digest for name, digest in sums.items()}
    manifest_path = f"{top}/SHA256SUMS"
    wanted = LICENSES if published else (licenses or ())
    notice_paths = {f"{top}/{name}": name for name in wanted}
    remaining = {top, manifest_path, *expected, *notice_paths}
    with tarfile.open(path, "r|gz") as tar:
        for member in tar:
            name = member.name
            require(name in remaining, f"{path}: unexpected or duplicate archive member {name}")
            remaining.remove(name)
            require((member.uid, member.gid, member.uname, member.gname) == (0, 0, "root", "wheel")
                    and not member.pax_headers, f"{path}: unexpected tar metadata for {name}")
            if name == top:
                require(member.isdir(), f"{path}: archive root must be a directory")
                continue
            require(member.isfile(), f"{path}: archive member {name} must be a file")
            with tar.extractfile(member) as stream:
                if name == manifest_path:
                    require(stream.read() == manifest, f"{path}: archived SHA256SUMS differs from source")
                    continue
                if name in notice_paths:
                    data = stream.read()
                    require(data if published else data == licenses[notice_paths[name]],
                            f"{path}: licence file {name} differs from android/scripts/release_licenses")
                    continue
                hashed = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1 << 20), b""):
                    hashed.update(chunk)
                require(hashed.hexdigest() == expected[name], f"{path}: checksum mismatch for {name}")
        if published and remaining == set(notice_paths):
            return False
        require(not remaining, f"{path}: missing archive members {sorted(remaining)}")
    return bool(notice_paths)


def pack(build, out, licenses):
    top = archive_root(build.label)
    path = out / f"{top}.tar.gz"

    def normalized_owner(info):
        info.uid = info.gid = 0
        info.uname, info.gname = "root", "wheel"
        return info

    # USTAR stores the files and their modes without macOS metadata or xattrs.
    with tarfile.open(path, "x:gz", format=tarfile.USTAR_FORMAT, compresslevel=6) as tar:
        directory = tarfile.TarInfo(top)
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        tar.addfile(normalized_owner(directory))
        for name in (*build.sums, "SHA256SUMS"):
            tar.add(build.directory / name, f"{top}/{name}", recursive=False, filter=normalized_owner)
        for name in licenses:
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size, info.mode = len(licenses[name]), 0o644
            tar.addfile(normalized_owner(info), io.BytesIO(licenses[name]))
    verified_tar(path, top, build.sums, build.manifest, licenses)
    return path


def report_archive(path, build, licenses):
    print(f"{path.name}: {len(build.sums)} verified artifacts + SHA256SUMS + licence files", flush=True)
    for name in (*build.sums, "SHA256SUMS", *licenses):
        print(f"  {archive_root(build.label)}/{name}", flush=True)


def pin_command(label, directory, pins, tag, describe, note):
    command = [sys.executable, BENCH / PIN_HELPER, label, directory, "--pins", pins,
               "--requested", tag, "--observed", describe, "--note", note, "--replace"]
    if label != tag:
        command.extend(["--engine-version", tag])
    return command


def same_output(staged, destination):
    if destination.exists() or destination.is_symlink():
        require(destination.is_file() and not destination.is_symlink()
                and filecmp.cmp(staged, destination, shallow=False),
                f"{destination} already exists with different bytes or is not a regular file; use a new work directory")
        return True
    return False


def package(args, builds, fixes, device_notes, publishing=False):
    cpu = builds[0]
    licenses = read_licenses(args.tag, cpu.directory)
    holds = notice_holds(args.tag, licenses, builds, publish_args=args if publishing else None)
    if holds:
        words = "; ".join(holds)
        if publishing:
            note_held(args.tag, f"waits: publishing needs a person: {words}")
            raise NoticesHeld(f"NOTICES {args.tag}: publishing waits for a person: {words}. Read the file, commit it "
                              f"as android/scripts/release_licenses/{args.tag}/{third_party_licenses.NAME} (the "
                              "build's own copy stands in its build folder) and publish again.")
        print(f"NOTICES {args.tag}: publishing would wait for a person: {words}", file=sys.stderr, flush=True)
    with tempfile.TemporaryDirectory(prefix="package-", dir=args.work_dir) as temp:
        staging = Path(temp)
        pins = staging / PINS.name
        shutil.copyfile(BENCH / PINS, pins)
        for build in builds:
            facts = build.facts
            label = build.label
            note = f"{BUILDER} at {label} (bazel source build, {facts['built'][:10]}; commit {facts['commit']})"
            if label != args.tag:
                note += f"; GPU accelerator: {facts['gpu_accelerator_file']}; top-k sampler: {facts['gpu_sampler']}"
            for fix in fixes:
                note += f"; {fix.reason}"
            run(pin_command(label, build.directory, pins, args.tag, facts["describe"], note))
            body = render_body(args.tag, cpu.sums, facts, build.sums, fixes, device_notes[label])
            (staging / f"body.{label}.md").write_bytes(body.encode("utf-8"))
            top = archive_root(label)
            archive = args.work_dir / f"{top}.tar.gz"
            require(not archive.is_symlink() and (not archive.exists() or archive.is_file()),
                    f"{archive}: expected a regular archive")
            if archive.exists():
                verified_tar(archive, top, build.sums, build.manifest, licenses)
                print(f"Using verified {archive.name} ({sha256_file(archive)}, {archive.stat().st_size} bytes)",
                      flush=True)
            else:
                archive = pack(build, staging, licenses)
            report_archive(archive, build, licenses)
        for name, data in licenses.items():
            (staging / name).write_bytes(data)
        pending = [(path, args.work_dir / path.name) for path in sorted(staging.iterdir())
                   if not same_output(path, args.work_dir / path.name)]
        for path, destination in pending:
            print(f"{sha256_file(path)}  {path.name} ({path.stat().st_size} bytes)", flush=True)
            try:
                os.link(path, destination)
            except FileExistsError:
                same_output(path, destination)


def git(source, *args):
    return ["git", "-C", source, *args]


def verify_release_pins(text, source, builds):
    registry = json.loads(text)
    pins = registry.get("litert-lm") if isinstance(registry, dict) else None
    require(isinstance(pins, dict), f"{source}: missing LiteRT-LM pins; commit and push both pin entries first")
    for build in builds:
        require(build.label in pins, f"{source}: missing pin entry for {build.label}; commit and push both pin entries first")
        entry = pins[build.label]
        libraries = {name: digest for name, digest in build.sums.items() if name not in TOOLS}
        require(isinstance(entry, dict) and entry.get("so_files") == libraries
                and all(entry.get(f"{tool}_sha256") == build.sums[tool] for tool in TOOLS),
                f"{source}: pins for {build.label} differ from SHA256SUMS; commit and push both pin entries first")
        if build.label.endswith("-pregpu"):
            tag = build.label.removesuffix("-pregpu")
            require(entry.get("engine_version") == tag,
                    f"{source}: pin engine_version for {build.label} must equal {tag}; commit and push both pin entries first")


def publish_target(builds):
    head = run(git(BENCH, "rev-parse", "HEAD"), capture=True).strip()
    require(COMMIT.fullmatch(head), "bench HEAD is not a full commit SHA")
    verify_release_pins((BENCH / PINS).read_text(encoding="utf-8"), PINS, builds)
    committed = f"{head}:{PINS}"
    verify_release_pins(run(git(BENCH, "show", committed), capture=True), committed, builds)
    origin_main = "refs/remotes/origin/main"
    try:
        run(git(BENCH, "merge-base", "--is-ancestor", head, origin_main))
    except ReleaseError as exc:
        try:
            run(git(BENCH, "rev-parse", "--verify", "--quiet", origin_main), capture=True)
        except ReleaseError as ref_error:
            raise ReleaseError("origin/main not found; run git fetch first") from ref_error
        raise ReleaseError(f"bench HEAD {head} must be an ancestor of local origin/main; commit and push both pins first; "
                           "if the pins are pushed, run git fetch first") from exc
    return head


def clone_command(tag, source, remote=REMOTE):
    return ["git", "clone", "--depth", "1", "--branch", tag, remote, source]


def lfs_commands(source):
    return [git(source, "lfs", "install", "--local", "--skip-repo"),
            git(source, "lfs", "pull", "--include=prebuilt/android_arm64/*", "--exclude=")]


def verify_checkout(source, commit, env, remote=REMOTE):
    require(run(git(source, "rev-parse", "HEAD"), capture=True, env=env).strip() == commit,
            f"{source}: HEAD differs from the resolved tag commit {commit}")
    require(run(git(source, "remote", "get-url", "origin"), capture=True, env=env).strip() == remote,
            f"{source}: origin is not {remote}")
    require(not run(git(source, "status", "--porcelain", "--untracked-files=all"), capture=True, env=env),
            f"{source}: worktree is not clean")


@contextmanager
def patched_checkout(source, commit, fixes, env):
    attempted = []
    build_error = None
    try:
        for fix in fixes:
            run(git(source, "apply", "--check", fix.patch), env=env)
            attempted.append(fix.patch)
            run(git(source, "apply", fix.patch), env=env)
        yield
    except BaseException as exc:
        build_error = exc
        raise
    finally:
        try:
            for patch in reversed(attempted):
                # An interrupted git apply can exit before touching the checkout.
                reverse = git(source, "apply", "--reverse", patch)
                check = subprocess.run(show([*reverse, "--check"]), env=env, capture_output=True)
                if check.returncode == 0:
                    run(reverse, env=env)
            verify_checkout(source, commit, env)
        except (ReleaseError, OSError):
            if build_error is not None:
                print(f"Build failed before checkout cleanup: {build_error}", file=sys.stderr, flush=True)
            raise


def download_command(url, destination):
    return ["curl", "--fail", "--location", "--silent", "--show-error", url, "--output", destination]


def gpu_environment(tag, source, scratch, env):
    require_maven_accelerator(path.name for path in (source / "prebuilt/android_arm64").glob("*.so"))
    settings = {"LITERTLM_GPU_ACCELERATOR": "prebuilt"}
    pom = scratch / "litertlm-android.pom"
    aar = scratch / "litert-gpu.aar"
    run(download_command(pom_url(tag), pom), env=env)
    version = direct_gpu_version(pom)
    require(version, f"{pom}: no direct litert-gpu dependency")
    gpu_pom = scratch / f"litert-gpu-{version}.pom"
    run(download_command(gpu_pom_url(version), gpu_pom), env=env)
    licenses = ET.parse(gpu_pom).getroot().findall("./{*}licenses/{*}license/{*}name")
    require(any("apache" in (license_name.text or "").casefold() for license_name in licenses),
            f"{gpu_pom}: the GPU accelerator POM must name an Apache license")
    url = aar_url(version)
    run(download_command(url, aar), env=env)
    lib = scratch / MAVEN_GPU
    with zipfile.ZipFile(aar) as archive:
        matches = [item for item in archive.infolist() if item.filename == AAR_MEMBER]
        require(len(matches) == 1 and matches[0].file_size > 0, f"{aar}: expected one nonempty {AAR_MEMBER}")
        with archive.open(matches[0]) as entry, lib.open("xb") as output:
            shutil.copyfileobj(entry, output)
    settings["LITERTLM_GPU_ACCELERATOR_SO"] = str(lib)
    settings["LITERTLM_GPU_ACCELERATOR_SOURCE"] = (
        f"{pom_url(tag)} -> {url} sha256 {sha256_file(aar)}, {AAR_MEMBER}")
    return settings


def ndk_home(explicit):
    value = explicit or os.environ.get("ANDROID_NDK_HOME")
    if value:
        ndk = Path(value).expanduser().resolve()
    else:
        versions = [p for p in (Path.home() / "Library/Android/sdk/ndk").glob("*")
                    if p.is_dir() and re.fullmatch(r"\d+(?:\.\d+)+", p.name)]
        require(versions, "set ANDROID_NDK_HOME or give --ndk")
        ndk = max(versions, key=lambda path: tuple(map(int, path.name.split("."))))
    require(ndk.is_dir(), f"NDK directory does not exist: {ndk}")
    return ndk


def build_environment(args, scratch, ndk):
    real_bazelisk = shutil.which("bazelisk")
    require(real_bazelisk, "bazelisk is required to build")
    scratch_dirs = {name: scratch / name for name in ("bin", "home", "tmp", "xdg", "bazelisk")}
    for path in (*scratch_dirs.values(), args.output_base, args.output_user_root):
        path.mkdir(parents=True, exist_ok=True)
    wrapper = scratch_dirs["bin"] / "bazelisk"
    prefix = shlex.join([real_bazelisk, "--batch", f"--output_base={args.output_base}",
                         f"--output_user_root={args.output_user_root}"])
    wrapper.write_text(f'#!/bin/bash\nset -eu\nif [[ ${{1:-}} == --batch ]]; then shift; fi\n'
                       f'exec {prefix} "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    env = {key: os.environ[key] for key in ("LANG", "LC_ALL", "DEVELOPER_DIR", "USER", "LOGNAME")
           if key in os.environ}
    path = os.environ.get("PATH") or os.defpath
    env.update(PATH=f"{scratch_dirs['bin']}{os.pathsep}{path}",
               HOME=str(scratch_dirs["home"]), TMPDIR=str(scratch_dirs["tmp"]),
               XDG_CACHE_HOME=str(scratch_dirs["xdg"]), BAZELISK_HOME=str(scratch_dirs["bazelisk"]),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               PYTHONDONTWRITEBYTECODE="1", ANDROID_NDK_HOME=str(ndk),
               LITERTLM_TAG=args.tag, LITERTLM_SRC=str(args.source_dir), LITERTLM_BAZEL_BATCH="1")
    if args.jobs:
        env["LITERTLM_BAZEL_JOBS"] = str(args.jobs)
    return env


def invoke_builder(bench, env, log_path, fixes):
    print(f"Build log: {log_path}", flush=True)
    command = show(["bash", bench / BUILDER])
    with log_path.open("x", encoding="utf-8") as log, subprocess.Popen(
        command, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
    ) as builder:
        try:
            status = builder.wait()
        except KeyboardInterrupt:
            while True:
                try:
                    with suppress(ProcessLookupError):
                        os.killpg(builder.pid, signal.SIGINT)
                    builder.wait()
                    break
                except KeyboardInterrupt:
                    continue
            raise
    try:
        require(status == 0, f"builder exited {status}; see {log_path}")
    except ReleaseError as exc:
        log_text = log_path.read_text(encoding="utf-8", errors="replace").lower()
        if not fixes and all(word in log_text for word in ("flatc", "ml_drift", "gl_inference_context", "include")):
            raise ReleaseError(f"{exc}. The ml_drift GL flatc include failure matches the listed fix "
                               f"{ML_DRIFT_FIX} (v0.20.1); review litert_lm_build_fixes.tsv for this tag.") from exc
        raise


def read_pair(root, tag, commit=None):
    builds = [read_build(root / label, tag, label) for label in (tag, tag + "-pregpu")]
    cpu, gpu = builds
    commits = {build.facts["commit"] for build in builds}
    require(len(commits) == 1 and (commit is None or commits == {commit}),
            "BUILD_INFO commits differ between labels or from the resolved tag")
    require_maven_accelerator(cpu.sums)
    name, _ = accelerator_provenance(gpu.facts, gpu.sums, tag)
    shared = {key for key in cpu.sums if key not in TOOLS}
    require(shared | {name} == gpu.sums.keys() - set(TOOLS) and
            all(cpu.sums[key] == gpu.sums[key] for key in shared),
            "CPU and pregpu shared libraries differ beyond the selected accelerator")
    return builds


def check_elf(builds, reader, env):
    for build in builds:
        for name in build.sums:
            path = build.directory / name
            header = run([reader, "--file-header", "--dynamic-table", path], capture=True, env=env)
            require(re.search(r"Class:\s+ELF64\b", header) and re.search(r"Machine:\s+AArch64\b", header),
                    f"{path}: expected an AArch64 ELF64 file")
            print(header, end="", flush=True)


def build_pair(args, commit, fixes):
    source = args.source_dir
    finished = args.work_dir / "build"
    require(not finished.exists() and not finished.is_symlink(),
            f"{finished} already exists; resume with --from-built {finished}/android/bin")
    ndk = ndk_home(args.ndk)
    readers = [p for p in ndk.glob("toolchains/llvm/prebuilt/*/bin/llvm-readelf") if os.access(p, os.X_OK)]
    require(len(readers) == 1, f"{ndk}: expected one executable llvm-readelf")
    with tempfile.TemporaryDirectory(prefix="build-", dir=args.work_dir) as temp:
        scratch = Path(temp)
        bench = scratch / "bench"
        for relative in (BUILDER, PIN_HELPER, PINS):
            dest = bench / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(BENCH / relative, dest)
        env = build_environment(args, scratch, ndk)
        if not source.exists():
            source.parent.mkdir(parents=True, exist_ok=True)
            run(clone_command(args.tag, source), env={**env, "GIT_LFS_SKIP_SMUDGE": "1"})
        require((source / ".git").is_dir() and not (source / ".git").is_symlink(),
                f"{source}: expected a standalone LiteRT-LM clone")
        verify_checkout(source, commit, env)
        for command in lfs_commands(source):
            run(command, env=env)
        verify_checkout(source, commit, env)
        require_maven_accelerator(path.name for path in (source / "prebuilt/android_arm64").glob("*.so"))
        logs = Path(tempfile.mkdtemp(prefix="build-logs-", dir=args.work_dir))
        with patched_checkout(source, commit, fixes, env):
            invoke_builder(bench, env, logs / f"build.{args.tag}.log", fixes)
            gpu_env = {**env, **gpu_environment(args.tag, source, scratch, env)}
            # between the two builds: the checkout and the outputs are the standard build's
            write_notices(args, source, scratch, ndk, bench / "android/bin" / args.tag, env,
                          logs / f"notices.{args.tag}.log")
            invoke_builder(bench, gpu_env, logs / f"build.{args.tag}-pregpu.log", fixes)
        builds = read_pair(bench / "android/bin", args.tag, commit)
        check_elf(builds, readers[0], env)
        bench.rename(finished)
    return finished / "android/bin"


def dry_run(args, fixes, labels):
    source = args.source_dir
    for label in labels:
        show(gh_lookup(label))
    print("If both releases exist, stop before resolving or building the tag.")
    show(tag_lookup(args.tag))
    print("Create the work/cache directories, a scratch bench copy, and a bazelisk wrapper under the work directory.")
    print("If the source clone is absent:")
    show(["env", "GIT_LFS_SKIP_SMUDGE=1", *clone_command(args.tag, source)])
    checkout_checks = (("rev-parse", "HEAD"), ("remote", "get-url", "origin"),
                       ("status", "--porcelain", "--untracked-files=all"))
    for command in checkout_checks:
        show(git(source, *command))
    for command in lfs_commands(source):
        show(command)
    for command in checkout_checks:
        show(git(source, *command))
    print(f"Stop if the checkout ships a GPU accelerator such as {NATIVE_GPU}.")
    for fix in fixes:
        print(f"Build fix for {args.tag}: {fix.reason}")
        show(git(source, "apply", "--check", fix.patch))
        show(git(source, "apply", fix.patch))
    if not fixes:
        print(f"No listed build fixes for {args.tag}.")
    ndk = args.ndk or os.environ.get("ANDROID_NDK_HOME", "<Android NDK path>")
    bench = args.work_dir / "<scratch>/bench"
    build_vars = ["env", f"LITERTLM_TAG={args.tag}", f"LITERTLM_SRC={source}",
                  "LITERTLM_BAZEL_BATCH=1", f"ANDROID_NDK_HOME={ndk}"]
    startup = ["bazelisk", "--batch", f"--output_base={args.output_base}",
               f"--output_user_root={args.output_user_root}"]
    jobs = []
    if args.jobs:
        build_vars.append(f"LITERTLM_BAZEL_JOBS={args.jobs}")
        jobs.append(f"--jobs={args.jobs}")

    def build_commands(settings):
        show([*build_vars, *settings, "bash", bench / BUILDER])
        print("  The helper runs these Bazel commands through the wrapper:")
        show([*startup, "build", "--config=android_arm64", "--enable_platform_specific_config",
              "--copt=-ULITERT_DISABLE_OPENCL_SUPPORT", *jobs,
              "//runtime/engine:litert_lm_main", "//runtime/engine:litert_lm_advanced_main"])
        show([*startup, "version"])
        print("  The helper copies the tools and libraries, writes SHA256SUMS and BUILD_INFO, and records the pin.")

    build_commands([])
    print("Resolve the single direct litert-gpu dependency from the POM:")
    show(download_command(pom_url(args.tag), args.work_dir / "<scratch>/litertlm-android.pom"))
    show(download_command(gpu_pom_url("<POM version>"), args.work_dir / "<scratch>/litert-gpu-<POM version>.pom"))
    print("Require an Apache license in the accelerator POM.")
    show(download_command(aar_url("<POM version>"), args.work_dir / "<scratch>/litert-gpu.aar"))
    print(f"Extract {AAR_MEMBER} and record the POM URL, the AAR URL and SHA-256, and the ZIP member.")
    print("The pregpu command also has:")
    show(["env", f"LITERTLM_GPU_ACCELERATOR_SO={args.work_dir / '<scratch>' / MAVEN_GPU}",
          "LITERTLM_GPU_ACCELERATOR_SOURCE=<POM URL -> AAR URL sha256 AAR digest, ZIP member>"])
    build_commands(["LITERTLM_GPU_ACCELERATOR=prebuilt"])
    for fix in reversed(fixes):
        show(git(source, "apply", "--reverse", fix.patch, "--check"))
        show(git(source, "apply", "--reverse", fix.patch))
    for command in checkout_checks:
        show(git(source, *command))
    for label in labels:
        show(["<NDK llvm-readelf>", "--file-header", "--dynamic-table", f"<each {label} artifact>"])
        show(pin_command(label, args.work_dir / "build/android/bin" / label, args.work_dir / PINS.name,
                         args.tag, "<BUILD_INFO describe>", "<BUILD_INFO and fixes>"))
        print(f"Verify {label}/SHA256SUMS, pack and verify {archive_root(label)}.tar.gz, "
              f"and render body.{label}.md.")
    print(f"Check each artifact against release_licenses/{args.tag}/{third_party_licenses.NAME}; "
          "pack the three license files inside each archive and copy them beside it.")
    for label in reversed(labels):
        show(release_command(label, args.work_dir, "<verified bench HEAD>", not_latest=args.not_latest))
    print("Dry run: zero commands executed and zero files written.")


def checked_note(path):
    note = path.read_text(encoding="utf-8").strip()
    require(note and CHECKED not in note, f"{path}: device note is empty or still holds {CHECKED}")
    return note


@contextmanager
def work_lock(work):
    work.mkdir(parents=True, exist_ok=True)
    def open_lock(path, flags):
        return os.open(path, flags | os.O_NOFOLLOW, 0o600)

    with open(work / ".release.lock", "a", opener=open_lock) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ReleaseError(f"another invocation is preparing releases in {work}") from exc
        yield


def interrupted(signum, _frame):
    raise KeyboardInterrupt(f"signal {signum}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="upstream LiteRT-LM tag (vMAJOR.MINOR.PATCH)")
    parser.add_argument("--work-dir", required=True, type=Path, help="directory for the licenses, archives, notes, "
                        "and staged engine-pins.json; also the base for scratch build paths")
    parser.add_argument("--source-dir", type=Path, help="standalone tag clone (default: WORK/LiteRT-LM-TAG)")
    parser.add_argument("--output-base", type=Path, help="Bazel output base (default: WORK/cache/bazel_TAG.noindex)")
    parser.add_argument("--output-user-root", type=Path, help="Bazel output user root (default: "
                        "WORK/cache/bazel_root.noindex)")
    parser.add_argument("--ndk", type=Path, help="NDK directory (default: ANDROID_NDK_HOME or installed SDK)")
    parser.add_argument("--jobs", type=int, help="Bazel jobs")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="print the plan without running any commands")
    modes.add_argument("--from-built", type=Path, metavar="DIR", help="read DIR/TAG and DIR/TAG-pregpu; "
                       "prepare offline unless --publish is given")
    parser.add_argument("--publish", action="store_true", help="verify existing GitHub releases and create any missing ones")
    parser.add_argument("--notices-read", metavar="SHA256", help="digest of the notices file whose difference has been read")
    parser.add_argument("--not-latest", action="store_true", help="keep both releases from being marked Latest")
    parser.add_argument("--device-note-dir", type=Path, help="directory with checked TAG.md and TAG-pregpu.md")
    parser.add_argument("--replay-device-notes", action="store_true", help="offline from-built only: render checked "
                        "historical bodies using the recorded per-label notes")
    args = parser.parse_args(argv)
    if not TAG.fullmatch(args.tag):
        parser.error("expected a LiteRT-LM tag of the form vMAJOR.MINOR.PATCH")
    if args.jobs is not None and args.jobs < 1:
        parser.error("--jobs must be positive")
    if args.notices_read is not None and not args.publish:
        parser.error("--notices-read requires --publish")
    if args.publish and not args.from_built:
        parser.error("--publish requires --from-built")
    if args.publish and not args.device_note_dir:
        parser.error("--publish requires --device-note-dir")
    if args.replay_device_notes and (not args.from_built or args.publish or args.device_note_dir):
        parser.error("--replay-device-notes requires offline --from-built without --device-note-dir")
    args.work_dir = args.work_dir.resolve()
    if args.work_dir.is_relative_to(BENCH):
        parser.error("--work-dir must be outside the bench checkout")
    args.source_dir = (args.source_dir or args.work_dir / f"LiteRT-LM-{args.tag}").resolve()
    args.output_base = (args.output_base or args.work_dir / "cache" / f"bazel_{args.tag}.noindex").resolve()
    args.output_user_root = (args.output_user_root or args.work_dir / "cache/bazel_root.noindex").resolve()
    labels = (args.tag, args.tag + "-pregpu")
    try:
        note_dir = SCRIPTS / "release_notes" if args.replay_device_notes else args.device_note_dir
        device_notes = {label: checked_note(note_dir / f"{label}.md") if note_dir else CHECKED for label in labels}
        fixes = read_fixes().get(args.tag, ())
        if args.dry_run:
            dry_run(args, fixes, labels)
            return 0
        missing = list(labels)
        commit = None
        if not args.from_built or args.publish:
            missing = [label for label in labels if not release_exists(label)]
            if not missing and not args.publish:
                print(f"Both Android releases for {args.tag} already exist on {REPO}.")
                return 0
            commit = resolve_tag(args.tag)
        with work_lock(args.work_dir):
            root = args.from_built.resolve() if args.from_built else build_pair(args, commit, fixes)
            builds = read_pair(root, args.tag, commit)
            target = publish_target(builds) if args.publish else "<verified bench HEAD>"
            package(args, builds, fixes, device_notes, publishing=args.publish and bool(missing))
            if args.publish:
                existing = [build for build in builds if build.label not in missing]
                publish_releases(missing, args.work_dir, target, not_latest=args.not_latest, existing_builds=existing)
            else:
                for label in reversed(missing):
                    show(release_command(label, args.work_dir, target, not_latest=args.not_latest))
    except NoticesHeld as exc:
        print(f"release_litert_lm_android: {exc}", file=sys.stderr)
        return exc.code
    except (ReleaseError, OSError, ValueError, ET.ParseError, tarfile.TarError, zipfile.BadZipFile) as exc:
        print(f"release_litert_lm_android: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("release_litert_lm_android: interrupted", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    for signum in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(signum, interrupted)
    sys.exit(main())

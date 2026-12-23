"""File and Mach-O checks shared by the Apple yardstick release scripts."""
import gzip
import hashlib
import json
import mmap
import os
from pathlib import Path, PurePosixPath
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile


XCODE_SWIFT_RPATH = re.compile(r"/(?:private/var/select/developer_dir|var/db/xcode_select_link)/Toolchains/"
                               r"XcodeDefault\.xctoolchain/usr/lib/swift-[0-9.]+/macosx")
LLAMA_BUNDLE_IMAGE = Path("Frameworks/llama.framework/Versions/Current/llama")
BUNDLE_KEYS = {
    "build_mode", "deviations", "bench_repo", "bench_commit", "llama_tag", "litertlm",
    "swift_conditions", "engine_pins", "macos", "xcode", "yardstick_version",
}
ENGINES = {"llama.cpp", "litert-lm", "mlx-swift", "core-ai"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read_json(path):
    return json.loads(path.read_text())


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def digest(path):
    with path.open("rb") as stream:
        result = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
        return result.hexdigest()


def tool(*argv):
    return subprocess.check_output(argv, text=True)


def inside(root, *paths):
    root = Path(root).resolve()
    for path in map(Path, paths):
        require(path.resolve().is_relative_to(root), f"Path escapes {root}: {path}")


NOTICES = "LICENSES.txt"


def notice_entries(text):
    """[(name, version, has a licence text)] of a notice file: each entry is a name line, then
    "Version or revision: ...", "License: ..." and one or more "--- FILE ---" blocks. An entry without a
    block has its text when it says that the text is "reproduced in the preceding NAME section" and it is."""
    lines = text.split("\n")
    starts = [index - 1 for index, line in enumerate(lines)
              if index and line.startswith("Version or revision: ")]
    entries = []
    for start, end in zip(starts, starts[1:] + [len(lines)]):
        block = lines[start:end]
        marks = [index for index, line in enumerate(block) if re.fullmatch(r"--- .+ ---", line)]
        body = marks and any(line.strip() for line in block[marks[0] + 1:]
                             if not re.fullmatch(r"--- .+ ---", line))
        above = re.search(r"reproduced in the preceding (.+?) section", " ".join(" ".join(block[3:]).split()))
        body = body or (not marks and above and any(has and name.startswith(above[1]) for name, _, has in entries))
        entries.append((block[0].strip(), block[1].partition(": ")[2].strip(), bool(body)))
    return entries


def add_notices(source, bundle, *required):
    """Copy the notice file into the bundle. REQUIRED: "name=version" entries it has to hold."""
    source = Path(source)
    require(source.is_file() and not source.is_symlink(), f"No notice file at {source}. BENCH_RELEASE_LICENSES names it; "
            "\"later\" packs a bundle that does not go out")
    entries = notice_entries(source.read_text(encoding="utf-8"))
    require(entries, f"{source.name}: no entry with a \"Version or revision:\" line")
    empty = [name for name, _, body in entries if not body]
    require(not empty, f"{source.name}: entries without a licence text: {', '.join(empty)}")
    for item in required:
        name, _, version = item.partition("=")
        found = [value for entry, value, _ in entries if entry == name]
        require(found, f"{source.name}: no entry named {name}")
        require(any(value == version or value.startswith(version + " ") for value in found),
                f"{source.name}: {name} is listed at {', '.join(found)}, this release holds {version}")
    shutil.copyfile(source, Path(bundle) / NOTICES)
    print(f"{NOTICES}: {len(entries)} entries, SHA-256 {digest(source)}")


def resolution(resolved, version, core_rev, lm_rev, packages, locked, mode=""):
    pins = read_json(Path(resolved))["pins"]
    original = read_json(Path(locked))["pins"]
    if mode == "--extend-lock":
        require(all(pin in pins for pin in original), "An existing release pin changed or disappeared.")
        for pin in pins:
            if pin not in original:
                print(f"Added {pin['identity']} {pin['state']}")
    else:
        require(pins == original, "The staged SwiftPM graph differs from the committed release pins.")
    observed = {pin["identity"]: pin["state"] for pin in pins}
    for name, rev, tag in [("mlx-swift", core_rev, version), ("mlx-swift-lm", lm_rev, None)]:
        pin = observed[name]
        require(pin["revision"] == rev and (tag is None or pin.get("version") == tag),
                f"Unexpected {name} resolution: {pin}")
    check_resolved_checkouts(pins, packages)
    print(f"Verified {len(pins)} SwiftPM checkout revisions against {resolved}")


def check_resolved_checkouts(pins, packages):
    observed = {pin["identity"]: pin["state"] for pin in pins}
    for identity, state in sorted(observed.items()):
        checkout = Path(packages) / "checkouts"
        candidates = [path for path in checkout.iterdir() if path.name.lower() == identity]
        require(len(candidates) == 1, f"Missing fresh checkout for {identity}")
        inside(packages, *candidates)
        head = tool("git", "-C", candidates[0], "rev-parse", "HEAD").strip()
        require(head == state["revision"], f"Checkout and lock disagree for {identity}")
        require(not tool("git", "-C", candidates[0], "status", "--porcelain"),
                f"Unexpected source changes in the SwiftPM checkout for {identity}")
        if (candidates[0] / ".gitmodules").is_file():
            submodules = tool("git", "-C", candidates[0], "submodule", "status", "--recursive")
            require(all(line.startswith(" ") for line in submodules.splitlines()),
                    f"Submodules are missing or differ from the locked checkout: {identity}")


def resolved_inventory(resolved, destination, packages, submodule_destination):
    pins = sorted(read_json(Path(resolved))["pins"], key=lambda pin: pin["identity"])
    lines = ["identity\turl\tversion\trevision"]
    for pin in pins:
        state = pin["state"]
        lines.append("\t".join([pin["identity"], pin["location"], state.get("version") or "",
                                state["revision"]]))
    Path(destination).write_text("\n".join(lines) + "\n")
    submodules = ["identity\tpath\turl\trevision"]
    for checkout in sorted((Path(packages) / "checkouts").iterdir()):
        if (checkout / ".gitmodules").is_file():
            entries = tool("git", "-C", checkout, "submodule", "foreach", "--recursive", "--quiet",
                           'printf "%s\\t%s\\t%s\\n" "$displaypath" "$(git remote get-url origin)" "$sha1"')
            submodules.extend(f"{checkout.name}\t{line}" for line in entries.splitlines())
    Path(submodule_destination).write_text("\n".join(submodules) + "\n")


def mac_slice(xcframework):
    with (xcframework / "Info.plist").open("rb") as stream:
        slices = plistlib.load(stream)["AvailableLibraries"]
    matches = [item for item in slices if item["SupportedPlatform"] == "macos"
               and "arm64" in item["SupportedArchitectures"]
               and not item.get("SupportedPlatformVariant")]
    require(len(matches) == 1, f"Expected one macOS arm64 slice in {xcframework}")
    item = matches[0]
    path = xcframework / item["LibraryIdentifier"] / item["LibraryPath"]
    inside(xcframework, path)
    return path


def arm_uuid(binary):
    output = tool("xcrun", "dwarfdump", "--uuid", binary)
    match = re.search(r"^UUID: ([0-9A-F-]+) \(arm64\)", output, re.MULTILINE | re.IGNORECASE)
    require(match, f"Missing arm64 Mach-O UUID for {binary}")
    return match[1].upper()


def load_commands(binary):
    libraries = tool("otool", "-L", binary)
    commands = tool("otool", "-l", binary)
    deps = re.findall(r"^\s+(.+?) \(compatibility version ", libraries, flags=re.MULTILINE)
    rpaths = re.findall(r"\bcmd LC_RPATH\s+cmdsize \d+\s+path (.+?) \(offset ", commands)
    return libraries, commands, deps, rpaths


def grammar_images(dependencies):
    # CXGrammar is a source bridge at this pin. Only ship a framework if dyld needs it.
    return sorted({Path("Frameworks") / dep.removeprefix("@rpath/") for dep in dependencies
                   if re.fullmatch(r"@rpath/(C?XGrammar)\.framework/(?:Versions/[\w-]+/)?\1", dep)})


def check_zip_member(archive, filename, binary, slice_prefix="macos-", exact_slice=False):
    expected = digest(binary)
    size = binary.stat().st_size
    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            name = PurePosixPath(member.filename)
            matches_slice = (slice_prefix in name.parts if exact_slice else
                             any(part.startswith(slice_prefix) for part in name.parts))
            if name.name != filename or not matches_slice:
                continue
            if member.file_size != size:
                continue
            with package.open(member) as stream:
                result = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    result.update(chunk)
                if result.hexdigest() == expected:
                    return member.filename
    raise ValueError(f"No matching {slice_prefix} binary for {filename} in {archive}")


def build_witness(run, litert, litert_rev, mac_zip_sum, llama, mlx_ver, mlx_rev, lm_rev, coreai_rev, target,
                  litert_zips=None):
    # The release the engine zips come from; it differs from the tag for a patch release without them.
    litert_zips = litert_zips or litert
    root = Path(run)
    result = root / "results"
    app = root / "cache/release-project/ios/BenchmarkApp"
    vendor = app / "Vendored"
    products = root / "cache/dd-release/Build/Products/Release"
    inputs = root / "cache/SourcePackages/artifacts/litert-lm/CLiteRTLM_mac"
    stamp = read_json(result / "build.engine-pins.json")
    require(set(stamp) == ENGINES, f"Unexpected stamp: {stamp}")
    require(stamp["litert-lm"] == {
        "version": litert,
        "artifact": "CLiteRTLM.xcframework.zip@" + litert_zips + " sha256:" +
                    digest(root / "cache/downloads/CLiteRTLM.xcframework.zip"),
        "artifact_mac": f"CLiteRTLM_mac.xcframework.zip@{litert_zips} sha256:{mac_zip_sum}",
    }, f"Invalid LiteRT-LM stamp: {stamp}")
    require((vendor / "llama.xcframework.tag").read_text().strip() == llama and
            stamp["llama.cpp"] == {"version": llama, "artifact": f"llama-{llama}-xcframework.zip"},
            f"Invalid llama.cpp tag sidecar or stamp: {stamp}")
    require(stamp["mlx-swift"] == {"version": lm_rev}, f"Invalid MLX LM stamp: {stamp}")
    coreai = vendor / "coreai-models"
    require(tool("git", "-C", coreai, "rev-parse", "HEAD").strip() == coreai_rev and
            not tool("git", "-C", coreai, "status", "--porcelain") and
            stamp["core-ai"] == {"version": coreai_rev}, "Invalid coreai-models checkout or stamp")

    executable = products / "yardstick"
    _, commands, dependencies, rpaths = load_commands(executable)
    require(tool("lipo", "-archs", executable).strip() == "arm64", "Expected arm64-only yardstick")
    require(re.search(rf"\bplatform (?:MACOS|1)\s+minos {re.escape(target)}\b", commands),
            "yardstick deployment target does not match the canonical spec")
    require({"@executable_path", "@executable_path/Frameworks"} <= set(rpaths),
            f"Missing executable rpaths: {rpaths}")
    lite_name = "libCLiteRTLM_mac.dylib"
    require("@rpath/" + lite_name in dependencies, "The executable does not link LiteRT-LM")
    llama_links = {dep for dep in dependencies if dep.startswith("@rpath/llama.framework/")
                   and dep.endswith("/llama")}
    require(len(llama_links) == 1, f"Invalid llama.framework load command: {llama_links}")
    llama_path = next(iter(llama_links)).removeprefix("@rpath/")
    lite_source = mac_slice(inputs / "CLiteRTLM_mac.xcframework")
    llama_source = mac_slice(vendor / "llama.xcframework") / "llama"
    built_llama = products / "llama.framework/llama"
    check_zip_member(root / "cache/downloads/CLiteRTLM_mac.xcframework.zip", lite_name, lite_source)
    check_zip_member(root / f"cache/downloads/llama-{llama}-xcframework.zip", "llama", llama_source)

    linkmap = (result / "yardstick.linkmap").read_text(errors="replace")
    require(str(executable) in linkmap.partition("# Object files:")[0],
            "Link map does not name the release executable")
    for obj in ("Cmlx", "MLX", "MLXLLM", "MLXLMCommon", "CoreAILanguageModels"):
        require(re.search(rf"/{obj}\.o(?:\)|$)", linkmap, re.MULTILINE),
                f"The release link map has no {obj} object")
    expected_uuids = {}
    for built, source, path in [(products / lite_name, lite_source, lite_name),
                                (built_llama, llama_source, "Frameworks/" + llama_path)]:
        uuid = arm_uuid(built)
        raw_sum = digest(source)
        require(uuid == arm_uuid(source), f"Source and build UUID differ for {path}")
        require(digest(built) == raw_sum, f"Source and build SHA-256 differ for {path}")
        expected_uuids[path] = {"arm64UUID": uuid, "sourceSHA256": raw_sum}
    for image in grammar_images(dependencies):
        built = products / image.relative_to("Frameworks")
        inside(products, built)
        expected_uuids[str(image)] = {"arm64UUID": arm_uuid(built), "sourceSHA256": digest(built)}
    expected_uuids["yardstick"] = {"arm64UUID": arm_uuid(executable), "sourceSHA256": digest(executable)}
    locks = read_json(result / "build.Package.resolved")["pins"]
    expected = {entry["identity"]: entry["state"] for entry in locks}
    require(expected["mlx-swift"]["version"] == mlx_ver and expected["mlx-swift"]["revision"] == mlx_rev
            and expected["mlx-swift-lm"]["revision"] == lm_rev, "Manifest MLX pins disagree with the lock")
    write_json(result / "build-witness.json", {
        "benchCommit": (app.parent.parent / ".bench-commit").read_text().strip(),
        "engines": {
            "LiteRT-LM": {"tag": litert, "commit": litert_rev, "archiveTag": litert_zips,
                          "archiveSHA256": mac_zip_sum},
            "llama.cpp": {"tag": llama, "archiveSHA256": (vendor / "llama.xcframework.sha256").read_text().strip()},
            "mlx-swift": {"version": mlx_ver, "revision": mlx_rev, "linkage": "static"},
            "mlx-swift-lm": {"revision": lm_rev, "linkage": "static"},
            "coreai-models": {"commit": coreai_rev, "linkage": "static"},
        },
        "images": expected_uuids,
        "macOSDeploymentTarget": target,
        "track": {
            "buildInfoSHA256": digest(result / "build-info.txt"),
            "enginePinsSHA256": digest(result / "build.engine-pins.json"),
            "linkMapSHA256": digest(result / "yardstick.linkmap"),
            "packageResolvedSHA256": digest(result / "build.Package.resolved"),
        },
    })


def copy_materialized(source, destination):
    source = source.resolve()

    def copy(path, target, ancestors):
        actual = path.resolve(strict=True)
        inside(source, actual)
        require(actual not in ancestors, f"Cyclic link: {path}")
        if actual.is_dir():
            target.mkdir()
            for child in sorted(actual.iterdir()):
                if child.name not in {"_CodeSignature", ".DS_Store"} and not child.name.startswith("._"):
                    copy(child, target / child.name, ancestors | {actual})
        else:
            require(actual.is_file(), f"Special file in release input: {actual}")
            # Preserve POSIX permissions without propagating extended attributes or ACLs.
            shutil.copyfile(actual, target)
            shutil.copymode(actual, target)

    copy(source, destination, set())


def machos(root):
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            if "Mach-O" in tool("file", "-b", path):
                yield path


def stage_bundle(run, bundle):
    root, bundle = Path(run), Path(bundle)
    products = root / "cache/dd-release/Build/Products/Release"
    results = root / "results"
    witness = read_json(results / "build-witness.json")
    require(digest(results / "build.engine-pins.json") == witness["track"]["enginePinsSHA256"],
            "The release engine stamp changed after the build")
    require(digest(results / "build-info.txt") == witness["track"]["buildInfoSHA256"],
            "The build information changed after the build")
    require(digest(results / "yardstick.linkmap") == witness["track"]["linkMapSHA256"],
            "The release link map changed after the build")
    require(digest(results / "build.Package.resolved") == witness["track"]["packageResolvedSHA256"],
            "The release Package.resolved changed after the build")
    for name in ("yardstick", "libCLiteRTLM_mac.dylib"):
        copy_materialized(products / name, bundle / name)
    require(LLAMA_BUNDLE_IMAGE.as_posix() in witness["images"],
            "The build does not use llama.framework/Versions/Current/llama")
    source_framework = products / "llama.framework"
    source_version = source_framework / "Versions/Current"
    inside(source_framework, source_version / "llama", source_version / "Resources")
    llama_image = bundle / LLAMA_BUNDLE_IMAGE
    llama_image.parent.mkdir(parents=True)
    copy_materialized(source_version / "llama", llama_image)
    copy_materialized(source_version / "Resources", llama_image.parent / "Resources")
    grammar = grammar_images(load_commands(bundle / "yardstick")[2])
    for image in grammar:
        require(str(image) in witness["images"], f"Missing build witness for {image}")
        source = products / image.relative_to("Frameworks")
        resources = source.parent / "Resources"
        inside(products, source, resources)
        (bundle / image).parent.mkdir(parents=True)
        copy_materialized(source, bundle / image)
        if resources.is_dir():
            copy_materialized(resources, (bundle / image).parent / "Resources")
    resources = sorted(products.glob("*.bundle"))
    require(resources, "The build did not emit resource bundles")
    for resource in resources:
        inside(products, resource)
        copy_materialized(resource, bundle / resource.name)
    require(list(bundle.glob("mlx-swift_Cmlx.bundle/**/*.metallib")), "Missing bundled MLX Metal library")
    shutil.copyfile(results / "build.engine-pins.json", bundle / "engine-pins.json")
    for name, image in witness["images"].items():
        require(digest(bundle / name) == image["sourceSHA256"],
                f"Staged image differs from its build witness: {name}")
        require(arm_uuid(bundle / name) == image["arm64UUID"], f"Staged image UUID differs: {name}")

    llama_xcframework = root / "cache/release-project/ios/BenchmarkApp/Vendored/llama.xcframework"
    llama_source = (mac_slice(llama_xcframework) / "Versions/Current/llama").resolve(strict=True)
    llama_hash = digest(llama_source)
    require(digest(llama_image) == llama_hash, "Staged llama binary differs from its XCFramework slice")
    lite_image = bundle / "libCLiteRTLM_mac.dylib"
    lite_zip = root / "cache/downloads/CLiteRTLM_mac.xcframework.zip"
    lite_member = check_zip_member(lite_zip, lite_image.name, lite_image)
    lite_hash = digest(lite_image)
    print(f"llama.cpp source SHA-256 {llama_hash} {llama_source.relative_to(root)}")
    print(f"llama.cpp staged SHA-256 {digest(llama_image)} {LLAMA_BUNDLE_IMAGE}")
    print(f"LiteRT-LM source SHA-256 {lite_hash} {lite_zip.relative_to(root)}!{lite_member}")
    print(f"LiteRT-LM staged SHA-256 {lite_hash} {lite_image.name}")
    for image in grammar:
        # Sign the witnessed binary alone, outside the symlink-free framework layout.
        standalone = (bundle / image).rename(bundle / image.name)
        subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none", standalone], check=True)
        standalone.rename(bundle / image)
        print(f"Signed {image} SHA-256 {digest(bundle / image)}")
    if not grammar:
        print("No Mach-O bytes changed during staging. Original signatures retained.")


def payload(bundle):
    files = {path.relative_to(bundle).as_posix(): path for path in bundle.rglob("*") if path.is_file()}
    return {name: files[name] for name in sorted(files, key=os.fsencode)}


def build_setting(log, key):
    prefix = f"export {key}\\="
    values = {shlex.split(line.lstrip())[1].partition("=")[2].strip()
              for line in log.read_text(errors="replace").splitlines()
              if line.strip().startswith(prefix)}
    require(len(values) == 1, f"Expected one {key} value in {log}, got {values}")
    return values.pop()


def write_manifest(run, bundle, bench_commit, llama_tag, litert_tag):
    bundle = Path(bundle)
    result = Path(run) / "results"
    witness = read_json(result / "build-witness.json")
    require(witness["benchCommit"] == bench_commit, "Build witness and staged bench commit disagree")
    lines = (result / "build-info.txt").read_text().splitlines()
    xcode = next(line.removeprefix("Xcode ") for line in lines if line.startswith("Xcode "))
    build = next(line.removeprefix("Build version ") for line in lines if line.startswith("Build version "))
    conditions = build_setting(result / "build.log", "SWIFT_ACTIVE_COMPILATION_CONDITIONS")
    target = build_setting(result / "build.log", "MACOSX_DEPLOYMENT_TARGET")
    require(target == witness["macOSDeploymentTarget"], "Build settings and witness disagree on macOS")
    pins = read_json(bundle / "engine-pins.json")
    require(set(pins) == ENGINES and pins["llama.cpp"]["version"] == llama_tag
            and pins["litert-lm"]["version"] == litert_tag
            and pins["core-ai"] == {"version": witness["engines"]["coreai-models"]["commit"]},
            "Unexpected build engine pins")

    # A record's engineVersion names the engine that ran: the release the library came from.
    archive_tag = witness["engines"]["LiteRT-LM"]["archiveTag"]
    if archive_tag != litert_tag:
        pins["litert-lm"].update(version=archive_tag, swift_wrapper=litert_tag)
        write_json(bundle / "engine-pins.json", pins)

    shutil.copyfile(result / "build.Package.resolved", bundle / "Package.resolved")
    env = dict(os.environ, BENCH_ENGINE_PINS_FILE=str(bundle / "engine-pins.json"))
    version = subprocess.check_output(["./yardstick", "version"], cwd=bundle, env=env, text=True)
    require(re.fullmatch(r"yardstick flavor=mac-release [^\n]+\n", version),
            f"Unexpected version output: {version!r}")
    (bundle / "VERSION.txt").write_text(version)
    catalog = subprocess.check_output(["./yardstick", "list", "--json"], cwd=bundle, env=env, text=True)
    require(set(json.loads(catalog)["models"]) == ENGINES, "Unexpected engines in the yardstick catalog")
    (bundle / "catalog.json").write_text(catalog)

    manifest = {
        "build_mode": "canonical",
        "deviations": [
            "Frameworks/llama.framework contains only Versions/Current/llama and "
            "Versions/Current/Resources. Copying the framework's top-level entries as regular "
            "files makes codesign fail with 'bundle format is ambiguous (could be app or framework)'."
        ],
        "bench_repo": "https://github.com/john-rocky/edge-llm-bench",
        "bench_commit": bench_commit,
        "llama_tag": llama_tag,
        "litertlm": litert_tag,
        "swift_conditions": conditions,
        "engine_pins": pins,
        "macos": target,
        "xcode": {"version": xcode, "build": build},
        "yardstick_version": version.rstrip("\n"),
    }
    lite = witness["engines"]["LiteRT-LM"]
    library = (bundle / "libCLiteRTLM_mac.dylib").read_bytes()
    backends = [name for name in ("WebGPU", "Metal") if b"GPU " + name.encode() + b"\0" in library]
    require(len(backends) == 1, f"Cannot name the LiteRT-LM GPU backend: {backends}")
    manifest["deviations"].append(
        f"LiteRT-LM: engine {lite['archiveTag']} (the release's CLiteRTLM_mac.xcframework.zip), "
        f"Swift wrapper {lite['tag']}, GPU backend {backends[0]}."
    )
    write_json(bundle / "BUNDLE.json", manifest)
    sums = payload(bundle)
    (bundle / "BUNDLE.sha256").write_text(
        "".join(f"{digest(path)}  ./{name}\n" for name, path in sums.items())
    )


def archive_bundle(bundle, destination):
    bundle = Path(bundle)
    members = [bundle] + sorted(bundle.rglob("*"), key=lambda path: os.fsencode(path.relative_to(bundle)))
    with Path(destination).open("xb") as output:
        with gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w|", format=tarfile.GNU_FORMAT) as archive:
                for member in members:
                    require(not member.is_symlink(), f"Symlink in staged bundle: {member}")
                    info = archive.gettarinfo(str(member), arcname=str(member.relative_to(bundle.parent)))
                    info.uid = info.gid = info.mtime = 0
                    info.uname = info.gname = ""
                    if info.isdir():
                        info.mode = 0o755
                        archive.addfile(info)
                    else:
                        require(info.isreg(), f"Unexpected archive member: {member}")
                        with member.open("rb") as stream:
                            archive.addfile(info, stream)


def extract(archive, destination):
    destination = Path(destination)
    require(not any(destination.iterdir()), f"Extraction directory must be empty: {destination}")
    with tarfile.open(archive, "r:gz") as source:
        seen = set()
        roots = set()
        for member in source:
            name = PurePosixPath(member.name)
            require(name.parts and not name.is_absolute() and ".." not in name.parts,
                    f"Unsafe archive path: {member.name}")
            require(name not in seen, f"Duplicate archive member: {name}")
            seen.add(name)
            roots.add(name.parts[0])
            require(len(roots) == 1, f"Archive contains multiple top-level entries: {roots}")
            target = destination.joinpath(*name.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                require(member.isreg(), f"Archive contains a link or special file: {name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(member) as member_stream, target.open("xb") as out:
                    shutil.copyfileobj(member_stream, out)
                target.chmod(member.mode & 0o777)
    require(len(roots) == 1, "Empty archive")
    print(destination / roots.pop())


def apple_system(path):
    return path.startswith(("/usr/lib/", "/System/Library/", "/System/Cryptexes/OS/usr/lib/",
                            "/System/Cryptexes/OS/System/Library/",
                            "/System/Volumes/Preboot/Cryptexes/OS/usr/lib/",
                            "/System/Volumes/Preboot/Cryptexes/OS/System/Library/"))


def relative_loader_path(reference, executable, loader):
    for prefix, base in [("@executable_path", executable), ("@loader_path", loader)]:
        if reference == prefix:
            return base
        if reference.startswith(prefix + "/"):
            return base / reference.removeprefix(prefix + "/")
    return None


def verify_images(bundle, coreai_rev):
    bundle = Path(bundle).resolve()
    manifest = read_json(bundle / "BUNDLE.json")
    require(set(manifest) == BUNDLE_KEYS, "BUNDLE.json does not have exactly the 11 release keys")
    sums_path = bundle / "BUNDLE.sha256"
    expected_suffix = digest(sums_path)[:12]
    prefix = (f"yardstick-{manifest['bench_commit'][:12]}-"
              f"llama_{manifest['llama_tag']}-{manifest['litertlm']}")
    require(re.fullmatch(rf"[0-9]{{8}}-{re.escape(prefix)}(-webgpu|-metal)?-{expected_suffix}", bundle.name),
            "Bundle name does not match its provenance and BUNDLE.sha256")
    files = payload(bundle)
    lines = sums_path.read_text().splitlines()
    expected_names = [f"./{name}" for name in files if name != "BUNDLE.sha256"]
    entries = [line.split("  ", 1) for line in lines]
    require(all(len(entry) == 2 and re.fullmatch(r"[0-9a-f]{64}", entry[0]) for entry in entries)
            and [entry[1] for entry in entries] == expected_names,
            "BUNDLE.sha256 does not cover each bundle file in bytewise sorted ./path order")
    recorded = {name[2:]: sha for sha, name in entries}
    pins = read_json(bundle / "engine-pins.json")
    require(manifest["engine_pins"] == pins and set(pins) == ENGINES and
            pins["core-ai"] == {"version": coreai_rev}, "Unexpected bundled engine pins")
    require(manifest["yardstick_version"] + "\n" == (bundle / "VERSION.txt").read_text(),
            "The bundled version line differs from the manifest")
    require(list(bundle.glob("mlx-swift_Cmlx.bundle/**/*.metallib")), "Missing bundled MLX Metal library")
    require((bundle / "Package.resolved").is_file() and (bundle / "catalog.json").is_file(),
            "Missing release lock or catalog")
    _, _, main_deps, main_rpaths = load_commands(bundle / "yardstick")
    require(any("/CoreAI.framework/" in dep for dep in main_deps), "The executable does not link Core AI")
    grammar = grammar_images(main_deps)
    for name in (LLAMA_BUNDLE_IMAGE, Path("yardstick"), Path("libCLiteRTLM_mac.dylib"), *grammar):
        print(f"arm64 UUID {arm_uuid(bundle / name)} {name}", flush=True)

    require(set(main_rpaths) == {"@executable_path", "@executable_path/Frameworks"},
            f"Unexpected executable rpaths: {main_rpaths}")
    for path in machos(bundle):
        lib_report, _, dependencies, rpaths = load_commands(path)
        print(lib_report, end="", flush=True)
        print(f"{path} LC_RPATH: {rpaths}", flush=True)
        for reference in rpaths:
            if reference == "/usr/lib/swift":
                continue
            # LiteRT-LM v0.21.0's library also lists its build machine's Xcode Swift folders. Nothing is loaded from them:
            # the dependency check below accepts only macOS's own libraries and files in this bundle.
            if path.name == "libCLiteRTLM_mac.dylib" and XCODE_SWIFT_RPATH.fullmatch(reference):
                continue
            directory = relative_loader_path(reference, bundle, path.parent)
            require(directory and directory.resolve().is_relative_to(bundle) and directory.is_dir(),
                    f"Unbundled rpath on {path}: {reference}")
        for reference in dependencies:
            if apple_system(reference):
                continue
            if reference.startswith("@rpath/"):
                candidates = [
                    base / reference.removeprefix("@rpath/")
                    for rpath, loader in [(value, path.parent) for value in rpaths]
                    + [(value, bundle) for value in main_rpaths]
                    if (base := relative_loader_path(rpath, bundle, loader))
                ]
            else:
                resolved = relative_loader_path(reference, bundle, path.parent)
                candidates = [resolved] if resolved is not None else []
            require(any(candidate.resolve().is_relative_to(bundle) and candidate.is_file()
                        for candidate in candidates), f"Unbundled dependency on {path}: {reference}")
        relative = path.relative_to(bundle)
        codesign = ["codesign", "--verify", "--strict", "--verbose=2"]
        if relative == LLAMA_BUNDLE_IMAGE or relative in grammar:
            # llama's arm64 slice is linker-signed and its unused x86_64 slice is unsigned.
            # Verify the arm64 image as a standalone Mach-O so codesign does not infer a sealed
            # framework from the parent directories of the symlink-free layout.
            with tempfile.TemporaryDirectory(prefix="framework-signature.", dir=bundle.parent) as temp:
                standalone = Path(temp) / path.name
                copy_materialized(path, standalone)
                require(digest(standalone) == recorded[relative.as_posix()],
                        f"The standalone signature check does not match the extracted {relative}")
                subprocess.run([*codesign, "--architecture", "arm64", standalone], check=True)
            print(f"codesign verify PASS {relative} (byte-identical standalone arm64 check)", flush=True)
        else:
            subprocess.run([*codesign, path], check=True)
            print(f"codesign verify PASS {relative}", flush=True)


def verify_trace(bundle, log):
    bundle = Path(bundle).resolve()
    text = Path(log).read_text(errors="replace")
    images = []
    for line in text.splitlines():
        match = re.match(r"^dyld(?:\[\d+\])?:\s*(?:loaded:\s*)?(?:<[^>]+>\s*)?(/.+)$", line)
        if match:
            images.append(match[1])
    for path in images:
        require(apple_system(path) or Path(path).resolve().is_relative_to(bundle),
                f"dyld loaded a non-system image outside the extracted bundle: {path}")
    grammar = grammar_images(load_commands(bundle / "yardstick")[2])
    for name in (LLAMA_BUNDLE_IMAGE, Path("libCLiteRTLM_mac.dylib"), *grammar):
        require(any(Path(path).resolve() == bundle / name for path in images),
                f"dyld did not report the extracted image: {name}")
        print(f"dyld loaded {bundle / name}")



def check_private_paths(bundle, *roots):
    needles = {os.fsencode(path) for root in roots for path in (root, Path(root).resolve())}
    pattern = re.compile(b"|".join(re.escape(needle) for needle in sorted(needles, key=len, reverse=True)))
    hits = 0
    for name, path in payload(Path(bundle)).items():
        if path.stat().st_size == 0:
            continue
        with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            count = sum(1 for _ in pattern.finditer(data))
        if count:
            print(f"Build path bytes in ./{name}: {count}", flush=True)
            hits += 1
    require(hits == 0, f"Build path check failed in {hits} bundle file(s)")
    print("Build path check PASS", flush=True)



IOS_ENGINES = ("litert", "llamacpp", "mlx")
IOS_APP = "BenchmarkAppDDP.app"
IOS_TEST = "BenchmarkAppDDPTests.xctest"
IOS_BUNDLE_FILES = ("BenchmarkAppDDP.ipa", "BenchmarkAppDDPTests.zip", "BUILD_INFO")
IOS_BUNDLE_KEYS = {
    "platform", "build_mode", "deviations", "app_signing", "xctest_signing", "entitlements",
    "bench_repo", "bench_commit", "llama_tag", "litertlm", "engines", "ios_sdk", "min_ios",
    "macos", "xcode",
}
IOS_FRAMEWORKS = {
    "litert": ("CLiteRTLM", "CLiteRTLM.xcframework.zip"),
    "llamacpp": ("llama", "llama-{tag}-xcframework.zip"),
}
IOS_TEST_SUPPORT = {
    "libXCTestSwiftSupport.dylib", "libXCTestBundleInject.dylib",
    "XCTest.framework", "XCTestCore.framework", "XCTestSupport.framework",
    "XCUnit.framework", "XCUITest.framework", "XCUIAutomation.framework",
    "XCTAutomationSupport.framework", "Testing.framework",
}


def ios_release_asset(metadata, tag, asset, url, sha):
    release = read_json(Path(metadata))
    entries = [entry for entry in release["assets"] if entry["name"] == asset]
    require(release["tag_name"] == tag and len(entries) == 1 and
            entries[0]["browser_download_url"] == url and entries[0]["digest"] == f"sha256:{sha}",
            f"Unexpected published digest for {asset}")


def ios_lock_pins(engine, shared):
    pins = read_json(Path(shared))["pins"]
    # Keep Mac-only Core AI dependencies (including transitives) out of the iOS 18 locks.
    common = {"eventsource", "swift-asn1", "swift-crypto", "swift-huggingface"}
    transformers = common | {"swift-collections", "swift-jinja", "swift-transformers", "yyjson"}
    mlx = transformers | {"mlx-swift", "mlx-swift-lm", "swift-argument-parser", "swift-numerics",
                          "swift-syntax"}
    identities = {"litert": common, "llamacpp": transformers, "mlx": mlx}[engine]
    return [pin for pin in pins if pin["identity"] in identities]


def ios_seed_lock(engine, shared, destination):
    write_json(Path(destination), {"version": 2, "pins": ios_lock_pins(engine, shared)})


def ios_resolution(engine, shared, resolved, packages):
    pins = read_json(Path(resolved))["pins"]
    order = lambda item: item["identity"]
    require(sorted(pins, key=order) == sorted(ios_lock_pins(engine, shared), key=order),
            f"{engine} resolution differs from the corresponding macOS release pins")
    check_resolved_checkouts(pins, packages)
    print(f"{engine}: {len(pins)} pinned SwiftPM checkouts")


def ios_plist(bundle):
    with (bundle / "Info.plist").open("rb") as stream:
        return plistlib.load(stream)


def ios_executable(bundle):
    name = ios_plist(bundle)["CFBundleExecutable"]
    require(Path(name).name == name, f"Unsafe executable name in {bundle}")
    return bundle / name


def ios_toolchain_images(app, candidates):
    if not candidates:
        return {}
    toolchain = (Path(os.environ["DEVELOPER_DIR"]) / "Toolchains/XcodeDefault.xctoolchain").resolve()
    sizes = {binary: binary.stat().st_size for binary in sorted(candidates)}
    candidate_sizes = set(sizes.values())
    sources = {}
    for source in sorted(toolchain.glob("usr/lib/swift*/iphoneos/**/*")):
        if source.is_file() and source.resolve().is_relative_to(toolchain):
            size = source.stat().st_size
            if size in candidate_sizes:
                sources.setdefault(size, {})[digest(source)] = source.relative_to(toolchain).as_posix()

    matches = {}
    for binary, size in sizes.items():
        if size in sources:
            sha = digest(binary)
            source_path = sources[size].get(sha)
            if source_path is not None:
                matches[binary] = {"path": binary.relative_to(app).as_posix(),
                                   "toolchain_path": source_path, "sha256": sha}
    return matches


def ios_images(pair, engine, downloads, tag):
    app, test = pair / IOS_APP, pair / IOS_TEST
    upstream = {}
    if engine in IOS_FRAMEWORKS:
        name, asset = IOS_FRAMEWORKS[engine]
        binary = app / "Frameworks" / f"{name}.framework" / name
        archive = asset.format(tag=tag)
        member = check_zip_member(downloads / archive, name, binary, "ios-arm64", exact_slice=True)
        upstream[binary] = {"asset": archive, "member": member, "sha256": digest(binary)}
    app_main = ios_executable(app)
    app_images = set(machos(app))
    images = app_images | set(machos(test))
    require({app_main, ios_executable(test), *upstream} <= images,
            f"Missing Mach-O in {engine} app or test")
    toolchain = ios_toolchain_images(app, app_images - upstream.keys() - {app_main})
    return sorted(images - upstream.keys() - toolchain.keys()), upstream, list(toolchain.values())


def ios_assert_no_links(root):
    links = [path for path in root.rglob("*") if path.is_symlink()]
    require(not links, f"Symlinks in {root}: {links}")


def ios_prepare_pair(products, pair, engine, downloads, tag):
    products, pair, downloads = map(Path, (products, pair, downloads))
    host = products / IOS_APP
    test = products / IOS_TEST
    if not test.is_dir():
        test = host / "PlugIns" / IOS_TEST
    inside(products, host, test)
    require(not host.is_symlink() and not test.is_symlink(), "Unexpected product bundle symlink")

    def ignore(directory, names):
        base = Path(directory)
        ignored = {name for name in names if name.endswith(".dSYM") or name == ".DS_Store"}
        if base == host:
            ignored.add("PlugIns")
        if base == host / "Frameworks":
            ignored.update(IOS_TEST_SUPPORT)
        return ignored

    shutil.copytree(host, pair / IOS_APP, symlinks=True, ignore=ignore)
    shutil.copytree(test, pair / IOS_TEST, symlinks=True, ignore=ignore)
    ios_assert_no_links(pair)
    compiled, _, _ = ios_images(pair, engine, downloads, tag)
    for binary in compiled:
        subprocess.run(["/usr/bin/strip", "-S", binary], check=True)
        if binary.is_relative_to(pair / IOS_APP):
            commands = tool("/usr/bin/otool", "-l", binary)
            if re.search(r"\bcmd LC_CODE_SIGNATURE\b", commands):
                signature = subprocess.run(["/usr/bin/codesign", "-dv", binary],
                                           capture_output=True, text=True, check=True).stderr
                require("Signature=adhoc" in signature, f"Unexpected signed app image: {binary}")
                subprocess.run(["/usr/bin/codesign", "--remove-signature", binary], check=True)


def ios_build_context(destination, commit, date, sdk, sdk_build, macos, macos_build, xcode,
                      target, llama, litert, litert_rev, zips_tag, ios_sum, mlx, mlx_rev, lm_rev, signer):
    version, build = xcode.splitlines()
    write_json(Path(destination), {
        "bench_commit": commit,
        "date": date,
        "ios_sdk": {"version": sdk, "build": sdk_build},
        "macos": {"version": macos, "build": macos_build},
        "xcode": {"version": version.removeprefix("Xcode "), "build": build.removeprefix("Build version ")},
        "min_ios": target,
        "llama_tag": llama,
        "litertlm": {"tag": litert, "commit": litert_rev, "ios_archive_release": zips_tag,
                     "ios_archive_sha256": ios_sum},
        "mlx-swift": {"version": mlx, "revision": mlx_rev, "mlx-swift-lm_revision": lm_rev},
        "xctest_signing": signer,
    })


def ios_binary_witness(pair, engine, downloads, context):
    app, test = pair / IOS_APP, pair / IOS_TEST
    app_plist, test_plist = ios_plist(app), ios_plist(test)
    target = context["min_ios"]
    for bundle, info in ((app, app_plist), (test, test_plist)):
        require(info["MinimumOSVersion"] == target, f"Unexpected minimum iOS in {bundle}/Info.plist")
        require(not (bundle / "embedded.mobileprovision").exists(), f"Provisioning profile in {bundle}")
        print(f"{bundle.name} MinimumOSVersion {info['MinimumOSVersion']}")
    require(test_plist["CFBundleIdentifier"] == app_plist["CFBundleIdentifier"] + ".tests",
            "App and hosted test bundle identifiers disagree")
    require(not (app / "PlugIns").exists() and not (app / "_CodeSignature").exists(),
            f"Unexpected plug-in or app bundle signature in {app}")

    compiled, upstream, toolchain = ios_images(pair, engine, downloads, context["llama_tag"])
    app_main = ios_executable(app)
    images = {}
    for binary in compiled:
        libs, commands, _, _ = load_commands(binary)
        require(tool("/usr/bin/lipo", "-archs", binary).strip() == "arm64" and
                re.search(rf"\bplatform (?:IOS|2)\s+minos {re.escape(target)}(?:\.0)?\s", commands),
                f"Expected arm64 iPhoneOS Mach-O with minos {target}: {binary}")
        if binary.is_relative_to(app):
            require(not re.search(r"\bcmd LC_CODE_SIGNATURE\b", commands), f"App code is signed: {binary}")
        print(libs, end="")
        print(f"{binary.relative_to(pair)} arm64 iOS minos {target}")
        images[binary.relative_to(pair).as_posix()] = {"sha256": digest(binary), "uuid": arm_uuid(binary)}
    print(f"{app.name} unsigned")
    for image in toolchain:
        print(f"{image['path']} matches toolchain {image['toolchain_path']} SHA-256 {image['sha256']}")

    signer = context["xctest_signing"]
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--deep",
                    "-R", f'=certificate leaf[subject.CN] = "{signer}"', test], check=True)
    print(f"{test.name} signature verified: {signer}")
    stamp = read_json(app / "engine-pins.json")
    _, _, dependencies, _ = load_commands(app_main)
    if engine in IOS_FRAMEWORKS:
        name, _ = IOS_FRAMEWORKS[engine]
        require(f"@rpath/{name}.framework/{name}" in dependencies,
                f"App does not link its embedded {name} framework")
        binary, entry = next(iter(upstream.items()))
        print(tool("/usr/bin/otool", "-L", binary), end="")
        print(f"{entry['asset']}!{entry['member']} SHA-256 {entry['sha256']}")
        if engine == "litert":
            lite = context["litertlm"]
            artifact = f"CLiteRTLM.xcframework.zip@{lite['ios_archive_release']} sha256:{lite['ios_archive_sha256']}"
            require(set(stamp) == {"litert-lm"} and stamp["litert-lm"]["version"] == lite["ios_archive_release"]
                    and stamp["litert-lm"]["artifact"] == artifact, "LiteRT-LM app stamp disagrees")
        else:
            tag = context["llama_tag"]
            require(stamp == {"llama.cpp": {"version": tag, "artifact": entry["asset"]}},
                    "llama.cpp app stamp disagrees with the fetched tag")
        engine_image = entry
        engine_image["uuid"] = arm_uuid(binary)
        engine_image["path"] = binary.relative_to(pair).as_posix()
    else:
        mlx = context["mlx-swift"]
        require(stamp == {"mlx-swift": {"version": mlx["mlx-swift-lm_revision"]}}, "MLX app stamp disagrees")
        symbols = tool("/usr/bin/nm", "-arch", "arm64", "-U", app_main)
        names = ["_mlx_array", "_$s3MLX", "_$s6MLXLLM", "_$s11MLXLMCommon"]
        require(all(name in symbols for name in names), "MLX and MLX LM compiled symbols are missing")
        metal = list(app.glob("mlx-swift_Cmlx.bundle/**/*.metallib"))
        require(metal, "Missing the bundled Cmlx Metal library")
        engine_image = {"symbols": names, "metal": {
            path.relative_to(pair).as_posix(): digest(path) for path in sorted(metal)}}
        print(f"MLX static symbols: {', '.join(names)}")
    return {"images": images, "engine_image": engine_image, "toolchain_images": toolchain}


def ios_record_pair(engine, pair, downloads, context, linkmap, patch_inventory,
                    build_log=""):
    pair, downloads = map(Path, (pair, downloads))
    context = read_json(Path(context))
    data = ios_binary_witness(pair, engine, downloads, context)
    engine_pins = {}
    if engine == "litert":
        applied = (line.split("  ", 1) for line in Path(patch_inventory).read_text().splitlines())
        patches = {Path(name).name: sha for sha, name in applied}
        engine_pins = dict(context["litertlm"], patches=patches)
    if engine == "llamacpp":
        engine_pins = {"tag": context["llama_tag"], "archive_sha256": digest(downloads / data["engine_image"]["asset"])}
    if engine == "mlx":
        require(build_log, "Missing MLX build conditions evidence")
        conditions = build_setting(Path(build_log), "SWIFT_ACTIVE_COMPILATION_CONDITIONS")
        data["swift_conditions"] = conditions
        linkmap = Path(linkmap).read_text(errors="replace").partition("# Sections:")[0]
        modules = ("Cmlx", "MLX", "MLXLLM", "MLXLMCommon")
        require(all(re.search(rf"/{name}\.o(?:\)|$)", linkmap, re.MULTILINE) for name in modules),
                "App link map does not contain all MLX modules")
        engine_pins = context["mlx-swift"]
    write_json(pair / "BUILD_INFO", {"engine": engine, "context": context, "pins": engine_pins, **data})


def ios_zip_tree(source, archive_path, prefix=""):
    ios_assert_no_links(source)
    with zipfile.ZipFile(archive_path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, path in payload(source).items():
            member = zipfile.ZipInfo(f"{prefix}{source.name}/{name}")
            member.create_system = 3
            member.external_attr = (stat.S_IFREG | stat.S_IMODE(path.stat().st_mode)) << 16
            member.compress_type = zipfile.ZIP_DEFLATED
            with archive.open(member, "w") as out, path.open("rb") as stream:
                shutil.copyfileobj(stream, out)


def ios_package_pair(pair, destination):
    pair, destination = map(Path, (pair, destination))
    destination.mkdir()
    ios_zip_tree(pair / IOS_APP, destination / IOS_BUNDLE_FILES[0], "Payload/")
    ios_zip_tree(pair / IOS_TEST, destination / IOS_BUNDLE_FILES[1])
    shutil.copyfile(pair / "BUILD_INFO", destination / "BUILD_INFO")


def ios_pair_info(bundle):
    pairs = {engine: read_json(bundle / engine / "BUILD_INFO") for engine in IOS_ENGINES}
    context = pairs["litert"]["context"]
    require(all(pair["engine"] == engine and pair["context"] == context for engine, pair in pairs.items()),
            "The engine build information does not describe one release")
    return pairs, context


def ios_manifest(bundle):
    pairs, context = ios_pair_info(bundle)
    engines = {engine: dict(pair["pins"]) for engine, pair in pairs.items()}
    for engine, pair in pairs.items():
        if pair.get("toolchain_images"):
            engines[engine]["toolchain_images"] = pair["toolchain_images"]
        if pair.get("swift_conditions"):
            engines[engine]["swift_conditions"] = pair["swift_conditions"]
    return {
        "platform": "ios",
        "build_mode": "canonical",
        "deviations": [],
        "app_signing": "unsigned",
        "xctest_signing": context["xctest_signing"],
        "entitlements": [],
        "bench_repo": "https://github.com/john-rocky/edge-llm-bench",
        "bench_commit": context["bench_commit"],
        "llama_tag": context["llama_tag"],
        "litertlm": context["litertlm"]["tag"],
        "engines": engines,
        "ios_sdk": context["ios_sdk"],
        "min_ios": context["min_ios"],
        "macos": context["macos"],
        "xcode": context["xcode"],
    }


def ios_write_manifest(bundle):
    bundle = Path(bundle)
    write_json(bundle / "BUNDLE.json", ios_manifest(bundle))
    (bundle / "BUNDLE.sha256").write_text("".join(
        f"{digest(path)}  ./{name}\n" for name, path in payload(bundle).items() if name != "BUNDLE.sha256"))


def ios_check_manifest(bundle, target, signer, llama, litert, litert_rev, zips_tag, ios_sum, mlx, mlx_rev, lm_rev):
    bundle = Path(bundle)
    ios_assert_no_links(bundle)
    pairs, context = ios_pair_info(bundle)
    manifest = read_json(bundle / "BUNDLE.json")
    require(set(manifest) == IOS_BUNDLE_KEYS and manifest == ios_manifest(bundle), "Invalid iOS manifest")
    require(manifest["min_ios"] == target and manifest["xctest_signing"] == signer and
            manifest["llama_tag"] == llama and context["litertlm"] == {
                "tag": litert, "commit": litert_rev, "ios_archive_release": zips_tag,
                "ios_archive_sha256": ios_sum} and
            pairs["llamacpp"]["pins"]["tag"] == llama and pairs["mlx"]["pins"] == {
                "version": mlx, "revision": mlx_rev, "mlx-swift-lm_revision": lm_rev},
            "iOS manifest disagrees with the release pins")
    files = payload(bundle)
    expected = {f"{engine}/{name}" for engine in IOS_ENGINES for name in IOS_BUNDLE_FILES}
    require(set(files) - {NOTICES} == expected | {"BUNDLE.json", "BUNDLE.sha256"}, "Unexpected iOS bundle layout")
    lines = [line.split("  ", 1) for line in (bundle / "BUNDLE.sha256").read_text().splitlines()]
    require(all(len(line) == 2 and re.fullmatch(r"[0-9a-f]{64}", line[0]) for line in lines) and
            [line[1] for line in lines] == [f"./{name}" for name in files if name != "BUNDLE.sha256"],
            "BUNDLE.sha256 must cover all bundle files in bytewise sorted order")
    suffix = digest(bundle / "BUNDLE.sha256")[:12]
    date, commit = context["date"], manifest["bench_commit"]
    require(re.fullmatch(r"\d{8}", date) and re.fullmatch(r"[0-9a-f]{40}", commit) and
            bundle.name == f"{date}-yardstick-ios-{commit[:12]}-{'_'.join(IOS_ENGINES)}-{suffix}",
            "Bundle directory does not match the content name")


def ios_extract_zip(archive, destination, prefix):
    with zipfile.ZipFile(archive) as source:
        seen = set()
        for member in source.infolist():
            name = PurePosixPath(member.filename)
            mode = member.external_attr >> 16
            require(name.is_relative_to(PurePosixPath(prefix)) and ".." not in name.parts
                    and name not in seen, f"Unexpected ZIP entry: {member.filename}")
            seen.add(name)
            target = destination / name
            if member.is_dir():
                require(not mode or stat.S_IFMT(mode) in (0, stat.S_IFDIR), f"ZIP link: {name}")
                target.mkdir(parents=True, exist_ok=True)
            else:
                require(stat.S_IFMT(mode) == stat.S_IFREG, f"ZIP link or special file: {name}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(member) as stream, target.open("xb") as output:
                    shutil.copyfileobj(stream, output)
                target.chmod(stat.S_IMODE(mode) & 0o777)
        require(seen, f"Empty ZIP: {archive}")


def ios_check_test_zip(archive, *private_roots):
    archive = Path(archive)
    print(f"Checking build paths in {archive}", flush=True)
    with tempfile.TemporaryDirectory(prefix="ios-test-paths.", dir=archive.parent) as directory:
        ios_extract_zip(archive, Path(directory), IOS_TEST)
        check_private_paths(directory, *private_roots)


def ios_verify_pair(engine, bundled_pair, destination, downloads, *private_roots):
    bundled_pair, destination, downloads = map(Path, (bundled_pair, destination, downloads))
    destination.mkdir()
    ios_extract_zip(bundled_pair / IOS_BUNDLE_FILES[0], destination, f"Payload/{IOS_APP}")
    ios_extract_zip(bundled_pair / IOS_BUNDLE_FILES[1], destination, IOS_TEST)
    (destination / "Payload" / IOS_APP).rename(destination / IOS_APP)
    (destination / "Payload").rmdir()
    ios_assert_no_links(destination)
    print(f"{engine} symlinks: 0")
    info = read_json(bundled_pair / "BUILD_INFO")
    observed = ios_binary_witness(destination, engine, downloads, info["context"])
    for key, value in observed.items():
        expected = info.get(key, []) if key == "toolchain_images" else info[key]
        require(value == expected, f"{engine} extracted {key} disagree with BUILD_INFO")
    check_private_paths(destination, *private_roots)


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    try:
        {
            "inside": inside,
            "add-notices": add_notices,
            "resolution": resolution,
            "resolved-inventory": resolved_inventory,
            "build-witness": build_witness,
            "stage-bundle": stage_bundle,
            "write-manifest": write_manifest,
            "archive": archive_bundle,
            "extract": extract,
            "verify-images": verify_images,
            "verify-trace": verify_trace,
            "check-private-paths": check_private_paths,
            "ios-release-asset": ios_release_asset,
            "ios-seed-lock": ios_seed_lock,
            "ios-resolution": ios_resolution,
            "ios-prepare-pair": ios_prepare_pair,
            "ios-build-context": ios_build_context,
            "ios-record-pair": ios_record_pair,
            "ios-package-pair": ios_package_pair,
            "ios-check-test-zip": ios_check_test_zip,
            "ios-write-manifest": ios_write_manifest,
            "ios-check-manifest": ios_check_manifest,
            "ios-verify-pair": ios_verify_pair,
        }[command](*args)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        sys.exit(f"{command}: {error}")

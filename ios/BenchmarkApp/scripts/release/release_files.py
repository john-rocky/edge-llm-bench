"""File and Mach-O checks shared by the macOS yardstick release scripts."""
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
import subprocess
import sys
import tarfile
import tempfile
import zipfile


LLAMA_BUNDLE_IMAGE = Path("Frameworks/llama.framework/Versions/Current/llama")
BUNDLE_KEYS = {
    "build_mode", "deviations", "bench_repo", "bench_commit", "llama_tag", "litertlm",
    "swift_conditions", "engine_pins", "macos", "xcode", "yardstick_version",
}
ENGINES = {"llama.cpp", "litert-lm", "mlx-swift"}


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


def resolution(resolved, version, core_rev, lm_rev, packages, locked):
    pins = read_json(Path(resolved))["pins"]
    require(pins == read_json(Path(locked))["pins"],
            "The staged SwiftPM graph differs from the committed release pins.")
    observed = {pin["identity"]: pin["state"] for pin in pins}
    for name, rev, tag in [("mlx-swift", core_rev, version), ("mlx-swift-lm", lm_rev, None)]:
        pin = observed[name]
        require(pin["revision"] == rev and (tag is None or pin.get("version") == tag),
                f"Unexpected {name} resolution: {pin}")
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
    print(f"Verified {len(pins)} SwiftPM checkout revisions against {resolved}")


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


def check_zip_member(archive, filename, binary):
    expected = digest(binary)
    size = binary.stat().st_size
    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            name = PurePosixPath(member.filename)
            if name.name != filename or not any(part.startswith("macos-") for part in name.parts):
                continue
            if member.file_size != size:
                continue
            with package.open(member) as stream:
                result = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    result.update(chunk)
                if result.hexdigest() == expected:
                    return member.filename
    raise ValueError(f"No matching macOS binary for {filename} in {archive}")


def build_witness(run, litert, litert_rev, mac_zip_sum, llama, mlx_ver, mlx_rev, lm_rev, target):
    root = Path(run)
    result = root / "results"
    app = root / "cache/release-project/ios/BenchmarkApp"
    vendor = app / "Vendored"
    products = root / "cache/dd-release/Build/Products/Release"
    inputs = root / "cache/SourcePackages/artifacts/litert-lm/CLiteRTLM_mac"
    stamp = read_json(result / "build.engine-pins.json")
    require(set(stamp) == {"litert-lm", "llama.cpp", "mlx-swift"}, f"Unexpected stamp: {stamp}")
    require(stamp["litert-lm"] == {
        "version": litert,
        "artifact": "CLiteRTLM.xcframework.zip@" + litert + " sha256:" +
                    digest(root / "cache/downloads/CLiteRTLM.xcframework.zip"),
        "artifact_mac": f"CLiteRTLM_mac.xcframework.zip@{litert} sha256:{mac_zip_sum}",
    }, f"Invalid LiteRT-LM stamp: {stamp}")
    require((vendor / "llama.xcframework.tag").read_text().strip() == llama and
            stamp["llama.cpp"] == {"version": llama, "artifact": f"llama-{llama}-xcframework.zip"},
            f"Invalid llama.cpp tag sidecar or stamp: {stamp}")
    require(stamp["mlx-swift"] == {"version": lm_rev}, f"Invalid MLX LM stamp: {stamp}")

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
    for obj in ("Cmlx", "MLX", "MLXLLM", "MLXLMCommon"):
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
    expected_uuids["yardstick"] = {"arm64UUID": arm_uuid(executable), "sourceSHA256": digest(executable)}
    locks = read_json(result / "build.Package.resolved")["pins"]
    expected = {entry["identity"]: entry["state"] for entry in locks}
    require(expected["mlx-swift"]["version"] == mlx_ver and expected["mlx-swift"]["revision"] == mlx_rev
            and expected["mlx-swift-lm"]["revision"] == lm_rev, "Manifest MLX pins disagree with the lock")
    write_json(result / "build-witness.json", {
        "benchCommit": (app.parent.parent / ".bench-commit").read_text().strip(),
        "engines": {
            "LiteRT-LM": {"tag": litert, "commit": litert_rev, "archiveSHA256": mac_zip_sum},
            "llama.cpp": {"tag": llama, "archiveSHA256": (vendor / "llama.xcframework.sha256").read_text().strip()},
            "mlx-swift": {"version": mlx_ver, "revision": mlx_rev, "linkage": "static"},
            "mlx-swift-lm": {"revision": lm_rev, "linkage": "static"},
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
    print("No Mach-O bytes changed during staging. Original signatures retained.")


def payload(bundle):
    files = {path.relative_to(bundle).as_posix(): path for path in bundle.rglob("*") if path.is_file()}
    return {name: files[name] for name in sorted(files, key=os.fsencode)}


def build_setting(log, key):
    prefix = f"export {key}\\="
    values = {shlex.split(line.strip())[1].partition("=")[2].strip()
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
            and pins["litert-lm"]["version"] == litert_tag, "Unexpected build engine pins")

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
            with tarfile.open(fileobj=compressed, mode="w|") as archive:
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


def verify_images(bundle):
    bundle = Path(bundle).resolve()
    manifest = read_json(bundle / "BUNDLE.json")
    require(set(manifest) == BUNDLE_KEYS, "BUNDLE.json does not have exactly the 11 release keys")
    sums_path = bundle / "BUNDLE.sha256"
    expected_suffix = digest(sums_path)[:12]
    prefix = (f"yardstick-{manifest['bench_commit'][:12]}-"
              f"llama_{manifest['llama_tag']}-{manifest['litertlm']}")
    require(re.fullmatch(rf"[0-9]{{8}}-{re.escape(prefix)}-{expected_suffix}", bundle.name),
            "Bundle name does not match its provenance and BUNDLE.sha256")
    files = payload(bundle)
    lines = sums_path.read_text().splitlines()
    expected_names = [f"./{name}" for name in files if name != "BUNDLE.sha256"]
    entries = [line.split("  ", 1) for line in lines]
    require(all(len(entry) == 2 and re.fullmatch(r"[0-9a-f]{64}", entry[0]) for entry in entries)
            and [entry[1] for entry in entries] == expected_names,
            "BUNDLE.sha256 does not cover each bundle file in bytewise sorted ./path order")
    recorded = {name[2:]: sha for sha, name in entries}
    require(manifest["engine_pins"] == read_json(bundle / "engine-pins.json"),
            "The bundled engine stamp differs from the manifest")
    require(manifest["yardstick_version"] + "\n" == (bundle / "VERSION.txt").read_text(),
            "The bundled version line differs from the manifest")
    require(list(bundle.glob("mlx-swift_Cmlx.bundle/**/*.metallib")), "Missing bundled MLX Metal library")
    require((bundle / "Package.resolved").is_file() and (bundle / "catalog.json").is_file(),
            "Missing release lock or catalog")
    for name in (LLAMA_BUNDLE_IMAGE, Path("yardstick"), Path("libCLiteRTLM_mac.dylib")):
        print(f"arm64 UUID {arm_uuid(bundle / name)} {name}", flush=True)

    _, _, _, main_rpaths = load_commands(bundle / "yardstick")
    require(set(main_rpaths) == {"@executable_path", "@executable_path/Frameworks"},
            f"Unexpected executable rpaths: {main_rpaths}")
    for path in machos(bundle):
        lib_report, _, dependencies, rpaths = load_commands(path)
        print(lib_report, end="", flush=True)
        print(f"{path} LC_RPATH: {rpaths}", flush=True)
        for reference in rpaths:
            if reference == "/usr/lib/swift":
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
        if relative == LLAMA_BUNDLE_IMAGE:
            # The release's arm64 slice is linker-signed and its unused x86_64 slice is unsigned.
            # Verify the arm64 image as a standalone Mach-O so codesign does not infer a sealed
            # framework from the parent directories of the symlink-free layout.
            with tempfile.TemporaryDirectory(prefix="llama-signature.", dir=bundle.parent) as temp:
                standalone = Path(temp) / path.name
                copy_materialized(path, standalone)
                require(digest(standalone) == recorded[relative.as_posix()],
                        "The standalone signature check does not match the extracted llama image")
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
    for name in (LLAMA_BUNDLE_IMAGE, Path("libCLiteRTLM_mac.dylib")):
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


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    try:
        {
            "inside": inside,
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
        }[command](*args)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError, zipfile.BadZipFile) as error:
        sys.exit(f"{command}: {error}")

"""Stage ExecuTorch release files for the Android and macOS packers."""

import gzip
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from functools import cache
from pathlib import Path

TAG = "v1.5.1"
COMMIT = "3b60683923245cf472b7323426920e15623ba361"
STB_COMMIT = "f0569113c93ad095470c54bf34a17b36646bbbb5"
SOURCE_URL = "https://github.com/pytorch/executorch"
EIGEN = "kernels/optimized/third-party/eigen"
TOKENS = "extension/llm/tokenizers/third-party"
FP16 = "backends/xnnpack/third-party/FP16/LICENSE"
BOUNDARIES = {"third-party", "third_party", "_deps"}
LICENCES = "LICENSE LICENSE.txt LICENSE.md LICENSE.MIT COPYING COPYING.txt LICENCE LICENSES".split()
HOME_PATH = re.compile(rb"/(home|users|root|mnt/[a-z]|volumes)/|[a-z]:\\+users\b", re.I)
# Skip quoted strings when looking for source notices.
COMMENT = re.compile(r'"(?:\\.|[^"\\\n])*"|(/\*[\s\S]*?\*/|//[^\n]*(?:\n[ \t]*//[^\n]*)*)')
TERMS = re.compile(r"permission (?:to (?:use|copy|modify|distribute)|(?:is )?(?:hereby )?granted)|"
                   r"redistribution (?:and use|is permitted)|unicode.*(?:terms of use|licen[sc]e|permission)|terms_of_use\.html", re.I)


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def command(*args):
    return subprocess.check_output(args, text=True).rstrip()


def git(repo, *args):
    return command("git", "-C", repo, *args)


def clean(repo, rev=None):
    require(git(repo, "rev-parse", "--show-toplevel") == str(repo), f"Wrong checkout: {repo}")
    head = git(repo, "rev-parse", "HEAD")
    changes = git(repo, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
    require(not changes, f"{repo} has local changes:\n{changes}")
    require(rev is None or head == rev, f"{repo}: expected {rev}, got {head}")


def populated(mods):
    require(all(line.startswith(" ") for line in mods.splitlines()), f"Missing or mismatched submodule:\n{mods}")


def check_kleidiai(made):
    # XNNPACK pins the download in DownloadKleidiAI.cmake.
    kleidi = made/"kleidiai-source"
    archive = (made/"kleidiai-download/kleidiai-prefix/src/kleidiai-b87ef9c94f45f11c81a6b1fdaed1b2b45ea58c0c.zip").read_bytes()
    require(hashlib.sha256(archive).hexdigest() ==
            "b147799b94c51f5e57492930bfd9e5294fb7ffe44fee1dbcd3f8048adeedd5e3", "Wrong KleidiAI archive")
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        entries = {kleidi/n.partition("/")[2]: n for n in z.namelist()}
        require(entries.keys() == {kleidi, *kleidi.rglob("*")} and all(
            not p.is_symlink() and (p.is_dir() if n.endswith("/") else p.is_file() and p.read_bytes() == z.read(n))
            for p, n in entries.items()), "Modified KleidiAI source")


def depfiles(made):
    return [d for d in made.rglob("*.d") if d.name != "link.d"]


def check_bench_inputs(bench, files, required=()):
    compiled = sorted(f.relative_to(bench) for f in files if bench in f.parents)
    require(set(required) <= {p.name for p in compiled}, "Missing compiled bench inputs")
    for f in compiled:
        require((bench/f).read_bytes() == subprocess.check_output(["git", "-C", bench, "show", f"HEAD:{f}"]),
                f"{f} differs from the committed bench source")


def normalized(s):
    return " ".join(re.sub(r"(?m)^[ \t/*]+", "", s).strip(" \n-* /").split())


def licence_texts(build, root, files, exempt, generated_licence, *, mac=False):
    tokens = root/TOKENS
    llama = tokens/"llama.cpp-unicode/src/unicode.cpp"

    @cache
    def licence(folder):
        if not folder.is_relative_to(build) or folder == build:
            return None
        if folder == llama.parent.parent:
            return llama
        names = LICENCES + ["LICENCE.md", "COPYING.md"] if mac else LICENCES
        for name in names:
            if (folder/name).exists():
                return folder/name
        if folder.parent.name not in BOUNDARIES and (not mac or not (folder/".git").exists()):
            return licence(folder.parent)

    def heading(p):
        return str(p.relative_to(root if root in p.parents else build))

    fp16 = root/FP16
    hits, comments, notices = {fp16}, {}, {}
    torch = {f for f in files if f.is_relative_to(build/"venv") and "/site-packages/torch/" in str(f)}
    if torch:
        licences = list((build/"venv").glob("lib/python3*/site-packages/torch-*.dist-info/licenses/LICENSE"))
        if mac:
            require(len(licences) == 1, "Expected one torch licence in venv")
        hits.add(next(iter(licences)))
    for f in sorted(files - torch):
        if exempt(f):
            continue
        require(build in f.parents, f"Unexpected dependency: {f}")
        if mac:
            hit = generated_licence(f, licence)
        else:
            hit = licence(f.parent) or generated_licence(f, licence)
        require(hit, f"No licence of its own for {f}")
        hits.add(hit)
        for c in filter(None, COMMENT.findall(f.read_text(errors="replace"))):
            key = normalized(c)
            if TERMS.search(key) or ("Licensed under the Apache License" in key and hit.parent == tokens.parent):
                key = re.sub(r"^clang-format off .*?(?=Copyright)|^.*?(?=MIT License Copyright)", "", key)
                comments.setdefault(f, []).append(c)
                notices.setdefault(key, (heading(f), c))

    for path, marker in [("extension/llm/sampler/sampler.cpp", "Permission is hereby granted"),
                         ("re2/util/utf.h", "Lucent Technologies"),
                         ("XNNPACK/src/qs8-vprelu/gen/*.c", "2024 Intel Corporation"),
                         ("third-party/pocketfft/pocketfft_hdronly.h", "2010-2024"),
                         ("llama.cpp-unicode/src/unicode.cpp", "Permission is hereby granted")]:
        if mac and not any(f.match(path) for f in files):
            continue
        require(any(f.match(path) and marker in c for f in comments for c in comments[f]), f"Missing licence: {path}")

    texts = {}
    for h in sorted(hits):
        entries = sorted(h.iterdir()) if h.is_dir() else [h]
        if mac:
            require(any(p.is_file() and p.read_text().strip() for p in entries), f"Empty licence: {h}")
        for p in entries + [h.parent/"LICENCE.md", h.parent/"NOTICE"]:
            if p.is_file():
                texts[heading(p)] = comments[p][0] if p == llama else p.read_text().strip()
    require("Permission is hereby granted" in texts[heading(fp16)], "Missing FP16 licence")
    return texts, notices


def unicode_notice(root, terms):
    table = (root/TOKENS/"pcre2/maint/Unicode.tables/CaseFolding.txt").read_text()
    header = re.search(r"(?ms)^# CaseFolding-.*?^# .*?terms_of_use\.html", table)
    unicode = re.search(r"(?ms)^UNICODE LICENSE V3$.*?^authorization of the copyright holder\.", terms)
    require(header and "©" in header[0] and unicode and "Permission is hereby granted" in unicode[0],
            "Missing Unicode data terms")
    return header[0] + "\n\n" + unicode[0]


def write_notices(out, texts, notices, tag, commit, rev):
    # Include the longest copy of each notice first.
    included = normalized("\n".join(texts.values()))
    for key in sorted(notices, key=len, reverse=True):
        if key not in included:
            name, body = notices[key]
            texts[name] = (texts.get(name, "") + "\n\n" + body).strip()
            included += "\n" + key

    with (out/"THIRD_PARTY_LICENSES.txt").open("w") as o:
        seen = {}
        for name, body in texts.items():
            require(body, f"Empty licence: {name}")
            o.write("=" * 78 + f"\n{name}\n" + "=" * 78 + "\n" + (f"(the same text as {seen[body]})" if body in seen else body) + "\n\n")
            seen.setdefault(body, name)
    (out/"NOTICE.txt").write_text(f"""The licence texts are in THIRD_PARTY_LICENSES.txt.

ExecuTorch {tag}: {SOURCE_URL}/tree/{commit}

Eigen is under the Mozilla Public License 2.0. Its source, unmodified, is at
https://gitlab.com/libeigen/eigen/-/tree/{rev}

KleidiAI: Copyright Arm Limited and/or its affiliates.

ExecuTorch's examples/models/llama directory carries the Llama 2 license: Llama 2 is licensed under the LLAMA 2
Community License, Copyright (c) Meta Platforms, Inc. All Rights Reserved. No model weights are in this archive.
""")


def write_metadata(out, info, build, ndk=None):
    metadata = json.dumps(info, indent=2, ensure_ascii=False).replace(str(build), "$BUILD_ROOT")
    if ndk is not None:
        metadata = metadata.replace(str(ndk), f"$NDK_ROOT/{ndk.name}")
    elif build.is_relative_to("/private/var"):
        metadata = metadata.replace("/" + str(build.relative_to("/private")), "$BUILD_ROOT")
    (out/"BUILD_INFO.json").write_text(metadata)


def check_paths(out, path_pattern=HOME_PATH):
    for f in out.iterdir():
        require(not path_pattern.search(f.read_bytes()), f"{f.name} holds a home directory path")


def stage_android(args):
    build, ndk, out, registry = map(Path, args[:4])
    tag, commit, *runners = args[4:]
    root, bench, binaries = build/"src/executorch", build/"bench", build/f"bin/executorch-{tag}"
    made = root/"cmake-out-android"

    pin = json.loads(registry.read_text())["executorch"][tag]
    info = json.loads((binaries/"BUILD_INFO.json").read_text())
    require(pin["commit"] == commit and pin["requested_tag"] == pin["observed"] == tag
            and info["engine"] == "executorch" and info["backend"] == "xnnpack" and info["requested_tag"] == tag
            and set(info["runners"]) == set(runners), "Wrong release or runner set")
    for n in runners:
        p, r, key = binaries/n, info["runners"][n], n + "_sha256"
        require(p.is_file() and not p.is_symlink(), f"{p}: expected a regular file")
        data = p.read_bytes()
        require(hashlib.sha256(data).hexdigest() == pin[key] == r[key] and len(data) == r["size_bytes"]
                and r["commit"] == commit and r["requested_tag"] == r["observed"] == tag
                and r["engine"] == "executorch" and r["binary"] == n and r["backend"] == "xnnpack"
                and r["configured"]["EXECUTORCH_BUILD_VULKAN"] == "OFF", f"{n}: pin or metadata mismatch")
        (out/n).write_bytes(data)
        (out/n).chmod(0o755)

    clean(bench)
    clean(root, commit)
    clean(made/"examples/models/gemma4_e2e_runner/_deps/stb-src", STB_COMMIT)
    mods = git(root, "submodule", "status", "--recursive", "extension/llm/tokenizers", EIGEN,
               "backends/xnnpack/third-party", "third-party/flatbuffers", "third-party/flatcc",
               "third-party/gflags", "third-party/json", "third-party/pocketfft")
    populated(mods + "\n" + git(root, "submodule", "status", "third-party/ao"))
    rev = git(root, "rev-parse", "HEAD:" + EIGEN)
    check_kleidiai(made)

    deps = depfiles(made)
    require(len(deps) > 500, f"Only {len(deps)} compiler dependency files: incomplete build")
    paths = set()
    for d in deps:
        rule = d.read_text().replace("\\\n", " ").partition(":")[2]
        paths.update(rule.replace("\\ ", "\0").split())
    files = {(made/p.replace("\0", " ")).resolve(strict=True) for p in paths}
    check_bench_inputs(bench, files, ("stb_impl.c", "et_native_bench.cpp"))
    texts, notices = licence_texts(
        build, root, files,
        lambda f: ndk in f.parents or Path("/usr") in f.parents,
        lambda f, lookup: lookup(root/f.parent.relative_to(made)) if made in f.parents else None,
    )
    texts["android-ndk/NOTICE"] = (ndk/"toolchains/llvm/prebuilt/linux-x86_64/NOTICE").read_text().strip()
    platform = (ndk/"NOTICE").read_text().strip()
    texts["Unicode data for RE2 and PCRE2"] = unicode_notice(root, platform)
    texts["android-ndk/NOTICE (platform)"] = platform
    write_notices(out, texts, notices, tag, commit, rev)
    write_metadata(out, info, build, ndk)
    check_paths(out)
    print(len(texts), "licence texts")


MAC_RUNNERS = {"llama_main": "llama", "gemma4_e2e_runner": "gemma4"}
CACHE_OPTION = re.compile(
    r"^(CMAKE_BUILD_TYPE|EXECUTORCH_BUILD_(?:XNNPACK|KERNELS_QUANTIZED|KERNELS_LLM|KERNELS_OPTIMIZED|"
    r"KERNELS_TORCHAO|COREML|EXTENSION_LLM_RUNNER)|EXECUTORCH_ENABLE_LOGGING|EXECUTORCH_LOG_LEVEL|"
    r"EXECUTORCH_BUILD_PRESET_FILE|PYTHON_EXECUTABLE):[^=\n]+=(.*)$", re.M,
)
CACHE_ENTRY = re.compile(r"^([^#/:\n][^:=\n]*):[^=\n]+=(.*)$", re.M)
MAC_HOME_PATH = re.compile(HOME_PATH.pattern + rb"|/(home|users|volumes)(?![\w.-])", re.I)


def cache_values(directory):
    return dict(CACHE_ENTRY.findall((directory/"CMakeCache.txt").read_text()))


# Make escapes spaces, hashes, colons and dollars in compiler depfiles.
MAKE_WORD = re.compile(r"(?:\\[ \t#:\\]|[^\s])+")
MAKE_ESCAPE = re.compile(r"\\([ \t#:\\])|\$\$")
MAKE_RULE = re.compile(r"^((?:\\.|[^\n:#\\])+):[ \t]*(.*)$", re.M)


def make_words(text):
    return [MAKE_ESCAPE.sub(lambda m: m[1] or "$", word) for word in MAKE_WORD.findall(text)]


def make_rules(text):
    for targets, inputs in MAKE_RULE.findall(text.replace("\\\n", " ")):
        if inputs.strip():
            yield make_words(targets), make_words(inputs)


def mac_dependencies(made, caches):
    @cache
    def workdir(folder):
        return folder if folder in caches else workdir(folder.parent)

    deps = depfiles(made)
    covered, inputs = set(), set()
    require(deps, "No compiler dependency files in cmake-out")
    # CMake records implicit dependencies, including assembly, in depend.make.
    for d in [*deps, *made.rglob("depend.make")]:
        cwd = workdir(d.parent)
        rules = list(make_rules(d.read_text()))
        if d.suffix == ".d":
            require(rules, f"No compiler dependencies in {d}")
        for targets, sources in rules:
            objects = {(cwd/t).resolve() for t in targets if t.endswith(".o")}
            if d.suffix == ".d" or any(obj.is_file() for obj in objects):
                covered.update(objects)
                inputs.update((cwd/s).resolve(strict=True) for s in sources)
    for obj in sorted(made.rglob("*.o")):
        if any(p.name.endswith(".dir") and p.parent.name == "CMakeFiles" for p in obj.parents):
            require(obj.resolve() in covered, f"No compiler dependencies for {obj}")
    require(all(p.is_file() for p in inputs), "A compiler input is not a regular file")
    return inputs


INSTALL_RULE = re.compile(
    r'file\(INSTALL DESTINATION "\$\{CMAKE_INSTALL_PREFIX\}(/[^"]+)" TYPE (FILE|DIRECTORY)'
    r'(?: RENAME "([^"]+)")? FILES((?:\s+"[^"]+")+)',
)


def mac_licence_lookup(root, made, caches, stb):
    # Follow installed headers to the original file or generated header.
    installs = [
        (made/dest.lstrip("/"), kind, rename, src)
        for script in sorted(made.rglob("cmake_install.cmake"))
        for dest, kind, rename, sources in INSTALL_RULE.findall(script.read_text())
        for src in re.findall(r'"([^"]+)"', sources)
        if dest == "/include" or dest.startswith("/include/")
    ]
    kleidi = made/"kleidiai-source"
    tracked = set(subprocess.check_output(["git", "-C", root, "ls-files", "--recurse-submodules", "-z"])
                  .decode().split("\0"))

    def generated(f, lookup):
        if f == made/"options-pinned.h":
            return lookup(root/TOKENS/"abseil-cpp")
        directory = next(p for p in f.parents if p in caches)
        source = Path(caches[directory]["CMAKE_HOME_DIRECTORY"]).resolve()
        rel = f.relative_to(directory)
        if source.is_relative_to(root) and (source/rel.parts[0]).exists():
            return lookup(source/rel.parent)
        return None

    def licence(f, lookup):
        if f.is_relative_to(kleidi) or f.is_relative_to(stb):
            return lookup(f.parent)
        if f.is_relative_to(made/"include"):
            for dest, kind, rename, src in installs:
                origin = Path(src)
                if kind == "DIRECTORY":
                    prefix = dest if src.endswith("/") else dest/origin.name
                    if not f.is_relative_to(prefix):
                        continue
                    origin /= f.relative_to(prefix)
                elif f != dest/(rename or origin.name):
                    continue
                origin = origin.resolve()
                if origin.is_file() and (origin == f or origin.read_bytes() == f.read_bytes()):
                    if origin == f:
                        if f == made/"include/executorch/runtime/core/version.h":
                            return lookup(root/"runtime/core")
                        continue
                    return licence(origin, lookup)
            return None
        if f.is_relative_to(made):
            return generated(f, lookup)
        if f.is_relative_to(root):
            require(f.relative_to(root).as_posix() in tracked, f"Untracked compiler input: {f}")
        return lookup(f.parent)

    return licence


def minimum_macos(load_commands):
    versions = []
    for block in re.split(r"(?m)^Load command \d+\s*$", load_commands):
        fields = dict(line.split(maxsplit=1) for line in block.splitlines() if len(line.split(maxsplit=1)) == 2)
        cmd = fields.get("cmd")
        if cmd == "LC_BUILD_VERSION":
            require(fields.get("platform", "").lower() in {"1", "macos"}, "Expected a macOS Mach-O")
            versions.append(fields.get("minos", ""))
        elif cmd == "LC_VERSION_MIN_MACOSX":
            versions.append(fields.get("version", ""))
    require(len(versions) == 1 and re.fullmatch(r"\d+\.\d+(?:\.\d+)?", versions[0]),
            "Expected one minimum macOS version in Mach-O load commands")
    return versions[0]


def system_libraries(otool_output):
    for line in otool_output.splitlines()[1:]:
        match = re.fullmatch(r"\s*(/.*?) \(compatibility version .+\)", line)
        require(match, f"Unexpected dylib entry: {line.strip()}")
        path = Path(match[1])
        require(".." not in path.parts and any(base in path.parents for base in (Path("/usr/lib"), Path("/System/Library"))),
                f"Non-system dylib: {path}")


def inspect_mac_binary(p):
    require(command("lipo", "-archs", p).split() == ["arm64"], f"{p.name}: expected arm64 only")
    minimum = minimum_macos(command("otool", "-l", p))
    system_libraries(command("otool", "-L", p))
    subprocess.run(["codesign", "--verify", "--strict", p], check=True)
    data = p.read_bytes()
    return {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data), "minimum_macos": minimum}


def xcode_includes():
    sdk = Path(command("xcrun", "--sdk", "macosx", "--show-sdk-path")).resolve(strict=True)
    clang = Path(command("xcrun", "--find", "clang")).resolve(strict=True)
    resource = Path(command("xcrun", "clang", "-print-resource-dir")).resolve(strict=True)
    return sdk, resource/"include", clang.parent.parent/"include"


def stage_mac(build, out):
    root, bench = build/"src/executorch", build/"bench"
    made = root/"cmake-out"
    glue = bench/"scripts/executorch/gemma4_runner"
    stb = made/"examples/models/gemma4/_deps/stb-src"
    clean(bench)
    clean(root, COMMIT)
    require(git(root, "rev-parse", f"refs/tags/{TAG}^{{commit}}") == COMMIT, f"Wrong {TAG} tag")
    populated(git(root, "submodule", "status", "--recursive"))
    clean(stb, STB_COMMIT)
    check_kleidiai(made)
    require(sys.version_info[:2] == (3, 12), "Expected Python 3.12 in venv")
    torch_version = command(sys.executable, "-I", "-c", 'from importlib.metadata import version; print(version("torch"))')
    require(torch_version.split("+")[0] == "2.14.0", f"Expected torch 2.14.0, got {torch_version}")

    caches = {p.parent: cache_values(p.parent) for p in made.rglob("CMakeCache.txt")}
    cache_dirs = [made, *(made/"examples/models"/d for d in MAC_RUNNERS.values())]
    for directory, source in zip(cache_dirs, (root, root/"examples/models/llama", glue), strict=True):
        options = caches.get(directory, {})
        require(options.get("CMAKE_GENERATOR") == "Unix Makefiles", f"{directory}: expected a Unix Makefiles build")
        require(Path(options["CMAKE_HOME_DIRECTORY"]).resolve() == source and options.get("CMAKE_BUILD_TYPE") == "Release",
                f"{directory}: expected a Release build from {source}")
    for directory, key in zip(cache_dirs, ("CMAKE_INSTALL_PREFIX", "CMAKE_FIND_ROOT_PATH", "ET_CMAKE_OUT"), strict=True):
        require(Path(caches[directory].get(key, "")).resolve() == made, f"{directory}: {key} must point to {made}")
    for name in ("XNNPACK", "COREML", "KERNELS_TORCHAO"):
        require(caches[made].get(f"EXECUTORCH_BUILD_{name}") == "ON", f"Expected EXECUTORCH_BUILD_{name}=ON")

    files = mac_dependencies(made, caches)
    required = [root/"examples/models/llama/main.cpp", root/"examples/models/gemma4/e2e_runner.cpp",
                root/"examples/models/gemma4/runner/gemma4_runner.cpp", glue/"stb_impl.c", stb/"stb_image.h"]
    require(set(required) <= files, "Missing compiler dependencies for the two runners")
    for component in (root/EIGEN, root/"backends/apple/coreml", root/"third-party/ao", made/"kleidiai-source"):
        require(any(f.is_relative_to(component) for f in files), f"No compiler inputs from {component}")
    check_bench_inputs(bench, files)
    includes = xcode_includes()
    texts, notices = licence_texts(build, root, files, lambda f: any(f.is_relative_to(p) for p in includes),
                                   mac_licence_lookup(root, made, caches, stb), mac=True)
    # https://www.unicode.org/license.txt
    terms = Path(__file__).with_name("unicode-license-v3.txt").read_text()
    texts["Unicode data for RE2 and PCRE2"] = unicode_notice(root, terms)
    write_notices(out, texts, notices, TAG, COMMIT, git(root, "rev-parse", "HEAD:" + EIGEN))

    info = {
        "engine": "executorch",
        "backend": "xnnpack",
        "source_url": SOURCE_URL,
        "tag": TAG,
        "commit": COMMIT,
        "xcode_version": command("xcodebuild", "-version"),
        "cmake_version": ".".join(caches[made][f"CMAKE_CACHE_{part}_VERSION"] for part in ("MAJOR", "MINOR", "PATCH")),
        "cmake_cache": {
            str(d.relative_to(root)/"CMakeCache.txt"): dict(CACHE_OPTION.findall((d/"CMakeCache.txt").read_text()))
            for d in cache_dirs
        },
        "runners": {},
    }
    for name, folder in MAC_RUNNERS.items():
        binary = made/"examples/models"/folder/name
        require(binary.is_file() and not binary.is_symlink() and binary.stat().st_mode & 0o111,
                f"{binary}: expected a regular executable")
        shutil.copyfile(binary, out/name)
        (out/name).chmod(0o755)
        info["runners"][name] = inspect_mac_binary(out/name)
    write_metadata(out, info, build)
    checksums = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in sorted(out.iterdir()))
    (out/"SHA256SUMS").write_text(checksums)
    check_paths(out, MAC_HOME_PATH)
    print(len(texts), "licence texts")


def mac_archive(package, archive, runners):
    with archive.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6) as zipped:
        with tarfile.open(fileobj=zipped, mode="w|", format=tarfile.USTAR_FORMAT) as tar:
            # TarInfo defaults to zero IDs and mtime.
            directory = tarfile.TarInfo(package.name)
            directory.type = tarfile.DIRTYPE
            directory.mode = 0o755
            tar.addfile(directory)
            for p in sorted(package.iterdir()):
                member = tarfile.TarInfo(f"{package.name}/{p.name}")
                member.mode = 0o755 if p.name in runners else 0o644
                with p.open("rb") as stream:
                    member.size = p.stat().st_size
                    tar.addfile(member, stream)


def package_mac(build):
    name = f"executorch-{TAG}-macos-arm64-xnnpack"
    out = build/f"pkg-executorch-{TAG}-mac"
    with tempfile.TemporaryDirectory(dir=build, prefix="pack.") as tmp:
        package = Path(tmp)/name
        package.mkdir()
        stage_mac(build, package)
        archive = Path(tmp)/f"{name}.tar.gz"
        mac_archive(package, archive, MAC_RUNNERS)
        checksum = Path(tmp)/f"{archive.name}.sha256"
        summary = f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}\n"
        checksum.write_text(summary)
        out.mkdir(exist_ok=True)
        archive.replace(out/archive.name)
        checksum.replace(out/checksum.name)
        print(summary, end="")


if __name__ == "__main__":
    if sys.argv[1] == "android":
        stage_android(sys.argv[2:])
    else:
        require(sys.argv[1] == "mac" and len(sys.argv) == 3, "Usage: release_package.py mac <build root>")
        package_mac(Path(sys.argv[2]))

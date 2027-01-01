"""Stage ExecuTorch release files for the Android, macOS and Linux packers."""

import gzip
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from functools import cache
from pathlib import Path

TAG = "v1.6.0"
COMMIT = "4776f71b6f0daa5dfc7d758d5836fc1cc0d40154"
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
KLEIDIAI_PIN = "backends/xnnpack/third-party/XNNPACK/cmake/DownloadKleidiAI.cmake"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def command(*args, env=None):
    return subprocess.check_output(args, text=True, env=env).rstrip()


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


def kleidiai(root, made):
    """The source that this build used, checked against the archive that XNNPACK pins."""
    declared = re.search(r"/kleidiai-(\w+)\.zip\s+URL_HASH SHA256=([0-9a-f]{64})", (root/KLEIDIAI_PIN).read_text())
    require(declared, f"Check how {KLEIDIAI_PIN} names its archive")
    revision, digest = declared.groups()
    fetched = made/"kleidiai-download"
    # XNNPACK downloads it, or from v1.7.0 on ExecuTorch does and hands the folder over.
    kleidi, archive = made/"kleidiai-source", fetched/f"kleidiai-prefix/src/kleidiai-{revision}.zip"
    if not archive.exists():
        kleidi, archive = fetched/f"kleidiai-{revision}", fetched/"kleidiai.zip"
    archive = archive.read_bytes()
    require(hashlib.sha256(archive).hexdigest() == digest, "Wrong KleidiAI archive")
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        entries = {kleidi/n.partition("/")[2]: n for n in z.namelist()}
        require(entries.keys() == {kleidi, *kleidi.rglob("*")} and all(
            not p.is_symlink() and (p.is_dir() if n.endswith("/") else p.is_file() and p.read_bytes() == z.read(n))
            for p, n in entries.items()), "Modified KleidiAI source")
    return kleidi


def depfiles(made):
    return [d for d in made.rglob("*.d") if d.name != "link.d"]


def check_bench_inputs(bench, files, required=(), runners=()):
    compiled = sorted(f.relative_to(bench) for f in files if bench in f.parents)
    require(set(required) <= {p.name for p in compiled}, "Missing compiled bench inputs")
    for name in PASS_RUNNERS.keys() & set(runners):
        require({bench/"android/executorch"/f for f in (name+".cpp", "passes.h")} <= files,
                f"Missing compiled bench inputs for {name}")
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


KERNEL_NOTICE = re.compile(r"copyright|©|\(c\)|licen[cs]|permission|redistribut|all rights reserved|warrant|"
                           r"SPDX|terms of use|public domain|attribution|authored by|https?://", re.I)


def kernel_notice(text):
    # Keep whole comments, including other owners on the lines after Apple's copyright.
    return "\n\n".join(c for c in COMMENT.findall(text) if c and KERNEL_NOTICE.search(c)
                       and not re.fullmatch(r"Copyright (?:© |\(c\) )?[\d, -]+Apple Inc\.", normalized(c), re.I))


def check_mlx_texts(texts, packaged, check=require):
    check(texts.get(MLX+"/LICENSE"), "Missing MLX licence")
    for name, markers in (("cexpf.h", ("NVIDIA Corporation", "Filipe RNC Maia", "Apache License, Version 2.0")),
                          ("expm1f.h", ("Norbert Juffa", "Redistribution and use"))):
        body = texts.get(MLX_KERNELS+name, "")
        check(all(m in body for m in markers) and body in packaged, f"Missing licence: {MLX_KERNELS}{name}")


def gcc_licences():
    for name in ("COPYING.RUNTIME", "COPYING3"):
        yield "GCC/"+name, (Path(__file__).with_name("gcc")/name).read_text().strip()


def source_licences(root, mlx=False, linux=False):
    """Include standalone terms even for sources absent from compiler depfiles."""
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]/"android/scripts"))
    from third_party_licenses import LICENSE_FILE
    for name in git(root, "ls-files", "--recurse-submodules", "-z").split("\0"):
        parts = Path(name).parts
        if "docs" not in parts and any(map(LICENSE_FILE.fullmatch, parts)):     # a page of a manual about the licence is not its text
            yield name, (root/name).read_text().strip()
        elif mlx and name.startswith(MLX_KERNELS):
            # The compiler lists generated JIT files, and no inputs of mlx.metallib.
            body = kernel_notice((root/name).read_text())
            if body:
                yield name, body
    if mlx:
        for name in MLX_DEPS:
            yield name, (root/name).read_text().strip()
    if linux:
        # libstdc++ and libgcc are linked into the programs.
        yield from gcc_licences()


def licence_heading(name):
    return "=" * 78 + f"\n{name}\n" + "=" * 78 + "\n"


def write_notices(out, texts, notices, tag, commit, rev, mlx_commit=None, gcc=None):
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
            o.write(licence_heading(name) + (f"(the same text as {seen[body]})" if body in seen else body) + "\n\n")
            seen.setdefault(body, name)
    (out/"NOTICE.txt").write_text(notice(tag, commit, rev, mlx_commit, gcc))


def notice(tag, commit, rev, mlx_commit=None, gcc=None):
    kleidi = "Copyright Arm Limited and/or its affiliates."
    attribution = ("Llama 2 is licensed under the LLAMA 2 Community License, "
                   "Copyright (c) Meta Platforms, Inc. All Rights Reserved.")
    if tag == TAG and not mlx_commit:
        attribution = " "+attribution.replace("2 Community", "2\nCommunity")+" "
    else:
        attribution = "\n"+attribution+"\n"
        kleidi = ("Copyright Arm Limited and/or its affiliates, Fujitsu Limited, Meta Platforms, Inc. and affiliates,\n"
                  "Qualcomm Technologies, Inc. Apache License 2.0.")
    backend = (f"MLX from https://github.com/ml-explore/mlx/tree/{mlx_commit} with the patches in ExecuTorch's backends/mlx/patches."
               if mlx_commit else "KleidiAI: "+kleidi)
    if gcc:
        backend += (f"\n\nThe programs contain libstdc++ and libgcc of GCC {gcc}. Copyright Free Software Foundation, Inc.\n"
                    "GNU General Public License, version 3 or later, with the GCC Runtime Library Exception, version 3.1.")
    return f"""The licence texts are in THIRD_PARTY_LICENSES.txt.

ExecuTorch {tag}: {SOURCE_URL}/tree/{commit}

Eigen is under the Mozilla Public License 2.0. Its source, unmodified, is at
https://gitlab.com/libeigen/eigen/-/tree/{rev}

{backend}

ExecuTorch's examples/models/llama directory carries the Llama 2 license:{attribution}No model weights are in this archive.
"""


def write_metadata(out, info, build, ndk=None, linux=False):
    if info["requested_tag" if ndk else "tag"] != TAG or info["backend"] == "mlx" or linux:
        info["bench_commit"] = git(build/"bench", "rev-parse", "HEAD")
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
    kleidiai(root, made)

    deps = depfiles(made)
    require(len(deps) > 500, f"Only {len(deps)} compiler dependency files: incomplete build")
    paths = set()
    for d in deps:
        rules = list(make_rules(d.read_text()))
        require(rules, f"No compiler dependencies in {d}")
        for _, inputs in rules:
            paths.update(inputs)
    files = {(made/p).resolve(strict=True) for p in paths}
    check_bench_inputs(bench, files, ("stb_impl.c", "et_native_bench.cpp"), runners)
    for name, folder, maker in (("et_llama_passes", "llama", "llama_main"),
                                ("et_gemma4_passes", "gemma4_e2e_runner", "gemma4_e2e_runner")):
        if name in runners:
            same_options(made/"examples/models"/folder, name, maker)
    texts, notices = licence_texts(
        build, root, files,
        lambda f: ndk in f.parents or Path("/usr") in f.parents,
        lambda f, lookup: lookup(root/f.parent.relative_to(made)) if made in f.parents else None,
    )
    texts["android-ndk/NOTICE"] = (ndk/"toolchains/llvm/prebuilt/linux-x86_64/NOTICE").read_text().strip()
    platform = (ndk/"NOTICE").read_text().strip()
    texts["Unicode data for RE2 and PCRE2"] = unicode_notice(root, platform)
    texts["android-ndk/NOTICE (platform)"] = platform
    if tag != TAG:
        texts.update(source_licences(root))
    write_notices(out, texts, notices, tag, commit, rev)
    write_metadata(out, info, build, ndk)
    check_paths(out)
    print(len(texts), "licence texts")


MAC_RUNNERS = {"llama_main": "llama", "gemma4_e2e_runner": "gemma4"}
PASS_RUNNERS = {"et_llama_passes": "llama", "et_gemma4_passes": "gemma4"}
MLX = "backends/mlx/third-party/mlx"
MLX_KERNELS = MLX+"/mlx/backend/metal/kernels/"
# SHA-256 of the stripped licence texts for fmt 12.1.0 and metal-cpp 26 in the Mac build.
MLX_DEPS = {
    "cmake-out-mlx/backends/mlx/mlx/_deps/fmt-src/LICENSE": "1cfe44ac3dc040f71caf614ec14a79f63e3ec67c979b5d1e03184c419848c6cd",
    "cmake-out-mlx/backends/mlx/mlx/_deps/metal_cpp-src/LICENSE.txt": "7eb8c4a5034d75d19bbf684f995f997d69c99f1cb89161ec04f6d07286af8350",
}
METALLIB = "mlx.metallib"
LLAMA_PROGRAMS = {"llama_main", "et_llama_passes"}


def mlx_options(caches):
    paths = ["cmake-out-mlx/"+d+"CMakeCache.txt" for d in ("", "examples/models/llama/", "backends/mlx/mlx/")]
    if not isinstance(caches, dict) or caches.keys() != set(paths) or not all(isinstance(c, dict) for c in caches.values()):
        return False
    build, llama, lib = (caches[p] for p in paths)
    enabled = ("MLX", "EXTENSION_LLM_RUNNER", "KERNELS_LLM", "KERNELS_OPTIMIZED", "KERNELS_QUANTIZED")
    return (all(c.get("CMAKE_BUILD_TYPE") == "Release" and c.get("CMAKE_OSX_DEPLOYMENT_TARGET") == "14.0"
                for c in caches.values())
            and all(build.get("EXECUTORCH_BUILD_"+b) == "ON" for b in enabled)
            and all(build.get(k) == llama.get(k, "OFF") == lib.get(k, "OFF") == "OFF"
                    for k in ("EXECUTORCH_BUILD_XNNPACK", "EXECUTORCH_BUILD_COREML"))
            and llama.get("EXECUTORCH_BUILD_MLX") == "ON"
            and lib.get("MLX_BUILD_METAL") == lib.get("MLX_METAL_JIT") == "ON" and lib.get("MLX_BUILD_CPU") == "OFF")


def mlx_backend(data):
    return re.search(rb"\bMLXBackend\b", data) and b"XnnpackBackend" not in data and b"CoreMLBackend" not in data


def same_options(work, program, maker):
    """Require one set of compiler and linker options for both, read from the files that CMake wrote for make."""
    def options(name):
        folder = work/"CMakeFiles"/(name+".dir")
        flags = (folder/"flags.make").read_text().splitlines()
        words = [w for line in flags if not line.startswith("#") for w in make_words(line)]
        words += [w for w in shlex.split((folder/"link.txt").read_text())
                  if not (w.endswith(".o") and ".." not in Path(w).parts and (work/w).is_relative_to(folder))]
        # Compare each source's options, including the two different main files.
        main = {"llama_main": "main.cpp", "gemma4_e2e_runner": "e2e_runner.cpp"}.get(name, name+".cpp")
        source = re.compile(rf"^(?!-)(?:[^=]*/)?{re.escape(main)}(?=$|\.o(?:[._]|$))")
        rules = (folder/"build.make").read_text().replace("\\\n", " ").splitlines()
        custom = [make_words(line) for line in flags if line.startswith("# Custom ")]
        custom += [shlex.split(line) for line in rules if re.search(r"\s-c\s", line)]
        words += sorted(shlex.join(source.sub("MAIN", w) for w in line) for line in custom)
        # Only what is named after the program itself: on Android the folder of the build has the maker's name too.
        return ["PROGRAM" if w == name else w.replace(f"CMakeFiles/{name}.dir/", "CMakeFiles/PROGRAM.dir/") for w in words]
    ours, theirs = options(program), options(maker)
    require(ours == theirs, f"{program} is not built like {maker}: {sorted(set(ours) ^ set(theirs)) or 'another order'}")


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


def mac_licence_lookup(root, made, caches, stb, kleidi):
    # Follow installed headers to the original file or generated header.
    installs = [
        (made/dest.lstrip("/"), kind, rename, src)
        for script in sorted(made.rglob("cmake_install.cmake"))
        for dest, kind, rename, sources in INSTALL_RULE.findall(script.read_text())
        for src in re.findall(r'"([^"]+)"', sources)
        if dest == "/include" or dest.startswith("/include/")
    ]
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
        if any(p and f.is_relative_to(p) for p in (kleidi, stb)):
            return lookup(f.parent)
        if made.name == "cmake-out-mlx":
            if f.parent == root/"backends/mlx/runtime" and f.name in ("schema_generated.h", "MLXLoader.cpp", "MLXLoader.h"):
                return lookup(f.parent)
            if f.is_relative_to(made/"backends/mlx/mlx/_deps"):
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


def mac_libraries(p):
    header = command("otool", "-hv", p)
    loads = command("otool", "-l", p)
    # otool -L would also list a dylib's own install name.
    require(re.findall(r"(?m)^\s*MH_MAGIC_64\s+ARM64\s+\S+\s+\S+\s+(\w+)", header) == ["EXECUTE"]
            and "LC_ID_DYLIB" not in loads, f"{p.name}: expected an arm64 Mach-O executable")
    output = command("otool", "-L", p)
    system_libraries(output)
    return minimum_macos(loads), [line.strip().split(" (")[0] for line in output.splitlines()[1:]]


GLIBC_LIBS = {"libc.so.6", "libm.so.6", "libmvec.so.1", "libpthread.so.0", "libdl.so.2", "librt.so.1",
              "libresolv.so.2", "libutil.so.1", "ld-linux-x86-64.so.2"}


def glibc_version(text):
    return tuple(map(int, text.split(".")))


def linux_libraries(path, check=require, env=None):
    out = command("readelf", "-W", "-h", "-l", "-d", "-V", "-n", path, env=env)
    check(re.search(r"Class:\s+ELF64\b", out) and re.search(r"Machine:\s+Advanced Micro Devices X86-64\b", out)
          and re.search(r"Type:\s+(?:EXEC|DYN)\b", out)
          and re.findall(r"Requesting program interpreter: (.*?)\]", out) == ["/lib64/ld-linux-x86-64.so.2"],
          f"{path.name}: expected an x86-64 Linux executable")
    # ExecuTorch's own build adds the folder of the program. Any other place to look for libraries is ours or the machine's.
    places = re.findall(r"\((?:RPATH|RUNPATH)\)(.*)", out)
    check(all(re.fullmatch(r"\s*Library r(?:un)?path: \[\$ORIGIN\]\s*", p) for p in places), f"{path.name}: unexpected RPATH or RUNPATH")
    for isa in re.findall(r"x86 ISA needed: (.*)", out):
        check(isa.strip() == "x86-64-baseline", f"{path.name}: needs {isa}")
    libs = sorted(re.findall(r"\(NEEDED\).*?\[(.*?)\]", out))
    check("libc.so.6" in libs and set(libs) <= GLIBC_LIBS, f"{path.name}: unexpected NEEDED libraries {libs}")
    versions = re.findall(r"Name: GLIBC_(\S+)", out)
    check(versions and all(re.fullmatch(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?", v) for v in versions),
          f"{path.name}: missing or unknown GLIBC symbol version")
    minimum = max(versions, key=glibc_version)
    check(glibc_version(minimum) <= (2, 39), f"{path.name}: needs glibc {minimum}, above 2.39")
    return minimum, libs


def baseline(flags):
    kept = ("-march=x86-64", "-m64", "-mmmx", "-msse", "-msse2", "-mfpmath=sse", "-mshstk")
    return all(f in kept or f.startswith(("-mtune=", "-mno-")) for f in flags if f.startswith("-m"))


# These two libraries look at the processor before they use their faster code.
CHOOSES_AT_RUN_TIME = ("xnnpack-microkernels-prod.dir", "random_internal_randen_hwaes.dir", "random_internal_randen_hwaes_impl.dir")


def linux_options(caches):
    if not isinstance(caches, dict) or not all(isinstance(c, dict) for c in caches.values()):
        return False
    for cache in caches.values():
        flags = str(cache.get("CMAKE_CXX_FLAGS", "")).split()
        link = str(cache.get("CMAKE_EXE_LINKER_FLAGS", "")).split()
        if ("-march=x86-64" not in flags or not baseline(flags + link + str(cache.get("CMAKE_C_FLAGS", "")).split())
                or not {"-static-libstdc++", "-static-libgcc"} <= set(link)):
            return False
    build = caches.get("cmake-out/CMakeCache.txt", {})
    return (set(caches) == {"cmake-out/CMakeCache.txt", "cmake-out/examples/models/llama/CMakeCache.txt"}
            and all(c.get("CMAKE_BUILD_TYPE") == "Release" and c.get("CMAKE_SKIP_RPATH") == "ON" for c in caches.values())
            and build.get("EXECUTORCH_BUILD_XNNPACK") == "ON")


def check_linux_flags(directory):
    for path in directory.rglob("flags.make"):
        for line in re.findall(r"(?m)^(?:# Custom (?:flags|options): .*?_(?:FLAGS|OPTIONS)|(?:C|CXX|ASM)_FLAGS) = (.*)$", path.read_text()):
            flags = [f for part in shlex.split(line) for f in part.split(";")]
            require("-march=native" not in flags, f"{path}: -march=native needs the build CPU")
            require(path.parent.name in CHOOSES_AT_RUN_TIME or baseline(flags), f"{path}: needs more than the x86-64 baseline")
    for path in directory.rglob("CMakeFiles/*.dir/link.txt"):
        if path.parent.name in ("llama_main.dir", "et_llama_passes.dir"):
            flags = shlex.split(path.read_text())
            require("-static-libstdc++" in flags and "-static-libgcc" in flags, f"{path}: expected static C++ and GCC libraries")
            require("-march=x86-64" in flags and baseline(flags), f"{path}: expected the x86-64 baseline")


def inspect_mac_binary(p):
    require(command("lipo", "-archs", p).split() == ["arm64"], f"{p.name}: expected arm64 only")
    minimum, _ = mac_libraries(p)
    subprocess.run(["codesign", "--verify", "--strict", p], check=True)
    data = p.read_bytes()
    return {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data), "minimum_macos": minimum}


def xcode_includes():
    sdk = Path(command("xcrun", "--sdk", "macosx", "--show-sdk-path")).resolve(strict=True)
    clang = Path(command("xcrun", "--find", "clang")).resolve(strict=True)
    resource = Path(command("xcrun", "clang", "-print-resource-dir")).resolve(strict=True)
    return sdk, resource/"include", clang.parent.parent/"include"


def stage_mac(build, out, tag=TAG, commit=COMMIT, pin="2.15.0", mlx=False, linux=False):
    root, bench = build/"src/executorch", build/"bench"
    made = root/("cmake-out-mlx" if mlx else "cmake-out")
    llama = made/"examples/models/llama"
    glue = bench/"scripts/executorch/gemma4_runner"
    clean(bench)
    clean(root, commit)
    require(git(root, "rev-parse", f"refs/tags/{tag}^{{commit}}") == commit, f"Wrong {tag} tag")
    populated(git(root, "submodule", "status", "--recursive"))
    mlx_commit = stb = kleidi = None
    if mlx:
        lib = made/"backends/mlx/mlx"
        mlx_commit = git(root, "rev-parse", "HEAD:"+MLX)
        require(re.fullmatch("[0-9a-f]{40}", mlx_commit), "Missing MLX commit")
        clean(root/MLX, mlx_commit)
    elif not linux:
        stb = made/"examples/models/gemma4/_deps/stb-src"
        clean(stb, STB_COMMIT)
        kleidi = kleidiai(root, made)
    if tag == TAG:
        require(commit == COMMIT and pin == "2.15.0", "Wrong release pins")
        if not (mlx or linux):
            require(sys.version_info[:2] == (3, 12), "Expected Python 3.12 in venv")
    torch_version = command(sys.executable, "-I", "-c", 'from importlib.metadata import version; print(version("torch"))')
    require(torch_version.split("+")[0] == pin, f"Expected torch {pin}, got {torch_version}")

    caches = {p.parent: cache_values(p.parent) for p in made.rglob("CMakeCache.txt")}
    projects = {made: (root, "CMAKE_INSTALL_PREFIX"), llama: (root/"examples/models/llama", "CMAKE_FIND_ROOT_PATH")}
    if mlx:
        projects[lib] = (root/MLX, None)
    elif not linux:
        projects[made/"examples/models/gemma4"] = (glue, "ET_CMAKE_OUT")
    for directory, (source, key) in projects.items():
        options = caches.get(directory, {})
        require(options.get("CMAKE_GENERATOR") == "Unix Makefiles", f"{directory}: expected a Unix Makefiles build")
        require(Path(options["CMAKE_HOME_DIRECTORY"]).resolve() == source and options.get("CMAKE_BUILD_TYPE") == "Release",
                f"{directory}: expected a Release build from {source}")
        if key:
            require(Path(options.get(key, "")).resolve() == made, f"{directory}: {key} must point to {made}")
    if linux:
        check_linux_flags(made)
    elif not mlx:
        for name in ("XNNPACK", "COREML", "KERNELS_TORCHAO"):
            require(caches[made].get(f"EXECUTORCH_BUILD_{name}") == "ON", f"Expected EXECUTORCH_BUILD_{name}=ON")

    files = mac_dependencies(made, caches)
    binaries = {n: made/"examples/models"/d/n for n, d in MAC_RUNNERS.items() if not (mlx or linux) or n in LLAMA_PROGRAMS}
    for name, folder in PASS_RUNNERS.items():
        binary = build/"passes"/name
        if mlx or linux:
            if name not in LLAMA_PROGRAMS:
                continue
        elif tag == TAG or not binary.exists():
            continue
        work = binary.parent/"build/examples/models"/folder
        maker = next(n for n, d in MAC_RUNNERS.items() if d == folder)
        require((work/maker).read_bytes() == binaries[maker].read_bytes(), f"{name}: different build of {maker}")
        require((work/name).read_bytes() == binary.read_bytes(), f"{name}: different pass program")
        same_options(work, name, maker)
        caches[work] = cache_values(work)
        if linux:
            check_linux_flags(work)
            require(caches[work].get("CMAKE_SKIP_RPATH") == "ON"
                    and Path(caches[work]["CMAKE_FIND_ROOT_PATH"]).resolve() == made, "Wrong Linux pass build")
        if mlx:
            require(caches[work].get("EXECUTORCH_BUILD_MLX") == "ON"
                    and Path(caches[work]["CMAKE_FIND_ROOT_PATH"]).resolve() == made, "Wrong MLX pass build")
        files.update(mac_dependencies(work, caches))
        binaries[name] = binary
    required = [root/"examples/models/llama/main.cpp"]
    if linux:
        components = [root/EIGEN, root/"backends/xnnpack"]
    elif mlx:
        components = [root/EIGEN, root/MLX]
    else:
        required.extend([root/"examples/models/gemma4/e2e_runner.cpp", root/"examples/models/gemma4/runner/gemma4_runner.cpp",
                         glue/"stb_impl.c", stb/"stb_image.h"])
        components = [root/EIGEN, root/"backends/apple/coreml", root/"third-party/ao", kleidi]
    require(set(required) <= files, "Missing compiler dependencies for the two runners")
    for component in components:
        require(any(f.is_relative_to(component) for f in files), f"No compiler inputs from {component}")
    check_bench_inputs(bench, files, runners=binaries)
    includes = (Path("/usr"),) if linux else xcode_includes()
    texts, notices = licence_texts(build, root, files, lambda f: any(f.is_relative_to(p) for p in includes),
                                   mac_licence_lookup(root, made, caches, stb, kleidi), mac=True)
    # https://www.unicode.org/license.txt
    terms = Path(__file__).with_name("unicode-license-v3.txt").read_text()
    texts["Unicode data for RE2 and PCRE2"] = unicode_notice(root, terms)
    if tag != TAG or mlx or linux:
        texts.update(source_licences(root, mlx, linux))
    write_notices(out, texts, notices, tag, commit, git(root, "rev-parse", "HEAD:" + EIGEN), mlx_commit,
                  command("g++", "-dumpfullversion") if linux else None)
    if mlx:
        check_mlx_texts(texts, (out/"THIRD_PARTY_LICENSES.txt").read_text())

    info = {
        "engine": "executorch",
        "backend": "mlx" if mlx else "xnnpack",
        "source_url": SOURCE_URL,
        "tag": tag,
        "commit": commit,
        **({"gcc_version": command("g++", "-dumpfullversion")} if linux else {"xcode_version": command("xcodebuild", "-version")}),
        "cmake_version": ".".join(caches[made][f"CMAKE_CACHE_{part}_VERSION"] for part in ("MAJOR", "MINOR", "PATCH")),
        "cmake_cache": {
            str(d.relative_to(root)/"CMakeCache.txt"): dict(CACHE_OPTION.findall((d/"CMakeCache.txt").read_text()))
            for d in projects
        },
        "runners": {},
    }
    if linux or mlx:
        keys = ("CMAKE_SKIP_RPATH CMAKE_C_FLAGS CMAKE_CXX_FLAGS CMAKE_EXE_LINKER_FLAGS" if linux else
                "CMAKE_OSX_DEPLOYMENT_TARGET EXECUTORCH_BUILD_MLX ET_MIN_LOG_LEVEL MLX_BUILD_METAL MLX_BUILD_CPU MLX_METAL_JIT")
        for directory, record in zip(projects, info["cmake_cache"].values()):
            record.update({k: caches[directory][k] for k in keys.split() if k in caches[directory]})
    if linux:
        require(linux_options(info["cmake_cache"]), "Wrong Linux XNNPACK options")
    if mlx:
        require(mlx_options(info["cmake_cache"]), "Wrong MLX options for macOS 14.0")
        shader = llama/METALLIB
        data = shader.read_bytes()
        require(not shader.is_symlink() and len(data) >= 88 and data.startswith(b"MTLB") and data == (made/"lib"/METALLIB).read_bytes()
                == (lib/"mlx/backend/metal/kernels"/METALLIB).read_bytes(), "Wrong mlx.metallib")
        (out/METALLIB).write_bytes(data)
        info.update(mlx_commit=mlx_commit, metallib=dict(sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data)))
    for name, binary in binaries.items():
        require(binary.is_file() and not binary.is_symlink() and binary.stat().st_mode & 0o111,
                f"{binary}: expected a regular executable")
        shutil.copyfile(binary, out/name)
        (out/name).chmod(0o755)
        if linux:
            minimum, libs = linux_libraries(out/name)
            data = (out/name).read_bytes()
            info["runners"][name] = dict(sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data),
                                         minimum_glibc=minimum, needed=libs)
        else:
            info["runners"][name] = inspect_mac_binary(out/name)
        if mlx:
            require(mlx_backend(binary.read_bytes()), f"Wrong backend in {name}")
            require(info["runners"][name]["minimum_macos"] == "14.0", f"Wrong deployment target in {name}")
    write_metadata(out, info, build, linux=linux)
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


def package_dir(tag, android, mlx=False, linux=False):
    if linux:
        return f"pkg-executorch-{tag}-linux"
    return f"pkg-executorch-{tag}" + ("-mac-mlx" if mlx else "" if android else "-mac")


def stem(tag, android, mlx=False, linux=False):
    if linux:
        return f"executorch-{tag}-linux-x64-xnnpack"
    return f"executorch-{tag}-{'android' if android else 'macos'}-arm64-{'mlx' if mlx else 'xnnpack'}"


def package_mac(build, tag=TAG, commit=COMMIT, pin="2.15.0"):
    mlx = os.getenv("ET_PACKAGE") == "1" and os.getenv("ET_BACKEND") == "mlx"
    linux = os.getenv("ET_TARGET") == "linux"
    name = stem(tag, False, mlx, linux)
    out = build/package_dir(tag, False, mlx, linux)
    with tempfile.TemporaryDirectory(dir=build, prefix="pack.") as tmp:
        package = Path(tmp)/name
        package.mkdir()
        stage_mac(build, package, tag, commit, pin, mlx, linux)
        archive = Path(tmp)/f"{name}.tar.gz"
        mac_archive(package, archive, MAC_RUNNERS.keys() | PASS_RUNNERS.keys())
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
        require(sys.argv[1] == "mac" and len(sys.argv) in (3, 6), "Usage: release_package.py mac <build root> [tag commit torch-pin]")
        package_mac(Path(sys.argv[2]), *sys.argv[3:])

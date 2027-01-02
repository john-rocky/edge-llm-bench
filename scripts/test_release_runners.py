"""Exercise the release command and both shell recipes without a network or a compiler."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile

if sys.argv[1:2] != ["fake"]:      # each call of a stand-in tool starts this file again: it does without this slow import
    from unittest.mock import patch

TOP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOP/"scripts/executorch"))
import release_runners as rr
from release_runners import pack, sha, INFO, SUMS

TAG = "v1.7.0"
PIN = "2.16.0"  # invented for the fixture
REV = "a" * 40
BENCH = "b" * 40
OLD = pack.TAG
LLAMA = "llama_main"
TERMS = "LLAMA 2 COMMUNITY LICENSE AGREEMENT\nFirst clause\nMiddle clause\nLast clause"
GEMMA = "gemma4_e2e_runner"
MLX = "backends/mlx/third-party/mlx"
SHADERS = "mlx.metallib"
METAL_DATA = "MTLB data" + "."*100
KERNELS = {
    "cexpf.h": "// Copyright © 2025 Apple Inc.\n// Copyright © 2008-2013 NVIDIA Corporation\n"
               "// Copyright © 2013 Filipe RNC Maia\n//\n// Licensed under the Apache License, Version 2.0\n// Final clause",
    "expm1f.h": "// Copyright (c) 2015-2023 Norbert Juffa\n// Redistribution and use in source and binary forms\n// Disclaimer",
    "steel/example.metal": "/* Copyright © Another contributor */",
    "steel/other.h": "// SPDX-License-Identifier: BSD-2-Clause",
}
FETCHED = {"cmake-out-mlx/backends/mlx/mlx/_deps/fmt-src/LICENSE": "fmt terms\nOptional exception",
           "cmake-out-mlx/backends/mlx/mlx/_deps/metal_cpp-src/LICENSE.txt": "Apache License\nApple terms"}
DEP_HASHES = {name: hashlib.sha256(body.encode()).hexdigest() for name, body in FETCHED.items()}
MULTI = "et_llama_passes"
PASSES = {"et_llama_passes": LLAMA, "et_gemma4_passes": GEMMA}
PASS_FLAGS = "model_path tokenizer_path max_new_tokens temperature cpu_threads passes rest"
FLAGS = {LLAMA: "model_path tokenizer_path prompt max_new_tokens prompt_file temperature cpu_threads",
         GEMMA: "model_path tokenizer_path prompt max_new_tokens temperature cpu_threads",
         "et_native_bench": "model_path tokenizer_path prefill_tokens decode_tokens cpu_threads",
         MULTI: PASS_FLAGS+" prompt_file", "et_gemma4_passes": PASS_FLAGS+" prompt"}
MODELS = "examples/models"
INPUTS = ["llama/main.cpp", "gemma4/e2e_runner.cpp", "gemma4/runner/gemma4_runner.cpp"]


def write(path, text="fixture\n", executable=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if executable:
        path.chmod(0o755)


def original(android):
    host = "android" if android else "macos"
    folder = TOP/f"releases/records/{host}-executorch-{OLD}"/rr.stem(OLD, android)
    return json.loads((folder/INFO).read_text())


def source(path):
    write(path/"torch_pin.py", 'TORCH_VERSION = "' + PIN + '"\n')
    write(path/"CMakeLists.txt")
    for name in ["llama/CMakeLists.txt", *INPUTS]:
        write(path/MODELS/name)
    write(path/"LICENSE", "Terms of the main project")
    write(path/"extras/NOTICE.md", "Terms of an extra library")
    write(path/"extras/docs/home/license.md", "A page of the manual")
    write(path/pack.FP16, "Permission is hereby granted")
    write(path/pack.TOKENS/"pcre2/maint/Unicode.tables/CaseFolding.txt", "# CaseFolding-T\n# © terms_of_use.html")
    for rel in ("extension/llm/sampler/sampler.cpp", "re2/util/utf.h", "XNNPACK/src/qs8-vprelu/gen/x.c",
                "third-party/pocketfft/pocketfft_hdronly.h", pack.TOKENS+"/llama.cpp-unicode/src/unicode.cpp"):
        write(path/rel, "// Permission is hereby granted by Lucent Technologies, 2024 Intel Corporation, 2010-2024")
    write(path/"third-party/pocketfft/LICENSE", "pocketfft")
    for rel in (pack.EIGEN, "backends/apple/coreml", "third-party/ao"):
        write(path/rel/"LICENSE", f"Terms for {rel}")
        write(path/rel/"example.h")


def kleidiai(src, made, handed_over):
    """The two places where a build can keep the source and the archive."""
    name, own = "kleidiai-" + "9"*40, made/"kleidiai-download"
    folder, archive = (own/name, own/"kleidiai.zip") if handed_over else (made/"kleidiai-source", own/f"kleidiai-prefix/src/{name}.zip")
    write(folder/"kleidi.h")
    write(folder/"LICENSE", "Terms for KleidiAI")
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(name+"/", "")
        for p in folder.iterdir():
            z.write(p, f"{name}/{p.name}")
    write(src/pack.KLEIDIAI_PIN, f"  URL https://example.invalid/{name}.zip\n  URL_HASH SHA256={sha(archive)}\n")
    return folder, archive


def made_for_make(folder, name, flags="", link=""):
    """The options of a program, as CMake writes them."""
    if os.getenv("ET_TARGET") == "linux":
        link += " "+os.environ["CXXFLAGS"]+" "+os.environ["LDFLAGS"]
    source = f"home/bench/{name}.cpp" if name in PASSES else "e2e_runner.cpp" if name == GEMMA else "main.cpp"
    obj = f"CMakeFiles/{name}.dir/{source}.o"
    write(folder/"CMakeFiles"/(name+".dir")/"flags.make", f"# CMAKE generated file\nCXX_DEFINES = -DA=1\n\nCXX_INCLUDES = -I{folder}/_deps/stb-src\n\nCXX_FLAGS = -O2 -std=c++17{flags}\n")
    write(folder/"CMakeFiles"/(name+".dir")/"build.make",
          f"{obj}: /src/{source}\n\t@echo Building {obj}\n"
          f"\t/usr/bin/c++ $(CXX_DEFINES) $(CXX_INCLUDES) $(CXX_FLAGS) -MD -MT {obj} -MF {obj}.d -o {obj} -c /src/{source}\n")
    write(folder/"CMakeFiles"/(name+".dir")/"link.txt",
          f"fake-link -Wl,--dependency-file=CMakeFiles/{name}.dir/link.d {obj} -o {name} -Wl,-s{link} end")


ELF = """Class: ELF64
Type: DYN (Position-Independent Executable file)
Machine: Advanced Micro Devices X86-64
[Requesting program interpreter: /lib64/ld-linux-x86-64.so.2]
(NEEDED) Shared library: [libc.so.6]
(NEEDED) Shared library: [libm.so.6]
x86 ISA needed: x86-64-baseline
Name: GLIBC_2.9 Flags: none
Name: GLIBC_2.2.5 Flags: none
Name: GLIBC_2.39 Flags: none
"""


def elf(name):
    return ELF.replace("2.39", "2.38") if name == LLAMA else ELF


def linux_cache():
    common = dict(CMAKE_BUILD_TYPE="Release", CMAKE_SKIP_RPATH="ON", CMAKE_EXE_LINKER_FLAGS="-static-libstdc++ -static-libgcc",
                  CMAKE_CXX_FLAGS="-ffile-prefix-map=$BUILD_ROOT=. -march=x86-64")
    return {"cmake-out/CMakeCache.txt": dict(common, EXECUTORCH_BUILD_XNNPACK="ON"),
            "cmake-out/examples/models/llama/CMakeCache.txt": common}


def cmake_linux(src, made):
    assert os.environ["ET_TARGET"] == "linux"
    assert "CMAKE_TOOLCHAIN_FILE" not in os.environ
    for key in ("CFLAGS", "CXXFLAGS"):
        assert os.environ[key] == f"-ffile-prefix-map={src.parents[1]}=. -march=x86-64"
    for name, options in linux_cache().items():
        core = name == "cmake-out/CMakeCache.txt"
        options.update(CMAKE_CXX_FLAGS=os.environ["CXXFLAGS"], CMAKE_EXE_LINKER_FLAGS=os.environ["LDFLAGS"])
        options.update(CMAKE_GENERATOR="Unix Makefiles", CMAKE_HOME_DIRECTORY=src if core else src/MODELS/"llama",
                       CMAKE_CACHE_MAJOR_VERSION=4, CMAKE_CACHE_MINOR_VERSION=5, CMAKE_CACHE_PATCH_VERSION=2)
        options["CMAKE_INSTALL_PREFIX" if core else "CMAKE_FIND_ROOT_PATH"] = made
        write(src/name, "".join(f"{k}:STRING={v}\n" for k, v in options.items()))
    write(made/"lib/cmake/ExecuTorch/executorch-config.cmake")
    write(src/"backends/xnnpack/example.h")
    write(made/"all.d", f"a.o: {src}/{MODELS}/llama/main.cpp {src}/{pack.EIGEN}/example.h "
          f"{src}/backends/xnnpack/example.h /usr/bin/env")
    write(made/MODELS/"llama"/LLAMA, f"{LLAMA} {FLAGS[LLAMA]}", True)
    made_for_make(made/MODELS/"llama", LLAMA)


def mlx_cache():
    common = dict(CMAKE_BUILD_TYPE="Release", CMAKE_OSX_DEPLOYMENT_TARGET="14.0")
    return {
        "cmake-out-mlx/CMakeCache.txt": dict(common, EXECUTORCH_BUILD_MLX="ON", EXECUTORCH_BUILD_XNNPACK="OFF",
            EXECUTORCH_BUILD_COREML="OFF", EXECUTORCH_BUILD_EXTENSION_LLM_RUNNER="ON",
            EXECUTORCH_BUILD_KERNELS_LLM="ON", EXECUTORCH_BUILD_KERNELS_OPTIMIZED="ON", EXECUTORCH_BUILD_KERNELS_QUANTIZED="ON"),
        "cmake-out-mlx/backends/mlx/mlx/CMakeCache.txt": dict(common, MLX_METAL_JIT="ON", MLX_BUILD_METAL="ON", MLX_BUILD_CPU="OFF"),
        "cmake-out-mlx/examples/models/llama/CMakeCache.txt": dict(common, EXECUTORCH_BUILD_MLX="ON"),
    }


def cmake_mlx(src, made):
    lib, llama = made/"backends/mlx/mlx", made/MODELS/"llama"
    projects = [(src, "CMAKE_INSTALL_PREFIX"), (src/MLX, None), (src/MODELS/"llama", "CMAKE_FIND_ROOT_PATH")]
    for (name, values), (home, key) in zip(mlx_cache().items(), projects):
        opts = dict(values, CMAKE_GENERATOR="Unix Makefiles", CMAKE_HOME_DIRECTORY=home,
                    CMAKE_OSX_DEPLOYMENT_TARGET=os.environ["MACOSX_DEPLOYMENT_TARGET"],
                    CMAKE_CACHE_MAJOR_VERSION=4, CMAKE_CACHE_MINOR_VERSION=5, CMAKE_CACHE_PATCH_VERSION=2)
        if key:
            opts[key] = made
        write(src/name, "".join(f"{k}:STRING={v}\n" for k, v in opts.items()))
    write(src/MLX/"LICENSE", "MLX terms")
    write(src/MLX/".git")
    write(src/MLX/"mlx.cpp")
    for name, body in KERNELS.items():
        if os.environ["FAILURE"] == name:
            body = "// Copyright © 2025 Apple Inc."
        write(src/pack.MLX_KERNELS/name, '#pragma once\n'+body+'\nconst char *s = "// Copyright string literal";')
    for name, body in FETCHED.items():
        write(src/name, body)
    jit = lib/"mlx/backend/metal/jit/unary_ops.cpp"
    write(jit, 'return R"preamble(\n'+KERNELS["expm1f.h"]+'\n)preamble";')
    write(src/"backends/mlx/patches/mlx_metal_sdk_per_platform.patch")
    write(src/"backends/mlx/patches/unused.patch")
    write(src/"backends/mlx/runtime/MLXLoader.cpp")
    write(made/"lib/cmake/ExecuTorch/executorch-config.cmake")
    write(made/"all.d", f"a.o: {src}/examples/models/llama/main.cpp {src}/{MLX}/mlx.cpp {src}/{pack.EIGEN}/example.h "
          f"{src}/backends/mlx/runtime/MLXLoader.cpp {jit}")
    fallback = str(lib/"mlx/backend/metal/kernels")
    if r'-UMETAL_PATH -DMETAL_PATH=\"/dev/null/mlx.metallib\"' in os.environ["CXXFLAGS"] and os.environ["FAILURE"] != "path":
        fallback = "/dev/null/mlx.metallib"
    flags = "model_path tokenizer_path prompt max_new_tokens" if os.environ["FAILURE"] == "old options" else FLAGS[LLAMA]
    write(llama/LLAMA, f"{LLAMA} MLXBackend {flags} {fallback}", True)
    for path in (lib/"mlx/backend/metal/kernels", made/"lib", llama):
        write(path/SHADERS, "MTLB" if os.environ["FAILURE"] == "tiny" else METAL_DATA)


def cmake(root, android, tag, argv):
    src, bench = root/"src/executorch", root/"bench/scripts/executorch"
    old = original(android)
    made = src/("cmake-out-android" if android else "cmake-out")
    mlx = os.environ.get("ET_BACKEND") == "mlx"
    if mlx:
        made = src/"cmake-out-mlx"
        (root/"patched").touch()
    if "--build" in argv and "--target" in argv:
        directory = (Path.cwd()/argv[1]).resolve()
        for name in PASSES.keys() & set(argv):
            project = "llama_runner" if PASSES[name] == LLAMA else GEMMA
            glue = root/"bench/android/executorch"
            assert f"-DCMAKE_PROJECT_{project}_INCLUDE={glue}/passes.cmake" in (root.parent/"calls").read_text()
            write(directory/name, f"{name} {FLAGS[name]}" + (" MLXBackend" if mlx else ""), True)
            obj = directory/"CMakeFiles"/(name+".dir")
            other = os.environ["FAILURE"].endswith("-"+name) and os.environ["FAILURE"].split("-")[0]
            made_for_make(directory, name, " -flto" if other == "options" else "", " -lother" if other == "link" else "")
            if os.environ["FAILURE"] == name:
                print("error: changed runner interface")
                return 1   # even an executable left behind must stay out
            if os.environ["FAILURE"] != "deps-"+name:
                write(obj/"pass.d", f"pass.o: {glue}/{name}.cpp {glue}/passes.h")
            if not android:
                write(directory/"maker.d", f"maker.o: {src/MODELS/INPUTS[0]}")
                write(directory/PASSES[name], (made/MODELS/directory.name/PASSES[name]).read_text(), True)
                write(directory/"CMakeCache.txt", (made/MODELS/directory.name/"CMakeCache.txt").read_text())
                made_for_make(directory, PASSES[name])
    if (made/"CMakeCache.txt").exists():
        return
    if os.environ.get("ET_TARGET") == "linux":
        return cmake_linux(src, made)
    if mlx:
        return cmake_mlx(src, made)
    if android:
        cache = old["runners"][LLAMA]["configured"]
        cache.update(dict(f[2:].split("=") for f in old["runners"][LLAMA]["stage1_flags"] if f.startswith("-DEXECUTORCH_")))
        write(made/"CMakeCache.txt", "".join(f"{k}:STRING={v}\n" for k, v in cache.items() if v))
    else:
        folders = [(src, "CMAKE_INSTALL_PREFIX"), (src/MODELS/"llama", "CMAKE_FIND_ROOT_PATH"),
                   (bench/"gemma4_runner", "ET_CMAKE_OUT")]
        for (name, cache), (home, key) in zip(old["cmake_cache"].items(), folders):
            cache.update(CMAKE_GENERATOR="Unix Makefiles", CMAKE_HOME_DIRECTORY=home,
                         CMAKE_CACHE_MAJOR_VERSION="4", CMAKE_CACHE_MINOR_VERSION="3", CMAKE_CACHE_PATCH_VERSION="1")
            cache[key] = made
            write(src/name, "".join(f"{k}:STRING={v}\n" for k, v in cache.items()))
        write(made/"lib/cmake/ExecuTorch/executorch-config.cmake")
        for n, d in pack.MAC_RUNNERS.items():
            write(src/"cmake-out-passes/build"/MODELS/d/("et_"+d+"_passes"), "passes", True)
    stb = made/MODELS/(GEMMA if android else "gemma4")/"_deps/stb-src"
    write(stb/"stb_image.h")
    write(stb/"LICENSE", "Terms for stb")
    kleidiai(src, made, tag != OLD)
    inputs = [bench/"gemma4_runner/stb_impl.c", bench/"native_bench/et_native_bench.cpp"]
    inputs += [p for p in src.rglob("*") if p.suffix in (".c", ".cpp", ".h")]
    write(made/"all.d", "a.o: " + " ".join(map(str, inputs)))
    if android:
        if os.environ["FAILURE"] == "escaped":
            write(src/"third-party/pocketfft/a #$.h")
            write(made/"escape.d", f"a\\ b.o: \\\n {src}/third-party/pocketfft/a\\ \\#$$.h\n")
        for i in range(500):
            write(made/f"{i}.d", "b.o: " + str(inputs[0]))
    for name in old["runners"]:
        folder = made/MODELS/("llama" if name == LLAMA else name if android else "gemma4")
        flags = "model_path tokenizer_path prompt max_new_tokens" if tag == OLD or os.environ["FAILURE"] == "old options" else FLAGS[name]
        write(folder/name, f"{name} {flags} new", True)
        made_for_make(folder, name)


def fake_git(argv, root, tag, failure):
    rev = pack.COMMIT if tag == OLD else REV
    if argv[0] == "ls-remote":
        if rr.REMOTE not in argv:
            assert argv[1] == f"https://github.com/{rr.common.REPO}.git"
            if failure in ("tag", "wrong tag"):
                print(BENCH if failure == "tag" else REV, argv[-2])
            if failure in ("peeled", "wrong peeled"):
                print(BENCH if failure == "peeled" else REV, argv[-1])
                print(REV if failure == "peeled" else BENCH, argv[-2])
            return
        print("d"*40, argv[-2])
        print(rev, argv[-1])
        return
    if argv[0] == "clone":
        dest = Path(argv[-1])
        if argv[-2] == rr.REMOTE:
            source(dest)
            if tag == OLD:
                write(dest/"torch_pin.py", 'TORCH_VERSION = "2.15.0"\n')
            write(dest/"examples/models/llama/LICENSE", TERMS)
        else:
            for folder in ("scripts/executorch", "android/scripts", "android/executorch"):
                shutil.copytree(TOP/folder, dest/folder)
            shutil.copyfile(TOP/"LICENSE", dest/"LICENSE")
            shutil.copyfile(TOP/"environment.lock.json", dest/"environment.lock.json")
        return
    assert argv[0] == "-C"
    where, cmd = Path(argv[1]), argv[2]
    if cmd == "rev-parse":
        if argv[3] == "--show-toplevel":
            print(where)
        elif argv[3] == "HEAD:"+MLX or where.name == "mlx":
            print("1"*40)
        elif where.name == "stb-src":
            print(pack.STB_COMMIT)
        elif where == root/"src/executorch":
            print("d"*40 if failure == "rev" else rev)
        else:
            print(BENCH)
    elif cmd in ("sparse-checkout", "checkout"):
        assert where.name == "bench"
    elif cmd == "remote":
        print(rr.REMOTE)
    elif cmd == "describe":
        print(tag)
    elif cmd == "submodule":
        mark = root/("recursive" if "--recursive" in argv or MLX in argv else "base")
        if argv[3] == "status":
            print((" " if mark.exists() else "-") + "1"*40 + " dependency")
        else:
            assert argv[3] == "update"
            mark.touch()
    elif cmd == "ls-files":
        for path in sorted(where.rglob("*")):  # Git lists them in order on every system.
            if path.is_file() and "cmake-out" not in str(path.relative_to(where)):
                print(path.relative_to(where), end="\0")
    elif cmd == "show":
        sys.stdout.buffer.write((where/argv[3].split(":", 1)[1]).read_bytes())
    elif cmd == "merge-base":
        assert "--is-ancestor" in argv and BENCH in argv
        return int(failure == "branch")
    elif cmd == "fetch":
        assert f"https://github.com/{rr.common.REPO}.git" in argv and "refs/heads/main" in argv
    elif cmd == "status":
        if where.name == "mlx" and (root/"patched").exists():
            print(" M mlx/backend/metal/kernels/CMakeLists.txt")
        if where.name == "executorch" and "--" not in argv and (root/"patched").exists():
            print(" M "+MLX)
        if where.name == "checkout" and failure == "dirty":
            print(" M script")
    elif cmd.startswith("--work-tree="):
        assert argv[3] == "status"
    elif cmd == "apply":
        if argv[-1].endswith("unused.patch"):
            return 1
        assert "--reverse" in argv and argv[-1].endswith("mlx_metal_sdk_per_platform.patch")
        if "--no-index" not in argv:
            (root/"patched").unlink()
    else:
        raise AssertionError(argv)


def fake(tool, argv):
    base = Path(os.environ["PLAY"])
    root = base/"job"
    tag = os.environ.get("TAG", TAG)
    android = os.environ["HOST"] == "android"
    failure = os.environ.get("FAILURE")
    with (base/"calls").open("a") as f:
        print(tool, *argv, file=f)
    with (base/"environment").open("a") as f:
        print(tool, *os.environ, file=f)
    if tool == "git":
        return fake_git(argv, root, tag, failure)
    if tool in ("python", "python3"):
        if argv[:2] == ["-m", "venv"]:
            for name in ("python", "pip", "python3"):
                p = Path(argv[2])/"bin"/name
                p.parent.mkdir(parents=True, exist_ok=True)
                p.symlink_to(base/"tools"/name)
        elif "-c" in argv:
            print("2.16.01" if failure == "torch" else "2.15.0" if tag == OLD else PIN)
        elif argv[0] == "-I":
            assert argv[1].endswith("/release_package.py")
            import runpy
            sys.argv = argv[1:]
            sys.executable = str(root/"venv/bin/python")
            if tag == OLD:
                sys.version_info = (3, 12)
            module = runpy.run_path(argv[1])
            method = module["stage_android" if android else "package_mac"]
            if android:
                method(argv[3:])
            else:
                method(Path(argv[3]), *argv[4:])
        else:
            assert argv[0] == "-"
            if len(argv) == 23:  # Fix the host and time in Android BUILD_INFO.json.
                from unittest.mock import patch
                sys.argv = argv
                with patch("platform.platform", return_value="Linux"), patch("time.strftime", return_value="2026-01-01T00:00:00+0000"):
                    exec(sys.stdin.read(), {})
                return
            os.execv(sys.executable, [sys.executable, *argv])
    elif tool == "pip":
        return int(failure == "fallback" and "cpu" in argv[-1] and "--pre" not in argv)
    elif tool == "cmake":
        if failure == "build":
            print("CMake Error at fake.cmake: old option removed\nerror: secondary error")
            return 1
        if argv[0] == "--version":
            print("cmake version 4.5.1")
        else:
            return cmake(root, android, tag, argv)
    elif tool == "g++":
        print("13.3.0")
    elif tool == "readelf":
        if "-V" in argv:
            assert {"-W", "-h", "-l", "-n", "-d"} <= set(argv)
        print(elf(Path(argv[-1]).name))
    elif tool == "llvm-readelf":
        if "-S" in argv:
            print("[ 1] .text PROGBITS 0001 0002 0003 other")
        else:
            print("Machine: AArch64")
            for lib in original(True)["runners"][LLAMA]["needed"]:
                print(f"(NEEDED) Shared library: [{lib}]")
    elif tool == "llvm-nm":
        print("ff 0a T example")
    elif tool == "llvm-objcopy":
        write(Path(argv[1].split("=")[1]))
    elif tool == "fake-link":
        write(Path(argv[1]))
    elif tool == "gh":
        if failure == "transient" and not (base/argv[0]).exists():
            (base/argv[0]).touch()
            sys.exit("HTTP 502" if argv[0] == "api" else "connection reset")
        if "--paginate" in argv:
            if ".draft == false" not in argv[-1]:
                tag = os.environ["HOST"]+"-executorch-"+TAG
                if failure == "draft":
                    print(tag)
                return
            for v in (OLD, "v1.5.1", TAG, "v1.10.0"):
                host = os.environ["HOST"]
                if host == "linux" and failure != "earlier linux":
                    host = "macos"
                print(host+"-executorch-"+v)
                if failure == "earlier mlx":
                    print("macos-executorch-"+v+"-mlx")
        elif "--include" in argv:
            if failure == "api":
                print("HTTP/2 503")
                return 1
            print("HTTP/2 200" if failure == "exists" else "HTTP/2 404")
            return int(failure != "exists")
        elif argv[1] == "download":
            assert argv[2] == os.environ["HOST"]+"-executorch-"+OLD+("-mlx" if failure == "earlier mlx" else "")
            for f in (base/"downloads").iterdir():
                shutil.copyfile(f, Path(argv[argv.index("--dir")+1])/f.name)
        else:
            raise AssertionError(argv)
    elif tool == "otool":
        print(argv[-1]+":")
        if "-hv" in argv:
            print("Mach header\n magic cputype cpusubtype caps filetype ncmds sizeofcmds flags")
            kind = "DYLIB" if failure == "library file" and "new" in Path(argv[-1]).read_text() else "EXECUTE"
            print("MH_MAGIC_64 ARM64 ALL 0x00", kind, "1 24 PIE")
        elif "-l" in argv:
            version = "14.0" if "MLXBackend" in Path(argv[-1]).read_text() else "27.0"
            print("Load command 1\ncmd LC_BUILD_VERSION\nplatform macos\nminos", version)
            if failure == "install name":
                print("Load command 2\ncmd LC_ID_DYLIB\nname /usr/lib/libSystem.B.dylib (offset 24)")
        else:
            print("/usr/lib/libSystem.B.dylib (compatibility version 1.0)")
            if failure == "dylib" and "new" in Path(argv[-1]).read_text():
                print("/usr/lib/libOther.dylib (compatibility version 2.0)")
            if failure == "framework" and "new" in Path(argv[-1]).read_text():
                print("/System/Library/Frameworks/IOSurface.framework/Versions/A/IOSurface (compatibility version 1.0)")
            if failure == "unknown framework":
                print("/System/Library/Frameworks/Fictional.framework/Versions/A/Fictional (compatibility version 1.0)")
            if failure == "gone" and "new" not in Path(argv[-1]).read_text():
                print("/System/Library/Frameworks/CoreML.framework/Versions/A/CoreML (compatibility version 1.0)")
    elif tool == "lipo":
        print("arm64")
    elif tool == "xcodebuild":
        print("Xcode 27.0")
    elif tool == "xcrun":
        print(base/"tools")
    else:
        assert tool == "codesign"


def manifest(folder):
    write(folder/SUMS, "".join(f"{sha(p)}  {p.name}\n" for p in sorted(folder.iterdir()) if p.name != SUMS))


def package(folder, dest):
    dest.mkdir(exist_ok=True)
    path = dest/(folder.name+".tar.gz")
    pack.mac_archive(folder, path, {LLAMA, GEMMA, "et_native_bench", *PASSES})
    write(Path(str(path)+".sha256"), f"{sha(path)}  {path.name}\n")
    return path


def make_previous(base, android):
    old = original(android)
    folder = base/rr.stem(OLD, android)
    for name, r in old["runners"].items():
        write(folder/name, "old binary", True)
        r["size_bytes"] = (folder/name).stat().st_size
        r[name+"_sha256" if android else "sha256"] = sha(folder/name)
    for name in rr.LICENCE_FILES:
        write(folder/name)
    write(folder/INFO, json.dumps(old))
    manifest(folder)
    package(folder, base/"downloads")
    return folder


class KleidiAI(unittest.TestCase):
    def test_source_and_archive(self):
        for handed_over in (False, True):
            with self.subTest(handed_over=handed_over), tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp)
                folder, archive = kleidiai(src, src/"made", handed_over)
                self.assertEqual(folder, pack.kleidiai(src, src/"made"))
                write(folder/"kleidi.h", "changed after the download")
                with self.assertRaisesRegex(SystemExit, "Modified KleidiAI source"):
                    pack.kleidiai(src, src/"made")
                archive.write_bytes(archive.read_bytes() + b" ")
                with self.assertRaisesRegex(SystemExit, "Wrong KleidiAI archive"):
                    pack.kleidiai(src, src/"made")
                write(src/pack.KLEIDIAI_PIN, "  GIT_TAG main")
                with self.assertRaisesRegex(SystemExit, "Check how"):
                    pack.kleidiai(src, src/"made")


class Releases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = self.base = Path(tmp.name).resolve()
        self.root = base/"job"
        self.ndk = base/"28.2.13676358"
        self.tools = base/"tools"
        self.calls = base/"calls"
        self.llvm = self.ndk/"toolchains/llvm/prebuilt/linux-x86_64"
        write(self.ndk/"source.properties", "Pkg.Revision = 28.2.13676358\nPkg.ReleaseName = r28c\n")
        write(self.ndk/"build/cmake/android.toolchain.cmake")
        write(self.ndk/"NOTICE", (TOP/"scripts/executorch/unicode-license-v3.txt").read_text())
        write(self.llvm/"NOTICE")
        for tool in "git gh cmake python3 python pip llvm-nm llvm-objcopy llvm-readelf fake-link readelf g++ otool xcrun lipo xcodebuild codesign".split():
            p = self.llvm/"bin"/tool if tool.startswith("llvm-") else self.tools/tool
            write(p, f'#!/bin/sh\nexec "{sys.executable}" -B "{Path(__file__).resolve()}" fake {tool} "$@"\n', True)
        self.env = dict(os.environ, PATH=f"{self.tools}:{os.environ['PATH']}", ANDROID_NDK=str(self.ndk),
                        PLAY=str(base), HOST="android", TAG=TAG, FAILURE="")
        self.archive = self.root/("pkg-executorch-"+TAG)
        self.notes = self.archive/"release.md"

    def invoke(self, *argv, failure="", code=0, machine="x86_64"):
        out = io.StringIO()
        env = dict(self.env, FAILURE=failure)
        def capture(*words, **kwargs):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertFalse(fake(Path(words[0]).name, list(map(str, words[1:]))))
            return buf.getvalue().rstrip()

        system = "Darwin" if env["HOST"] == "macos" else "Linux"
        with patch.object(pack, "MLX_DEPS", DEP_HASHES), patch.object(pack, "command", capture), \
             patch.dict(os.environ, env), patch.object(rr.common, "GH_ENV", env), patch.object(rr, "TOP", self.base/"checkout"), \
             patch.object(rr, "ENV", rr.ENV | {"PLAY", "HOST", "TAG", "FAILURE"}), \
             patch.object(rr.platform, "machine", return_value=machine), \
             patch.object(rr.platform, "system", return_value=system), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            rc = rr.main([env["TAG"], "--root", str(self.root), *map(str, argv)])
        if rc != code:
            for log in self.root.glob("*.log"):
                print(log, log.read_text(errors="replace")[-750:])
        self.assertEqual(rc, code, out.getvalue())
        return out.getvalue()

    def legacy(self, android):
        """First the normalized CMake and packer commands, then each archive, compared to the given scripts."""
        env = dict(self.env, TAG=OLD, HOST="android" if android else "macos")
        root = self.root
        src, bench = root/"src/executorch", root/"bench"
        folder = bench/("android/scripts" if android else "scripts/executorch")
        source(src)
        write(src/"torch_pin.py", 'TORCH_VERSION = "2.15.0"\n')
        with patch.dict(os.environ, env):
            fake_git(["clone", str(TOP), str(bench)], root, OLD, "")
            fake("python3", ["-m", "venv", str(root/"venv")])
        for name in ("base", "recursive"):
            (root/name).touch()
        env.update(ET_SRC=str(src), ET_DIR=str(src), ET_VENV=str(root/"venv"), BENCH_BIN_ROOT=str(root/"bin"),
                   ET_PYTHON=str(root/"venv/bin/python"), ET_RUNNERS=" ".join(original(android)["runners"]))
        env.pop("ET_TAG", None)
        builder = "build_executorch_llama_main.sh" if android else "build_llama_main_mac.sh"
        script = "package_executorch_android.sh" if android else "package_executorch_mac.sh"

        def bash(command):
            result = subprocess.run(["bash", *command], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout[-1000:])

        bash([folder/builder])
        if android:
            # Fix times, host and tool metadata at the release record. Only our dummy binaries differ.
            raw = root/f"bin/executorch-{OLD}"
            info = original(True)
            registry = TOP/"android/engine-pins.json"
            pins = (rr.read_json(registry)["executorch"][OLD] if registry.exists() else
                    {k: info["runners"][LLAMA][k] for k in ("commit", "requested_tag", "observed")})
            for n, r in info["runners"].items():
                pins[n+"_sha256"] = r[n+"_sha256"] = sha(raw/n)
                r["size_bytes"] = (raw/n).stat().st_size
            write(raw/INFO, json.dumps(info))
            write(bench/"android/engine-pins.json", json.dumps({"executorch": {OLD: pins}}))
        bash([folder/script, root] + ([self.ndk] if android else []))
        import re
        lines = [line for line in self.calls.read_text().splitlines()
                 if line.startswith("cmake ") or " -I " in line and "release_package.py" in line]
        commands = re.sub(r"pack\.[A-Za-z0-9]+/", "pack.TMP/", "\n".join(lines).replace(str(self.base), "ROOT"))
        archive = root/(f"pkg-executorch-{OLD}" + ("" if android else "-mac"))
        return [hashlib.sha256(commands.encode()).hexdigest()] + [sha(p) for p in sorted(archive.glob("*.tar.gz"))]

    def test_legacy_android(self):
        self.assertEqual(self.legacy(True), [
            "fa3c7f48cd5247910310aa276462fc8533fef53d27ab5737cfc398e215c604ce",
            "8de005234ea2c96d2558c25963a80ca2de76da94fb874421427596250d67433e",
            "88d77619e03c1874d73a4b2dc5c2813f55112cb5462131ece5b5077051b4ba12"])

    def test_legacy_mac(self):
        self.assertEqual(self.legacy(False), [
            "0889f3b05d5919ae945b61c23bce9d333fae44ca4a1fd7642afc40ad9430373c",
            "d9574284e8e5eeb3dad17821247a3d61971505f557664cd6af8abdfbf909266f"])

    def test_root(self):
        for name in ("package.json", "pins.json", ".release.lock", ".executorch"):
            with self.subTest(name=name):
                self.root = self.base/name/"job"
                write(self.root/name, "keep")
                for _ in range(2):
                    self.assertIn("--root", self.invoke(failure="build", code=1))
                    self.assertEqual(list(self.root.iterdir()), [self.root/name])
                    self.assertEqual((self.root/name).read_text(), "keep")
        self.assertFalse(self.calls.exists())

    def test_mark(self):
        self.root.mkdir()
        self.invoke(failure="rev", code=1)
        mark = self.root/".executorch"
        self.assertTrue(mark.is_file())
        mark.unlink()
        write(self.root/"package.json", "keep")
        self.assertIn("--root", self.invoke(failure="build", code=1))
        self.assertEqual((self.root/"package.json").read_text(), "keep")

    def test_quoted_draft(self):
        self.env.update(HOST="macos")
        self.root = self.base/"a builder's $work"
        self.archive = self.root/("pkg-executorch-"+TAG)
        folder = Path(str(self.archive)+"-mac")
        files = [folder/(rr.stem(TAG, False)+end) for end in (".tar.gz", ".tar.gz.sha256")]
        for path in files:
            write(path)
        write(self.root/".executorch", "ExecuTorch release\n")
        rr.write_json(self.root/"package.json", {str(p): sha(p) for p in files})
        info = dict(cmake_cache={}, cmake_version="4", xcode_version="27", bench_commit=BENCH)
        with patch.object(rr, "sources", return_value=(BENCH, REV, PIN)), patch.object(rr, "tools", return_value=PIN), \
             patch.object(rr, "previous"), patch.object(rr, "build", return_value=({}, files)), \
             patch.object(rr, "check", return_value=(info, OLD, "", {})):
            self.draft(self.invoke(), False)
            self.assertNotIn("gh release create", self.invoke("--build-only", failure="draft"))
            for fault in ("tag", "peeled", "draft", "exists", "api"):
                with self.subTest(fault=fault):
                    out = self.invoke(failure=fault, code=1)
                    self.assertIn("macos-executorch-"+TAG, out)
                    self.assertNotIn("gh release create", out)
            info["bench_commit"] = REV
            self.assertIn("Wrong benchmark commit", self.invoke("--build-only", code=1))

    def test_linked_root(self):
        other = self.base/"other"
        other.mkdir()
        self.root.symlink_to(other)
        self.assertIn("--root", self.invoke(failure="rev", code=1))
        self.assertEqual(list(other.iterdir()), [])

    def test_linked_marker(self):
        write(self.root/"package.json", "keep")
        write(self.base/"mark", "ExecuTorch release\n")
        (self.root/".executorch").symlink_to(self.base/"mark")
        self.assertIn("--root", self.invoke(failure="rev", code=1))
        self.assertFalse(self.calls.exists())
        self.assertEqual((self.root/"package.json").read_text(), "keep")

    def test_linked_parents(self):
        other = self.base/"other"
        saved = other/("executorch-"+TAG)/"keep"
        write(saved)
        rr.prepare_root(self.root)
        for name in ("bin", "src", "src/executorch", "venv", "venv/bin", "venv/lib", "bench", self.archive.name,
                     "src/executorch/cmake-out-android", "src/executorch/cmake-out", "bench/.git"):
            with self.subTest(name=name):
                link = self.root/name
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(other)
                try:
                    self.assertIn(str(link), self.invoke(failure="rev", code=1))
                    self.assertFalse(self.calls.exists())
                finally:
                    link.unlink()
        (self.root/"bin").symlink_to(other)
        with self.assertRaises(rr.common.ReleaseError):
            rr.keep(self.root, self.root/"bin"/saved.parent.name)
        self.assertTrue(saved.is_file())

    def test_linked_log(self):
        rr.prepare_root(self.root)
        other = self.base/"other"
        write(other, "keep")
        (self.root/"source.log").symlink_to(other)
        with self.assertRaises(OSError):
            with rr.step(self.root, "source"):
                print("not here")
        self.assertEqual(other.read_text(), "keep")

    def test_hard_linked_log(self):
        write(self.root/".executorch", "ExecuTorch release\n")
        other = self.base/"other"
        write(other, "keep")
        os.link(other, self.root/"source.log")
        self.assertIn("Linked path in --root", self.invoke(code=1))
        self.assertEqual(other.read_text(), "keep")

    def test_environment(self):
        make_previous(self.base, True)
        keys = {"GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR"}
        others = {"HF_TOKEN", "DOCKER_AUTH_CONFIG", "GOOGLE_APPLICATION_CREDENTIALS", "PIP_INDEX_URL", "BUILD_TOKENIZER_MODE"}
        for name in ("JAVA_HOME", *keys, *others):
            self.env[name] = "stand-in"
        self.invoke()
        seen = {}
        for line in (self.base/"environment").read_text().splitlines():
            tool, *names = line.split()
            seen.setdefault(tool, []).append(set(names))
        self.assertLessEqual({"gh", "git", "pip", "python", "cmake"}, seen.keys())
        for tool, runs in seen.items():
            for names in runs:
                self.assertFalse(names & others, tool)
                self.assertEqual(names & keys, keys if tool == "gh" else set(), tool)
                self.assertLessEqual({"PATH", "HOME", "JAVA_HOME", "ANDROID_NDK"}, names, tool)

    def test_keep_edits(self):
        make_previous(self.base, True)
        self.invoke(failure="rev", code=1)
        write(self.root/"package.json", "keep")
        result = self.invoke()
        copy, = self.root.glob("saved-*/package.json")
        self.assertEqual(copy.read_text(), "keep")
        self.assertIn(str(copy), result)
        write(self.notes, "edited notes")
        write(self.root/"pins.json", "edited pins")
        out = self.invoke()
        for name, text in (("pins.json", "edited pins"), ("release.md", "edited notes")):
            copy, = (p for p in self.root.rglob(name) if p.read_text() == text)
            if copy != self.root/name:
                self.assertIn(str(copy), out)

    def test_destination(self):
        self.env.update(HOST="macos")
        old = make_previous(self.base, False)
        self.invoke("--before", old)
        for failure in ("tag", "wrong tag", "peeled", "wrong peeled", "draft"):
            with self.subTest(failure=failure):
                out = self.invoke("--before", old, failure=failure, code=1)
                self.assertIn("macos-executorch-"+TAG, out)
                self.assertNotIn("gh release create", self.calls.read_text())
                self.assertNotIn("gh release create", out)

    def draft(self, out, android):
        label = ("android" if android else "macos")+"-executorch-"+TAG
        folder = self.archive if android else Path(str(self.archive)+"-mac")
        files = [str(folder/(rr.stem(TAG, android)+part+".tar.gz"+end))
                 for part in (("", "-symbols") if android else ("",)) for end in ("", ".sha256")]
        self.assertEqual(out.count("gh release create"), 1)
        self.assertEqual(shlex.split(out.splitlines()[-1]),
                         ["gh", "release", "create", label, "--repo", rr.common.REPO, "--target", BENCH,
                          "--title", label, "--draft", "--latest=false", "--notes-file", str(folder/"release.md"), *files])
        self.assertNotIn("gh release create", self.calls.read_text())

    def test_android_restart(self):
        old = make_previous(self.base, True)
        self.assertIn("Wrong tag", self.invoke(failure="rev", code=1))
        src = self.root/"src/executorch"
        gemma = src/MODELS/"gemma4/e2e_runner.cpp"
        gemma.unlink()
        self.assertIn("Check the source layout", self.invoke(code=1))
        write(gemma)
        write(src/"torch_pin.py", 'OTHER_PIN = "2.15.0"')
        self.assertIn("Check TORCH_VERSION", self.invoke(code=1))
        write(src/"torch_pin.py", 'TORCH_VERSION = "'+PIN+'"')
        self.assertIn("expected "+PIN, self.invoke(failure="torch", code=1))
        write(self.root/f"bin/executorch-{TAG}"/INFO, "{")
        failure = self.invoke(failure="build", code=1)
        self.assertIn("CMake Error at fake.cmake: old option removed", failure)
        self.assertIn("Check this tag's CMake flags", failure)
        self.assertNotIn("secondary error", failure)
        self.assertFalse((self.root/"build.json").exists())
        with patch("time.sleep"):
            out = self.invoke(failure="transient")
        self.draft(out, True)
        cache = src/"cmake-out-android/CMakeCache.txt"
        good = cache.read_text()
        write(cache, good.replace("EXECUTORCH_BUILD_XNNPACK:STRING=ON", "EXECUTORCH_BUILD_XNNPACK:STRING=OFF"))
        self.assertIn("EXECUTORCH_BUILD_XNNPACK=ON", self.invoke(code=1))
        write(cache, good)
        self.assertIn("No phone result supplied", self.notes.read_text())
        self.assertIn("an ARMv8.2 processor with dot product instructions", self.notes.read_text())
        self.assertIn("-DEXECUTORCH_BUILD_XNNPACK=ON", self.notes.read_text())
        for name in ("source", "submodules", "venv", "torch", "build", "package", "before", "check", "notes"):
            self.assertIn("OK", (self.root/f"{name}.log").read_text())
        calls = self.calls.read_text()
        self.assertNotIn("gh release create", calls)
        self.assertIn("gh release download android-executorch-"+OLD, calls)
        self.assertIn("pip install torch=="+PIN, calls)
        self.assertIn("extension/llm/tokenizers", calls)
        self.assertIn("backends/xnnpack/third-party", calls)
        configured = [line for line in calls.splitlines() if line.startswith("cmake ") and "android.toolchain.cmake" in line]
        self.assertTrue(configured)
        for line in configured:
            self.assertRegex(line, f"-DCMAKE_C_FLAGS=-ffile-prefix-map={self.root}=. .*-DCMAKE_CXX_FLAGS=-ffile-prefix-map={self.root}=. ")
        self.assertIn("et_native_bench", self.notes.read_text())
        self.assertIn(REV, self.notes.read_text())
        self.assertFalse((self.root/"bench/android/engine-pins.json").exists())
        record = self.base/"run.json"
        def phone(digest):
            write(record, json.dumps(dict(runner=LLAMA, sha256=digest, device="Pixel 8a", tag=TAG, status="ok")))
        phone("0"*64)
        self.assertIn("Wrong device record", self.invoke("--device-record", record, code=1))
        phone(sha(self.root/f"bin/executorch-{TAG}"/LLAMA))
        self.invoke("--device-record", record, "--before", old)
        self.assertIn("successful run of `llama_main` on Pixel 8a", self.notes.read_text())
        self.assertNotIn("No phone", self.notes.read_text())
        resumed = self.calls.read_text()[len(calls):]
        for action in ("git clone", "submodule update", "pip install", "cmake ", "release_package.py", "gh release download"):
            self.assertNotIn(action, resumed)
        for fault in ("exists", "api", "branch", "dirty"):
            with self.subTest(fault=fault):
                out = self.invoke("--device-record", record, failure=fault, code=1)
                self.assertIn("destination failed", out)
                self.assertNotIn("gh release create", out)
        self.draft(self.invoke("--device-record", record), True)
        p = self.archive/(rr.stem(TAG, True)+".tar.gz")
        p.write_bytes(b"bad")
        self.assertIn("package outputs changed", self.invoke(code=1))
        self.assertNotIn("gh release create", self.calls.read_text())
        p.unlink()
        self.invoke()
        rr.checksum(p)

    def test_tool_versions(self):
        self.root.mkdir()
        with patch.dict(os.environ, self.env), contextlib.redirect_stdout(io.StringIO()):
            rr.tools(self.root, PIN, True)
        specs = [spec for line in self.calls.read_text().splitlines() if line.startswith("pip install ")
                 for spec in line.split()[2:] if not spec.startswith(("--", "https:"))]
        self.assertIn("torch=="+PIN, specs)
        for tool in ("pyyaml", "cmake", "ninja", "zstd", "certifi", "packaging"):
            self.assertRegex(" ".join(specs), rf"\b{tool}==[0-9]+(?:\.[0-9]+)+\b", tool+" has no version")

    def package_build(self, android, failure=""):
        self.env.update(HOST="android" if android else "macos")
        out = self.invoke("--before", make_previous(self.base, android), failure=failure)
        self.assertTrue((self.root/"bench/LICENSE").is_file())
        commands = [line for line in self.calls.read_text().splitlines() if line.startswith("cmake ")]
        self.assertTrue(commands)
        with self.subTest("release targets"):
            targets = [word for line in commands if "--target" in line for word in line.split() if word.endswith("_passes")]
            self.assertCountEqual(targets, PASSES)
        folder = self.archive if android else Path(str(self.archive)+"-mac")
        archive = folder/(rr.stem(TAG, android)+".tar.gz")
        names = set(original(android)["runners"]) | (PASSES.keys() - {failure})
        unpacked = rr.unpack(archive, self.root/"unpacked", {INFO, SUMS, *rr.LICENCE_FILES, *names})
        info = rr.package_info(unpacked, names, android)[2]
        self.assertEqual(info["bench_commit"], BENCH)
        self.assertIn(TERMS, (unpacked/"THIRD_PARTY_LICENSES.txt").read_text())
        self.assertIn("Llama 2 is licensed under the LLAMA 2 Community License, Copyright (c) Meta Platforms, Inc. "
                      "All Rights Reserved.", (unpacked/"NOTICE.txt").read_text().splitlines())
        notes = (folder/"release.md").read_text()
        self.assertIn(f"shasum -a 256 -c {archive.name}.sha256 && tar xzf {archive.name}", notes)
        self.assertIn("android/executorch/", notes)
        self.assertIn(BENCH, notes)
        self.assertIn((TOP/"LICENSE").read_text().strip(), (unpacked/"THIRD_PARTY_LICENSES.txt").read_text())
        for name in original(android)["runners"]:
            self.assertEqual((unpacked/name).read_text(), f"{name} {FLAGS[name]} new")
        for name in PASSES:
            if name == failure:
                self.assertIn(name, out)
                self.assertIn("omitted "+name, notes.lower())
                self.assertIn("scheduled benchmark runs", notes.lower())
                self.assertIn("changed runner interface", (self.root/"build.log").read_text())
            else:
                self.assertIn(name+".cpp", notes)
                self.assertIn(sha(unpacked/name), notes)
                if android:
                    self.assertIn("passes.cmake", info["runners"][name]["recipe"])
        return archive

    def test_pass_source_required(self):
        for android in (True, False):
            self.env.update(HOST="android" if android else "macos")
            self.assertIn("compiled bench inputs", self.invoke("--before", make_previous(self.base, android),
                                                              failure="deps-et_llama_passes", code=1))
            self.root.rename(self.base/self.env["HOST"])

    def test_omitted_programs(self):
        for missing in PASSES:
            for android in (False, True):
                with self.subTest(android=android, missing=missing):
                    self.package_build(android, missing)
                    self.root.rename(self.base/f"{missing}-{android}")
                    self.calls.unlink()

    def test_source_options(self):
        work = self.base/GEMMA
        program = "et_gemma4_passes"
        for name in (program, GEMMA):
            made_for_make(work, name)
        pack.same_options(work, program, GEMMA)
        folder = work/"CMakeFiles"/(program+".dir")
        build = (folder/"build.make").read_text()
        write(folder/"build.make", build.replace(" -MD", " -ffast-math -MD"))
        with self.assertRaisesRegex(SystemExit, "-ffast-math"):
            pack.same_options(work, program, GEMMA)
        write(folder/"build.make", build)
        for kind, option in (("flags", "-fno-exceptions"), ("defines", "OTHER=1"), ("includes", "-Ielsewhere")):
            for name, source in ((program, f"home/bench/{program}.cpp"), (GEMMA, "e2e_runner.cpp")):
                path = work/"CMakeFiles"/(name+".dir")/"flags.make"
                write(path, path.read_text()+f"# Custom {kind}: CMakeFiles/{name}.dir/{source}.o_{kind.upper()} = {option}\n")
                if name == program:
                    with self.subTest(kind=kind), self.assertRaisesRegex(SystemExit, option):
                        pack.same_options(work, program, GEMMA)
            pack.same_options(work, program, GEMMA)

    def test_make_paths(self):
        self.invoke("--before", make_previous(self.base, True), failure="escaped")
        work = self.base/"build here"
        for name in (LLAMA, MULTI):
            made_for_make(work, name)
            folder = work/"CMakeFiles"/(name+".dir")
            obj = "main.cpp.o" if name == LLAMA else f"my\\ dir/a\\#b$$/{name}.cpp.o"
            flags = folder/"flags.make"
            write(flags, flags.read_text()+f"# Custom flags: {obj}_FLAGS = -O2\n")
        pack.same_options(work, MULTI, LLAMA)
        for name in (LLAMA, MULTI):
            link = work/"CMakeFiles"/(name+".dir")/"link.txt"
            write(link, shlex.join(str(work/w) if w.endswith(".o") else w for w in shlex.split(link.read_text())))
        pack.same_options(work, MULTI, LLAMA)
        write(link, link.read_text()+" /other/CMakeFiles/llama_main.dir/main.cpp.o")
        with self.assertRaisesRegex(SystemExit, "other"):
            pack.same_options(work, MULTI, LLAMA)

    def test_pass_built_with_other_options(self):
        for android in (True, False):
            for name in PASSES:
                for what, word in (("options-", "-flto"), ("link-", "-lother")):
                    with self.subTest(android=android, name=name, word=word):
                        self.env.update(HOST="android" if android else "macos")
                        out = self.invoke("--before", make_previous(self.base, android), failure=what+name, code=1)
                        self.assertIn(f"{name} is not built like {PASSES[name]}", out)
                        self.assertIn(word, out)
                        self.root.rename(self.base/f"{what}{name}-{android}")

    def test_original_packages(self):
        # The previous fixtures lack required options. Packing still produces the same bytes before the check stops.
        for android, mlx, expected in (
                (True, False, ["7dc7d1ac33a536b55fb5d683b4fa14ce3d6c1ef9f8d3d83aade1d43cc2117b82",
                               "1fa0bbd389b13f28bc71ead8744a432255a4aebe3270fdd82f06edf51618fd02"]),
                (False, False, ["706d61ea190e2c7f4982bd37f014bc13f0a72579de6098a3cea74b8e5a11814b"]),
                (False, True, ["d8e517b68b0f733356106e7bf1750c05adc54c0bb60c819939a8641ad24e7744"])):
            with self.subTest(android=android, mlx=mlx):
                self.env.update(HOST="android" if android else "macos", JOBS="3")
                args = ["--backend", "mlx"] if mlx else ["--before", make_previous(self.base, android)]
                self.assertIn("options:", self.invoke(*args, failure="old options", code=1))
                folder = self.root/rr.package_dir(TAG, android, mlx)
                self.assertEqual([sha(p) for p in sorted(folder.glob("*.tar.gz"))], expected)
                self.root.rename(self.base/folder.name)

    def test_android_targets(self):
        self.package_build(True)

    def test_mac_targets_and_notes(self):
        self.package_build(False)
        with self.subTest("compared settings"):
            notes = Path(str(self.archive)+"-mac", "release.md").read_text()
            self.assertIn("-ffile-prefix-map", notes, "Mac notes omit the path flag")
            self.assertIn("minimum_macos", notes)
            self.assertIn(json.dumps(original(False)["cmake_cache"], indent=2), notes)

    def test_new_framework(self):
        self.env.update(HOST="macos")
        old = make_previous(self.base, False)
        self.draft(self.invoke("--before", old, failure="framework"), False)
        self.assertIn("match v1.6.0, except that `llama_main` also uses IOSurface and `gemma4_e2e_runner` also uses IOSurface from macOS. Build", Path(str(self.archive)+"-mac", "release.md").read_text())

    def test_frameworks_of_v170(self):
        # What otool -L lists for the v1.7.0 programs built on a Mac.
        folder = "/System/Library/Frameworks/"
        for names in ("Accelerate CoreML CoreVideo IOSurface", "IOKit Metal QuartzCore"):
            paths = [f"{folder}{n}.framework/Versions/A/{n}" for n in ("CoreFoundation", *names.split())]
            paths.append(folder+"Foundation.framework/Versions/C/Foundation")
            self.assertEqual(rr.new_frameworks([], paths), sorted(paths))

    def test_mlx_patch_recovery(self):
        src = self.root/"src/executorch"
        mlx, patches = src/MLX, src/"backends/mlx/patches"
        kernel = mlx/"kernel.h"
        original = "first\n"+"line\n"*10+"last\n"
        write(kernel, original)
        def commit(repo):
            pack.git(repo, "init", "-q")
            pack.git(repo, "add", "--no-warn-embedded-repo", ".")
            pack.git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "source")
            return pack.git(repo, "rev-parse", "HEAD")
        commit(mlx)
        for word in ("first", "last"):
            write(kernel, original.replace(word, word+" patched"))
            write(patches/(word+".patch"), pack.git(mlx, "diff")+"\n")
        write(kernel, original)
        rev = commit(src)
        with rr.step(self.root, "build"):
            for subset in (("last",), ("first",), ("first", "last")):
                for name in subset:
                    pack.git(mlx, "apply", patches/(name+".patch"))
                rr.undo_mlx_patches(src, rev)
                self.assertEqual(kernel.read_text(), original)
            pack.git(mlx, "apply", patches/"first.patch")
            patched = kernel.read_text()
            write(mlx/"unrelated.h")
            with self.assertRaisesRegex(rr.common.ReleaseError, "unrelated.h"):
                rr.undo_mlx_patches(src, rev)
            self.assertEqual(kernel.read_text(), patched)
            (mlx/"unrelated.h").unlink()
            edited = patched.replace("last", "keep this edit")
            write(kernel, edited)
            with self.assertRaisesRegex(rr.common.ReleaseError, "kernel.h"):
                rr.undo_mlx_patches(src, rev)
            self.assertEqual(kernel.read_text(), edited)

    def test_mlx_by_hand(self):
        bench, src = self.root/"bench", self.root/"src/executorch"
        made = src/"cmake-out-mlx"
        work = src/"cmake-out-mlx-passes/build/examples/models/llama"
        env = dict(self.env, HOST="macos", ET_BACKEND="mlx", ET_TAG=TAG, ET_DIR=str(src), ET_VENV=str(self.root/"venv"),
                   MACOSX_DEPLOYMENT_TARGET="14.0", CXXFLAGS="", JOBS="3", OUT=str(self.root/"out"))
        env.pop("ET_PACKAGE", None)
        source(src)
        (self.root/"recursive").touch()
        with patch.dict(os.environ, env):
            fake_git(["clone", str(TOP), str(bench)], self.root, TAG, "")
            fake("python3", ["-m", "venv", env["ET_VENV"]])
        p = subprocess.run(["bash", bench/"scripts/executorch/build_llama_main_mac_mlx.sh"], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertEqual([s for s in self.calls.read_text().splitlines() if s.startswith("cmake ")], [
            "cmake --version",
            f"cmake --preset mlx-release -B {made} -DCMAKE_INSTALL_PREFIX={made}",
            f"cmake --build {made} --config Release --target install -j",
            f"cmake -S examples/models/llama -B {made}/examples/models/llama -DCMAKE_BUILD_TYPE=Release "
            f"-DCMAKE_FIND_ROOT_PATH={made} -DEXECUTORCH_BUILD_MLX=ON",
            f"cmake --build {made}/examples/models/llama --config Release --target llama_main -j",
            f"cmake -S {src}/examples/models/llama -B {work} -DCMAKE_BUILD_TYPE=Release -DCMAKE_FIND_ROOT_PATH={made} "
            f"-DCMAKE_PROJECT_llama_runner_INCLUDE={bench}/android/executorch/passes.cmake -DEXECUTORCH_BUILD_MLX=ON",
            f"cmake --build {work} --target llama_main et_llama_passes -j 3"])

    def test_linux(self):
        self.env.update(HOST="linux")
        args = ["--target", "linux"]
        name = f"executorch-{TAG}-linux-x64-xnnpack"
        folder = self.root/f"pkg-executorch-{TAG}-linux"
        self.assertIn("gh release create linux-executorch-"+TAG+" ", self.invoke(*args))
        calls = self.calls.read_text()
        self.assertIn("whl/cpu", calls)
        include = "-DCMAKE_PROJECT_TOP_LEVEL_INCLUDES="
        for preset in ("llm-release", "llama-release"):
            self.assertRegex(calls, f"cmake --preset {preset} {include}.*/linux.cmake\n")
        self.assertEqual(calls.count(include), 3)
        self.assertNotIn("--workflow", calls)
        self.assertIn("--target llama_main et_llama_passes", calls)
        for word in ("gh release download", "gemma", "xcode", "xcrun", "otool", "llvm-readelf"):
            self.assertNotIn(word, calls)
        notes = folder/"release.md"
        for text in ("first Linux package.", "glibc 2.39", "x86-64", "arm64", "sha256sum -c "+name+".tar.gz.sha256"):
            self.assertIn(text, notes.read_text())
        archive = folder/(name+".tar.gz")
        old, names = rr.unpack_runners(archive, self.base/name.replace(TAG, OLD), False, linux=True)
        self.assertEqual(names, {LLAMA, MULTI})
        info = rr.read_json(old/INFO)
        self.assertEqual(info["bench_commit"], BENCH)
        self.assertEqual(info["cmake_cache"], linux_cache())
        for n in names:
            self.assertEqual(info["runners"][n]["needed"], ["libc.so.6", "libm.so.6"])
            self.assertEqual(info["runners"][n]["minimum_glibc"], "2.38" if n == LLAMA else "2.39")
        texts = (old/"THIRD_PARTY_LICENSES.txt").read_text()
        for text in (TERMS, "GCC RUNTIME LIBRARY EXCEPTION", "GNU GENERAL PUBLIC LICENSE"):
            self.assertIn(text, texts)
        self.assertIn("libstdc++ and libgcc of GCC 13.3.0", (old/"NOTICE.txt").read_text())
        self.assertIn("fresh root", self.invoke(code=1))
        info["tag"] = OLD
        write(old/INFO, json.dumps(info))
        manifest(old)
        package(old, self.base/"downloads")
        self.invoke(*args, failure="earlier linux")
        self.assertIn("gh release download linux-executorch-"+OLD, self.calls.read_text())
        self.assertIn("match "+OLD, notes.read_text())
        self.assertNotIn("first Linux", notes.read_text())
        info["cmake_cache"]["cmake-out/CMakeCache.txt"]["EXECUTORCH_ENABLE_LOGGING"] = "ON"
        write(old/INFO, json.dumps(info))
        manifest(old)
        self.assertIn("Check build options", self.invoke(*args, "--before", old, code=1))

    def test_linux_host(self):
        self.assertIn("x86-64", self.invoke("--target", "linux", machine="aarch64", code=1))
        self.assertIn("MLX needs", self.invoke("--target", "linux", "--backend", "mlx", code=1))
        self.assertIn("does not match", self.invoke("--target", "macos", code=1))
        self.env.update(HOST="macos")
        self.assertIn("Linux host", self.invoke("--target", "linux", code=1))
        self.assertFalse(self.calls.exists())

    def test_linux_pass_required(self):
        self.env.update(HOST="linux", TAG=OLD)
        self.assertIn("changed runner interface", self.invoke("--target", "linux", failure=MULTI, code=1))
        self.assertFalse((self.root/"build.json").exists())
        marker = self.base/"first-linux"
        write(marker, TAG)
        self.assertIn("Expected one linux", self.invoke("--target", "linux", "--build-only", "--before", marker, code=1))
        write(marker, OLD)
        self.invoke("--target", "linux", "--build-only", "--before", marker)
        folder = self.root/f"pkg-executorch-{OLD}-linux"
        self.assertEqual(rr.read_json(folder/rr.SOURCES)[rr.LLAMA_LICENCE], TERMS)

    def test_linux_libraries(self):
        for before, after in (("X86-64", "AArch64"), ("ELF64", "ELF32"), ("DYN", "REL"), ("/lib64/", "/tmp/"),
                              ("baseline", "v3"), ("2.39", "2.40"), ("2.39", "2.39.1"), ("2.9", "2.100"),
                              ("GLIBC_2.9", "GLIBC_PRIVATE"), ("GLIBC_", "OTHER_"), ("libc.so.6", "libdl.so.2"),
                              ("libm.so.6", "libstdc++.so.6"), ("libm.so.6", "libgcc_s.so.1"), ("libm.so.6", "libz.so.1"),
                              ("(NEEDED)", "(RPATH)"), ("(NEEDED)", "(RUNPATH)"),
                              ("(NEEDED)", "(RUNPATH) Library runpath: [$ORIGIN:/opt]\n(NEEDED)"),
                              ("(NEEDED)", "(RUNPATH) Library runpath: [/opt/lib:[$ORIGIN]\n(NEEDED)")):
            with self.subTest(after=after), patch.object(pack, "command", return_value=ELF.replace(before, after)), \
                 self.assertRaises(SystemExit):
                pack.linux_libraries(Path(LLAMA))
        with patch.object(pack, "command", return_value=ELF.replace("2.39", "2.3.4")):
            self.assertEqual(pack.linux_libraries(Path(LLAMA))[0], "2.9")
        with patch.object(pack, "command", return_value=ELF+"(RUNPATH) Library runpath: [$ORIGIN]\n"):
            self.assertEqual(pack.linux_libraries(Path(LLAMA))[0], "2.39")
        for wrong in (None, {}, {"a": 3}):
            self.assertFalse(pack.linux_options(wrong))
        for key, value in (("CMAKE_BUILD_TYPE", "Debug"), ("EXECUTORCH_BUILD_XNNPACK", "OFF"), ("CMAKE_SKIP_RPATH", "OFF"),
                           ("CMAKE_CXX_FLAGS", "-march=x86-64 -march=native"), ("CMAKE_C_FLAGS", "-march=native"),
                           ("CMAKE_CXX_FLAGS", "-march=x86-64 -mavx2"), ("CMAKE_C_FLAGS", "-march=haswell"),
                           ("CMAKE_EXE_LINKER_FLAGS", "-static-libgcc")):
            with self.subTest(key=key):
                settings = linux_cache()
                settings["cmake-out/CMakeCache.txt"][key] = value
                self.assertFalse(pack.linux_options(settings))
        made_for_make(self.base, LLAMA, " -march=native")
        with self.assertRaisesRegex(SystemExit, "native"):
            pack.check_linux_flags(self.base)
        made_for_make(self.base, LLAMA)
        with self.assertRaisesRegex(SystemExit, "static"):
            pack.check_linux_flags(self.base)
        made_for_make(self.base, LLAMA, link=" -static-libstdc++ -static-libgcc")
        with self.assertRaisesRegex(SystemExit, "baseline"):
            pack.check_linux_flags(self.base)
        made_for_make(self.base, LLAMA, link=" -static-libstdc++ -static-libgcc -march=x86-64")
        pack.check_linux_flags(self.base)
        for folder, text, right in (
                ("portable.dir", "CXX_FLAGS = -O2 -march=x86-64 -mtune=generic -mno-avx2 -msse2", True),
                ("portable.dir", 'CXX_FLAGS = -march=x86-64 "-mavx2"', False),
                ("portable.dir", "# Custom options: a/portable.dir/x.c.o_OPTIONS = -O2;-mavx2", False),
                ("portable.dir", "# -march=native is not used", True),
                ("portable.dir", "CXX_FLAGS = -march=x86-64 -mavx2", False),
                ("portable.dir", "C_FLAGS = -march=haswell", False),
                ("portable.dir", "# Custom flags: a/portable.dir/x.c.o_FLAGS = -mavx2", False),
                ("xnnpack-microkernels-prod.dir", "# Custom flags: a/x-avx2.c.o_FLAGS = -mavx2", True),
                ("xnnpack-microkernels-prod.dir", "C_FLAGS = -march=native", False)):
            with self.subTest(text=text):
                with tempfile.TemporaryDirectory() as tmp:
                    write(Path(tmp)/folder/"flags.make", text+"\n")
                    with contextlib.nullcontext() if right else self.assertRaises(SystemExit):
                        pack.check_linux_flags(Path(tmp))

    def test_linux_shares_a_text(self):
        names = [f for f in rr.executorch_flags(MULTI) if f != "prompt_file"]
        for machine, absent in ((b"\x3e\0", []), (b"\xb7\0", ["prompt_file"])):
            data = b"\x7fELF".ljust(18, b"\1") + machine + b"\0first_prompt_file\0" + b"\0".join(f.encode() for f in names) + b"\0"
            self.assertEqual(absent, rr.missing_flags(MULTI, data))

    def test_mac_mlx(self):
        self.env.update(HOST="macos", JOBS="3")
        name = f"executorch-{TAG}-macos-arm64-mlx"
        out = Path(str(self.archive)+"-mac-mlx")
        archive = out/(name+".tar.gz")
        self.assertIn("gh release create macos-executorch-"+TAG+"-mlx ", self.invoke("--backend", "mlx"))
        self.assertIn("Check macOS frameworks", self.invoke("--backend", "mlx", failure="unknown framework", code=1))
        self.assertEqual(set(out.iterdir()), {archive, Path(str(archive)+".sha256"), out/"release.md"})
        calls = self.calls.read_text()
        for arg in ("--preset mlx-release", "--target install -j3", "-DEXECUTORCH_BUILD_MLX=ON",
                    "--target llama_main et_llama_passes", "metal --version", "apply --reverse"):
            self.assertIn(arg, calls)
        for arg in ("--preset llm-release", "--target gemma4", "gh release download", "gh release create"):
            self.assertNotIn(arg, calls)
        self.assertFalse((self.root/"patched").exists())
        old = rr.unpack(archive, self.base/name.replace(TAG, OLD), {INFO, SUMS, *rr.LICENCE_FILES, LLAMA, MULTI, SHADERS})
        info = rr.read_json(old/INFO)
        self.assertEqual((info["backend"], info["mlx_commit"], info["bench_commit"]), ("mlx", "1"*40, BENCH))
        self.assertEqual(set(info["runners"]), {LLAMA, MULTI})
        self.assertEqual(info["metallib"], dict(sha256=sha(old/SHADERS), size_bytes=(old/SHADERS).stat().st_size))
        self.assertFalse(os.access(old/SHADERS, os.X_OK))
        for program in (LLAMA, MULTI):
            self.assertTrue(os.access(old/program, os.X_OK))
            self.assertEqual(info["runners"][program]["minimum_macos"], "14.0")
            for tool in ("lipo", "codesign", "otool"):
                self.assertTrue(any(line.startswith(tool+" ") and line.endswith("/"+program) for line in calls.splitlines()))
        licences = (old/"THIRD_PARTY_LICENSES.txt").read_text()
        self.assertIn("MLX terms", licences)
        self.assertNotIn("string literal", licences)
        for body in [*KERNELS.values(), *FETCHED.values()]:
            self.assertEqual(licences.count(body), 1, body)
        notes = (out/"release.md").read_text()
        for word in ("MLX", SHADERS, MULTI, "14.0", "environment.lock.json", OLD, "44a74281", "9a06b0e2", "e957ab5c"):
            self.assertIn(word, notes)
        for word in ("XNNPACK export", "et_gemma4_passes", "library names match"):
            self.assertNotIn(word, notes)
        self.assertIn("fresh root", self.invoke(code=1))
        info["tag"] = OLD
        write(old/INFO, json.dumps(info))
        manifest(old)
        package(old, self.base/"downloads")
        (self.root/"patched").touch()  # A previous build stopped before cleanup.
        self.invoke("--backend", "mlx", failure="earlier mlx")
        self.assertFalse((self.root/"patched").exists())
        self.assertIn("gh release download macos-executorch-"+OLD+"-mlx ", self.calls.read_text())
        self.assertIn(OLD, (out/"release.md").read_text())
        self.assertNotIn("environment.lock.json", (out/"release.md").read_text())
        write(old/SHADERS, METAL_DATA.replace("data", "edit"))
        manifest(old)
        self.assertIn(SHADERS, self.invoke("--backend", "mlx", "--before", old, code=1))
        write(self.root/"src/executorch/cmake-out-mlx"/MODELS/"llama"/SHADERS, "changed")
        self.assertIn("build outputs changed", self.invoke("--backend", "mlx", code=1))

    def test_mlx_requires_mac(self):
        self.assertIn("macOS", self.invoke("--backend", "mlx", code=1))
        self.assertFalse(self.calls.exists())

    def test_mlx_at_hand_build_tag(self):
        self.env.update(HOST="macos", TAG=OLD, MACOSX_DEPLOYMENT_TARGET="27.0")
        result = self.invoke("--backend", "mlx", "--build-only")
        out = self.root/f"pkg-executorch-{OLD}-mac-mlx"
        self.assertEqual(json.loads(result.splitlines()[-1]),
                         {p.name: dict(size=p.stat().st_size, sha256=sha(p)) for p in out.iterdir() if p.is_file()})
        folder, names = rr.unpack_runners(out/f"executorch-{OLD}-macos-arm64-mlx.tar.gz", self.base/"unpacked", False, True)
        self.assertEqual(names, {LLAMA, MULTI})
        self.assertEqual(rr.read_json(folder/INFO)["bench_commit"], BENCH)
        texts = rr.read_json(out/rr.SOURCES)
        self.assertEqual(texts["extras/NOTICE.md"], "Terms of an extra library")
        self.assertNotIn("extras/docs/home/license.md", texts)
        self.assertEqual(texts[pack.MLX_KERNELS+"steel/example.metal"], KERNELS["steel/example.metal"])
        self.assertIn("environment.lock.json", (out/"release.md").read_text())

    def test_mlx_build_checks(self):
        self.env.update(HOST="macos")
        for fault, why in ((MULTI, "changed runner interface"), ("options-"+MULTI, "-flto"), ("tiny", SHADERS),
                           ("cexpf.h", "cexpf.h"), ("expm1f.h", "expm1f.h"),
                           ("path", "Local path|home directory path")):
            with self.subTest(fault=fault):
                self.assertRegex(self.invoke("--backend", "mlx", failure=fault, code=1), why)
                self.assertFalse((self.root/"patched").exists())
                self.root.rename(self.base/fault)

    def test_mlx_compares_each_hash(self):
        mac = rr.read_json(TOP/"environment.lock.json")["arms"]["executorch"]["mac"]
        pins = mac["backends"]["mlx"]["binaries"]
        write(self.root/"environment.lock.json", json.dumps({"arms": {"executorch": {"mac": mac}}}))
        info = dict(runners={name: dict(sha256=pin["sha256"]) for name, pin in pins.items()},
                    metallib=dict(sha256=pins[LLAMA]["metallib_sha256"]))
        for name, record in {**info["runners"], SHADERS: info["metallib"]}.items():
            saved = record["sha256"]
            record["sha256"] = "0"*64
            notes = rr.mlx_comparison(info, self.root)
            self.assertIn(f"{name} {saved} (different)", notes)
            self.assertEqual(notes.count("(same)"), 2)
            record["sha256"] = saved
        pins[MULTI]["backend"] = "xnnpack"
        write(self.root/"environment.lock.json", json.dumps({"arms": {"executorch": {"mac": mac}}}))
        with self.assertRaisesRegex(rr.common.ReleaseError, "environment.lock"):
            rr.mlx_comparison(info, self.root)

    def test_mac_and_changed_libraries(self):
        self.env.update(HOST="macos")
        old = make_previous(self.base, False)
        out = self.invoke("--before", old)
        self.draft(out, False)
        calls = self.calls.read_text()
        self.assertIn("--preset llm-release", calls)
        self.assertIn("--preset llama-release", calls)
        self.assertIn("--target gemma4_e2e_runner", calls)
        self.assertNotIn("gh release download", calls)
        self.assertIn("gh api", calls)
        self.assertNotIn("llvm-readelf", calls)
        self.assertIn("Xcode 27.0", Path(str(self.archive)+"-mac", "release.md").read_text())
        for failure in ("dylib", "gone"):
            self.assertIn("needed libraries changed", self.invoke("--before", old, failure=failure, code=1))
        for failure in ("library file", "install name"):
            self.assertIn("Mach-O executable", self.invoke("--before", old, failure=failure, code=1))
        self.assertNotIn("gh release create", self.calls.read_text())
        info = rr.read_json(old/INFO)
        info["cmake_cache"]["cmake-out/CMakeCache.txt"]["EXECUTORCH_ENABLE_LOGGING"] = "ON"
        write(old/INFO, json.dumps(info))
        manifest(old)
        self.assertIn("EXECUTORCH_ENABLE_LOGGING", self.invoke("--before", old, code=1))


class ReleaseTag(unittest.TestCase):
    def test_commit_with_other_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)/"executorch"
            git = ["git", "-C", source, "-c", "user.name=a", "-c", "user.email=a@example.com"]
            subprocess.run(["git", "init", "-q", source], check=True)
            (source/"CMakeLists.txt").write_text("")
            subprocess.run([*git, "add", "."], check=True)
            subprocess.run([*git, "commit", "-q", "-m", "release"], check=True)
            for tag in ("ci/rc4", "v1.6.0", "v1.6.0-rc4"):
                subprocess.run([*git, "tag", tag], check=True)
            env = {**os.environ, "ET_DIR": str(source), "ET_SRC": str(source), "ET_VENV": tmp+"/none", "ANDROID_NDK": tmp+"/none"}
            for script in ("scripts/executorch/build_llama_main_mac.sh", "scripts/executorch/build_llama_main_mac_mlx.sh",
                           "android/scripts/build_executorch_llama_main.sh"):
                for tag, right in (("v1.6.0", True), ("v1.5.1", False)):
                    done = subprocess.run(["bash", TOP/script], env={**env, "ET_TAG": tag}, capture_output=True, text=True)
                    said = done.stdout + done.stderr
                    with self.subTest(script=script, tag=tag):
                        self.assertNotEqual(0, done.returncode)
                        self.assertEqual(right, not re.search("describes as|observed .* != requested", said), said)
                        if right and "android" in script:
                            self.assertIn(f"executorch at {tag} (", said)


class Checks(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.old = make_previous(self.base, True)
        self.new = self.base/rr.stem(TAG, True)
        shutil.copytree(self.old, self.new)
        self.args = SimpleNamespace(ndk=self.base/"ndk", root=self.base/"work", tag=TAG, private_word=["farmA"], build_only=False)
        self.src = self.args.root/"src/executorch"
        self.data = rr.read_json(self.new/INFO)
        self.data["requested_tag"] = TAG
        self.bins = {}
        self.symbols = self.base/(self.new.name+"-symbols")
        for n, r in self.data["runners"].items():
            r.update(requested_tag=TAG, observed=TAG, commit=REV)
            self.bins[n] = self.new/n
            write(self.bins[n], n+" "+FLAGS[n], True)
        write(self.src/"LICENSE", "required terms")
        write(self.src/"examples/models/llama/LICENSE", TERMS)
        write(self.new/"NOTICE.txt", pack.notice(TAG, REV, BENCH))
        write(self.new/"THIRD_PARTY_LICENSES.txt", "required terms\n"+TERMS)
        self.lib = ""

    def command(self, *args):
        if args[0] == "git":
            if args[3] == "rev-parse":
                return BENCH
            self.assertIn("ls-files", args)
            return "LICENSE\0examples/models/llama/LICENSE\0"
        self.assertIn("llvm-readelf", str(args[0]))
        extra = self.lib if "new" in args[-1].parts else ""
        return "AArch64\n" + "".join(f"(NEEDED) [{lib}]\n" for lib in
                                       original(True)["runners"][LLAMA]["needed"]) + extra

    def check(self, damage="", remove=None):
        for n, p in self.bins.items():
            r = self.data["runners"][n]
            r[n+"_sha256"], r["size_bytes"] = sha(p), p.stat().st_size
            write(self.symbols/(n+".symbols.txt"), f"# {n} sha256 {sha(p)}: names\n")
        write(self.new/INFO, json.dumps(self.data))
        manifest(self.new)
        if remove:
            (self.new/remove).unlink()
        if damage == "inner":
            write(self.new/"NOTICE.txt", "wrong")
        if damage == "symbol":
            write(self.symbols/(LLAMA+".symbols.txt"), "wrong")
        archive = package(self.new, self.base/"out")
        package(self.symbols, self.base/"out")
        if damage == "outer":
            write(archive, "wrong")
        with patch.object(pack, "command", self.command), tempfile.TemporaryDirectory(dir=self.base) as tmp:
            assets = rr.asset_paths(archive.parent, TAG, True)
            return rr.check(self.args, self.old, assets, self.bins, REV, Path(tmp), {p: p.read_bytes() for p in assets})

    def test_break_checksums_and_symbol_link(self):
        self.check()
        for kind, error in (("outer", "Wrong SHA-256"), ("inner", "Wrong checksum"), ("symbol", "Wrong symbols")):
            with self.subTest(kind=kind), self.assertRaisesRegex(rr.common.ReleaseError, error):
                self.check(kind)

    def test_missing_and_extra_runner(self):
        write(self.new/"extra", "unexpected")
        with self.assertRaisesRegex(rr.common.ReleaseError, "extra"):
            self.check()
        (self.new/"extra").unlink()
        with self.assertRaisesRegex(rr.common.ReleaseError, GEMMA):
            self.check(remove=GEMMA)

    def test_one_program_under_two_names(self):
        write(self.new/"et_native_bench", (self.new/GEMMA).read_text(), True)
        with self.assertRaisesRegex(rr.common.ReleaseError, "two names"):
            self.check()

    def test_licence(self):
        self.args.build_only = True
        self.check()
        self.assertEqual(rr.read_json(self.base/"out"/rr.SOURCES), {"LICENSE": "required terms", rr.LLAMA_LICENCE: TERMS})
        write(self.new/"THIRD_PARTY_LICENSES.txt", "required terms\n"+TERMS.replace("Middle clause", ""))
        with self.assertRaisesRegex(rr.common.ReleaseError, "Missing licence examples/models/llama"):
            self.check()
        write(self.new/"THIRD_PARTY_LICENSES.txt", "other terms")
        with self.assertRaisesRegex(rr.common.ReleaseError, "Missing licence LICENSE"):
            self.check()

    def test_frameworks(self):
        folder = "/System/Library/Frameworks/"
        new = folder+"IOSurface.framework/Versions/A/IOSurface"
        self.assertEqual(rr.new_frameworks([], [new, new]), [new])
        for path in (new.replace("IOSurface", "Fictional"), new.replace("/A/", "/Z/"),
                     folder+"libOther.dylib", new.replace("Frameworks/", "PrivateFrameworks/"), "@rpath/IOSurface",
                     folder+"../IOSurface.framework/Versions/A/IOSurface", folder+"IOSurface.framework/Versions/A/Other"):
            self.assertFalse(rr.new_frameworks([], [path]), path)

    def test_library(self):
        self.lib = "(NEEDED) [libextra.so]"
        with self.assertRaisesRegex(rr.common.ReleaseError, "NEEDED"):
            self.check()
        for r in self.data["runners"].values():
            r["needed"].append("libextra.so")
        with self.assertRaisesRegex(rr.common.ReleaseError, "needed libraries changed"):
            self.check()

    def test_private(self):
        for words in ("farmA", "ghp_"+"a"*40, "/Users/owner", "/home/builder", "/var/tmp/job"):
            write(self.new/"NOTICE.txt", REV+"\n"+words)
            with self.subTest(words=words), self.assertRaisesRegex(rr.common.ReleaseError, "NOTICE.txt"):
                self.check()
        write(self.new/"NOTICE.txt", REV)
        write(self.new/GEMMA, "abc\0"+str(self.args.root)+"/a.cpp", True)
        with self.assertRaisesRegex(rr.common.ReleaseError, "Local path"):
            self.check()

    def test_binary_keys(self):
        data = b"\xff\0ghp_\0github_pat_\0AKIA\0hf_\0" + b"ghp_"+b"x"*35+b"\0"
        data += b"hf_"+b"A"*33+b"\0AKIA"+b"B"*15+b"\0github_pat_"+b"C"*81+b"\0"
        rr.public(GEMMA, data, self.args, binary=True)
        for key in (b"ghp_"+b"a"*36, b"github_pat_"+b"b"*82, b"AKIA"+b"B"*16, b"hf_"+b"z"*34,
                    b"AIza"+b"c"*35, b"-----BEGIN OPENSSH PRIVATE KEY-----", b"ya29."+b"e"*80,
                    b"sk-ant-api03-"+b"d"*95, b"ANTHROPIC_API_KEY="+b"x"*90, b"xoxb-"+b"5"*40):
            self.bins[GEMMA].write_bytes(data+b"prefix"+key+b"suffix\x80")
            with self.subTest(prefix=key[:5]), self.assertRaisesRegex(rr.common.ReleaseError, "Possible .* in "+GEMMA):
                self.check()

    def test_binary_private_word(self):
        data = b"\xff\0xy\0"
        with patch.object(rr.getpass, "getuser", return_value="xy"):
            rr.public(GEMMA, data, self.args, binary=True)
        self.bins[GEMMA].write_bytes(data+b"prefixfarmAsuffix")
        with self.assertRaisesRegex(rr.common.ReleaseError, "Private word in "+GEMMA):
            self.check()

    def test_flags(self):
        r = self.data["runners"][LLAMA]
        r["stage1_flags"] += ["-DCMAKE_C_FLAGS=-ffile-prefix-map=/a=. -ffile-prefix-map=/ndk=NDK"]
        self.check()
        r["stage1_flags"] += ["-DEXECUTORCH_NEW=1", "-DCMAKE_CXX_FLAGS=-ffile-prefix-map=/a=. -O1"]
        r["stage2_flags"].remove("-DSUPPORT_REGEX_LOOKAHEAD=ON")
        r["configured"]["EXECUTORCH_ENABLE_LOGGING"] = "OFF"
        with self.assertRaises(rr.common.ReleaseError) as error:
            self.check()
        for word in ("EXECUTORCH_ENABLE_LOGGING", "SUPPORT_REGEX_LOOKAHEAD", "EXECUTORCH_NEW", "CMAKE_CXX_FLAGS"):
            self.assertIn(word, str(error.exception))
        self.assertNotIn("CMAKE_C_FLAGS", str(error.exception))

    def test_wrong_revision_or_command(self):
        self.data["runners"][GEMMA]["commit"] = "f"*40
        with self.assertRaisesRegex(rr.common.ReleaseError, "Wrong source"):
            self.check()
        self.data["runners"][GEMMA]["commit"] = REV
        write(self.new/LLAMA, "model_path tokenizer_path prompt", True)
        with self.assertRaisesRegex(rr.common.ReleaseError, "max_new_tokens"):
            self.check()

    def test_launch_options(self):
        self.check()
        for name, path in self.bins.items():
            good = path.read_text()
            for flag in FLAGS[name].split():
                write(path, " ".join("missing_"+w if w == flag else w for w in good.split()))
                with self.subTest(name=name, flag=flag), self.assertRaisesRegex(rr.common.ReleaseError, flag):
                    self.check()
            write(path, good)

    def test_runtime_changes(self):
        runtime = rr.read_json(rr.RUNTIME)
        runtime["run"].append("--another_option=value")
        runtime["settings"]["more"] = ["--another_setting", "{value}"]
        path = self.base/"runtime.json"
        write(path, json.dumps(runtime))
        with patch.object(rr, "RUNTIME", path), self.assertRaisesRegex(rr.common.ReleaseError, "another_option.*another_setting"):
            self.check()

    def test_pass_checks(self):
        name = "et_llama_passes"
        r = self.data["runners"][name] = dict(self.data["runners"][LLAMA], binary=name)
        hook = "-DCMAKE_PROJECT_llama_runner_INCLUDE=$BUILD_ROOT/bench/android/executorch/passes.cmake"
        r["stage2_flags"] = [*r["stage2_flags"], hook]
        self.bins[name] = self.new/name
        write(self.args.root/"bench/LICENSE", "required terms")
        write(self.bins[name], PASS_FLAGS+" prompt_file", True)
        self.check()
        for flag in (PASS_FLAGS+" prompt_file").split():
            write(self.bins[name], name+" restore "+(PASS_FLAGS+" prompt_file").replace(flag, ""), True)
            with self.subTest(flag=flag), self.assertRaisesRegex(rr.common.ReleaseError, flag):
                self.check()
        write(self.bins[name], PASS_FLAGS+" prompt_file", True)
        for extra in ("-DEXECUTORCH_NEW=1", hook+".other"):
            r["stage2_flags"].append(extra)
            with self.assertRaisesRegex(rr.common.ReleaseError, name):
                self.check()
            r["stage2_flags"].pop()
        write(self.args.root/"bench/LICENSE", "other terms")
        with self.assertRaisesRegex(rr.common.ReleaseError, "LICENSE"):
            self.check()

    def test_archive_members(self):
        folder = self.base/"bad"
        folder.mkdir()
        archive = folder/"bad.tar.gz"
        for member in ("../escape", "bad/file", "duplicate"):
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(folder, "bad", recursive=False)
                tar.add(self.old/INFO, "bad/data")
                bad = tarfile.TarInfo("bad/data" if member == "duplicate" else member)
                bad.type, bad.linkname = tarfile.SYMTYPE, "../escape"
                tar.addfile(bad)
            write(Path(str(archive)+".sha256"), f"{sha(archive)}  {archive.name}\n")
            with self.assertRaises(rr.common.ReleaseError):
                rr.unpack(archive, self.base/member.replace("/", "_"), {"file", "data"})

    def test_release_index_keeps_symbols_out_of_the_runner_list(self):
        import release_manifest
        stem = rr.stem(TAG, True)
        files = [{"name": stem+suffix} for suffix in (".tar.gz", "-symbols.tar.gz", ".tar.gz.sha256")]
        self.assertEqual(release_manifest.archive_assets(files), files[:1])

    def test_bad_tag(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rr.main(["../wrong", "--root", str(self.base/"absent")]), 1)
        self.assertFalse((self.base/"absent").exists())


if __name__ == "__main__":
    if sys.argv[1:2] == ["fake"]:
        sys.exit(fake(sys.argv[2], sys.argv[3:]))
    import in_parts
    sys.exit(in_parts.main(small=True))

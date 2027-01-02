#!/usr/bin/env python3
"""Prepare an ExecuTorch release. Print the command to make a draft."""
import argparse
from contextlib import contextmanager, redirect_stdout
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import time
from tempfile import TemporaryDirectory, mkdtemp

sys.dont_write_bytecode = True
TOP = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(TOP/"android/scripts"), str(TOP/"scripts"), str(TOP)]
import release_litert_lm_android as common
from release_litert_lm_android import require, sha256_file as sha
from release_manifest import EXECUTORCH_TAG, LICENCE_FILES, VERSION, read_json, write_json
import release_package as pack
from release_package import METALLIB, LLAMA_PROGRAMS, package_dir, stem
from secret_patterns import SECRET_RES

REMOTE = pack.SOURCE_URL + ".git"
MODULES = ["third-party/" + n for n in "flatbuffers flatcc gflags json pocketfft ao".split()] + [
    pack.EIGEN, "backends/xnnpack/third-party", "backends/vulkan/third-party"]
INFO, SUMS = "BUILD_INFO.json", "SHA256SUMS"
SOURCES = "source-licences.json"
RUNTIME = TOP/"next/lists/runtimes/executorch.json"
LLAMA_LICENCE = "examples/models/llama/LICENSE"
PASSES = {"et_llama_passes": "llama_main", "et_gemma4_passes": "gemma4_e2e_runner"}     # ours: the maker's program beside it
TOOLS = (
    "pyyaml==6.0.5", "cmake==4.5.2", "ninja==1.13.2",
    "zstd==1.5.7.2", "certifi==2026.11.20", "packaging==26.4",
)

# Builds and pip run code of others. They get these names from the caller's environment and nothing else.
ENV = frozenset("""
    PATH HOME USER LOGNAME SHELL TMPDIR TZ LANG LC_ALL LC_CTYPE LD_LIBRARY_PATH SSL_CERT_FILE SSL_CERT_DIR
    ANDROID_NDK ANDROID_NDK_HOME ANDROID_HOME ANDROID_SDK_ROOT ANDROID_SERIAL JAVA_HOME
    DEVELOPER_DIR SDKROOT TOOLCHAINS MACOSX_DEPLOYMENT_TARGET
    JOBS ET_JOBS CMAKE_BUILD_PARALLEL_LEVEL PIP_CACHE_DIR PIP_NO_CACHE_DIR GITHUB_ACTIONS RUNNER_ENVIRONMENT
""".split())
# For gh alone: its sign-in, and where it keeps one.
GH_NAMES = frozenset("""GH_TOKEN GITHUB_TOKEN GH_CONFIG_DIR XDG_CONFIG_HOME DBUS_SESSION_BUS_ADDRESS
    GH_PROMPT_DISABLED GH_NO_UPDATE_NOTIFIER""".split())

# Binary data has no word boundaries. Look for complete token formats, not short examples or variable names.
BINARY_KEYS = re.compile(
    rb"gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{82}|hf_[A-Za-z0-9]{34}|AKIA[A-Z0-9]{16}"
    rb"|AIza[\w-]{35}|ya29\.[\w-]{40}|xox[baprs]-[A-Za-z0-9-]{30}|sk-ant-[\w-]{80}"
    rb"|ANTHROPIC_API_KEY\s*[=:]\s*['\"]?[\w-]{80}|-----BEGIN [A-Z ]*PRIVATE KEY-----")


def executorch_programs(android):
    return set(PASSES.values()) | ({"et_native_bench"} if android else set())


def executorch_flags(name):
    runtime = read_json(RUNTIME)
    if any(spec["program"] == name for spec in runtime["programs"].values()):
        args = runtime["run"] + [word for setting in runtime["settings"].values() for word in setting]
        args.append("--prompt")  # The example in the release notes uses this too.
    else:
        # Ask the phone benchmark for a command without starting the program.
        from android.bench import run_cell
        model = "gemma-4-E2B-it.pte" if PASSES.get(name, name) == "gemma4_e2e_runner" else "Qwen3-0.6B.pte"
        task = "native-benchmark-1024x256" if name == "et_native_bench" else "short-chat"
        plan = run_cell.settings("android", run_cell, "executorch", "xnnpack", model, task, "prompt", 128, None, 2048,
                                 two_pass=name in PASSES)
        require(Path(plan.command[1]).name == name, f"Check the benchmark command for {name}")
        args = plan.args
    return [word[2:].partition("=")[0] for word in args if word.startswith("--")]


def missing_flags(name, data):
    # A gflags name is a string of its own. The file name also contains "passes".
    absent = [f for f in executorch_flags(name) if not re.search(rb"\b"+re.escape(f.encode())+rb"(?=[\0\s=]|$)", data)]
    if absent == ["prompt_file"] and name == "et_llama_passes" and data[:4]+data[18:20] == b"\x7fELF\x3e\0" and b"\0first_prompt_file\0" in data:
        return []       # the linker for x86-64 keeps a text only once when it is the end of another
    return absent


def check_flags(folder, runners):
    for name in runners:
        absent = missing_flags(name, (folder/name).read_bytes())
        require(not absent, f"Check {name} options: {absent}")


def stage_flags(name, stage, flags):
    """The options of a stage without the include that adds one of our programs to it."""
    project = {("et_llama_passes", "stage2_flags"): "llama_runner",
               ("et_gemma4_passes", "stage3_flags"): "gemma4_e2e_runner"}.get((name, stage))
    hook = f"-DCMAKE_PROJECT_{project}_INCLUDE=$BUILD_ROOT/bench/android/executorch/passes.cmake"
    if project and hook in flags:
        flags = list(flags)
        flags.remove(hook)
    return flags


def open_log(path, flags):
    log = os.open(path, flags | os.O_NOFOLLOW, 0o600)
    if os.fstat(log).st_nlink != 1:
        os.close(log)
        raise common.ReleaseError(f"Linked path in --root: {path}")
    return log


@contextmanager
def step(root, name):
    path = root/f"{name}.log"
    print(f"{name}  {path}", flush=True)
    with open(path, "a+", errors="replace", opener=open_log) as log, redirect_stdout(log):
        start = log.tell()
        try:
            yield
            print("OK")
        except (Exception, SystemExit) as error:
            if getattr(error, "output", None):
                print(error.output.rstrip())
            log.seek(start)
            lines = log.read().splitlines()
            print(error)
            detail = lines[-1] if lines and isinstance(error, subprocess.CalledProcessError) else str(error)
            first = next((s for s in lines if re.search(r"(?i)error:|\b(?:cmake error|failed:|fatal:)", s)), detail)
            hint = "Check this tag's CMake flags, presets and source paths against the build script." if name == "build" else ""
            raise common.ReleaseError(f"{name} failed ({path})\n{first}\n{hint}".rstrip()) from error


def run(argv, env=None):
    subprocess.run(common.show(argv), env=env, stdout=sys.stdout, stderr=subprocess.STDOUT, check=True)


def github_read(read, *args, **kwargs):
    """gh and git can exit with just a connection error, without an HTTP status."""
    for delay in (1, 2, 0):
        try:
            return read(*args, **kwargs)
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError, common.ReleaseError) as error:
            detail = getattr(error, "stderr", None) or getattr(error, "output", None) or error
            if not delay or re.search(r"HTTP(?:/\S+)? 4\d\d\b", str(detail)):
                raise
            if isinstance(error, common.ReleaseError) and not str(error).startswith(("gh exited", "git exited", "could not check")):
                raise
            time.sleep(delay)


def git_env():
    return {k: v for k, v in os.environ.items() if k in ENV}


def gh_env(source=os.environ):
    return {k: v for k, v in source.items() if k in ENV or k in GH_NAMES}


def resolve_tag(tag):
    return github_read(common.resolve_tag, tag, REMOTE, env=git_env())


def clone(args):
    dest = args[-1]
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=dest.parent) as tmp:
            run([*args[:-1], Path(tmp)/"clone"])
            (Path(tmp)/"clone").rename(dest)


def prepare_root(root):
    require(not root.is_symlink(), f"Linked --root {root}")
    root.mkdir(parents=True, exist_ok=True)
    mark = root/".executorch"
    if not any(root.iterdir()):
        with mark.open("xb") as stream:
            stream.write(b"ExecuTorch release\n")
    require(not mark.is_symlink() and mark.is_file() and mark.read_bytes() == b"ExecuTorch release\n",
            f"Unmarked --root {root}. Run again with --root set to an empty directory.")


def check_path(root, path):
    for part in path.relative_to(root).parts:
        root = root/part
        require(not root.is_symlink(), f"Linked path in --root: {root}")


def keep(root, path):
    check_path(root, path)
    if path.exists():
        saved = Path(mkdtemp(dir=root, prefix="saved-"))/path.name
        path.rename(saved)
        print(f"Kept {path} as {saved}", file=sys.stderr)


def snapshot(stamp, files, prepare, optional=()):
    """Only a successful command and all its original outputs qualify for reuse."""
    for path in [*files, *optional]:
        check_path(stamp.parent, path)
    def digests():
        return {str(p): sha(p) for p in [*files, *(p for p in optional if p.exists())]}
    if not stamp.exists() or not all(p.is_file() for p in files):
        keep(stamp.parent, stamp)
        prepare()
        write_json(stamp, digests())
    else:
        print("Rechecking", stamp.name)
        require(read_json(stamp) == digests(), f"{stamp.stem} outputs changed")


def undo_mlx_patches(src, commit):
    mlx, patches = src/pack.MLX, src/"backends/mlx/patches"
    check_path(src, mlx/".git")
    status = ("status", "--porcelain", "--untracked-files=all")
    if not (mlx/".git").exists() or not pack.git(mlx, *status):
        return
    require(pack.git(src, "rev-parse", "HEAD") == commit and pack.git(mlx, "rev-parse", "--show-toplevel") == str(mlx)
            and pack.git(mlx, "rev-parse", "HEAD") == pack.git(src, "rev-parse", "HEAD:"+pack.MLX),
            f"Wrong checkout for {mlx}")
    check_path(src, patches)
    changes = pack.git(src, *status, "--ignored", "--", patches)
    require(not changes, f"Changed MLX patches: {changes}")
    # A patch can still apply after someone edits another part of the same file.
    # Try the reversals on a copy and require that they leave exactly the pinned tree.
    with TemporaryDirectory(dir=src.parents[1]) as tmp:
        copy = shutil.copytree(mlx, Path(tmp)/"mlx", symlinks=True, ignore=shutil.ignore_patterns(".git"))
        applied = []
        for patch in sorted(patches.glob("*.patch"), reverse=True):
            if not subprocess.run(common.git(copy, "apply", "--reverse", "--no-index", patch), capture_output=True).returncode:
                applied.append(patch)
        changes = pack.git(mlx, f"--work-tree={copy}", *status)
        require(not changes, f"Unexpected changes in {mlx}: {changes}")
        for patch in applied:
            run(common.git(mlx, "apply", "--reverse", patch))


def own_source(bench, head):
    """The benchmark at this commit without its records. They take over 1 GB and no build reads them."""
    clone(["git", "clone", "--no-hardlinks", "--no-checkout", TOP, bench])
    run(common.git(bench, "sparse-checkout", "set", "--no-cone", "/*", "!/results/"))
    run(common.git(bench, "checkout"))
    pack.clean(bench, head)


def sources(root, tag, host, ndk, mlx=False):
    src, bench = root/"src/executorch", root/"bench"
    with step(root, "source"):
        head = pack.git(TOP, "rev-parse", "HEAD")
        require(common.COMMIT.fullmatch(head), "Expected a full benchmark commit")
        target = root/"source.json"
        commit = read_json(target)[1] if target.exists() else resolve_tag(tag)
        facts = [tag, commit, host, head, str(ndk)]
        if mlx:
            facts.append("mlx")
        if target.exists():
            require(read_json(target) == facts, "Different tag, platform, backend, benchmark or NDK. Use a fresh root.")
        else:
            write_json(target, facts)
        own_source(bench, head)
        require((bench/"scripts/executorch/release_runners.py").is_file(), "Commit the release scripts before building")
        github_read(clone, common.clone_command(tag, src, REMOTE))
        require(pack.git(src, "rev-parse", f"refs/tags/{tag}^{{commit}}") == commit, f"Wrong tag {tag}")
        if mlx:
            undo_mlx_patches(src, commit)
        common.verify_checkout(src, commit, None, REMOTE)
        paths = ["CMakeLists.txt", "examples/models/llama/CMakeLists.txt", "examples/models/llama/main.cpp"]
        if not mlx and host != "linux":
            paths.extend(["examples/models/gemma4/e2e_runner.cpp", "examples/models/gemma4/runner/gemma4_runner.cpp"])
        for path in paths:
            require((src/path).is_file(), f"Missing {path}. Check the source layout of {tag}.")
        pins = re.findall(r'^TORCH_VERSION *= *"(\d+\.\d+\.\d+(?:[.a-z0-9]+)?)" *$', (src/"torch_pin.py").read_text(), re.M)
        require(len(pins) == 1, f"Check TORCH_VERSION in {tag}'s torch_pin.py")
    with step(root, "submodules"):
        groups = [MODULES, ["--recursive", "extension/llm/tokenizers"]] if ndk else [["--recursive"]]
        for group in groups:
            status = ("submodule", "status", *group)
            found = pack.git(src, *status)
            if any(line.startswith("-") for line in found.splitlines()):
                github_read(run, common.git(src, "submodule", "update", "--init", "--depth", "1", "-j", "8", *group))
                found = pack.git(src, *status)
            require(found, f"Missing submodules in {group}")
            pack.populated(found)
    return head, commit, pins[0]


def tools(root, pin, cpu_wheel):
    venv = root/"venv"
    python, pip = venv/"bin/python", venv/"bin/pip"
    marker = venv/"torch.json"
    with step(root, "venv"):
        if not pip.is_file() or not python.is_file():
            keep(root, venv)
            run(["python3", "-m", "venv", venv])
    with step(root, "torch"):
        if not marker.exists():
            spec = [pip, "install", f"torch=={pin}"]
            try:
                run(spec + (["--index-url", "https://download.pytorch.org/whl/cpu"] if cpu_wheel else []))
            except subprocess.CalledProcessError:
                run(spec + ["--pre", "--index-url", "https://download.pytorch.org/whl/test/cpu"])
            run([pip, "install", *TOOLS])
        seen = pack.command(python, "-I", "-c", 'import torch, torchgen, yaml, importlib.metadata as m; print(m.version("torch"))')
        require(seen.split("+")[0] == pin, f"Found torch {seen}, expected {pin}")
        if marker.exists():
            require(read_json(marker) == seen, "Torch changed in venv")
        else:
            write_json(marker, seen)
        return seen


def build(root, tag, commit, pin, ndk, runners, mlx=False, linux=False):
    bench, src, venv = root/"bench", root/"src/executorch", root/"venv"
    env = dict(os.environ, ET_TAG=tag, ET_DIR=str(src), ET_SRC=str(src), ET_VENV=str(venv),
               ET_PYTHON=str(venv/"bin/python"), ET_RUNNERS=" ".join(runners), ET_BACKEND="xnnpack",
               ET_PACKAGE="1", ET_STAGE1_EXTRA="", BENCH_BIN_ROOT=str(root/"bin"), ET_REPLACE="1",
               CMAKE_GENERATOR="Unix Makefiles", PATH=f"{venv}/bin:{os.environ['PATH']}")
    if tag != pack.TAG or mlx or linux:
        env["CFLAGS"] = env["CXXFLAGS"] = env["OBJCFLAGS"] = env["OBJCXXFLAGS"] = env["ET_CFLAGS"] = f"-ffile-prefix-map={root}=." + (f" -ffile-prefix-map={ndk}=NDK" if ndk else "")
    folder = bench/("android/scripts" if ndk else "scripts/executorch")
    if linux:
        env.update(ET_TARGET="linux", CC="gcc", CXX="g++", LDFLAGS="-static-libstdc++ -static-libgcc", LC_ALL="C")
        env["CFLAGS"] = env["CXXFLAGS"] = env["CFLAGS"]+" -march=x86-64"
    raw = root/f"bin/executorch-{tag}"
    made = src/("cmake-out-mlx" if mlx else "cmake-out")
    binaries = {n: raw/n if ndk else made/"examples/models"/d/n for n, d in runners.items()}
    outputs = list(binaries.values())
    passes = {n: (raw if ndk else root/"passes")/n for n, maker in PASSES.items()
              if maker in runners and (mlx or linux or tag != pack.TAG)}
    optional = []
    if mlx or linux:
        outputs.extend(passes.values())
    else:
        optional.extend(passes.values())
    if mlx:
        env.update(ET_BACKEND="mlx", MACOSX_DEPLOYMENT_TARGET="14.0", JOBS=env.get("JOBS", "3"))
        # MLX searches beside the executable first. Its last fallback embeds the build directory.
        env["CXXFLAGS"] += r' -UMETAL_PATH -DMETAL_PATH=\"/dev/null/mlx.metallib\"'
        env["OBJCXXFLAGS"] = env["CXXFLAGS"]
        outputs.append(binaries["llama_main"].parent/METALLIB)
    if ndk:
        env["ANDROID_NDK"] = str(ndk)
        env["ET_RUNNERS"] = " ".join([*runners, *passes])
        outputs += [raw/INFO, raw/SUMS, *(Path(f"{raw}-symbols")/f"{n}.symbols.txt.gz" for n in runners)]
        optional += [Path(f"{raw}-symbols")/f"{n}.symbols.txt.gz" for n in passes]
    with step(root, "build"):
        script = folder/("build_executorch_llama_main.sh" if ndk else "build_llama_main_mac.sh")
        if mlx:
            script = folder/"build_llama_main_mac_mlx.sh"
        def compile_runners():
            keep(root, root/"package.json")
            if ndk:
                keep(root, raw)
                keep(root, Path(f"{raw}-symbols"))
            try:
                run(["bash", script], env)
                if not ndk and passes:
                    keep(root, root/"passes")
                    for name in passes:
                        try:
                            run(["bash", folder/"build_passes_mac.sh", made, root/"passes"],
                                dict(env, ET_RUNNERS=name))
                        except subprocess.CalledProcessError:
                            if mlx or linux:
                                raise
                            keep(root, passes[name])
                            print(f"WARN: omitted {name} after a build failure")
            finally:
                if mlx:
                    undo_mlx_patches(src, commit)
        snapshot(root/"build.json", outputs, compile_runners, optional)
        binaries.update((n, p) for n, p in passes.items() if p.exists())
        for name in passes.keys() - binaries.keys():
            print(f"WARNING: {omitted(name)} See {root/'build.log'}", file=sys.stderr)
        if ndk:
            cache = pack.cache_values(src/"cmake-out-android")
            flags = read_json(raw/INFO)["runners"]["llama_main"]["stage1_flags"]
            expected = dict(f[2:].split("=", 1) for f in flags if f.startswith("-DEXECUTORCH_"))
            wrong = [f"{key}={value}" for key, value in expected.items() if cache.get(key) != value]
            require(not wrong, f"CMake did not configure {wrong}")
    with step(root, "package"):
        pins = root/"pins.json"
        args = [folder/"package_executorch_android.sh", root, ndk] if ndk else [folder/"package_executorch_mac.sh", root]
        if tag != pack.TAG or mlx or linux:
            args += [tag, commit, pins if ndk else pin]
        out = root/package_dir(tag, ndk, mlx, linux)
        assets = asset_paths(out, tag, ndk, mlx, linux)
        def package():
            if ndk and tag != pack.TAG:
                keep(root, pins)
                values = {n+"_sha256": sha(p) for n, p in binaries.items()}
                write_json(pins, {"executorch": {tag: dict(values, observed=tag, requested_tag=tag, commit=commit)}})
            keep(root, out)
            run(["bash", *args], env)
        snapshot(root/"package.json", assets, package)
    return binaries, assets


def release_label(tag, host, mlx):
    return f"{host}-executorch-{tag}" + ("-mlx" if mlx else "")


def asset_paths(folder, tag, ndk, mlx=False, linux=False):
    stems = [stem(tag, ndk, mlx, linux)] + ([stem(tag, ndk)+"-symbols"] if ndk else [])
    return [folder/(s+end) for s in stems for end in (".tar.gz", ".tar.gz.sha256")]


def previous(root, tag, host, before, mlx=False):
    android, linux = host == "android", host == "linux"
    if before:
        if linux and before.is_file() and before.name == "first-linux" and before.read_text() == tag:
            return None
        if mlx and before.resolve() == TOP/"environment.lock.json":
            return None
        if (before/INFO).exists():
            return before
        pattern = stem("*", android, mlx, linux)
        choices = list(before.glob(pattern+".tar.gz")) or list(before.glob(pattern))
        require(len(choices) == 1, f"Expected one {host} runner archive or its unpacked folder in {before}")
        return choices[0]
    dest = root/"before"
    if not dest.exists():
        env = gh_env(common.GH_ENV)
        tags = github_read(common.run, ["gh", "api", "--paginate", f"repos/{common.REPO}/releases", "--jq",
                           ".[] | select(.draft == false and .prerelease == false) | .tag_name"],
                           capture=True, env=env).splitlines()
        older = [m[2] for t in tags if (m := EXECUTORCH_TAG.fullmatch(t)) and (m[1], bool(m[3])) == (host, mlx)
                 and number(m[2]) < number(tag)]
        if (mlx or linux) and not older:
            return None
        require(older, f"No earlier {host} release for {tag}")
        old = max(older, key=number)
        name = stem(old, android, mlx, linux)+".tar.gz"
        def download():
            with TemporaryDirectory(dir=root) as tmp:
                run(["gh", "release", "download", release_label(old, host, mlx), "--repo", common.REPO, "--dir", tmp,
                     "--pattern", name, "--pattern", name+".sha256"], env)
                checksum(Path(tmp)/name)
                Path(tmp).rename(dest)
        github_read(download)
    return previous(root, tag, host, dest, mlx)


def number(tag):
    require(re.fullmatch(VERSION, tag), f"Invalid release {tag}")
    return tuple(map(int, tag[1:].split(".")))


def checksum(path, read=Path.read_bytes):
    text = read(Path(str(path)+".sha256")).decode()
    sums = common.checksums(text, {path.name})
    require(text.splitlines() == [sums[path.name]+"  "+path.name], f"Invalid SHA256 line for {path.name}")
    data = read(path)
    require(hashlib.sha256(data).hexdigest() == sums[path.name], f"Wrong SHA-256 for {path.name}")
    return data


def unpack(path, dest, expected, optional=(), read=None):
    if read is None and path.is_dir():
        require(expected <= {p.name for p in path.iterdir()} <= expected.union(optional) and all(p.is_file() and not p.is_symlink()
                for p in path.iterdir()), f"Unexpected runner set or file type in {path}")
        return path
    data = checksum(path, read or Path.read_bytes)
    top = path.name.removesuffix(".tar.gz")
    missing = {f"{top}/{n}" for n in expected.union(optional)} | {top}
    dest.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for m in archive:
            require(m.name in missing, f"Unexpected or duplicate member {m.name}")
            missing.remove(m.name)
            if m.name == top and m.isdir():
                continue
            require(m.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and not m.linkname and m.name != top,
                    f"Expected regular file {m.name}")
            p = dest/Path(m.name).name
            p.write_bytes(archive.extractfile(m).read())
            p.chmod(m.mode & 0o755)
    missing -= {f"{top}/{n}" for n in optional}
    require(not missing, f"Missing files {missing}")
    return dest


def contents(runners, mlx):
    return {INFO, SUMS, *LICENCE_FILES, *runners} | ({METALLIB} if mlx else set())


def unpack_runners(path, dest, android, mlx=False, read=None, linux=False):
    runners = LLAMA_PROGRAMS if mlx or linux else executorch_programs(android)
    folder = unpack(path, dest, contents(runners, mlx), () if mlx or linux else PASSES, read)
    return folder, runners | {n for n in PASSES if (folder/n).is_file()}


def unpack_symbols(path, dest, folder, runners, read=None):
    symbols = unpack(path, dest, {n+".symbols.txt" for n in runners}, read=read)
    for n in runners:
        p = symbols/(n+".symbols.txt")
        require(p.read_text().startswith(f"# {n} sha256 {sha(folder/n)}: "), f"Wrong symbols for {n}")
    return symbols


def public(name, data, args, binary=False):
    paths = [args.root, str(args.root).removeprefix("/private"), TOP, Path.home(), args.ndk]
    require(not pack.MAC_HOME_PATH.search(data) and not re.search(rb"/(?:private/)?(?:var/)?(?:tmp|folders)/", data)
            and not any(os.fsencode(p) in data for p in paths if p), f"Local path in {name}")
    if binary:
        require(not any(word.encode() in data for word in args.private_word if word), f"Private word in {name}")
        require(not BINARY_KEYS.search(data), f"Possible credential in {name}")
    else:
        text = data.decode()
        hosted = os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") != "self-hosted"
        host = "" if hosted else socket.gethostname()
        user = getpass.getuser()
        if user == "runner" and os.getenv("GITHUB_ACTIONS") == "true":
            user = None  # The public account name also occurs in "runner package".
        words = {host, host.split(".")[0], user, os.getenv("ANDROID_SERIAL"), *args.private_word}
        for word in words - {None, "", "root", "localhost"}:
            require(not re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.I), f"Private word in {name}")
        for label, regex in SECRET_RES:
            require(not regex.search(text), f"Possible {label} in {name}")


def package_info(folder, runners, ndk, mlx=False, linux=False):
    info = read_json(folder/INFO)
    require(info["engine"] == "executorch" and info["backend"] == ("mlx" if mlx else "xnnpack")
            and info["runners"].keys() == set(runners),
            "Wrong backend or runner set")
    sums = common.checksums((folder/SUMS).read_text(), contents(runners, mlx) - {SUMS})
    for n, digest in sums.items():
        require((folder/n).stat().st_size and sha(folder/n) == digest, f"Wrong checksum for {n}")
    tag = info["requested_tag" if ndk else "tag"]
    commit = info["runners"]["llama_main"]["commit"] if ndk else info["commit"]
    require(common.COMMIT.fullmatch(commit), "Missing release commit")
    for record in (info, *info["runners"].values()):
        require(record.get("commit", commit) == commit
                and all(record.get(k, tag) == tag for k in ("observed", "requested_tag", "tag")),
                "Wrong source for runner package")
        require(record.get("bench_commit", info.get("bench_commit")) == info.get("bench_commit"), "Wrong benchmark commit")
    if linux:
        require(set(runners) == LLAMA_PROGRAMS and pack.linux_options(info.get("cmake_cache", {})),
                "Wrong Linux XNNPACK programs or options")
    if mlx:
        path = folder/METALLIB
        require(not ndk and set(runners) == LLAMA_PROGRAMS and common.COMMIT.fullmatch(info["mlx_commit"]),
                "Wrong MLX programs or commit")
        require(pack.mlx_options(info.get("cmake_cache", {})), "Wrong MLX options for macOS 14.0")
        require(not (path.stat().st_mode & 0o111) and path.stat().st_size >= 88 and path.read_bytes().startswith(b"MTLB")
                and info["metallib"] == dict(sha256=sums[METALLIB], size_bytes=path.stat().st_size), "Wrong mlx.metallib")
    for n, r in info["runners"].items():
        path = folder/n
        require(os.access(path, os.X_OK) and path.stat().st_size == r["size_bytes"]
                and sums[n] == r[n+"_sha256" if ndk else "sha256"], f"Wrong build of {n}")
        require(r.get("sha256", sums[n]) == r.get(n+"_sha256", sums[n]) == sums[n], f"Wrong checksum for {n}")
        if ndk:
            require(r["observed"] == r["requested_tag"] == tag and r["commit"] == commit, f"Wrong source for {n}")
        if linux:
            minimum, libs = pack.linux_libraries(path, require, dict(git_env(), LC_ALL="C"))
            require(r.get("minimum_glibc") == minimum and r.get("needed") == libs,
                    f"{n} glibc or NEEDED differs from {INFO}")
        if mlx:
            require(pack.mlx_backend(path.read_bytes()), f"Wrong backend in {n}")
            require(r.get("minimum_macos") == "14.0", f"Wrong minimum macOS for {n}")
    return tag, commit, info


def inspect(folder, runners, ndk, mlx=False, linux=False):
    tag, commit, info = package_info(folder, runners, ndk, mlx, linux)
    options, needed = {}, {}
    for n, r in info["runners"].items():
        path = folder/n
        if ndk:
            output = pack.command(ndk/"toolchains/llvm/prebuilt/linux-x86_64/bin/llvm-readelf", "-h", "-d", path)
            require("AArch64" in output, f"{n} is not arm64")
            libs = re.findall(r"\(NEEDED\).*?\[(.*?)\]", output)
            require(sorted(libs) == sorted(r["needed"]), f"{n} NEEDED differs from {INFO}")
            options.update({f"{n}/configured/{k}": v for k, v in r["configured"].items()})
            for key, flags in r.items():
                if key.endswith("_flags"):
                    for flag in stage_flags(n, key, flags):
                        option, _, value = flag.partition("=")
                        if value and all(w.startswith("-ffile-prefix-map=") for w in value.split()):
                            continue        # names of folders, no other code
                        field = f"{n}/{key}/{option}"
                        require(field not in options, f"Duplicate option {field}")
                        options[field] = value
        elif linux:
            libs = r["needed"]
        else:
            minimum, libs = pack.mac_libraries(path)
            require(minimum == r["minimum_macos"] and int(minimum.split(".")[0]) >= 14, f"Wrong minimum macOS for {n}")
            options[n+"/minimum_macos"] = r["minimum_macos"]
        require(libs, f"No library information for {n}")
        needed[n] = sorted(libs)
    for name, maker in PASSES.items():
        if name in needed:
            def settings(program):
                return {k.split("/", 1)[1]: v for k, v in options.items() if k.startswith(program+"/")}
            require(settings(name) == settings(maker), f"Check build options for {name} against {maker}")
            require(needed[name] == needed[maker], f"{name} needed libraries changed from {maker}")
    options = {k: v for k, v in options.items() if k.split("/", 1)[0] not in PASSES}
    if not ndk:
        options.update({f"{file}/{k}": v for file, opts in info["cmake_cache"].items() for k, v in opts.items()})
    return tag, commit, options, needed, info


def check_licences(folder, tag, commit, eigen, sources, bench, mlx_commit=None, gcc=None):
    require(common.COMMIT.fullmatch(eigen) and (folder/"NOTICE.txt").read_text() == pack.notice(tag, commit, eigen, mlx_commit, gcc),
            "Wrong NOTICE.txt")
    texts = (folder/"THIRD_PARTY_LICENSES.txt").read_text()
    sources = dict(sources)
    require(sources.get("LICENSE"), "Missing licence LICENSE")
    if mlx_commit:
        pack.check_mlx_texts(sources, texts, require)
        for name, digest in pack.MLX_DEPS.items():
            body = texts.partition(pack.licence_heading(name))[2].partition("\n\n"+"="*78+"\n")[0].strip()
            require(hashlib.sha256(body.encode()).hexdigest() == digest, f"Wrong licence: {name}")
    if gcc:
        sources.update(pack.gcc_licences())
    for name, body in sources.items():
        require(body and body in texts, f"Missing licence {name}")
    require("llama 2 community license agreement" in " ".join(sources.get(LLAMA_LICENCE, "").lower().split()),
            f"Check the Llama 2 licence in {LLAMA_LICENCE}")
    if bench:
        terms = (bench/"LICENSE").read_text().strip()
        require(terms and terms in texts, "Missing licence bench/LICENSE")


def inventory(data):
    return {p.name: dict(size=len(raw), sha256=hashlib.sha256(raw).hexdigest()) for p, raw in data.items()}


def check(args, old, assets, binaries, commit, tmp, data, mlx=False, linux=False):
    root, ndk = args.root, args.ndk
    after = unpack(assets[0], tmp/"new", contents(binaries, mlx), read=data.get)
    tag, rev, options, libs, info = inspect(after, binaries, ndk, mlx, linux)
    require((tag, rev) == (args.tag, commit), "Wrong previous or new release")
    if old:
        before, prior_names = unpack_runners(old, tmp/"old", ndk, mlx, linux=linux)
        prior, _, previous_options, prior_libs, _ = inspect(before, prior_names, ndk, mlx, linux)
        require(number(prior) < number(tag), "Wrong previous or new release")
        require(old.is_dir() or old.name == stem(prior, ndk, mlx, linux)+".tar.gz", "Previous archive name disagrees with its tag")
    else:
        require(mlx or linux, "Missing previous release")
    for p in after.iterdir():
        public(p.name, p.read_bytes(), args, p.name in binaries or p.name == METALLIB)
    require(len({sha(p) for p in binaries.values()}) == len(binaries), "One program is there under two names")
    added = {}
    for n, path in binaries.items():
        require(sha(path) == sha(after/n), f"Archived {n} differs from build")
        if old:
            previous = prior_libs[PASSES.get(n, n)]
            added[n] = [] if ndk or linux else new_frameworks(previous, libs[n])
            require(libs[n] == sorted(previous+added[n]), f"{n} needed libraries changed from {previous} to {libs[n]}")
        elif mlx:
            frameworks = [p for p in libs[n] if ".framework/" in p]
            require(frameworks == new_frameworks([], frameworks), f"Check macOS frameworks for {n}: {frameworks}")
    if ndk:
        symbols = unpack_symbols(assets[2], tmp/"symbols", after, binaries, data.get)
        for p in symbols.iterdir():
            public(p.name, p.read_bytes(), args)
    src = root/"src/executorch"
    mlx_commit = None
    if mlx:
        mlx_commit = pack.git(src, "rev-parse", "HEAD:"+pack.MLX)
        require(info["mlx_commit"] == mlx_commit, "Wrong MLX commit")
        require(sha(after/METALLIB) == sha(binaries["llama_main"].parent/METALLIB), "Archived mlx.metallib differs from build")
    sources = dict(pack.source_licences(src, mlx, linux))
    check_licences(after, tag, commit, pack.git(src, "rev-parse", "HEAD:"+pack.EIGEN),
                   sources, root/"bench" if binaries.keys() & PASSES.keys() else None, mlx_commit,
                   info["gcc_version"] if linux else None)
    check_flags(after, binaries)
    if args.build_only:
        # Keep the exact source texts, including those from submodules, in the Actions artifact only.
        path = assets[0].parent/SOURCES
        write_json(path, sources)
        data[path] = path.read_bytes()
        require(json.loads(data[path]) == sources, "Source licences changed")
    if not old:
        return info, None, (after/SUMS).read_text(), added
    missing = object()
    changes = [f"{k}: {previous_options.get(k, 'absent')} -> {options.get(k, 'absent')}"
               for k in sorted(options.keys() | previous_options.keys())
               if options.get(k, missing) != previous_options.get(k, missing)]
    require(not changes, f"Check build options against {prior}:\n" + "\n".join(changes))
    return info, prior, (after/SUMS).read_text(), added


def new_frameworks(before, after):
    # SDK stubs describe the current SDK. Header availability dates individual symbols.
    # These install names already shipped on macOS 14, the earlier of our two targets.
    known = {f"/System/Library/Frameworks/{name}.framework/Versions/A/{name}"
             for name in ("Accelerate", "CoreFoundation", "CoreGraphics", "CoreML", "CoreVideo", "IOKit", "IOSurface", "Metal",
                          "MetalKit", "QuartzCore")}
    known.add("/System/Library/Frameworks/Foundation.framework/Versions/C/Foundation")
    return sorted((set(after) - set(before)) & known)


def omitted(name):
    return f"Omitted {name} because it did not build. Scheduled benchmark runs that need it will wait."


def hashes(assets, sums, read=Path.read_bytes):
    return "".join(read(p).decode() for p in assets[1::2])+sums


def mlx_comparison(info, bench):
    mac = read_json(bench/"environment.lock.json")["arms"]["executorch"]["mac"]
    pins = mac["backends"]["mlx"]["binaries"]
    require(mac["tag"] == pack.TAG and pins.keys() == info["runners"].keys() == LLAMA_PROGRAMS
            and all(r["backend"] == "mlx" for r in pins.values()), "Check the hand-built MLX programs in environment.lock.json")
    old = {n: r["sha256"] for n, r in pins.items()}
    old[METALLIB] = pins["llama_main"]["metallib_sha256"]
    lines = [f"The two program names and backend match the hand build of {mac['tag']} in environment.lock.json. "
             "It records no CMake options or library list. SHA-256 compared with that build (old hashes below)\n"]
    for name, digest in old.items():
        require(re.fullmatch(common.DIGEST, digest), f"Invalid SHA-256 for {name} in environment.lock.json")
        record = info["metallib"] if name == METALLIB else info["runners"][name]
        lines.append(f"- {name} {digest} ({'same' if digest == record['sha256'] else 'different'})")
    return "\n".join(lines)


HEADING = "ExecuTorch {tag} ({commit}) for {host} arm64 with {backend}"
SOURCE = ("The benchmark runs several passes of a prompt in one process with --passes and --rest. "
          f"Source at https://github.com/{common.REPO}/tree/{{head}}/android/executorch/ (passes.h and passes.cmake).")
BODY = HEADING + """

{tools}. {comparison}

```
{settings}
```

{note}

Put a compatible {backend} export in model.pte and its tokenizer in tokenizer.json.

```sh
shasum -a 256 -c {name}.tar.gz.sha256 && tar xzf {name}.tar.gz
{command} --model_path=model.pte --tokenizer_path=tokenizer.json --prompt=Hello --max_new_tokens=32
```

SHA-256 of the archives and the files in the runner package

```
{hashes}```
"""


LINUX_HEADING = "ExecuTorch {tag} ({commit}) for Linux x86-64 with XNNPACK"
LINUX_BODY = BODY.replace(HEADING, LINUX_HEADING).replace("shasum -a 256", "sha256sum")
FIRST_LINUX = "This is the first Linux package."
NO_RUN = {"android": "No phone result supplied.", "macos": "No Mac run has been recorded for this archive yet.",
          "linux": "No Linux run has been recorded for this archive yet."}


def linux_requirement(runners):
    minimum = max((r["minimum_glibc"] for r in runners.values()), key=pack.glibc_version)
    return f"These programs require glibc {minimum} or later and an x86-64 processor. They do not run on arm64."


def release(args, host):
    root, ndk, tag = args.root, args.ndk, args.tag
    mlx, linux = args.backend == "mlx", host == "linux"
    runners = {"llama_main": "llama"} if mlx or linux else pack.MAC_RUNNERS | ({"et_native_bench": ""} if ndk else {})
    # On a restart git, pip and CMake also write below their own directories.
    for name in ("bench/.git", "src/executorch/.git", "src/executorch/cmake-out", "src/executorch/cmake-out-android",
                 "venv/lib", "venv/bin", "venv/torch.json", "before", "source.json", "build.json", "package.json", "pins.json",
                 f"bin/executorch-{tag}", f"bin/executorch-{tag}-symbols",
                 "src/executorch/cmake-out-mlx", package_dir(tag, ndk, mlx, linux) + "/release.md"):
        check_path(root, root/name)
    head, commit, pin = sources(root, tag, host, ndk, mlx)
    torch = tools(root, pin, host != "macos")
    binaries, assets = build(root, tag, commit, pin, ndk, runners, mlx, linux)
    with step(root, "before"):
        old = previous(root, tag, host, args.before, mlx)
    with step(root, "check"), TemporaryDirectory(dir=root) as tmp:
        data = {p: p.read_bytes() for p in assets}
        info, prior, sums, added = check(args, old, assets, binaries, commit, Path(tmp), data, mlx, linux)
        require((tag == pack.TAG and not (mlx or linux)) or info.get("bench_commit") == head, "Wrong benchmark commit")
    with step(root, "notes"):
        name = stem(tag, ndk, mlx, linux)
        note = NO_RUN[host]
        if args.device_record:
            record = read_json(args.device_record)
            n, device = record["runner"], record["device"]
            require(record["tag"] == tag and record["status"] == "ok" and record["sha256"] == sha(binaries[n])
                    and re.fullmatch(r"[\w .()+-]{1,80}", device), "Wrong device record for this build")
            note = f"The supplied run record reports a successful run of `{n}` on {device}."
        command = f"./{name}/llama_main"
        if ndk:
            runner = info["runners"]["llama_main"]
            settings = runner["stage1_flags"]
            comparison = (f"For the programs that {prior} also has, recorded options and library names match it "
                          "apart from path mapping flags. "
                          "See BUILD_INFO.json for every stage."
                          # ExecuTorch builds its language model kernels for these instructions and does not ask the processor first.
                          "\n\nThese programs need Android 6.0 (API level 23) or later and an ARMv8.2 processor with dot product instructions.")
            versions = f"{runner['cmake']}, NDK {runner['ndk']['revision']}"
            command = f"P=/data/local/tmp\nadb push {name}/llama_main model.pte tokenizer.json $P/\nadb shell cd $P '&&' chmod 755 llama_main '&&' ./llama_main"
        elif linux:
            settings = info["cmake_cache"]
            comparison = f"The CMake options below and library names match {prior}." if prior else FIRST_LINUX
            comparison += " "+linux_requirement(info["runners"])
            versions = f"CMake {info['cmake_version']}, GCC {info['gcc_version']}"
        else:
            settings = info["cmake_cache"]
            new = " and ".join(f"`{n}` also uses {', '.join(Path(p).name for p in added[n])}" for n in pack.MAC_RUNNERS if added.get(n))
            comparison = (f"The CMake cache entries below, minimum_macos and library names for the maker's programs "
                          f"match {prior}" + (f", except that {new} from macOS" if new else "") +
                          ". Build folder names were removed from BUILD_INFO.json.")
            if not prior:
                comparison = mlx_comparison(info, root/"bench")
            if mlx:
                comparison += (f"\n\nMLX {info['mlx_commit']}. Minimum macOS {info['runners']['llama_main']['minimum_macos']}."
                               " Keep mlx.metallib beside llama_main and et_llama_passes.")
            if tag != pack.TAG or mlx:
                comparison += " The build requested path mapping with -ffile-prefix-map."
            versions = f"CMake {info['cmake_version']}, {info['xcode_version']}"
        if tag != pack.TAG or mlx or linux:
            note += "\n\n"+SOURCE.format(head=head)+"\n"
            for n, maker in PASSES.items():
                if maker not in binaries:
                    continue
                note += "\n- " + (f"`{n}` ({n}.cpp) uses the runner of `{maker}`." if n in binaries else omitted(n))
        template = LINUX_BODY if linux else BODY
        body = template.format(tag=tag, commit=commit, host=host, tools=f"torch {torch}, {versions}", comparison=comparison,
                               backend=args.backend.upper(), note=note, name=name, command=command,
                               hashes=hashes(assets, sums, data.get), settings=json.dumps(settings, indent=2))
        public("release notes", body.encode(), args)
        notes = assets[0].parent/"release.md"
        data[notes] = body.encode()
        if not notes.exists() or notes.read_bytes() != data[notes]:
            keep(root, notes)
            notes.write_bytes(data[notes])
    label = release_label(tag, host, mlx)
    with step(root, "destination"):
        require(resolve_tag(tag) == commit, "Upstream tag moved")
        pack.clean(TOP, head)
        github_read(run, common.git(root/"bench", "fetch", "--no-tags", f"https://github.com/{common.REPO}.git", "refs/heads/main"))
        try:
            run(common.git(root/"bench", "merge-base", "--is-ancestor", head, "FETCH_HEAD"))
        except subprocess.CalledProcessError as error:
            raise common.ReleaseError(f"Cannot verify {head} on public main") from error
        if not args.build_only:     # The workflow checks the destination with permission to see drafts.
            tags = github_read(common.run, ["gh", "api", "--paginate", f"repos/{common.REPO}/releases", "--jq", ".[].tag_name"],
                               capture=True, env=common.GH_ENV).splitlines()
            require(label not in tags and not github_read(common.github_release_exists, label),
                    f"Release or draft for {label} exists. Check gh release list --repo {common.REPO}")
            check_tag(label, common.REPO)
        require(read_json(root/"package.json") == {str(p): sha(p) for p in assets}
                and all(p.read_bytes() == raw for p, raw in data.items()),
                "Release files changed after verification")
    if args.build_only:
        print(json.dumps(inventory(data)))
    else:
        print(shlex.join(["gh", "release", "create", label, "--repo", common.REPO, "--target", head,
                          "--title", label, "--draft", "--latest=false", "--notes-file", str(notes), *map(str, assets)]))


def check_tag(label, repo):
    lookup = common.tag_lookup(label, f"https://github.com/{repo}.git")
    require(not github_read(common.run, lookup, capture=True, env=git_env()).strip(), f"Tag {label} already exists in {repo}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("tag")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--target", choices=("android", "macos", "linux"), help="Default: Android on Linux, macOS on a Mac")
    parser.add_argument("--backend", choices=("xnnpack", "mlx"), default="xnnpack")
    parser.add_argument("--before", type=Path, help="Previous package directory, or environment.lock.json for the first MLX release")
    parser.add_argument("--ndk", type=Path, default=os.getenv("ANDROID_NDK"))
    parser.add_argument("--private-word", action="append", default=[])
    parser.add_argument("--build-only", action="store_true", help="Leave the destination checks and draft to the workflow")
    parser.add_argument("--device-record", type=Path, help="JSON with tag, runner, sha256, device and status=ok")
    args = parser.parse_args(argv)
    host = {"Linux": "android", "Darwin": "macos"}.get(platform.system())
    try:
        number(args.tag)
        if args.target == "linux":
            require(host == "android" and platform.machine().lower() in ("x86_64", "amd64"), "Linux needs an x86-64 Linux host")
            host = "linux"
        require(not args.target or args.target == host, "Target does not match the host")
        require(args.backend != "mlx" or host == "macos", "MLX needs macOS")
        require(host and not args.root.resolve().is_relative_to(TOP), "Use Linux or macOS and a root outside the benchmark")
        ndk = args.ndk or os.getenv("ANDROID_NDK_HOME") or Path.home()/"android-sdk/ndk/28.2.13676358"
        args.ndk = common.ndk_home(ndk) if host == "android" else None
        for env, names in ((os.environ, ENV), (common.GH_ENV, ENV | GH_NAMES)):
            for name in set(env)-names:
                del env[name]
        prepare_root(args.root)
        args.root = args.root.resolve()
        with common.work_lock(args.root):
            release(args, host)
    except (common.ReleaseError, OSError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

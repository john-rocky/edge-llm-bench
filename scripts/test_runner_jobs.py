"""Run the commands of runner-releases.yml with local data and tiny packages."""
import datetime
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import test_release_runners as fixture
from test_release_runners import BENCH, LLAMA, REV, TAG, TOP, rr, sha, write
import runner_jobs as jobs

WORKFLOW = TOP/".github/workflows/runner-releases.yml"
HERE = Path(__file__).resolve()
ANDROID = "android-executorch-" + TAG
MAC = "macos-executorch-" + TAG
MLX = MAC+"-mlx"
LINUX = "linux-executorch-"+TAG
MLX_MODEL = "Qwen3-0.6B-ET1.5.1-mlx-4w-g64-bf16-ctx2048"
REPO = rr.common.REPO
NDK = "28.2.13676358"
EXTRA = "Terms of an extra library"
MODEL = "Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-g32-emb4g32-ctx2048"
env = os.environ


def ago(hours):
    now = datetime.datetime.now(datetime.timezone.utc)
    return (now - datetime.timedelta(hours=hours)).isoformat()


def release(tag, hours=48, **options):
    return dict(dict(tag_name=tag, published_at=ago(hours), draft=False, prerelease=False), **options)


def save(name, data):
    write(Path(name), json.dumps(data))


def read(name):
    return json.loads(Path(name).read_text())


def build(macho=False):
    root = Path(sys.argv[sys.argv.index("--root") + 1])
    Path("built").touch()
    if env["FAULT"] == "gflags":
        assert not any(root.glob("*.pte")), "model in --root"
    host, tag, mlx = rr.EXECUTORCH_TAG.fullmatch(env["LABEL"]).groups()
    mlx = bool(mlx)
    android, linux = host == "android", host == "linux"
    assert tag in sys.argv
    assert env["ET_JOBS"] == "4" and env["CMAKE_BUILD_PARALLEL_LEVEL"] == "3"
    assert "GH_TOKEN" not in env
    if env["FAULT"] == "compile":
        write(root/"build.log", f"first.cmake\nfull compiler output in {root}\n# command private\nghp_"+"a"*40)
        sys.exit("build failed (build.log)\nCMake Error at first.cmake\nCheck the flags")
    if android:
        assert Path(sys.argv[sys.argv.index("--ndk")+1]).name == NDK
    root.mkdir(exist_ok=True)
    old = fixture.make_previous(root, android)
    if linux and "--build-only" in sys.argv:
        assert sys.argv[sys.argv.index("--target")+1] == "linux"
        assert "--ndk" not in sys.argv
        previous = root.parents[1]/("before" if env["FAULT"] == "prior" else "first-linux")
        assert Path(sys.argv[sys.argv.index("--before")+1]) == previous
    elif mlx:
        assert sys.argv[sys.argv.index("--backend")+1] == "mlx"
        if "--build-only" in sys.argv:
            assert Path(sys.argv[sys.argv.index("--before")+1]) == TOP/"environment.lock.json"
    elif "--build-only" in sys.argv:
        before = Path(sys.argv[sys.argv.index("--before")+1])
        assert before == root.parents[1]/"before"
        if not before.exists():
            (root/"downloads").rename(before)
    folder = root/rr.stem(tag, android, mlx, linux)
    old.rename(folder)
    info = rr.read_json(folder/rr.INFO)
    info["bench_commit"] = BENCH
    info.update(requested_tag=tag) if android else info.update(tag=tag, commit=REV)
    if linux:
        (folder/fixture.GEMMA).unlink()
        info.pop("xcode_version")
        info.update(gcc_version="13.3.0", cmake_cache=fixture.linux_cache(), runners={
            n: dict(needed=["libc.so.6", "libm.so.6"], minimum_glibc="2.38" if n == LLAMA else "2.39")
            for n in (LLAMA, fixture.MULTI)})
    elif mlx:
        (folder/fixture.GEMMA).unlink()
        info["runners"].pop(fixture.GEMMA)
        info["runners"][fixture.MULTI] = dict(info["runners"][LLAMA])
        lib = folder/fixture.SHADERS
        write(lib, fixture.METAL_DATA)
        info.update(backend="mlx", mlx_commit="1"*40, cmake_cache=fixture.mlx_cache(),
                    metallib=dict(sha256=sha(lib), size_bytes=lib.stat().st_size))
        if env["FAULT"] == "shader":
            lib.unlink()
    elif env["FAULT"].startswith("pass"):
        for name, maker in fixture.PASSES.items():
            if env["FAULT"] != "pass-without-"+name:
                info["runners"][name] = dict(info["runners"][maker], binary=name)
    symbols = root/(folder.name+"-symbols")
    for name, data in info["runners"].items():
        write(folder/name, "new runner " + name, True)
        if not android and "--build-only" in sys.argv and not macho and (linux or name != LLAMA):
            install(folder/name)
        if mlx:
            data["minimum_macos"] = "14.0"
            if "--build-only" in sys.argv:
                with (folder/name).open("a") as out:
                    out.write("\n# MLXBackend")
        if not (android or linux) and (macho or "--build-only" not in sys.argv):
            header = struct.pack("<8I", 0xfeedfacf, 0x100000c, 0, 2, 1, 24, 0, 0)
            version = struct.pack("<6I", 0x32, 24, 1, (14 if mlx else 27) << 16, 27 << 16, 0)
            (folder/name).write_bytes(header+version+(b"MLXBackend\0" if mlx else b"")+name.encode())
        flags = fixture.FLAGS[name]
        if name == LLAMA and env["FAULT"] == "pass-option":
            flags = flags.replace("prompt_file", "prompt_files")
        with (folder/name).open("ab") as out:
            out.write(("\n# "+flags+"\n").encode())
        if android:
            data.update(commit=REV, observed=tag, requested_tag=tag)
            write(symbols/(name+".symbols.txt"), f"# {name} sha256 {sha(folder/name)}: names\n")
        data[name+"_sha256" if android else "sha256"] = sha(folder/name)
        data["size_bytes"] = (folder/name).stat().st_size
    if env["FAULT"] == "size":
        info["runners"][LLAMA]["size_bytes"] += 7
    save(folder/rr.INFO, info)
    write(folder/"NOTICE.txt", rr.pack.notice(tag, REV, BENCH, info.get("mlx_commit"), info.get("gcc_version")))
    terms = "ExecuTorch terms\n"+fixture.TERMS+"\n"+EXTRA+"\n"+(TOP/"LICENSE").read_text()
    if linux:
        terms += "".join("\n"+body+"\n" for _, body in rr.pack.gcc_licences())
    if mlx:
        terms += "MLX terms\n"+"\n\n".join(fixture.KERNELS.values())+"\n\n"
        terms += "".join(rr.pack.licence_heading(n)+body+"\n\n" for n, body in fixture.FETCHED.items())
    write(folder/"THIRD_PARTY_LICENSES.txt", terms)
    fixture.manifest(folder)
    if env["FAULT"] == "inner":
        write(folder/"NOTICE.txt", "bad")
    if env["FAULT"] == "missing":
        (folder/fixture.MULTI).unlink()
    out = root/rr.package_dir(tag, android, mlx, linux)
    fixture.package(folder, out)
    sources = {"LICENSE": "ExecuTorch terms", rr.LLAMA_LICENCE: fixture.TERMS, "extras/NOTICE.md": EXTRA}
    if mlx:
        sources[fixture.MLX+"/LICENSE"] = "MLX terms"
        sources.update({rr.pack.MLX_KERNELS+n: text for n, text in fixture.KERNELS.items()})
        sources.update(fixture.FETCHED)
    save(out/rr.SOURCES, sources)
    if android:
        fixture.package(symbols, out)
    text = "No phone result supplied." if android else "No Mac run has been recorded for this archive yet."
    write_notes(out, folder, android, mlx, rr.NO_RUN["linux"] if linux else text)
    if "--build-only" in sys.argv:
        print(json.dumps(rr.inventory({p: p.read_bytes() for p in out.iterdir() if p.is_file()})))
        if env["FAULT"] == "pass-key":
            notes = out/"release.md"
            write(notes, notes.read_text().replace("torch", "torch ghp_"+"a"*40, 1))
        if env["FAULT"] == "pass-notice":
            del sources["extras/NOTICE.md"]
            save(out/rr.SOURCES, sources)
            write(folder/"THIRD_PARTY_LICENSES.txt", terms.replace(EXTRA, ""))
            fixture.manifest(folder)
            fixture.package(folder, out)
            write_notes(out, folder, android, mlx, text)


def write_notes(out, folder, android, mlx, text):
    info = read(folder/rr.INFO)
    tag = info["requested_tag" if android else "tag"]
    comparison = f"The recorded build options match {fixture.OLD}."
    if mlx:
        comparison = rr.mlx_comparison(info, TOP)+f"\n\nMLX {info['mlx_commit']}. Minimum macOS 14.0."
    linux = "gcc_version" in info
    if linux:
        comparison = rr.FIRST_LINUX+" "+rr.linux_requirement(info["runners"])
    template = rr.LINUX_BODY if linux else rr.BODY
    write(out/"release.md", template.format(tag=tag, commit=REV, host="android" if android else "macos",
          backend=info["backend"].upper(), name=folder.name, tools="torch", comparison=comparison, settings="{}",
          command="llama_main", note=text+"\n\n"+rr.SOURCE.format(head=BENCH),
          hashes=rr.hashes(rr.asset_paths(out, tag, android, mlx, linux), (folder/rr.SUMS).read_text())))


def dummy(tool, args):
    with Path("children").open("a") as log:
        print(tool, *env, file=log)
    fault, label = read("case")
    model = MLX_MODEL if label == MLX else MODEL
    if tool == "release_runners.py":
        env.update(FAULT=fault, LABEL=label)
        return build()
    if tool == "git":
        assert not env.keys() & {"GH_TOKEN", "GITHUB_TOKEN", "HF_TOKEN", "DOCKER_AUTH_CONFIG", "SSH_AUTH_SOCK"}
        assert args[0] == "ls-remote"
        assert rr.REMOTE in args
        if args[-1] != f"refs/tags/{fault[3:]}^{{}}" or not fault.startswith("no-"):
            print("c"*40 if fault == "moved" else REV, args[-1])
    elif tool == "curl":
        Path("downloaded").touch()
        zipname = "android-ndk-r28c-linux.zip"
        if any(".xml" in s for s in args):
            h = hashlib.sha1(b"zip").hexdigest()
            print(f'<sdk><remotePackage path="ndk;{NDK}"><archives><archive><complete><size>3</size>'
                  f'<checksum type="sha1">{h}</checksum><url>{zipname}</url></complete>'
                  '<host-os>linux</host-os></archive></archives></remotePackage></sdk>')
        else:
            assert any(s.endswith("/"+zipname) for s in args)
            Path(args[args.index("-o")+1]).write_bytes(b"bad" if fault == "checksum" else b"zip")
    elif tool == "unzip":
        folder = Path(args[args.index("-d")+1])/"android-ndk-r28c"
        write(folder/"source.properties", "Pkg.Revision = "+NDK+"\n")
        write(folder/"build/cmake/android.toolchain.cmake")
        llvm = folder/"toolchains/llvm/prebuilt/linux-x86_64"
        for lib in fixture.original(True)["runners"][LLAMA]["needed"]:
            if fault != "library" or lib != "liblog.so":
                write(llvm/"sysroot/usr/lib/aarch64-linux-android/23"/lib)
        install(llvm/"bin/llvm-readelf")
    elif tool == "readelf":
        assert label == LINUX
        print(fixture.elf(Path(args[-1]).name))
    elif tool == "llvm-readelf":
        path = Path(args[-1])
        assert path.is_file()
        if path.suffix == ".so":
            print(" 1: 00000 12 FUNC GLOBAL DEFAULT  8 puts@@LIBC")
        else:
            assert path.read_text().startswith("new runner")
            for lib in fixture.original(True)["runners"][LLAMA]["needed"]:
                print(f"(NEEDED) Shared library: [{lib}]")
            version = "NEXT" if path.name == "et_native_bench" and fault == "symbol" else "LIBC"
            print(" 1: 00000 0 FUNC GLOBAL DEFAULT UND puts@"+version+" (2)")
            if fault == "strong":
                print(" 2: 00000 0 FUNC GLOBAL DEFAULT UND absent")
            if fault == "pass-symbol" and path.name == "et_gemma4_passes":
                print(" 2: 00000 0 FUNC GLOBAL DEFAULT UND missing_import")
            print(" 3: 00000 0 FUNC WEAK DEFAULT UND optional")
    elif tool == "fetch_models.py":
        assert model in args
        if fault == "bad model":
            sys.exit("model checksum failed")
        for end in (".pte", ".tokenizer.json"):
            write(Path(env["ET_MODEL_DIR"])/(model+end))
    elif tool == LLAMA:
        assert label == LINUX
        assert args[args.index("--max_new_tokens")+1] == "128"
        for flag, end in (("--model_path", ".pte"), ("--tokenizer_path", ".tokenizer.json")):
            path = Path(args[args.index(flag)+1])
            assert path.name == MODEL+end and path.is_file()
        with Path("starts").open("a") as log:
            print(tool, file=log)
        print((TOP/"android/bench/testdata/executorch/mac-short-chat-cold-1.stdout.txt").read_text())
        return int(fault == "exit")
    elif tool == fixture.GEMMA:
        assert args == ["--help"]
        with Path("starts").open("a") as log:
            print(tool, *args, file=log)
        if fault == "gemma":
            sys.exit("loader failed")
        print("Flags from e2e_runner.cpp:")
        for flag in fixture.FLAGS[tool].split():
            if fault != "gemma-missing-"+flag:
                print(f"    -{flag} (option)")
        return int(fault == "gflags")
    elif tool in fixture.PASSES and args != ["--help"]:
        assert tool == "et_llama_passes" and args[args.index("--passes")+1] == "2"
        for flag in ("--model_path", "--tokenizer_path", "--prompt_file"):
            assert Path(args[args.index(flag)+1]).is_file()
        if model == MLX_MODEL:
            folder = Path(args[args.index("--model_path")+1]).parent
            unpacked = folder/MLX/rr.stem(TAG, False, True)
            assert Path(env["LAUNCHED"]) == unpacked/tool
            assert (unpacked/fixture.SHADERS).read_text() == fixture.METAL_DATA
            assert args[args.index("--model_path")+1] == str(folder/(model+".pte"))
        with Path("starts").open("a") as log:
            print(tool, "twice", file=log)
        kept = TOP/"android/bench/testdata/executorch/linux-x86_64-two-pass-qwen3-0.6b-short-chat"
        out, err = (kept.with_name(f"{kept.name}.{end}.txt").read_text() for end in ("stdout", "stderr"))
        if fault == "pass-once":
            out = out[:out.index("ET_PASS pass=2")]+"ET_PASSES_END passes=2\n"
        if fault == "pass-empty":
            out = re.sub(r"(?s)(<\|im_start\|>assistant\n).*?(PyTorchObserver)", r"\1\2", out)
        if fault.startswith("pass-long-"):
            lines = out.splitlines(True)
            i = [n for n, line in enumerate(lines) if line.startswith("PyTorchObserver ")][int(fault[-1])-1]
            row = json.loads(lines[i].split(" ", 1)[1])
            row["generated_tokens"] = 128
            row["decode_token_per_sec"] = 128000/(row["inference_end_ms"]-row["prompt_eval_end_ms"])
            lines[i] = "PyTorchObserver "+json.dumps(row)+"\n"
            out = "".join(lines)
        print(out, end="")
        print(err, end="", file=sys.stderr)
        return 4 if fault == "pass-exit" else 0
    elif tool in fixture.PASSES:
        with Path("starts").open("a") as log:
            print(tool, *args, file=log)
        print("Flags from passes.h:")
        prompt = "prompt_file" if fixture.PASSES[tool] == LLAMA else "prompt"
        for flag in fixture.PASS_FLAGS.split()+[prompt]:
            if fault != "pass-missing-"+flag:
                print(f"    -{flag} (option)")
        return 2 if fault == "pass-error" else 1
    elif tool == "smoke_mac.py":
        binary = Path(args[args.index("--llama-main")+1])
        if label == LINUX:
            assert binary.parent == Path(args[args.index("--out-dir")+1])/LINUX/rr.stem(TAG, False, linux=True)
            import smoke_mac
            with patch.object(sys, "argv", [tool, *args]), patch.object(sys, "platform", "linux"):
                return smoke_mac.main()
        if model == MLX_MODEL:
            assert binary.parent == Path(args[args.index("--out-dir")+1])/MLX/rr.stem(TAG, False, True)
            assert (binary.parent/fixture.SHADERS).read_text() == fixture.METAL_DATA
            assert Path(args[args.index("--pte")+1]).name == model+".pte"
            import smoke_mac
            with patch.object(sys, "argv", [tool, *args]), patch.object(smoke_mac, "REPO", Path.cwd()), \
                    patch.object(smoke_mac, "launch") as launch:
                smoke_mac.main()
            launch.assert_called_once()
            assert launch.call_args.args[1:] == ("short-chat", "cold", 1, 128)
        assert binary.name == LLAMA and os.access(binary, os.X_OK)
        expected = "new runner llama_main" + ("\n# MLXBackend" if model == MLX_MODEL else "")
        assert binary.read_text() == expected+"\n# "+fixture.FLAGS[LLAMA]+"\n"
        assert args[args.index("--runs")+1] == "1"
        with Path("starts").open("a") as log:
            print(LLAMA, file=log)
        for flag in ("--pte", "--tokenizer"):
            assert Path(args[args.index(flag)+1]).is_file()
        out = Path(args[args.index("--out-dir")+1])
        write(out/"short-chat-cold-1.log", f"# host before: private\n===== stderr =====\nmodel failed in {out}\n"
              + "ghp_" + "a"*40)
        save(out/"runs.jsonl",
             dict(status="FAIL" if fault == "exit" else "ok", stats=dict(generated_tokens=23), exitCode=0,
                  textHead60="on-device AI", textIntegrity=dict(status="FAIL" if fault == "empty" else "PASS")))
    elif tool == "xcodebuild":
        print("Xcode 26.0" if fault == "xcode" else "Xcode 27.0")
    elif tool == "xcrun":
        assert "metal" in args
    elif tool == "gh":
        assert env["GH_TOKEN"] == "read"
        if "--jq" in args or args[:2] == ["release", "download"]:
            env.update(HOST=label.split("-")[0], PLAY=str(Path.cwd()))
            fixture.fake(tool, args)
        else:
            github(args, fault)
    else:
        raise AssertionError(tool)


def install(p):
    write(p, f'#!/bin/sh\nexport LAUNCHED="$0"\nexec "{sys.executable}" -B "{HERE}" fake {p.name} "$@"\n', True)


def github(args, fault):
    assert args[:3] == ["api", "--paginate", "--slurp"] and len(args) == 4
    url = args[3]
    path = url.partition("?")[0].removeprefix(f"repos/{REPO}/")
    if path == "repos/pytorch/executorch/releases":
        result = read("upstream")
    elif path == "releases":
        result = read("ours")
    elif path == "actions/workflows/runner-releases.yml/runs":
        result = dict(workflow_runs=[dict(id=i, created_at=ago(70 if fault == "old" and i == 7 else 5), head_branch="main", event="schedule") for i in (12, 9, 8, 7)])
    elif path.endswith("/jobs"):
        if fault == "old" and "/7/" in path:
            sys.exit("gh: Not Found (HTTP 404)")
        result = dict(jobs=read("jobs").get(path.split("/")[-2], []))
        if "filter=all" not in url:
            result["jobs"] = result["jobs"][-1:]
        if path == "actions/runs/12/jobs" and read("artifacts"):
            label = re.sub(r"-[a-f0-9]{64}$", "", read("artifacts")[0]["name"]).rsplit("-", 2)[0]
            result = dict(jobs=[dict(name="build "+label, run_attempt=1,
                                     conclusion="failure" if fault == "failed" else "success")])
            if fault == "tried":
                result["jobs"].append(dict(name="publish "+label, run_attempt=1, conclusion="failure"))
            if fault == "rerun":
                result["jobs"].append(dict(result["jobs"][0], run_attempt=2))
    elif path == "actions/artifacts":
        result = dict(artifacts=read("artifacts"))
    else:
        raise AssertionError(args)
    print(json.dumps([[], result] if isinstance(result, list) else [result]))


class Privacy(unittest.TestCase):
    def test_machine_name(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        args = SimpleNamespace(root=TOP, ndk=None, private_word=["my-device"])
        with patch.object(rr.socket, "gethostname", return_value="Mac.local"), \
             patch.dict(env, GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted"):
            rr.public("notes", b"No Mac run on Mac.local", args)
            with self.assertRaises(rr.common.ReleaseError):
                rr.public("notes", b"my-device", args)
            env["RUNNER_ENVIRONMENT"] = "self-hosted"
            with self.assertRaises(rr.common.ReleaseError):
                rr.public("notes", b"No Mac run", args)
            env["GITHUB_ACTIONS"] = "false"
            with self.assertRaises(rr.common.ReleaseError):
                rr.public("notes", b"No Mac run", args)

    def test_hosted_runner(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        args = SimpleNamespace(root=TOP, ndk=None, private_word=[])
        with patch.dict(env, LOGNAME="runner", GITHUB_ACTIONS="true"):
            rr.public("release notes", b"the runner package", args)
            with self.assertRaises(rr.common.ReleaseError):
                rr.public("release notes", b"/home/runner/work", args)


class Checkout(unittest.TestCase):
    def test_without_records(self):
        """With the real git: neither the checkout of a build nor the copy that it makes holds the records."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        origin, top, bench = base/"origin", base/"top", base/"root/bench"
        def git(where, *args):
            return subprocess.check_output(["git", "-C", where, "-c", "user.name=a", "-c", "user.email=a@b.c", *args],
                                           text=True, stderr=subprocess.STDOUT).strip()
        write(origin/"scripts/build.py", "build")
        write(origin/"results/raw/one/0001.json", "a record")
        write(origin/"next/results/list.txt", "no record")
        subprocess.check_call(["git", "init", "-q", origin])
        git(origin, "config", "uploadpack.allowFilter", "true")
        git(origin, "add", ".")
        git(origin, "commit", "-q", "-m", "one")
        head = git(origin, "rev-parse", "HEAD")
        # What actions/checkout does with these inputs.
        step = WORKFLOW.read_text().split("- &checkout")[1].split("      - ")[0]
        self.assertIn("sparse-checkout-cone-mode: false", step)
        rows = re.search(r"sparse-checkout: \|\n((?: {12}\S+\n)+)", step)[1].split()
        blobs = re.search(r"^ +filter: (\S+)$", step, re.M)
        subprocess.check_call(["git", "init", "-q", top])
        git(top, "remote", "add", "origin", f"file://{origin}")
        git(top, "sparse-checkout", "set", "--no-cone", *rows)
        git(top, "fetch", "-q", "--depth=1", "--filter="+(blobs[1] if blobs else "blob:none"), "origin", head)
        git(top, "checkout", "-q", "--detach", head)
        with patch.object(rr, "TOP", top), (base/"log").open("w") as log, redirect_stdout(log):
            for _ in range(2):      # the second time is a restart
                rr.own_source(bench, head)
        for copy in (top, bench):
            with self.subTest(copy=copy.name):
                self.assertEqual(sorted(str(p.relative_to(copy)) for p in copy.rglob("*") if p.is_file()
                                        and ".git" not in p.relative_to(copy).parts),
                                 ["next/results/list.txt", "scripts/build.py"])


class Runs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.base)
        for name, data in (("ours", []), ("jobs", {}), ("upstream", [release(TAG)]), ("artifacts", [])):
            save(self.base/name, data)
        self.env = dict(env, PATH=str(self.base/"tools")+":"+env["PATH"], GITHUB_REPOSITORY=REPO, GITHUB_RUN_ID="12",
                        GITHUB_REF="refs/heads/main", GITHUB_RUN_ATTEMPT="1", GITHUB_OUTPUT=str(self.base/"answer"),
                        GITHUB_STEP_SUMMARY=str(self.base/"summary"), RUNNER_TEMP=str(self.base), TAG="", LABEL=ANDROID,
                        REV=REV, GITHUB_SHA=BENCH, ET_JOBS="4", CMAKE_BUILD_PARALLEL_LEVEL="3", GH_TOKEN="read",
                        PUBLISH_RUNNERS="")
        for key in ("ANDROID_NDK", "ANDROID_NDK_HOME", "ANDROID_NDK_ROOT", "ANDROID_HOME", "ANDROID_SDK_ROOT"):
            self.env.pop(key, None)
        for name in ("gh", "git", "curl", "unzip", "xcodebuild", "xcrun", "readelf"):
            install(Path("tools")/name)
        write(Path("tools/python3"), f'#!/bin/sh\nexec "{sys.executable}" -B "$@"\n', True)
        self.workflow = WORKFLOW.read_text()
        steps = re.findall(r"^ +(?:- )?run: (?!\||':')(.+)$", self.workflow, re.M)
        self.assertEqual(len(steps), 5)
        self.commands = dict(zip(("look", "before", "build", "verdict", "publish"), steps))
        folder = Path("scripts/executorch")
        folder.mkdir(parents=True)
        shutil.copyfile(TOP/folder/"runner_jobs.py", folder/"runner_jobs.py")
        prompt = Path("android/bench/testdata/executorch/short-chat.qwen3-chat.txt")
        write(prompt, (TOP/prompt).read_text())
        for name in ("fetch_models.py", "smoke_mac.py", "release_runners.py"):
            write(folder/name, f"""import os, runpy, shutil, sys
from types import SimpleNamespace
shutil.disk_usage = lambda path: SimpleNamespace(free=20*1024**3)
if __name__ == "__main__":
    os.execv(sys.executable, [sys.executable, "-B", "{HERE}", "fake", "{name}", *sys.argv[1:]])
sys.path.insert(0, "{TOP/folder}")
globals().update(runpy.run_path("{TOP/folder/name}"))
if os.environ["FAULT"] == "root":
    def prepare_root(root):
        raise OSError("cannot make the build folder")
if os.environ["FAULT"] == "after-unpack":
    unpack_first = unpack_runners
    def unpack_runners(path, *args):
        result = unpack_first(path, *args)
        path.write_bytes(path.read_bytes()+b"changed after unpacking")
        Path(str(path)+".sha256").write_text(sha(path)+"  "+path.name+"\\n")
        return result
if os.environ["FAULT"] == "swap":
    flags = check_flags
    def check_flags(folder, runners):
        flags(folder, runners)
        (folder/"et_native_bench").write_bytes((folder/"et_native_bench").read_bytes()+b" swapped")
if os.environ["FAULT"] in ("replace", "edit"):
    prior = previous
    def previous(root, *args):
        folder, = root.glob("pkg-*")
        path = next(folder.glob("*.tar.gz")) if os.environ["FAULT"] == "replace" else folder/"release.md"
        path.write_bytes(b"changed after smoke")
        return prior(root, *args)
""")

    def step(self, job, fault="", code=0, **options):
        save("case", [fault, options.get("LABEL", self.env["LABEL"])])
        if job == "look":
            options.setdefault("GITHUB_RUN_ID", "13")
        p = subprocess.run(["bash", "-eo", "pipefail", "-c", self.commands[job]], text=True, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, env=dict(self.env, FAULT=fault, **options))
        self.assertEqual(p.returncode, code, p.stdout)
        return p.stdout

    def outputs(self):
        return dict(line.split("=", 1) for line in Path("answer").read_text().splitlines())

    def job(self, name):
        return self.workflow.split("\n  "+name+":")[1].split("\n\n")[0]

    def labels(self):
        return [v["label"] for host in ("android", "macos", "linux", "mlx") for v in json.loads(self.outputs()[host])]

    def expanded(self):
        try:
            import yaml
        except ImportError:  # The hosted test job installs no Python dependencies.
            if not shutil.which("ruby"):
                self.skipTest("needs PyYAML or Ruby")
            return json.loads(subprocess.check_output(["ruby", "-ryaml", "-rjson", "-e",
                "puts JSON.generate(YAML.safe_load(STDIN.read, aliases: true))"], input=self.workflow, text=True))
        return yaml.safe_load(self.workflow)

    def test_little_space(self):
        write(Path("scripts/executorch/release_runners.py"),
              Path("scripts/executorch/release_runners.py").read_text().replace("free=20*", "free=10.5*"))
        self.assertRegex(self.step("build", code=1), r"(?m)^10\.5 GiB free, (no|with the) results folder$")
        self.assertIn("Need 11 GiB free, found 10.5.", self.logs())

    def test_matrix_jobs(self):
        workflow = self.expanded()
        self.assertEqual(workflow["concurrency"], "runner-releases")
        self.assertNotIn("env", workflow)
        tasks = workflow["jobs"]
        self.assertEqual({name for name, task in tasks.items() if "env" in task},
                         {"build-android", "build-macos", "build-mlx", "build-linux"})
        token = dict(GH_TOKEN="${{ github.token }}")
        matrix = dict(LABEL="${{ matrix.label }}", REV="${{ matrix.rev }}")
        self.assertEqual(tasks["look"]["steps"][1]["env"],
                         dict(token, TAG="${{ inputs.tag }}", PUBLISH_RUNNERS="${{ vars.PUBLISH_RUNNERS }}"))
        self.assertEqual(tasks["verdict"]["steps"][0]["env"], dict(RED="${{ needs.look.outputs.red }}"))
        for host, label in (("android", ANDROID), ("macos", MAC), ("mlx", MLX), ("linux", LINUX)):
            build, publish = tasks["build-"+host], tasks["publish-"+host]
            self.assertEqual(build["env"], matrix)
            steps = {step["id"]: step for step in build["steps"] if "id" in step}
            self.assertEqual(steps["package"]["name"], "Package and check")
            self.assertEqual(steps["upload"]["with"]["name"], "${{ steps.package.outputs.artifact }}")
            self.assertEqual({s["id"]: s["env"] for s in build["steps"] if "env" in s},
                             dict(before=token, package=dict(ET_JOBS="4", JOBS="3", CMAKE_BUILD_PARALLEL_LEVEL="3",
                                                             PIP_NO_CACHE_DIR="1", MACOSX_DEPLOYMENT_TARGET="27.0")))
            self.assertEqual(publish["steps"][-1]["env"], dict(token, **matrix))
            self.assertEqual(publish["concurrency"], "publish-${{ matrix.label }}")
            for kind, task in (("build", build), ("publish", publish)):
                self.assertEqual(task["name"].replace(matrix["LABEL"], label), kind+" "+label)
                self.assertEqual(task["strategy"]["matrix"], {"include": "${{ fromJSON(needs.look.outputs."+host+") }}"})
                self.assertEqual(task["steps"], tasks[kind+"-android"]["steps"])
            self.assertEqual(publish["needs"], ["look", "build-"+host])
            clauses = publish["if"].split(" && ")
            self.assertEqual(clauses, ["github.ref == 'refs/heads/main'", "vars.BUILD_RUNNERS == 'yes'",
                "vars.PUBLISH_RUNNERS == 'yes'", "!cancelled()", "needs.look.result == 'success'",
                "needs.look.outputs."+host+" != '[]'"])

    def test_independent_publishers(self):
        for host in ("android", "macos", "linux", "mlx"):
            job = self.job("publish-"+host)
            self.assertIn("!cancelled()", job)
            self.assertNotIn("needs.build-", job)
            self.assertIn("fail-fast: false", self.job("build-"+host))

    def test_publish_alone(self):
        tasks = self.expanded()["jobs"]
        for name, task in tasks.items():
            self.assertIn("vars.BUILD_RUNNERS == 'yes'", task["if"].split(" && "), name)
            self.assertNotIn("||", task["if"], name)
        readme = (TOP/"releases/README.md").read_text()
        self.assertIn("`PUBLISH_RUNNERS=yes` alone starts no jobs", readme)

    def test_permissions(self):
        self.assertIn("\npermissions: {}\n", self.workflow)
        self.assertEqual(self.workflow.count("write"), 4)
        self.assertIn("permissions: {contents: read, actions: read}", self.job("look"))
        self.assertIn("PUBLISH_RUNNERS: ${{ vars.PUBLISH_RUNNERS }}", self.job("look"))
        for host, runner in (("android", "ubuntu-24.04"), ("macos", "xcode-27"), ("mlx", "xcode-27"), ("linux", "ubuntu-24.04")):
            build, publish = self.job("build-"+host), self.job("publish-"+host)
            self.assertIn(host+": ${{ steps.look.outputs."+host+" }}", self.job("look"))
            self.assertIn("needs: look\n", build)
            self.assertIn("runs-on: "+runner, build)
            self.assertIn("permissions: {contents: read}", build)
            self.assertIn("permissions: {contents: write, actions: read}", publish)
            self.assertIn("needs: [look, build-"+host+"]", publish)
            self.assertIn("strategy: &"+host, build)
            self.assertIn("fail-fast: false", build)
            self.assertIn("fromJSON(needs.look.outputs."+host+")", build)
            self.assertIn("strategy: *"+host, publish)
            self.assertIn("!cancelled()", publish)
            self.assertIn("github.ref == 'refs/heads/main'", publish)
            self.assertIn("vars.BUILD_RUNNERS == 'yes' && vars.PUBLISH_RUNNERS == 'yes'", publish)
            for name, job in (("build", build), ("publish", publish)):
                self.assertIn("needs.look.outputs."+host+" != '[]'", job)
                self.assertIn("steps: "+("&" if host == "android" else "*")+name+"_steps", job)
        self.assertEqual(self.commands["publish"], "python3 scripts/executorch/runner_jobs.py publish")
        self.assertIn("name: ${{ steps.package.outputs.artifact }}", self.workflow)
        self.assertIn("\n  workflow_dispatch:", self.workflow)
        self.assertIn('JOBS: "3"', self.workflow)
        self.assertNotIn("secrets.", self.workflow)
        self.assertNotIn("${{", "".join(self.commands.values()))
        for action in re.findall(r"uses: (\S+)", self.workflow):
            self.assertRegex(action, r"@[a-f0-9]{40}$")

    def test_gate(self):
        condition = re.search(r"^  look:\n    if: (.+)", self.workflow, re.M)[1]
        gate = re.fullmatch(r"github\.ref ([!=]=) '([^']+)' && vars\.BUILD_RUNNERS ([!=]=) '([^']+)'", condition)
        self.assertIsNotNone(gate, condition)
        for branch in ("main", "feature"):
            for switch in ("", "no", "yes", "YES"):
                with self.subTest(branch=branch, switch=switch):
                    main = ("refs/heads/"+branch == gate[2]) == (gate[1] == "==")
                    enabled = (switch.lower() == gate[4].lower()) == (gate[3] == "==")
                    self.assertEqual(main and enabled, branch == "main" and switch.lower() == "yes")

    def test_exact_ref(self):
        for ref in ("refs/heads/Main", "refs/tags/main"):
            with self.subTest(ref=ref):
                self.step("look", GITHUB_REF=ref, code=1)
                self.assertFalse(Path("answer").exists())

    def test_switch_again(self):
        for job in ("build-android", "build-macos", "build-mlx", "build-linux", "verdict"):
            with self.subTest(job=job):
                condition = self.workflow.split("\n  "+job+":")[1].split("    if: ")[1].splitlines()[0]
                self.assertIn("&& vars.BUILD_RUNNERS == 'yes'", condition)

    def logs(self, folder=None, failed="package"):
        folder = folder or self.base
        failure = re.findall(r"^        run: \|\n((?:          .+\n)+)", self.workflow, re.M)[1]
        for name in ("checkout", "python", "before", "package", "upload"):
            self.assertIn("steps."+name+".outcome", failure)
            failure = failure.replace("${{ steps."+name+".outcome }}", "failure" if name == failed else "success")
        subprocess.run(["bash", "-e", "-c", failure], env=dict(self.env, FAULT="", RUNNER_TEMP=str(folder)), check=True)
        pattern = re.search(r"path: \$\{\{ runner.temp \}\}/(\S+)", self.workflow)[1]
        return "".join(p.read_text() for p in folder.glob(pattern))

    def test_early_log(self):
        build = self.job("build-android")
        self.assertIn(".log", build.split("*checkout")[0])
        start, failure = re.findall(r"^        run: \|\n((?:          .+\n)+)", build, re.M)
        self.assertLess(build.index(failure), build.index("name: logs-"))
        subprocess.run(["bash", "-e", "-c", start], env=self.env, check=True)
        logs = self.logs(failed="python")
        self.assertIn(ANDROID, logs)
        self.assertIn("python failure", logs)

    def test_look_git_environment(self):
        self.step("look", GITHUB_TOKEN="read", HF_TOKEN="other", DOCKER_AUTH_CONFIG="private", SSH_AUTH_SOCK="agent")
        self.assertIn(MAC, self.labels())

    def test_build_token(self):
        build = self.job("build-android")
        self.assertEqual(build.count("GH_TOKEN"), 1)
        self.assertNotIn("GH_TOKEN", build.split("id: package")[1])
        fixture.make_previous(self.base, True)
        self.step("before")
        self.assertTrue(list(Path("before").glob("*.tar.gz")))
        self.step("build")

    def test_no_checkout(self):
        write(self.base/"some/job/build.log", "unfiltered")
        self.assertEqual(self.logs(failed="checkout"), "")
        self.assertIn("checkout failure", Path("summary").read_text())

    def test_root_log(self):
        self.step("build", "root", 1)
        self.assertIn("cannot make the build folder", self.logs())

    def test_smoke_log(self):
        save("case", ["exit", MAC])
        import runner_jobs
        from unittest.mock import patch
        temp = self.base/"run"
        (temp/"job").mkdir(parents=True)
        install(temp/fixture.GEMMA)
        write(temp/LLAMA, "new runner llama_main\n# "+fixture.FLAGS[LLAMA]+"\n", True)
        for end in (".pte", ".tokenizer.json"):
            write(temp/(MODEL+end))
        with patch.dict(env, self.env, FAULT="exit"), patch.object(runner_jobs, "here", self.base/"scripts/executorch"), \
             self.assertRaisesRegex(rr.common.ReleaseError, "short-chat reply"):
            runner_jobs.smoke(temp, temp)
        logs = self.logs()
        self.assertIn("model failed", logs)
        for private in ("host before", "ghp_", str(self.base)):
            self.assertNotIn(private, logs)

    def test_artifact_lifetime(self):
        name = MAC+"-"+REV+"-1"
        entry = dict(name=name, expired=False, created_at=ago(2), workflow_run=dict(id=12))
        for artifact in (dict(entry, expired=True), dict(entry, name=MAC+"-"+"c"*40+"-1"), entry):
            with self.subTest(artifact=artifact):
                save("artifacts", [artifact])
                self.step("look")
                self.assertEqual(MAC in self.labels(), artifact != entry)
                self.assertEqual(set(self.outputs()), {"android", "macos", "mlx", "linux", "red", "previous"})
        self.assertIn("gh run download 12", Path("summary").read_text())
        self.assertIn(name, Path("summary").read_text())

    def test_timeout(self):
        build = self.job("build-android")
        limit = int(re.search(r"^    timeout-minutes: (\d+)", build, re.M)[1])
        steps = build.split("      - ")[1:]
        self.assertEqual(steps[1].strip(), "*checkout")
        steps[1] = self.workflow.split("- &checkout")[1].split("      - ")[0]
        self.assertIn("id: before", steps[3])
        self.assertIn("id: package", steps[4])
        self.assertIn("if: failure()", steps[-1])
        for step in steps[:-1]:
            cap = re.search(r"^        timeout-minutes: ([1-9]\d*)$", step, re.M)
            self.assertIsNotNone(cap, step.strip().splitlines()[0])
            limit -= int(cap[1])
        self.assertGreaterEqual(limit, 15)

    def test_look(self):
        save("upstream", [release("v1.8.1", prerelease=True), release("v1.8.0-rc1"), release("v1.8.2", draft=True),
                          release("v1.8.3", 1441), release("main"), release("v4.0.0; touch bad"), release(TAG)])
        self.step("look")
        for host, label in (("android", ANDROID), ("macos", MAC), ("mlx", MLX), ("linux", LINUX)):
            self.assertEqual(json.loads(self.outputs()[host]), [dict(label=label, rev=REV)])
        save("ours", [release(ANDROID), release(MAC, draft=True)])
        self.step("look", TAG=TAG)
        self.assertEqual(self.labels(), [MAC, LINUX, MLX])
        for tag in ("main", "v1.8.1", TAG+"; touch bad"):
            self.step("look", TAG=tag, code=1)
        self.step("look", TAG="v1.8.3")  # Only scheduled runs stop after 60 days.
        self.assertEqual(len(self.labels()), 4)
        self.assertFalse(Path("bad").exists())
        save("ours", [release(ANDROID), release(MAC)])
        self.step("look")
        self.assertEqual(self.labels(), [LINUX, MLX])
        save("ours", [release(ANDROID), release(MAC), release(MLX)])
        self.step("look", TAG=TAG)
        self.assertEqual(self.labels(), [LINUX])
        save("ours", [release(ANDROID), release(MAC), release(MLX), release(LINUX)])
        self.assertEqual(len(self.step("look").splitlines()), 1)
        self.assertEqual(self.labels(), [])

    def test_linux_backfill(self):
        old = fixture.OLD
        save("upstream", [release(old)])
        save("ours", [release(name.replace(TAG, old)) for name in (MAC, ANDROID, MLX)])
        self.step("look", "no-"+old)
        self.assertFalse(self.labels())
        self.assertFalse(self.outputs()["red"])
        self.step("look", TAG=old)
        self.assertEqual(self.labels(), [LINUX.replace(TAG, old)])
        self.step("before", LABEL=LINUX+"-mlx", code=1)

    def test_unreadable_upstream_tag(self):
        save("upstream", [release(TAG), release("v1.8.0")])
        self.step("look", "no-v1.8.0")
        self.assertEqual(self.labels(), [ANDROID, MAC, LINUX, MLX])
        self.assertIn("v1.8.0 cannot be resolved", self.outputs()["red"])
        self.step("look", "no-v1.8.0", 1, TAG="v1.8.0")
        save("upstream", [release("v1.8.0")])
        self.step("look", "no-v1.8.0", 1)

    def test_unreadable_tag_keeps_its_history(self):
        save("upstream", [release(TAG), release("v1.8.0")])
        failure = dict(name="build "+ANDROID, conclusion="failure", run_attempt=1)
        tries = [dict(name="publish "+ANDROID, conclusion="failure", run_attempt=1), dict(failure, conclusion="success")]
        save("jobs", {"9": tries, "8": [failure, dict(failure, run_attempt=2)], "7": tries})
        self.step("look", "no-"+TAG)
        self.assertEqual(self.outputs()["previous"], "7 8 9")
        self.assertNotIn(ANDROID, self.labels())

    def test_oldest_missing_mlx_and_linux(self):
        newer = "v1.10.0"
        save("upstream", [release(newer), release(TAG)])
        others = [label.replace(TAG, version) for label in (ANDROID, MAC) for version in (newer, TAG)]
        next_linux, next_mlx = LINUX.replace(TAG, newer), MLX.replace(TAG, newer)
        self.step("look")
        self.assertEqual(self.labels(), [*others, LINUX, MLX])
        self.artifact(MLX)
        self.step("look")
        self.assertEqual(self.labels(), [*others, LINUX, next_mlx])
        self.artifact(LINUX)
        self.step("look")
        self.assertEqual(self.labels(), [*others, MLX])
        save("artifacts", [])
        failure = dict(name="build "+LINUX, conclusion="failure", run_attempt=1)
        save("jobs", {"9": [failure], "7": [failure]})
        self.step("look")
        self.assertEqual(self.labels(), [*others, next_linux, MLX])
        self.assertIn(LINUX, self.outputs()["red"])
        save("jobs", {})
        self.step("look", TAG=newer)
        self.assertEqual(self.labels(), [*others[::2], next_linux, next_mlx])
        save("ours", [release(MLX), release(LINUX)])
        self.step("look")
        self.assertEqual(self.labels(), [*others, next_linux, next_mlx])

    def test_unread_linux_build(self):
        newer = "v1.8.0"
        save("upstream", [release(newer), release(TAG, 96)])
        save("ours", [release(label) for label in (ANDROID, MAC, MLX)])
        self.step("look", "old")
        self.assertEqual(self.labels(), [label.replace(TAG, newer) for label in (ANDROID, MAC, MLX)])
        self.assertIn("Linux", self.outputs()["red"])

    def test_paused_mlx(self):
        newer = "v1.8.0"
        save("upstream", [release(newer), release(TAG)])
        save("ours", [release(label.replace(TAG, version)) for label in (ANDROID, MAC, LINUX) for version in (newer, TAG)])
        failure = dict(name="build "+MLX, conclusion="failure", run_attempt=1)
        save("jobs", {"9": [failure], "7": [failure]})
        for requested in ("", newer, TAG):
            self.step("look", TAG=requested)
            self.assertEqual(self.labels(), [MLX.replace(TAG, requested or newer)])
            self.assertEqual(MLX in self.outputs()["red"], not requested)

    def test_red(self):
        failure = dict(name="build "+ANDROID, conclusion="failure", run_attempt=1)
        save("jobs", {"9": [failure], "8": [dict(failure, name="build "+MAC)], "7": [dict(failure, conclusion="success")]})
        self.step("look")
        self.assertFalse(self.outputs()["red"])
        save("jobs", {"9": [failure], "7": [failure]})
        self.step("look")
        reason = self.outputs()["red"]
        self.assertIn(ANDROID, reason)
        self.assertIn(ANDROID, self.step("verdict", RED=reason, code=1))

    def test_two_attempts(self):
        failure = dict(name="build "+ANDROID, conclusion="failure", run_attempt=1)
        save("jobs", {"9": [failure, dict(failure, run_attempt=2)]})
        self.step("look")
        self.assertIn(ANDROID, self.outputs()["red"])

    def test_pause(self):
        failure = dict(name="build "+MAC, conclusion="failure", run_attempt=1)
        save("jobs", {"9": [failure], "7": [dict(failure, conclusion="timed_out")]})
        self.step("look")
        self.assertNotIn(MAC, self.labels(), "scheduled a third build")
        self.assertIn(ANDROID, self.labels())
        self.assertIn(MAC, self.outputs()["red"])
        self.assertIn("if: needs.look.outputs.red && github.event.schedule == '23 2 * * *'", self.workflow)
        self.assertIn('cron: "23 2 * * *"', self.workflow)
        self.assertIn('cron: "23 10,18 * * *"', self.workflow)
        self.step("look", TAG=TAG)
        self.assertIn(MAC, self.labels())
        self.assertNotIn(MAC, self.outputs()["red"])
        save("jobs", {"9": [failure], "8": [dict(failure, conclusion="success")], "7": [failure]})
        self.step("look")
        self.assertIn(MAC, self.labels())

    def test_cancellations(self):
        job = dict(name="build "+MAC, conclusion="cancelled", run_attempt=1)
        waiting = dict(job, steps=[], runner_id=0, runner_name=None)
        started = dict(job, runner_id=1, runner_name="mac", steps=[dict(conclusion="cancelled")])
        for latest, count in ((waiting, False), (dict(started, steps=[dict(conclusion="timed_out")]), True),
                              (started, False), (job, False), (dict(waiting, runner_id=1), False)):
            with self.subTest(job=latest):
                save("jobs", {"9": [latest], "7": [dict(job, conclusion="failure")]})
                self.step("look")
                self.assertEqual(MAC in self.outputs()["red"], count, "cancelled build count")
                self.assertEqual(MAC in self.labels(), not count)

    def test_no_machine_for_days_is_told(self):
        waiting = dict(name="build "+MAC, conclusion="cancelled", steps=[], runner_id=0, runner_name=None)
        asked = [dict(waiting, run_attempt=n) for n in range(1, 7)]
        for runs, red in ((("9",), False), (("9", "7"), False), (("9", "8", "7"), True)):
            with self.subTest(runs=len(runs)):
                save("jobs", dict.fromkeys(runs, asked))
                self.step("look")
                self.assertEqual("no machine" in self.outputs()["red"], red)
                self.assertIn(MAC, self.labels())
                self.assertEqual(self.outputs()["previous"], " ".join(reversed(runs)))
        # The last attempt of one run got a machine.
        save("jobs", {"9": asked, "8": [*asked[:5], dict(waiting, conclusion="failure", run_attempt=6)], "7": asked})
        self.step("look")
        self.assertNotIn("no machine", self.outputs()["red"])
        # A machine came in between, so the count begins anew.
        save("jobs", {"12": asked, "9": asked, "8": [dict(waiting, conclusion="failure", run_attempt=1)], "7": asked})
        self.step("look")
        self.assertNotIn("no machine", self.outputs()["red"])
        # Stopped by hand on a machine: the next look has to see that run too.
        stopped = dict(waiting, runner_id=5, runner_name="Mac", steps=[dict(name="Set up job", conclusion="success")], run_attempt=1)
        save("jobs", {"9": asked, "8": [stopped], "7": asked})
        self.step("look")
        self.assertNotIn("no machine", self.outputs()["red"])
        self.assertEqual(self.outputs()["previous"], "8 9")

    def test_log_without_times(self):
        """The smoke test of a shared runner is no measurement, so its speeds stay out of what the public can open."""
        seen = 0
        for path in (TOP/"android/bench/testdata/executorch").glob("*.txt"):
            text = path.read_text(errors="replace")
            seen += "PyTorchObserver" in text or "tokens/second" in text
            with patch.dict(env, self.env):
                kept = jobs.scrub(text)
            self.assertNotRegex(kept, r"PyTorchObserver|token_per_sec|tokens/second|[(]seconds[)]", path.name)
        self.assertGreater(seen, 2)

    def test_failure_logs(self):
        self.step("build", "compile", 1, LABEL=MAC)
        build = self.job("build-android")
        self.assertIn("if: failure()", build, "no log upload on failure")
        failure = build.split("if: failure()")[-1]
        self.assertIn("steps.logs.outcome == 'success'", failure)
        self.assertIn("uses: actions/upload-artifact@", failure)
        self.assertIn("name: logs-${{ matrix.label }}-${{ github.run_attempt }}", failure)
        logs = self.logs()
        for private in (str(self.base), "ghp_", "# command"):
            self.assertNotIn(private, logs)
        pattern = re.search(r"path: \$\{\{ runner.temp \}\}/(\S+)", failure)[1]
        log, = (p for p in self.base.glob(pattern) if p.name == "build.log")
        self.assertIn("full compiler output", log.read_text())
        save("artifacts", [dict(id=71, name="logs-"+MAC+"-1", workflow_run=dict(id=12), expired=False)])
        self.step("look")
        self.assertIn(MAC, self.labels())
        self.assertEqual(read("ours"), [])

    def test_setup_log(self):
        for fault, label, message in (("moved", ANDROID, "tag moved"), ("checksum", ANDROID, "checksum"),
                                      ("xcode", MAC, "Xcode 27"), ("bad model", MAC, "model checksum")):
            with self.subTest(fault=fault):
                folder = self.base/fault
                folder.mkdir()
                self.step("build", fault, 1, LABEL=label, RUNNER_TEMP=str(folder))
                logs = self.logs(folder)
                self.assertIn(label, logs)
                self.assertIn(message, logs)

    def test_installed_ndk(self):
        self.step("build")
        kit, = self.base.glob("*/"+NDK)
        sdk = self.base/"sdk"
        (sdk/"ndk").mkdir(parents=True)
        kit.rename(sdk/"ndk"/NDK)
        Path("downloaded").unlink()
        self.step("build", "checksum", ANDROID_HOME=str(sdk))
        self.assertFalse(Path("downloaded").exists())
        write(sdk/"ndk"/NDK/"source.properties", "Pkg.Revision = 27\n")
        self.assertIn("checksum", self.step("build", "checksum", 1, ANDROID_HOME=str(sdk)))
        self.assertFalse(Path("starts").exists())

    def test_model_first(self):
        self.assertIn(MODEL, read(TOP/"models/executorch-files.json"))
        self.assertIn("model checksum failed", self.step("build", "bad model", 1, LABEL=MAC))
        self.assertFalse(Path("built").exists(), "compiled before model check")

    def test_both_programs(self):
        self.step("build", "gflags", LABEL=MAC)
        self.assertCountEqual(Path("starts").read_text().splitlines(), [LLAMA, fixture.GEMMA+" --help"])
        self.assertIn("loader failed", self.step("build", "gemma", 1, LABEL=MAC))

    def test_mac_pass_programs(self):
        self.step("build", "passes", LABEL=MAC)
        self.assertCountEqual(Path("starts").read_text().splitlines(),
                              [LLAMA, fixture.GEMMA+" --help", *(n+" --help" for n in fixture.PASSES), "et_llama_passes twice"])
        for path in (Path("summary"), Path(self.outputs()["folder"])/"release.md"):
            self.assertIn("generated two readable texts within the requested 128-token limit", path.read_text())
            self.assertNotIn("answered", path.read_text())
        for fault, why in (("pass-exit", "Exit 4"), ("pass-once", "iteration-count-1"), ("pass-empty", "two passes")):
            with self.subTest(fault=fault):
                self.assertIn(why, self.step("build", fault, 1, LABEL=MAC))
        for fault in ("pass-error", "pass-missing-rest", "pass-missing-prompt_file", "pass-missing-prompt"):
            with self.subTest(fault=fault):
                self.assertIn("_passes", self.step("build", fault, 1, LABEL=MAC))

    def test_reply_budget(self):
        self.step("build", "passes", LABEL=MAC)  # Both passes report 127 decode steps.
        for n in (1, 2):
            with self.subTest(n=n):
                self.assertIn(f"iteration-{n}-output-budget-exceeded", self.step("build", f"pass-long-{n}", 1, LABEL=MAC))

    def test_linux(self):
        self.step("before", LABEL=LINUX)
        self.assertEqual(Path("first-linux").read_text(), TAG)
        self.step("build", LABEL=LINUX)
        self.assertCountEqual(Path("starts").read_text().splitlines(), [LLAMA, "et_llama_passes --help", "et_llama_passes twice"])
        self.assertTrue(self.outputs()["artifact"].startswith(LINUX+"-"+REV+"-1-"))
        for path in (Path("summary"), Path(self.outputs()["folder"])/"release.md"):
            for word in ("first Linux package", "Linux x86-64", "two readable texts"):
                self.assertIn(word, path.read_text())
            for word in ("gemma", "Mac", "No Linux run"):
                self.assertNotIn(word, path.read_text())
        for fault, why in (("bad model", "model checksum"), ("exit", "short-chat reply"),
                           ("missing", fixture.MULTI), ("pass-once", "iteration-count-1")):
            with self.subTest(fault=fault):
                self.assertIn(why, self.step("build", fault, 1, LABEL=LINUX))

    def test_linux_previous(self):
        self.step("before", LABEL=LINUX)
        self.step("build", LABEL=LINUX)
        archive, = Path(self.outputs()["folder"]).glob("*.tar.gz")
        old, _ = rr.unpack_runners(archive, self.base/rr.stem(fixture.OLD, False, linux=True), False, linux=True)
        save(old/rr.INFO, dict(read(old/rr.INFO), tag=fixture.OLD))
        fixture.manifest(old)
        fixture.package(old, self.base/"before")
        Path("summary").write_text("")
        self.step("build", "prior", LABEL=LINUX)
        summary = Path("summary").read_text()
        self.assertIn("vs "+old.name, summary)
        self.assertNotIn("macOS", summary)

    def test_mac_mlx(self):
        self.assertIn(MLX_MODEL, read(TOP/"models/executorch-files.json"))
        self.step("before", LABEL=MLX)
        self.step("build", LABEL=MLX)
        self.assertCountEqual(Path("starts").read_text().splitlines(), [LLAMA, "et_llama_passes --help", "et_llama_passes twice"])
        self.assertTrue(self.outputs()["artifact"].startswith(MLX+"-"+REV+"-1-"))
        for path in (Path("summary"), Path(self.outputs()["folder"])/"release.md"):
            for word in ("MLX", "two readable texts", "environment.lock.json"):
                self.assertIn(word, path.read_text())
            for word in ("gemma", "options and library names match", "No Mac run"):
                self.assertNotIn(word, path.read_text())
        for fault, why in (("shader", "mlx.metallib"), ("missing", "et_llama_passes"), ("pass-once", "iteration-count-1")):
            with self.subTest(fault=fault):
                self.assertIn(why, self.step("build", fault, 1, LABEL=MLX))

    def test_launch_options(self):
        self.assertIn("prompt_file", self.step("build", "pass-option", 1))
        self.assertIn("cpu_threads", self.step("build", "gemma-missing-cpu_threads", 1, LABEL=MAC))

    def test_helper_environment(self):
        extra = dict(DEMO_EXTRA="private", HF_TOKEN="other", GITHUB_TOKEN="other", GITHUB_ENV="private")
        self.step("look", **extra)
        fixture.make_previous(self.base, True)
        self.step("before", **extra)
        self.step("build", "passes", **extra)
        for label in (MAC, MLX):
            folder = self.base/label
            folder.mkdir()
            self.step("build", "passes", LABEL=label, RUNNER_TEMP=str(folder), **extra)
        seen = set()
        for line in Path("children").read_text().splitlines():
            tool, *names = line.split()
            seen.add(tool)
            with self.subTest(tool=tool):
                allowed = rr.ENV | {"PWD", "SHLVL", "_", "LAUNCHED"}
                if tool == "gh":
                    allowed |= rr.GH_NAMES
                if tool == "fetch_models.py":
                    allowed |= {"ET_MODEL_DIR"}
                self.assertFalse(set(names)-allowed)
                self.assertEqual("GH_TOKEN" in names, tool == "gh")
        self.assertEqual(seen, {"git", "gh", "curl", "unzip", "llvm-readelf", "xcodebuild", "xcrun", "fetch_models.py",
                                "release_runners.py", "smoke_mac.py", fixture.GEMMA, *fixture.PASSES})
        self.assertIn("artifact", self.outputs())
        self.assertIn("MLX", Path("summary").read_text())

    def test_require_both_replies(self):
        (self.base/"job").mkdir()
        with patch.dict(env, self.env), \
             patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "out", "err")), \
             self.assertRaisesRegex(rr.common.ReleaseError, "benchmark-iteration-count-0-expected-2"):
            jobs.two_passes(self.base, self.base/"et_llama_passes")

    def test_change_after_local_check(self):
        for fault in ("pass-key", "pass-notice"):
            with self.subTest(fault=fault):
                self.assertIn("Package changed", self.step("build", fault, 1))
                self.assertFalse(Path("answer").exists())
                self.assertFalse(list(self.base.rglob("checks.json")))

    def test_change_after_smoke(self):
        for fault in ("replace", "edit", "after-unpack"):
            with self.subTest(fault=fault):
                self.assertIn("Package changed", self.step("build", fault, 1, LABEL=MAC))
                self.assertFalse(Path("answer").exists())

    def test_program_swapped_before_its_check(self):
        self.assertIn("Package changed while", self.step("build", "swap", 1))
        self.assertFalse(list(self.base.rglob("checks.json")))

    def test_android_pass_programs(self):
        self.step("build", "passes")
        self.assertIn("missing_import", self.step("build", "pass-symbol", 1))
        self.assertFalse(Path("starts").exists())

    def test_missing_pass_reported(self):
        self.step("build", "pass-without-et_llama_passes", LABEL=MAC)
        self.assertIn("omitted et_llama_passes", Path("summary").read_text().lower())
        self.assertIn("et_gemma4_passes --help", Path("starts").read_text())

    def test_android_faults(self):
        for fault, why in (("checksum", "checksum"), ("compile", "first.cmake"), ("symbol", "puts@NEXT"),
                           ("library", "liblog.so"), ("strong", "absent"), ("inner", "NOTICE.txt"),
                           ("size", "llama_main"), ("moved", "moved")):
            with self.subTest(fault=fault):
                folder = self.base/fault
                folder.mkdir()
                log = self.step("build", fault, 1, RUNNER_TEMP=str(folder))
                self.assertIn(why, log)
                self.assertIn("::error", log)

    def test_mac(self):
        for fault in ("xcode", "exit", "empty", ""):
            folder = self.base/("good" if not fault else fault)
            folder.mkdir()
            self.step("build", fault, int(bool(fault)), LABEL=MAC, RUNNER_TEMP=str(folder))
        text = next(folder.rglob("release.md")).read_text()
        self.assertIn("Recorded options and library names", Path("summary").read_text())
        self.assertIn("Qwen3", text)
        self.assertNotIn("No Mac run", text)
        self.assertIn(fixture.OLD, Path("summary").read_text())

    def test_android(self):
        self.step("build")
        folder = Path(self.outputs()["folder"])
        notes = folder/"release.md"
        checked = folder/"checks.json"
        files = [*rr.asset_paths(folder, TAG, True), folder/rr.SOURCES, notes]
        self.assertEqual(read(checked), dict(run_id=12, attempt=1, label=ANDROID, commit=REV, head_sha=BENCH,
                         files={p.name: dict(size=p.stat().st_size, sha256=sha(p)) for p in files}))
        digest = sha(checked)
        self.assertEqual(self.outputs()["artifact"], f"{ANDROID}-{REV}-1-{digest}")
        self.assertIn("No phone", notes.read_text())
        self.assertIn("stubs", notes.read_text())

    def artifact(self, label=ANDROID):
        self.name = label+"-"+REV+"-1"
        self.entry = dict(name=self.name, expired=False, created_at=ago(23), workflow_run=dict(id=12))
        save("artifacts", [self.entry])

    def test_waiting(self):
        self.artifact()
        self.entry["name"] += "-"+"d"*64
        save("artifacts", [self.entry])
        self.step("look")
        self.assertFalse(self.outputs()["red"])
        save("artifacts", [dict(self.entry, created_at=ago(25))])
        self.step("look")
        self.assertIn(ANDROID, self.outputs()["red"])
        self.assertNotIn(ANDROID, self.labels())

    def test_publication_retries(self):
        self.artifact()
        for hours, earlier, again in ((.5, 0, False), (1.5, 0, True), (1.5, 1, False)):
            save("artifacts", [dict(self.entry, created_at=ago(hours))])
            failed = [dict(name=kind+ANDROID, conclusion=how, run_attempt=1, completed_at=ago(5))
                      for kind, how in (("build ", "success"), ("publish ", "failure"))]
            save("jobs", {"9": failed*earlier})
            self.step("look", "tried", PUBLISH_RUNNERS="yes")
            self.assertEqual(ANDROID in self.labels(), again, (hours, earlier))
        save("jobs", {})
        save("artifacts", [dict(self.entry, created_at=ago(17))])
        success = dict(name="build "+ANDROID, conclusion="success", run_attempt=1, completed_at=ago(40))
        publish = dict(name="publish "+ANDROID, conclusion="failure", run_attempt=1)
        for earlier in ([], [success], [success, dict(success, run_attempt=2)]):
            save("jobs", {"9": earlier+[dict(publish, run_attempt=j["run_attempt"]) for j in earlier]})
            self.step("look", "tried", PUBLISH_RUNNERS="YES")
            self.assertEqual(ANDROID in self.labels(), len(earlier) < 2)
        self.assertIn(ANDROID, self.outputs()["red"])
        self.assertIn(MAC, self.labels())
        save("artifacts", [])
        save("jobs", {"9": [success, publish], "8": [dict(success, conclusion="failure")], "7": [success, publish]})
        self.step("look", PUBLISH_RUNNERS="yes")
        self.assertNotIn(ANDROID, self.labels())
        self.assertIn(ANDROID, self.outputs()["red"])
        self.step("look", PUBLISH_RUNNERS="yes", TAG=TAG)
        self.assertIn(ANDROID, self.labels())

    def test_history(self):
        runs = [dict(id=i, created_at=ago(8*(180-i)+.5), event="schedule", head_branch="main", conclusion="success")
                for i in range(1, 181)]
        artifacts = [dict(name=MAC+"-"+REV+"-1", expired=False, created_at=r["created_at"], workflow_run=dict(id=r["id"]))
                     for r in runs]
        seen, previous = [], "179 178"
        step = self.expanded()["jobs"]["look"]["steps"][-1]
        def pages(path, key=None, filters=""):
            if key == "workflow_runs":
                self.assertIn("&branch=main&created=%3E%3D", filters)
            if key == "jobs":
                number = int(path.split("/")[-2])
                seen.append(number)
                if number == 180 and previous:
                    name = step["name"].replace("${{ steps.look.outputs.previous }}", previous)
                    rows = [dict(name="look", conclusion="success", steps=[dict(name=name, conclusion="success")])]
                else:
                    rows = []
                if not artifacts and runs[number-1]["conclusion"] == "success":
                    return []
                return rows+[dict(name="build "+MAC, run_attempt=1, conclusion=runs[number-1]["conclusion"]),
                             dict(name="publish "+MAC, run_attempt=1, conclusion="success")]
            return {jobs.upstream+"releases": [release(TAG, 1439)], jobs.api+"releases": [release(ANDROID), release(MLX), release(LINUX)],
                    jobs.api+"actions/workflows/"+jobs.workflow+"/runs": runs, jobs.api+"actions/artifacts": artifacts}[path]
        def check(expected, publish=""):
            seen.clear()
            jobs.jobs.cache_clear()
            jobs.builds.cache_clear()
            with patch.dict(env, self.env, PUBLISH_RUNNERS=publish), patch.object(jobs, "pages", pages), \
                 patch.object(rr.common, "resolve_tag", return_value=REV), redirect_stdout(io.StringIO()):
                jobs.look()
            self.assertEqual(seen, expected)
            self.assertFalse(self.labels())
        check([180])
        self.assertFalse(self.outputs()["red"])
        check([180, 179, 178], "yes")
        self.assertIn(MAC, self.outputs()["red"])
        artifacts[:] = artifacts[-1:]
        check([180, 179, 178], "yes")
        self.assertIn(MAC, self.outputs()["red"])
        previous = "0"
        check([180], "yes")
        self.assertFalse(self.outputs()["red"])
        artifacts.clear()
        previous = "178"
        runs[-1]["conclusion"] = runs[-3]["conclusion"] = "failure"
        check([180, 178])
        self.assertIn(MAC, self.outputs()["red"])

    def test_unreadable_history(self):
        history = [dict(id=i, created_at=ago(15-i), head_branch="main", event="schedule") for i in range(1, 15)]
        for steps in (None, [], [dict(name="Previous builds ${{ steps.look.outputs.previous }} end", conclusion="success")]):
            def jobs_for(number):
                return [dict(name="look", conclusion="success", steps=steps if number == 14 else
                             [dict(name="Previous builds 0 end", conclusion="success")])]
            with patch.object(jobs, "jobs", jobs_for):
                self.assertEqual(list(jobs.recent(history)), list(range(14, 2, -1)))

    def test_list_behind_a_hand_start(self):
        """The list of the last look is found behind a start by hand and behind a run that was replaced while it waited."""
        history = [dict(id=i, created_at=ago(30-i), head_branch="main", event="schedule", conclusion="success") for i in range(1, 29)]
        history += [dict(history[0], id=29, event="workflow_dispatch"), dict(history[0], id=30, conclusion="cancelled")]
        def jobs_for(number):
            return [] if number == 30 else [dict(name="look", conclusion="success", steps=[
                dict(name="Previous builds 3 5 end", conclusion="success")] if number == 28 else [])]
        with patch.object(jobs, "jobs", jobs_for):
            self.assertEqual(list(jobs.recent(history)), [30, 29, 28, 5, 3])
            self.assertIn("\n  repository_dispatch:\n    types: [look]\n", self.workflow)
            history[27]["event"] = "repository_dispatch"       # a clock elsewhere
            self.assertEqual(list(jobs.recent(history)), [30, 29, 28, 5, 3])
            history[-1]["conclusion"] = "success"
            self.assertEqual(list(jobs.recent(history)), list(range(30, 18, -1)))

    def test_long_history(self):
        history = [dict(id=i, created_at=ago(181-i), head_branch="main", event="schedule", conclusion="failure")
                   for i in range(1, 181)]
        jobs.jobs.cache_clear()
        jobs.builds.cache_clear()
        with patch.object(subprocess, "check_output", return_value='[{"jobs":[]}]') as read_jobs:
            selected = jobs.recent(history)
            self.assertEqual(list(selected), list(range(180, 168, -1)))
            red = []
            self.assertTrue(jobs.schedule(MAC, REV, selected, [], red, set()))
            self.assertLessEqual(read_jobs.call_count, 12)
            self.assertLessEqual(sum(call.kwargs["timeout"] for call in read_jobs.call_args_list), 60)
            self.assertFalse(red)
            read_jobs.reset_mock()
            self.assertEqual(jobs.recent([dict(r, conclusion="skipped") for r in history]), {})
            read_jobs.assert_not_called()

    def test_retention_and_switch(self):
        # Three checks per day. The publisher runs but cannot ship a missing pass program.
        step = self.expanded()["jobs"]["look"]["steps"][-1]["name"]
        for days in (1, 2):
            history, rows, artifacts, built = [], {}, [], []
            def pages(path, key):
                return rows[int(path.split("/")[-2])]
            with patch.dict(env, self.env), patch.object(jobs, "pages", pages), patch.object(jobs, "download"), \
                    patch.object(jobs, "age", lambda hours: now-hours):
                for i in range(1, 181):
                    now = i*8
                    env["PUBLISH_RUNNERS"] = "yes" if i > 66 else ""
                    artifacts = [a for a in artifacts if now-a["created_at"] < 24*days]
                    jobs.jobs.cache_clear()
                    jobs.builds.cache_clear()
                    selected = jobs.recent(history)
                    red, keep = [], set()
                    build = jobs.schedule(MAC, REV, selected, artifacts, red, keep)
                    if i >= 5:
                        self.assertTrue(red, (days, i))
                    previous = " ".join(map(str, sorted(keep))) or "0"
                    name = step.replace("${{ steps.look.outputs.previous }}", previous)
                    rows[i] = [dict(name="look", conclusion="success", steps=[dict(name=name, conclusion="success")])]
                    if build:
                        built.append(i)
                        rows[i].append(dict(name="build "+MAC, run_attempt=1, conclusion="success", completed_at=now+1))
                        if env["PUBLISH_RUNNERS"]:
                            rows[i].append(dict(name="publish "+MAC, run_attempt=1, conclusion="success"))
                        artifacts.append(dict(name=MAC+"-"+REV+"-1", expired=False, created_at=now+1, workflow_run=dict(id=i)))
                    history.append(dict(id=i, created_at=now, head_branch="main", event="schedule",
                                        conclusion="failure" if red and i%3 == 1 else "success"))
            self.assertEqual(built, [1, 67, 68, 71])        # the first retry at the next look, the last one later

    def test_switch_after_build_only(self):
        success = dict(name="build "+MAC, run_attempt=1, conclusion="success", completed_at=ago(40))
        skipped = dict(name="publish "+MAC, run_attempt=1, conclusion="skipped")
        save("jobs", {str(i): [success, skipped] for i in (9, 8, 7)})
        self.step("look", PUBLISH_RUNNERS="yes")
        self.assertIn(MAC, self.labels())
        self.artifact(MAC)
        self.step("look", PUBLISH_RUNNERS="yes")
        self.assertIn(MAC, self.labels())

    def test_deleted_artifacts(self):
        for days in (1, 2):
            success = dict(name="build "+MAC, run_attempt=1, conclusion="success", completed_at=ago(24*days+1))
            save("jobs", {"9": [success]})
            self.step("look")
            self.assertIn(MAC, self.outputs()["red"])
            self.assertNotIn(MAC, self.labels())
            self.assertEqual(self.outputs()["previous"], "9")
            publish = dict(name="publish "+MAC, run_attempt=1, conclusion="success")
            save("jobs", {str(i): [success, publish] for i in (7, 8, 9)})
            self.step("look", PUBLISH_RUNNERS="yes")
            self.assertIn("two retries", self.outputs()["red"])
            self.assertNotIn(MAC, self.labels())

    def test_failed_publication_without_artifact(self):
        save("jobs", {"9": [dict(name="build "+MAC, run_attempt=1, conclusion="success", completed_at=ago(25)),
                            dict(name="publish "+MAC, run_attempt=1, conclusion="failure")]})
        self.step("look")
        self.assertIn(MAC, self.outputs()["red"])
        self.assertIn(MAC, self.labels())

    def test_resume(self):
        self.artifact(MAC)
        save("artifacts", [dict(self.entry, name=self.name[:-1]+"2"), self.entry])
        self.step("look", "rerun", GITHUB_RUN_ID="13")
        self.assertEqual(self.labels(), [ANDROID, LINUX, MLX])
        self.assertIn(self.name[:-1]+"2", Path("summary").read_text())

    def test_started_by_hand(self):
        self.artifact(MAC)
        self.step("look", TAG=TAG)
        self.assertIn(MAC, self.labels())

    def test_waiting_only(self):
        self.artifact(MAC)
        save("ours", [release(ANDROID), release(MLX), release(LINUX)])
        self.step("look")
        self.assertEqual(self.labels(), [], "rebuilt a waiting package")
        self.assertIn(self.name, Path("summary").read_text())
        self.step("look", "failed")
        self.assertIn(MAC, self.labels())

    def test_look_rejects_unrelated_artifact(self):
        save("artifacts", [dict(id=71, name=ANDROID+"-"+REV+"-1", expired=False, created_at=ago(48),
                                workflow_run=dict(id=999, head_branch="main"))])
        self.step("look")
        self.assertIn(ANDROID, self.labels())


class Publishing(unittest.TestCase):
    """Keep the server state across stops, including writes whose reply was lost."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.base)
        for change in (patch.dict(env, GITHUB_REF="refs/heads/main", GITHUB_SHA=BENCH, GITHUB_RUN_ID="12",
                                  GITHUB_RUN_ATTEMPT="1", GITHUB_STEP_SUMMARY="summary", RUNNER_TEMP=tmp.name, REV=REV),
                       patch.object(rr.pack, "MLX_DEPS", fixture.DEP_HASHES),
                       patch.object(subprocess, "run", self.command), patch("time.sleep"), redirect_stdout(io.StringIO())):
            change.__enter__()
            self.addCleanup(change.__exit__, None, None, None)
        self.drafts, self.writes = [], []
        self.tag, self.upstream, self.branch = "", REV, "ahead"
        self.stop, self.readback = None, False
        self.store = lambda body: body
        self.newest, self.flows = BENCH, lambda commit: "same"
        self.extra_assets = []
        self.first = {}
        self.tags, self.history, self.live = [TAG], {}, []
        self.lag, self.previous = False, None
        self.prepare(MAC)

    def prepare(self, label, fault="passes"):
        env["LABEL"] = label
        host, tag, self.mlx = jobs.target()
        self.android, self.linux = host == "android", host == "linux"
        root = Path(tempfile.mkdtemp(dir=self.base))/label
        with patch.dict(env, FAULT=fault, ET_JOBS="4", CMAKE_BUILD_PARALLEL_LEVEL="3"), \
             patch.object(sys, "argv", ["build", tag, "--root", str(root), "--ndk", NDK, "--backend", "mlx" if self.mlx else "xnnpack"]):
            env.pop("GH_TOKEN", None)
            build()
        self.source = root/rr.stem(tag, self.android, self.mlx, self.linux)
        self.folder = next(root.glob("pkg-*"))
        self.assets = rr.asset_paths(self.folder, tag, self.android, self.mlx, self.linux)
        self.notes = self.folder/"release.md"
        self.write_notes()
        self.pack()

    def write_notes(self):
        result = jobs.evidence(self.android, read(self.source/rr.INFO)["runners"], self.mlx, self.linux)
        write_notes(self.folder, self.source, self.android, self.mlx, result)

    def pack(self, extra=None, link=False, edit=None):
        files = [*self.assets, self.folder/rr.SOURCES, self.notes]
        checked = jobs.record({p: p.read_bytes() for p in files})
        if callable(edit):
            values = json.loads(checked)
            edit(values)
            checked = json.dumps(values, sort_keys=True).encode()
        with zipfile.ZipFile("package.zip", "w") as archive:
            for p in files:
                archive.write(p, p.name)
            if edit != "omit":
                archive.writestr(jobs.CHECKS, checked)
            if link:
                archive.getinfo("release.md").external_attr = 0o120777 << 16
            if extra:
                archive.writestr(extra, "extra")
        name = f"{env['LABEL']}-{REV}-{env['GITHUB_RUN_ATTEMPT']}-"+hashlib.sha256(checked).hexdigest()
        self.upload(name)

    def upload(self, name):
        self.artifacts = [dict(id=56, name=name, expired=False, digest="sha256:"+sha(Path("package.zip")),
                               workflow_run=dict(id=int(env["GITHUB_RUN_ID"]), head_sha=BENCH, head_branch="main"))]

    def command(self, args, **opts):
        args = list(args)
        def result(text):
            return subprocess.CompletedProcess(args, 0, text)
        if args[0] == "readelf":
            return result(fixture.elf(args[-1].name))
        if args[0] == "git":
            if args[1] == "-C":
                self.assertEqual(args[3:], ["rev-parse", "HEAD"])
                return result(BENCH)
            self.assertEqual(args[1], "ls-remote")
            if args[2] == rr.REMOTE:
                return result(self.upstream+" "+args[-1])
            made = next((d["target_commitish"]+" refs/tags/"+d["tag_name"] for d in self.drafts
                         if not d["draft"] and args[-1] == f"refs/tags/{d['tag_name']}^{{}}" and "target_commitish" in d), "")
            return result(self.tag or made)
        self.assertEqual(args[:2], ["gh", "api"], "only GitHub and git reads may run")
        if "--paginate" in args:
            path = args[-1].split("?")[0]
            if path.endswith("/assets"):
                self.assertEqual(path, jobs.api+f"releases/{self.drafts[-1]['id']}/assets")
                rows = (self.previous or self.drafts[-1])["assets"]
                self.previous = None
                return result(json.dumps([rows, self.extra_assets]))
            run_id = env["GITHUB_RUN_ID"]
            data = {jobs.api+f"actions/runs/{run_id}/artifacts": dict(artifacts=self.artifacts),
                    jobs.api+"releases": self.drafts, jobs.upstream+"releases": [release(t) for t in self.tags],
                    jobs.api+"actions/workflows/"+jobs.workflow+"/runs": dict(workflow_runs=[
                        dict(id=i, created_at=ago(17), head_branch="main", event="schedule") for i in self.history]),
                    jobs.api+"actions/artifacts": dict(artifacts=self.live)}
            if path.endswith("/jobs"):
                data[path] = dict(jobs=self.history[int(path.split("/")[-2])])
            page = self.first.pop(path, data[path])
            return result(json.dumps([{k: [] for k in page} if isinstance(page, dict) else [], page]))
        url = args[2]
        if url == jobs.api+"actions/artifacts/56/zip":
            opts["stdout"].write(Path("package.zip").read_bytes())
            return result("")
        if url == "repos/ml-explore/mlx/tarball/"+"1"*40:
            data = io.BytesIO()
            files = {"mlx/backend/metal/kernels/"+n: body for n, body in fixture.KERNELS.items()}
            with tarfile.open(fileobj=data, mode="w:gz") as tar:
                for name, body in dict(files, LICENSE="MLX terms").items():
                    member = tarfile.TarInfo("mlx-1111111/"+name)
                    member.size = len(body.encode())
                    tar.addfile(member, io.BytesIO(body.encode()))
            return result(data.getvalue())
        if url.startswith(jobs.upstream):
            self.assertTrue(url.endswith("?ref="+REV))
            return result({"LICENSE": "ExecuTorch terms", "examples/models/llama/LICENSE": fixture.TERMS,
                           fixture.MLX: json.dumps(dict(sha="1"*40)),
                           rr.pack.EIGEN: json.dumps(dict(sha=BENCH))}[url.partition("contents/")[2].split("?")[0]])
        if url == jobs.api+"commits/main":
            return result(json.dumps(dict(sha=self.newest)))
        if url.startswith(jobs.api+"contents/.github?ref="):
            return result(json.dumps([dict(name="tests.tsv", sha="1"), dict(name="workflows", sha=self.flows(url.partition("?ref=")[2]))]))
        if url == jobs.api+f"compare/{BENCH}...main":
            return result(json.dumps(dict(status=self.branch)))
        method = args[args.index("--method")+1]
        upload = url.startswith("https://uploads.github.com/")
        fields = {} if upload else json.loads(opts.get("input") or "{}")
        if fields.get("draft"):
            fields["body"] = self.store(fields["body"])
        bot = dict(id=41898282)
        if url == jobs.api+"git/refs":
            raise subprocess.CalledProcessError(1, args, output="HTTP 403")
        if url == jobs.api+"releases":
            self.assertTrue(fields["draft"] and not self.tag)
            self.assertEqual(method, "POST")
            if self.flows(fields["target_commitish"]) != self.flows(self.newest):
                raise subprocess.CalledProcessError(1, args, output="Resource not accessible by integration (HTTP 403)")
            draft = dict(id=17+len(self.drafts), author=bot, assets=[], **fields)
            self.drafts.append(draft)
        else:
            draft = self.drafts[-1]
            path = jobs.api+f"releases/{draft['id']}"
            if method == "GET":
                self.assertEqual(url, path)
                self.readback = True
                return result(json.dumps(self.previous or draft))
            self.assertTrue(draft["draft"] and not self.tag)
            if method == "POST":
                if self.lag:
                    self.previous = deepcopy(draft)
                sent = args[args.index("--input")+1]
                if sent == "-":
                    raise subprocess.CalledProcessError(1, args, output="Bad Content-Length (HTTP 400)")
                p = self.folder/url.split("?name=")[1]
                self.assertNotEqual(Path(sent), p)
                self.assertEqual(Path(sent).read_bytes(), p.read_bytes())
                self.assertEqual(url, "https://uploads.github.com/"+path+"/assets?name="+p.name)
                self.assertNotIn(p.name, [a["name"] for a in draft["assets"]])
                draft["assets"].append(dict(id=len(self.writes)+100, name=p.name, state="uploaded", uploader=bot,
                                            size=p.stat().st_size, digest="sha256:"+sha(p)))
            else:
                self.assertEqual((method, url), ("PATCH", path))
                self.assertIs(fields["draft"], False)
                self.assertTrue(self.readback)
                self.assertEqual(fields["make_latest"], "false")
                self.assertEqual(fields["body"], self.notes.read_text())
                self.assertEqual({a["name"]: (a["size"], a["digest"]) for a in draft["assets"]},
                                 {p.name: (p.stat().st_size, "sha256:"+sha(p)) for p in self.assets})
                draft.update(fields)
        self.writes.append((method, url))
        self.readback = False
        if self.stop == len(self.writes):
            raise KeyboardInterrupt
        return result(json.dumps(draft))

    def publish(self):
        jobs.publish()

    def refused(self, why=None):
        before = deepcopy((self.writes, self.drafts))
        with self.assertRaisesRegex(rr.common.ReleaseError, why or "."):
            self.publish()
        self.assertEqual((self.writes, self.drafts), before)

    def test_publish_git_environment(self):
        def check(args, **opts):
            child = opts.get("env") or env
            self.assertFalse(child.keys() - (rr.ENV | (rr.GH_NAMES if args[0] == "gh" else set())))
            if args[0] in ("git", "readelf"):
                self.assertFalse(child.keys() & {"GH_TOKEN", "GITHUB_TOKEN", "HF_TOKEN", "DOCKER_AUTH_CONFIG", "SSH_AUTH_SOCK"})
            else:
                self.assertEqual(child["GH_TOKEN"], "write")
            return self.command(args, **opts)
        with patch.dict(env, GH_TOKEN="write", GITHUB_TOKEN="write", HF_TOKEN="other", DOCKER_AUTH_CONFIG="private",
                        SSH_AUTH_SOCK="agent"), patch.object(subprocess, "run", check):
            self.publish()
            self.prepare(LINUX)
            self.publish()

    def test_no_ref_or_job_lookup(self):
        with patch.object(subprocess, "run", wraps=self.command) as calls:
            self.publish()
        for call in calls.call_args_list:
            self.assertNotRegex(" ".join(call.args[0]), r"/git/refs|/jobs")
        self.assertFalse(self.drafts[0]["draft"])

    def test_stop_after_any_request(self):
        for label in (MAC, ANDROID):
            self.prepare(label)
            self.drafts, self.writes = [], []
            with patch.object(subprocess, "run", wraps=self.command) as calls:
                self.publish()
            for stop in range(1, calls.call_count+1):
                self.drafts, self.writes = [], []
                def interrupt(args, **opts):
                    result = self.command(args, **opts)
                    if requests.call_count == stop:
                        raise KeyboardInterrupt
                    return result
                with patch.object(subprocess, "run", side_effect=interrupt) as requests, self.assertRaises(KeyboardInterrupt):
                    self.publish()
                old = deepcopy(self.drafts)
                if old and not old[0]["draft"]:
                    self.refused()
                else:
                    with patch.dict(env, GITHUB_RUN_ID="13"):
                        self.pack()
                        self.publish()
                    self.assertEqual(old, self.drafts[:-1])
                    self.pack()
                self.assertFalse(self.drafts[-1]["draft"])

    def look(self, number):
        env.update(GITHUB_RUN_ID=str(number), PUBLISH_RUNNERS="yes", TAG="")
        jobs.jobs.cache_clear()
        jobs.builds.cache_clear()
        with patch.object(jobs, "output") as output:
            jobs.look()
        values = dict(call.args for call in output.call_args_list)
        self.assertFalse(values["red"])
        return {r["label"] for host in ("android", "macos", "linux", "mlx") for r in json.loads(values[host])}

    def workflow_build(self, label, fail=False):
        env["LABEL"] = label
        host, tag, mlx = jobs.target()
        temp = Path(tempfile.mkdtemp(dir=self.base))
        if host == "linux":
            write(temp/"first-linux", tag)
        def tool(*args, **kwargs):
            if args[0] == "xcodebuild":
                return "Xcode 27.0"
            if args[1] == jobs.here/"release_runners.py":
                if fail:
                    raise subprocess.CalledProcessError(1, args)
                with patch.object(sys, "argv", list(args[1:])), redirect_stdout(io.StringIO()) as out:
                    build(macho=True)
                return out.getvalue()
        with patch.dict(env, RUNNER_TEMP=str(temp), ET_JOBS="4", CMAKE_BUILD_PARALLEL_LEVEL="3", FAULT="passes"), \
             patch.object(jobs, "run", tool), patch.object(jobs, "ndk", return_value=Path(NDK)), \
             patch.object(jobs, "stubs"), patch.object(jobs, "smoke"), patch.object(jobs, "output") as output, \
             patch.object(shutil, "disk_usage") as space:
            space.return_value.free = 20*1024**3
            if fail:
                with self.assertRaises(subprocess.CalledProcessError):
                    jobs.build()
                output.assert_not_called()
                self.assertFalse(list(temp.rglob(jobs.CHECKS)))
                self.artifacts = []
                return
            jobs.build()
        values = dict(call.args for call in output.call_args_list)
        self.folder = values["folder"]
        self.assets = rr.asset_paths(self.folder, tag, host == "android", mlx, host == "linux")
        self.notes = self.folder/"release.md"
        with zipfile.ZipFile("package.zip", "w") as archive:
            for path in self.folder.iterdir():
                archive.write(path, path.name)
        self.upload(values["artifact"])

    def test_main_moves_during_a_build(self):
        """The tag stays at the source unless the workflow files of main have changed since."""
        self.newest = "e"*40
        for flows, place in ((lambda commit: "same", BENCH), (lambda commit: commit, self.newest)):
            self.drafts, self.writes, self.flows = [], [], flows
            self.publish()
            self.assertEqual((self.drafts[0]["draft"], self.drafts[0]["target_commitish"]), (False, place))
            self.assertIn(rr.SOURCE.format(head=BENCH), self.drafts[0]["body"])

    def test_scheduled_recovery(self):
        for versions in ([TAG], [TAG, "v1.8.0"]):
            self.tags = versions
            for platform in (ANDROID, MAC, MLX, LINUX):
                with self.subTest(versions=versions, failed=platform):
                    self.drafts, self.history, self.live = [], {}, []
                    expected = {p.replace(TAG, t) for t in versions for p in (ANDROID, MAC, MLX, LINUX)}
                    for i in range(3):
                        number = 12+i
                        labels = self.look(number)
                        # Alternate the failing version. Once a version ships it drops out of the matrix.
                        failed = platform.replace(TAG, versions[i % 2]) if len(versions) == 2 or i == 0 else ""
                        if i == 0:
                            self.assertIn(failed, labels)
                        rows = self.history[number] = []
                        for label in sorted(labels):
                            error = failed == label
                            rows.append(dict(name="build "+label, run_attempt=1, conclusion="failure" if error else "success"))
                            self.workflow_build(label, error)
                            self.live.extend(dict(a, created_at=ago(17)) for a in self.artifacts)
                            self.publish()
                            rows.append(dict(name="publish "+label, run_attempt=1, conclusion="success"))
                            self.assertEqual(label in {r["tag_name"] for r in self.drafts if not r["draft"]}, not error)
                    self.assertCountEqual([r["tag_name"] for r in self.drafts if not r["draft"]], expected)
                    self.assertFalse(self.look(15))

    def test_502_during_look_and_before(self):
        self.history = {11: [dict(name="build "+MAC, run_attempt=1, conclusion="failure")]}
        fixture.make_previous(self.base, False)
        def simulate(args, **opts):
            if "--jq" in args:
                return subprocess.CompletedProcess(args, 0, MAC.replace(TAG, fixture.OLD))
            if args[:3] == ["gh", "release", "download"]:
                dest = Path(args[args.index("--dir")+1])
                for path in (self.base/"downloads").iterdir():
                    shutil.copy(path, dest)
                return subprocess.CompletedProcess(args, 0)
            return self.command(args, **opts)
        def run():
            self.assertEqual(self.look(12), {ANDROID, MAC, MLX, LINUX})
            with tempfile.TemporaryDirectory() as tmp, patch.dict(env, RUNNER_TEMP=tmp):
                jobs.before()
                self.assertTrue(list((Path(tmp)/"before").glob("*.tar.gz")))
        with patch.object(subprocess, "run", wraps=simulate) as requests:
            run()
        for index in range(1, requests.call_count+1):
            def flaky(args, **opts):
                if calls.call_count == index:
                    raise subprocess.CalledProcessError(1, args, stderr="HTTP 502")
                return simulate(args, **opts)
            with self.subTest(index=index), patch.object(subprocess, "run", side_effect=flaky) as calls:
                run()
                self.assertEqual(calls.call_count, requests.call_count+1)

    def test_502_at_each_request(self):
        for label in (MAC, ANDROID, MLX):
            env["GITHUB_RUN_ID"] = "12"
            self.prepare(label)
            self.drafts, self.writes = [], []
            with patch.object(subprocess, "run", wraps=self.command) as requests:
                self.publish()
            for index, call in enumerate(requests.call_args_list, 1):
                args = call.args[0]
                if "-C" in args:  # local git rev-parse
                    continue
                write_request = "POST" in args or "PATCH" in args
                for after in ([False, True] if write_request else [False]):
                    with self.subTest(label=label, index=index, after=after):
                        self.drafts, self.writes = [], []
                        def flaky(argv, **opts):
                            if calls.call_count != index:
                                return self.command(argv, **opts)
                            # The file of an upload has another name each time.
                            self.assertEqual(*([t for t in call if not t.startswith(env["RUNNER_TEMP"])] for call in (argv, args)))
                            if after:
                                self.command(argv, **opts)
                            raise subprocess.CalledProcessError(1, argv, stderr="HTTP 502")
                        with patch.object(subprocess, "run", side_effect=flaky) as calls:
                            if write_request and not after:
                                with self.assertRaises(rr.common.ReleaseError):
                                    self.publish()
                            else:
                                self.publish()
                        self.assertGreaterEqual(calls.call_count, index)
                        if write_request and not after:
                            old = deepcopy(self.drafts)
                            self.history = {12: [dict(name=kind+" "+label, run_attempt=1, conclusion=outcome)
                                                 for kind, outcome in (("build", "success"), ("publish", "failure"))]}
                            self.live = [dict(self.artifacts[0], created_at=ago(17))]
                            with patch.dict(env):
                                self.assertIn(label, self.look(13))
                                self.workflow_build(label)
                                self.publish()
                            self.assertEqual(self.drafts[:-1], old)
                            self.pack()
                        self.assertEqual([r["tag_name"] for r in self.drafts if not r["draft"]], [label])

    def test_racing_drafts(self):
        def race(args, **opts):
            if "PATCH" in args:
                # The other publisher wins just after our last tag check.
                with patch.dict(env, GITHUB_RUN_ID="13"), patch.object(subprocess, "run", self.command):
                    self.pack()
                    self.publish()
                self.tag = BENCH+" refs/tags/"+MAC
                raise subprocess.CalledProcessError(1, args, stderr="HTTP 422")
            return self.command(args, **opts)
        with patch.object(subprocess, "run", race), self.assertRaisesRegex(rr.common.ReleaseError, "race"):
            self.publish()
        loser, winner = self.drafts
        self.assertTrue(loser["draft"])
        self.assertFalse(winner["draft"])
        self.assertEqual(loser["tag_name"], winner["tag_name"])
        self.assertEqual(Path("summary").read_text().count("Published ["), 1)

    def test_read_back_even_after_success(self):
        def substitute(args, **opts):
            reply = self.command(args, **opts)
            if "PATCH" in args:
                self.drafts[0]["id"] = 42
            return reply
        with patch.object(subprocess, "run", substitute), self.assertRaisesRegex(rr.common.ReleaseError, "race"):
            self.publish()
        self.assertNotIn("Published [", Path("summary").read_text())

    def test_lost_reply_with_other_attempt(self):
        self.stop = 1
        with self.assertRaises(KeyboardInterrupt):
            self.publish()
        old = deepcopy(self.drafts[0])
        env["GITHUB_RUN_ATTEMPT"] = "2"
        self.pack()
        self.first[jobs.api+"releases"] = []  # The old draft also appears late.
        def lose(args, **opts):
            reply = self.command(args, **opts)
            if "POST" in args and args[2] == jobs.api+"releases":
                self.assertNotEqual(old["body"], self.drafts[-1]["body"])
                self.first[jobs.api+"releases"] = [old]
                raise ConnectionResetError()
            return reply
        with patch.object(subprocess, "run", lose):
            self.publish()
        self.assertEqual(old, self.drafts[0])
        self.assertFalse(self.drafts[-1]["draft"])

    def test_final_privacy(self):
        key = "ghp_"+"a"*40
        write(self.notes, self.notes.read_text().replace("torch", "torch "+key, 1))
        self.pack()
        self.refused("github token")
        self.prepare(ANDROID)
        path = self.source.with_name(self.source.name+"-symbols")
        symbols = path/(LLAMA+".symbols.txt")
        write(symbols, symbols.read_text()+key)
        fixture.package(path, self.folder)
        self.write_notes()
        self.pack()
        self.refused("github token")
        self.prepare(MAC)
        binary = self.source/LLAMA
        binary.write_bytes(binary.read_bytes()+key.encode())
        info = read(self.source/rr.INFO)
        info["runners"][LLAMA].update(size_bytes=binary.stat().st_size, sha256=sha(binary))
        save(self.source/rr.INFO, info)
        self.repack()
        self.refused("credential")

    def test_transient_reads(self):
        failed = set()
        def flaky(args, **opts):
            key = tuple(args)
            if key not in failed and "-C" not in args and ("--method" not in args or "GET" in args):
                failed.add(key)
                if "stdout" in opts and args[-1].endswith("/zip"):
                    opts["stdout"].write(b"partial")
                    raise ConnectionResetError()
                if "--method" in args:
                    return subprocess.CompletedProcess(args, 0, '{"id":')
                raise subprocess.CalledProcessError(1, args, stderr="gh: Bad Gateway (HTTP 502)")
            return self.command(args, **opts)
        with patch.object(subprocess, "run", flaky):
            self.publish()
        self.assertFalse(self.drafts[0]["draft"])

    def test_read_limit(self):
        for status in (403, 503):
            failure = subprocess.CalledProcessError(1, [], output=f"HTTP {status}")
            with patch.object(subprocess, "run", side_effect=failure) as call, \
                 self.assertRaises(subprocess.CalledProcessError):
                jobs.pages(jobs.api+"releases")
            self.assertEqual(call.call_count, 1 if status == 403 else 3)

    def test_lost_replies(self):
        def lose(args, **opts):
            count = len(self.writes)
            if count and "--method" in args and "GET" not in args:
                self.assertTrue(self.readback, "write before checking the last change")
            result = self.command(args, **opts)
            if len(self.writes) > count:
                raise OSError("lost reply")
            return result
        with patch.object(subprocess, "run", lose):
            self.publish()
        self.assertEqual([m for m, _ in self.writes], ["POST", "POST", "POST", "PATCH"])
        self.assertFalse(self.drafts[0]["draft"])

    def test_missing_write(self):
        posts = []
        def drop(args, **opts):
            if "POST" in args and args[2] == jobs.api+"releases":
                posts.append(args)
                raise subprocess.CalledProcessError(1, args, output="HTTP 502")
            return self.command(args, **opts)
        with patch.object(subprocess, "run", drop):
            self.refused("Draft")
        self.assertEqual(len(posts), 1)

    def test_lost_creation_across_runs(self):
        def delayed(args, **opts):
            if "--paginate" in args and args[-1].startswith(jobs.api+"releases?"):
                return subprocess.CompletedProcess(args, 0, "[[]]")
            reply = self.command(args, **opts)
            if args[2] == jobs.api+"releases" and "POST" in args:
                raise ConnectionResetError()
            return reply
        with patch.object(subprocess, "run", delayed):
            with self.assertRaisesRegex(rr.common.ReleaseError, "creation unconfirmed"):
                self.publish()
            self.assertEqual(len(self.drafts), 1)
        old = deepcopy(self.drafts[0])
        env["GITHUB_RUN_ID"] = "13"
        self.pack()
        self.publish()
        self.assertEqual(self.drafts[0], old)
        self.assertIn("draft 17", Path("summary").read_text())
        self.assertFalse(self.drafts[1]["draft"])

    def test_release_names(self):
        for label in (MAC, ANDROID, LINUX):
            self.prepare(label)
            self.drafts = []
            self.publish()
            draft, = self.drafts
            self.assertEqual((draft["name"], draft["tag_name"], draft["target_commitish"]), (label, label, BENCH))
            self.assertFalse(draft["prerelease"])
            runtime = read(TOP/"next/lists/runtimes/executorch.json")
            version = re.fullmatch(runtime["releases"]["names"], label)[1]
            platform = "linux-x64" if self.linux else "android-arm64" if self.android else "mac-arm64"
            archive = runtime["programs"][platform]["archive"].format(release=version)
            self.assertIn(archive, [a["name"] for a in draft["assets"]])
            self.refused()

    def test_linux_checks(self):
        self.prepare(LINUX)
        licences = self.source/"THIRD_PARTY_LICENSES.txt"
        whole = licences.read_text()
        for name, text in rr.pack.gcc_licences():
            with self.subTest(name=name):
                write(licences, whole.replace(text, ""))
                self.repack()
                self.refused("Missing licence "+name)
        write(licences, whole)
        self.repack()
        body = self.notes.read_text()
        for word in ("glibc 2.39", "sha256sum -c", "two readable texts"):
            with self.subTest(word=word):
                write(self.notes, body.replace(word, "changed"))
                self.pack()
                self.refused()
        info = read(self.source/rr.INFO)
        for key, value in (("minimum_glibc", "2.37"), ("needed", ["libc.so.6"]), ("cmake_cache", {})):
            with self.subTest(key=key):
                changed = deepcopy(info)
                record = changed if key == "cmake_cache" else changed["runners"][LLAMA]
                record[key] = value
                save(self.source/rr.INFO, changed)
                self.repack()
                self.refused()

    def test_rehashed_mlx(self):
        self.prepare(MLX)
        info = read(self.source/rr.INFO)
        def refused(changed, why):
            save(self.source/rr.INFO, changed)
            fixture.manifest(self.source)
            fixture.package(self.source, self.folder)
            self.write_notes()
            self.pack()
            self.refused(why)
        for path, cache in info["cmake_cache"].items():
            changed = deepcopy(info)
            changed["cmake_cache"][path]["EXECUTORCH_BUILD_XNNPACK"] = "ON"
            refused(changed, "MLX options")
            for key, value in cache.items():
                with self.subTest(path=path, key=key):
                    changed = deepcopy(info)
                    changed["cmake_cache"][path][key] = "ON" if value == "OFF" else "OFF"
                    refused(changed, "MLX options")
        for name in (LLAMA, fixture.MULTI, fixture.SHADERS):
            path = self.source/name
            data = path.read_bytes()
            cases = [(b"MTLB", fixture.SHADERS)]
            if name != fixture.SHADERS:
                changed = deepcopy(info)
                changed["runners"][name]["minimum_macos"] = "27.0"
                refused(changed, "minimum macOS")
                cases = [(data.replace(b"MLXBackend", b"XnnpackBackend"), "backend"),
                         (data.replace(b"MLXBackend", b"NotMLXBackend"), "backend"), (data+b"CoreMLBackend", "backend"),
                         (data+b"XnnpackBackend", "backend"), (data[:44]+struct.pack("<I", 27 << 16)+data[48:], "macOS"),
                         (data[:40]+struct.pack("<I", 2)+data[44:], "macOS"),
                         (data[:35]+b"MLXBackend", "Mach-O")]
            for bad, why in cases:
                with self.subTest(name=name, why=why):
                    path.write_bytes(bad)
                    changed = deepcopy(info)
                    record = changed["metallib"] if name == fixture.SHADERS else changed["runners"][name]
                    record.update(sha256=sha(path), size_bytes=len(bad))
                    refused(changed, why)
            path.write_bytes(data)

    def test_macos_program_type(self):
        path = self.source/fixture.GEMMA
        data = path.read_bytes()
        info = read(self.source/rr.INFO)
        for offset, value in ((12, 6), (32, 0xd)):
            path.write_bytes(data[:offset]+struct.pack("<I", value)+data[offset+4:])
            info["runners"][path.name]["sha256"] = sha(path)
            save(self.source/rr.INFO, info)
            fixture.manifest(self.source)
            fixture.package(self.source, self.folder)
            self.write_notes()
            self.pack()
            self.refused("Mach-O")

    def test_publish_mlx(self):
        self.prepare(MLX)
        runtime = read(TOP/"next/lists/runtimes/executorch.json")
        self.assertIsNone(re.fullmatch(runtime["releases"]["names"], MLX))
        for name, old, new, why in (("THIRD_PARTY_LICENSES.txt", "MLX terms", "", "licence"),
                                    ("THIRD_PARTY_LICENSES.txt", "Filipe RNC Maia", "changed", "cexpf.h"),
                                    ("THIRD_PARTY_LICENSES.txt", "Disclaimer", "", "expm1f.h"),
                                    ("THIRD_PARTY_LICENSES.txt", "Another contributor", "", "example.metal"),
                                    ("THIRD_PARTY_LICENSES.txt", "BSD-2-Clause", "", "other.h"),
                                    ("THIRD_PARTY_LICENSES.txt", "Optional exception", "", "fmt-src"),
                                    ("THIRD_PARTY_LICENSES.txt", "Apple terms", "", "metal_cpp-src"),
                                    (fixture.SHADERS, "data", "edit", "mlx.metallib")):
            path = self.source/name
            text = path.read_text()
            write(path, text.replace(old, new))
            fixture.manifest(self.source)
            fixture.package(self.source, self.folder)
            self.write_notes()
            self.pack()
            self.refused(why)
            write(path, text)
        fixture.manifest(self.source)
        fixture.package(self.source, self.folder)
        self.write_notes()
        self.pack()
        self.publish()
        draft, = self.drafts
        self.assertEqual(draft["tag_name"], MLX)
        self.assertFalse(draft["draft"])
        self.assertIn("two readable texts", draft["body"])
        self.assertNotIn("gemma", draft["body"])

    def test_checked_files(self):
        self.pack(edit="omit")
        self.refused("artifact files")
        for key, value in (("run_id", 11), ("attempt", 2), ("label", ANDROID), ("commit", BENCH), ("head_sha", REV)):
            with self.subTest(key=key):
                self.pack(edit=lambda r: r.update({key: value}))
                self.refused("build record")
        for key, value in (("size", 0), ("sha256", "0"*64)):
            self.pack(edit=lambda r: r["files"]["release.md"].update({key: value}))
            self.refused("build record")
        self.pack(edit=lambda r: r["files"].pop(rr.SOURCES))
        self.refused("build record")

    def test_wrong_or_duplicate_artifact(self):
        entry, = self.artifacts
        self.artifacts = [entry, entry]
        self.refused("Two artifacts")
        for other in (dict(entry, workflow_run=dict(id=12, head_sha=REV, head_branch="main")),
                      dict(entry, workflow_run=dict(id=12, head_sha=BENCH, head_branch="other")),
                      dict(entry, workflow_run=dict(id=11, head_sha=BENCH)), dict(entry, digest=None), dict(entry, digest="sha256:wrong")):
            self.artifacts = [other]
            self.refused()

    def test_missing_package(self):
        entry, = self.artifacts
        for artifacts in ([], [dict(entry, expired=True)], [dict(entry, name=entry["name"].replace(MAC, ANDROID))]):
            self.artifacts = artifacts
            self.publish()
            self.assertFalse(self.writes)
            self.assertIn("No checked package for "+MAC, Path("summary").read_text())

    def test_publisher_rerun_needs_a_build(self):
        env["GITHUB_RUN_ATTEMPT"] = "2"
        self.history[12] = []
        self.refused("start the workflow")
        self.artifacts[0]["name"] = self.artifacts[0]["name"].replace("-1-", "-2-")
        self.refused("build record")
        self.pack()
        self.publish()
        self.assertFalse(self.drafts[0]["draft"])

    def test_rerun_that_got_no_mac_again_is_not_red(self):
        env["GITHUB_RUN_ATTEMPT"] = "2"
        job = dict(name="build "+MAC, conclusion="cancelled", run_attempt=2, steps=[], runner_id=0, runner_name=None)
        for conclusion, ends in (("cancelled", False), ("failure", True)):
            jobs.jobs.cache_clear(), jobs.builds.cache_clear()
            self.history[12] = [dict(job, conclusion=conclusion)]
            with self.subTest(conclusion):
                self.refused("start the workflow") if ends else self.publish()
                self.assertFalse(self.writes)

    def test_slow_lists(self):
        self.first[jobs.api+"actions/runs/12/artifacts"] = dict(artifacts=[])
        self.publish()
        self.assertFalse(self.first)
        self.assertFalse(self.drafts[0]["draft"])

    def test_digest_arrives_late(self):
        self.first[jobs.api+"actions/runs/12/artifacts"] = dict(artifacts=[dict(self.artifacts[0], digest=None)])
        self.publish()
        self.assertFalse(self.drafts[0]["draft"])

    def test_stored_line_endings(self):
        self.notes.write_bytes(self.notes.read_bytes().replace(b"\n", b"\r\n"))
        self.pack()
        self.store = lambda text: text.rstrip("\n").replace("\n", "\r\n")
        self.publish()
        self.assertFalse(self.drafts[0]["draft"])

    def test_more_assets_on_another_page(self):
        def extra(args, **opts):
            reply = self.command(args, **opts)
            if len(self.writes) == 2:
                self.extra_assets = [dict(self.drafts[0]["assets"][0], id=75, name="other")]
            return reply
        with patch.object(subprocess, "run", extra), self.assertRaisesRegex(rr.common.ReleaseError, "Draft"):
            self.publish()
        self.assertTrue(self.drafts[0]["draft"])

    def test_withdrawn_during_upload(self):
        pages = jobs.pages
        def withdrawn(path, key=None):
            return [] if self.writes and path == jobs.upstream+"releases" else pages(path, key)
        with patch.object(jobs, "pages", withdrawn), self.assertRaisesRegex(rr.common.ReleaseError, "stable"):
            self.publish()
        self.assertTrue(self.drafts[0]["draft"])

    def test_publication_reply(self):
        request = jobs.request
        def changed(path, method="GET", **fields):
            reply = request(path, method, **fields)
            if fields.get("draft") is False:
                reply["assets"].pop()
            return reply
        with patch.object(jobs, "request", changed), self.assertRaisesRegex(rr.common.ReleaseError, "Check publication"):
            self.publish()
        self.refused()

    def test_wrong_source_or_destination(self):
        self.branch = "diverged"
        self.refused("off main")
        self.branch, self.upstream = "identical", "d"*40
        self.refused("moved")
        self.upstream, self.tag = REV, BENCH+" refs/tags/"+MAC
        self.refused("already exists")
        self.tag = ""
        self.drafts = [release(MAC, prerelease=True)]
        self.refused()

    def test_partial(self):
        self.prepare(ANDROID, "pass-without-et_gemma4_passes")
        self.publish()
        self.assertFalse(self.writes)
        message = Path("summary").read_text()
        for word in ("et_gemma4_passes", "manual release", "gh run download 12"):
            self.assertIn(word, message)

    def repack(self):
        fixture.manifest(self.source)
        fixture.package(self.source, self.folder)
        self.write_notes()
        self.pack()

    def test_launch_options(self):
        info = read(self.source/rr.INFO)
        for name, flag in ((LLAMA, "prompt_file"), (fixture.GEMMA, "temperature"), (fixture.MULTI, "rest"),
                           ("et_gemma4_passes", "prompt")):
            path = self.source/name
            good = path.read_bytes()
            path.write_bytes(good.replace(flag.encode(), b"X"*len(flag)))
            changed = deepcopy(info)
            changed["runners"][name]["sha256"] = sha(path)
            save(self.source/rr.INFO, changed)
            self.repack()
            with self.subTest(name=name):
                self.refused(flag)
            path.write_bytes(good)
        self.prepare(ANDROID, "pass-option")
        self.refused("prompt_file")

    def test_source_texts(self):
        path = self.source/"THIRD_PARTY_LICENSES.txt"
        original = path.read_text()
        for text, why in ((EXTRA, "extras/NOTICE.md"), ("Middle clause", "llama"),
                          ((TOP/"LICENSE").read_text().strip(), "bench/LICENSE")):
            with self.subTest(why=why):
                write(path, original.replace(text, text[:-1]))
                self.repack()
                self.refused(why)

    def test_source_list_changed(self):
        path = self.folder/rr.SOURCES
        terms = read(path)
        name = self.artifacts[0]["name"]
        del terms["extras/NOTICE.md"]
        save(path, terms)
        self.pack()
        self.artifacts[0]["name"] = name
        self.refused("changed since")
        terms[rr.LLAMA_LICENCE] = fixture.TERMS.splitlines()[0]
        save(path, terms)
        self.pack()
        self.refused("Wrong source licence")

    def test_index_records(self):
        for label in (MAC, ANDROID):
            if label == ANDROID:
                self.prepare(label)
            info = read(self.source/rr.INFO)
            for key, value in (("commit", BENCH), ("sha256", "0"*64), ("bench_commit", REV),
                               (LLAMA+"_sha256", "0"*64), ("observed", fixture.OLD), ("built_at", "invalid")):
                with self.subTest(label=label, key=key):
                    changed = deepcopy(info)
                    changed["runners"][LLAMA][key] = value
                    save(self.source/rr.INFO, changed)
                    self.repack()
                    self.refused()

    def test_runtime_archive(self):
        runtime = read(rr.RUNTIME)
        runtime["programs"]["mac-arm64"]["archive"] = "other-{release}.tar.gz"
        save("runtime.json", runtime)
        with patch.object(rr, "RUNTIME", Path("runtime.json")):
            self.refused("other-"+TAG)

    def test_sum_lines(self):
        for path in (self.assets[1], self.source/rr.SUMS):
            with self.subTest(path=path):
                original = path.read_text()
                write(path, original.replace("  ", " *"))
                if path.name == rr.SUMS:
                    fixture.package(self.source, self.folder)
                self.write_notes()
                self.pack()
                self.refused("SHA256")
                write(path, original)

    def test_note_identity(self):
        original = self.notes.read_text()
        for old, new in ((TAG, "v1.8.0"), ("macos", "ios"), (REV, BENCH), ("XNNPACK", "MLX"),
                         ("ExecuTorch", "Other"), (BENCH, REV)):
            with self.subTest(old=old):
                write(self.notes, original.replace(old, new, 1))
                self.pack()
                self.refused("notes")
        for line in (rr.SOURCE.format(head=REV), "0"*64+"  "+LLAMA):
            write(self.notes, original.replace("\n", "\n"+line+"\n", 1))
            self.pack()
            self.refused("notes")
        self.prepare(MLX)
        write(self.notes, self.notes.read_text().replace("1"*40, REV))
        self.pack()
        self.refused("notes")

    def test_repacked(self):
        self.pack(link=True)
        self.refused("Linked")
        for extra in ("../escape", "release.py"):
            self.pack(extra)
            self.refused("artifact files")
            self.assertFalse((self.base/"escape").exists())
        for name, old, new, why in ((rr.INFO, BENCH, REV, "benchmark"), ("NOTICE.txt", "Copyright", "edited", "NOTICE"),
                                    ("THIRD_PARTY_LICENSES.txt", "Middle clause", "", "llama"),
                                    ("THIRD_PARTY_LICENSES.txt", "ExecuTorch terms", "", "licence LICENSE")):
            p = self.source/name
            text = p.read_text()
            write(p, text.replace(old, new))
            fixture.manifest(self.source)
            fixture.package(self.source, self.folder)
            self.pack()
            self.refused(why)
            write(p, text)

    def test_android_symbols(self):
        self.prepare(ANDROID)
        symbols = self.source.with_name(self.source.name+"-symbols")
        write(symbols/"et_gemma4_passes.symbols.txt", "a different binary")
        fixture.package(symbols, self.folder)
        self.pack()
        self.refused("Wrong symbols for et_gemma4_passes")

    def test_wrong_hashes_and_notes(self):
        write(self.notes, "A phone ran the package")
        self.pack()
        self.refused("notes")
        self.write_notes()
        digest = self.artifacts[0]["name"]
        self.pack()
        self.artifacts[0]["name"] = digest
        self.refused("changed since")
        write(self.assets[1], "0"*64+"  "+self.assets[0].name+"\n")
        self.pack()
        self.refused("Wrong SHA-256")
        write(self.source/"NOTICE.txt", "changed")
        fixture.package(self.source, self.folder)
        self.pack()
        self.refused("Wrong checksum")

    def test_published_snapshot(self):
        self.prepare(ANDROID)
        original = jobs.receive
        def replace(artifact, temp, files):
            data = original(artifact, temp, files)
            for path in files:
                path.write_bytes(b"changed after hashing")
            return data
        with patch.object(jobs, "receive", replace):
            self.publish()
        self.assertFalse(self.drafts[0]["draft"])

    def test_zip_snapshot(self):
        original = zipfile.ZipFile
        def replace(source, *args, **kwargs):
            for path in self.base.glob("*/artifact.zip"):
                path.write_bytes(b"changed after hashing")
            return original(source, *args, **kwargs)
        with patch.object(zipfile, "ZipFile", replace):
            self.publish()
        self.assertFalse(self.drafts[0]["draft"])

    def test_release_during_upload(self):
        def publish_elsewhere(args, **opts):
            result = self.command(args, **opts)
            if "POST" in args and len(self.writes) == len(self.assets)+1:
                self.first[jobs.api+"releases"] = [*self.drafts, release(MAC, prerelease=True)]
            return result
        with patch.object(subprocess, "run", publish_elsewhere), self.assertRaisesRegex(rr.common.ReleaseError, "already exists"):
            self.publish()
        self.assertTrue(self.drafts[0]["draft"])

    def test_tag_during_upload(self):
        def check_tag(label, repo):
            if len(self.writes) == len(self.assets)+1:
                raise rr.common.ReleaseError("another publisher")
        with patch.object(rr, "check_tag", check_tag), self.assertRaisesRegex(rr.common.ReleaseError, "another publisher"):
            self.publish()
        self.assertTrue(self.drafts[0]["draft"])

    def test_tag_made_at_publication(self):
        for tag, why in (("d"*40+" refs/tags/"+MAC, "not at"), (" ", "missing")):
            self.drafts, self.writes, self.tag = [], [], ""
            def made_elsewhere(args, **opts):
                result = self.command(args, **opts)
                if "PATCH" in args:
                    self.tag = tag
                return result
            with self.subTest(why=why), patch.object(subprocess, "run", made_elsewhere), \
                    self.assertRaisesRegex(rr.common.ReleaseError, why):
                self.publish()

    def test_asset_gone_from_last_listing(self):
        pages = jobs.pages
        def listed(path, key=None, filters=""):
            rows = deepcopy(pages(path, key, filters))
            if path == jobs.api+"releases" and len(self.writes) == len(self.assets)+1:
                for row in rows:
                    row["assets"] = row["assets"][1:]
            return rows
        with patch.object(jobs, "pages", listed), self.assertRaisesRegex(rr.common.ReleaseError, "before publication"):
            self.publish()
        self.assertTrue(self.drafts[0]["draft"])

    def test_foreign_or_changed(self):
        def changed(args, **opts):
            result = self.command(args, **opts)
            if len(self.writes) == 2 and "POST" in args:
                draft = self.drafts[0]
                (draft["assets"][0] if asset else draft).update(change)
            return result
        for asset, changes in (
                (False, [dict(author=dict(id=7)), dict(body="somebody's work"), dict(name="edited"), dict(target_commitish=REV)]),
                (True, [dict(uploader=dict(id=7)), dict(name="another"), dict(size=1), dict(digest=None),
                        dict(digest="sha256:"+"0"*64), dict(state="pending")])):
            for change in changes:
                self.drafts, self.writes = [], []
                with self.subTest(change=change), patch.object(subprocess, "run", changed), self.assertRaises(rr.common.ReleaseError):
                    self.publish()
                self.assertTrue(self.drafts[0]["draft"])
                self.assertEqual(len(self.writes), 2)

    def test_rebuild_after_stop(self):
        self.prepare(ANDROID)
        self.stop = 2
        with self.assertRaises(KeyboardInterrupt):
            self.publish()
        old = deepcopy(self.drafts[0])
        env["GITHUB_RUN_ID"] = "13"
        info = rr.read_json(self.source/rr.INFO)
        for program in info["runners"].values():
            program["built_at"] = "2026-12-01T04:05:06Z"
        save(self.source/rr.INFO, info)
        self.repack()
        self.publish()
        self.assertEqual(self.drafts[0], old)
        self.assertFalse(self.drafts[1]["draft"])
        self.assertNotEqual(old["assets"][0]["digest"], self.drafts[1]["assets"][0]["digest"])

    def test_interrupted_upload(self):
        self.stop = 2
        with self.assertRaises(KeyboardInterrupt):
            self.publish()
        asset, = self.drafts[0]["assets"]
        asset.update(state="starter", size=0, digest=None)
        old = deepcopy(self.drafts[0])
        env["GITHUB_RUN_ATTEMPT"] = "2"
        self.pack()
        self.publish()
        self.assertEqual(self.drafts[0], old)
        self.assertFalse(self.drafts[1]["draft"])

    def test_slow_upload(self):
        self.lag = True
        self.publish()
        self.assertFalse(self.drafts[0]["draft"])


if __name__ == "__main__":
    if sys.argv[1:2] == ["fake"]:
        sys.exit(dummy(sys.argv[2], sys.argv[3:]))
    import in_parts
    sys.exit(in_parts.main())

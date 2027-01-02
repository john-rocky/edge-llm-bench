#!/usr/bin/env python3
"""Offline tests for version trigger requests and their approval gate, and for the finder's file they start from
(scripts/release_watch.py --json): its GitHub is a made-up server on 127.0.0.1."""

import contextlib
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import types
from types import SimpleNamespace
from unittest import mock

import mac_program
import pin_bump
import pin_watch
from release_manifest import write_json
import release_watch
import side_build_fetch
import upstream_index
import version_trigger

SCRIPTS = Path(__file__).resolve().parent
TRIGGER = SCRIPTS / "version_trigger.py"
DAY = "2026-12-19"
CPU = "android litert-lm example/cpu short-chat backend=cpu file=cpu.litertlm"
GPU = "android litert-lm example/gpu short-chat backend=gpu engine-build=v0.19.0-pregpu file=gpu.litertlm"
COMMENTED = "android litert-lm example/comment short-chat backend=cpu file=comment.litertlm"
LLAMA = "android llama.cpp example/llama short-chat file=llama.gguf"
ET = ("mac executorch own-export/Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048 short-chat backend=xnnpack "
      "local=1 file=Qwen3-0.6B-ET1.5.1-xnnpack-8da4w-emb8-ctx2048.pte recipe=et1.5.1-xnnpack-8da4w-g128-emb8")
ET_MLX = ("mac executorch own-export/Qwen3-0.6B-ET1.5.1-mlx-4w-emb8-ctx2048 short-chat backend=mlx "
          "local=1 file=Qwen3-0.6B-ET1.5.1-mlx-4w-emb8-ctx2048.pte recipe=et1.5.1-mlx-4w-g128-emb8")
LLAMA_ANCHOR = "android llama.cpp example/anchor short-chat file=anchor.gguf anchor=1"
JOBS = """jobs:
  one:
    steps:
      - run: touch marker && git add marker && git -c user.name=a -c user.email=a@localhost commit -qm marker
      - run: git config --local review.marker 1
      - run: grep -q "beside=v0.21.0" matrices/android.cells
  "two":
    steps:
      - "run": test ! -e marker
      - run: "! git config --local --get review.marker"
      - run: grep -q '"tag": "v0.21.0"' environment.lock.json
"""
LITERT_SUFFIX = " engine-build=v0.21.0 beside=v0.21.0"
GPU_TWIN = GPU.replace("engine-build=v0.19.0-pregpu", "engine-build=v0.21.0-pregpu") + " beside=v0.21.0"
HEADER = ('# beside twins (2026-12-19): each line with beside=v0.21.0 runs the v0.21.0 release '
          'in the same set of runs as the pinned line before it (docs/dashboard-cells-v1.md, '
          '"A newer release beside the pinned row"); the pinned line stays on v0.19.0.')
WORKFLOW = """jobs:
  test:
    steps:
      - run: python -c 'import os; assert os.path.isdir(os.environ["RUNNER_TEMP"])'
      - name: failing step
        run: exit 7
      - run: |
          echo multiline
          python3 -c 'import sys; assert sys.version_info >= (3, 11)'
      - run: |
          echo block
          exit 5
"""


def run(command, cwd, expected=0, env=None):
    result = subprocess.run(command, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors="replace", env=env)
    assert result.returncode == expected, (command, result.returncode, result.stdout)
    return result.stdout


def git(root, *args, expected=0):
    return run(["git", "-C", str(root), *args], root, expected).strip()


def commit(root, message):
    git(root, "add", "-A")
    git(root, "-c", "user.name=version-trigger", "-c", "user.email=version-trigger@localhost", "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


def put(root, file, content):
    path = root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    elif isinstance(content, str):
        path.write_text(content, encoding="utf-8")
    else:
        path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    return path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def tree_state(root):
    """Every directory's mtime and every file's size and mtime under ROOT, .git included. A loose
    object file keeps only its size: git refreshes the mtime of an object that a clone sharing ROOT's
    objects (the scratch checkout) writes again, and nothing else of it changes."""
    state = {}
    for path, _, files in os.walk(root):
        path = Path(path)
        state[str(path.relative_to(root))] = path.stat().st_mtime_ns
        for name in files:
            stat = (path / name).lstat()
            relative = (path / name).relative_to(root)
            state[str(relative)] = (stat.st_size,) if relative.parts[:2] == (".git", "objects") else (
                stat.st_size, stat.st_mtime_ns)
    return state


def settle(root):
    """Give every directory under ROOT one old mtime, so a file made and removed there later still shows."""
    for path, _, _ in os.walk(root):
        os.utime(path, ns=(10**18, 10**18))
    return tree_state(root)


def index_data():
    index = dict(schema=1, latest={}, releases=[])
    for platform, variants in [("android-arm64", ("standard", "pregpu")),
                               ("macos-arm64", ("standard",)), ("ios-arm64", ("standard",))]:
        latest = index["latest"].setdefault(platform, {}).setdefault("v0.21.0", {})
        for variant in variants:
            tag = f"{platform}-v0.21.0-{variant}"
            name = tag + ".tar.gz"
            latest[variant] = dict(tag=tag, archives=[name])
            index["releases"].append(dict(tag=tag, platform=platform, prerelease=False,
                                          engines={"litert-lm": {"version": "v0.21.0"}},
                                          archives=[dict(name=name, sha256="a" * 64, bytes=1)]))
    return index


def build(label):
    """An android/engine-pins.json entry whose file hashes are its label's alone."""
    seed = hashlib.sha256(label.encode()).hexdigest()
    return {"litert_lm_main_sha256": seed, "so_files": {"libexample.so": seed[::-1]}}


def engine_pins(*recorded):
    """An android/engine-pins.json on v0.19.0; the v0.21.0 builds are there once they are RECORDED."""
    gpu = dict(build("v0.21.0-pregpu"), engine_version="v0.21.0", litert_lm_main_ndk_build="90000001")
    return {"android_pins": {"litert-lm": "v0.19.0", "llama.cpp": "b100"},
            "litert-lm": {**{tag: build(tag) for tag in ("v0.19.0", "v0.19.0-pregpu", *recorded)},
                          **({"v0.21.0-pregpu": gpu} if recorded else {})},
            "llama.cpp": {"b100": build("b100"), "b200": build("b200")}}


def fixture(temp):
    root = temp / "repo"
    root.mkdir()
    git(root, "init", "-q")
    lock = {block: dict(tag="v0.19.0", since="2026-10-01") for block in ("mac", "ios", "android")}
    lock["captures"] = {}
    put(root, "environment.lock.json", {"arms": {"litert-lm": lock, "llama.cpp": {"tag": "b100"},
        "executorch": {"tag": "v1.5.1", "mac": {"binaries": {"llama_main": {"sha256": "e" * 64}}}}, "mlx-swift-lm": {"mac": {"tag": "3.33.0", "mlx_swift": "0.33.0"}}}})
    put(root, "android/engine-pins.json", engine_pins())
    put(root, "ios/BenchmarkApp/scripts/bootstrap.sh", 'LITERTLM_TAG="${LITERTLM_TAG:-v0.19.0}"\n')
    put(root, "ops/beside-pins.json", {"executorch": {"v1.6.0": {"mac_llama_main_sha256": "b" * 64}}})
    put(root, "ops/dashboard-v1/schedule.json", {"cells": "matrices/page.cells", "anchors": "matrices/anchors.cells",
        "devices": {"phone": {"platform": "android", "split": [{"cells": "matrices/android.cells"},
                     {"cells": "matrices/llama.cells"}], "extra_cells": [{"cells": "matrices/android.cells"}]},
                    "mac": {"platform": "mac", "parts": [{"tag": "a", "cells": "matrices/mac.cells",
                            "rungs": ["matrices/mac-r1.cells", "matrices/mac-r2.cells"]}]},
                    "iphone": {"platform": "ios", "cells": "matrices/ios.cells"},
                    "lab": {"platform": "ddp", "cells": "matrices/ddp.cells"}}})
    put(root, "matrices/android.cells", ("# original header\r\n" + CPU + "\r\n" + GPU + "\r\n"
        "android litert-lm example/excluded short-chat backend=cpu file=excluded.litertlm exclude=reason\r\n"
        "android litert-lm example/endurance endurance-chat-30m runs=1 backend=cpu file=endurance.litertlm\r\n"
        + COMMENTED + "   # keep this comment").encode())
    put(root, "matrices/llama.cells", LLAMA_ANCHOR + "\n" + LLAMA + "\n" +
        "android llama.cpp example/llamagpu short-chat backend=gpu engine-build=b100-gpu file=gpu.gguf\n")
    put(root, "matrices/mac.cells", "mac litert-lm example/mac short-chat\n" + ET + "\n" + ET_MLX +
        "\nmac mlx-swift example/mlx short-chat\n")
    put(root, "matrices/mac-r1.cells", "mac litert-lm example/mac short-chat\n" + ET + "\n")
    put(root, "matrices/mac-r2.cells", ET_MLX + "\nmac mlx-swift example/mlx short-chat\n")
    put(root, "matrices/ios.cells", "ios litert-lm example/ios short-chat\n")
    put(root, "matrices/page.cells", "# page\n")
    put(root, "matrices/anchors.cells", CPU + " anchor=1\n")
    put(root, "matrices/ddp.cells", CPU + "\n")
    # what the validator holds a phone's rows against: the size limit of the phone, and the size of each file
    put(root, "models/tracked-models.json", {"devices": {"phone": {"platform": "android", "max_file_bytes": 4_000_000_000}}})
    files = {word[5:] for list_ in (root / "matrices").glob("*.cells") for word in list_.read_text().split() if word.startswith("file=")}
    put(root, "scripts/testdata/phone-week.json", {"sizes": {f"example_{name}": 1_000_000_000 for name in sorted(files)}})
    (root / "scripts").mkdir(exist_ok=True)
    for name in ("validate_cells.py", "bench_common.py", "litertlm_npu_mac.py"):
        shutil.copyfile(SCRIPTS / name, root / "scripts" / name)
    put(root, ".github/workflows/data-pipeline.yml", WORKFLOW)
    base = commit(root, "Fixture")
    return root, base


GPU_LIBRARIES = ("libggml-hexagon.so", "libggml-htp-v81.so", "libggml-opencl.so", "libggml-cpu.so", "libllama.so",
                 "libllama-cli-impl.so", "libllama-server-impl.so", "libllama-bench-impl.so")


class GitHub:
    """github.com and api.github.com, made up: `files` {path: bytes}; `faults` {path: "short" (the answer stops halfway),
    "stall" (it stops and the line stays open), "other" (another byte)}; `down`: every request fails; `asked`: what was."""

    def __init__(self, temp):
        self.files, self.faults, self.down, self.asked = {}, {}, False, []
        page = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                path = self.path.partition("?")[0]
                page.asked.append(path)
                data, fault = page.files.get(path), page.faults.get(path)
                if data is None or page.down:
                    self.send_error(503 if page.down else 404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if fault == "other":
                    data = data[:-1] + bytes([data[-1] ^ 1])
                self.wfile.write(data[:len(data) // 2] if fault in ("short", "stall") else data)
                self.wfile.flush()
                if fault == "stall":
                    page.end.wait(30)
                self.close_connection = True

            def log_message(self, *_):
                pass

        self.end = threading.Event()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        here = f"http://127.0.0.1:{self.server.server_port}"
        tools = temp / "github-bin"
        # the programs the tools call, pointed at it: gh asks its api, curl and git find github.com there, and its single files under /raw
        for name, text in (("curl", f"""set -- "${{@/#https:\\/\\/github.com/{here}}}"
set -- "${{@/#https:\\/\\/pypi.org/{here}/pypi.org}}"\nexec {shutil.which('curl')} "${{@/#https:\\/\\/raw.githubusercontent.com/{here}/raw}}"\n"""),
                           ("gh", f"""[ "$1" = api ] && exec {shutil.which('curl')} -fsS "{here}/api/$2"\nexit 1\n""")):
            put(tools, name, "#!/bin/bash\n" + text).chmod(0o755)
        self.env = dict(os.environ, PATH=f"{tools}{os.pathsep}{os.environ.get('PATH', '')}", GIT_CONFIG_COUNT="1",
                        GIT_CONFIG_KEY_0=f"url.{here}/.insteadOf", GIT_CONFIG_VALUE_0="https://github.com/")

    def the_others(self):
        """The runtimes that version_trigger.py does not act on, each at version 9.8.7 in every place release_watch.py asks."""
        for kind, _, name in (place.partition(":") for line in release_watch.others() for place in line.places):
            if kind == "github":
                self.api(f"{name}/releases/latest", {"tag_name": "9.8.7", "published_at": "2026-12-20T00:00:00Z"})
            else:
                self.files[f"/pypi.org/pypi/{name}/json"] = json.dumps(
                    {"releases": {"9.8.7": [{"yanked": False, "upload_time_iso_8601": "2026-12-20T00:00:00Z"}]}}).encode()
        return {line.name: "9.8.7" for line in release_watch.others()}

    def api(self, path, answer):
        self.files[f"/api/repos/{path}"] = json.dumps(answer).encode()

    def llama(self, name, build, commit, assets=(*release_watch.LLAMA_ASSETS, "llama-{tag}-bin-ubuntu-x64.tar.gz",
                                                 "llama-{tag}-bin-win-cpu-x64.zip"), sums=True, without=(), gpu=False):
        """A named release of llama.cpp and the build on its commit, with its Android archive, and with `gpu` its Snapdragon
        archive too -> {file in the plain one: bytes}."""
        repo = "ggml-org/llama.cpp"

        def packed(*files):
            out = io.BytesIO()
            with tarfile.open(fileobj=out, mode="w:gz") as tar:
                for file in files:
                    data = f"{build} {file}\n".encode() * 3000
                    member = tarfile.TarInfo(f"llama-{build}/{file}")
                    member.size, member.mode = len(data), 0o755
                    tar.addfile(member, io.BytesIO(data))
            return out.getvalue()
        tools = [n for n in ("llama-bench", "llama-cli", "llama-server") if n not in without]
        plain = [n for n in (*tools, "libggml-cpu-a.so", "README") if n not in without]
        inside = {n: f"{build} {n}\n".encode() * 3000 for n in plain}
        archives = {f"llama-{build}-bin-android-arm64.tar.gz": packed(*plain),
                    release_watch.LLAMA_SNAPDRAGON.format(tag=build): packed(*(f"bin/{n}" for n in tools), *(
                        f"lib/{n}" for n in GPU_LIBRARIES))}
        names = [n.format(tag=build) for n in (*assets, *([release_watch.LLAMA_SNAPDRAGON] if gpu else []))]
        for file in names:
            data = archives.get(file) or file.encode()
            self.files[f"/{repo}/releases/download/{build}/{file}"] = data
        self.api(f"{repo}/releases/latest", {"tag_name": name, "published_at": "2026-12-16T10:52:54Z"})
        self.api(f"{repo}/commits/{name}", {"sha": commit})
        self.api(f"{repo}/releases/tags/{build}", {"tag_name": build, "assets": [
            {"name": n, "state": "uploaded", "size": len(self.files[f"/{repo}/releases/download/{build}/{n}"]),
             **({"digest": "sha256:" + hashlib.sha256(self.files[f"/{repo}/releases/download/{build}/{n}"]).hexdigest()}
                if sums else {})} for n in names]})
        return inside

    def tags(self, *rows):
        self.files["/ggml-org/llama.cpp/info/refs"] = "".join(f"{sha}\trefs/tags/{tag}\n" for tag, sha in rows).encode()


def finder(temp, case):
    """release_watch.py --json: what it writes, and what it leaves out when a server does not answer."""
    hub, file = GitHub(temp), temp / "newest.json"
    one, two = "1" * 40, "2" * 40

    def find(expected=0, path=file):
        return run([sys.executable, "-B", str(SCRIPTS / "release_watch.py"), "--json", str(path)], temp, expected, hub.env)

    hub.llama("v1.3.0", "b300", one)
    hub.tags(("b299", two), ("b300", one), ("b301", two), ("v1.3.0", one))
    hub.api("pytorch/executorch/releases/latest", {"tag_name": "v1.6.0"})
    hub.api("ml-explore/mlx-swift/releases/latest", {"tag_name": "0.33.1"})
    hub.api("ml-explore/mlx-swift-lm/releases/latest", {"tag_name": "3.33.0"})
    others = hub.the_others()
    assert "llama.cpp: b300 (v1.3.0)" in find()
    archives = {}
    for n in ("llama-b300-xcframework.zip", "llama-b300-bin-android-arm64.tar.gz", "llama-b300-bin-macos-arm64.tar.gz",
              "llama-b300-bin-ubuntu-x64.tar.gz", "llama-b300-bin-win-cpu-x64.zip"):
        data = hub.files[f"/ggml-org/llama.cpp/releases/download/b300/{n}"]
        archives[n] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    assert read(file) == {"releases": {"llama.cpp": {"release": "v1.3.0", "published_at": "2026-12-16T10:52:54Z", "archives": archives}},
                          "llama.cpp": "b300", "executorch": "v1.6.0", "mlx-swift": "0.33.1", "mlx-swift-lm": "3.33.0", **others, "not_read": {}}
    case("the finder writes each runtime's newest named release; llama.cpp's is the build on the same commit, not the newest build")
    hub.tags(("b299", two), ("0" * 3, one), ("b300", "3" * 40), ("b300^{}", one))
    assert "llama.cpp: b300 (v1.3.0)" in find()
    case("a build tag that is an object of its own is read by the commit it points to")

    del hub.files["/api/repos/ml-explore/mlx-swift/releases/latest"]
    hub.api("ml-explore/mlx-swift-lm/releases/latest", {"tag_name": "3.34.0"})
    kept = temp / "newest-before.json"
    os.link(file, kept)
    before = kept.read_bytes()
    said, found = find(expected=1), read(file)
    assert "mlx-swift" not in found and found["mlx-swift-lm"] == "3.34.0" and "404" in found["not_read"]["mlx-swift"], found
    assert "mlx-swift: not read: ml-explore/mlx-swift/releases/latest: gh exit" in said
    case("a runtime whose server does not answer is missing and named, never with the version of an earlier run")
    assert kept.read_bytes() == before and not list(temp.glob(".newest.json*"))
    folder = temp / "a-folder.json"
    folder.mkdir()
    assert "not written" in find(expected=2, path=folder) and not list(temp.glob(".a-folder*"))
    case("the file is written whole or stays as it was")
    hub.down = True
    find(expected=1)
    assert read(file).keys() == {"releases", "not_read"} and set(read(file)["not_read"]) == {
        *release_watch.FOLLOWED, *(line.name for line in release_watch.others())}
    hub.down = False
    case("with no server at all the file names no version")

    hub.tags(("b299", two), ("b301", two))
    assert "llama.cpp: not read: v1.3.0 has no build on its commit yet" in find(expected=1) and "llama.cpp" not in read(file)
    hub.tags(("b300", one))
    hub.llama("v1.3.0", "b300", one, assets=release_watch.LLAMA_ASSETS[:1])
    assert ("llama.cpp: not read: v1.3.0 is b300, whose release page lacks llama-b300-bin-android-arm64.tar.gz, "
            "llama-b300-bin-macos-arm64.tar.gz") in find(expected=1) and "llama.cpp" not in read(file)
    case("a named release of llama.cpp counts once its build is there with its archives")
    hub.api("pytorch/executorch/releases/latest", {"tag_name": "nightly"})
    hub.api("ml-explore/mlx-swift-lm/releases/latest", ["not a release"])
    find(expected=1)
    assert "'nightly', not a version" in read(file)["not_read"]["executorch"]
    assert "names no release" in read(file)["not_read"]["mlx-swift-lm"]
    case("a release that is not called by a version is named, not passed on")
    slow = temp / "slow-bin"
    put(slow, "gh", "#!/bin/bash\nexec sleep 100\n").chmod(0o755)
    t0 = time.monotonic()
    with mock.patch.object(release_watch, "ASK_S", 0.3), mock.patch.dict(
            os.environ, PATH=f"{slow}{os.pathsep}{os.environ.get('PATH', '')}"):
        assert "no answer in 0.3 s" in release_watch.newest()["not_read"]["executorch"] and time.monotonic() - t0 < 50
    case("a server that says nothing is given up after a time")
    hub.llama("v1.3.0", "b300", one)
    pages = [json.loads(hub.files["/api/repos/ggml-org/llama.cpp/releases/tags/b300"])]
    pages[0]["published_at"] = "2026-12-16T09:00:00Z"
    files = {n: hub.files[f"/ggml-org/llama.cpp/releases/download/b300/{n}"] for n in archives}
    archives = {n: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()} for n, data in files.items()}
    hub.llama("v1.3.0", "b299", one)
    pages += [json.loads(hub.files["/api/repos/ggml-org/llama.cpp/releases/tags/b299"]), {"tag_name": "b301", "assets": [], "published_at": "2026-12-16T09:30:00Z"}, {"tag_name": "v1.3.0"}]
    pages[1]["published_at"] = "2026-12-16T08:00:00Z"
    hub.llama("v1.3.0", "b302", one)
    pages.append(json.loads(hub.files["/api/repos/ggml-org/llama.cpp/releases/tags/b302"]))        # it has its files, only its age differs
    for hours, newest in ((25, "b302"), (23, "b300")):
        pages[-1]["published_at"] = f"{datetime.now(timezone.utc) - timedelta(hours=hours):%Y-%m-%dT%H:%M:%SZ}"
        hub.api("ggml-org/llama.cpp/releases", pages)
        with mock.patch.dict(os.environ, hub.env):
            assert release_watch.llama_builds()["newest"] == newest, hours
    more = temp / "with-builds.json"
    ask = [sys.executable, "-B", str(SCRIPTS / "release_watch.py"), "--json", str(more), "--llama-builds"]
    said = run([*ask, "b299", "b298"], temp, 1, hub.env)
    found = read(more)["llama_builds"]
    assert found["newest"] == "b300" and set(found["builds"]) == {"b300", "b299"}, found
    assert found["builds"]["b300"] == {"release": None, "published_at": "2026-12-16T09:00:00Z", "archives": archives}
    assert "404" in found["not_read"]["b298"] and "llama.cpp, b298: not read: " in said
    assert read(file).keys().isdisjoint({"llama_builds"}) and run([*ask, "v1.3.0"], temp, 2, hub.env)
    hub.api("ggml-org/llama.cpp/releases", [{"tag_name": "b301", "assets": [], "published_at": "2026-12-16T09:30:00Z"}])
    run(ask, temp, 1, hub.env)
    assert "newest" not in read(more)["llama_builds"] and "the b301 release page lacks" in read(more)["llama_builds"]["not_read"]["the newest build"]
    case("--llama-builds names the newest build that has its files, neither one of today nor one whose files are still coming, and each build asked for")
    root = temp / "repo"
    result = run([sys.executable, "-B", str(TRIGGER), "scan", "--root", str(root), "--index", str(temp / "nothing.json"),
                  "--upstream", str(file)], temp)
    assert "executorch: not read: its newest release is called 'nightly'" in result
    case("the trigger says why a runtime was not read")


def llama_builds(temp, root, prepare, case):
    """A new llama.cpp release: its Android build is fetched and entered before the lines are planned."""
    hub = GitHub(temp)
    new, file = temp / "llama-repo", temp / "llama-newest.json"
    git(temp, "clone", "-q", str(root), str(new))
    pins = read(new / "android/engine-pins.json")
    pins["llama.cpp"] = {"b100": {"artifact": "llama-b100-bin-android-arm64.tar.gz", "llama_bench_sha256": "1" * 64,
                                  "llama_cli_sha256": "2" * 64, "so_files": {"libggml-cpu-a.so": "3" * 64}}}
    put(new, "android/engine-pins.json", pins)
    commit(new, "llama.cpp b100 as its fetch script enters it")
    before = (new / "android/engine-pins.json").read_bytes()
    inside = hub.llama("v1.3.0", "b300", "1" * 40)
    hub.tags(("b300", "1" * 40))
    archive = "/ggml-org/llama.cpp/releases/download/b300/llama-b300-bin-android-arm64.tar.gz"
    entry = {"artifact": "llama-b300-bin-android-arm64.tar.gz",
             "llama_bench_sha256": hashlib.sha256(inside["llama-bench"]).hexdigest(),
             "llama_cli_sha256": hashlib.sha256(inside["llama-cli"]).hexdigest(),
             "llama_server_sha256": hashlib.sha256(inside["llama-server"]).hexdigest(),
             "so_files": {"libggml-cpu-a.so": hashlib.sha256(inside["libggml-cpu-a.so"]).hexdigest()}}

    def find():
        run([sys.executable, "-B", str(SCRIPTS / "release_watch.py"), "--json", str(file)], temp, 1, hub.env)

    def road(name, expected, target=new, only=("--only", "llama.cpp"), source=temp / "blocked.json", env=hub.env, extra=()):
        out = temp / name
        said = prepare(output=out, source=source, target=target, expected=expected, env=env,
                       extra=("--upstream", file, *only, *extra))
        assert not list((temp / "work").iterdir()) and not list(out.glob(".request-*"))
        return said, out / "llama.cpp-b300"

    find()
    _, folder = road("llama-new", 10)
    req, patch = read(folder / "REQUEST.json"), (folder / "beside.patch").read_text()
    assert req["beside"]["twins"] == 1 and "+" + LLAMA + " engine-build=b300 beside=b300" in patch
    after = temp / "llama-applied"
    git(temp, "clone", "-q", str(new), str(after))
    git(after, "apply", "--index", str(folder / "beside.patch"))
    text = (after / "android/engine-pins.json").read_text()
    got = json.loads(text)
    assert got["llama.cpp"].pop("b300") == entry and got == pins and text.endswith("}\n")
    assert [ln for ln in patch.splitlines() if ln.startswith("-") and not ln.startswith("---")] in ([], ["-    }"]), patch
    case("a new llama.cpp release gets its build entered and its lines queued by one run; every entry before it stays")
    said = (folder / "SUMMARY.md").read_text()
    assert "Found b300 (v1.3.0), newer than the pinned b100." in said
    assert f"its android build: {entry['artifact']}, fetched from the project's release page, sha-256 " in said.lower()
    assert hashlib.sha256(hub.files[archive]).hexdigest() in said
    assert said.endswith(" --checkout DIR --part beside (now).\n"), said
    case("the request names the release and the archive its build comes from")
    hub.asked.clear()
    commit(after, "The lines are on main")
    said, _ = road("llama-queued", version_trigger.NOTHING_TO_RUN, target=after)
    assert archive not in hub.asked and said.strip().splitlines()[-1] == (
        "nothing to run: llama.cpp b300: no request: 0 of 4 lines can run it beside the pin: 1 session anchor line; "
        "1 already queued; 1 already a beside line; 1 runs a side build (b100-gpu)"), (said, hub.asked)
    case("a build that is entered already is not fetched again")

    for fault, words in (("other", "its SHA-256 is not"), ("short", "exit 18"), ("stall", "exit 28"), ("gone", "404")):
        hub.faults = {archive: fault}
        data = hub.files[archive]
        if fault == "gone":
            del hub.files[archive]
        t0 = time.monotonic()       # LLAMA_STALL_S only where the line does stall: a busy computer is silent for a second too
        said, folder = road(f"llama-{fault}", 2, only=(), source=temp / "index.json",
                            env=dict(hub.env, LLAMA_STALL_S="1") if fault == "stall" else hub.env)
        last = said.strip().splitlines()
        failed = [ln for ln in last if ln.startswith("failed: ")]
        assert len(failed) == 1 and failed[0].startswith(
            "failed: llama.cpp b300: no request, the next run tries again: fetch_llama_android.sh exit"), said
        assert words in failed[0] and not folder.exists() and time.monotonic() - t0 < 200, (fault, said)
        assert read(folder.parent / "litert-lm-v0.21.0/REQUEST.json")["beside"]["twins"] == 3
        hub.files[archive], hub.faults = data, {}
        road(f"llama-{fault}", 10, only=())
        assert read(folder / "REQUEST.json")["beside"]["twins"] == 1
    case("a download that is damaged, cut, stuck or not there: no request, one line, LiteRT-LM's goes on, and the next run has it")
    # the text tasks run llama-server: a build without it is left out, by name, and stops nobody else's
    whole = dict(hub.files)
    hub.llama("v1.3.0", "b300", "1" * 40, without=("llama-server",))
    find()
    said, folder = road("llama-no-server", 2, only=(), source=temp / "index.json")
    failed = [ln for ln in said.strip().splitlines() if ln.startswith("failed: ")]
    assert len(failed) == 1 and failed[0].startswith("failed: llama.cpp b300: no request") and \
        "llama-b300-bin-android-arm64.tar.gz holds no llama-server" in failed[0], said
    assert not folder.exists() and read(folder.parent / "litert-lm-v0.21.0/REQUEST.json")["beside"]["twins"] == 3
    hub.files.clear()
    hub.files.update(whole)
    find()
    case("a release without llama-server: no request, one line that names what is missing, LiteRT-LM's goes on")
    assert (new / "android/engine-pins.json").read_bytes() == before and git(new, "status", "--porcelain") == ""
    said, folder = road("llama-dry", version_trigger.NOTHING_TO_RUN, extra=("--no-download",))
    assert "1 no side build b300 in android/engine-pins.json" in said and not folder.exists()
    case("a dry run downloads nothing and writes no request")


def stopped_runs(temp, root, prepare, case):
    """A run that is told to end, and one that is killed, while the release's archive comes: what stays, and who removes it."""
    hub = GitHub(temp)
    new, file, work = temp / "stopped-repo", temp / "stopped-newest.json", temp / "stopped-work"
    git(temp, "clone", "-q", str(root), str(new))
    pins = read(new / "android/engine-pins.json")
    pins["llama.cpp"] = {"b100": {"artifact": "llama-b100-bin-android-arm64.tar.gz", "llama_bench_sha256": "1" * 64,
                                  "llama_cli_sha256": "2" * 64, "so_files": {"libggml-cpu-a.so": "3" * 64}}}
    put(new, "android/engine-pins.json", pins)
    commit(new, "b100")
    hub.llama("v1.3.0", "b300", "1" * 40)
    hub.tags(("b300", "1" * 40))
    archive = "/ggml-org/llama.cpp/releases/download/b300/llama-b300-bin-android-arm64.tar.gz"
    run([sys.executable, "-B", str(SCRIPTS / "release_watch.py"), "--json", str(file)], temp, 1, hub.env)
    out = temp / "stopped"
    opts = ["run", "--root", new, "--index", temp / "blocked.json", "--out", out, "--date", DAY, "--no-checks",
            "--upstream", file, "--only", "llama.cpp", "--work", work]

    def processes():
        listed = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout.splitlines()
        return [ln for ln in listed if f":{hub.server.server_port}/ggml-org" in ln]

    def until(what, seconds=200):
        end = time.monotonic() + seconds
        while not what() and time.monotonic() < end:
            time.sleep(0.1)
        return what()
    hub.faults = {archive: "stall"}
    others = [put(work, "version-trigger-other/file", "not ours").parent, work / "version-trigger-live"]
    others[1].mkdir()
    live = version_trigger.own(others[1])
    left = {}
    for number in (signal.SIGTERM, signal.SIGKILL):
        hub.asked.clear()
        child = subprocess.Popen([sys.executable, "-B", str(TRIGGER), *map(str, opts)], cwd=temp, env=hub.env, text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        assert until(lambda: archive in hub.asked and processes())
        child.send_signal(number)
        said = child.communicate(timeout=200)[0]
        gone = until(lambda: not processes(), 100)
        left[number] = (child.returncode, said, gone, sorted(set(work.iterdir()) - set(others)), list(out.glob(".request-*")))
    code, said, gone, folders, staging = left[signal.SIGTERM]
    assert (code, gone, folders, staging) == (2, True, [], []) and [ln for ln in said.splitlines() if ln.startswith("failed: ")] == [
        "failed: the run was ended by a signal (SIGTERM): no request, the next run tries again"], left
    case("a run that is told to end says so in one line, and leaves no folder and no download")
    code, _, gone, folders, staging = left[signal.SIGKILL]
    assert code == -signal.SIGKILL and gone and len(folders) == len(staging) == 1, left
    case("the download of a run that is killed ends with it")
    hub.faults = {}
    said = run([sys.executable, "-B", str(TRIGGER), *map(str, opts)], temp, 10, hub.env)
    assert f"removed what a stopped run left: {folders[0]}" in said and not staging[0].exists()
    assert sorted(work.iterdir()) == sorted(others) and (out / "llama.cpp-b300/REQUEST.json").is_file()
    live.close()
    case("the next run removes what a killed one left, its unfinished request too, and touches no live run's folder and no other's")
    shutil.rmtree(out)
    known = read(file)
    del known["releases"]["llama.cpp"]["archives"][archive.rpartition("/")[2]]
    for name, data in (("no-sum", known), ("by-hand", {"llama.cpp": "b300"})):
        put(temp, f"{name}.json", data)
        hub.asked.clear()
        said = run([sys.executable, "-B", str(TRIGGER), *map(str, opts), "--upstream", str(temp / f"{name}.json")], temp, 2, hub.env)
        assert "failed: llama.cpp b300: no request, the next run tries again: the upstream file names no SHA-256 for" in said, said
        assert archive not in hub.asked and not (out / "llama.cpp-b300").exists()
    case("a build whose SHA-256 nobody states is not entered: no download, no request, one line")


STARTER = b"""    parser.add_argument("--hex-oppoll", default=None, help="x")
    set_env("GGML_HEXAGON_OPPOLL", args.hex_oppoll)
            cmd_args += ["-t", "5"]
"""     # what the tools read in a release's scripts/snapdragon/run.py


def size_of(root, name):
    """The size of the made-up model file NAME, which the validator asks of a file on a phone."""
    path = root / "scripts/testdata/phone-week.json"
    sizes = read(path)
    sizes["sizes"][f"example_{name}"] = 1_000_000_000
    put(root, "scripts/testdata/phone-week.json", sizes)


def llama_gpu(temp, root, prepare, case):
    """llama.cpp's GPU lines of a Snapdragon phone: the release's own GPU build beside the one the line names."""
    hub = GitHub(temp)
    new, file = temp / "gpu-repo", temp / "gpu-newest.json"
    git(temp, "clone", "-q", str(root), str(new))
    old = {"engine_version": "b90-snapdragon", "artifact": "llama-b90-bin-android-arm64-snapdragon.tar.gz",
           "llama_bench_sha256": "1" * 64, "llama_cli_sha256": "2" * 64, "so_files": {n: "3" * 64 for n in GPU_LIBRARIES}}
    pins = read(new / "android/engine-pins.json")
    pins["llama.cpp"] = {"b100": {"artifact": "llama-b100-bin-android-arm64.tar.gz", "llama_bench_sha256": "1" * 64,
                                  "llama_cli_sha256": "2" * 64, "so_files": {"libggml-cpu-a.so": "3" * 64}}, "b90-snapdragon": old}
    put(new, "android/engine-pins.json", pins)
    row = "android llama.cpp example/{} short-chat {}file=g.gguf"
    gpu = [row.format(m, f"backend=gpu engine-build={b}-snapdragon ") for m, b in (("g1", "b90"), ("g2", "b300"), ("g3", "b400"), ("g4", "b90"))]
    npu, cpu = row.format("n1", "backend=npu engine-build=b90-snapdragon "), row.format("c1", "")
    put(new, "matrices/snapdragon-gpu.cells", "\n".join([LLAMA_ANCHOR, *gpu, npu, cpu]) + "\n")
    put(new, "matrices/not-in-a-week.cells", gpu[0] + "\n")
    schedule = read(new / "ops/dashboard-v1/schedule.json")
    schedule["devices"]["phone"]["extra_cells"].append({"cells": "matrices/snapdragon-gpu.cells", "tag": "gpu"})
    schedule["devices"]["phone"]["gpu_lines"] = ["example/g1", "example/g2", "example/g3"]
    put(new, "ops/dashboard-v1/schedule.json", schedule)
    size_of(new, "g.gguf")
    starter = "/raw/ggml-org/llama.cpp/b300/scripts/snapdragon/run.py"
    hub.files[starter] = STARTER
    commit(new, "A phone with GPU lines")
    page, archive = "/ggml-org/llama.cpp/releases/download/b300/", release_watch.LLAMA_SNAPDRAGON.format(tag="b300")
    hub.tags(("b300", "1" * 40))

    def road(name, expected=10, target=new):
        hub.asked.clear()
        run([sys.executable, "-B", str(SCRIPTS / "release_watch.py"), "--json", str(file)], temp, 1, hub.env)
        said = prepare(output=temp / name, source=temp / "blocked.json", target=target, expected=expected, env=hub.env,
                       extra=("--upstream", file, "--only", "llama.cpp"))
        folder = temp / name / "llama.cpp-b300"
        return said, read(folder / "REQUEST.json") if folder.exists() else None, folder

    hub.llama("v1.3.0", "b300", "1" * 40, gpu=True)
    assert archive not in [n.format(tag="b300") for n in release_watch.LLAMA_ASSETS]
    _, req, folder = road("gpu-new")
    after = temp / "gpu-applied"
    git(temp, "clone", "-q", str(new), str(after))
    git(after, "apply", "--index", str(folder / "beside.patch"))
    lines = [ln for ln in (after / "matrices/snapdragon-gpu.cells").read_text().splitlines() if not ln.startswith("#")]
    twin = row.format("g1", "backend=gpu ").replace("file=g.gguf", "file=g.gguf engine-build=b300-snapdragon beside=b300")
    got = [sorted(ln.split()) for ln in lines]
    assert got == [sorted(ln.split()) for ln in (LLAMA_ANCHOR, gpu[0], twin, *gpu[1:], npu, cpu)], lines
    assert "beside=" not in (after / "matrices/not-in-a-week.cells").read_text() and req["beside"]["validator"]["rc"] == 0
    why = req["platforms"]["android"]["reasons"]
    assert why["runs b300-snapdragon already"] == why["runs b400-snapdragon already"] == why["runs a side build (b90-snapdragon)"] == 1
    assert why["a line that gets the new release with the pin move"] == 1, why
    assert why["no phone has this model in its gpu_lines"] == 1, why
    case("a llama.cpp GPU line gets the new release's GPU build beside its own, in any list of a phone's week, when the phone's "
         "schedule names its model; another model's, an NPU line, a CPU "
         "line of that list and a line that runs the release already get none")
    entered = read(after / "android/engine-pins.json")["llama.cpp"]
    sums = {n: hashlib.sha256(f"b300 {n}\n".encode() * 3000).hexdigest() for n in ("bin/llama-bench", "bin/llama-cli", "bin/llama-server", *(
        f"lib/{n}" for n in GPU_LIBRARIES))}
    assert entered["b300-snapdragon"] == {
        "engine_version": "b300-snapdragon", "artifact": archive, "llama_bench_sha256": sums["bin/llama-bench"],
        "llama_cli_sha256": sums["bin/llama-cli"], "llama_server_sha256": sums["bin/llama-server"],
        "script_settings": {"threads": 5, "GGML_HEXAGON_OPPOLL": None}, "so_files": {n: sums[f"lib/{n}"] for n in GPU_LIBRARIES}}
    assert "b300" in entered and {k: v for k, v in entered.items() if not k.startswith("b300")} == pins["llama.cpp"]
    digest = hashlib.sha256(hub.files[page + archive]).hexdigest()
    assert f"{archive}, fetched from the project's release page, SHA-256 {digest} as GitHub states it" in req["android_build"]
    assert req["beside"]["phones"]["phone"]["builds"] == ["b300", "b300-snapdragon"]
    case("the GPU build is entered as the CPU one is: fetched, compared by its SHA-256, one entry more, and the evening step sends both")
    hub.files[starter] = STARTER.replace(b'"-t"', b'"--threads"')
    _, req, folder = road("gpu-start-unknown")
    assert "does not say in the known form how it starts the tools: the GPU lines wait" in req["android_build"], req["android_build"]
    assert req["beside"]["twins"] == 1 and "b300-snapdragon" not in (folder / "beside.patch").read_text(), req["beside"]
    hub.files[starter] = STARTER
    case("a release that does not say how it starts the GPU's tools: its GPU build is not entered, the CPU lines come")
    hub.faults = {page + archive: "other"}
    said, req, _ = road("gpu-damaged", 2)
    assert req is None and "its SHA-256 is not" in said
    hub.faults = {}
    case("a damaged GPU archive: no request, one line, the next run tries again")
    hub.llama("v1.3.0", "b300", "1" * 40)
    said, req, _ = road("gpu-none")
    why = req["platforms"]["android"]["reasons"]
    assert req["beside"]["twins"] == 1 and why["no side build b300-snapdragon in android/engine-pins.json"] == 2, why
    assert f"has no {archive} with a SHA-256" in req["android_build"] and req["beside"]["phones"]["phone"]["builds"] == ["b300"]
    case("a release without a GPU archive brings the CPU lines alone, and the request says so")
    hub.llama("v1.3.0", "b300", "1" * 40, gpu=True)
    phone = schedule["devices"]["phone"]
    whole = json.dumps(phone)
    for n, (words, change) in enumerate((("no list with a GPU line", lambda: phone["extra_cells"].pop()), ("no model named", lambda: phone.pop("gpu_lines")),
                                         ("a model without a line", lambda: phone.update(gpu_lines=["example/g5"])))):
        phone.clear()
        phone.update(json.loads(whole))
        change()
        put(new, "ops/dashboard-v1/schedule.json", schedule)
        commit(new, words)
        _, req, _ = road(f"gpu-unused-{n}")
        assert page + archive not in hub.asked and "snapdragon" not in req["android_build"] and req["beside"]["twins"] == 1, words
    case("the GPU archive is not fetched when no phone would run it: no such line in its week, or none that its schedule lets in")
    phone.clear()
    phone.update(json.loads(whole))
    schedule["devices"]["phone2"] = {**json.loads(whole), "gpu_lines": ["example/g2"]}
    put(new, "ops/dashboard-v1/schedule.json", schedule)
    commit(new, "Two phones, one of them with that model")
    _, req, folder = road("gpu-two-phones")
    added = [ln[1:].split() for ln in (folder / "beside.patch").read_text().splitlines() if ln.startswith("+android llama.cpp example/g")]
    assert [sorted(ln) for ln in added] == [sorted([*twin.split(), f"exclude-on=phone2:{version_trigger.NOT_NAMED}"])], added
    assert [req["beside"]["phones"][key]["builds"] for key in ("phone", "phone2")] == [["b300", "b300-snapdragon"], ["b300"]], req["beside"]["phones"]
    case("two phones run the list and one names the model: the line is for that phone, and only it gets the GPU build")


def llama_cpu_files(temp, root, prepare, case):
    """llama.cpp's CPU lines on two phones, one of which runs the Snapdragon file by its setting: the line beside runs the same kind."""
    hub = GitHub(temp)
    new, file = temp / "kinds-repo", temp / "kinds-newest.json"
    git(temp, "clone", "-q", str(root), str(new))
    plain = {"artifact": "llama-b100-bin-android-arm64.tar.gz", "llama_bench_sha256": "1" * 64, "llama_cli_sha256": "2" * 64,
             "so_files": {"libggml-cpu-a.so": "3" * 64}}
    linked = {n: {"engine_version": n, "artifact": f"llama-{n[:-11]}-bin-android-arm64-snapdragon.tar.gz", "llama_bench_sha256": sha * 64,
                  "llama_cli_sha256": sha * 64, "so_files": dict.fromkeys(GPU_LIBRARIES, sha * 64)}
              for n, sha in (("b100-snapdragon", "4"), ("b90-snapdragon", "5"))}
    pins = read(new / "android/engine-pins.json")
    pins["llama.cpp"] = {"b100": plain, **linked}
    put(new, "android/engine-pins.json", pins)
    row = "android llama.cpp example/{} short-chat {}file=c.gguf"
    snap = lambda model, tag="b100": row.format(model, f"engine-build={tag}-snapdragon ")       # noqa: E731
    both, own, counts = "matrices/llama.cells", "matrices/own.cells", "matrices/dashboard-native-v1-android-one-phone.cells"
    put(new, both, "\n".join([LLAMA_ANCHOR, row.format("c1", ""), row.format("c2", "") + " exclude-on=linked:no-memory", snap("c3", "b90"),
                              row.format("c4", "engine-build=b100 ")]) + "\n")
    put(new, own, "\n".join([row.format("c1", ""), snap("c5")]) + "\n")
    put(new, counts, row.format("n1", "").replace("short-chat", "native-benchmark-1024x256") + "\n")
    schedule = read(new / "ops/dashboard-v1/schedule.json")
    schedule["devices"]["phone"].update(identifier="A phone without a setting", split=[{"cells": both}], extra_cells=[])
    schedule["devices"]["linked"] = dict(schedule["devices"]["phone"], identifier="SM-S942Q", split=[{"cells": both}, {"cells": own}],
                                         extra_cells=[{"cells": counts, "tag": "own"}])
    put(new, "ops/dashboard-v1/schedule.json", schedule)
    page, archive = "/ggml-org/llama.cpp/releases/download/b300/", release_watch.LLAMA_SNAPDRAGON.format(tag="b300")
    hub.files["/raw/ggml-org/llama.cpp/b300/scripts/snapdragon/run.py"] = b"another form\n"
    size_of(new, "c.gguf")
    commit(new, "Two phones, one on the Snapdragon file")
    hub.tags(("b300", "1" * 40))

    def road(name, *on):
        hub.asked.clear()
        run([sys.executable, "-B", str(SCRIPTS / "release_watch.py"), "--json", str(file)], temp, 1, hub.env)
        prepare(output=temp / name, source=temp / "blocked.json", target=new, expected=10, env=hub.env,
                extra=("--upstream", file, "--only", "llama.cpp", *(word for phone in on for word in ("--on", f"android:{phone}"))))
        folder = temp / name / "llama.cpp-b300"
        added, at = {}, None
        for line in (folder / "beside.patch").read_text().splitlines():
            at = line[6:] if line.startswith("+++ b/") else at
            if line.startswith("+android llama.cpp "):
                words = line.split()
                added.setdefault(at, {})[words[2].removeprefix("example/")] = sorted(w for w in words[4:] if w != "file=c.gguf")
        req = read(folder / "REQUEST.json")
        assert req["beside"]["validator"]["rc"] == 0, req["beside"]["validator"]
        return added, req, {key: phone["builds"] for key, phone in req["beside"]["phones"].items()}
    said = lambda kind="", out="": sorted([f"engine-build=b300{kind}", "beside=b300", *(["exclude-on=" + out] if out else [])])     # noqa: E731
    without = f"linked:{version_trigger.NO_FILE}"

    hub.llama("v1.3.0", "b300", "1" * 40, gpu=True)
    added, req, builds = road("kinds")
    assert added == {both: {"c1": said(), "c2": said(out="linked:no-memory"), "c4": said(out=without)},
                     own: {"c1": said(), "c5": said("-snapdragon")}, counts: {"n1": said()}}, added
    assert req["platforms"]["android"]["reasons"]["runs a side build (b90-snapdragon)"] == 1, req["platforms"]
    case("a llama.cpp CPU line names the new release, whatever file the phones run; a line that names the pinned release's Snapdragon file "
         "gets the new one's; one that names the plain file has none on a phone whose setting would run the other file beside it")
    assert builds == {"phone": ["b300"], "linked": ["b300-snapdragon"]}, builds
    assert "script_settings" not in read(new / "android/engine-pins.json")["llama.cpp"]["b100-snapdragon"], "the fixture's builds name none"
    assert "llama-b300-bin-android-arm64-snapdragon.tar.gz, fetched" in req["android_build"], req["android_build"]
    case("each phone gets the file of the release that its setting names, and a CPU line does not wait for the way the GPU's tools are started")
    added, req, builds = road("kinds-one", "linked")
    asked = [path.rpartition("/")[2] for path in hub.asked if path.startswith(page)]
    assert archive in asked and "llama-b300-bin-android-arm64.tar.gz" not in asked and builds == {"linked": ["b300-snapdragon"]}, (asked, builds)
    assert added[both]["c1"] == added[own]["c1"] == said(out=f"phone:{version_trigger.NOT_NAMED}"), added
    case("a request for the phone on the Snapdragon file downloads that archive alone")
    hub.llama("v1.3.0", "b300", "1" * 40)
    added, req, builds = road("kinds-none")
    assert added == {both: {"c1": said(out=without), "c2": said(out="linked:no-memory"), "c4": said(out=without)}}, added
    assert builds == {"phone": ["b300"]} and "the lines on that file wait for it" in req["android_build"], (builds, req["android_build"])
    assert req["platforms"]["android"]["reasons"]["no side build b300-snapdragon in android/engine-pins.json"] == 3, req["platforms"]
    assert req["platforms"]["android"]["without_file"] == {"linked": "b300-snapdragon"}, req["platforms"]
    assert "linked gets no line that runs b300-snapdragon" in (temp / "kinds-none/llama.cpp-b300/SUMMARY.md").read_text()
    case("a release without the Snapdragon archive runs beside on the other phone alone; the line and the request say which phone they leave out")
    git(new, "apply", str(temp / "kinds-none/llama.cpp-b300/beside.patch"))
    commit(new, "The lines of the first request")
    lines = (new / both).read_text().splitlines()
    hub.llama("v1.3.0", "b300", "1" * 40, gpu=True)
    added, req, builds = road("kinds-late", "linked")
    assert added == {both: {"c1": said()}, own: {"c1": said(), "c5": said("-snapdragon")}, counts: {"n1": said()}}, added
    assert builds == {"linked": ["b300-snapdragon"]} and "without_file" not in req["platforms"]["android"], (builds, req["platforms"])
    git(new, "apply", str(temp / "kinds-late/llama.cpp-b300/beside.patch"))
    now = (new / both).read_text().splitlines()
    assert [(a, b) for a, b in zip(lines, now) if a != b] == [(ln, ln.replace(f" exclude-on={without}", "")) for ln in lines if without in ln][:1] and len(now) == len(lines), now
    git(new, "checkout", "-q", "--", ".")
    case("once the release has the file, a request for that phone alone takes it into the line that is there and adds the lines it had none of")

    kinds = lambda phone, **opts: version_trigger.phone_builds("llama.cpp", {k.replace("_", "-"): v for k, v in opts.items()}, phone, "b300", "b100")    # noqa: E731
    assert kinds("SM-S942Q") == ("b100-snapdragon", "b300-snapdragon") and kinds("A phone without a setting") == ("b100", "b300")
    with mock.patch.dict(sys.modules["phone_settings"].LLAMA_CPU, {"Pixel 11 Pro": {"file": "snapdragon", "ubatch": None}, "SM-S942Q": {"file": "", "ubatch": 60}}):
        assert kinds("Pixel 11 Pro") == ("b100-snapdragon", "b300-snapdragon") and kinds("SM-S942Q") == ("b100", "b300")
        assert kinds("Pixel 11 Pro", ubatch="60") == ("b100", "b300") == kinds(None)
    case("the setting alone decides: another phone gets the Snapdragon file, and a line with ubatch= keeps the plain one")
    pins["llama.cpp"]["b300-snapdragon"] = dict(linked["b100-snapdragon"], engine_version="b300-snapdragon", script_settings={},
                                                so_files=dict.fromkeys(GPU_LIBRARIES, "6" * 64))
    for backend in ({"backend": "gpu"}, {}):
        for version in ("b300", "b300-snapdragon"):
            opts = {**backend, "engine-build": "b100-snapdragon", "file": "c.gguf"}
            got = version_trigger.twin_options("android", "llama.cpp", "example/c2", "short-chat", opts, version, pins, None, None)
            assert got == ({"engine-build": "b300-snapdragon", "beside": version}, None), (opts, version, got)
            assert "b300-snapdragon" in version_trigger.beside_builds("llama.cpp", opts.get("backend"), version)
    case("a release asked for by the name of its Snapdragon build is that build, not one with the ending twice")


def checked_upstream(temp, case):
    """upstream_index.py: a release of llama.cpp enters releases/index.json with what was checked of each archive."""
    hub, root, found = GitHub(temp), temp / "upstream-root", temp / "upstream-found.json"
    page = "/ggml-org/llama.cpp/releases/download/b300"
    names = {p: n.format(tag="b300") for p, n in release_watch.LLAMA_ARCHIVES.items()}
    inside = {name: hashlib.sha256(data).hexdigest() for name, data in hub.llama("v1.3.0", "b300", "1" * 40).items()}
    hub.tags(("b300", "1" * 40))
    index, columns = root / "releases/index.json", ("platform", "timestamp", "runtime", "engine_version", "engine_stamped",
                                                    "decode_tps", "device", "text_check", "engine_artifact")

    def tree(rows, entered="b300", **entry):
        files = {"artifact": names["android-arm64"], "llama_bench_sha256": inside["llama-bench"],
                 "llama_cli_sha256": inside["llama-cli"], "so_files": {"libggml-cpu-a.so": inside["libggml-cpu-a.so"]}}
        put(root, "android/engine-pins.json", {"llama.cpp": {entered: {**files, **entry}}})
        put(root, "windows/engine-pins.json", {"llama.cpp": {"b300-win-vulkan-x64": {"sha256": "1" * 64}, "b300-win-cpu-x64": {
            "sha256": hashlib.sha256(hub.files[f"{page}/{names['windows-x64']}"]).hexdigest()}}})
        put(root, "ops/dashboard-v1/schedule.json", {"devices": {"s26": {"identifier": "SM-1", "display": "Galaxy S26"}}})
        put(root, "results/summary/device-runs.csv", "\n".join(",".join(row) for row in (columns, *rows)) + "\n")

    def record(platform="android", day="2026-12-20", version="b300", tps="9", device="SM-1", text="PASS:screen", stamped=None):
        return platform, f"{day}T01:00:00Z", "llama.cpp", version, stamped or version, tps, device, text, names["macos-arm64"]

    def add(expected):
        hub.asked.clear()
        out = io.StringIO()
        with mock.patch.object(upstream_index, "DOWNLOAD", f"http://127.0.0.1:{hub.server.server_port}{page.rpartition('/')[0]}"), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = upstream_index.main(["add", "--from", str(found), "--index", str(index), "--root", str(root), "--date", DAY])
        assert code == expected, (code, out.getvalue())
        assert not list(index.parent.glob(".index*"))
        return out.getvalue(), [path.rpartition("/")[2] for path in hub.asked]

    run([sys.executable, "-B", str(SCRIPTS / "release_watch.py"), "--json", str(found)], temp, 1, hub.env)
    index.parent.mkdir(parents=True)
    write_json(index, index_data())
    before = index.read_text()
    tree([record(day="2026-12-18"), record(day="2026-12-20"), record(device="Pixel 8a"), record("mac", device="Mac16,9"),
          record("windows", version="b300-win-cpu-x64", device="PC")])
    said, asked = add(10)
    got = read(index)
    entry = got["upstream_releases"]["llama.cpp"]["b300"]
    assert got["upstream"] == {"llama.cpp": "b300"}
    of = {a["platform"]: a for a in entry["archives"]}
    assert (entry["release"], entry["published"], entry["checked"]) == ("v1.3.0", "2026-12-16", DAY)
    for platform, name in names.items():
        data = hub.files[f"{page}/{name}"]
        assert (of[platform]["name"], of[platform]["bytes"], of[platform]["sha256"]) == (name, len(data), hashlib.sha256(data).hexdigest())
    assert sorted(asked) == sorted(names.values()) and upstream_index.problems(got) == []
    assert upstream_index.more_than_added(json.loads(before), got) is None
    case("a llama.cpp release enters the index: release, build, days, and one archive a platform, each downloaded and summed here")
    assert of["android-arm64"]["checked"] == "ran" and of["android-arm64"]["ran_on"] == [
        {"device": "Galaxy S26", "date": "2026-12-18"}, {"device": "Pixel 8a", "date": "2026-12-20"}]
    assert of["windows-x64"]["ran_on"] == [{"device": "PC", "date": "2026-12-20"}]
    assert [of[p]["checked"] for p in ("linux-x64", "macos-arm64")] == ["hash", "hash"], of
    case("ran comes from the records, with each device's first day; the Mac's records are of another archive")

    text = index.read_text()
    said, asked = add(0)
    assert said == "nothing to add\n" and not asked and index.read_text() == text
    tree([record(device="Pixel 8a", day="2026-12-01"), record(device="Pixel 11 Pro", day="2026-12-19")])
    said, asked = add(10)
    again = read(index)["upstream_releases"]["llama.cpp"]["b300"]["archives"]
    assert asked == [names["android-arm64"]] and again[0]["ran_on"] == of["android-arm64"]["ran_on"] + [
        {"device": "Pixel 11 Pro", "date": "2026-12-19"}] and again[1:] == entry["archives"][1:], again
    case("a later look adds the devices that ran it since, and nothing else of the entry changes")
    write_json(index, {**json.loads(before), **{key: json.loads(json.dumps(read(index)[key]).replace("b300", "b1000"))
                                                for key in ("upstream", "upstream_releases")}})
    add(10)
    assert read(index)["upstream"] == {"llama.cpp": "b1000"} and len(read(index)["upstream_releases"]["llama.cpp"]) == 2
    index.write_text(text)
    case("upstream names the newest checked release by its number, not the one checked last")

    for label, rows, more in (
            ("the registry's files are other files than the archive's", [record()], dict(llama_cli_sha256="0" * 64)),
            ("the registry has no libraries for the build", [record()], dict(so_files={})),
            ("the registry has no such build", [record()], dict(entered="b299")),
            ("a record whose files were not the registry's", [record(stamped="unknown (llama-cli unmatched)")], {}),
            ("a record of another build", [record(version="b299")], {}), ("a run that gave no number", [record(tps="")], {}),
            ("a run whose text failed", [record(text="FAIL:loop")], {})):
        index.write_text(before)
        tree(rows, **more)
        add(10)
        assert {a["checked"] for a in read(index)["upstream_releases"]["llama.cpp"]["b300"]["archives"]} == {"hash"}, label
    case("nothing counts as ran without a record of these very files")

    index.write_text(before)
    path = f"{page}/{names['linux-x64']}"
    data = hub.files[path]
    for fault, words in (("other", "its SHA-256 is"), ("short", "ended"), ("long", "longer than"), ("gone", "404")):
        hub.faults = {path: fault} if fault != "long" else {}
        if fault == "long":
            hub.files[path] += b"more"
        if fault == "gone":
            del hub.files[path]
        said, _ = add(2)
        assert "nothing written" in said and words in said.lower() + said and index.read_text() == before, said
        hub.files[path], hub.faults = data, {}
    whole = read(found)
    for change, words in ((lambda f: f.pop("llama.cpp"), "was not read"), (lambda f: f.pop("releases"), "only its version"),
                          (lambda f: f["releases"]["llama.cpp"]["archives"].pop(names["windows-x64"]), "has no llama-b300-bin-win")):
        less = json.loads(json.dumps(whole))
        change(less)
        put(temp, found.name, less)
        said, asked = add(2)
        assert index.read_text() == before and not asked and (words in said or "more of the release" in said), said
    put(temp, found.name, whole)
    case("one archive that is damaged, cut or missing, or a file that says too little: the index stays as it was")

    good = json.loads(text)

    def changed(change):
        new = json.loads(text)
        change(new, new["upstream_releases"]["llama.cpp"]["b300"])
        return new
    android = lambda e: e["archives"][0]        # noqa: E731
    for change in (lambda n, e: e.pop("release"), lambda n, e: e.update(release=""), lambda n, e: e.update(release="b300"), lambda n, e: e.update(published="2026-12-31"), lambda n, e: e["archives"].pop(),
                   lambda n, e: android(e).update(sha256="1"), lambda n, e: android(e).update(checked="hash"),
                   lambda n, e: e["archives"][1].update(checked="ran"), lambda n, e: android(e)["ran_on"][0].pop("date"),
                   lambda n, e: n["upstream_releases"].update(other={}), lambda n, e: e.update(note="x"),
                   lambda n, e: n["upstream"].update(other="v1"), lambda n, e: n["upstream"].update({"llama.cpp": "b301"}),
                   lambda n, e: n.pop("upstream"), lambda n, e: n["upstream_releases"]["llama.cpp"].update(b301=e),
                   lambda n, e: n["upstream_releases"]["llama.cpp"].update({"v1.3.0": e}),
                   lambda n, e: n["upstream_releases"]["llama.cpp"].clear(),
                   lambda n, e: e["archives"][1].update(name=android(e)["name"])):
        assert upstream_index.problems(changed(change)), change
    case("the check names a wrong form")
    index.write_text(before)
    put(temp, found.name, {**whole, "releases": {"llama.cpp": {**whole["releases"]["llama.cpp"], "release": None}}})
    said, _ = add(10)
    unnamed = read(index)["upstream_releases"]["llama.cpp"]["b300"]
    assert "llama.cpp b300 (no named release), 4 archives checked" in said and unnamed == {
        **unnamed, "release": None, "published": "2026-12-16", "checked": DAY} and upstream_index.problems(read(index)) == [], (said, unnamed)
    put(temp, found.name, whole)
    index.write_text(text)
    case("a build that no named release belongs to is entered under its own name, its release null")
    # a build that has the Snapdragon archive: a fifth one, by its own label in the registry
    hub.llama("v1.4.0", "b310", "4" * 40, gpu=True)
    hub.tags(("b310", "4" * 40))
    run([sys.executable, "-B", str(SCRIPTS / "release_watch.py"), "--json", str(found)], temp, 1, hub.env)
    five, extra = index.parent / "five.json", release_watch.LLAMA_SNAPDRAGON.format(tag="b310")
    write_json(five, index_data())
    sums = {n: hashlib.sha256(f"b310 {n}\n".encode() * 3000).hexdigest() for n in ("bin/llama-bench", "bin/llama-cli", *(
        f"lib/{n}" for n in GPU_LIBRARIES))}
    tree([("android", "2026-12-23T01:00:00Z", "llama.cpp-gpu", "b310-snapdragon", "b310-snapdragon", "9", "SM-1", "PASS:screen", extra)])
    put(root, "android/engine-pins.json", {"llama.cpp": {"b310-snapdragon": {
        "engine_version": "b310-snapdragon", "artifact": extra, "llama_bench_sha256": sums["bin/llama-bench"],
        "llama_cli_sha256": sums["bin/llama-cli"], "so_files": {n: sums[f"lib/{n}"] for n in GPU_LIBRARIES}}}})
    with mock.patch.object(upstream_index, "DOWNLOAD", f"http://127.0.0.1:{hub.server.server_port}{page.rpartition('/')[0]}"), \
            contextlib.redirect_stdout(io.StringIO()):
        assert upstream_index.main(["add", "--from", str(found), "--index", str(five), "--root", str(root), "--date", DAY]) == 10
    got = read(five)
    archives = {a["platform"]: a for a in got["upstream_releases"]["llama.cpp"]["b310"]["archives"]}
    assert len(archives) == 5 and archives["android-arm64-snapdragon"] == {
        "platform": "android-arm64-snapdragon", "name": extra, "bytes": len(hub.files[page.replace("b300", "b310") + "/" + extra]),
        "sha256": hashlib.sha256(hub.files[page.replace("b300", "b310") + "/" + extra]).hexdigest(), "checked": "ran",
        "ran_on": [{"device": "Galaxy S26", "date": "2026-12-23"}]}, archives
    assert upstream_index.problems(got) == []
    # a row beside the pinned one is stamped with its release alone: its record says which of the two files the phone ran
    rows = []
    for n, (device, build) in enumerate((("SM-1", "b310-snapdragon"), ("Pixel 8a", "b310"), ("Pixel 9", None))):
        source = f"results/raw/night/app-path-android/llama.cpp_m_short-chat__besideb310_{n}.json"
        put(root, source, {"conditions": {"engineBuild": build} if build else {}})
        rows.append(",".join(("android", f"2026-12-2{4 + n}T01:00:00Z", "llama.cpp", "b310", "b310", "9", device, "PASS:screen", extra, source)))
    put(root, "results/summary/device-runs.csv", "\n".join((",".join((*columns, "source")), *rows)) + "\n")
    assert upstream_index.runs(root, "android-arm64", "b310") == {"Pixel 8a": "2026-12-25"}
    assert upstream_index.runs(root, "android-arm64-snapdragon", "b310-snapdragon") == {"Galaxy S26": "2026-12-24"}
    archives["android-arm64-snapdragon"]["name"] = "another.tar.gz"
    assert upstream_index.problems(got)
    case("a build's Snapdragon archive is a fifth one of its entry, with the phones whose GPU ran it")
    for change in (lambda n, e: n["releases"].pop(), lambda n, e: n["upstream_releases"]["llama.cpp"].pop("b300"),
                   lambda n, e: e.update(checked="2026-12-30"), lambda n, e: android(e)["ran_on"].pop(0),
                   lambda n, e: android(e)["ran_on"][0].update(date="2026-12-19"), lambda n, e: e["archives"][1].update(bytes=1)):
        assert upstream_index.more_than_added(good, changed(change)), change
    assert upstream_index.more_than_added(good, changed(lambda n, e: n["upstream_releases"]["llama.cpp"].update(b301=e))) is None
    old = put(temp, "index-before.json", text)
    write_json(index, changed(lambda n, e: e.update(checked="2026-12-30")))
    here = [sys.executable, "-B", str(SCRIPTS / "upstream_index.py"), "check", "--index", str(index)]
    assert run(here, temp) == "" and run([*here, "--before", str(old)], temp, 1) == "b300 changed\n"
    case("an index may only add releases and runs to what it said")

    real = read(SCRIPTS.parent / "releases/index.json")
    ours = {key: good[key] for key in ("upstream", "upstream_releases")}
    bare = {key: value for key, value in real.items() if key not in ours}
    full = {**bare, **ours}
    latest = max(bare["latest"]["android-arm64"], key=pin_watch.version_key)
    target = max(set(bare["latest"]["android-arm64"]) & set(bare["latest"]["macos-arm64"]) & set(bare["latest"]["ios-arm64"]),
                 key=pin_watch.version_key)
    build = types.SimpleNamespace(engine="litert-lm", label=latest)
    readers = {"pin-watch": lambda i: pin_watch.report(i, SCRIPTS.parent), "pin_bump": lambda i: pin_bump.weekly_archives(i, target),
               "side_build_fetch": lambda i: side_build_fetch.source(build, i)[:2]}

    def program(i):
        write_json(put(temp, "mac/releases/index.json", "{}"), i)
        put(temp, "mac/environment.lock.json", (SCRIPTS.parent / "environment.lock.json").read_text())
        return mac_program.released_archive(temp / "mac")
    readers["mac_program"] = program
    for reader, ask in readers.items():
        assert ask(full) == ask(bare), reader
    out, data = temp / "made-index.json", SCRIPTS / "testdata/release_manifest/github-releases.json"
    make = [sys.executable, "-B", str(SCRIPTS / "release_manifest.py")]
    run([*make, "index", "--releases", str(data), "--out", str(out)], temp)
    first = read(out)
    assert not ours.keys() & first.keys()
    write_json(out, {**first, **ours})
    run([*make, "check", "--releases", str(data), "--index", str(out)], temp)
    run([*make, "index", "--releases", str(data), "--out", str(out)], temp)
    assert read(out) == {**first, **ours}
    case("every reader of the index answers as before with the new part in it, and the index made anew keeps it")
    assert upstream_index.problems(real) == [], upstream_index.problems(real)
    case("the repository's own index has the form")


def long_title(case):
    """What a log and the report call a step: its first line, and one that is cut says so."""
    short, long = "python scripts/test_x.py " + "a" * 85, "python scripts/test_x.py " + "a" * 86
    assert version_trigger.title(short + "\nmore") == short and len(short) == 110
    assert version_trigger.title(long) == long[:104] + " (cut)"
    case("the title of a step that is too long says that it is cut")


def phone_weeks(temp, case):
    """Which phone runs which line beside, by the time its week has, and what the request says of it."""
    page, text, native, stress = ("matrices/page.cells", "matrices/dashboard-text-v1-android-t.cells",
                                  "matrices/dashboard-tracked-v1-android-1.cells", "matrices/dashboard-stress-v1.cells")
    gpu, cpu, twins = GPU.replace("0.19.0", "0.20.0"), CPU + " exclude-on=nophone:no-memory", {}
    big = "android litert-lm example/big short-chat backend=cpu file=big.litertlm exclude-on=s26:no-memory"
    # of a model the weekly table does not have, in a list with text lines of its own
    task = "android litert-lm example/other native-benchmark-1024x256 backend=cpu file=other.litertlm context-tokens=2048"
    followed = "android litert-lm example/other short-chat backend=cpu file=other.litertlm exclude-on=s26:no-memory"
    long = "android llama.cpp example/long{} short-chat file=long.gguf runs=1"

    def twin(line, build="v0.21.0", left=""):
        if "exclude-on=" in line and left:
            line += f";{left}:no-time-in-the-week"
        elif left:
            return twin(line, build) + f" exclude-on={left}:no-time-in-the-week"
        return (line.replace("v0.20.0-pregpu", build) if "engine-build=" in line else f"{line} engine-build={build}") + " beside=v0.21.0"

    def tree(name, seconds, longs=0, on=None, limit=None, by_day=(), paged=gpu):
        root = temp / name
        pins = engine_pins("v0.21.0")
        pins["android_pins"]["litert-lm"] = "v0.20.0"
        pins["litert-lm"].update({tag: build(tag) for tag in ("v0.20.0", "v0.20.0-pregpu")})
        put(root, "android/engine-pins.json", pins)
        extra = [{"cells": native, "tag": "native", **({"timeout_hours": limit} if limit else {})}, {"cells": stress, "tag": "stress"}]
        for n in range(longs):
            extra.append({"cells": f"matrices/long{n}.cells", "tag": f"long{n}"})
            put(root, extra[-1]["cells"], long.format(n) + "\n")
        phone = {"platform": "android", "release_by": "08:00", "split": [{"cells": text, "tag": "t"}]}
        put(root, "ops/dashboard-v1/schedule.json", {
            "cells": page, "anchors": "matrices/anchors.cells", "slots": [{"at": "02:00", "only": key} for key in seconds],
            "devices": {"pixel8a": phone, "s26": dict(phone, extra_cells=extra)}})
        put(root, "matrices/anchors.cells", "android llama.cpp example/anchor short-chat file=anchor.gguf anchor=1\n")
        for file, rows in ((page, [cpu, paged, big, task]), (text, [cpu, gpu, big]), (native, [followed, task]),
                           (stress, [cpu, gpu, task.replace("2048", "4096 exclude-on=s26:no-memory")])):
            put(root, file, "\n".join(rows) + "\n")
        lengths = {key: {"launches": {f"{arm} short-chat|1": [s] for arm in (
            "litert-lm/cpu example/cpu", "litert-lm/gpu example/gpu", "litert-lm/cpu example/big")}
            | {"litert-lm/cpu example/other native-benchmark-1024x256|1": [s], "llama.cpp example/anchor short-chat|3": [600]}
            | {f"llama.cpp example/long{n} short-chat|1": [18000] for n in range(longs)},
            "stages": {}, "leads": {}, "rounds": {"seen": [1]}, "by_day": by_day} for key, s in seconds.items()}
        got = version_trigger.queue_twins(root, "litert-lm", "v0.21.0", "v0.20.0", DAY, root / "no-logs", lengths, on=on)
        return root, *got

    root, platforms, files, _, _, phones = tree("time", {"pixel8a": 1500, "s26": 900})
    rows = lambda file: [line for line in (root / file).read_text().splitlines() if not line.startswith("#")]
    assert rows(text) == [cpu, twin(cpu), gpu, twin(gpu, "v0.21.0-pregpu", "pixel8a"), big], rows(text)
    assert rows(page) == [cpu, twin(cpu), gpu, twin(gpu, "v0.21.0-pregpu", "pixel8a"), big, task, twin(task)]
    assert rows(native) == [followed, task, twin(task)]
    case("a line beside runs on the phones whose night still holds it, and exclude-on= names the others in every list")
    paged = f"{gpu} exclude-on=pixel8a:no-memory"
    root, *_ = tree("two-reasons", {"pixel8a": 1500, "s26": 900}, paged=paged)
    assert rows(page)[2:4] == [paged, twin(paged, "v0.21.0-pregpu")] and rows(text)[3] == twin(gpu, "v0.21.0-pregpu", "pixel8a"), (rows(page), rows(text))
    case("a phone that a list leaves out for its own reason is named once there, when another list of the week has no time for the same line")
    assert rows(stress)[:2] == [cpu, gpu] and stress not in files
    assert platforms["android"]["reasons"] == {"a line that gets the new release with the pin move": 4,
                                               "no phone has time for it in its week": 2}
    case("every line of the weekly table and the forced-count lines of any other list of the week but the stress list take a "
         "line beside; one no phone has time for is not queued")
    s26, pixel = phones["s26"], phones["pixel8a"]
    assert list(phones) == ["s26", "pixel8a"]
    assert (s26["lines"], s26["runs"], s26["added_s"], s26["nights"], s26["left_out"]) == (
        3, {"t": [750 + 5400, 750 + 10800 + 1800], "native": [750 + 2700, 750 + 5400]}, 9900, [1, 2], []), s26
    # 750: the anchor phase, no shorter than its launches rest. A text line of the new release builds its cache in one launch more
    assert (pixel["lines"], pixel["runs"], pixel["added_s"], pixel["nights"]) == (1, {"t": [750 + 13500, 750 + 18000 + 1500]}, 6000, [1, 1]), pixel
    assert pixel["left_out"] == [f"t: litert-lm-{arm} short-chat (the run would not end in one night)"
                                 for arm in ("gpu example/gpu", "cpu example/big")]
    assert s26["builds"] == ["v0.21.0", "v0.21.0-pregpu"] and pixel["builds"] == ["v0.21.0"]
    steps = version_trigger.device_steps("v0.21.0", {}, {}, phones)
    assert ["Android (s26), after" in steps[0], "Android (pixel8a), after" in steps[1], len(steps)] == [True, True, 2]
    case("the request has each phone's lines, time, nights, builds and what is left out, the S26 first")
    other = "new-release-not-measured-on-this-phone"
    root, platforms, _, _, _, phones = tree("one-phone", {"pixel8a": 1500, "s26": 900}, on={"android": ["pixel8a"]})
    assert rows(text) == [cpu, twin(cpu).replace("no-memory", f"no-memory;s26:{other}"), gpu, big] and rows(native) == [followed, task], (rows(text), rows(native))
    assert phones["pixel8a"]["lines"] == 1 and phones["pixel8a"]["builds"] == ["v0.21.0"] and "s26" not in phones, phones
    assert platforms["android"]["reasons"]["no phone that this request is for runs the pinned line"] == 2, platforms
    root, *_ = tree("other-phone", {"pixel8a": 1500, "s26": 900}, on={"android": ["s26"]})
    assert rows(text)[3] == twin(gpu, "v0.21.0-pregpu") + f" exclude-on=pixel8a:{other}" and rows(native) == [followed, task, twin(task)], (rows(text), rows(native))
    case("a request for one phone names the other phones in the exclude-on= of each line, and adds no line that this phone does not run")
    root, platforms, files, *_ = tree("no-phone", {"pixel8a": 1500, "s26": 900}, on={"mac": None})
    assert not files and platforms["android"]["left"] == 8 and rows(text) == [cpu, gpu, big], platforms
    named = version_trigger.named_on
    assert named(root, ["android"]) == {"android": None} == named(root, ["android:s26", "android"]) == named(root, ["android", "android:s26"])
    assert named(root, ["android:s26", "windows", "android:pixel8a"]) == {"android": ["pixel8a", "s26"], "windows": None}
    for wrong in ("androod", "iphone", "android:", "android:s27", "mac:m4", ""):
        try:
            named(root, ["android", wrong])
        except ValueError as e:
            assert f"{wrong!r} is no platform and no phone" in str(e)
        else:
            raise AssertionError(wrong)
    case("a request for other platforms counts the lines it leaves out; a name that is no platform and no phone is refused")
    for wrong in ("example/m", ["example/m", 1], None, {"example/m": 1}):
        try:
            version_trigger.gpu_models({"devices": {"a": {"gpu_lines": wrong}}}, "a")
        except ValueError as e:
            assert "gpu_lines of a in ops/dashboard-v1/schedule.json: want a list of model ids" in str(e)
        else:
            raise AssertionError(wrong)
    case("a phone's gpu_lines that are no list of models are refused")
    # the run with the CPU line beside: the anchor phase, nine launches, the one that builds the new release's cache, and the reserve of
    # its gate, in a night of six hours
    need = 750 + 10 * 2050 + 120
    for spare, runs in ((version_trigger.LATE_START_S, {"native"}), (21600 - need, {"t", "native"}), (21601 - need, {"native"})):
        with mock.patch.object(version_trigger, "LATE_START_S", spare):
            *_, phones = tree(f"late-{spare}", {"pixel8a": 1500, "s26": 2050})
        assert phones["s26"]["runs"].keys() == runs, (spare, phones["s26"])
    case("a run with lines beside has a quarter of an hour to spare in its night")
    # the S26's list of a model of its own takes 5,400 s with its line beside, 6,210 with the share
    for hours, runs in ((1.7, {"t"}), (1.8, {"t", "native"})):
        *_, phones = tree(f"limit-{hours}", {"pixel8a": 1500, "s26": 900}, limit=hours)
        assert phones["s26"]["runs"].keys() == runs, (hours, phones["s26"])
        assert ("native: litert-lm-cpu example/other native-benchmark-1024x256 (the run would not end in its list's time limit)"
                in phones["s26"]["left_out"]) == (hours == 1.7), phones["s26"]
    assert f"\nLIMIT_SHARE = {version_trigger.LIMIT_SHARE}\n" in (SCRIPTS / "dashboard_job.py").read_text()
    case("a run with lines beside ends in its list's own time limit, with the share to spare that the job asks for")
    _, _, _, _, _, phones = tree("full", {"pixel8a": 900, "s26": 1750}, longs=5)
    assert (phones["s26"]["nights"], phones["s26"]["left_out"]) == ([7, 7], [
        "native: litert-lm-cpu example/other native-benchmark-1024x256 (the week would take more than 7 nights)",
        "t: litert-lm-gpu example/gpu short-chat (the run would not end in one night)"]), phones["s26"]
    week = "full-1", {"pixel8a": 900, "s26": 850}, 6     # in its seventh night 23 launches of the S26 have room, and no 26
    # the page's first table is of this task, so its line gets the time, though its list runs after the other one
    root, _, _, _, _, phones = tree(*week)
    s26, late = phones["s26"], "(the week would take more than 7 nights)"
    assert s26["nights"] == [7, 7] and s26["runs"] == {"t": [5850, 9250], "native": [3300, 5850]}, s26
    assert s26["left_out"] == [f"t: litert-lm-gpu example/gpu short-chat {late}"], s26
    with mock.patch.object(version_trigger, "PAGE_TASKS", ("another-task",)):
        *_, other = tree("full-2", *week[1:])
    assert other["s26"]["left_out"] == [f"native: litert-lm-cpu example/other native-benchmark-1024x256 {late}"], other["s26"]
    *_, sunday = tree("full-3", *week[1:], by_day=[[6, 21600, False]])
    assert (sunday["s26"]["nights"], sunday["s26"]["left_out"]) == ([7, 7], []), sunday["s26"]
    hours, logs = temp / "hours.json", temp / "computer/logs/dashboard-job"
    schedule = {"slots": [{"at": "02:00", "only": "s26"}], "devices": {"s26": {"platform": "android", "hold": "h", "release_by": "08:00"}}}
    assert version_trigger.hours_by_day(schedule, "s26", logs) == []
    put(temp, "computer/ops/local-paths.json", {"phone_day_hours": str(hours)})
    write_json(hours, {"s26": [{"days": ["sun"], "at": ["08:05"], "until": "15:05", "wait_minutes": 10}]})
    assert version_trigger.hours_by_day(schedule, "s26", logs) == [[6, 25200, False]]
    case("the hours by day of the computer that has the job logs give a phone's week time for more lines")
    # and what is left is written down, both rows word for word
    assert [(w["cells"], w["pinned"], w["beside"], w["pair"]) for w in s26["wanted"]] == [
        (text, gpu, twin(gpu, "v0.21.0-pregpu"), ["litert-lm-gpu", "example/gpu", "gpu.litertlm", "short-chat"])], s26["wanted"]
    case("a line of the page's first table gets the time of a full week before the others; what has none is written down whole")
    for wanted in s26["wanted"]:
        put(root, "matrices/free.cells", wanted["pinned"] + "\n" + wanted["beside"] + "\n")
        run([sys.executable, "-B", str(SCRIPTS / "validate_cells.py"), "matrices/free.cells"], root)
    source = (SCRIPTS / "history_page/standings.py").read_text(encoding="utf-8")
    first = re.search(r'^HEAD_TASK = "([^"]+)"', source, re.M)[1]
    tasks = re.findall(r'"([^"]+)"', re.search(r"^TASK_ORDER = \(HEAD_TASK, (.+)\)$", source, re.M)[1])
    assert version_trigger.PAGE_TASKS == (first, *tasks)
    case("the rows written down are valid cells, and the order of the tasks is the page's own")
    case("a week that is full takes no line that would need one more night")


def as_on_github(temp, case):
    """A step sees what GitHub sets, on main and with the change, also where the checks are started without it."""
    repo = temp / "checks-ci"
    put(repo, ".github/workflows/data-pipeline.yml", "jobs:\n  one:\n    steps:\n      - run: test \"$CI $GITHUB_ACTIONS\" = \"true true\"\n")
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "A step that asks")
    place = temp / "checks-ci-said"
    (place / "said").mkdir(parents=True)
    with contextlib.redirect_stdout(io.StringIO()), mock.patch.dict(os.environ):
        for name in ("CI", "GITHUB_ACTIONS"):
            os.environ.pop(name, None)
        got = version_trigger.check_trees(repo, {"base": "HEAD", "beside": "HEAD"}, place, place / "said")
    assert [got[name]["passed"] for name in ("base", "beside")] == [1, 1] and got["base"]["total"] == 1, got
    case("a step runs with CI and GITHUB_ACTIONS set, as on GitHub")


def a_socket_in_its_folder(temp, case):
    """A step opens a socket in its temporary folder, however long the way to the run's folder is, and nothing of it is left behind."""
    for root in ("/tmp", "/dev/shm")[:1 + os.path.isdir("/dev/shm")]:      # /dev/shm: for a run whose own folder is in there
        with mock.patch.object(tempfile, "tempdir", root + "/a-run"):
            in_its_folder(temp, Path(root))
    case("a step has a folder of its own right in /tmp, or in /dev/shm beside its run's, with room for a socket's address; what a run "
         "left that was ended by force goes, and what one holds stays")


def in_its_folder(temp, root):
    repo, place = temp / f"checks-socket-{root.name}", temp / f"{'a-long-way-' * 12}{root.name}"
    put(repo, "ask.py", "import os, socket\n\nown = os.environ['TMPDIR']\nassert own == os.path.realpath(own) and not os.listdir(own)\n"
        f"socket.socket(socket.AF_UNIX).bind(own + '/one-socket')\nassert os.path.dirname(own) == {str(root.resolve())!r}\n")
    put(repo, ".github/workflows/data-pipeline.yml", "jobs:\n  one:\n    steps:\n      - run: python3 ask.py\n")
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "A step with a socket")
    (place / "said").mkdir(parents=True)
    ended = subprocess.Popen(["true"])
    ended.wait()
    old, others, held = (Path(tempfile.mkdtemp(prefix=f"bench-step-{number}-", dir=root)) for number in (ended.pid, os.getppid(), ended.pid))
    (old / "left").write_text("by a run that was ended by force")
    lock = os.open(held, os.O_RDONLY)       # as a run holds it whose number is not known here, because one of the two is in a container
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            got = version_trigger.check_trees(repo, {"base": "HEAD", "beside": "HEAD"}, place, place / "said")
        assert [got[name]["passed"] for name in ("base", "beside")] == [1, 1], got
        left = [str(path) for path in root.glob(f"bench-step-{os.getpid()}-*")]
        assert not left and not old.exists() and others.exists() and held.exists(), (left, old, others, held)
    finally:
        os.close(lock)
        shutil.rmtree(old, ignore_errors=True)
        shutil.rmtree(held, ignore_errors=True)
        others.rmdir()


def without_powershell(temp, root, case):
    repo, which = temp / "powershell", shutil.which
    git(temp, "clone", "-q", str(root), str(repo))
    put(repo, ".github/workflows/data-pipeline.yml", "jobs:\n  one:\n    steps:\n      - run: exit 3\n      - run: exit 4\n      - run: exit 0\n")
    put(repo, ".github/release-checks.tsv", "# made up\nneeds-powershell\texit 3\tit runs a script\nalways-holds\texit 4\tanother one\n")
    commit(repo, "One step needs PowerShell")
    for has, there, env in (("nothing", None, None), ("on the path", "/bin/pwsh", None), ("named", None, "/opt/pwsh")):
        place = temp / f"powershell-{has.replace(' ', '-')}"
        (place / "said").mkdir(parents=True)
        clean = {k: v for k, v in os.environ.items() if k != "BENCH_PWSH"}
        with mock.patch.dict(version_trigger.os.environ, {**clean, **({"BENCH_PWSH": env} if env else {})}, clear=True), \
                mock.patch.object(version_trigger.shutil, "which", lambda name, *more, **keys: there if name == "pwsh" else which(name, *more, **keys)), \
                contextlib.redirect_stdout(io.StringIO()):
            got = version_trigger.check_trees(repo, {"base": "HEAD", "beside": "HEAD"}, place, place / "said")["base"]
        assert (got.get("not_here"), got["failed_steps"], got["passed"]) == (
            (["exit 3"], ["exit 4"], 1) if has == "nothing" else (None, ["exit 3", "exit 4"], 1)), (has, got)
    case("a step that needs PowerShell says nothing on a computer without one")


def mains_own_red(temp, root, case):
    """Steps that are red without a change too: which of them the checks may lay at main's own door."""
    repo = temp / "checks-mains-own"
    git(temp, "clone", "-q", str(root), str(repo))
    # what a step says: on main, with the change
    says = {"same": ("  FAIL a\n  FAIL b\n\n2 failure(s); kept: /x", "  FAIL a\n  FAIL b\n\n2 failure(s); kept: /y"),
            "fewer": ("  FAIL a\n  FAIL b\n2 failed", "  FAIL b\n1 failed"),
            "unittest": ("ERROR: test_a (x.Y.test_a)\nFAIL: test_b (x.Y.test_b)\nRan 9 tests\n\nFAILED (failures=1, errors=1)",) * 2,
            "another": ("  FAIL a\n1 failed", "  FAIL c\n1 failed"),
            "one-more": ("  FAIL a\n1 failed", "  FAIL a\n  FAIL c\n2 failed"),
            "broke-off": ("  FAIL a\n1 failed", "  FAIL a\n  ok b"),
            "broke-off-on-main": ("  FAIL a\n  ok b", "  FAIL a\n1 failed"),
            "hides-one": ("  FAIL a\n1 failed", "  FAIL a\n2 failed"),
            "hides-one-on-main": ("  FAIL a\n2 failed", "  FAIL a\n1 failed"),
            "unittest-hides-one": ("FAIL: test_b (x.Y.test_b)\nRan 9 tests\n\nFAILED (failures=1, errors=1)",) * 2,
            "class-not-set-up": ("ERROR: setUpClass (x.Y)\nRan 2 tests\n\nFAILED (errors=1)",) * 2,
            "module-not-set-up": ("ERROR: setUpModule (x)\nRan 0 tests\n\nFAILED (errors=1)",) * 2,
            "not-loaded": ("ERROR: test_x (unittest.loader._FailedTest.test_x)\nRan 1 test\n\nFAILED (errors=1)",) * 2,
            "count-first": ("  FAIL a\n  FAIL b\nFAILED 2",) * 2,
            "count-first-hides-one": ("  FAIL a\nFAILED 2",) * 2,
            "no-case": ("1 failed", "1 failed"),
            "count-too-early": ("1 failed\n  FAIL a\n  ok b\n  ok c", "1 failed\n  FAIL a\n  ok b\n  ok c"),
            "exception": ("  FAIL a\n1 failed\nTraceback (most recent call last):\nKeyError: 1",) * 2}
    put(repo, "says.json", says)
    put(repo, "say.py", "import json, os, sys\nprint(json.load(open('says.json'))[sys.argv[1]][os.path.exists('added')])\nsys.exit(1)\n")
    steps = [*(f"python3 say.py {name}" for name in says), "true && python3 say.py same", "python3 say.py same | cat"]
    put(repo, ".github/workflows/data-pipeline.yml", "jobs:\n  one:\n    steps:\n" + "".join(f"      - run: {step}\n" for step in steps))
    commit(repo, "Steps that are red")
    without = git(repo, "rev-parse", "HEAD").strip()
    put(repo, "added", "x\n")
    commit(repo, "A change")
    place = temp / "checks-mains-own-said"
    (place / "said").mkdir(parents=True)
    with contextlib.redirect_stdout(io.StringIO()):
        got = version_trigger.check_trees(repo, {"base": without, "beside": "HEAD"}, place, place / "said")["beside"]
    own = [{"step": f"python3 say.py {name}", "cases": cases} for name, cases in (
        ("same", ["a", "b"]), ("fewer", ["b"]), ("unittest", ["test_a (x.Y.test_a)", "test_b (x.Y.test_b)"]), ("count-first", ["a", "b"]))]
    assert got["on_main"] == own, got["on_main"]
    assert got["new_failures"] == ["python3 say.py another: c", "python3 say.py one-more: c"] and got["failed"] == len(steps), got
    case("a step that is red on main itself is laid there only when it names the same cases or fewer, and all of them, both times")
    asked = next(path.parent for path in temp.glob("*/*/REQUEST.json"))
    words = "red on main itself, with no other case here: python3 say.py fewer: b\n"
    request = {**read(asked / "REQUEST.json"), "checks": dict(base=got, beside=got, move=None)}
    folder = temp / "said-mains-own"
    shutil.copytree(asked, folder, ignore=shutil.ignore_patterns("WORD.json"))
    put(folder, got["log"], (place / "said" / got["log"]).read_text())
    version_trigger.summary(folder, request, temp)
    assert f"  Not of this change, {words}" in (folder / "SUMMARY.md").read_text()
    (folder / "REQUEST.json").write_text(json.dumps(request))
    assert f"not counted against the beside part, {words}" in trigger_said("approve", folder, "--by", "Somebody")
    case("the summary and the word name main's own red steps with their cases")


def groups_of_a_step(temp, case):
    """A test file whose cases stand in groups runs as one step for each group that it names, or whole when it does not name them."""
    repo = temp / "checks-groups"
    put(repo, "say.py", "import os, sys\nmore = sys.argv[2:]\nif more == ['--list']:\n    print(*open(sys.argv[1]).read().split())\n"
                        "    sys.exit(sys.argv[1] == 'fails')\nprint(*more)\nsys.exit(more == ['--group', 'b'] and os.path.exists('added'))\n")
    for name, groups in (("whole", "a b c-1\n"), ("fails", "a b\n"), ("twice", "a a\n"), ("odd", "a b;c\n"), ("none", "\n")):
        put(repo, name, groups)
    names = ("whole", "fails", "twice", "odd", "none")
    put(repo, ".github/workflows/data-pipeline.yml", "jobs:\n  one:\n    steps:\n" + "".join(f"      - run: python3 say.py {n}\n" for n in names)
        + "      - run: python3 say.py alone\n")
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "Steps")
    without = git(repo, "rev-parse", "HEAD").strip()
    put(repo, "added", "x\n")
    commit(repo, "A change")
    place = temp / "checks-groups-said"
    (place / "said").mkdir(parents=True)
    with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(version_trigger, "IN_GROUPS", tuple(f"python3 say.py {n}" for n in names)):
        got = version_trigger.check_trees(repo, {"base": without, "beside": "HEAD"}, place, place / "said")
    alone = [f"python3 say.py whole --group {name}" for name in ("a", "b", "c-1")]
    for checks in got.values():
        assert checks["groups"] == {"python3 say.py whole": alone} and checks["total"] == 8 and "near_limit" not in checks, checks
        assert {step for step, *_ in checks["took"]} == {*alone, *(f"python3 say.py {n}" for n in (*names[1:], "alone"))}, checks["took"]
    assert got["base"]["passed"] == 8 and got["beside"]["new_failures"] == [alone[1]], got
    case("a test file in groups is one step for each group that it names; one that does not name them runs whole")
    tree = SimpleNamespace(limits=version_trigger.STEP_LIMITS)
    for took, words in (((7500, 5000), ""), ((7561, 0), "7561 s by the clock, 70 % of what a check may take"),
                        ((60, 6480), "6480 s of processor time, 90 % of what a check may take")):
        tree.took = {0: took}
        assert version_trigger.Tree.near(tree, 0) == words, (took, version_trigger.Tree.near(tree, 0))
    with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(version_trigger, "NEAR", -1):
        (place / "again").mkdir()
        (place / "again/said").mkdir()
        got = version_trigger.check_trees(repo, {"base": without, "beside": without}, place / "again", place / "again/said")["base"]
    assert [row["step"] for row in got["near_limit"]] == [*(f"python3 say.py {n}" for n in names), "python3 say.py alone"], got["near_limit"]
    assert got["failed"] == 0 and "\nclose to a limit: python3 say.py whole: " in (place / "again/said/checks-base.txt").read_text()
    case("a step that used more than 70 % of a limit is named with what it used, and stays green")
    # the real ones: each is a step of the workflow, and its groups are all of its cases
    import dashboard_job_selftest
    workflow = SCRIPTS.parent / ".github/workflows/data-pipeline.yml"
    (place / "real").mkdir()
    tree = version_trigger.Tree("", workflow, place / "real", root=SCRIPTS.parent)
    step, = version_trigger.IN_GROUPS
    parts = [line for _, line in tree.steps if line.split(" --part ")[0] == step]
    assert parts, "a step has another name in the workflow"
    whole = len(tree.steps)
    tree.by_groups()
    assert set(tree.groups) == set(parts), tree.groups
    alone = [one for part in parts for one in tree.groups[part]]
    assert sorted(alone) == sorted(f"{step} --group {name}" for name in dashboard_job_selftest.GROUPS), tree.groups
    assert len(tree.steps) == whole - len(parts) + len(dashboard_job_selftest.GROUPS)
    assert sorted(n for one in tree.lists for n in one) == list(range(len(tree.steps)))
    case("the weekly job's test runs by its groups, all of them")


def trigger_said(*args):
    return subprocess.run([sys.executable, "-B", str(TRIGGER), *map(str, args)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).stdout


def three_mornings(temp, root, everywhere, prepare, trigger, case):
    """The pin cannot move on the first morning, a program is not on record; its lines go onto main; on the third it is there."""
    out, main, real = temp / "mornings", temp / "mornings-main", (temp / "fake_bump.py").read_text(encoding="utf-8")
    first, second = out / "litert-lm-v0.21.0", out / "litert-lm-v0.21.0-round2"
    lacking = put(temp, "lacking_bump.py", "import os, sys\nif '--beside' not in sys.argv and not os.path.exists('programs-on-record'):\n"
                  "    sys.exit('the Windows program is not on record')\n" + real)
    git(temp, "clone", "-q", str(root), str(main))
    again = lambda **more: prepare(output=out, source=everywhere, target=main, bump=lacking, **more)      # noqa: E731
    assert "prepared:" in again()
    move = read(first / "REQUEST.json")["move"]
    assert move["patch"] is None and move["again"] is True and move["reason"].startswith("pin_bump exited 1"), move
    said = again(expected=0)
    assert f"already prepared: {first}; the pin's move is not in it yet, the next run tries again: its lines beside the pin are not on main yet" in said, said
    trigger("approve", first, "--by", "Somebody")
    trigger("apply", first, "--checkout", main, "--part", "beside")
    commit(main, "The lines beside")
    said = again(expected=0)
    assert f"already prepared: {first}; the pin's move is not in it yet, the next run tries again: pin_bump exited 1" in said and not second.exists(), said
    put(main, "programs-on-record", "both\n")
    commit(main, "The programs")
    assert f"prepared: {second}" in again()
    request = read(second / "REQUEST.json")
    assert request["move"]["patch"] == "move.patch" and "again" not in request["move"] and request["beside"]["patch"] is None, request["move"]
    assert f"already prepared: {second}\n" in again(expected=0)
    trigger("approve", second, "--by", "Somebody")
    trigger("apply", second, "--checkout", main, "--part", "move")
    case("a request without the pin's move stays open: each later run says what it waits for, and brings the move alone once it can be written")


def rounds(temp, root, whole, prepare, trigger, case):
    """A release that is out for one platform first. WHOLE: the request of the same release with every platform out at once."""
    def out_on(name, *platforms, extra=None):
        data = index_data()
        data["latest"] = {platform: tags if platform in platforms else {} for platform, tags in data["latest"].items()}
        if extra:
            for release in [dict(r, tag=r["tag"].replace("v0.21.0", extra), engines={"litert-lm": {"version": extra}})
                            for r in data["releases"] if r["platform"] == "android-arm64"]:
                data["releases"].append(release)
                data["latest"]["android-arm64"].setdefault(extra, {})[release["tag"].rsplit("-", 1)[1]] = dict(
                    tag=release["tag"], archives=[release["archives"][0]["name"]])
        return put(temp, f"{name}.json", data)
    everywhere = out_on("everywhere", "android-arm64", "macos-arm64", "ios-arm64")
    android = out_on("android-first", "android-arm64")
    out = temp / "rounds"
    first, second = out / "litert-lm-v0.21.0", out / "litert-lm-v0.21.0-round2"

    prepare(output=out, source=android)
    req = read(first / "REQUEST.json")
    assert req["out_on"] == ["android"] and req["beside"]["twins"] == 3 and req["record_rc"] == 0
    assert (first / "beside.patch").read_bytes() == (whole / "beside.patch").read_bytes()
    assert req["move"]["patch"] is None and req["move"]["reason"] == (
        "the pin moves only to a release that every platform has: v0.21.0 is not out for macos-arm64, ios")
    said = (first / "SUMMARY.md").read_text()
    assert "Release platforms: android.\nThe other platforms do not have it yet." in said
    assert "out_on" not in read(whole / "REQUEST.json") and "do not have it yet" not in (whole / "SUMMARY.md").read_text()
    case("Android first: the phones' lines are the ones the whole release brings, byte for byte, and the pin waits for the others")
    assert "already prepared:" in prepare(output=out, source=android, expected=0) and not second.exists()
    case("the same platforms again make no second request")
    three_mornings(temp, root, everywhere, prepare, trigger, case)

    on_main = temp / "round-main"
    git(temp, "clone", "-q", str(root), str(on_main))
    trigger("approve", first, "--by", "Somebody")
    trigger("apply", first, "--checkout", on_main, "--part", "beside")
    commit(on_main, "The first round")
    said = prepare(output=out, source=everywhere, target=on_main)
    req = read(second / "REQUEST.json")
    assert "out_on" not in req and req["beside"]["twins"] == 0 and req["platforms"]["android"]["already_queued"] == 3
    assert "already prepared:" in prepare(output=out, source=everywhere, target=on_main, expected=0)
    trigger("approve", second, "--by", "Somebody")
    trigger("apply", second, "--checkout", on_main, "--part", "move")
    commit(on_main, "The pin moves")
    at_once = temp / "round-at-once"
    git(temp, "clone", "-q", str(root), str(at_once))
    git(at_once, "apply", "--index", str(whole / "beside.patch"))
    git(at_once, "apply", "--index", str(whole / "move.patch"))
    commit(at_once, "Both at once")
    assert git(on_main, "rev-parse", "HEAD^{tree}") == git(at_once, "rev-parse", "HEAD^{tree}")
    case("when the others follow, a second round adds no line twice and moves the pin; the files end as with one round")

    prepare(output=temp / "round-unused", source=android)
    prepare(output=temp / "round-unused", source=everywhere)
    late = temp / "round-unused/litert-lm-v0.21.0-round2"
    for name in ("beside.patch", "move.patch"):
        assert (late / name).read_bytes() == (whole / name).read_bytes(), name
    case("a first round that nobody let onto main is whole in the second")

    entered = temp / "entered"      # the release's Android builds are on main before its Android release is out
    said = prepare(output=temp / "round-apple", source=out_on("apple-first", "macos-arm64", "ios-arm64"), target=entered,
                   bump=temp / "failed_bump.py", expected=version_trigger.NOTHING_TO_RUN)
    assert "3 the release is not out for this platform yet" in said and not any((temp / "round-apple").iterdir()), said
    case("Mac and iPhone first: the phones' lines wait for the release's Android bundles, and a run without them fails nothing")

    newer = out_on("newer", "android-arm64", "macos-arm64", "ios-arm64", extra="v0.22.0")
    said = trigger("scan", "--root", root, "--index", newer, expected=10)
    assert "new v0.21.0 on android, macos-arm64, ios; v0.22.0 on android so far, not on macos-arm64, ios\n" in said
    said = prepare(output=temp / "round-newer", source=newer, extra=("--release", "v0.21.0"))
    assert [folder.name for folder in (temp / "round-newer").iterdir()] == ["litert-lm-v0.21.0"], said
    case("a release that all have and a newer one that some have are two requests, and --release asks for one")

    options, lists = version_trigger.twin_options, {}
    def with_mac(platform, runtime, *rest):     # a Mac runner that takes these lines
        return ({"beside": "v0.21.0"}, None) if (platform, runtime) == ("mac", "litert-lm") else options(platform, runtime, *rest)
    for name, turns in (("one", (None,)), ("two", (["android"], None)), ("other", (["macos-arm64", "ios"], None))):
        tree = temp / f"round-lists-{name}"
        git(temp, "clone", "-q", str(entered), str(tree))
        file = tree / "matrices/page.cells"      # one list with the lines of both
        file.write_text(f"mac litert-lm example/mac short-chat\n{CPU}\n{GPU}\n")
        with mock.patch.object(version_trigger, "twin_options", with_mac), mock.patch.object(version_trigger, "MAC_BESIDE_PROGRAMS", ()):
            for turn in turns:
                version_trigger.queue_twins(tree, "litert-lm", "v0.21.0", "v0.19.0", DAY, temp / "no-logs", out_on=turn)
        lists[name] = file.read_text().splitlines()
        assert lists[name].count(HEADER) == 1 and sum("beside=v0.21.0" in line.partition("#")[0] for line in lists[name]) == 3, lists[name]
    assert sorted(lists["one"]) == sorted(lists["two"]) == sorted(lists["other"])
    case("two rounds in either order leave the same lines as one round, and one note")


def mac_pairs(temp, case):
    """The Mac's lines of a new release: pairs of two programs, where a published one has it, or for MLX one built here."""
    page, part, rung, own = ("matrices/page.cells", "matrices/mac-t.cells", "matrices/rungs/mac-t-1.cells", "matrices/tracked-mac.cells")
    counts, small = "matrices/dashboard-native-v1-mac.cells", "matrices/rungs/m4-n-1.cells"
    litert = "mac litert-lm example/mac short-chat context-tokens=2048"
    task = "mac litert-lm example/mac native-benchmark-1024x256 context-tokens=2048"
    anchor, mlx = "mac mlx-swift example/mlx short-chat anchor=1", "mac mlx-swift example/mlx long-context-1024-gen256"
    rows = [anchor, mlx, litert, task]
    root = temp / "mac-pairs"
    put(root, "ops/dashboard-v1/schedule.json", {
        "cells": page, "anchors": "matrices/anchors.cells", "devices": {"m4": {"platform": "mac", "parts": [
            {"tag": "t", "cells": part, "rungs": [rung]}, {"tag": "k", "cells": own, "own_set": "models/x.json"},
            {"tag": "n", "cells": counts, "own_set": counts, "rungs": [small]}]}}})
    put(root, "matrices/anchors.cells", anchor + "\n")
    put(root, "environment.lock.json", {"arms": {
        "litert-lm": {"mac": {"tag": "v0.21.0"}}, "llama.cpp": {"tag": "b300"},
        "mlx-swift-lm": {"mac": {"mlx_swift": "0.33.0", "revision": "a" * 40}}}})
    archive = lambda name: [{"name": f"{name}.tar.gz"}]
    put(root, "ops/beside-pins.json", {"mlx-swift": {"0.34.0": {}, "0.33.1": {"program_sha256": "0" * 64}}})
    put(root, "releases/index.json", {"schema": 1, "releases": [
        {"tag": "macos-2", "platform": "macos-arm64", "archives": archive("two"), "engines": {
            "litert-lm": {"version": "v0.22.0"}, "llama.cpp": {"version": "b300"}, "mlx-swift": {"version": "0.34.0"}}}],
        "latest": {"macos-arm64": {"v0.22.0": {"standard": {"tag": "macos-2", "archives": ["two.tar.gz"]}}}}})

    def queue(runtime, version, fresh=True, on=("mac",)):
        if fresh:
            for file in (page, part, rung, own):
                put(root, file, "\n".join(rows) + "\n")
            for file in (counts, small):
                put(root, file, "\n".join([anchor, task]) + "\n")
        platforms, files, devices, twinned, phones = version_trigger.queue_twins(
            root, runtime, version, "pinned", DAY, root / "no-logs", on=version_trigger.named_on(root, on) if on else None)
        return platforms["mac"], files, version_trigger.device_steps(version, devices, twinned, phones, runtime)

    left = lambda file: [line for line in (root / file).read_text().splitlines() if not line.startswith("#")]
    stats, files, steps = queue("litert-lm", "v0.22.0")
    assert files == {page: 2, part: 2, rung: 2, counts: 1, small: 1} and left(own) == rows, files
    both = [anchor, mlx, litert, litert + " beside=v0.22.0", task, task + " beside=v0.22.0"]
    assert left(part) == both and left(counts) == left(small) == [anchor, *both[-2:]], (left(part), left(counts))
    assert stats["reasons"]["a line that gets the new release with the pin move"] == 2, stats
    assert len(steps) == 1 and "after the push: nothing by hand" in steps[0] and "setup mac --beside v0.22.0" in steps[0]
    case("a Mac line of the weekly table and of the 1,024 / 256 list gets its pair in every file that holds it, a followed "
         "model's does not")
    import validate_cells
    assert not [e for file in (page, part, rung, counts, small) for e in validate_cells.validate_file(str(root / file))[0]]
    assert not validate_cells.check_rungs(["t", "n"], str(root / "ops/dashboard-v1/schedule.json"), root)
    case("the lists with pairs pass the validator, and the rung holds what its part holds")
    stats, files, steps = queue("mlx-swift", "0.33.1")
    assert left(part) == [anchor, mlx, mlx + " beside=0.33.1", litert, task] and stats["reasons"]["session anchor line"] == 6
    assert "scripts/build_mac_beside.py" in steps[0] and "setup mac" not in steps[0], steps
    case("an MLX Swift release goes beside its lines, never beside the session anchor")
    stats, files, _ = queue("mlx-swift", "0.34.0")
    assert files == {} and "no Mac program with MLX Swift 0.34.0 yet (scripts/build_mac_beside.py 0.34.0 builds it)" in stats["reasons"]
    case("a published program with that MLX Swift is no reason for a pair: the program has to be built here")
    llama = "mac llama.cpp example/llama short-chat"
    rows.append(llama)
    stats, files, _ = queue("llama.cpp", "b400")
    assert files == {} and "no Mac program with llama.cpp b400 yet (scripts/build_mac_beside.py b400 builds it)" in stats["reasons"], stats
    known = read(root / "ops/beside-pins.json")
    put(root, "ops/beside-pins.json", {**known, "llama.cpp-mac": {"b400": {"program_sha256": "0" * 64}}})
    stats, files, _ = queue("llama.cpp", "b400")
    assert files == {page: 1, part: 1, rung: 1} and left(part) == [*rows, llama + " beside=b400"], (files, left(part))
    index = read(root / "releases/index.json")
    index["releases"][0]["engines"]["llama.cpp"]["version"] = "b500"
    put(root, "releases/index.json", index)
    stats, files, steps = queue("llama.cpp", "b500")
    assert left(part) == [*rows, llama + " beside=b500"] and "setup mac --beside b500" in steps[0], (left(part), steps)
    rows.remove(llama)
    case("a llama.cpp release goes beside its line once its program is registered here or published")
    for runtime, version in (("litert-lm", "v0.22.0"), ("mlx-swift", "0.33.1")):
        for on in ((), ("android",)):
            stats, files, _ = queue(runtime, version, on=on)
            assert files == {} and left(part) == rows and any("switched off" in reason for reason in stats["reasons"]), stats
    case("no line of the Mac gets a pair while they are switched off")
    for runtime, version, why in (("litert-lm", "v0.23.0", "names no Mac program with LiteRT-LM v0.23.0"),
                                  ("litert-lm", "v0.21.0", "already has v0.21.0"), ("mlx-swift-lm", "3.34.0", "has only a commit")):
        stats, files, steps = queue(runtime, version)
        assert (files, steps, left(part)) == ({}, [], rows) and any(why in reason for reason in stats["reasons"]), stats
    case("no pair without a published Mac program of that release, and none for a release the Mac already has")
    put(root, part, "\n".join([mlx, litert, litert + " beside=v0.21.5", task, task + " beside=v0.21.5"]) + "\n")
    stats, files, _ = queue("litert-lm", "v0.22.0", fresh=False)
    assert left(part) == [mlx, litert, litert + " beside=v0.22.0", task, task + " beside=v0.22.0"], left(part)
    stats, files, _ = queue("litert-lm", "v0.22.0", fresh=False)
    assert files == {} and stats["already_queued"] == 8, (files, stats)
    case("a later release takes the place of an earlier one beside the same line, and the second call changes nothing")


def llama_request(temp, case):
    """The same from a Mac program with a newer llama.cpp: one request with the lines of every platform that can run it."""
    folder = temp / "llama-mac"
    folder.mkdir()
    root, base = fixture(folder)
    line = "mac llama.cpp example/llama short-chat"
    put(root, "matrices/mac.cells", (root / "matrices/mac.cells").read_text() + line + "\n")
    commit(root, "a llama.cpp line of the Mac")
    upstream = put(folder, "upstream.json", {"llama.cpp": "b200"})
    index = put(folder, "index.json", index_data())
    built = root / ".build/beside/own-llama.cpp-b200-x"
    put(built, "BUILD.json", {
        "schema": 1, "recipe": "r", "commit": "c" * 40, "code": "d" * 64, "program_sha256": "e" * 64, "mlx-swift": "0.33.0",
        "mlx-swift-lm": "a" * 40, "xcode": "27A1", "sdk": "26A1", "built": DAY, "runtime": "llama.cpp", "llama.cpp": "b200",
        "archive": "llama-b200-xcframework.zip", "archive_sha256": "1" * 64, "library_sha256": "2" * 64,
        "pinned": {"commit": "c" * 40, "program_sha256": "9" * 64, "llama.cpp": "b100"}})
    put(built, "FILES.sha256", hashlib.sha256((built / "BUILD.json").read_bytes()).hexdigest() + "  BUILD.json\n")
    run([sys.executable, "-B", str(TRIGGER), "run", "--root", str(root), "--index", str(index), "--upstream", str(upstream),
         "--out", str(folder / "requests"), "--date", DAY, "--work", str(folder / "work"), "--no-checks", "--no-download", "--only", "llama.cpp",
         "--mac-pairs"], temp, 10, None)
    request = read(folder / "requests/llama.cpp-b200/REQUEST.json")
    text = (folder / "requests/llama.cpp-b200/beside.patch").read_text()
    assert request["beside"]["files"]["matrices/mac.cells"] == 1 and f"+{line} beside=b200\n" in text, request["beside"]
    assert request["beside"]["validator"]["rc"] == 0, request["beside"]["validator"]
    assert "scripts/build_mac_beside.py" in " ".join(request["beside"]["device_steps"]), request["beside"]["device_steps"]
    git(root, "apply", str(folder / "requests/llama.cpp-b200/beside.patch"))
    after = read(root / "ops/beside-pins.json")
    assert after["llama.cpp-mac"]["b200"]["pinned"]["engine_version"] == "b100" and "llama.cpp" not in after, after
    assert "beside the pinned one with llama.cpp b100" in (folder / "requests/llama.cpp-b200/SUMMARY.md").read_text()
    case("a llama.cpp program built here comes with its line and its entry, under a key that no phone's line is held against")


def mlx_request(temp, case):
    """From a Mac program with a newer MLX Swift, built in this checkout, to its request: the lines and the program's entry."""
    folder = temp / "mlx"
    folder.mkdir()
    root, base = fixture(folder)
    upstream = put(folder, "upstream.json", {"mlx-swift": "0.33.1"})
    index = put(folder, "index.json", index_data())
    pins = read(root / "ops/beside-pins.json")

    def trigger(*more, expected=10):
        return run([sys.executable, "-B", str(TRIGGER), "run", "--root", str(root), "--index", str(index), "--upstream", str(upstream),
                    "--out", str(folder / "requests"), "--date", DAY, "--work", str(folder / "work"), "--no-checks", "--only", "mlx-swift",
                    *more], temp, expected, None)

    said = trigger("--mac-pairs", expected=version_trigger.NOTHING_TO_RUN)
    assert "no Mac program with MLX Swift 0.33.1 yet (scripts/build_mac_beside.py 0.33.1 builds it)" in said, said
    case("a new MLX Swift release without its Mac program gets no request, and the line names the command that builds it")
    built = root / ".build/beside/own-mlx-swift-0.33.1-x"
    build = {"schema": 1, "recipe": "r", "commit": "c" * 40, "code": "d" * 64, "program_sha256": "e" * 64, "mlx-swift": "0.33.1",
             "mlx-swift-lm": "a" * 40, "mlx-swift-revision": "f" * 40, "runtime": "mlx-swift", "xcode": "27A1", "sdk": "26A1", "built": DAY,
             "pinned": {"commit": "c" * 40, "program_sha256": "9" * 64, "mlx-swift": "0.33.0", "mlx-swift-lm": "a" * 40}}
    put(built, "BUILD.json", build)
    put(built, "FILES.sha256", "0" * 64 + "  BUILD.json\n")
    trigger("--mac-pairs", expected=version_trigger.NOTHING_TO_RUN)
    case("a program folder that is not as it was built counts for nothing")
    put(built, "FILES.sha256", hashlib.sha256((built / "BUILD.json").read_bytes()).hexdigest() + "  BUILD.json\n")
    said = trigger(expected=version_trigger.NOTHING_TO_RUN)
    assert "switched off" in said, said
    trigger("--mac-pairs")
    request = read(folder / "requests/mlx-swift-0.33.1/REQUEST.json")
    assert request["beside"]["files"] == {"matrices/mac.cells": 1, "matrices/mac-r2.cells": 1}, request["beside"]
    assert request["beside"]["validator"]["rc"] == 0, request["beside"]["validator"]
    text = (folder / "requests/mlx-swift-0.33.1/beside.patch").read_text()
    assert text.count("+mac mlx-swift example/mlx short-chat beside=0.33.1") == 2 and f'"program_sha256": "{"e" * 64}"' in text
    assert "beside the pinned one with MLX Swift 0.33.0" in (folder / "requests/mlx-swift-0.33.1/SUMMARY.md").read_text()
    git(root, "apply", str(folder / "requests/mlx-swift-0.33.1/beside.patch"))
    after = read(root / "ops/beside-pins.json")
    assert after.pop("mlx-swift")["0.33.1"]["pinned"]["program_sha256"] == "9" * 64 and after == pins, after
    case("with the program built here, one patch brings the lines and the program's entry, and changes no other entry")


def local_checks(temp):
    current, base = temp / "local-current", temp / "local-base"
    current.mkdir()
    base.mkdir()
    put(current, "changed", "")
    marks = temp / "local-marks"
    marks.mkdir()
    workflow = put(temp, "local-checks.yml", """jobs:
  first:
    steps:
      - run: exit 7
  next:
    steps:
      - run: echo reached
      - run: test ! -f changed
""")
    command = [sys.executable, str(TRIGGER), "checks", str(current), "--workflow", str(workflow)]
    said = run(command, temp, expected=1)
    assert "PASS echo reached" in said and "checks: 1 passed, 2 failed, 3 total" in said, said

    put(temp, workflow.name, f"""jobs:
  together:
    steps:
      - run: |
          test "$HOME" != "$OLD_HOME"
          touch "$HOME/check" "$TMPDIR/check"
          touch "$MARKS/ready"
          for i in {{1..100}}; do test ! -f "$MARKS/peer" || exit 0; sleep 0.02; done
          exit 6
      - run: |
          test ! -e "$HOME/check" && test ! -e "$TMPDIR/check"
          for i in {{1..100}}; do test ! -f "$MARKS/ready" || break; sleep 0.02; done
          test -f "$MARKS/ready"
          touch "$MARKS/peer"
  failures:
    steps:
      - run: exit 7
      - run: test ! -f changed
      - run: 'test -f "$MARKS/again" || {{ touch "$MARKS/again"; exit 5; }}'
""")
    env = dict(os.environ, MARKS=str(marks), OLD_HOME=str(Path.home()))
    said = run([*command, "--jobs", "2", "--against", str(base)], temp, expected=1, env=env)
    assert "checks: 2 passed, 3 failed, 5 total" in said, said
    assert "red here only: test ! -f changed" in said, said
    assert "red without the change too: exit 7" in said, said
    assert 'red once, fine alone: test -f "$MARKS/again"' in said, said

    put(temp, workflow.name, "jobs:\n  first:\n    steps:\n      - run: exit 7\n")
    said = run([*command, "--against", str(base)], temp, env=env)
    assert "red without the change too: exit 7" in said, said


def local_check_prerequisites(temp):
    current, base = temp / "runner-current", temp / "runner-base"
    current.mkdir()
    base.mkdir()
    put(current, "changed", "")
    workflow = put(temp, "runner-checks.yml", """jobs:
  unrelated:
    steps:
      - run: test -f changed && touch "$RUNNER_TEMP/other"
  together:
    steps:
      - run: 'test ! -e "$RUNNER_TEMP/first" && touch "$RUNNER_TEMP/first"'
      - run: 'test -f "$RUNNER_TEMP/first" && printf x >> "$RUNNER_TEMP/second"'
      - run: test "$(cat "$RUNNER_TEMP/second")" = x && test ! -f changed
      - run: test "$(cat "$RUNNER_TEMP/second")" = x && test ! -f ./changed
  broken-on-base:
    steps:
      - run: test -f changed && touch "$RUNNER_TEMP/base"
      - run: test -f "$RUNNER_TEMP/base" && test ! -f changed
""")
    command = [sys.executable, str(TRIGGER), "checks", str(current), "--workflow", str(workflow), "--against", str(base)]
    said = run(command, temp, expected=1)
    assert 'red here only: test "$(cat "$RUNNER_TEMP/second")" = x && test ! -f changed' in said, said
    assert 'red here only: test "$(cat "$RUNNER_TEMP/second")" = x && test ! -f ./changed' in said, said
    assert 'red here only: test -f "$RUNNER_TEMP/base" && test ! -f changed' in said, said
    assert said.count("without the change: PASS") == 2, said
    assert 'prerequisite' in said and 'test -f changed && touch "$RUNNER_TEMP/base"' in said, said


def local_check_packages(temp):
    current, base = temp / "package-current", temp / "package-base"
    for root in (current, base):
        # Stand in for pip. Only this checkout's Python can import what it installs.
        put(root, "pip.py", """from pathlib import Path
import site
Path(site.getsitepackages()[0], "package_for_checks.py").touch()
with open("installs", "a") as out:
    out.write("x")
""")
    put(current, "changed", "")
    workflow = put(temp, "package-checks.yml", """jobs:
  together:
    steps:
      - run: python -m pip install --no-index package_for_checks
      - run: touch unrelated
      - run: python -c 'import package_for_checks' && test ! -f changed
      - run: python -c 'import package_for_checks' && exit 7
""")
    said = run([sys.executable, str(TRIGGER), "checks", str(current), "--workflow", str(workflow), "--against", str(base)],
               temp, expected=1)
    assert "red here only: python -c 'import package_for_checks' && test ! -f changed" in said, said
    assert "red without the change too: python -c 'import package_for_checks' && exit 7" in said, said
    assert (base / "installs").read_text() == "x" and not (base / "unrelated").exists(), said


def local_check_endings(temp):
    current, base = temp / "slow-current", temp / "slow-base"
    current.mkdir()
    base.mkdir()
    put(current, "changed", "")
    workflow = put(temp, "slow-checks.yml", """jobs:
  mac:
    runs-on: macos-15
    steps:
      - run: test ! -f changed || sleep 30
      - run: exit 4
  here:
    steps:
      - run: if test -f changed; then sleep 30; else exit 7; fi
      - run: if test -f changed; then exit 8; else kill -TERM $$; fi
      - run: sleep 30
""")
    said = io.StringIO()
    with mock.patch.object(version_trigger.sys, "platform", "linux"), contextlib.redirect_stdout(said), \
            mock.patch.object(version_trigger, "STEP_LIMITS", version_trigger.STEP_LIMITS._replace(look=0.05, wall=0.5)):
        code = version_trigger.main(["checks", str(current), "--workflow", str(workflow), "--against", str(base)])
    text = said.getvalue()
    assert code == 1 and "red here only: test ! -f changed || sleep 30" in text, text
    assert "cannot run here, CI runs it where it can: exit 4" in text, text
    assert "red here only: if test -f changed; then sleep 30; else exit 7; fi" in text, text
    assert "red here only: if test -f changed; then exit 8; else kill -TERM $$; fi" in text, text
    assert "red without the change too: sleep 30" in text, text


def summaries_and_mac_guard(temp):
    guard = """    needs: which-files
    if: ${{ !cancelled() && needs.which-files.outputs.mac != 'no' }}
"""
    workflow = """jobs:
  macos-selftest:
""" + guard + """    runs-on: macos-15
    steps:
      - run: echo first >> "$GITHUB_STEP_SUMMARY"
      - run: test -n "$GITHUB_STEP_SUMMARY" && test ! -s "$GITHUB_STEP_SUMMARY"
"""
    path = put(temp, "mac.yml", workflow)
    tree = version_trigger.Tree("", path, temp, root=temp)
    with mock.patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(temp / "outer")):
        tree.place("macos-selftest")
    for number in range(2):
        status, output = tree.run(number, version_trigger.STEP_LIMITS)
        assert status == "PASS", (status, output)
    assert not (temp / "outer").exists()
    key = """      - name: asks GitHub
        env:
          GH_TOKEN: ${{ github.token }}
        run: "true"
"""
    path.write_text(workflow + key)
    assert list(version_trigger.workflow_steps(path))[2:] == [("macos-selftest", "true")]
    for changed in (workflow + key.replace("GH_TOKEN", "HF_TOKEN"), workflow + key.replace("github.token", "secrets.KEY"),
                    workflow + key.replace("        run:", "          CI: no\n        run:"), workflow + key.replace("        run:", "        shell: sh\n        run:"),
                    workflow.replace("macos-selftest", "cells-valid"), workflow.replace("macos-15", "ubuntu-latest"),
                    workflow.replace("    needs: which-files\n", ""), workflow.replace(guard, guard.splitlines()[0] + "\n")):
        path.write_text(changed)
        try:
            list(version_trigger.workflow_steps(path))
        except ValueError as error:
            assert "does not apply" in str(error), error
        else:
            raise AssertionError(changed)


def case(label):
    print(f"PASS {label}", flush=True)


@contextlib.contextmanager
def scratch():
    with tempfile.TemporaryDirectory(prefix="version-trigger-selftest-") as tmp, \
            tempfile.TemporaryDirectory(prefix="version-trigger-compiled-") as compiled:
        # the trigger is compiled once for its fifty starts, outside the tree
        os.environ.pop("PYTHONDONTWRITEBYTECODE", None)
        os.environ["PYTHONPYCACHEPREFIX"] = compiled
        yield Path(tmp).resolve()


def apart():
    """The cases that need neither the repository nor the requests of the others."""
    with scratch() as temp:
        local_checks(temp)
        local_check_prerequisites(temp)
        case("local checks run across jobs, isolate parallel steps and compare what is red")
        local_check_packages(temp)
        case("local checks install the job's packages once on the base before comparing failures")
        local_check_endings(temp)
        case("local checks count a step cut short on just one side, even in a Mac job on Linux")
        as_on_github(temp, case)
        a_socket_in_its_folder(temp, case)
        groups_of_a_step(temp, case)
        checked_upstream(temp, case)
        long_title(case)
        phone_weeks(temp, case)
        mac_pairs(temp, case)
        mlx_request(temp, case)
        llama_request(temp, case)


def requests():
    with scratch() as temp:
        with tempfile.TemporaryDirectory() as place:
            summaries_and_mac_guard(Path(place))
        case("each step has its own summary and only the Mac job can use the push guard")
        root, base = fixture(temp)
        index = put(temp, "index.json", index_data())
        blocked_data = index_data()
        del blocked_data["latest"]["ios-arm64"]
        blocked = put(temp, "blocked.json", blocked_data)
        upstream = put(temp, "upstream.json", {"llama.cpp": "b200", "executorch": "v1.6.0", "mlx-swift": "0.33.0"})
        recorded = put(temp, "recorded-pins.json", engine_pins("v0.21.0"))
        # pin_bump.py without its downloads: the builds it would record, and its own way to take the lines beside out
        fake = put(temp, "fake_bump.py", f"""import json
from pathlib import Path
import sys
sys.path.insert(0, {str(SCRIPTS)!r})
import pin_bump
assert '--from' in sys.argv and '--index' in sys.argv and ('--beside' in sys.argv or '--ahead' in sys.argv)
assert json.loads(Path(sys.argv[sys.argv.index('--index') + 1]).read_text())['schema'] == 1
if '--dry-run' not in sys.argv:
    pins = json.loads(Path('android/engine-pins.json').read_text())
    pins['litert-lm'].update(json.loads(Path({str(recorded)!r}).read_text())['litert-lm'])
    if '--beside' not in sys.argv:
        pins['android_pins']['litert-lm'] = sys.argv[1]
    Path('android/engine-pins.json').write_text(json.dumps(pins, indent=2) + '\\n')
if '--dry-run' not in sys.argv and '--beside' not in sys.argv:
    for file in Path('matrices').glob('*.cells'):
        text, taken = pin_bump.without_beside(file.read_bytes().decode(), sys.argv[1])
        if taken:
            file.write_bytes(text.encode())
    path = Path('environment.lock.json')
    lock = json.loads(path.read_text())
    lock['arms']['litert-lm']['android']['tag'] = sys.argv[1]
    path.write_text(json.dumps(lock, indent=2) + '\\n')
    Path('pin-bump-report.md').write_text('fake pin move report\\\\n')
print('fake bump' + (' --dry-run' if '--dry-run' in sys.argv else ''))
""")
        failure = put(temp, "failed_bump.py", "print('a server that does not answer')\nraise SystemExit(2)\n")
        # it says more of an entry that is there; it moves the phones' pin
        wordy, greedy = (put(temp, f"{name}_bump.py", fake.read_text() + f"""
if '--beside' in sys.argv:
    pins = json.loads(Path('android/engine-pins.json').read_text())
    {change}
    Path('android/engine-pins.json').write_text(json.dumps(pins, indent=2) + '\\n')
""") for name, change in (("wordy", "pins['litert-lm']['v0.21.0']['built'] = 'today'"),
                          ("greedy", "pins['android_pins']['litert-lm'] = 'v0.21.0'")))
        out = temp / "requests"

        started = set()

        def trigger(*args, expected=0, env=None):
            """The first call of each command and exit code, and each with an environment of its own, starts the program, as a
            person does; the others call its main() here, which saves the start of Python and its imports."""
            argv = [str(a) for a in args]
            if env is not None or (argv[0], expected) not in started:
                started.add((argv[0], expected))
                return run([sys.executable, str(TRIGGER), *argv], temp, expected, env)
            said, here = io.StringIO(), os.getcwd()
            os.chdir(temp)
            try:
                with mock.patch.dict(os.environ), contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                    try:
                        code = version_trigger.main(argv) or 0
                    except SystemExit as error:
                        code = error.code
            finally:
                os.chdir(here)
            assert code == expected, (argv, code, said.getvalue())
            return said.getvalue()

        def prepare(output=out, bump=fake, source=index, extra=(), expected=10, target=root, checks=False, env=None):
            opts = [] if checks else ["--no-checks"]
            return trigger("run", "--root", target, "--index", source, "--out", output, "--date", DAY,
                           "--pin-bump", bump, "--work", temp / "work", *opts, *extra, expected=expected, env=env)

        result = trigger("scan", "--root", root, "--index", index, expected=10)
        assert "litert-lm: pinned v0.19.0, new v0.21.0 on android, macos-arm64, ios" in result
        case("scan finds a complete LiteRT-LM release")
        result = trigger("scan", "--root", root, "--index", blocked, expected=10)
        assert "litert-lm: pinned v0.19.0, no newer release; v0.21.0 on android, macos-arm64 so far, not on ios\n" in result
        assert result.rstrip().splitlines()[-1].startswith("Not all engines were looked up: ")
        assert json.loads(trigger("scan", "--root", root, "--index", blocked, "--json", expected=10))["litert-lm"]["new_version"] is None
        nothing = index_data()
        nothing["latest"] = {platform: {} for platform in nothing["latest"]}
        assert "litert-lm: pinned v0.19.0, no newer release\n" in trigger("scan", "--root", root, "--index", put(temp, "nothing.json", nothing))
        case("scan names a release that two platforms have; the pin's new version still needs the iOS bundle")
        result = trigger("scan", "--root", root, "--index", blocked, "--upstream", upstream, expected=10)
        assert "llama.cpp: pinned b100, new b200" in result and "mlx-swift: pinned 0.33.0, no newer release" in result
        case("scan compares upstream version numbers")
        invalid = put(temp, "invalid.json", {"llama.cpp": "b200-dev", "executorch": "v1.6.0"})
        result = trigger("scan", "--root", root, "--index", blocked, "--upstream", invalid, expected=2)
        assert "llama.cpp: error" in result and "executorch: pinned v1.5.1, new v1.6.0" in result
        case("scan reports a malformed version and continues")

        prepare()
        folder = out / "litert-lm-v0.21.0"
        request = read(folder / "REQUEST.json")
        assert request["base"] == base and request["beside"]["twins"] == 3
        assert request["beside"]["validator"]["rc"] == 0, request["beside"]["validator"]
        assert request["beside"]["files"] == {"matrices/android.cells": 3}
        assert request["beside"]["devices"]["matrices/android.cells"] == ["phone"]
        assert request["beside"]["devices"]["matrices/page.cells"] == ["(all, page)"]
        stats = request["platforms"]
        assert stats["android"]["lines"] == 5 and stats["android"]["twins"] == 3
        assert stats["android"]["reasons"] == {"manual or excluded": 1, "endurance task": 1}
        assert stats["mac"]["lines"] == 2 and stats["ios"]["lines"] == 1
        assert request["move"]["patch"] == "move.patch" and (folder / "pin-bump-report.md").is_file()
        assert git(root, "status", "--porcelain") == "" and git(root, "rev-parse", "HEAD") == base
        assert not any((temp / "work").iterdir())
        assert request["beside"]["device_steps"] == [
            "Android (phone), after the push: nothing by hand. The side builds v0.21.0 and v0.21.0-pregpu go to a phone in the evening "
            "(evening_send in ops/dashboard-v1/schedule.json) before the first night that runs one of these files there, "
            "checked against android/engine-pins.json. A person puts it there (android/README.md, \"Side builds\") only "
            "when logs/dashboard-job/<date>-<phone>-evening.log says "
            "\"not run tonight, nothing sent for it: side build\", or \"rows left out tonight\" when the file has other "
            "rows too, and why; those rows wait for a later night then. "
            "A phone that has a folder of that name with other files in it keeps it, and the rows stay out there every "
            "night until a person removes the folder, /data/local/tmp/llmbench/engines/<build>; the next evening sends the "
            "build. That log then says \"never written over\", or only \"its side build is there by name\" when the model "
            "files are all there; the night's log names what differs. A file "
            "the phone has already run this week runs there again from Monday"]
        # the words the request sends a person to are the ones the evening step logs
        job = (SCRIPTS / "dashboard_job.py").read_text(encoding="utf-8")
        for words in ("not run tonight, nothing sent for it: side build", "rows left out tonight", "never written over",
                      "its side build is there by name"):
            assert words in job, words
        assert "On the devices, after the word:\n- Android (phone), after the push: nothing by hand." in (
            folder / "SUMMARY.md").read_text()
        said = (folder / "SUMMARY.md").read_text()
        assert "\n- phone (phone): 3 lines, +" in said and "its week takes 1 of 7 nights, 1 without them (no job log of " in said
        case("request records twins, reasons, validator, pin move and leaves root clean")
        assert request["no_ndk_build"] == ["litert_lm_main of v0.21.0"]
        assert "\nandroid/engine-pins.json has no NDK build number for litert_lm_main of v0.21.0: what compares" in said, said
        case("a program that is entered without the number of its NDK is named in the request, and its lines run")

        target = temp / "apply-target"
        git(temp, "clone", "-q", str(root), str(target))
        original = (root / "matrices/android.cells").read_bytes()
        expected = original.replace(CPU.encode() + b"\r\n", (HEADER + "\r\n" + CPU + "\r\n" + CPU + LITERT_SUFFIX + "\r\n").encode(), 1)
        expected = expected.replace(GPU.encode() + b"\r\n", (GPU + "\r\n" + GPU_TWIN + "\r\n").encode(), 1)
        expected += ("\r\n" + COMMENTED + LITERT_SUFFIX).encode()
        git(target, "apply", "--check", "--index", str(folder / "beside.patch"))
        git(target, "apply", "--index", str(folder / "beside.patch"))
        assert (target / "matrices/android.cells").read_bytes() == expected
        for name in ("anchors", "ddp"):
            file = f"matrices/{name}.cells"
            assert (target / file).read_bytes() == (root / file).read_bytes()
        assert read(target / "android/engine-pins.json") == engine_pins("v0.21.0")
        assert "\n+    \"v0.21.0-pregpu\": {" in (folder / "beside.patch").read_text()
        assert "\n+    \"v0.21.0" not in (folder / "move.patch").read_text()
        case("the beside patch brings the release's entries in android/engine-pins.json, and the pin stays")
        git(target, "apply", "--check", "--index", str(folder / "move.patch"))
        git(target, "apply", "--index", str(folder / "move.patch"))
        assert (target / "matrices/android.cells").read_bytes() == original
        assert read(target / "environment.lock.json")["arms"]["litert-lm"]["android"]["tag"] == "v0.21.0"
        case("patches preserve bytes and the move removes exactly the queued twins")

        said = prepare(output=temp / "failure", bump=failure, expected=2)
        assert said.strip().splitlines()[-1] == (
            "failed: litert-lm v0.21.0: no request, the next run tries again: its Android builds were not recorded: "
            "pin_bump exited 2: a server that does not answer"), said
        assert not any((temp / "failure").iterdir())
        prepare(output=temp / "failure")
        case("a release whose builds were not recorded gets no request, and the next run prepares it")
        said = prepare(output=temp / "dry", extra=("--no-download",), expected=version_trigger.NOTHING_TO_RUN)
        assert said.strip().splitlines()[-1].startswith(
            "nothing to run: litert-lm v0.21.0: no request: 0 of 8 lines can run it beside the pin: 2 no side build v0.21.0 in "
            "android/engine-pins.json; "), said
        assert not any((temp / "dry").iterdir())
        case("with no line to run and no pin to move there is no request: an exit code of its own and one line that says why")
        entered = temp / "entered"
        git(temp, "clone", "-q", str(root), str(entered))
        put(entered, "android/engine-pins.json", engine_pins("v0.21.0"))
        commit(entered, "The release's builds are entered already")
        prepare(output=temp / "entered-requests", target=entered, bump=wordy)
        changed = git(entered, "apply", "--numstat", str(temp / "entered-requests/litert-lm-v0.21.0/beside.patch"))
        assert [row.split()[-1] for row in changed.splitlines()] == ["matrices/android.cells"], changed
        prepare(output=temp / "entered-offline", target=entered, bump=failure)
        req = read(temp / "entered-offline/litert-lm-v0.21.0/REQUEST.json")
        assert req["beside"]["twins"] == 3 and req["record_rc"] == 2 and req["move"]["patch"] is None
        assert req["move"]["reason"] == "pin_bump exited 2: a server that does not answer", req["move"]
        case("a build that is entered already keeps its entry word for word, and its lines need no download")
        said = prepare(output=temp / "greedy", bump=greedy, expected=2)
        assert "more would change than the added builds of litert-lm v0.21.0" in said and not any((temp / "greedy").iterdir())
        case("a preparation that changes a pin or another entry writes no request")
        silent = put(temp, "silent_bump.py", fake.read_text().replace("Path('pin-bump-report.md').write_text", "str"))
        prepare(output=temp / "silent", bump=silent)
        req = read(temp / "silent/litert-lm-v0.21.0/REQUEST.json")
        assert req["beside"]["twins"] == 3 and req["move"]["patch"] is None, req["move"]
        assert re.search(r"it could not be made: .*No such file.*pin-bump-report.md", req["move"]["reason"]), req["move"]
        said = (temp / "silent/litert-lm-v0.21.0/SUMMARY.md").read_text()
        assert "The pin cannot move yet" not in said and "--part move" not in said, said
        assert said.endswith(" --checkout DIR --part beside (now).\nFor a request with the move of the pin: delete this folder and run the trigger again.\n"), said
        whole = (folder / "SUMMARY.md").read_text()
        assert whole.endswith(" --checkout DIR --part beside (now), and --part move (at the rollout date).\n"), whole
        case("the summary names the parts that are there, and the way to a move that is not")
        idle = put(temp, "idle_bump.py", "from pathlib import Path\nimport sys\nif '--beside' not in sys.argv:\n    Path('pin-bump-report.md').write_text('x')\n"
                   "    raise SystemExit(0)\n" + fake.read_text())
        prepare(output=temp / "idle", bump=idle)
        move = read(temp / "idle/litert-lm-v0.21.0/REQUEST.json")["move"]
        assert move["patch"] is None and move["reason"] == "it could not be made: pin_bump ended well and changed no file", move
        try:
            version_trigger.git(root, "-c", "user.name=x", "show-ref", "--verify", "--quiet", "refs/heads/none")
            assert False, "a git command that failed was taken for one that did not"
        except ValueError as e:
            assert str(e) == "git show-ref exited 1", e
        case("a move that changed nothing says so, and a git command that says nothing is named")
        trigger("approve", temp / "silent/litert-lm-v0.21.0", "--by", "Somebody")
        broken = temp / "silent-target"
        git(temp, "clone", "-q", str(root), str(broken))
        trigger("apply", temp / "silent/litert-lm-v0.21.0", "--checkout", broken, "--part", "beside")
        commit(broken, "The lines beside the pin")
        (temp / "silent-again").mkdir()
        prepare(output=temp / "silent-again", target=broken, bump=silent, expected=2)
        assert not any((temp / "silent-again").iterdir())
        case("a move of the pin that could not be made leaves the request with the lines beside; without any it stays an error")
        dirty = temp / "dirty"
        git(temp, "clone", "-q", str(root), str(dirty))
        dirty_head = git(dirty, "rev-parse", "HEAD")
        lock_path = dirty / "environment.lock.json"
        changed = lock_path.read_text().replace('"v0.19.0"', '"v0.21.0"')
        lock_path.write_text(changed)
        git(dirty, "update-index", "--assume-unchanged", "environment.lock.json")
        index_before = hashlib.sha256((dirty / ".git/index").read_bytes()).hexdigest()
        before = settle(dirty)
        prepare(output=temp / "dirty-requests", target=dirty)
        req = read(temp / "dirty-requests/litert-lm-v0.21.0/REQUEST.json")
        assert req["base"] == dirty_head and req["pinned"] == "v0.19.0"
        assert hashlib.sha256((dirty / ".git/index").read_bytes()).hexdigest() == index_before
        assert lock_path.read_text() == changed and tree_state(dirty) == before
        case("run reads HEAD, not the working files or the index, and writes nothing in the root")
        caller = temp / "caller"
        git(temp, "clone", "-q", str(root), str(caller))
        caller_branch = git(caller, "symbolic-ref", "HEAD")
        before = settle(caller)
        prepare(output=temp / "git-dir-requests", env=dict(
            os.environ, GIT_DIR=str(caller / ".git"), GIT_WORK_TREE=str(caller), GIT_INDEX_FILE=str(caller / ".git/index")))
        assert read(temp / "git-dir-requests/litert-lm-v0.21.0/REQUEST.json")["base"] == base
        assert git(caller, "symbolic-ref", "HEAD") == caller_branch and tree_state(caller) == before
        case("an inherited GIT_DIR, GIT_WORK_TREE or GIT_INDEX_FILE does not reach the repository it names")
        assert "already prepared:" in prepare(expected=0)
        case("running twice keeps the existing request")

        prepare(source=blocked, extra=("--upstream", upstream, "--only", "llama.cpp"))
        llama_folder = out / "llama.cpp-b200"
        req = read(llama_folder / "REQUEST.json")
        assert req["beside"]["twins"] == 1 and req["move"]["patch"] is None
        assert req["platforms"]["android"]["reasons"]["runs a side build (b100-gpu)"] == 1
        assert req["platforms"]["android"]["reasons"]["session anchor line"] == 1
        assert "+" + LLAMA + " engine-build=b200 beside=b200" in (llama_folder / "beside.patch").read_text()
        assert "anchor.gguf anchor=1 engine-build" not in (llama_folder / "beside.patch").read_text()
        case("llama.cpp queues Android CPU twins, none for a session anchor, without a move writer")
        prepare(source=blocked, extra=("--upstream", upstream, "--only", "executorch"))
        et_folder = out / "executorch-v1.6.0"
        req = read(et_folder / "REQUEST.json")
        assert req["beside"]["twins"] == 2 and req["beside"]["validator"]["rc"] == 0, req["beside"]
        assert req["beside"]["files"] == {"matrices/mac.cells": 1, "matrices/mac-r1.cells": 1}
        assert req["platforms"]["mac"]["reasons"] == {
            "no mac_llama_main_mlx_sha256 for v1.6.0 in ops/beside-pins.json": 2}
        assert (et_folder / "beside.patch").read_text().count("+" + ET + " beside=v1.6.0") == 2
        case("ExecuTorch queues a Mac twin in the part and its rung, only for a registered runner")
        rungs = temp / "rungs"
        git(temp, "clone", "-q", str(root), str(rungs))
        git(rungs, "apply", "--index", str(et_folder / "beside.patch"))
        run([sys.executable, "scripts/validate_cells.py", "--check-rungs"], rungs)
        case("the queued ExecuTorch twins keep the Mac rungs a partition of their part")
        older = temp / "older"
        git(temp, "clone", "-q", str(root), str(older))
        git(older, "rm", "-q", "ops/beside-pins.json")
        commit(older, "A checkout from before the beside registry")
        said = prepare(output=temp / "older-requests", source=blocked, target=older,
                extra=("--upstream", upstream, "--only", "executorch"), expected=version_trigger.NOTHING_TO_RUN)
        assert "0 of 4 lines can run it beside the pin: 4 no runners for v1.6.0 in ops/beside-pins.json\n" in said
        case("a checkout without ops/beside-pins.json queues no Mac twin")

        queued = temp / "queued"
        git(temp, "clone", "-q", str(root), str(queued))
        git(queued, "apply", "--index", str(folder / "beside.patch"))
        commit(queued, "Already queued")
        prepare(output=temp / "idempotent", target=queued)
        req = read(temp / "idempotent/litert-lm-v0.21.0/REQUEST.json")
        assert req["beside"]["patch"] is None and req["beside"]["twins"] == 0
        assert req["platforms"]["android"]["already_queued"] == 3
        case("existing adjacent twins are counted without duplication")
        reordered = temp / "reordered"
        git(temp, "clone", "-q", str(root), str(reordered))
        cells = reordered / "matrices/android.cells"
        cells.write_bytes(cells.read_bytes().replace(
            (CPU + "\r\n").encode(),
            (CPU + "\r\n" + CPU.replace(" backend=cpu", " beside=v0.21.0 backend=cpu engine-build=v0.21.0")
             + " runs=2\r\n").encode(), 1))
        commit(reordered, "A twin with its options in another order")
        prepare(output=temp / "reordered-requests", target=reordered)
        req = read(temp / "reordered-requests/litert-lm-v0.21.0/REQUEST.json")
        assert req["beside"]["twins"] == 2 and req["platforms"]["android"]["already_queued"] == 1
        assert req["beside"]["validator"]["rc"] == 0, req["beside"]["validator"]
        case("a twin already present as the same cell (other option order, other runs=) is not queued again")

        same_files = put(temp, "upstream-b201.json", {"llama.cpp": "b201"})
        copied = temp / "copied-build"
        git(temp, "clone", "-q", str(root), str(copied))
        pins = read(copied / "android/engine-pins.json")
        # another launcher hash, but b200's libraries: the libraries tell the releases apart
        pins["llama.cpp"]["b201"] = dict(build("b200"), litert_lm_main_sha256="f" * 64)
        put(copied, "android/engine-pins.json", pins)
        commit(copied, "b201 registered with b200's libraries")
        nothing = version_trigger.NOTHING_TO_RUN
        said = prepare(output=temp / "b201", source=blocked, target=copied, expected=nothing,
                       extra=("--upstream", same_files, "--only", "llama.cpp"))
        assert "1 side build b201 has the same files as b200: its records would not stamp b201" in said, said
        case("an Android side build with another build's libraries is not queued")
        partial = temp / "partial-build"
        git(temp, "clone", "-q", str(root), str(partial))
        pins = read(partial / "android/engine-pins.json")
        pins["android_pins"]["llama.cpp"] = "b100"
        pins["llama.cpp"]["b201"] = {"llama_bench_sha256": "1" * 64}
        put(partial, "android/engine-pins.json", pins)
        commit(partial, "b201 registered with one tool only")
        said = prepare(output=temp / "partial", source=blocked, target=partial, expected=nothing,
                       extra=("--upstream", same_files, "--only", "llama.cpp"))
        assert "1 the b201 entry in android/engine-pins.json has no litert_lm_main_sha256, so_files" in said, said
        case("an Android side build missing a hash the pinned build records is not queued")
        b200 = build("b200")
        for label, change, reason in [
                ("null-hash", lambda pins: pins["llama.cpp"].update(b201=dict(build("b201"), litert_lm_main_sha256=None)),
                 "the b201 entry in android/engine-pins.json has no litert_lm_main_sha256"),
                ("overlap", lambda pins: pins["llama.cpp"].update(b201=dict(
                    b200, so_files=dict(b200["so_files"], **{"libextra.so": "2" * 64}))),
                 "side build b201 holds b200's registered files: its records could stamp b200 instead of b201"),
                ("phones-ahead", lambda pins: pins["android_pins"].update({"llama.cpp": "b201"}) or
                 pins["llama.cpp"].update(b201=build("b201")),
                 "Android already runs b201 (android_pins in android/engine-pins.json)"),
                ("no-pinned-entry", lambda pins: pins["android_pins"].update({"llama.cpp": "b150"}) or
                 pins["llama.cpp"].update(b201=build("b201")),
                 "no entry for the pinned Android llama.cpp build in android/engine-pins.json to compare with")]:
            registry = temp / f"registry-{label}"
            git(temp, "clone", "-q", str(root), str(registry))
            pins = read(registry / "android/engine-pins.json")
            change(pins)
            put(registry, "android/engine-pins.json", pins)
            commit(registry, label)
            said = prepare(output=temp / f"registry-{label}-requests", source=blocked, target=registry, expected=nothing,
                           extra=("--upstream", same_files, "--only", "llama.cpp"))
            assert f"1 {reason}" in said, (label, said)
        case("no twin for a null hash, a build holding another's files, a build the phones already run, "
             "or a pin with no entry")
        unpinned = temp / "unpinned-runner"
        git(temp, "clone", "-q", str(root), str(unpinned))
        lock = read(unpinned / "environment.lock.json")
        del lock["arms"]["executorch"]["mac"]
        put(unpinned, "environment.lock.json", lock)
        commit(unpinned, "No pinned Mac runner")
        said = prepare(output=temp / "unpinned-requests", source=blocked, target=unpinned, expected=nothing,
                       extra=("--upstream", upstream, "--only", "executorch"))
        assert "2 no pinned llama_main (xnnpack) runner in environment.lock.json to compare with" in said, said
        case("a Mac twin is not queued when the lock has no pinned runner to compare with")
        several = temp / "several-passes"
        git(temp, "clone", "-q", str(root), str(several))
        lock = read(several / "environment.lock.json")
        lock["arms"]["executorch"]["mac"]["binaries"]["et_llama_passes"] = {"sha256": "c" * 64}
        put(several, "environment.lock.json", lock)
        commit(several, "The program for several passes is pinned")
        said = prepare(output=temp / "several-passes-requests", source=blocked, target=several, expected=nothing,
                       extra=("--upstream", upstream, "--only", "executorch"))
        assert "2 no mac_et_llama_passes_sha256 for v1.6.0 in ops/beside-pins.json" in said, said
        case("a Mac twin runs the program for several passes once the lock pins one")
        pinned_runner = temp / "pinned-runner"
        git(temp, "clone", "-q", str(root), str(pinned_runner))
        put(pinned_runner, "ops/beside-pins.json", {"executorch": {"v1.6.0": {"mac_llama_main_sha256": "e" * 64}}})
        commit(pinned_runner, "The beside runner is the pinned runner")
        said = prepare(output=temp / "pinned-runner-requests", source=blocked, target=pinned_runner, expected=nothing,
                       extra=("--upstream", upstream, "--only", "executorch"))
        assert "2 the mac_llama_main_sha256 registered for v1.6.0 is the pinned runner" in said, said
        case("a Mac beside runner that is the pinned runner is not queued")

        log = temp / "checks.txt"
        result = trigger("checks", root, "--log", log, expected=1)
        assert "PASS python -c" in result and "FAIL(7) exit 7" in result and "PASS echo multiline" in result
        assert "FAIL(5) echo block" in result  # the block's last line decides its result
        assert "checks: 2 passed, 2 failed, 4 total" in result and log.read_text() == result
        assert "\nmultiline" not in result  # a passing step's output stays out of the report
        case("checks run single-line and block steps, every line of a block, and retain failures")
        folded = put(temp, "folded.yml", "jobs:\n  t:\n    steps:\n      - run: >\n          echo folded\n")
        result = trigger("checks", root, "--workflow", folded, expected=2)
        assert "unsupported block scalar" in result
        case("checks refuse a folded run step instead of running it as text")
        flow = put(temp, "flow.yml", "jobs:\n  t:\n    steps:\n      - {run: exit 0}\n")
        assert "a run key this reader does not understand" in trigger("checks", root, "--workflow", flow, expected=2)
        case("checks refuse a run key they cannot read instead of skipping it")
        commented = put(temp, "commented.yml", "jobs:\n  t:\n    steps:\n      - run: 'exit 0' # a comment\n"
                        "      - run: \"exit 3\"  # another\n      - run: exit 0 # plain\n")
        result = trigger("checks", root, "--workflow", commented, expected=1)
        assert "checks: 2 passed, 1 failed, 3 total" in result and "FAIL(3) exit 3" in result
        case("checks read quoted and plain run values with a trailing comment")
        directory = put(temp, "directory.yml", "jobs:\n  t:\n    steps:\n      - run: test -f environment.lock.json\n"
                        "        working-directory: matrices\n")
        assert "does not apply" in trigger("checks", root, "--workflow", directory, expected=2)
        case("checks refuse a step key they do not apply instead of running the step elsewhere")
        module = "made_up_for_the_checks"
        installs = put(temp, "installs.yml", "jobs:\n  one:\n    steps:\n      - run: python -m pip --version\n"
                       f"      - run: python -c 'import pathlib, site; pathlib.Path(site.getsitepackages()[0], \"{module}.py\").touch()'\n"
                       f"      - run: python3 -c 'import {module}'\n")
        assert "checks: 3 passed, 0 failed, 3 total" in trigger("checks", root, "--workflow", installs)
        run([sys.executable, "-c", f"import {module}"], temp, expected=1)
        case("a step installs a package into the checks' own Python, which has pip, and not into the computer's")
        macs = temp / "checks-macs"
        git(temp, "clone", "-q", str(root), str(macs))
        put(macs, ".github/workflows/data-pipeline.yml", "jobs:\n  one:\n    runs-on: ubuntu-latest\n    steps:\n      - run: exit 3\n"
            "  two:\n    runs-on: macos-15\n    steps:\n      - run: exit 4\n      - run: exit 0\n      - run: test ! -e added\n"
            "      - run: echo '  FAIL a'; test ! -e added || echo '  FAIL b'; exit 5\n")
        commit(macs, "Two jobs, one of them on a Mac")
        without = git(macs, "rev-parse", "HEAD").strip()
        put(macs, "added", "x\n")
        commit(macs, "A file that two steps do not like")
        only, more = "test ! -e added", "echo '  FAIL a'; test ! -e added || echo '  FAIL b'; exit 5"
        for system, passed, failed, away in (("linux", (2, 1), (["exit 3"], ["exit 3", only, more]), (["exit 4", more], ["exit 4"])),
                                             ("darwin", (2, 1), (["exit 3", "exit 4", more], ["exit 3", "exit 4", only, more]), (None, None))):
            place = temp / f"checks-macs-{system}"
            (place / "said").mkdir(parents=True)
            with mock.patch.object(version_trigger.sys, "platform", system), contextlib.redirect_stdout(io.StringIO()):
                got = version_trigger.check_trees(macs, {"base": without, "beside": "HEAD"}, place, place / "said")
            for tree, green, red, not_here in zip(("base", "beside"), passed, failed, away):
                assert (got[tree]["passed"], got[tree]["failed_steps"], got[tree].get("not_here"), got[tree]["total"]) == (green, red, not_here, 5), (
                    system, tree, got[tree])
            assert got["beside"]["new_failures"] == [only, f"{more}: b"], (system, got)
            said = (place / "said/checks-beside.txt").read_text()
            for told in ("cannot run here, CI runs it where it can: exit 4\n", "checks: 1 passed, 3 failed, 1 cannot run here, 5 total\n"):
                assert (told in said) == (system == "linux"), said
        case("a red step of a Mac's job says nothing on another computer, and counts there too when it is red with the part alone")
        without_powershell(temp, root, case)
        mains_own_red(temp, root, case)
        next_line = put(temp, "next-line.yml", "jobs:\n  t:\n    steps:\n      - run:\n          exit 7\n")
        assert "not read" in trigger("checks", root, "--workflow", next_line, expected=2)
        case("checks refuse a run value written on the lines after its key")
        continued = put(temp, "continued.yml", "jobs:\n  t:\n    steps:\n      - run: true\n          && exit 7\n")
        assert "continued on the next line" in trigger("checks", root, "--workflow", continued, expected=2)
        case("checks refuse a plain run value continued on the next line")
        interrupt = put(temp, "interrupt.yml", "jobs:\n  t:\n    steps:\n      - run: python3 -c 'import signal, sys; "
                        "sys.exit(signal.SIG_IGN in (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGHUP)))'\n")
        ignored = subprocess.run([sys.executable, str(TRIGGER), "checks", str(root), "--workflow", str(interrupt)],
                                 cwd=temp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 preexec_fn=lambda: [signal.signal(n, signal.SIG_IGN) for n in (signal.SIGINT, signal.SIGHUP)])
        assert ignored.returncode == 0 and "checks: 1 passed" in ignored.stdout, ignored.stdout
        case("checks give each step the default SIGINT and SIGHUP even when started with them ignored")
        before = settle(root)
        result = trigger("run", "--root", root, "--index", index, "--out", temp / "tmpdir-requests", "--date", DAY,
                         "--pin-bump", fake, "--no-checks", expected=2, env=dict(os.environ, TMPDIR=str(root)))
        assert "must be outside the checkout" in result and tree_state(root) == before
        case("run refuses a work directory inside the root without writing there")
        jobs = temp / "jobs"
        git(temp, "clone", "-q", str(root), str(jobs))
        put(jobs, ".github/workflows/data-pipeline.yml", JOBS)
        commit(jobs, "Two jobs")
        prepare(output=temp / "checked", target=jobs, checks=True)
        checked = temp / "checked/litert-lm-v0.21.0"
        req = read(checked / "REQUEST.json")
        on_beside = 'grep -q "beside=v0.21.0" matrices/android.cells'
        on_move = """grep -q '"tag": "v0.21.0"' environment.lock.json"""
        # Each tree is the one its name says: only the beside tree holds the twins, only the move tree
        # the new pin; the second job does not see the first job's marker (a fresh checkout per job).
        took = {tree: checks.pop("took") for tree, checks in req["checks"].items()}
        assert all(len(rows) == 6 and rows[0][1] >= rows[5][1] for rows in took.values()), took
        assert req["checks"]["base"] == dict(passed=4, failed=2, total=6, log="checks-base.txt",
                                             failed_steps=[on_beside, on_move])
        assert req["checks"]["beside"] == dict(passed=5, failed=1, total=6, log="checks-beside.txt",
                                               failed_steps=[on_move], new_failures=[], untold=[on_move])
        assert req["checks"]["move"] == dict(passed=5, failed=1, total=6, log="checks-move.txt",
                                             failed_steps=[on_beside], new_failures=[], untold=[on_beside])
        assert "Failing here but passing on the base: 0" in (checked / "SUMMARY.md").read_text()
        case("run checks the base, beside and move trees, each job from a fresh checkout")

        apply_root = temp / "approved-target"
        git(temp, "clone", "-q", str(root), str(apply_root))

        def apply(part="beside", expected=0, target=apply_root):
            return trigger("apply", folder, "--checkout", target, "--part", part, expected=expected)

        apply(expected=2)
        assert git(apply_root, "status", "--porcelain") == ""
        case("apply requires the person's word")
        request_now = read(folder / "REQUEST.json")
        nameless = dict(by="", note="", at="", patches={name: request_now[part]["sha256"] for part, name in
                                                         (("beside", "beside.patch"), ("move", "move.patch"))},
                        request_sha256=hashlib.sha256((folder / "REQUEST.json").read_bytes()).hexdigest())
        put(folder, "WORD.json", nameless)
        assert "must name the person" in apply(expected=2)
        assert git(apply_root, "status", "--porcelain") == ""
        (folder / "WORD.json").unlink()
        case("apply refuses a word that names no person")
        trigger("approve", folder, "--by", "Fixture Reviewer", "--note", "Reviewed")
        trigger("approve", folder, "--by", "Second Reviewer", expected=2)
        patch = folder / "beside.patch"
        saved = patch.read_bytes()
        patch.write_bytes(saved + b"\n")
        apply(expected=2)
        assert git(apply_root, "status", "--porcelain") == ""
        patch.write_bytes(saved)
        case("approval refuses a second word and tampered patches")
        request_path = folder / "REQUEST.json"
        saved = request_path.read_bytes()
        request_path.write_bytes(saved + b"\n")
        apply(expected=2)
        request_path.write_bytes(saved)
        case("approval binds the request bytes")
        later = temp / "later"
        git(temp, "clone", "-q", str(root), str(later))
        put(later, "notes.txt", "another commit on top of the base\n")
        commit(later, "Unrelated")
        git(later, "apply", "--check", str(folder / "beside.patch"))  # the patch itself would still apply
        assert "HEAD differs from the request's base outside results/ (notes.txt)" in apply(expected=2, target=later)
        assert git(later, "status", "--porcelain") == ""
        case("beside apply refuses a main that changed outside results/ since the request")
        another = temp / "another-history"
        git(temp, "clone", "-q", str(root), str(another))
        git(another, "checkout", "-q", "--orphan", "fresh")
        commit(another, "The same tree, another history")
        assert "HEAD does not come after the request base" in apply(expected=2, target=another)
        case("beside apply refuses another history")
        nightly = temp / "nightly"
        git(temp, "clone", "-q", str(root), str(nightly))
        for night in (1, 2):
            put(nightly, f"results/raw/night-{night}/SESSION.json", {})
            head = commit(nightly, f"results {night}")
        apply(target=nightly)
        assert git(nightly, "rev-parse", "HEAD") == head and (nightly / "matrices/android.cells").read_bytes() == expected
        assert git(nightly, "diff", "--cached", "--name-only").splitlines() == ["android/engine-pins.json", "matrices/android.cells"]
        commit(nightly, "The beside part")
        put(nightly, "results/raw/night-3/SESSION.json", {})
        commit(nightly, "results 3")
        apply("move", target=nightly)
        assert (nightly / "matrices/android.cells").read_bytes() == original
        commit(nightly, "The move")
        put(nightly, "results/raw/night-4/SESSION.json", {})
        commit(nightly, "results 4")
        assert "the pin is on v0.21.0 here" in apply(target=nightly) and git(nightly, "status", "--porcelain") == ""
        case("both parts go on after commits that touch results/ alone")

        # a machine whose list follows the pin: the move is prepared ahead of its first run, and goes on after it
        machine = temp / "machine"
        git(temp, "clone", "-q", str(root), str(machine))
        schedule = read(machine / "ops/dashboard-v1/schedule.json")
        schedule["devices"]["pc"] = {"platform": "windows", "parts": [{"tag": "chat", "cells": "matrices/windows.cells"}]}
        put(machine, "ops/dashboard-v1/schedule.json", schedule)
        put(machine, "matrices/windows.cells", "".join(
            f"windows litert-lm example/model short-chat backend={backend} context-tokens=2048 file=model.litertlm\n" for backend in ("cpu", "gpu")))
        put(machine, "windows/engine-pins.json", {"windows_pins": {"litert-lm": "v0.19.0"}, "litert-lm": {"v0.21.0": {"tag": "v0.21.0"}}})
        columns = "platform,runtime,engine_version,decode_tps\n"
        put(machine, "results/summary/device-runs.csv", columns)
        commit(machine, "A list for Windows")
        prepare(output=temp / "requests-machine", target=machine)
        asked = temp / "requests-machine/litert-lm-v0.21.0"
        assert read(asked / "REQUEST.json")["move"]["patch"] == "move.patch"
        trigger("approve", asked, "--by", "Somebody")
        move = lambda expected: trigger("apply", asked, "--checkout", machine, "--part", "move", expected=expected)
        assert "the pin does not move to v0.21.0 yet: Windows has not measured v0.21.0 yet" in move(2)
        assert git(machine, "status", "--porcelain") == ""
        phones = temp / "machine-beside"
        git(temp, "clone", "-q", str(machine), str(phones))
        trigger("apply", asked, "--checkout", phones, "--part", "beside")       # the lines beside the pin wait for nobody
        put(machine, "results/summary/device-runs.csv", columns + "windows,litert-lm-cpu,v0.21.0,9.9\n")
        commit(machine, "The first run there")
        assert "Windows has no run of v0.21.0 on its GPU yet" in move(0)
        assert read(machine / "android/engine-pins.json")["android_pins"]["litert-lm"] == "v0.21.0"
        case("the move is prepared before a machine has measured the release, and applied only after")

        # the checks: a small workflow of this tree, one step of which turns red with the lines beside
        step = "      - run: '! grep -q \"beside=v0.21.0\" matrices/android.cells'\n"
        for name, workflow, said, code in (
                ("red", "jobs:\n  one:\n    steps:\n      - run: exit 7\n" + step, "fails only with it: ! grep -q", 3),
                ("twin", "jobs:\n  one:\n    steps:\n      - run: |\n          true\n          exit 7\n      - run: |\n          true\n"
                 "          ! grep -q beside=v0.21.0 matrices/android.cells\n", "fails only with it: true", 3),
                ("known", "jobs:\n  one:\n    steps:\n      - run: exit 7\n      - run: true\n", "", 0)):
            made = temp / f"checks-{name}"
            git(temp, "clone", "-q", str(root), str(made))
            put(made, ".github/workflows/data-pipeline.yml", workflow)
            commit(made, "Another workflow")
            prepare(output=temp / f"requests-{name}", target=made, checks=True)
            asked = temp / f"requests-{name}/litert-lm-v0.21.0"
            approved = trigger("approve", asked, "--by", "Somebody")
            assert ("apply will refuse the beside part, a check fails only with it" in approved) == bool(code), approved
            result = trigger("apply", asked, "--checkout", made, "--part", "beside", expected=code)
            assert said in result and ("its checks are red" in result) == bool(code), result
            assert bool(git(made, "status", "--porcelain")) == (not code)
            assert "The pin cannot move yet" not in (asked / "SUMMARY.md").read_text()
        case("a check that turns red with the change stops apply with an exit code of its own; one that is red on main does not")
        moved = temp / "checks-moved"
        git(temp, "clone", "-q", str(root), str(moved))
        put(moved, ".github/workflows/data-pipeline.yml",
            "jobs:\n  one:\n    steps:\n      - run: '! grep -q v0.21.0 environment.lock.json'\n")
        commit(moved, "A step that is red with the pin moved")
        prepare(output=temp / "requests-moved", target=moved, checks=True)
        asked = temp / "requests-moved/litert-lm-v0.21.0"
        assert ("The pin cannot move yet, a check fails only with it: ! grep -q v0.21.0 environment.lock.json. The lines beside it do not wait for that."
                in (asked / "SUMMARY.md").read_text())
        approved = trigger("approve", asked, "--by", "Somebody")
        assert "apply will refuse the move part" in approved and "the beside part" not in approved, approved
        trigger("apply", asked, "--checkout", moved, "--part", "beside")
        commit(moved, "The lines beside the pin")
        assert "its checks are red" in trigger("apply", asked, "--checkout", moved, "--part", "move", expected=3)
        case("a move of the pin with a red check is said and refused; the lines beside the pin go on")
        put(temp, "said/checks.log", "")
        good = dict(passed=3, failed=0, total=3, failed_steps=[], new_failures=[], log="checks.log")
        bad = dict(good, passed=2, failed=1, failed_steps=["one"], new_failures=["one"])
        for beside, move, said in ((good, bad, "The pin cannot move yet, a check fails only with it: one. The lines beside it do not wait for that."),
                                   (bad, bad, "The pin cannot move yet, a check fails only with it: one.\n"), (bad, good, None), (good, good, None)):
            version_trigger.summary(temp / "said", dict(read(asked / "REQUEST.json"), checks=dict(base=good, beside=beside, move=move)), temp)
            text = (temp / "said/SUMMARY.md").read_text()
            assert said in text if said else "The pin cannot move yet" not in text, (said, text)
        none = dict(read(asked / "REQUEST.json"), move=dict(version_trigger.NO_MOVE, reason="by hand"), checks=dict(base=good, beside=good, move=None))
        version_trigger.summary(temp / "said", none, temp)
        assert "The pin cannot move yet" not in (temp / "said/SUMMARY.md").read_text()
        case("the summary says that the lines beside go on only when their own checks are green, and nothing of a move that is not there")
        away = temp / "requests-away/litert-lm-v0.21.0"
        shutil.copytree(asked, away, ignore=shutil.ignore_patterns("WORD.json"))
        request = read(away / "REQUEST.json")
        request["checks"]["beside"]["not_here"] = ["needs a Mac"]
        (away / "REQUEST.json").write_text(json.dumps(request))
        said = trigger("approve", away, "--by", "Somebody")
        assert "says nothing of the beside part, cannot run here, CI runs it where it can: needs a Mac\n" in said, said
        case("who approves reads which steps could not run on this computer")
        # a step whose runs are red as the file `red` says, a line each: tree and number of the run there, then the cases it names, each
        # with values that differ from run to run; it leaves a file in its TMPDIR
        now_and_then = """jobs:
  one:
    steps:
      - run: |
          : red now and then
          [ ! -e "$TMPDIR/left" ] || exit 9
          tree=main; ! grep -q beside=v0.21.0 matrices/android.cells || tree=beside
          ! grep -q '"tag": "v0.21.0"' environment.lock.json || tree=move
          echo run >> "$MARKS/$tree"; n=$(grep -c run "$MARKS/$tree")
          grep -qw "$tree$n" "$MARKS/red" || exit 0
          touch "$TMPDIR/left"
          ! grep -qx "$tree$n killed" "$MARKS/red" || { echo "  FAIL half of 1"; kill -TERM $$; }
          for one in $(sed -n "s/^$tree$n //p" "$MARKS/red"); do echo "  FAIL $one of 7 in $TMPDIR/x (got $RANDOM)"; done
          seq 20; exit 1
"""
        now, step = temp / "checks-now-and-then", ": red now and then"
        git(temp, "clone", "-q", str(root), str(now))
        put(now, ".github/workflows/data-pipeline.yml", now_and_then)
        commit(now, "A step that is red now and then")
        F, P, K = "FAIL(1)", "PASS", "FAIL(signal 15)"
        always, name_b = "beside1 a;beside2 a;beside3 a", f"{step}: b of # in <path>"
        # name, the red runs, what stays against the part, what was not red every time (with the part, without it), runs on main and beside
        for name, red, new, unsteady, runs in (
                ("once", "beside1 a", [], ([F, P], [P]), (1, 2)),
                ("twice", "beside1 a;beside2 a", [], ([F, F, P], [P]), (1, 3)),
                ("always", always, [step], None, (2, 3)),
                ("main-late", always + ";main2 a", [step], None, (2, 3)),       # main's run at the end takes nothing off
                ("main-early", always + ";main1 a", [step], None, (2, 3)),      # nor does the one beside the others, green by itself
                ("both-once", "main1 a;beside1 a", [], ([F, P], [F, P]), (2, 2)),
                ("on-main", "main1 a b;main2 a b;beside1 b", [], None, (2, 1)),
                ("case", "main1 a;main2 a;beside1 a b;beside2 b a;beside3 a b", [name_b], None, (2, 3)),
                ("case-once", "main1 a;main2 a;beside1 a b;beside2 a", [], ([F, F], [F, F]), (2, 2)),
                ("case-moves", "main1 a;main2 a;beside1 a b;beside2 a c;beside3 a d", [f"{step}: d of # in <path>"], None, (2, 3)),
                ("case-main-once", "main1 a b;main2 a;beside1 a b;beside2 a b;beside3 a b", [name_b], None, (2, 3)),
                ("no-case", "main1;main2;beside1", [], None, (2, 1)),
                # a signal from outside: that run says nothing, in either tree, and the next one takes its place
                ("killed", "beside1 killed", [], ([K, P], [P]), (1, 2)),
                ("killed-breaks", "main1 a;main2 a;beside1 killed;beside2 a b;beside3 a b;beside4 a b", [name_b], None, (2, 4)),
                ("killed-main", "main1 killed;main2 a;main3 a;beside1 a b;beside2 a b;beside3 a b", [name_b], None, (3, 3)),
                ("killed-main-later", "main1 a;main2 killed;main3 a;beside1 a", [], None, (3, 1))):
            marks = temp / f"marks-{name}"
            marks.mkdir()
            put(marks, "red", red.replace(";", "\n") + "\n")
            prepare(output=temp / f"requests-{name}", target=now, checks=True, env=dict(os.environ, MARKS=str(marks)))
            request = temp / f"requests-{name}/litert-lm-v0.21.0"
            checks = read(request / "REQUEST.json")["checks"]
            got, main = checks["beside"], checks["base"]
            assert tuple((marks / tree).read_text().count("run") for tree in ("main", "beside", "move")) == (*runs, 1), name
            assert got["new_failures"] == new and got["failed"] == (name != "killed"), (name, got)
            row = unsteady and {"step": step, "with it": unsteady[0], "without it": unsteady[1],
                                **({"cases": ["b of # in <path>"]} if name == "case-once" else {})}
            if name == "killed":
                row.pop("without it")       # green in the end, so main did not run again
            assert "unfinished" not in got, (name, got)
            assert got.get("unsteady") == ([row] if row else None), (name, got)
            assert got.get("untold") == ([step] if name == "no-case" else None), (name, got)
            twice = name != "both-once" and name != "main-early" and "main1" in red
            assert (main["failed"], "unsteady" in main) == (twice, "main1" in red and not twice), (name, main)
            report = (request / "checks-beside.txt").read_text()
            assert "      FAIL " in report or name == "no-case", report     # twenty lines before the end
            assert ("again without it: FAIL(1)" in report) == (name == "main-late")
            approved = trigger("approve", request, "--by", "tester")
            for told in (approved, (request / "SUMMARY.md").read_text()):
                assert (f"red on main as well, its cases cannot be told apart: {step}" in told) == (name == "no-case"), told
                assert (f"not red every time: {step}{': b of # in <path>' if name == 'case-once' else ''} (with it " in told) == bool(row), told
            assert ("apply will refuse" in approved) == bool(new), approved
            said = trigger("apply", request, "--checkout", now, "--part", "beside", expected=3 if new else 0)
            assert not new or f"fails only with it: {new[0]}" in said, said
            git(now, "reset", "-q", "--hard")
        case("a check that is red with the change alone runs again: only a green run with the change takes it off, a red one without does not")
        case("a check that is red on main too runs there again first; green then, it speaks against the change that breaks it each time")
        case("a check that is red on main too is compared case by case: one that fails only with the change stops it")
        # two waves: what was short in the last request runs first, and a change that is red there does not begin the long ones
        waves, tell = temp / "checks-waves", 'echo {0} >> "$MARKS/begun"; {1}'
        beside, move = "grep -q beside=v0.21.0 matrices/android.cells", """grep -q '"tag": "v0.21.0"' environment.lock.json"""
        steps = dict(broken=f"! {beside}", second=f"! {beside}", known="exit 7", fine="true", long="true", new="true", moved=f"! {move}")
        git(temp, "clone", "-q", str(root), str(waves))
        put(waves, ".github/workflows/data-pipeline.yml", "jobs:\n  one:\n    steps:\n" + "".join(
            f"      - run: |\n          : {name}\n          {tell.format(name, line)}\n" for name, line in steps.items()))
        commit(waves, "Short and long steps")
        short, both = dict.fromkeys(("broken", "second", "known", "fine"), 2), ("beside", "move")
        for name, lengths, begun, waiting in (
                ("first-red", short | dict(long=300), {"base": 7, "beside": 4, "move": 7}, 3),
                ("one-short", dict(fine=2, broken=300), {"base": 7, "beside": 7, "move": 7}, None),
                ("all-red", short | dict(moved=29, long=30), {"base": 5, "beside": 5, "move": 5}, 2),
                ("no-lengths", {}, {"base": 7, "beside": 7, "move": 7}, None)):
            requests, marks = temp / f"requests-{name}", temp / f"marks-{name}"
            marks.mkdir()
            for age, took in enumerate(([], [[f": {step}", seconds, 0] for step, seconds in lengths.items()], [[": broken", 300, 0]])):
                old = put(requests, f"litert-lm-v0.{age}.0/REQUEST.json", {"checks": {
                    "base": {"took": [[step, seconds + 90, busy] for step, seconds, busy in took]}, "beside": {"took": took}, "move": None}})
                os.utime(old, (time.time() - age * 60 - 60,) * 2)
            if not lengths:
                shutil.rmtree(requests / "litert-lm-v0.2.0")
            for damaged, text in (("half", '{"checks": {"base": {"took": [[": fine", 1'), ("bare", "{}\n"), ("odd", '{"checks": {"base": {"took": [1]}}}\n')):
                (requests / damaged).mkdir()
                (requests / damaged / "REQUEST.json").write_text(text)
            prepare(output=requests, target=waves, checks=True, env=dict(os.environ, MARKS=str(marks)))
            request = requests / "litert-lm-v0.21.0"
            checks = read(request / "REQUEST.json")["checks"]
            assert {tree: row["total"] for tree, row in checks.items()} == begun, (name, checks)
            assert checks["beside"]["new_failures"] == [": broken", ": second"] and checks["move"]["new_failures"] == [": moved"] * (
                begun["move"] > 4), (name, checks)
            assert checks["beside"].get("not_begun") == waiting, (name, checks)
            ran = (marks / "begun").read_text().split()
            assert ran.count("long") == (0 if name == "all-red" else 2 if waiting else 3), (name, ran)
            if name == "first-red":     # no long step before the last short one
                assert set(ran[:ran.index("long")]) >= set(short) and min(map(ran.index, ("long", "new", "moved"))) >= 12, ran
            for part in both:
                said = trigger("apply", request, "--checkout", waves, "--part", part, expected=2)
                assert "word" in said.lower(), said
            told = (request / "SUMMARY.md").read_text()
            assert (f"not begun: {waiting} longer checks, as shorter ones are red" in told) == bool(waiting), told
            trigger("approve", request, "--by", "tester")
            said = trigger("apply", request, "--checkout", waves, "--part", "beside", expected=3)
            assert "fails only with it: : broken" in said and "fails only with it: : second" in said, said
        case("the checks that were short in the last request run first: a change that is red there does not begin the long ones")
        case("a step without a length is a long one, and what is red on main too does not end the checks")
        steps = [("one", name) for name in ("a", "b", "c", "d", "new", "e", "f")]
        lists = SimpleNamespace(steps=steps, lists=[[0], [1], [2, 3], [4], [5], [6]])
        assert version_trigger.in_waves(lists, dict(a=29, b=30, c=2, d=400, e=5, f=300)) == ([[0], [5]], [[4], [2, 3], [6], [1]])
        assert version_trigger.in_waves(lists, {}) == ([], [[0], [1], [2, 3], [4], [5], [6]])
        case("of the longer checks the longest begins first, and one without a length before it")
        named = version_trigger.cases
        assert named(F, b"  FAIL week: s26-75: at 02:00, 3 of 4 in /tmp/a-1/x (got 5040)\nERROR: test_a (m.Case) (size=5)\nran 2\nFAILED (failures=1)\n") == {
            "week: s26-75: at #:#, # of # in <path>": 1, "test_a (m.Case)": 1}
        crash = b"  FAIL a (1)\nTraceback (most recent call last):\n  File x\n    ok(1)\nValueError: x\n"
        assert named(F, crash) is None and named(F, crash + b"  ok  b\n") == {"a": 1}
        assert named("FAIL(timeout: 3 h)", b"FAIL a\n") is None and named(K, b"FAIL a\n") is None and named(F, b"-a\n+b\n") is None
        case("what a failing case is called has no values, paths and counts; a run that was cut off names none")
        case("a check that a signal ended runs again at once, on main and with the change, and what it then says is compared")
        whole = dict(passed=3, failed=0, total=3, failed_steps=[], new_failures=[])
        late = [{"step": "slow", "with it": ["FAIL(timeout: 3 h)", "PASS"], "without it": ["PASS"]}]
        for checks, said in ((dict(whole, passed=2, failed=1, failed_steps=["slow"], unfinished=["slow"], unsteady=late), []),
                             (dict(whole, passed=2, failed=1, failed_steps=["slow"], unfinished=["slow"]), ["did not finish: slow"]),
                             (dict(whole, passed=2, total=2), ["1 of 3 checks did not run"]), (None, ["no check of the beside part ran"]),
                             (dict(whole, passed=0, total=0), ["no check of the beside part ran"]), (whole, []), ("skipped", [])):
            before = dict(whole, passed=2, failed=1, failed_steps=["slow"]) if checks and "unfinished" in checks else whole
            assert version_trigger.red_checks({"checks": {"base": before, "beside": checks}}, "beside") == said, checks
        Limits, env = version_trigger.Limits, dict(os.environ)
        wide = Limits(idle=600, busy=600, wall=600, look=0.1)
        workflow = put(temp, "slow.yml", "jobs:\n  one:\n    steps:\n      - run: sleep 30\n      - run: true\n")
        slow = version_trigger.run_checks(root, workflow, wide._replace(idle=5))
        assert (slow["failed"], slow["unfinished"]) == (1, ["sleep 30"])
        assert [row[0] for row in slow["took"]] == ["sleep 30", "true"], slow
        # a step that gets little of the computer: a hundredth of a second of work, then a wait shorter than the limit, for longer than it
        little = f"""{shlex.quote(sys.executable)} -c '
import time
for _ in range(12):
    until = time.process_time() + 0.03
    while time.process_time() < until: pass
    time.sleep(0.25)'"""
        many = f"for i in 1 2 3 4 5 6 7 8; do {shlex.quote(sys.executable)} -c 'sum(range(3000000))'; done; sleep 0.3"
        for step, limits, said, least in (
                ("sleep 30", wide._replace(idle=5), "FAIL(timeout: no processor time for 0.00833 min)", 0),
                ("sleep 30 & sleep 30", wide._replace(idle=5), "FAIL(timeout: no processor time for 0.00833 min)", 0),
                ("while :; do :; done", wide._replace(busy=1), r"FAIL\(timeout: \d+ s of processor time\)", 1),
                ("while :; do sleep 0.05; done", wide._replace(idle=50, wall=1.8), "FAIL(timeout: 0.0005 h)", 0),
                (little, wide._replace(idle=8), P, 0), (many, wide, P, 0.2),
                ("kill -TERM $$", wide, K, 0), ("bash -c 'kill -KILL $$'; echo", wide, "FAIL(signal 9)", 0),
                ("kill -SEGV $$", wide, "FAIL(signal 11)", 0), ("exit 200", wide, "FAIL(200)", 0)):
            used = []
            got = version_trigger.run_step(step, temp, env, limits, used)[0]
            assert (got == said or re.fullmatch(said, got)) and used[0] >= round(least), (step, got, used)
        assert list(map(version_trigger.seconds_of, ("0:01.50", "12:03", "1:00:00", "2-01:00:00"))) == [1.5, 723, 3600, 176400]
        case("a check is ended when it hangs or runs wild, not when the computer gives it little; what a limit or a signal ended says so")
        case("a check that did not finish, or that did not run, stops it too")
        class Slow(version_trigger.Tree):
            """A tree with one step whose runs end as SAID says, one after the other."""
            def __init__(self, *said):
                self.steps, self.known, self.next = [("one", "sleep 30")], {}, iter(said)
                self.done, self.said = [(next(self.next), b"")], [[said[0]]]

            def run(self, number, limits, suffix=""):
                self.said[number].append(next(self.next))
                return self.said[number][-1], b""
        cut = "FAIL(timeout: 3 h)"
        for said, stays, runs in (((cut, cut, P), True, 2), ((cut, F, cut, P), True, 3), ((cut, F, P), False, 3), ((cut, P), False, 2)):
            tree = Slow(*said)
            assert tree.run_again(0, Slow(P, P), 1)[0] is stays and len(tree.said[0]) == runs, (said, tree.said)
        case("a check that is cut off by itself as well is not tried a third time")
        # two steps of each of the three trees wait for one another: they end only when all six run at the same time
        side_by_side = """jobs:
  one:
    steps:
      - run: sleep 1; touch "$RUNNER_TEMP/first"
      - run: test -e "$RUNNER_TEMP/first"
      - run: |
          touch "$MARKS/$$"; n=0
          until [ "$(ls "$MARKS" | wc -l)" -ge 6 ]; do n=$((n + 1)); [ $n -lt 600 ]; sleep 0.1; done
      - run: |
          touch "$MARKS/$$"; n=0
          until [ "$(ls "$MARKS" | wc -l)" -ge 6 ]; do n=$((n + 1)); [ $n -lt 600 ]; sleep 0.1; done
  two:
    steps:
      - run: test -z "$(git status --porcelain)"; python3 -c 'import os; assert os.stat("results/raw/one/a b.json").st_nlink > 1'
      - run: sleep 1; echo "# changed" >> matrices/android.cells
      - run: git diff --exit-code
"""
        wide, marks = temp / "checks-wide", temp / "marks-wide"
        git(temp, "clone", "-q", str(root), str(wide))
        put(wide, ".github/workflows/data-pipeline.yml", side_by_side)
        put(wide, "results/raw/one/a b.json", {})
        commit(wide, "Steps that need each other")
        marks.mkdir()
        prepare(output=temp / "requests-wide", target=wide, checks=True, extra=("--at-once", "8"), env=dict(os.environ, MARKS=str(marks)))
        for name, got in read(temp / "requests-wide/litert-lm-v0.21.0/REQUEST.json")["checks"].items():
            assert (got["failed_steps"], got["total"]) == (["git diff --exit-code"], 7) and not got.get("new_failures"), (name, got)
        case("three trees and their steps run side by side; a step that takes what an earlier one of its job made waits for it; "
             "their checkouts share the raw records")
        for script, code in (("echo >> 'results/raw/one/a b.json'", 2), ("echo > results/raw/one/new.json", 10)):
            put(wide, ".github/workflows/data-pipeline.yml", f"jobs:\n  one:\n    steps:\n      - run: {script}\n")
            commit(wide, "A step that writes below results/raw")
            said = prepare(output=temp / f"requests-writes-{code}", target=wide, checks=True, expected=code)
            assert ("a step of the checks wrote into a raw record, which all checkouts share: results/raw/one/a b.json" in said) == (code == 2), said
        case("a step that writes into a raw record, which every checkout shares, stops the run; one that adds a file does not")
        # told to end while five steps run side by side; and while main's red step runs again by itself, behind the three trees
        for name, step, count in (("stopped", 'echo > "$MARKS/$$" && exec sleep 600', 5),
                                  ("stopped-again", 'n=$(ls "$MARKS" | wc -l); echo > "$MARKS/$$"; [ $n -lt 3 ] || exec sleep 600; exit 1', 4)):
            put(wide, ".github/workflows/data-pipeline.yml", "jobs:\n  one:\n    steps:\n" + f"      - run: {step}\n" * (3 if count == 5 else 1))
            commit(wide, "Steps that take long")
            marks, work = temp / f"marks-{name}", temp / f"work-{name}"
            marks.mkdir()
            child = subprocess.Popen([sys.executable, "-B", str(TRIGGER), "run", "--root", str(wide), "--index", str(index), "--out",
                                      str(temp / f"requests-{name}"), "--date", DAY, "--pin-bump", str(fake), "--work", str(work),
                                      "--at-once", "5" if count == 5 else "1"],
                                     cwd=temp, env=dict(os.environ, MARKS=str(marks)), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            end = time.monotonic() + 120
            while len(list(marks.iterdir())) < count and time.monotonic() < end:
                time.sleep(0.1)
            time.sleep(0.5)
            child.send_signal(signal.SIGTERM)
            assert child.wait(timeout=60) == 2 and len(list(marks.iterdir())) == count and not list(work.iterdir()), name
            for mark in marks.iterdir():
                try:
                    os.kill(int(mark.name), 0)
                except ProcessLookupError:
                    continue
                raise AssertionError(f"step {mark.name} still runs")
        case("a run that is told to end during its checks ends the steps that run and begins no other")
        put(apply_root, "matrices/page.cells", "# dirty\n")
        apply(expected=2)
        git(apply_root, "restore", "matrices/page.cells")
        case("apply refuses tracked changes")
        git(apply_root, "update-index", "--assume-unchanged", "matrices/page.cells")
        put(apply_root, "matrices/page.cells", "# hidden\n")
        assert git(apply_root, "status", "--porcelain") == ""  # status itself does not see it
        assert "assume-unchanged" in apply(expected=2)
        git(apply_root, "update-index", "--no-assume-unchanged", "matrices/page.cells")
        git(apply_root, "restore", "matrices/page.cells")
        case("apply refuses a change that git status does not compare")
        apply()
        assert git(apply_root, "rev-parse", "HEAD") == base
        assert git(apply_root, "diff", "--cached", "--name-only").splitlines() == [
            "android/engine-pins.json", "matrices/android.cells"]
        assert (apply_root / "matrices/android.cells").read_bytes() == expected
        case("approved beside patch stages without committing")
        beside_head = commit(apply_root, "Reviewer commits beside part")
        apply("move")
        assert git(apply_root, "rev-parse", "HEAD") == beside_head
        assert set(git(apply_root, "diff", "--cached", "--name-only").splitlines()) == {
            "android/engine-pins.json", "environment.lock.json", "matrices/android.cells"}
        assert (apply_root / "matrices/android.cells").read_bytes() == original
        case("approved move applies on the committed beside tree")
        moved = temp / "moved-first"
        git(temp, "clone", "-q", str(root), str(moved))
        apply("move", target=moved)
        assert git(moved, "write-tree") == git(apply_root, "write-tree") == read(request_path)["move"]["tree"]
        commit(moved, "Reviewer commits the move, the beside part never applied")
        assert "the pin is on v0.21.0 here" in apply(target=moved) and git(moved, "status", "--porcelain") == ""
        case("the move applied first gives the same tree, and nothing is left for the beside part")
        other = temp / "neither"
        git(temp, "clone", "-q", str(root), str(other))
        put(other, "notes.txt", "neither the base nor the beside tree\n")
        commit(other, "Unrelated")
        assert "HEAD differs from the request's beside tree outside results/" in apply("move", expected=2, target=other)
        case("the move applies on the base or on the beside tree only")
        finder(temp, case)
        llama_builds(temp, root, prepare, case)
        llama_gpu(temp, root, prepare, case)
        llama_cpu_files(temp, root, prepare, case)
        stopped_runs(temp, root, prepare, case)
        rounds(temp, root, folder, prepare, trigger, case)


CASES = {part.__name__: part for part in (requests, apart)}


def main(names):
    for name in names:
        CASES[name]()
    return 0


if __name__ == "__main__":
    import in_parts
    sys.exit(in_parts.main(CASES, main))

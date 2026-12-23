#!/usr/bin/env python3
"""Offline tests for version trigger requests and their approval gate."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from unittest import mock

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
HEADER = ('# beside twins (2026-12-19): each line ending in beside=v0.21.0 runs the v0.21.0 release '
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
    gpu = dict(build("v0.21.0-pregpu"), engine_version="v0.21.0")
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
    (root / "scripts").mkdir()
    for name in ("validate_cells.py", "litertlm_npu_mac.py"):
        shutil.copyfile(SCRIPTS / name, root / "scripts" / name)
    put(root, ".github/workflows/data-pipeline.yml", WORKFLOW)
    base = commit(root, "Fixture")
    return root, base


def phone_weeks(temp, case):
    """Which phone runs which line beside, by the time its week has, and what the request says of it."""
    page, text, native, stress = ("matrices/page.cells", "matrices/dashboard-text-v1-android-t.cells",
                                  "matrices/dashboard-native-v1-android-s26.cells", "matrices/dashboard-stress-v1.cells")
    gpu, cpu, twins = GPU.replace("0.19.0", "0.20.0"), CPU + " exclude-on=nophone:no-memory", {}
    big = "android litert-lm example/big short-chat backend=cpu file=big.litertlm exclude-on=s26:no-memory"
    task = "android litert-lm example/cpu native-benchmark-1024x256 backend=cpu file=cpu.litertlm context-tokens=2048"
    long = "android llama.cpp example/long{} short-chat file=long.gguf runs=1"

    def twin(line, build="v0.21.0", left=""):
        if "exclude-on=" in line and left:
            line = line.replace("exclude-on=", f"exclude-on={left},") if left < "nophone" else line.replace(":", f",{left}:")
        elif left:
            return twin(line, build) + f" exclude-on={left}:no-time-in-the-week"
        return (line.replace("v0.20.0-pregpu", build) if "engine-build=" in line else f"{line} engine-build={build}") + " beside=v0.21.0"

    def tree(name, seconds, longs=0):
        root = temp / name
        pins = engine_pins("v0.21.0")
        pins["android_pins"]["litert-lm"] = "v0.20.0"
        pins["litert-lm"].update({tag: build(tag) for tag in ("v0.20.0", "v0.20.0-pregpu")})
        put(root, "android/engine-pins.json", pins)
        extra = [{"cells": native, "tag": "native"}, {"cells": stress, "tag": "stress"}]
        for n in range(longs):
            extra.append({"cells": f"matrices/long{n}.cells", "tag": f"long{n}"})
            put(root, extra[-1]["cells"], long.format(n) + "\n")
        phone = {"platform": "android", "release_by": "08:00", "split": [{"cells": text, "tag": "t"}]}
        put(root, "ops/dashboard-v1/schedule.json", {
            "cells": page, "anchors": "matrices/anchors.cells", "slots": [{"at": "02:00", "only": key} for key in seconds],
            "devices": {"pixel8a": phone, "s26": dict(phone, extra_cells=extra)}})
        put(root, "matrices/anchors.cells", "android llama.cpp example/anchor short-chat file=anchor.gguf anchor=1\n")
        for file, rows in ((page, [cpu, gpu, big, task]), (text, [cpu, gpu, big]), (native, [task]), (stress, [cpu, gpu])):
            put(root, file, "\n".join(rows) + "\n")
        lengths = {key: {"launches": {f"{arm} short-chat|1": [s] for arm in (
            "litert-lm/cpu example/cpu", "litert-lm/gpu example/gpu", "litert-lm/cpu example/big")}
            | {"litert-lm/cpu example/cpu native-benchmark-1024x256|1": [s], "llama.cpp example/anchor short-chat|3": [600]}
            | {f"llama.cpp example/long{n} short-chat|1": [18000] for n in range(longs)},
            "stages": {}, "leads": {}, "rounds": {"seen": [1]}} for key, s in seconds.items()}
        got = version_trigger.queue_twins(root, "litert-lm", "v0.21.0", "v0.20.0", DAY, root / "no-logs", lengths)
        return root, *got

    root, platforms, files, _, _, phones = tree("time", {"pixel8a": 1500, "s26": 900})
    rows = lambda file: [line for line in (root / file).read_text().splitlines() if not line.startswith("#")]
    assert rows(text) == [cpu, twin(cpu), gpu, twin(gpu, "v0.21.0-pregpu", "pixel8a"), big], rows(text)
    assert rows(page) == [cpu, twin(cpu), gpu, twin(gpu, "v0.21.0-pregpu", "pixel8a"), big, task, twin(task)]
    assert rows(native) == [task, twin(task)]
    case("a line beside runs on the phones whose night still holds it, and exclude-on= names the others in every list")
    assert rows(stress) == [cpu, gpu] and stress not in files
    assert platforms["android"]["reasons"] == {"a list that gets the new release with the pin move": 2,
                                               "no phone has time for it in its week": 2}
    case("only the weekly table and the forced-count lists take lines beside; a line no phone has time for is not queued")
    s26, pixel = phones["s26"], phones["pixel8a"]
    assert list(phones) == ["s26", "pixel8a"]
    assert (s26["lines"], s26["runs"], s26["added_s"], s26["nights"], s26["left_out"]) == (
        3, {"t": [660 + 5400, 660 + 10800], "native": [660 + 2700, 660 + 5400]}, 8100, [1, 2], []), s26    # 660: the anchor phase
    assert (pixel["lines"], pixel["runs"], pixel["added_s"], pixel["nights"]) == (1, {"t": [660 + 13500, 660 + 18000]}, 4500, [1, 1]), pixel
    assert pixel["left_out"] == [f"t: litert-lm-{arm} short-chat (the run would not end in one night)"
                                 for arm in ("gpu example/gpu", "cpu example/big")]
    assert s26["builds"] == ["v0.21.0", "v0.21.0-pregpu"] and pixel["builds"] == ["v0.21.0"]
    steps = version_trigger.device_steps("v0.21.0", {}, {}, phones)
    assert ["Android (s26), after" in steps[0], "Android (pixel8a), after" in steps[1], len(steps)] == [True, True, 2]
    case("the request has each phone's lines, time, nights, builds and what is left out, the S26 first")
    # the run with the CPU line beside: the anchor phase, nine launches and the reserve of its gate, in a night of six hours
    need = 660 + 9 * 2300 + 120
    for spare, runs in ((version_trigger.LATE_START_S, {"native"}), (21600 - need, {"t", "native"}), (21601 - need, {"native"})):
        with mock.patch.object(version_trigger, "LATE_START_S", spare):
            *_, phones = tree(f"late-{spare}", {"pixel8a": 1500, "s26": 2300})
        assert phones["s26"]["runs"].keys() == runs, (spare, phones["s26"])
    case("a run with lines beside has a quarter of an hour to spare in its night")
    _, _, _, _, _, phones = tree("full", {"pixel8a": 900, "s26": 1700}, longs=5)
    assert (phones["s26"]["nights"], phones["s26"]["left_out"]) == ([7, 7], [
        "t: litert-lm-gpu example/gpu short-chat (the run would not end in one night)",
        "native: litert-lm-cpu example/cpu native-benchmark-1024x256 (the week would take more than 7 nights)"]), phones["s26"]
    case("a week that is full takes no line that would need one more night")


def main():
    cases = 0

    def case(label):
        nonlocal cases
        cases += 1
        print(f"PASS {label}", flush=True)

    with tempfile.TemporaryDirectory(prefix="version-trigger-selftest-") as tmp:
        temp = Path(tmp).resolve()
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
assert '--from' in sys.argv and '--index' in sys.argv
assert json.loads(Path(sys.argv[sys.argv.index('--index') + 1]).read_text())['schema'] == 1
if '--dry-run' not in sys.argv:
    pins = json.loads(Path({str(recorded)!r}).read_text())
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
        failure = put(temp, "failed_bump.py", "raise SystemExit(2)\n")
        out = temp / "requests"

        def trigger(*args, expected=0, env=None):
            return run([sys.executable, "-B", str(TRIGGER), *map(str, args)], temp, expected, env)

        def prepare(output=out, bump=fake, source=index, extra=(), expected=10, target=root, checks=False, env=None):
            opts = [] if checks else ["--no-checks"]
            return trigger("run", "--root", target, "--index", source, "--out", output, "--date", DAY,
                           "--pin-bump", bump, "--work", temp / "work", *opts, *extra, expected=expected, env=env)

        result = trigger("scan", "--root", root, "--index", index, expected=10)
        assert "litert-lm: pinned v0.19.0, new v0.21.0 on android, macos-arm64, ios" in result
        case("scan finds a complete LiteRT-LM release")
        result = trigger("scan", "--root", root, "--index", blocked)
        assert "litert-lm: pinned v0.19.0, no newer release" in result
        case("scan requires the iOS bundle")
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
            "\"not run tonight, nothing sent for it: side build\" and why; the file waits for a later night then. "
            "A phone that has a folder of that name with other files in it keeps it, and the file stays out there every "
            "night until a person removes the folder, /data/local/tmp/llmbench/engines/<build>; the next evening sends the "
            "build. That log then says \"never written over\", or only \"its side build is there by name\" when the model "
            "files are all there; the night's log names what differs. A file "
            "the phone has already run this week runs there again from Monday"]
        # the words the request sends a person to are the ones the evening step logs
        job = (SCRIPTS / "dashboard_job.py").read_text(encoding="utf-8")
        for words in ("not run tonight, nothing sent for it: side build", "never written over", "its side build is there by name"):
            assert words in job, words
        assert "On the devices, after the word:\n- Android (phone), after the push: nothing by hand." in (
            folder / "SUMMARY.md").read_text()
        said = (folder / "SUMMARY.md").read_text()
        assert "\n- phone (phone): 3 lines, +" in said and "its week takes 1 of 7 nights, 1 without them (no job log of " in said
        case("request records twins, reasons, validator, pin move and leaves root clean")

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

        prepare(output=temp / "failure", bump=failure)
        req = read(temp / "failure/litert-lm-v0.21.0/REQUEST.json")
        assert req["move"]["reason"] == "pin_bump exited 2" and req["move"]["patch"] is None
        assert req["beside"]["patch"] is None and req["platforms"]["android"]["reasons"][
            "no side build v0.21.0 in android/engine-pins.json"] == 2
        assert "were not recorded: pin_bump exited 2" in (temp / "failure/litert-lm-v0.21.0/SUMMARY.md").read_text()
        case("failed pin bump still prepares a request")
        prepare(output=temp / "dry", extra=("--no-download",))
        req = read(temp / "dry/litert-lm-v0.21.0/REQUEST.json")
        assert req["move"]["reason"] == "dry run: archives not downloaded" and req["move"]["patch"] is None
        assert (temp / "dry/litert-lm-v0.21.0/pin-bump.log").read_text() == "fake bump --dry-run\n"
        case("dry run keeps the log without a move patch")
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
        run([sys.executable, "-B", "scripts/validate_cells.py", "--check-rungs"], rungs)
        case("the queued ExecuTorch twins keep the Mac rungs a partition of their part")
        older = temp / "older"
        git(temp, "clone", "-q", str(root), str(older))
        git(older, "rm", "-q", "ops/beside-pins.json")
        commit(older, "A checkout from before the beside registry")
        prepare(output=temp / "older-requests", source=blocked, target=older,
                extra=("--upstream", upstream, "--only", "executorch"))
        req = read(temp / "older-requests/executorch-v1.6.0/REQUEST.json")
        assert req["beside"]["twins"] == 0 and req["beside"]["patch"] is None
        assert req["platforms"]["mac"]["reasons"] == {"no runners for v1.6.0 in ops/beside-pins.json": 4}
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
        prepare(output=temp / "b201", source=blocked, target=copied,
                extra=("--upstream", same_files, "--only", "llama.cpp"))
        req = read(temp / "b201/llama.cpp-b201/REQUEST.json")
        assert req["beside"]["twins"] == 0 and req["platforms"]["android"]["reasons"][
            "side build b201 has the same files as b200: its records would not stamp b201"] == 1
        case("an Android side build with another build's libraries is not queued")
        partial = temp / "partial-build"
        git(temp, "clone", "-q", str(root), str(partial))
        pins = read(partial / "android/engine-pins.json")
        pins["android_pins"]["llama.cpp"] = "b100"
        pins["llama.cpp"]["b201"] = {"llama_bench_sha256": "1" * 64}
        put(partial, "android/engine-pins.json", pins)
        commit(partial, "b201 registered with one tool only")
        prepare(output=temp / "partial", source=blocked, target=partial,
                extra=("--upstream", same_files, "--only", "llama.cpp"))
        req = read(temp / "partial/llama.cpp-b201/REQUEST.json")
        assert req["beside"]["twins"] == 0 and req["platforms"]["android"]["reasons"][
            "the b201 entry in android/engine-pins.json has no litert_lm_main_sha256, so_files"] == 1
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
            prepare(output=temp / f"registry-{label}-requests", source=blocked, target=registry,
                    extra=("--upstream", same_files, "--only", "llama.cpp"))
            req = read(temp / f"registry-{label}-requests/llama.cpp-b201/REQUEST.json")
            assert req["beside"]["twins"] == 0 and req["platforms"]["android"]["reasons"].get(reason) == 1, (
                label, req["platforms"]["android"]["reasons"])
        case("no twin for a null hash, a build holding another's files, a build the phones already run, "
             "or a pin with no entry")
        unpinned = temp / "unpinned-runner"
        git(temp, "clone", "-q", str(root), str(unpinned))
        lock = read(unpinned / "environment.lock.json")
        del lock["arms"]["executorch"]["mac"]
        put(unpinned, "environment.lock.json", lock)
        commit(unpinned, "No pinned Mac runner")
        prepare(output=temp / "unpinned-requests", source=blocked, target=unpinned,
                extra=("--upstream", upstream, "--only", "executorch"))
        req = read(temp / "unpinned-requests/executorch-v1.6.0/REQUEST.json")
        assert req["beside"]["twins"] == 0 and req["platforms"]["mac"]["reasons"][
            "no pinned llama_main (xnnpack) runner in environment.lock.json to compare with"] == 2
        case("a Mac twin is not queued when the lock has no pinned runner to compare with")
        pinned_runner = temp / "pinned-runner"
        git(temp, "clone", "-q", str(root), str(pinned_runner))
        put(pinned_runner, "ops/beside-pins.json", {"executorch": {"v1.6.0": {"mac_llama_main_sha256": "e" * 64}}})
        commit(pinned_runner, "The beside runner is the pinned runner")
        prepare(output=temp / "pinned-runner-requests", source=blocked, target=pinned_runner,
                extra=("--upstream", upstream, "--only", "executorch"))
        req = read(temp / "pinned-runner-requests/executorch-v1.6.0/REQUEST.json")
        assert req["beside"]["twins"] == 0 and req["platforms"]["mac"]["reasons"][
            "the mac_llama_main_sha256 registered for v1.6.0 is the pinned runner"] == 2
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
        next_line = put(temp, "next-line.yml", "jobs:\n  t:\n    steps:\n      - run:\n          exit 7\n")
        assert "not read" in trigger("checks", root, "--workflow", next_line, expected=2)
        case("checks refuse a run value written on the lines after its key")
        continued = put(temp, "continued.yml", "jobs:\n  t:\n    steps:\n      - run: true\n          && exit 7\n")
        assert "continued on the next line" in trigger("checks", root, "--workflow", continued, expected=2)
        case("checks refuse a plain run value continued on the next line")
        interrupt = put(temp, "interrupt.yml", "jobs:\n  t:\n    steps:\n      - run: python3 -c 'import signal, sys; "
                        "sys.exit(signal.getsignal(signal.SIGINT) is signal.SIG_IGN)'\n")
        ignored = subprocess.run([sys.executable, "-B", str(TRIGGER), "checks", str(root), "--workflow", str(interrupt)],
                                 cwd=temp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))
        assert ignored.returncode == 0 and "checks: 1 passed" in ignored.stdout, ignored.stdout
        case("checks give each step the default SIGINT even when started with it ignored")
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
        assert req["checks"]["base"] == dict(passed=4, failed=2, total=6, log="checks-base.txt",
                                             failed_steps=[on_beside, on_move])
        assert req["checks"]["beside"] == dict(passed=5, failed=1, total=6, log="checks-beside.txt",
                                               failed_steps=[on_move], new_failures=[])
        assert req["checks"]["move"] == dict(passed=5, failed=1, total=6, log="checks-move.txt",
                                             failed_steps=[on_beside], new_failures=[])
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
        case("a check that turns red with the change stops apply with an exit code of its own; one that is red on main does not")
        whole = dict(passed=3, failed=0, total=3, failed_steps=[])
        for checks, said in ((dict(whole, passed=2, failed=1, failed_steps=["slow"], unfinished=["slow"]), ["did not finish: slow"]),
                             (dict(whole, passed=2, total=2), ["1 of 3 checks did not run"]), (None, ["no check of the beside part ran"]),
                             (dict(whole, passed=0, total=0), ["no check of the beside part ran"]), (whole, []), ("skipped", [])):
            before = dict(whole, passed=2, failed=1, failed_steps=["slow"]) if checks and "unfinished" in checks else whole
            assert version_trigger.red_checks({"checks": {"base": before, "beside": checks}}, "beside") == said, checks
        workflow = put(temp, "slow.yml", "jobs:\n  one:\n    steps:\n      - run: sleep 30\n      - run: true\n")
        slow = version_trigger.run_checks(root, workflow, 1)
        assert (slow["failed"], slow["unfinished"]) == (1, ["sleep 30"])
        case("a check that did not finish, or that did not run, stops it too")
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
        phone_weeks(temp, case)
    print(f"OK {cases} cases")


if __name__ == "__main__":
    main()

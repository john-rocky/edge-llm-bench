#!/usr/bin/env python3
"""Get the benchmark programs of a published release: no Xcode, no NDK, no build.

  ./bench setup                                         # for the computer it runs on
  ./bench setup mac                                     # the Mac program -> .build/downloaded/<archive name>/
  ./bench setup linux                                   # the engines -> ~/.cache/edge-llm-bench/linux-cpu/
  .\\bench.cmd setup windows                            # the engines -> .build\\downloaded\\windows\\
  ./bench setup mac --beside b13400                     # a second one with that release, for the beside= lines of the
                                                        # cells files -> .build/beside/<archive name>/
  ./bench setup android [--serial SERIAL] [--replace]   # the engines -> android/bin/, then onto one attached phone

What to fetch, its size and its SHA-256 come from this checkout: releases/index.json for the LiteRT-LM version it
pins, scripts/linux_engines.py for Linux, windows/engine-pins.json for a Windows PC, and environment.lock.json and
android/engine-pins.json for the phone's files.
A second call finds the files, checks them and changes nothing. A build that is there and differs from its pin is never
written over; --replace allows it on the phone. Whatever stops the command is one line that says what to do, with exit
code 2. HELP is what --help prints.
"""
import argparse
import contextlib
import errno
import fcntl
from http.client import HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import NamedTuple
from urllib.error import HTTPError, URLError
import zipfile
import zlib

from bench_common import atomic_write, typed
import device_ids
import mac_program
import pin_bump
import windows_engines
from validate_cells import BESIDE_TAG

HELP = """Get the benchmark programs for a machine and check them. Nothing is built.

  ./bench setup            this computer: a Mac, a Linux computer or a Windows PC
  ./bench setup android    the Android phone on a USB cable

A second call finds the files, checks them and changes nothing. docs/setup.md has the details."""
ROOT = Path(__file__).resolve().parents[1]
MIN_MACOS = "27.0"  # the yardstick target's deploymentTarget (ios/BenchmarkApp/project.yml)
FIRST_MODEL = "Qwen/Qwen3-0.6B"
ISSUES = "https://github.com/john-rocky/edge-llm-bench/issues"
PHONE_DIR = "/data/local/tmp/llmbench"
UNPACKED = 5  # an archive and its unpacked files together take less than this many times the archive's size
FULL = (errno.ENOSPC, errno.EDQUOT)
ENGINE_NAMES = {"litert-lm": "LiteRT-LM", "llama.cpp": "llama.cpp", "mlx-swift": "MLX Swift",
                "coreai-models": "Core AI"}


class Stop(Exception):
    """The one line that ends the command."""


def megabytes(size):
    return f"{size / 1e6:.0f} MB"


def shown(path, root):
    return str(path.relative_to(root)) if path.is_relative_to(root) else str(path)


def output(command):
    """The command's output, or None when it cannot run or fails."""
    try:
        done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                              text=True, errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


# ---------- download and unpack ----------

def network_reason(exc, name, again):
    """The one line for a download that failed on the way."""
    if isinstance(exc, HTTPError):
        what = (f"run `git pull` for the newest list of files, then {again} again" if exc.code in (404, 410) else
                f"run {again} again in a few minutes")
        return f"The server answered {exc.code} for {name}: {what}."
    reason = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(reason, ssl.SSLCertVerificationError) and sys.platform.startswith("linux"):
        return (f"This computer cannot check web certificates: install its package ca-certificates (Ubuntu, Debian: sudo apt install "
                f"ca-certificates), then run {again} again.")
    if isinstance(reason, ssl.SSLCertVerificationError) and sys.platform == "win32":
        return (f"This Python ({sys.executable}) could not check the web certificate behind {name} "
                f"({reason.verify_message}): check this PC's clock, and any proxy or virus scanner that reads web "
                f"traffic, then run {again} again.")
    if isinstance(reason, ssl.SSLCertVerificationError):
        return (f"This Python ({sys.executable}) cannot check web certificates. Use the one macOS brings: "
                f"/usr/bin/python3 {again}")
    return f"The download of {name} failed ({reason or type(exc).__name__}): check the network, then run {again} again."


def progress_line():
    """A counter for a terminal; None elsewhere."""
    if not sys.stdout.isatty():
        return None

    def progress(done, size):
        print(f"\r  {megabytes(done)}{f' of {megabytes(size)}' if size else ''}", end="\n" if done == size else "",
              flush=True)
    return progress


def fetch(url, name, size, digest, folder, again):
    """The checked archive as folder/name."""
    path = folder / name
    print(f"Downloading {name}{f' ({megabytes(size)})' if size else ''}", flush=True)
    try:
        pin_bump.download(url, name, size, digest, path, progress_line())
    except ValueError as exc:
        raise Stop(f"{exc}. Run {again} again; if it says the same, run `git pull` first.") from exc
    except (OSError, HTTPException) as exc:
        if getattr(exc, "errno", None) in FULL:
            raise
        raise Stop(network_reason(exc, name, again)) from exc
    return path


def unpack(archive, dest):
    """The files below the archive's one top folder -> the new folder dest."""
    dest.mkdir()
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            parts = PurePosixPath(member.name).parts
            if member.name.startswith("/") or ".." in parts or not (member.isdir() or member.isfile()):
                raise ValueError(f"{archive.name}: unexpected member {member.name!r}")
            target = dest.joinpath(*parts[1:])
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as source, target.open("xb") as copy:
                shutil.copyfileobj(source, copy, 1 << 20)
            target.chmod(0o755 if member.mode & 0o100 else 0o644)


def need_disk(folder, size, again):
    free = shutil.disk_usage(folder).free
    if free < UNPACKED * size:
        raise Stop(f"The disk has {megabytes(free)} free and this needs {megabytes(UNPACKED * size)}: "
                   f"free some space, then run {again} again.")


@contextlib.contextmanager
def staging(parent, name="setup", command="./bench setup"):
    """A folder beside the final one, for one setup (or build) at a time. What an ended one left there is removed first."""
    parent.mkdir(parents=True, exist_ok=True)
    with (parent / f".{name}.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop(f"Another {command} is running in this checkout: wait until it ends.") from None
        for left in parent.glob(f".{name}-*"):
            shutil.rmtree(left)
        with tempfile.TemporaryDirectory(prefix=f".{name}-", dir=parent) as folder:
            yield Path(folder)


# ---------- mac ----------

def check_mac(again):
    """Everything the program needs of this computer, before anything is downloaded."""
    if sys.platform.startswith("linux"):
        raise Stop("This is not a Mac. For this Linux computer run ./bench setup linux. For an Android phone attached to it run "
                   "./bench setup android.")
    if sys.platform == "win32":
        raise Stop("This is not a Mac. For this PC run .\\bench.cmd setup windows.")
    if sys.platform != "darwin":
        raise Stop("This is not a Mac. For an Android phone attached to this computer run ./bench setup android.")
    if output(["sysctl", "-n", "hw.optional.arm64"]) != "1":
        raise Stop("This Mac has an Intel processor and the program needs Apple silicon (M1 or later). "
                   "An Android phone attached to it can be measured: ./bench setup android.")
    # sw_vers, not platform.mac_ver(): an old Python build is told a compatibility version
    version = output(["sw_vers", "-productVersion"]) or "unknown"
    if mac_program.version_key(version) < mac_program.version_key(MIN_MACOS):
        raise Stop(f"This Mac has macOS {version} and the program needs {MIN_MACOS} or newer: update it in System "
                   f"Settings > General > Software Update, then run {again} again.")


def damaged(folder, files="BUNDLE.sha256"):
    """The first file of a program's own list that is missing or differs, or None."""
    try:
        for line in (folder / files).read_text(encoding="utf-8").splitlines():
            digest, name = line.split(maxsplit=1)
            if not (folder / name).is_file() or pin_bump.sha256_file(folder / name) != digest:
                return name
    except (OSError, ValueError):
        return files
    return None


def program_version(path, pins):
    """What `yardstick version` says: the proof that the program starts on this Mac."""
    try:
        ran = subprocess.run([str(path), "version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, text=True, errors="replace", timeout=120,
                             env={**os.environ, "BENCH_ENGINE_PINS_FILE": str(pins)})
        lines, code = ran.stdout.strip().splitlines(), ran.returncode
    except (OSError, subprocess.TimeoutExpired) as exc:
        lines, code = [str(exc)], 1
    if code or not lines:
        raise Stop(f"The program is in place and does not start: {lines[-1] if lines else f'exit code {code}'}. "
                   f"Please open an issue with this line: {ISSUES}")
    return lines[0]


def engines_text(release):
    engines = release["engines"]
    return ", ".join(name + (f" {engines[engine]['version']}" if engines[engine].get("version") else "")
                     for engine, name in ENGINE_NAMES.items() if engine in engines)


def download_program(release, archive, folder, stage, again):
    """The released program -> its folder, which appears whole or not at all."""
    need_disk(stage, archive["bytes"], again)
    packed = fetch(pin_bump.release_url(release["tag"], archive["name"]), archive["name"], archive["bytes"],
                   archive["sha256"], stage, again)
    fresh = stage / "program"
    unpack(packed, fresh)
    broken = damaged(fresh)
    if broken:
        raise Stop(f"The published archive {archive['name']} does not match its own list of files ({broken}). "
                   f"Please open an issue: {ISSUES}")
    fresh.rename(folder)


def place_program(release, archive, releases, root, again):
    """The released program in its folder below `releases`, checked against its own list of files -> the folder."""
    folder = releases / mac_program.folder_name(archive)
    here = folder.exists()
    if not here:
        with staging(releases) as stage:
            here = folder.exists()  # another setup may have ended since
            if not here:
                download_program(release, archive, folder, stage, again)
    if here:
        broken = damaged(folder)
        if broken:
            raise Stop(f"{shown(folder, root)} is damaged ({broken}): delete that folder, then run {again} again.")
        print("Already here, nothing downloaded.")
    return folder


def setup_beside(tag, root=ROOT, index=None):
    """A second program beside the pinned one: the published one that holds this release of its runtime. It lies in
    .build/beside, where no other command looks for the program to run."""
    again = f"{mac_program.SETUP} --beside {tag}"
    if not BESIDE_TAG.match(tag):
        raise Stop(f"--beside takes one release: v0.21.0 (LiteRT-LM) or b13368 (llama.cpp), not {tag}")
    runtime = mac_program.runtime_of_tag(tag)
    if runtime == "mlx-swift":
        raise Stop(f"MLX Swift is compiled into the program, so its second program is built here: "
                   f"python3 scripts/build_mac_beside.py {tag} --register")
    check_mac(again)
    try:
        release, archive = mac_program.beside_archive(runtime, tag, root, index)
    except ValueError as exc:
        build = f" Or build it here: python3 scripts/build_mac_beside.py {tag} --register" if runtime in mac_program.OWN_BUILDS else ""
        raise Stop(f"{exc}: run `git pull` for the newest list of files, then {again} again.{build}") from exc
    folder = place_program(release, archive, mac_program.beside_root(root), root, again)
    program = folder / "yardstick"
    print(f"The program starts: {program_version(program, folder / 'engine-pins.json')}")
    print(f"It has {engines_text(release)}. Folder: {shown(folder, root)}")
    print(f"Only cells lines with beside={tag} run it, next to the pinned program (matrices/README.md).")


def setup_mac(root=ROOT):
    again = mac_program.SETUP
    check_mac(again)
    version, release, archive = mac_program.released_archive(root)
    pinned = mac_program.pinned_tag(root)
    if version != pinned:
        print(f"No Mac program for LiteRT-LM {pinned} is published yet: taking {version}, the newest one there is.")
    releases = mac_program.release_root(root)
    folder = place_program(release, archive, releases, root, again)
    os.utime(folder)  # mac_program.unpacked: the folder set up last
    pins = folder / "engine-pins.json"
    print(f"The program starts: {program_version(folder / 'yardstick', pins)}")
    print(f"It has {engines_text(release)}. Folder: {shown(folder, root)}")
    other = mac_program.other_pins(mac_program.versions(pins), root)
    if other:
        print(f"{other} The records name the versions that ran.")
    used = mac_program.find(root)
    if used.path != (folder / "yardstick").resolve():
        print(f"{'$YS_BIN' if used.source == 'YS_BIN' else 'The build of this checkout'} goes before it: {used.path}")
    for old in sorted(releases.glob("[!.]*")):
        if old != folder and old.is_dir():
            print(f"An earlier program is still in {shown(old, root)}: delete it if you do not need it.")
    print(f"Next, the model files: ./bench compare {FIRST_MODEL} --set w4 --fetch")


# ---------- linux ----------

def check_linux():
    """What the engines need of this computer, before anything is downloaded."""
    if not sys.platform.startswith("linux"):
        raise Stop("This is not a Linux computer. For this one run ./bench setup.")
    if platform.machine() != "x86_64":
        raise Stop(f"This computer has a processor of the type {platform.machine()}, and the programs are built for x86-64 ones "
                   "(Intel or AMD).")


def setup_linux():
    import linux_engines
    check_linux()
    runtimes = [linux_engines.LITERT, linux_engines.LLAMA]
    if not linux_engines.missing(linux_engines.releases().values()):
        print("Already here, nothing downloaded.")
    names = linux_engines.fetch(runtimes, "./bench setup", lambda line: print(line, flush=True))
    print(f"The programs are here and checked: {', '.join(names)}. Folder: {linux_engines.cache_folder()}")
    print(f"Next, the model files: ./bench compare {FIRST_MODEL} --set w4 --fetch")


# ---------- windows ----------

def check_windows(again):
    """Everything the engines need of this computer, before anything is downloaded."""
    if sys.platform != "win32":
        raise Stop("This is not a Windows PC. On a Mac run ./bench setup mac.")
    if windows_engines.arm64():
        raise Stop("This PC has an Arm processor and the programs are built for x86-64 ones (Intel or AMD).")
    if sys.version_info < windows_engines.MIN_PYTHON or sys.maxsize < 1 << 32:
        raise Stop(f"LiteRT-LM needs Python {'.'.join(map(str, windows_engines.MIN_PYTHON))} or newer, 64-bit, and this "
                   f"is {sys.version.split()[0]} ({sys.executable}): install one from https://www.python.org/downloads/"
                   f"windows/, then run {again} again.")
    lacking = windows_engines.missing_runtime()
    if lacking:
        raise Stop(f"llama.cpp needs Microsoft's Visual C++ runtime and this PC does not have it ({lacking}): install "
                   f"https://aka.ms/vs/17/release/vc_redist.x64.exe, then run {again} again.")


def move_in(fresh, folder):
    """The rename that makes the folder appear whole. A virus scanner that still reads a new file holds it up a while."""
    for wait in (0.5, 1, 2, 4, 8, None):
        try:
            return fresh.rename(folder)
        except PermissionError:
            if wait is None:
                raise
            time.sleep(wait)


def download_engine(engine, stage, again):
    """The engine's pinned files -> its folder, which appears whole or not at all."""
    fresh, digests = stage / engine.name, {}
    fresh.mkdir()
    for asset in engine.assets:
        packed = fetch(asset["url"], asset["artifact"], asset["size"], asset["sha256"], stage, again)
        windows_engines.unpack_zip(packed, fresh, digests)
        packed.unlink()
    windows_engines.write_list(fresh, digests)
    move_in(fresh, engine.folder)


def setup_windows(root=ROOT):
    again = windows_engines.SETUP
    check_windows(again)
    pinned = windows_engines.engines(root)
    gpus = windows_engines.nvidia_smi()
    refusal = windows_engines.cuda_refusal(gpus) if gpus else None
    if refusal:
        print(f"The CUDA build of llama.cpp is left out: {refusal}. The Vulkan build runs on that GPU too.")
    wanted = [engine for name, engine in pinned.items()
              if name != windows_engines.LLAMA_CUDA or (gpus and not refusal)]
    releases = windows_engines.folder_root(root)
    here = [engine for engine in wanted if engine.folder.exists()]
    for engine in here:
        broken = damaged(engine.folder)
        if broken:
            raise Stop(f"{shown(engine.folder, root)} is damaged ({broken}): delete that folder, then run {again} again.")
    if len(here) == len(wanted):
        print("Already here, nothing downloaded.")
    else:
        with staging(releases) as stage:
            missing = [engine for engine in wanted if not engine.folder.exists()]
            need_disk(stage, sum(engine.bytes for engine in missing), again)
            for engine in missing:
                download_engine(engine, stage, again)
    for engine in wanted:
        try:
            windows_engines.version(engine)
        except ValueError as exc:
            raise Stop(f"{engine.title} is in place and does not start: {exc}. Please open an issue with this line: "
                       f"{ISSUES}") from exc
    print(f"The programs start: {', '.join(engine.title for engine in wanted)}")
    for engine in wanted:
        if engine.name in (windows_engines.LLAMA_VULKAN, windows_engines.LLAMA_CUDA):
            found = ", ".join(f"{device.name} ({device.total_mib} MiB)" for device in windows_engines.devices(engine))
            print(f"{engine.title} finds {found or 'no GPU here'}")
    print(f"Folder: {shown(releases, root)}")
    for old in sorted(releases.glob("[!.]*")):
        if old.is_dir() and old not in [engine.folder for engine in pinned.values()]:
            print(f"An earlier program is still in {shown(old, root)}: delete it if you do not need it.")
    print(f"Next, the model files: .\\bench.cmd compare {FIRST_MODEL} --set w4 --fetch")


# ---------- android ----------

class Build(NamedTuple):
    """One engine build: its archive, its folder in android/bin, its folder on the phone and its pinned files."""
    name: str
    engine: str
    label: str
    url: str
    archive: str
    size: int      # None: not known before the download
    sha256: str
    folder: str
    phone_dir: str
    files: dict    # file name -> SHA-256
    tools: tuple


def pinned_files(entry, tools):
    return {**{name: entry[f"{name.replace('-', '_')}_sha256"] for name in tools}, **entry["so_files"]}


def android_builds(root, again):
    """The builds the phones' rows run: LiteRT-LM for the CPU and the GPU, llama.cpp for the CPU."""
    pins = mac_program.read_json(root / "android" / "engine-pins.json")
    index = mac_program.read_json(root / "releases" / "index.json")
    lock = mac_program.read_json(root / "environment.lock.json")["arms"]["llama.cpp"]["android"]
    tag, llama = pins["android_pins"]["litert-lm"], pins["android_pins"]["llama.cpp"]
    if lock["tag"] != llama:
        raise Stop(f"environment.lock.json names llama.cpp {lock['tag']} for Android and android/engine-pins.json "
                   f"{llama}: run `git pull`, then {again} again.")
    builds = []
    tools = ("litert_lm_main", "litert_lm_advanced_main")
    flat = phone_root()
    for variant, label, phone_dir in (("standard", tag, flat), ("pregpu", f"{tag}-pregpu", f"{flat}/engines/{tag}-pregpu")):
        choice = index["latest"].get("android-arm64", {}).get(tag, {}).get(variant)
        if choice is None or label not in pins["litert-lm"]:
            raise Stop(f"No Android archive for LiteRT-LM {label} is published yet: run `git pull`, then {again} "
                       "again, or build it (android/README.md).")
        release = next(r for r in index["releases"] if r["tag"] == choice["tag"])
        archive = next(a for a in release["archives"] if a["name"] in choice["archives"])
        builds.append(Build(f"LiteRT-LM {label}", "litert-lm", label,
                            pin_bump.release_url(release["tag"], archive["name"]), archive["name"], archive["bytes"],
                            archive["sha256"], label, phone_dir, pinned_files(pins["litert-lm"][label], tools), tools))
    tools = ("llama-cli", "llama-bench", "llama-server")
    builds.append(Build(f"llama.cpp {llama}", "llama.cpp", llama,
                        f"https://github.com/ggml-org/llama.cpp/releases/download/{llama}/{lock['artifact']}",
                        lock["artifact"], None, lock["artifact_sha256"], f"llama-{llama}", flat,
                        pinned_files(pins["llama.cpp"][llama], tools), tools))
    return builds


def adb(serial, *command, timeout=600):
    """(exit code, output) of one adb command to the phone."""
    try:
        done = subprocess.run(["adb", "-s", serial, *command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return 124, f"no answer in {timeout} s"
    return done.returncode, done.stdout.replace("\r", "").strip()


def phone_root():
    """The benchmark's folder on the phone. BENCH_PHONE_DIR is for a test of this setup on a phone that already has the
    engines: a folder of its own beside the real one, for `adb shell rm -rf` afterwards."""
    folder = os.environ.get("BENCH_PHONE_DIR") or PHONE_DIR
    if not re.fullmatch(re.escape(PHONE_DIR) + "[A-Za-z0-9._-]*", folder):  # it goes into shell commands on the phone
        raise Stop(f"BENCH_PHONE_DIR has to be {PHONE_DIR} with letters, digits, . _ or - after it, not {folder}.")
    return folder


def on_phone(serial, *command):
    """The output of an adb command that has to work."""
    code, out = adb(serial, *command)
    if code:
        raise Stop(f"adb {command[0]} failed ({out.splitlines()[-1] if out else f'exit code {code}'}): check the cable "
                   "and the phone's free storage, then run ./bench setup android again.")
    return out


def phone_model(serial):
    return adb(serial, "shell", "getprop ro.product.model", timeout=30)[1]


def choose_phone(serial, command="./bench setup android", option="--serial", *, private=False):
    """The one phone to set up: --serial, else $BENCH_ANDROID_SERIAL, else the only one attached. command, option: what the
    person typed, for the line that says what to do."""
    if not shutil.which("adb"):
        raise Stop("adb is not installed: get Android's platform-tools "
                   "(https://developer.android.com/tools/releases/platform-tools), put adb on your PATH, then run "
                   f"{command} again.")
    listed = output(["adb", "devices"])
    if listed is None:
        raise Stop("`adb devices` failed: run it once by itself and follow what it says.")
    phones = dict(line.split()[:2] for line in listed.splitlines()[1:] if len(line.split()) >= 2)
    if private:
        if not serial and len(phones) > 1:
            raise Stop("Several phones are attached, choose one with this-phone.serial in cloud-week.json.")
        if not phones or serial and serial not in phones:
            raise Stop("No selected phone is attached, connect it by USB.")
        serial = serial or next(iter(phones))
        if phones[serial] != "device":
            raise Stop("Unlock the phone and allow USB debugging on its screen.")
        return serial
    serial = serial or os.environ.get("BENCH_ANDROID_SERIAL")
    if serial and serial not in phones:
        raise Stop(f"No phone {serial} is attached (attached: {', '.join(phones) or 'none'}).")
    if not phones:
        raise Stop("No phone is attached: connect one by USB, switch on USB debugging in its Developer options, "
                   f"then run {command} again.")
    if not serial and len(phones) > 1:
        names = ", ".join(f"{name} ({phone_model(name) if state == 'device' else state})"
                          for name, state in phones.items())
        raise Stop(f"{len(phones)} phones are attached: {names}. Name one: {command} {option} "
                   f"{next(iter(phones))}")
    serial = serial or next(iter(phones))
    if phones[serial] != "device":
        raise Stop(f"The phone {serial} is {phones[serial]}: unlock it, accept the USB debugging question on its "
                   f"screen, then run {command} again.")
    return serial


@contextlib.contextmanager
def phone_lock(serial, devices):
    """No benchmark runs on the phone while its engines change: the lock every Android campaign takes, and on a
    computer that shares its phones the holds of schedule.json."""
    path = Path(os.environ.get("BENCH_LOCK_DIR") or "/tmp") / f"edge-llm-bench-android-{serial}.lock"
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stop(f"A benchmark is running on the phone {serial}: wait until it ends.") from None
        key = next((key for key, ids in device_ids.load().items() if (ids or {}).get("serial") == serial), None)
        if key in devices:
            import dashboard_job
            try:
                dashboard_job.check_holds(device_ids.merge({key: dict(devices[key])})[key], True)
            except dashboard_job.Busy as exc:
                raise Stop(f"The phone {serial} is in use: {exc}") from exc
        yield lock


def phone_files(serial, folder, names):
    """{file name: SHA-256} of those files that are in the phone's folder."""
    # `|| true`: a file that is not there is no failure
    out = on_phone(serial, "shell", f"cd {folder} 2>/dev/null && sha256sum {' '.join(names)} 2>/dev/null || true")
    lines = [line.split() for line in out.splitlines()]
    return {line[1]: line[0] for line in lines if len(line) == 2 and re.fullmatch("[0-9a-f]{64}", line[0])}


def known_build(root, build, found):
    """The name of the pinned build whose files these are, or "another … build"."""
    for label, entry in mac_program.read_json(root / "android" / "engine-pins.json")[build.engine].items():
        with contextlib.suppress(KeyError):
            files = pinned_files(entry, build.tools)
            if all(files.get(name) == digest for name, digest in found.items()):
                return f"{ENGINE_NAMES[build.engine]} {label}"
    return f"another {ENGINE_NAMES[build.engine]} build"


def wrong_file(folder, files):
    """The first pinned file that is missing from the folder or differs, or None."""
    return next((name for name, digest in files.items() if not (folder / name).is_file()
                 or pin_bump.sha256_file(folder / name) != digest), None)


def host_folder(root, build, stage, again):
    """android/bin/<build> with the pinned files, downloaded when it is not there."""
    folder = stage.parent / build.folder
    if folder.exists():
        name = wrong_file(folder, build.files)
        if name:
            raise Stop(f"{shown(folder, root)} is there and is not the pinned {build.name} ({name}); nothing was "
                       f"changed in it. Move that folder away, then run {again} again.")
        return folder
    if build.size:
        need_disk(stage, build.size, again)
    packed = fetch(build.url, build.archive, build.size, build.sha256, stage, again)
    fresh = stage / build.folder
    unpack(packed, fresh)
    packed.unlink()
    name = wrong_file(fresh, build.files)
    if name:
        raise Stop(f"{build.archive} does not hold the pinned {name}: run `git pull`, then {again} again.")
    fresh.rename(folder)
    return folder


def push(serial, build, folder, names):
    """Copy the files beside their place, check them on the phone, then move them in: a cable pulled out half way
    leaves no half file where a benchmark would run it."""
    stage = f"{phone_root()}/.setup"
    print(f"Copying {build.name} to the phone", flush=True)
    on_phone(serial, "shell", f"rm -rf {stage} && mkdir -p {stage} {build.phone_dir}")
    on_phone(serial, "push", *(str(folder / name) for name in names), f"{stage}/")
    copied = phone_files(serial, stage, names)
    bad = next((name for name in names if copied.get(name) != build.files[name]), None)
    if bad:
        raise Stop(f"The copy of {bad} on the phone is not complete: check the phone's free storage, then run "
                   "./bench setup android again.")
    on_phone(serial, "shell", f"cd {stage} && mv -f {' '.join(names)} {build.phone_dir}/ && rm -rf {stage}")


def own_llama(serial, model, again):
    """The llama.cpp file of a phone whose CPU rows run another than the plain one (android/phone-settings.json), in a folder of
    its own, by the functions that send the weekly job's builds. -> its name, None for a phone that has none."""
    sys.path.append(str(ROOT / "android" / "bench"))
    import phone_settings
    label = phone_settings.row_options("llama.cpp", {}, model).get("engine-build")
    if not label or phone_root() != PHONE_DIR:      # a test's own folder gets the flat builds only
        return None
    import run_cell
    import side_build_fetch
    build, pins = run_cell.side_build(f"{run_cell.ENGINES_DIR}/{label}/bin/llama-server"), run_cell.load_pins()
    print(f"This phone runs llama.cpp {label} on its CPU: fetching it when it is not here, and copying what the phone lacks of it", flush=True)
    try:
        side_build_fetch.fetch(build, side_build_fetch.source(build), lambda b: run_cell.side_build_problem(b, pins))
        problem = side_build_fetch.check_programs(build, pins, [f"{build.path}/bin/llama-server"])
        if problem:
            raise Stop(f"{shown(Path(build.local), ROOT)} is not the pinned llama.cpp {label} ({problem}); nothing was changed in it. "
                       f"Move that folder away, then run {again} again.")
        if run_cell.side_build_witness(f"{build.path}/bin/llama-server", serial):      # None: the phone has it already
            run_cell.push_side_build(build, serial)
    except (ValueError, OSError, SystemExit, subprocess.SubprocessError) as exc:
        raise Stop(f"llama.cpp {label} did not get to the phone: {exc}. Run {again} again.") from exc
    return f"llama.cpp {label}"


def reset_caches(root, serial, build):
    """After another LiteRT-LM build: the engine caches of the old one go, by the script that every pin move uses."""
    done = subprocess.run(["bash", str(root / "android/scripts/deploy_litert_lm_android.sh"), build.label, serial,
                           "--check", "--reset-caches"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          stdin=subprocess.DEVNULL, text=True, errors="replace")
    if done.returncode:
        raise Stop(f"The check on the phone failed: {(done.stdout.strip().splitlines() or ['no output'])[-1]}")


def remember_serial(serial, key):
    """`compare --device` finds the phone by its serial in this user's device_ids.json. -> what to tell, or None"""
    path, ids = Path(device_ids.path()), device_ids.load()
    known = (ids.get(key) or {}).get("serial")
    if known == serial:
        return None
    if known:
        return f"{path} names another phone as {key}: put {serial} there to measure this one."
    ids[key] = {**(ids.get(key) or {}), "serial": serial}
    path.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(path, "w") as stream:
        json.dump(ids, stream, indent=2)
        stream.write("\n")
    return f"{path} now names this phone as {key}."


def receipt(build):
    """The files setup put in this folder, so a later week can tell them from somebody else's."""
    return f"{build.phone_dir}/.setup-{build.engine}"


def install_android(root, serial, builds, again, *, replace=False, weekly=False, bin_dir=None, check_space=None):
    """Check all destinations before changing any. A week may update only what setup put there."""
    todo = []
    for build in builds:
        found = phone_files(serial, build.phone_dir, build.files)
        if found == build.files:
            print(f"{build.name}: already on the phone")
            continue
        if any(digest != build.files[name] for name, digest in found.items()) and not replace:
            if weekly:
                old = on_phone(serial, "shell", f"cat {receipt(build)} 2>/dev/null || true").split()
                if any(f"{name}={sha}" not in old for name, sha in found.items() if sha != build.files[name]):
                    raise Stop(f"The phone holds another build, run {again} --replace to replace it.")
            else:
                raise Stop(f"{build.phone_dir} on the phone holds {known_build(root, build, found)} and this checkout "
                           f"pins {build.name}; nothing was changed. To put the pinned one there: {again} --replace")
        todo.append((build, [name for name, digest in build.files.items() if found.get(name) != digest]))
    if todo:
        with staging(bin_dir or root / "android" / "bin") as stage:
            for build, names in todo:
                folder = host_folder(root, build, stage, again)
                if check_space:
                    check_space(sum((folder / name).stat().st_size for name in names))
                push(serial, build, folder, names)
                on_phone(serial, "shell", f"cd {build.phone_dir} && chmod 755 {' '.join(build.tools)}")
                if build.engine == "litert-lm" and build.phone_dir == PHONE_DIR:
                    reset_caches(root, serial, build)
                files = " ".join(f"{name}={sha}" for name, sha in build.files.items())
                on_phone(serial, "shell", f"echo '{files}' > {receipt(build)}")


def setup_android(root=ROOT, serial=None, replace=False):
    again = "./bench setup android" + (f" --serial {serial}" if serial else "")
    builds = android_builds(root, again)
    serial = choose_phone(serial)
    model, abi = phone_model(serial), adb(serial, "shell", "getprop ro.product.cpu.abi", timeout=30)[1]
    if not abi.startswith("arm64"):
        raise Stop(f"The phone {model} runs {abi or 'unknown'} programs and the engines are built for arm64-v8a.")
    print(f"Phone: {model} ({serial})")
    devices = {key: device for key, device in
               mac_program.read_json(root / "ops" / "dashboard-v1" / "schedule.json")["devices"].items()
               if device.get("platform") == "android"}
    with phone_lock(serial, devices):
        install_android(root, serial, builds, again, replace=replace)
        own = own_llama(serial, model, again)
    print(f"The phone has {', '.join([build.name for build in builds] + ([own] if own else []))}.")
    key = next((key for key, device in devices.items() if device.get("identifier") == model), None)
    note = remember_serial(serial, key) if key else None
    if note:
        print(note)
    try:
        import huggingface_hub  # noqa: F401
    except ImportError:
        print("The model downloads need one Python package: python3 -m venv ~/elb-venv && . ~/elb-venv/bin/activate && "
              "pip install huggingface_hub")
    if key:
        print(f"Next: ./bench compare {FIRST_MODEL} --set w8 --device {key} --dry-run "
              "(docs/compare.md, \"On a phone\", has the size table it asks for)")
    else:
        print(f"`compare` has no name for a {model}. A first run on it: BENCH_ANDROID_SERIAL={serial} ./bench matrix "
              "matrices/anchors.cells --platform android")


def main(argv=None):
    parser = argparse.ArgumentParser(prog=typed("./bench setup"), description=typed(HELP),
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("device", nargs="?", choices=("mac", "linux", "windows", "android"),
                        help="what to set up (without a word: this computer)")
    parser.add_argument("--serial", help="android: the phone, when several are attached (adb devices lists them)")
    parser.add_argument("--replace", action="store_true",
                        help="android: write over programs on the phone that are not the versions of this checkout")
    parser.add_argument("--beside", metavar="RELEASE", help="mac: a second program with this release of one runtime")
    args = parser.parse_args(argv)
    args.device = args.device or ("mac" if sys.platform == "darwin" else "linux" if sys.platform.startswith("linux") else
                                  "windows" if sys.platform == "win32" else None)
    if args.device is None:
        parser.error("say what to set up: ./bench setup android for a phone.")
    if args.device != "android" and (args.serial or args.replace):
        parser.error("--serial and --replace are for android")
    if args.device != "mac" and args.beside:
        parser.error("--beside is for mac")
    command = windows_engines.SETUP if args.device == "windows" else f"./bench setup {args.device}"
    try:
        if args.beside:
            setup_beside(args.beside)
        elif args.device == "mac":
            setup_mac()
        elif args.device == "linux":
            setup_linux()
        elif args.device == "windows":
            setup_windows()
        else:
            setup_android(serial=args.serial, replace=args.replace)
    except Stop as exc:
        print(f"setup: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, EOFError, zlib.error, tarfile.TarError, zipfile.BadZipFile) as exc:
        if getattr(exc, "errno", None) in FULL:
            exc = f"The disk is full: free some space, then run {command} again."
        elif isinstance(exc, KeyError):
            exc = f"The release files of this checkout have no {exc}: run `git pull`, then {command} again."
        print(f"setup: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print(f"\nsetup: stopped. Run {command} again to start over.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())

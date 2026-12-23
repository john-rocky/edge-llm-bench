"""The engines `./bench compare` runs on a Windows PC: their pins, their folders in this checkout, how each one starts.

LiteRT-LM is its Python package from PyPI, llama.cpp its release zips: one for the CPU, one for any GPU through Vulkan,
one for NVIDIA GPUs through CUDA. windows/engine-pins.json names each file with its size and its SHA-256. bench_setup.py
downloads them; run_windows_pc.py runs them. Nothing here changes Windows.
"""
import ctypes
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
from typing import NamedTuple
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SETUP = r".\bench.cmd setup windows"
LITERT, LLAMA_CPU, LLAMA_VULKAN, LLAMA_CUDA = "litert-lm", "llama.cpp-cpu", "llama.cpp-vulkan", "llama.cpp-cuda"
FLAVORS = {LLAMA_CPU: "cpu", LLAMA_VULKAN: "vulkan", LLAMA_CUDA: "cuda"}  # the pin file's name of each llama.cpp build
MIN_PYTHON = (3, 11)   # the LiteRT-LM package's Requires-Python
CUDA_DRIVER = 580      # the oldest NVIDIA driver CUDA 13 runs on
CUDA_COMPUTE = 7.5     # the oldest generation of GPUs the CUDA build has code for (its own log: ARCHS = 750, ...)
# llama.cpp's programs load these from Windows; Python brings its own copy of two of them, beside python.exe
VC_RUNTIME = ("msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")
ARM64 = 0xAA64         # IMAGE_FILE_MACHINE_ARM64


class Engine(NamedTuple):
    """One pinned engine build: its name, its release tag, the files that make it and its folder in this checkout."""
    name: str
    tag: str
    assets: tuple      # {artifact, url, size, sha256}, all unpacked into the one folder
    folder: Path

    @property
    def title(self):
        if self.name == LITERT:
            return f"LiteRT-LM {self.tag}"
        return f"llama.cpp {self.tag} ({ {'cpu': 'CPU', 'vulkan': 'Vulkan', 'cuda': 'CUDA'}[FLAVORS[self.name]]})"

    @property
    def bytes(self):
        return sum(asset["size"] for asset in self.assets)


def folder_root(root=ROOT):
    return root / ".build" / "downloaded" / "windows"


def engines(root=ROOT):
    """{name: Engine} at the versions windows/engine-pins.json pins for Windows."""
    pins = json.loads((root / "windows" / "engine-pins.json").read_text(encoding="utf-8"))
    tags = pins["windows_pins"]
    chosen = {LITERT: pins["litert-lm-package"][tags["litert-lm-package"]]}
    for name, flavor in FLAVORS.items():
        entry, = [e for e in pins["llama.cpp"].values() if (e["tag"], e["flavor"]) == (tags["llama.cpp"], flavor)]
        chosen[name] = entry
    found = {}
    for name, entry in chosen.items():
        assets = tuple(asset for asset in (entry, entry.get("cudart")) if asset)
        found[name] = Engine(name, entry["tag"], assets,
                             folder_root(root) / f"{name}-{entry['tag']}-{entry['sha256'][:8]}")
    return found


def present(root=ROOT):
    """The engines whose folder is there."""
    return {name: engine for name, engine in engines(root).items() if engine.folder.is_dir()}


# ---------- unpack ----------

def unpack_zip(archive, folder, digests):
    """Add the archive's files to the folder, and {name: SHA-256} of each to digests."""
    with zipfile.ZipFile(archive) as packed:
        for member in packed.infolist():
            path = PurePosixPath(member.filename)
            if path.is_absolute() or ".." in path.parts or ":" in member.filename:
                raise ValueError(f"{archive.name}: unexpected member {member.filename!r}")
            if member.is_dir():
                continue
            target = folder.joinpath(*path.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256()
            with packed.open(member) as source, target.open("xb") as copy:
                while chunk := source.read(1 << 20):
                    digest.update(chunk)
                    copy.write(chunk)
            digests[str(path)] = digest.hexdigest()


def write_list(folder, digests):
    """The list of files a second setup checks the folder against (bench_setup.damaged)."""
    text = "".join(f"{digest} {name}\n" for name, digest in sorted(digests.items()))
    with (folder / "BUNDLE.sha256").open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)


def file_digest(engine, name):
    """The SHA-256 of one file of the engine, from its list."""
    for line in (engine.folder / "BUNDLE.sha256").read_text(encoding="utf-8").splitlines():
        digest, listed = line.split(maxsplit=1)
        if listed == name:
            return digest
    raise ValueError(f"{engine.folder}: no {name}")


# ---------- start ----------

def environment(engine):
    """The engine's environment, without this shell's own settings for llama.cpp, its threads or Python."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
        ("LLAMA_ARG_", "GGML_", "OMP_", "KMP_", "PYTHON"))}
    if engine.name == LITERT:
        env.update(PYTHONPATH=str(engine.folder), PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
                   PYTHONIOENCODING="utf-8")
    return env


def llama_server(engine, *arguments):
    """The command that starts this llama.cpp build."""
    return [engine.folder / "llama-server.exe", *arguments]


def said(command, engine, timeout=120):
    """What a program of the engine prints. ValueError when it does not start or fails."""
    try:
        ran = subprocess.run([str(part) for part in command], env=environment(engine), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
                             encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(str(exc)) from exc
    if ran.returncode:
        lines = ran.stdout.strip().splitlines()
        # Windows' own codes are easier to look up in hex: 0xC0000135 is a DLL that is not there
        code = f"0x{ran.returncode & 0xFFFFFFFF:08X}" if not 0 <= ran.returncode < 256 else ran.returncode
        raise ValueError(f"exit code {code}{f': {lines[-1]}' if lines else ''}")
    return ran.stdout


def version(engine):
    """The version the engine itself names: the proof that it starts on this PC. ValueError when it is another one."""
    if engine.name == LITERT:
        # The import alone does not load the package's DLL; a call into it does. The version is the package's metadata.
        out = said([sys.executable, "-c", "import importlib.metadata, litert_lm; "
                    "litert_lm.set_min_log_severity(litert_lm.LogSeverity.INFO); "
                    "print('version', importlib.metadata.version('litert-lm-api'))"], engine)
        found = re.search(r"^version (\S+)$", out, re.M)
        name = found and "v" + found[1]
    else:
        out = said(llama_server(engine, "--version"), engine)
        found = re.search(r"\bbuild (\d+), commit [0-9a-f]+", out)
        name = found and "b" + found[1]
    if name != engine.tag:
        raise ValueError(f"it says {name or out.strip()[:200]!r}, not {engine.tag}")
    return name


class Device(NamedTuple):
    """A GPU as a llama.cpp build lists it."""
    id: str            # CUDA0, Vulkan0
    name: str
    total_mib: int
    free_mib: int


def devices(engine):
    """The GPUs this llama.cpp build finds, in its order."""
    out = said(llama_server(engine, "--list-devices"), engine)
    return [Device(m[1], m[2].strip(), int(m[3]), int(m[4])) for m in
            re.finditer(r"^\s+((?:CUDA|Vulkan)\d+): (.+) \((\d+) MiB, (\d+) MiB free\)\s*$", out, re.M)]


# ---------- this PC ----------

def nvidia_smi():
    """[(GPU, driver, compute capability)] from NVIDIA's own tool, or [] when it is not there or does not answer."""
    tool = shutil.which("nvidia-smi")
    if not tool:
        return []
    try:
        ran = subprocess.run([tool, "--query-gpu=name,driver_version,compute_cap", "--format=csv,noheader"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60,
                             encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = [[part.strip() for part in line.split(",")] for line in ran.stdout.splitlines()]
    return [tuple(row) for row in rows if len(row) == 3] if ran.returncode == 0 else []


def cuda_refusal(gpus):
    """Why the CUDA build is of no use here, or None. gpus: nvidia_smi's rows, at least one."""
    def number(text):
        found = re.match(r"\d+(\.\d+)?", text)
        return float(found[0]) if found else 0.0

    name, driver, _ = gpus[0]
    if number(driver) < CUDA_DRIVER:
        return f"the NVIDIA driver is {driver} and CUDA 13 needs {CUDA_DRIVER} or newer"
    if all(number(compute) < CUDA_COMPUTE for _, _, compute in gpus):
        return f"CUDA 13 has no code for the {name}"
    return None


def arm64():
    """Whether the processor is an Arm one, also when an x86-64 Python runs on it."""
    process, native = ctypes.c_ushort(), ctypes.c_ushort()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.IsWow64Process2.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort)]
    done = kernel.IsWow64Process2(kernel.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native))
    return bool(done) and native.value == ARM64


def missing_runtime():
    """The first file of Microsoft's Visual C++ runtime that Windows does not have, or None."""
    system = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    return next((name for name in VC_RUNTIME if not (system / name).is_file()), None)

"""An Android engine build this host has no copy of: where its files come from, and the fetch into android/bin/.

For the evening step of scripts/dashboard_job.py (docs/dashboard-recurring-job-v1.md section 13). A LiteRT-LM build comes
from the public release archive releases/index.json names (its size and SHA-256 there; scripts/pin_bump.py downloads,
unpacks and checks it), an ExecuTorch build for the CPU too (a Vulkan or QNN one has no archive), a llama.cpp release from
its own fetch script. What was fetched
gets its folder only when its files are those of android/engine-pins.json (run_cell.side_build_problem).
"""
import collections
import fcntl
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tarfile
import sys
from tempfile import TemporaryDirectory

import pin_bump
from release_manifest import LICENCE_FILES, SHA256, android_litert_release, by_key, read_json, require

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "releases/index.json"
LLAMA_FETCH = ROOT / "android/scripts/fetch_llama_android.sh"
FETCH_TIME_S = 1800

# name: what is fetched, for the log; bytes: its packed size, 0 when only the fetch tells; get(folder, pause): put the build
# into a new folder below `folder` and return it, `pause` as in fetch
Source = collections.namedtuple("Source", "name bytes get")


def source(build, index=None):
    """The Source of a side build (run_cell.SideBuild), None when it has no public one."""
    if build.engine == "litert-lm":
        index = read_json(INDEX) if index is None else index
        version, gpu = build.label.removesuffix("-pregpu"), build.label.endswith("-pregpu")
        choice = android_litert_release(index, build.label)
        if not choice:
            return None
        require(len(choice["archives"]) == 1, f"{build.label}: expected one Android archive in the release index")
        release = by_key(index["releases"], "tag")[choice["tag"]]
        row = by_key(release["archives"], "name")[choice["archives"][0]]
        return Source(row["name"], row["bytes"], lambda folder, pause: pin_bump.stage_android(
            folder, (release["tag"], row), build.label, version, gpu, pause)[0])
    if build.engine == "executorch":
        index = read_json(INDEX) if index is None else index
        release = by_key(index["releases"], "tag").get(f"android-executorch-{build.label}")
        if not release or os.path.basename(build.local) != f"executorch-{build.label}":     # another backend's folder
            return None
        rows = [row for row in release["archives"] if row.get("variant") == "xnnpack"]
        require(len(rows) == 1 and rows[0].get("files"), f"{release['tag']}: expected one archive with its files in the release index")
        return Source(rows[0]["name"], rows[0]["bytes"], lambda folder, pause: executorch(folder, release["tag"], rows[0], pause))
    release = re.fullmatch(r"(b[0-9]+)(?:-(snapdragon))?", build.label)
    if build.engine == "llama.cpp" and release:
        return Source(f"{LLAMA_FETCH.name} {build.label}", 0, lambda folder, pause: llama(folder, build, *release.groups("")))
    return None


def how_to_get(runtime, tag, bin_dir):
    """The finished command that puts a published build into the folder of the builds, None for a build that is not published."""
    default = str(ROOT / "android" / "bin")
    where = "android/bin" if os.path.abspath(bin_dir) == default else shlex.quote(os.path.abspath(bin_dir))
    if runtime == "llama.cpp":
        release = re.fullmatch(r"(b\d+)(-snapdragon)?", tag)
        return release and (f"LLAMA_TAG={release[1]} " + ("LLAMA_FLAVOR=snapdragon " if release[2] else "") +
                            (f"BENCH_BIN_ROOT={where} " if where != "android/bin" else "") + "android/scripts/fetch_llama_android.sh")
    if runtime != "litert-lm":
        return None
    build = android_litert_release(read_json(INDEX), tag)
    if not build:
        return None
    archive = build["archives"][0]
    return (f"mkdir -p {where} && curl -fL {pin_bump.RELEASE_DOWNLOAD}/{build['tag']}/{archive} | tar xz -C {where} && "
            f"mv {where}/{archive.removesuffix('.tar.gz')} {where}/{tag}")


# Runs argv[1:] in a process group of its own and ends it once standard input does: whoever holds the other end is gone then.
BOUND = """import os, signal, subprocess, sys, threading
child = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, start_new_session=True)
def gone():
    sys.stdin.buffer.read()
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
threading.Thread(target=gone, daemon=True).start()
code = child.wait()
sys.stdout.flush()
os._exit(code if code >= 0 else 128 - code)
"""


def run_bound(command, cwd=None, env=None, timeout=None):
    """(exit code, output) of COMMAND. It and what it started end with this process, however that ends, and after `timeout`
    seconds (subprocess.TimeoutExpired)."""
    ours, theirs = os.pipe()
    try:
        child = subprocess.Popen([sys.executable, "-c", BOUND, *map(str, command)], cwd=cwd, env=env, stdin=ours,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    except BaseException:
        os.close(theirs)
        raise
    finally:
        os.close(ours)
    try:
        said = child.communicate(timeout=timeout)[0]
    finally:
        os.close(theirs)
        child.wait()
        child.stdout.close()
    return child.returncode, said


def fetch_llama(folder, tag, flavor="", sha256=None):
    """Unpack the Android asset of llama.cpp's release TAG below FOLDER with its fetch script, which writes a pin of what it
    unpacked: into FOLDER's pins.json, not into the registry. `sha256`: the asset's, when the caller knows it."""
    code, said = run_bound(["bash", LLAMA_FETCH], timeout=FETCH_TIME_S,
                           env=dict(os.environ, LLAMA_TAG=tag, LLAMA_FLAVOR=flavor, LLAMA_SHA256=sha256 or "",
                                    BENCH_BIN_ROOT=str(folder), LLAMA_PINS_FILE=str(folder / "pins.json")))
    last = re.split(r"[\r\n]+", said.strip())[-1]      # what stopped it: curl draws its progress before that
    require(code == 0, f"{LLAMA_FETCH.name} exit {code}: {last[:300]}")


def llama(folder, build, tag, flavor):
    """The Source.get of a llama.cpp build."""
    fetch_llama(folder, tag, flavor)
    return folder / os.path.basename(build.local)


def executorch(folder, tag, row, pause):
    """The programs of an ExecuTorch archive with its licence texts and build record, each file the one the index names."""
    packed, out, top = folder / row["name"], folder / "build", row["name"].removesuffix(".tar.gz")
    pin_bump.download_archive(tag, row, packed, pause)
    pause()
    out.mkdir()
    names = {*row["files"], "BUILD_INFO.json", "SHA256SUMS"}
    with tarfile.open(packed) as tar:
        for member in tar:
            if member.name == top and member.isdir():
                continue
            prefix, _, name = member.name.partition("/")
            require(prefix == top and name in names and member.isfile(), f"{row['name']}: unexpected or duplicate {member.name!r}")
            names.remove(name)
            with tar.extractfile(member) as source, (out / name).open("xb") as dest:
                shutil.copyfileobj(source, dest, length=1 << 20)
            (out / name).chmod(0o755 if name in row["files"] and name not in LICENCE_FILES else 0o644)
    require(not names, f"{row['name']}: without {', '.join(sorted(names))}")
    for name, sha256 in row["files"].items():
        require(SHA256.fullmatch(sha256) and pin_bump.sha256_file(out / name) == sha256, f"{row['name']}: {name} is not the listed file")
    return out


def fetch(build, found, problem, pause=lambda: None):
    """Get `build` from its Source into its folder on this host. One fetch at a time: the evening steps of the phones start
    together, and the second one finds the folder there. `problem`(build): why a folder is not that build, or None.
    `pause`(): asked before each step that keeps this computer busy, returns when it may start or ends the fetch with an
    exception; llama.cpp's own script downloads and unpacks in one step."""
    local = Path(build.local)
    local.parent.mkdir(parents=True, exist_ok=True)
    with open(local.parent / ".fetch.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if local.exists():
            return
        with TemporaryDirectory(prefix=".fetch-", dir=local.parent) as folder:
            staged = found.get(Path(folder), pause)
            pause()
            why = problem(build._replace(local=str(staged)))
            require(why is None, f"{found.name}: {why}")
            staged.rename(local)


def fill(build, pins, found, pause=lambda: None):
    """Add only absent programs. Check each against the pin before linking it into the existing folder."""
    import run_cell
    local = Path(build.local)
    with open(local.parent / ".fetch.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        missing = run_cell.missing_programs(build, pins)
        if not missing or run_cell.side_build_problem(build, pins, required=()):
            return
        with TemporaryDirectory(prefix=".fetch-", dir=local.parent) as folder:
            staged = found.get(Path(folder), pause)
            pause()
            for copy in run_cell.side_build_files(build._replace(local=str(staged)), pins):
                if copy.path in missing and copy.local and run_cell.sha256_file(copy.local) == copy.sha:
                    target = local / copy.path[len(build.path) + 1:]
                    target.parent.mkdir(parents=True, exist_ok=True)
                    os.link(copy.local, target)


def check_programs(build, pins, required, index=None):
    """Try to complete a release already on this host. A failed fetch costs only the required programs still missing."""
    import run_cell
    if os.path.isdir(build.local) and run_cell.missing_programs(build, pins):
        try:
            if found := source(build, index):
                fill(build, pins, found)
        except Exception:
            # The local check below names each unavailable program.
            pass
    return run_cell.side_build_problem(build, pins, required=required)

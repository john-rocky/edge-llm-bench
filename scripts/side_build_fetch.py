"""An Android engine build this host has no copy of: where its files come from, and the fetch into android/bin/.

For the evening step of scripts/dashboard_job.py (docs/dashboard-recurring-job-v1.md section 13). A LiteRT-LM build comes
from the public release archive releases/index.json names (its size and SHA-256 there; scripts/pin_bump.py downloads,
unpacks and checks it), a llama.cpp release from its own fetch script. An ExecuTorch build has neither. What was fetched
gets its folder only when its files are those of android/engine-pins.json (run_cell.side_build_problem).
"""
import collections
import fcntl
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

import pin_bump
from release_manifest import PLATFORMS, by_key, read_json, require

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
        choice = index["latest"].get(PLATFORMS["android"], {}).get(version, {}).get("pregpu" if gpu else "standard")
        if not choice:
            return None
        require(len(choice["archives"]) == 1, f"{build.label}: expected one Android archive in the release index")
        release = by_key(index["releases"], "tag")[choice["tag"]]
        row = by_key(release["archives"], "name")[choice["archives"][0]]
        return Source(row["name"], row["bytes"], lambda folder, pause: pin_bump.stage_android(
            folder, (release["tag"], row), build.label, version, gpu, pause)[0])
    release = re.fullmatch(r"(b[0-9]+)(?:-(snapdragon))?", build.label)
    if build.engine == "llama.cpp" and release:
        return Source(f"{LLAMA_FETCH.name} {build.label}", 0, lambda folder, pause: llama(folder, build, *release.groups("")))
    return None


def llama(folder, build, tag, flavor):
    """The release's Android asset by its fetch script, which writes a pin of what it unpacked: not into the registry."""
    done = subprocess.run(["bash", str(LLAMA_FETCH)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors="replace", timeout=FETCH_TIME_S,
                          env=dict(os.environ, LLAMA_TAG=tag, LLAMA_FLAVOR=flavor, BENCH_BIN_ROOT=str(folder),
                                   LLAMA_PINS_FILE=str(folder / "pins.json")))
    require(done.returncode == 0, f"{LLAMA_FETCH.name} exit {done.returncode}: {done.stdout.strip()[-300:]}")
    return folder / os.path.basename(build.local)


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

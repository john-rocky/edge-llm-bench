"""Read the current LiteRT-LM pin shared by the weekly benchmark commands."""

import csv
import io
import json
import re

from release_manifest import VERSION, require
from validate_cells import lists_named, parse_line


LOCK = "environment.lock.json"
ANDROID_PINS = "android/engine-pins.json"
BOOTSTRAP = "ios/BenchmarkApp/scripts/bootstrap.sh"
LOCK_BLOCKS = ("mac", "ios", "android")
SCHEDULE = "ops/dashboard-v1/schedule.json"
WINDOWS_PINS = "windows/engine-pins.json"
LINUX_FILES = "ops/linux-engines.json"
SUMMARY = "results/summary/device-runs.csv"
DEFAULT_TAG = re.compile(r'^(LITERTLM_TAG="\$\{LITERTLM_TAG:-)(' + VERSION + r')(\}")$', re.M)


def coherent_tag(litert, pins, bootstrap):
    matches = list(DEFAULT_TAG.finditer(bootstrap))
    require(len(matches) == 1, f"{BOOTSTRAP}: expected one LiteRT-LM default")
    tags = {f"{LOCK} {block}": litert[block]["tag"] for block in LOCK_BLOCKS}
    tags[ANDROID_PINS] = pins["android_pins"]["litert-lm"]
    tags[BOOTSTRAP] = matches[0][2]
    for field in ("tag_built", "observed"):
        if field in litert["android"]:
            tags[f"{LOCK} android.{field}"] = litert["android"][field]
    if len(set(tags.values())) != 1:
        raise ValueError("old pin mismatch: " + ", ".join(f"{path}={tag}" for path, tag in tags.items()))
    return tags[BOOTSTRAP]


def _machine_rows(read, runtime):
    """The options of the weekly rows of RUNTIME on the Windows PC and on the Linux machine, by platform."""
    rows = {"windows": [], "linux": []}
    for path in sorted(lists_named(read(SCHEDULE))):
        for line in read(path).splitlines():
            line = line.split("#", 1)[0]
            platform, engine = (line.split() + ["", ""])[:2]
            if platform in rows and engine == runtime:
                opts = parse_line(line)[-1]
                if not {"exclude", "manual"} & set(opts):
                    rows[platform].append(opts)
    return rows


def _ran(read, runtime, release):
    """(platform, arm) of every run of RELEASE with a speed. A build of llama.cpp stands there as b13368-win-cpu-x64."""
    return {(run["platform"], run["runtime"]) for run in csv.DictReader(io.StringIO(read(SUMMARY))) if run["decode_tps"]
            and run["runtime"].startswith(runtime) and (run["engine_version"] + "-").startswith(release + "-")}


def without_a_run(read, release):
    """One sentence for the Windows PC and one for the Linux machine where a backend of its LiteRT-LM rows has no run of RELEASE yet.
    One run on one backend is enough for missing_programs, so that a backend that a release breaks does not hold the pin for ever:
    this is for the person who approves the move."""
    rows, said = _machine_rows(read, "litert-lm"), []
    ran = _ran(read, "litert-lm", release) if any(rows.values()) else set()
    for platform, name in (("windows", "Windows"), ("linux", "Linux")):
        arms = [arm for at, arm in ran if at == platform]
        idle = {opts["backend"] for opts in rows[platform]} - {arm.split("-")[2] for arm in arms}
        if idle:
            said.append(f"{name} has no run of {release} on its {', '.join(sorted(idle)).upper()} yet")
    return said


def missing_programs(read, runtime, release, given=None, measured=True):
    """{platform: why} for the Windows PC and the Linux machine as far as RELEASE cannot be the pinned one there; {}: nothing on them
    stands against a move of the pin. Their weekly rows follow the pin with the phones' (session_check.py's pin-drift holds a
    LiteRT-LM row on an older release than the newest pin). They run a release only from its program on record, and the pin
    moves to a release that each of them has measured beside the pinned one; measured=False leaves that part out.
    LiteRT-LM and llama.cpp; {} for another runtime, whose programs are not kept there. read: the text of a file by its path,
    of a checkout or of a commit. given: what release_programs.programs says of RELEASE, for the step that is missing."""
    # The programs of the Mac and of the iPhone are on record nowhere yet: once they are, they are asked for here.
    if runtime not in ("litert-lm", "llama.cpp"):
        return {}
    rows, missing = _machine_rows(read, runtime), {}
    ran = {platform for platform, _ in _ran(read, runtime, release)} if measured and any(rows.values()) else set()
    for platform, name, path in (("windows", "Windows", WINDOWS_PINS), ("linux", "Linux", LINUX_FILES)):
        if not rows[platform]:
            continue
        # llama.cpp has an entry for each of its Windows builds, entered together and named after them
        entry = next((entry for label, entry in json.loads(read(path)).get(runtime, {}).items() if release in (label, entry.get("tag"))), None)
        if entry is None:
            step = (given or {}).get(platform)
            missing[platform] = f"{name} has no build of {release}: " + (
                step.partition(": ")[2] or step if isinstance(step, str)
                else f"it is on record, but not in {path} yet" if step else f"none in {path}")
        elif (platform, runtime) == ("windows", "litert-lm") and not entry.get("openvino_dir") \
                and any(opts.get("backend") == "npu" for opts in rows[platform]):
            missing[platform] = f"{name} cannot run its NPU row on {release}: the entry in {path} names no OpenVINO runtime (openvino_dir)"
        elif measured and platform not in ran:
            missing[platform] = f"{name} has not measured {release} yet: no run of it in {SUMMARY}"
            if not any(opts.get("beside") == release for opts in rows[platform]):
                missing[platform] += ", and no line of its lists runs it beside the pinned one" + (
                    f" (release_mornings in {SCHEDULE})" if platform == "windows" else "")
    return missing

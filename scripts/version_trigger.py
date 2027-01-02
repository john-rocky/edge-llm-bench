#!/usr/bin/env python3
"""Prepare release review requests and apply their approved patches."""

import argparse
from collections import Counter, defaultdict, namedtuple
from concurrent.futures import ThreadPoolExecutor
import contextlib
from datetime import date, datetime
import hashlib
import importlib.util
from http.client import HTTPException
import io
import itertools
import fcntl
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
import textwrap
import threading
import time

sys.dont_write_bytecode = True

import bench_setup
import dashboard_plan
import hold_eta
import litert_weekly_pin
import mac_build
import pin_bump
import mac_program
import pin_watch
from release_manifest import read_json, require, write_json
import release_road
from render_dashboard import arm_of
import side_build_fetch
from validate_cells import (BESIDE_TAG, ENDURANCE_TASK, MAC_BESIDE_PROGRAMS, beside_builds, cell_key, is_release, mac_pair_errors,
                            parse_exclude_on, parse_line, same_line, twin_of)
from run_windows_matrix import LLAMA_FLAVOR, native_counts, windows_package

ROOT = Path(__file__).resolve().parents[1]
RUNTIMES = {
    "litert-lm": "litert-lm",
    "llama.cpp": "llama.cpp",
    "executorch": "executorch",
    "mlx-swift": "mlx-swift",
    "mlx-swift-lm": "mlx-swift",
}
# The phones in the order the request names them; a week has seven nights, one a phone's own firing (hold_eta.PhoneWeek)
PHONES = ("s26", "pixel11pro", "pixel8a")
PINS = "android/engine-pins.json"
# the registries of the machines whose lists name a release only when its program is on record
PROGRAM_PINS = ("windows/engine-pins.json", "ops/linux-engines.json")
MAC_PINS = "ops/beside-pins.json"
NOTHING_TO_RUN = 11     # run's exit code when every newer release it found has no line to run and no pin to move
WEEK_NIGHTS = 7
# A run with lines beside still ends in its night when it starts this much late: without it a phone that is taken for
# some minutes at the firing's time would lose the pinned lines of the run too.
LATE_START_S = 900
# and inside its list's own time limit (timeout_hours), with the share more that the job asks for (dashboard_job.LIMIT_SHARE)
LIMIT_SHARE = 1.15
WORK_NAME, REQUEST_NAME, OWNED = "version-trigger-", ".request-", "run.lock"      # a run's folders, and the mark in the first
FORCED_TASK = "native-benchmark-1024x256"
STRESS = "stress"    # the tag of a phone's stress list in schedule.json: a list of settings of its own, not of the table's
MAC_NATIVE_LIST = re.compile(r"(^|/)dashboard-native-v1-mac\.cells$")    # the Mac's 1,024 / 256 rows, a part of its week
NO_TIME = "no-time-in-the-week"    # exclude-on= reason of a line beside on a phone whose week does not hold it
NO_FILE = "release-without-this-phones-file"      # and on a phone whose file of the release is not in the registry
NOT_NAMED = "new-release-not-measured-on-this-phone"    # and on a phone that the request leaves out (--on)
# the tasks in the order of the page (scripts/history_page/standings.py TASK_ORDER): the first one that a phone runs is its first table
PAGE_TASKS = ("native-benchmark-1024x256", "long-context-1024-gen256", "native-benchmark-20x128", "short-chat")
BY_HAND = {"executorch": ("mac",)}      # the platforms where a person does a step before the push (device_steps)
# What the scan of a run reads, taken from HEAD (pin_watch.report and the competitor pins).
SCAN_PATHS = ("environment.lock.json", "android/engine-pins.json", "ios/BenchmarkApp/scripts/bootstrap.sh",
              "ops", "matrices")
# git rev-parse --local-env-vars, for a git that cannot list them
LOCAL_GIT_VARIABLES = ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
                       "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE",
                       "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
                       "GIT_SHALLOW_FILE", "GIT_COMMON_DIR")
RED = 3     # apply's exit code when the checks do not carry the part
# When a step of the checks is ended. A full computer makes a step slow, not wrong, so time by the clock alone says little:
#   idle: its processes used no processor time for so many readings in a row, LOOK seconds apart: it hangs
#   busy: they used so many seconds of processor time, some times what the longest step needs (a request says what each step took)
#   wall: seconds by the clock, so that nothing stands for ever
Limits = namedtuple("Limits", "idle busy wall look")
SHORT = 30      # seconds: a step that took less in the last run is in the first wave of the checks (check_trees)
STEP_LIMITS = Limits(idle=20, busy=2 * 3600, wall=3 * 3600, look=30)
NEAR = 0.7      # a step that used more of a limit than this is named in the request (near_limit), before it grows past it
# steps whose file has its cases in groups, any of which can run alone (--group NAME) and which it names itself (--list)
IN_GROUPS = ("python scripts/dashboard_job_selftest.py",)
FROM_OUTSIDE = (signal.SIGHUP, signal.SIGINT, signal.SIGKILL, signal.SIGTERM)     # what ends a step that did nothing wrong
AGAIN = 2   # how often a check that is red with a part alone is run again before it counts against the part
ERRORS = (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError,
          subprocess.SubprocessError)


class Red(Exception):
    """The checks do not carry the part that was asked for."""


def git(root, *args, stdin=None):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, input=stdin)
    command = next(arg for before, arg in zip(("", *args), args) if "-c" not in (before, arg))
    require(result.returncode == 0, result.stderr.decode(errors="replace").strip()
            or f"git {command} exited {result.returncode}")
    return result.stdout


def revision(root, rev):
    return git(root, "rev-parse", "--verify", rev).decode().strip()


def checkout(path):
    root = Path(path).resolve()
    require(Path(git(root, "rev-parse", "--show-toplevel").decode().strip()).resolve() == root,
            f"{root}: expected the root of a git checkout")
    return root


def outside(root, path):
    path = Path(path).resolve()
    require(not path.is_relative_to(root), f"{path}: must be outside the checkout being read")
    return path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_optional(path):
    """A registry that an older checkout may not have yet reads as empty."""
    return read_json(path) if path.exists() else {}


def version_key(runtime, tag):
    pattern = r"b([0-9]+)" if runtime == "llama.cpp" else r"v?([0-9]+)\.([0-9]+)\.([0-9]+)"
    match = re.fullmatch(pattern, tag)
    require(match, f"invalid version {tag!r} for {runtime}")
    return tuple(map(int, match.groups()))


def early_release(report):
    """The newest LiteRT-LM release that some platforms have all bundles of, when not all of them have it yet -> dict(version,
    platforms) or None. Those platforms measure it beside the pin at once. The pin waits for all of them (new_version)."""
    newest = {platform: row["newest"] for platform, row in report["platforms"].items() if row["newest"]}
    all_have, key = report["new_version"] or report["platforms"]["android"]["pinned"], pin_watch.version_key
    version = max(newest.values(), key=key, default=all_have)
    if key(version) <= key(all_have):
        return None
    return dict(version=version, platforms=[platform for platform, tag in newest.items() if tag == version])


def releases_of(row):
    """[(version, the platforms that have it, or None for all of them)] a row of the scan asks for."""
    early = row.get("early")
    return ([(row["new_version"], None)] if row.get("new_version") else []) + (
        [(early["version"], early["platforms"])] if early else [])


def scan(root, index_source, upstream_path):
    rows = {}
    index = upstream = None
    try:
        index = pin_watch.read_index(index_source)
        report = pin_watch.report(index, root)
        rows["litert-lm"] = dict(pinned=report["platforms"]["android"]["pinned"],
                                 new_version=report["new_version"], platforms=report["platforms"])
        early = early_release(report)
        if early:
            rows["litert-lm"]["early"] = early
    except ERRORS as error:
        rows["litert-lm"] = {"error": str(error)}

    upstream_error = None
    if upstream_path:
        try:
            upstream = read_json(Path(upstream_path).resolve())
            require(isinstance(upstream, dict), "upstream must be a JSON object")
        except ERRORS as error:
            upstream_error = str(error)
            upstream = None
    for runtime in list(RUNTIMES)[1:]:
        try:
            if upstream_error:
                raise ValueError(upstream_error)
            if upstream is None or runtime not in upstream:
                rows[runtime] = {"status": "not read", "why": ((upstream or {}).get("not_read") or {}).get(runtime)}
                continue
            arms = read_json(root / "environment.lock.json")["arms"]
            if runtime == "mlx-swift":
                pinned = arms["mlx-swift-lm"]["mac"]["mlx_swift"]
            elif runtime == "mlx-swift-lm":
                pinned = arms[runtime]["mac"]["tag"]
            else:
                pinned = arms[runtime]["tag"]
            newest = upstream[runtime]
            newer = version_key(runtime, newest) > version_key(runtime, pinned)
            rows[runtime] = dict(pinned=pinned, new_version=newest if newer else None)
        except ERRORS as error:
            rows[runtime] = {"error": str(error)}
    return rows, index, upstream


def print_scan(rows, as_json=False):
    if as_json:
        print(json.dumps(rows, indent=2))
    for runtime, row in rows.items():
        if "error" in row:
            print(f"{runtime}: error: {row['error']}", file=sys.stderr)
        elif not as_json:
            if row.get("status") == "not read":
                print(f"{runtime}: not read" + (f": {row['why']}" if row["why"] else ""))
            else:
                detail = "no newer release"
                if row["new_version"]:
                    detail = f"new {row['new_version']}"
                    if "platforms" in row:
                        detail += " on " + ", ".join(row["platforms"])
                if row.get("early"):
                    have = row["early"]["platforms"]
                    detail += (f"; {row['early']['version']} on {', '.join(have)} so far, not on "
                               + ", ".join(platform for platform in row["platforms"] if platform not in have))
                print(f"{runtime}: pinned {row['pinned']}, {detail}")


def not_read_line(rows):
    """The last word of a scan that did not read every engine; None when it read them all."""
    left = [runtime for runtime, row in rows.items() if row.get("status") == "not read"]
    if left:
        return (f"Not all engines were looked up: {len(left)} of {len(rows)} ({', '.join(left)}) are read "
                "only with --upstream FILE.")
    return None


def weekly_files(root):
    return weekly_lists(root, read_json(root / pin_watch.SCHEDULE))


def weekly_lists(root, schedule):
    """The weekly lists and their devices, also for a schedule read from a commit."""
    devices = defaultdict(set)

    def add(file, device):
        path = Path(file)
        require(not path.is_absolute() and ".." not in path.parts,
                f"invalid weekly cells path: {file}")
        require((root / path).resolve() == root / path,
                f"weekly cells path contains a symlink: {file}")
        devices[str(path)].add(device)

    if schedule.get("cells"):
        add(schedule["cells"], "(all, page)")
    for key, device in schedule["devices"].items():
        if device["platform"] == "ddp":
            continue
        if device.get("cells"):
            add(device["cells"], key)
        # not "monthly": a new version's lines beside the pinned ones are measured in the week, not once a month
        for field in ("parts", "split", "extra_cells"):
            for entry in device.get(field, []):
                add(entry["cells"], key)
                # A Mac part's rungs partition its rows and are what a sitting runs: a twin goes
                # into the rung that holds its pinned line as well (validate_cells --check-rungs).
                for rung in entry.get("rungs", []):
                    add(rung, key)
    anchors = str(Path(schedule["anchors"])) if schedule.get("anchors") else None
    return {file: sorted(devices[file]) for file in sorted(devices) if file != anchors}


def executorch_runner_field(opts, model, lock):
    """The ops/beside-pins.json field the Mac runner checks for this line (scripts/executorch_mac.py)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "android/bench"))
    try:
        from parsers import EXECUTORCH_PASS_PROGRAMS, executorch_runner_for
    finally:
        sys.path.pop(0)
    runner = executorch_runner_for(opts.get("file") or model)
    backend = opts.get("backend", "xnnpack")
    if runner is None:
        return None, None, None
    if pinned_mac_runner(lock, EXECUTORCH_PASS_PROGRAMS.get(runner), backend):   # executorch_mac.program_of
        runner = EXECUTORCH_PASS_PROGRAMS[runner]
    return runner, backend, f"mac_{runner}_sha256" if backend == "xnnpack" else f"mac_{runner}_{backend}_sha256"


def pinned_mac_runner(lock, runner, backend):
    """The pinned runner's sha256 for this runner and backend, read as scripts/executorch_mac.py reads it."""
    try:
        mac = lock["arms"]["executorch"]["mac"]
        mac = mac if backend == "xnnpack" else mac["backends"][backend]
        return mac["binaries"][runner].get("sha256")
    except (KeyError, TypeError, AttributeError):
        return None


def sha256_value(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def build_files(entry):
    """The file hashes of an android/engine-pins.json entry that can witness a build on the phone: each
    tool's sha256 and the libraries, kept only when they are real sha256 values."""
    files = {key: value for key, value in entry.items() if key.endswith("_sha256") and sha256_value(value)}
    libraries = entry.get("so_files")
    if isinstance(libraries, dict) and libraries and all(map(sha256_value, libraries.values())):
        files["so_files"] = libraries
    return files


def stamped_as(entry, other):
    """Whether android/bench/run_cell.py's observed_engine could stamp OTHER while ENTRY's build is the
    one on the phone: a tool of OTHER has ENTRY's hash and every library OTHER names is ENTRY's too."""
    files = build_files(entry)
    tools = any(key != "so_files" and other.get(key) == value for key, value in files.items())
    libraries, theirs = files.get("so_files", {}), other.get("so_files") or {}
    if not isinstance(theirs, dict):
        return tools  # a registry entry this reader cannot follow counts as a possible stamp
    return tools and all(libraries.get(name) == value for name, value in theirs.items())


def at_least(runtime, tag, version):
    """Whether TAG is VERSION or a later release (False for a tag that is not a release)."""
    try:
        return version_key(runtime, tag) >= version_key(runtime, version)
    except ValueError:
        return tag == version


def mac_versions(lock):
    """{runtime: the release the Mac's pinned program has} of environment.lock.json."""
    arms = lock.get("arms", {})
    mac = lambda arm: arms.get(arm, {}).get("mac") or {}
    return {"litert-lm": mac("litert-lm").get("tag"),
            "llama.cpp": mac("llama.cpp").get("tag") or arms.get("llama.cpp", {}).get("tag"),
            "mlx-swift": mac("mlx-swift-lm").get("mlx_swift")}


def mac_program_options(root, name, runtime, model, task, opts, version, lock, enabled):
    """twin_options for a Mac line of the yardstick: its twin runs a second program (scripts/mac_beside.py), published for
    LiteRT-LM, built on this Mac and named in ops/beside-pins.json for MLX Swift, either for llama.cpp."""
    if name == "mlx-swift-lm":
        return None, "a Mac program is chosen by its mlx-swift release; mlx-swift-lm has only a commit in releases/index.json"
    if not enabled:
        return None, "pairs on the Mac are switched off (use --on mac or --mac-pairs)"
    pin = mac_versions(lock)[runtime]
    if not pin or at_least(name, pin, version):
        return None, f"the Mac's pinned program already has {pin}" if pin else "no pinned release for the Mac to compare with"
    wrong = mac_pair_errors(runtime, model, task, {**opts, "beside": version}, (runtime, model, task, opts))
    if wrong:
        return None, wrong[0]
    if mac_program.registered(version, root):
        return {"beside": version}, None
    try:
        if runtime == "mlx-swift":      # compiled into the program: only one from the pinned program's own code will do
            raise ValueError
        mac_program.beside_archive(runtime, version, root)
    except (OSError, ValueError, KeyError) as exc:
        if runtime in mac_program.OWN_BUILDS:
            return None, (f"no Mac program with {'MLX Swift' if runtime == 'mlx-swift' else runtime} {version} yet "
                          f"(scripts/build_mac_beside.py {version} builds it)")
        return None, f"{exc}: run this again when the Mac program is published"
    return {"beside": version}, None


def windows_program(registry, runtime, backend, tag, engine=None):
    """The entry of windows/engine-pins.json that a Windows row of this backend runs at this release, or None."""
    if engine == "package":
        return registry.get("litert-lm-package", {}).get(tag)
    entries = registry.get(runtime, {})
    return entries.get(tag) if runtime == "litert-lm" else next(
        (e for e in entries.values() if (e.get("tag"), e.get("flavor")) == (tag, LLAMA_FLAVOR.get(backend or ""))), None)

def gpu_line(runtime, opts):
    """The release a llama.cpp GPU line of a Snapdragon phone runs, None for any other line. It names its build in the list
    (engine-build=<tag>-snapdragon), so its pin is that one, which can be older than android_pins."""
    named = re.fullmatch(r"(b[0-9]+)-snapdragon", opts.get("engine-build", ""))
    return named[1] if named and (runtime, opts.get("backend")) == ("llama.cpp", "gpu") else None


def phone_builds(runtime, opts, phone, version, pin):
    """(the build the pinned line runs on PHONE (ro.product.model), the one the line beside it runs there), always of the same kind: the
    release's own, LiteRT-LM's GPU build or llama.cpp's Snapdragon file of either release (validate_cells.beside_builds). Of a
    llama.cpp CPU line that names no build, the phone's setting says the kind (android/bench/phone_settings.py row_options)."""
    base = opts.get("engine-build")
    label = version if not base or version.endswith("-snapdragon") else version + base[len(gpu_line(runtime, opts) or pin):]
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "android/bench"))
    try:
        from phone_settings import row_options
    finally:
        sys.path.pop(0)
    return (row_options(runtime, opts, phone, release=pin).get("engine-build", pin),
            row_options(runtime, {**opts, "engine-build": label, "beside": version}, phone).get("engine-build", label))


def build_problem(runtime, opts, base, label, version, builds):
    """Why LABEL cannot run beside BASE for this Android line, None when it can: both are in the registry (BUILDS), LABEL is of the
    release VERSION, has every hash that BASE's entry has, and no other entry could stamp its records."""
    if runtime == "llama.cpp" and base.endswith("-snapdragon") != label.endswith("-snapdragon"):
        return f"names {base}, and the phone's setting runs the other file of a newer release"
    if not isinstance(builds.get(base), dict):
        return f"no entry for the pinned Android {runtime} build in android/engine-pins.json to compare with"
    entry = builds.get(label)
    if not isinstance(entry, dict):
        return f"no side build {label} in android/engine-pins.json"
    # android/bench/run_cell.py launches a beside line only when the build it observes is this
    # release: its files must be this entry's alone, and the entry must name this release.
    files = build_files(entry)
    if not files or not is_release(entry.get("engine_version", label), version):
        return f"the {label} entry in android/engine-pins.json does not identify the {version} build"
    if gpu_line(runtime, opts) and "script_settings" not in entry:
        return f"the {label} entry in android/engine-pins.json does not say how that release starts its tools"
    # Every hash the pinned build's entry records (each tool a task may launch, the libraries)
    # must be there for the new build too, as a sha256 value.
    missing = sorted(set(build_files(builds[base])) - set(files))
    if missing:
        return f"the {label} entry in android/engine-pins.json has no {', '.join(missing)}"
    # The libraries tell releases apart (a release's launchers can be byte-identical to the last
    # one's): another entry with these libraries is the same engine, and another entry that
    # observed_engine could match on this build's files would stamp the records with its label.
    for name, other in builds.items():
        if name == label or not isinstance(other, dict):
            continue
        if "so_files" in files and other.get("so_files") == files["so_files"]:
            return f"side build {label} has the same files as {name}: its records would not stamp {label}"
        if stamped_as(entry, other):
            return f"side build {label} holds {name}'s registered files: its records could stamp {name} instead of {label}"
    return None


def twin_options(platform, runtime, model, task, opts, version, android, beside, lock, phones=(), linux=None, windows=None):
    """(the options the line beside this one has in place of its own, None), or (None, why it gets none). PHONES: the
    ro.product.model of the phones that run the line; one of them with the build it needs is enough."""
    if "manual" in opts or "exclude" in opts:
        return None, "manual or excluded"
    if platform == "linux" and "beside" not in opts:   # its anchor rows are rows of the list like the others
        if version not in (linux or {}).get(runtime, {}):
            return None, (f"no Linux file of {version} in ops/linux-engines.json "
                          f"(scripts/linux_engines.py --register {runtime} {version})")
        return {"beside": version}, None
    if opts.get("anchor") == "1":
        return None, "session anchor line"
    if ENDURANCE_TASK.match(task):
        return None, "endurance task"
    if "beside" in opts:
        return None, "already a beside line"
    if platform == "windows" and windows is not None:
        pin = windows.get("windows_pins", {}).get("litert-lm-package" if opts.get("engine") == "package" else runtime)
        if pin and at_least(runtime, pin, version):
            return None, f"Windows already runs {pin} (windows_pins in windows/engine-pins.json)"
        entry = windows_program(windows, runtime, opts.get("backend"), version, opts.get("engine"))
        if opts.get("engine") == "package":
            current = windows_program(windows, runtime, opts.get("backend"), pin, "package")
            if not windows_package.ready(current, pin, opts) or not windows_package.ready(entry, version, opts):
                return None, f"no checked pair of Windows packages for {opts.get('file')} at {pin} and {version} in windows/engine-pins.json"
            if current["folder"] == entry["folder"] or current["sha256"] == entry["sha256"]:
                return None, f"Windows packages {pin} and {version} need different wheels and folders"
        if entry is None:
            return None, f"no Windows program of {version} for backend {opts.get('backend') or 'cpu'} in windows/engine-pins.json"
        if opts.get("backend") == "npu" and not entry.get("openvino_dir"):
            return None, f"the {version} entry in windows/engine-pins.json names no OpenVINO runtime (openvino_dir)"
        if runtime == "llama.cpp" and not native_counts(task) and not entry.get("llama_server_files"):
            return None, f"the {version} entry in windows/engine-pins.json names no llama-server (llama_server_files), which a text row runs"
        return {"beside": version}, None
    if platform == "android":
        if runtime not in ("litert-lm", "llama.cpp"):
            return None, "the Android driver takes beside= for litert-lm and llama.cpp lines only"
        builds = android.get(runtime, {})
        pin = android.get("android_pins", {}).get(runtime)
        if "engine-build" in opts:
            named = opts["engine-build"]
            if runtime == "litert-lm" and named == pin:
                return None, f"names the pinned release ({named}): this line gets the new release with the pin move"
            gpu = gpu_line(runtime, opts)
            if gpu and at_least(runtime, gpu, version):
                return None, f"runs {named} already"
            if not gpu and (not isinstance(pin, str) or named not in beside_builds(runtime, opts.get("backend"), pin)):
                return None, f"runs a side build ({named})"
        if not isinstance(pin, str):
            return None, f"no entry for the pinned Android {runtime} build in android/engine-pins.json to compare with"
        if at_least(runtime, pin, version):
            # the lock can trail the phones' own pin; a twin would measure the pinned build again
            return None, f"Android already runs {pin} (android_pins in android/engine-pins.json)"
        why = [build_problem(runtime, opts, *phone_builds(runtime, opts, phone, version, pin), version, builds) for phone in phones or (None,)]
        if all(why):
            return None, why[0]
        # the list names the release and not the file: the phone's setting does
        label = phone_builds(runtime, opts, None, version, pin)[1]
        return {"engine-build": label, "beside": version}, None
    if platform == "mac":
        if RUNTIMES.get(runtime) in MAC_BESIDE_PROGRAMS:
            return {"beside": version}, None    # when a published program has it: mac_program_options
        if runtime != "executorch":
            return None, "no beside= support for this runtime on the Mac; this line gets the new release with the pin move"
        entry = beside.get("executorch", {}).get(version)
        if not isinstance(entry, dict) or entry.get("engine_version", version) != version:
            return None, f"no runners for {version} in ops/beside-pins.json"
        runner, backend, field = executorch_runner_field(opts, model, lock)
        if not field or not entry.get(field):
            return None, f"no {field or 'runner'} for {version} in ops/beside-pins.json"
        # scripts/executorch_mac.py refuses a beside runner that is the pinned runner itself, and any
        # beside runner when the lock has no pinned runner to compare it with
        pinned = pinned_mac_runner(lock, runner, backend)
        if not pinned:
            return None, f"no pinned {runner} ({backend}) runner in environment.lock.json to compare with"
        if entry[field] == pinned:
            return None, f"the {field} registered for {version} is the pinned runner"
        return {"beside": version}, None
    return None, "no beside= support on this platform's runner; this line gets the new release with the pin move"


def identity(line):
    """The validator's own cell identity: a line with the same one is already that cell."""
    return cell_key(*parse_line(line.strip()))


def with_reasons(line, reasons):
    """LINE with the phones of REASONS, {phone: why it does not run it}, in its exclude-on=, without one when there are none."""
    if not reasons:
        return re.sub(r"\s+exclude-on=\S+", "", line)
    return twin_of(line, {"exclude-on": ";".join(f"{','.join(key for key, why in reasons.items() if why == each)}:{each}"
                                                 for each in dict.fromkeys(reasons.values()))})


def beside_note(version):
    """The start of the note that queue_twins puts over a release's lines in a list, whatever its day: a later round finds it by this,
    and the release road takes it out with the last of the lines."""
    return re.compile(rf"# beside twins \(\d{{4}}-\d\d-\d\d\): each line with beside={re.escape(version)} runs ")


def phone_tables(schedule):
    """Where the phones' lists take lines beside the pinned ones -> (the lists where every line may, those where only a
    line of the task with forced token counts may): the weekly table, whole and in its parts, and every other list of a
    phone's week but the stress list, whatever its name and its models. What else is in those (the text lines of the
    followed models, same bits, NPU, other runtimes) gets the new release with the pin move. llama.cpp's GPU lines take one
    in every one of these lists (gpu_line), on a phone that has the model in its "gpu_lines" (gpu_models)."""
    phones = [device for device in schedule["devices"].values() if device["platform"] == "android"]
    whole = {schedule["cells"], *(entry["cells"] for phone in phones for entry in phone.get("split", []))}
    return whole, {entry["cells"] for phone in phones for entry in phone.get("extra_cells", [])
                   if entry.get("tag") != STRESS} - whole


def mac_tables(schedule):
    """The Mac's lists that take pairs of two programs: the 1,024 / 256 list and the weekly table, whole, in its parts and
    in their rungs. Any other part with a set of its own (followed models, long contexts, same bits, Core AI) gets the
    new release with the pin move."""
    parts = [part for device in schedule["devices"].values() if device["platform"] == "mac"
             for part in device.get("parts", []) if "own_set" not in part or MAC_NATIVE_LIST.search(part["cells"])]
    return {schedule["cells"], *(file for part in parts for file in (part["cells"], *part.get("rungs", [])))}


def older_twin(line, following, name, version):
    """Is the next line this Mac line's twin with an earlier release? A pinned line has one twin: the new one's place."""
    try:
        platform, runtime, model, task, opts = parse_line(following)
        old = parse_line(line)
    except ValueError:
        return False
    return ((platform, runtime, model, task) == old[:4] and "beside" not in old[4] and "anchor" not in opts
            and "beside" in opts and not at_least(name, opts["beside"], version) and same_line(opts) == same_line(old[4]))


def named_on(root, names):
    """NAMES ("android", "android:s26": a platform as the lists call it, or one phone) -> {platform: its phones, or None for all}."""
    devices = read_json(root / pin_watch.SCHEDULE)["devices"]
    phones = {key for key, device in devices.items() if device["platform"] == "android"}
    out = {}
    for name in names:
        platform, one, phone = name.partition(":")
        require(platform in ("android", "ios", "mac", "windows", "linux") and (not one or (platform == "android" and phone in phones)),
                f"{name!r} is no platform and no phone of {pin_watch.SCHEDULE}")
        out[platform] = None if not one or out.get(platform, ()) is None else sorted({*out.get(platform, ()), phone})
    return out


def gpu_models(schedule, key):
    """The models whose llama.cpp GPU lines take a line beside on phone KEY: its "gpu_lines" in the schedule, none without the key."""
    said = schedule["devices"][key].get("gpu_lines", [])
    require(isinstance(said, list) and all(isinstance(model, str) for model in said),
            f"gpu_lines of {key} in {pin_watch.SCHEDULE}: want a list of model ids")
    return said


def takes_beside(schedule, key, runtime, model, opts):
    """Whether phone KEY takes a line beside this one: any but a llama.cpp GPU line of a model that it does not name."""
    return not gpu_line(runtime, opts) or model in gpu_models(schedule, key)


def hours_by_day(schedule, key, logs):
    """The hours by day (dashboard_job.week_hours) in which the computer of the job logs in LOGS measures the phone: its own file
    beside them names the file of the hours. [] without one."""
    own = Path(logs).resolve().parents[1] / "ops/local-paths.json"
    path = read_json(own).get("phone_day_hours") if own.exists() else None
    if not path:
        return []
    import dashboard_job
    return dashboard_job.week_hours(schedule, key, os.path.expanduser(path))


def fit_phones(root, twins, logs, given=None, named=None):
    """Which phone runs which line beside, by the time its week has: first the lines of the phone's first table on the page
    (PAGE_TASKS), then the others in the order of its lists. A run takes one more of them while it still ends in one night
    (LATE_START_S to spare) and in its list's time limit, and the phone's week in WEEK_NIGHTS (or in the nights it takes without them). What has no time stands
    in the phone's "wanted", in the same order. Each phone has its own nights, so none takes another's; PHONES is the order they are looked at and named.
    twins: {file: {line number: (the line beside, its identity, the pinned line)}}; the lengths are read from the job logs in LOGS, the
    hours by day from this computer's file, or both are GIVEN. NAMED: the only phones that get such lines. -> {phone: what the request says of it}, {(identity, build): [the phones
    without the time for it]}, the same of the phones that run it and of those that NAMED leaves out. With the build: two phones'
    own lists can hold the same row, each on its file of the release."""
    schedule = read_json(root / pin_watch.SCHEDULE)
    phones, left, kept, others = {}, defaultdict(list), defaultdict(list), defaultdict(list)
    keys = [key for key, device in schedule["devices"].items() if device["platform"] == "android"]
    for key in sorted(keys, key=lambda key: PHONES.index(key) if key in PHONES else len(PHONES)):
        want = [f"matrix|{entry['cells']}" for entry in dashboard_plan.plan_entries(schedule["devices"][key])]
        lengths = ({**hold_eta.history(str(logs), key, want=want), "by_day": hours_by_day(schedule, key, logs)} if given is None else
                   given.get(key) or hold_eta.history(os.devnull, key))
        week = hold_eta.PhoneWeek(schedule, key, lengths, root=str(root))
        before = [week.need(run) for run in week.runs]
        needs, most, runs, out, wanted = list(before), max(week.nights(before), WEEK_NIGHTS), {}, [], []
        cells, rows, lines = set(), [[] for _ in week.runs], []
        limits = {e["cells"]: 3600 * e["timeout_hours"] for e in schedule["devices"][key].get("extra_cells") or [] if "timeout_hours" in e}
        anchor = hold_eta.Sitting([week.anchor], week.lengths).start_length(week.anchor)
        for n, run in enumerate(week.runs):
            for number, (line, cell, pinned) in sorted(twins.get(run.cells, {}).items()):
                parsed = parse_line(line)
                if key in (parse_exclude_on(parsed[4]["exclude-on"]) if "exclude-on" in parsed[4] else ()):
                    continue
                if (named is not None and key not in named) or not takes_beside(schedule, key, *parsed[1:3], parsed[4]):
                    others[cell, parsed[4]["engine-build"]].append(key)
                    continue
                lines.append((n, number, line, cell, pinned, parsed))
        first = next((task for task in PAGE_TASKS if any(task == entry[-1][3] for entry in lines)), None)
        for n, number, line, cell, pinned, (platform, runtime, model, task, opts) in sorted(
                lines, key=lambda entry: (entry[-1][3] != first, entry[0], entry[1])):
            run = week.runs[n]
            more = [*rows[n], hold_eta.launch_row(platform, runtime, model, task, opts)]
            need = week.need(run, more)
            fits = hold_eta.night_holds([need + LATE_START_S], week.room) == 1
            cut = LIMIT_SHARE * (need - anchor) > limits.get(run.cells, float("inf"))
            if fits and not cut and week.nights([*needs[:n], need, *needs[n + 1:]]) <= most:
                rows[n], needs[n] = more, need
                cells.add(cell)
                kept[cell, opts["engine-build"]].append(key)
            else:
                left[cell, opts["engine-build"]].append(key)
                why = ("the run would not end in one night" if not fits else "the run would not end in its list's time limit" if cut
                       else f"the week would take more than {most} nights")
                out.append(f"{run.tag}: {arm_of(platform, runtime, opts)} {model} {task} ({why})")
                wanted.append(dict(cells=run.cells, pinned=pinned, beside=line, why=why,
                                   pair=[arm_of(platform, runtime, opts), model, opts.get("file", "").rsplit("/", 1)[-1], task]))
        for n, run in enumerate(week.runs):
            if rows[n]:
                runs[run.tag] = [round(before[n]), round(needs[n])]
        if cells or out:
            phones[key] = dict(display=schedule["devices"][key].get("display", key), lines=len(cells), runs=runs,
                               added_s=round(sum(needs) - sum(before)), nights=[week.nights(before), week.nights(needs)],
                               of=WEEK_NIGHTS, measured=bool(lengths.get("rounds")), left_out=out, wanted=wanted)
    return phones, left, kept, others


def queue_twins(root, runtime, version, pinned, day, logs, lengths=None, out_on=None, on=None, mac_pairs=False):
    """Write the lines that run VERSION beside the pin into ROOT's weekly lists. OUT_ON: the platforms that have the release, when
    not all of them have it yet; the lines of the others come with a later round. ON (named_on): the only platforms and phones
    this request is for; a platform's "left" counts the lines that it leaves out for that. A phone whose file of the release is not in
    the registry is in "without_file", {phone: build}; a later request with that file takes it into the lines that are there."""
    have = None if out_on is None else {pin_watch.WEEKLY[platform][0] for platform in out_on}
    indexed = {platform for platform, *_ in pin_watch.WEEKLY.values()}      # the release index says who has it; of the others it knows nothing
    require(BESIDE_TAG.fullmatch(version), f"invalid beside tag: {version}")
    devices, schedule = weekly_files(root), read_json(root / pin_watch.SCHEDULE)
    (whole, forced), macs = phone_tables(schedule), mac_tables(schedule)
    models = {key: device.get("identifier") for key, device in schedule["devices"].items() if device["platform"] == "android"}
    phone_lists = defaultdict(set)
    for key in models:
        for entry in dashboard_plan.plan_entries(schedule["devices"][key]):
            phone_lists[entry["cells"]].add(key)
    android = read_optional(root / "android/engine-pins.json")
    beside = read_optional(root / "ops/beside-pins.json")
    lock = read_optional(root / "environment.lock.json")
    linux = read_optional(root / "ops/linux-engines.json")
    # Both lists of the Windows PC with a second release take longer than its weekday slot holds: without the release mornings
    # there are no lines for it, and the other platforms' lines do not wait for that.
    mornings = any(d.get("platform") == "windows" and (d.get("release_mornings") or {}).get("on") for d in schedule["devices"].values())
    windows = read_optional(root / "windows/engine-pins.json")
    platforms, sources, twins = {}, {}, defaultdict(dict)
    again = {}

    def count(platform, reason):
        reasons = platforms[platform]["reasons"]
        reasons[reason] = reasons.get(reason, 0) + 1
    for file in devices:
        raw_lines = (root / file).read_bytes().decode("utf-8").splitlines(keepends=True)
        sources[file] = raw_lines
        lines = [raw.partition("#")[0].strip() for raw in raw_lines]
        # A line that is already in the file, whatever its option order, is not queued again.
        present = {identity(line): number for number, line in enumerate(lines) if line}
        for number, (raw, line) in enumerate(zip(raw_lines, lines)):
            if line.split()[1:2] != [RUNTIMES[runtime]]:
                continue
            platform, _, model, task, opts = parse_line(line)
            stats = platforms.setdefault(platform, dict(lines=0, twins=0, already_queued=0, reasons={}))
            stats["lines"] += 1
            runs = phone_lists.get(file) or models.keys()       # the weekly table's phones run its parts
            runs = {key for key in runs if key not in (parse_exclude_on(opts["exclude-on"]) if "exclude-on" in opts else ())
                    and (on is None or key in (on.get("android") or models))} if platform == "android" else ()
            options, reason = twin_options(platform, runtime, model, task, opts, version, android, beside, lock,
                                           [models[key] for key in sorted(runs)], linux, windows if mornings else None)
            if platform == "windows" and not mornings and windows_program(windows, runtime, opts.get("backend"), version, opts.get("engine")):
                reason = "the Windows PC's release mornings are off, and its weekday has no time for a second release (ops/dashboard-v1/schedule.json)"
            program = platform == "mac" and RUNTIMES[runtime] in MAC_BESIDE_PROGRAMS
            if options and program:
                options, reason = mac_program_options(root, runtime, RUNTIMES[runtime], model, task, opts, version, lock,
                                                      mac_pairs or "mac" in (on or {}))
            if have is not None and platform in indexed and platform not in have and (options or reason.startswith("no side build ")):
                options, reason = None, "the release is not out for this platform yet"
            if options and (platform == "android" and file not in whole and (
                    file not in forced or task != FORCED_TASK and not gpu_line(runtime, opts))
                            or program and file not in macs):
                options, reason = None, "a line that gets the new release with the pin move"
            if options and gpu_line(runtime, opts) and not any(
                    takes_beside(schedule, key, runtime, model, opts) for key, device in schedule["devices"].items() if device["platform"] == "android"):
                options, reason = None, "no phone has this model in its gpu_lines"
            pin = android.get("android_pins", {}).get(runtime)
            if runtime == "llama.cpp" and runs and (options or reason.startswith("no side build ")) and (
                    file in whole or file in forced and (task == FORCED_TASK or gpu_line(runtime, opts))):
                needs = {key: phone_builds(runtime, opts, models[key], version, pin)[1] for key in sorted(runs)
                         if takes_beside(schedule, key, runtime, model, opts)}
                if lacks := {key: build for key, build in needs.items() if build not in android[runtime]}:
                    stats.setdefault("without_file", {}).update(lacks)
            if options:
                twin = twin_of(raw.partition("#")[0].rstrip(), options)
                without = [key for key in sorted(runs) if build_problem(runtime, opts, *phone_builds(
                    runtime, opts, models[key], version, pin), version, android[runtime])]
                there = present.get(identity(twin))
                reasons = parse_exclude_on(o["exclude-on"]) if there is not None and "exclude-on" in (o := parse_line(lines[there])[4]) else {}
                late = {key for key, why in reasons.items() if why == NO_FILE and key in runs and key not in without}
                if late and (on is None or platform in on):
                    again[file, number] = there, reasons, late
                    twins[file][number] = with_reasons(lines[there], {key: NO_FILE for key in models if key not in late}), identity(twin), line
                elif there is not None:
                    reason = "already queued"
                    stats["already_queued"] += 1
                elif on is not None and platform not in on:
                    reason = "this request is not for this platform" + (
                        ", whose lines need a step by hand before the push" if platform in BY_HAND.get(runtime, ()) else "")
                    stats["left"] = stats.get("left", 0) + 1
                else:
                    cell = identity(twin)
                    if without:
                        before = [opts["exclude-on"]] if "exclude-on" in opts else []
                        twin = twin_of(twin, {"exclude-on": ";".join([*before, f"{','.join(without)}:{NO_FILE}"])})
                    twins[file][number] = twin, cell, line
            if reason:
                count(platform, reason)
    phones, left, kept, others = (fit_phones(root, twins, logs, lengths, (on or {}).get("android")) if (whole | forced) & twins.keys()
                                  else ({}, {}, {}, {}))
    files, twinned, builds = {}, defaultdict(set), defaultdict(set)
    note = (f"# beside twins ({day}): each line with beside={version} runs the {version} release "
            "in the same set of runs as the pinned line before it (docs/dashboard-cells-v1.md, "
            f'"A newer release beside the pinned row"); the pinned line stays on {pinned}.')
    for file, found in twins.items():
        raw_lines, output, queued, replaced = list(sources[file]), [], 0, None
        for number, (there, reasons, late) in ((n, a) for (name, n), a in again.items() if name == file):
            cell = found[number][1], parse_line(found[number][0])[4].get("engine-build")
            if kept.get(cell):
                raw_lines[there] = with_reasons(raw_lines[there], {
                    **{key: why for key, why in reasons.items() if key not in late}, **{key: NO_TIME for key in left.get(cell, ()) if key in late}})
        # an earlier round's note in this file speaks for the new lines too
        noted = any(map(beside_note(version).match, raw_lines))
        for number, raw in enumerate(raw_lines):
            if number == replaced:
                continue    # the twin with an earlier release: the new one stands in its place
            twin, cell, _ = found.get(number, (None, None, None))
            if twin is None:
                output.append(raw)
                continue
            platform, _, _, _, opts = parse_line(twin)
            cell = cell, opts.get("engine-build")
            if platform == "android" and not kept.get(cell):
                count(platform, "no phone has time for it in its week" if cell in left else
                      "no phone that this request is for runs the pinned line" if cell in others else "no phone runs the pinned line")
                output.append(raw)
                continue
            # A phone keeps the reason that this line has for it: LEFT and OTHERS go by the line, whichever list of the phone holds it.
            own = parse_exclude_on(opts["exclude-on"]) if "exclude-on" in opts else {}
            out = {key: why for keys, why in ((left, NO_TIME), (others, NOT_NAMED)) for key in sorted(keys.get(cell, ())) if key not in own}
            if out:
                twin = with_reasons(twin, {**own, **out})
            if platform == "mac" and number + 1 < len(raw_lines) and older_twin(
                    raw.partition("#")[0].strip(), raw_lines[number + 1].partition("#")[0].strip(), runtime, version):
                replaced = number + 1
            ending = raw[len(raw.rstrip("\r\n")):]
            separator = ending or ("\r\n" if "\r\n" in raw_lines[0] else "\n")
            if not queued and not noted:
                output.append(note + separator)
            output.extend([raw] if (file, number) in again else (raw if ending else raw + separator, twin + ending))
            twinned[platform].add(file)
            for key in kept.get(cell, ()):
                pinned_opts = parse_line(found[number][2])[4]
                builds[key].add(phone_builds(runtime, pinned_opts, models[key], version, android["android_pins"][runtime])[1]
                                if platform == "android" else opts["engine-build"])
            queued += 1
            platforms[platform]["twins"] += 1
        if queued:
            (root / file).write_bytes("".join(output).encode("utf-8"))
            files[file] = queued
    for key, phone in phones.items():
        phone["builds"] = sorted(builds[key])
    return platforms, files, devices, twinned, phones


def queue_in_place(root, runtime, version, *more, over=(), on=None, mac_pairs=False):
    """queue_twins on lists from which the lines beside of the releases OVER are gone, on each platform that gets lines of VERSION: both
    need the same time of a week, and a platform keeps the older ones while it gets no newer. -> (what queue_twins says,
    {"platforms": where, "lines": {release: how many are gone}, "files": the lists they left}, or None)."""
    if not over:
        return queue_twins(root, runtime, version, *more, on=on, mac_pairs=mac_pairs), None
    from release_road import rows_out       # here: release_road.py reads this file
    whole = {file: (root / file).read_bytes() for file in weekly_files(root)}
    names = {line.split()[0] for data in whole.values() for tag in over for line in rows_out(data.decode("utf-8"), RUNTIMES[runtime], tag)[1]}
    names &= names if on is None else on.keys()
    while True:
        lines, files = dict.fromkeys(over, 0), []
        for file, data in whole.items():
            text = data.decode("utf-8")
            for tag in over:
                text, gone = rows_out(text, RUNTIMES[runtime], tag, names)
                lines[tag] += len(gone)
            (root / file).write_bytes(text.encode("utf-8"))
            files += [file] * (text.encode("utf-8") != data)
        found = queue_twins(root, runtime, version, *more, on=on, mac_pairs=mac_pairs)
        none = {name for name in names if not found[0].get(name, {}).get("twins")}
        if not none:
            return found, dict(platforms=sorted(names), lines={tag: n for tag, n in lines.items() if n}, files=files) if files else None
        names -= none
        for file, data in whole.items():
            (root / file).write_bytes(data)


def device_steps(version, devices, twinned, phones, runtime="executorch", built=False):
    """What a person does for each device so that the beside lines can run, and when: the Android phones get their
    builds from the evening step of the weekly job (docs/dashboard-recurring-job-v1.md, section 13). BUILT: the Mac's program
    is one that scripts/build_mac_beside.py built."""
    steps = []
    builds = {}
    for key, phone in phones.items():
        if phone["builds"]:
            builds.setdefault(tuple(phone["builds"]), []).append(key)
    for labels, keys in builds.items():
        which = f"The {labels[0]} side build goes" if len(labels) == 1 else (
            f"The side builds {' and '.join(labels)} go")
        steps.append(f"Android ({', '.join(keys)}), after the push: nothing by hand. {which} to a "
                     "phone in the evening (evening_send in ops/dashboard-v1/schedule.json) before the first night that "
                     "runs one of these files there, checked against android/engine-pins.json. A person puts it there "
                     "(android/README.md, \"Side builds\") only when logs/dashboard-job/<date>-<phone>-evening.log says "
                     "\"not run tonight, nothing sent for it: side build\", or \"rows left out tonight\" when the file has "
                     "other rows too, and why; those rows wait for a later night then. "
                     "A phone that has a folder of that name with other files in it keeps it, and the rows stay out there "
                     "every night until a person removes the folder, /data/local/tmp/llmbench/engines/<build>; the next "
                     "evening sends the build. That log then says \"never written over\", or only \"its side build is there "
                     "by name\" when the model files are all there; the night's log names what differs. "
                     "A file the phone has already run this week runs there again from Monday")
    macs = sorted({device for file in twinned.get("mac", ()) for device in devices[file]
                   if device != "(all, page)"})
    if macs and (built or runtime == "mlx-swift"):
        steps.append(f"Mac ({', '.join(macs)}), after the push: nothing by hand on the Mac that built the program with "
                     f"{version}. It lies in .build/beside/ of the checkout that ran scripts/build_mac_beside.py; every other "
                     f"checkout that measures runs that command once. Each pair runs in turns "
                     "(docs/dashboard-cells-v1.md, \"Two Mac programs in one session\"). A pair that cannot count is a line of "
                     "the campaign's BESIDE.txt and holds nothing up")
    elif macs and RUNTIMES.get(runtime) in MAC_BESIDE_PROGRAMS:
        steps.append(f"Mac ({', '.join(macs)}), after the push: nothing by hand. The session downloads the published Mac "
                     f"program with {version} before its first line (./bench setup mac --beside {version} does it earlier) and "
                     "runs each pair in turns (docs/dashboard-cells-v1.md, \"Two Mac programs in one session\"). "
                     "A pair that cannot count is a line of the campaign's BESIDE.txt and holds nothing up")
    elif macs:
        steps.append(f"Mac ({', '.join(macs)}), before the push: stage the {version} runners at "
                     f".build/executorch-{version}[-<backend>]/ with the SHA-256 that ops/beside-pins.json records")
    return steps


def command_output(command, cwd):
    """(exit code, output) of COMMAND, which ends with this process."""
    return side_build_fetch.run_bound(command, cwd=cwd)


def commit(root, message):
    git(root, "-c", "user.name=version-trigger", "-c", "user.email=version-trigger@localhost",
        "commit", "-qm", message)
    return revision(root, "HEAD")


def save_patch(root, folder, name, before, after):
    path = folder / name
    path.write_bytes(git(root, "diff", "--binary", before, after))
    return digest(path)


# Step and job keys that change how or where a step runs; this reader does not apply them, so a
# workflow that uses one stops the checks instead of being run differently from CI.
UNSUPPORTED_KEYS = ("working-directory", "shell", "env", "if", "continue-on-error", "timeout-minutes",
                    "defaults", "container", "services", "strategy", "needs")
# Except these: run_checks starts every step, after a failed one too, has a time limit of its own, and takes the Mac's steps for every push.
APPLIED_ANYWAY = r"\s*(if: \$\{\{ !cancelled\(\) \}\}|timeout-minutes: \d+)\s*"
# Nor the key with which a step asks GitHub: here gh has that of the person who signed in.
GITHUB_KEY = ["        env:", "          GH_TOKEN: ${{ github.token }}"]
MAC_GUARD = ["    needs: which-files", "    if: ${{ !cancelled() && needs.which-files.outputs.mac != 'no' }}"]


def single_line_scalar(text, path):
    """A run key's value on its own line: plain, single-quoted or double-quoted, with an optional comment."""
    if text[:1] == '"':
        try:
            value, end = json.JSONDecoder().raw_decode(text)
        except ValueError:
            raise ValueError(f"{path}: unreadable double-quoted run value {text!r}") from None
        rest = text[end:]
    elif text[:1] == "'":
        match = re.match(r"'((?:[^']|'')*)'", text)
        require(match, f"{path}: unreadable single-quoted run value {text!r}")
        value, rest = match[1].replace("''", "'"), text[match.end():]
    else:
        # In a plain YAML scalar, " #" starts a comment.
        return re.split(r"\s#", text, maxsplit=1)[0].rstrip()
    require(isinstance(value, str) and re.fullmatch(r"(\s+#.*)?\s*", rest),
            f"{path}: unreadable run value {text!r}")
    return value


def needs_powershell(repository, ref):
    """The steps that need PowerShell, by the release checks' own list at the commit REF, when this computer has none: with CI set such a
    step is red where it cannot run, and says so."""
    if os.environ.get("BENCH_PWSH") or shutil.which("pwsh"):
        return set()
    code, text = command_output(["git", "show", f"{ref}:.github/release-checks.tsv"], repository)
    return {line.split("\t")[1] for line in text.splitlines() if line.startswith("needs-powershell\t")} if code == 0 else set()


def mac_jobs(path):
    """The jobs of the workflow that CI runs on a Mac."""
    jobs, job = set(), None
    for line in path.read_text(encoding="utf-8").splitlines():
        name = re.fullmatch(r"  ([\"']?)([A-Za-z0-9_.-]+)\1:\s*(#.*)?", line)
        job = name[2] if name else job
        if re.match(r"    runs-on:\s*[\"']?macos", line):
            jobs.add(job)
    return jobs


def workflow_steps(path):
    """(job, script) of every run step, in file order. Only the block-style YAML this repository's
    workflow uses is read; any other spelling of a run key, or a key that changes how a step runs,
    stops the checks instead of being skipped."""
    lines = path.read_text(encoding="utf-8").splitlines()
    i, job, in_jobs = 0, None, False
    keys = "|".join(map(re.escape, UNSUPPORTED_KEYS))
    while i < len(lines):
        line = lines[i]
        i += 1
        if re.fullmatch(r"jobs:\s*(#.*)?", line):
            in_jobs = True
            continue
        if re.fullmatch(r"\S.*", line):
            in_jobs = False
        name = re.fullmatch(r"  ([\"']?)([A-Za-z0-9_.-]+)\1:\s*(#.*)?", line) if in_jobs else None
        if name:
            job = name[2]
            continue
        if in_jobs and job == "macos-selftest" and lines[i-1:i+2] == [*MAC_GUARD, "    runs-on: macos-15"]:
            i += 1  # consume the pair together, only on the expected runner
            continue
        if in_jobs and lines[i-1:i+1] == GITHUB_KEY and "".join(lines[i+1:i+2]).startswith("        run: "):
            i += 1  # the key alone, just before the command
            continue
        if re.fullmatch(APPLIED_ANYWAY, line):
            continue
        require(not re.match(rf"""\s*(-\s+)?["']?({keys})["']?\s*:""", line),
                f"{path}: this reader does not apply {line.strip()!r}")
        match = re.fullmatch(r"(\s*)(-\s+)?([\"']?)run\3:\s*(.*)", line)
        if not match:
            require(not re.search(r"""^\s*(-\s+)?["']?run["']?\s+:|[{,]\s*["']?run["']?\s*:""",
                                  line.partition("#")[0]),
                    f"{path}: a run key this reader does not understand: {line.strip()!r}")
            continue
        require(in_jobs and job, f"{path}: a run step outside a job: {line.strip()!r}")
        indent_text, dash, body = match[1], match[2], match[4]
        block_header = re.fullmatch(r"\|[-+]?\s*(#.*)?", body)
        require(block_header or not re.fullmatch(r"[>|][-+0-9]*\s*(#.*)?", body),
                f"{path}: unsupported block scalar {body!r} in a run step")
        if block_header:
            indent = len(indent_text) + len(dash or "")
            block = []
            while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
                block.append(lines[i])
                i += 1
            body = textwrap.dedent("\n".join(block)).strip("\n")
        else:
            require(body.strip() and not body.lstrip().startswith("#"),
                    f"{path}: a run value on the lines after its key is not read: {line.strip()!r}")
            body = single_line_scalar(body, path)
            # YAML continues a value on the lines indented past its key; this reader keeps one line
            key_column = len(indent_text) + len(dash or "")
            following = next((text for text in lines[i:] if text.strip()), "")
            require(len(following) - len(following.lstrip()) <= key_column,
                    f"{path}: a run value continued on the next line is not read: {line.strip()!r}")
        yield job, body


RUNNING = set()     # the steps that run now


def end_step(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def processor_times():
    """{process: (its parent, its group, the seconds of processor time that it and its ended children used)} of this computer"""
    if os.path.exists("/proc/self/stat"):
        found, ticks = {}, os.sysconf("SC_CLK_TCK")
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
                    fields = f.read().rpartition(")")[2].split()
            except OSError:
                continue        # it ended in the meantime
            found[int(pid)] = int(fields[1]), int(fields[2]), sum(map(int, fields[11:15])) / ticks
        return found
    rows = subprocess.run(["ps", "-S", "-Ao", "pid=,ppid=,pgid=,time="], capture_output=True, text=True).stdout
    return {int(pid): (int(parent), int(group), seconds_of(used))
            for pid, parent, group, used in (row.split() for row in rows.splitlines() if len(row.split()) == 4)}


def seconds_of(used):
    """ps's [[days-]hours:]minutes:seconds in seconds"""
    days, _, rest = used.rpartition("-")
    total = 0
    for part in rest.split(":"):
        total = 60 * total + float(part)
    return total + 86400 * int(days or 0)


def used_by(leader):
    """The processes of the step that LEADER began, with their processor time: its group, and what descends from it."""
    times = processor_times()
    children = defaultdict(list)
    for pid, (parent, _, _) in times.items():
        children[parent].append(pid)
    todo, tree = [leader, *(pid for pid, (_, group, _) in times.items() if group == leader)], {}
    while todo:
        pid = todo.pop()
        if pid in times and pid not in tree:
            tree[pid] = times[pid][2]
            todo += children[pid]
    return tree


def says_all(step, status, output):
    """Whether a red step names all that is red in it: one command, which came to its own count of what failed at its end, and named at
    least as many cases before. A step that broke off, or that counts more than it names, may hide a case. So does a unittest class or
    module whose set-up failed, or one that could not be loaded: it is one name, and none of its tests ran."""
    if re.search(r"[;&|\n]", step.strip()):
        return False
    count = 0
    for line in [line for line in output.decode(errors="replace").splitlines() if line.strip()][-3:]:
        said = re.match(r"FAILED \((.*=.*)\)$", line)          # unittest
        found = (re.findall(r"(?:failures|errors|unexpected successes)=(\d+)", said[1]) if said else
                 re.findall(r"^FAILED (\d+)\b|\b(\d+) fail(?:ed|ures?|ure\(s\))(?!\w)", line, re.I))
        count = sum(int(n) for one in found for n in ([one] if isinstance(one, str) else one) if n) or count
    named = cases(status, output) or Counter()
    return 0 < count <= sum(named.values()) and not any(re.match(r"setUp(Class|Module)\b|.*\b_FailedTest\b", case) for case in named)


def unended(status):
    """Whether a limit or a signal ended the step: what it did not come to is not known then."""
    return status.startswith(("FAIL(timeout", "FAIL(signal"))


def as_in_ci():
    """In a step's process, before the step begins. A run started in the background (nohup) has SIGINT and SIGHUP ignored, and so has
    all that it starts; bash cannot undo that. CI steps start with the default: tests that end a program by one of them need it."""
    for number in (signal.SIGINT, signal.SIGHUP):
        signal.signal(number, signal.SIG_DFL)


def run_step(step, cwd, env, limits, used=None):
    """One step as CI starts it -> (PASS, FAIL(its exit code), FAIL(timeout: which limit ended it) or FAIL(signal N), its output). The
    list USED gets the seconds of processor time of its last reading."""
    with subprocess.Popen(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step],
                          cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          start_new_session=True,
                          preexec_fn=as_in_ci) as process:
        RUNNING.add(process)
        began, before, idle, busy, why = time.monotonic(), None, 0, 0, None
        try:
            while True:
                try:
                    output, _ = process.communicate(timeout=limits.look)
                    break
                except subprocess.TimeoutExpired:
                    pass
                now = used_by(process.pid)
                idle = idle + 1 if now == before else 0      # counted in readings: a computer that stood still made none
                before, busy = now, max(busy, sum(now.values()))
                why = (f"no processor time for {idle * limits.look / 60:.3g} min" if idle >= limits.idle else
                       f"{busy:.0f} s of processor time" if busy > limits.busy else
                       f"{limits.wall / 3600:.3g} h" if time.monotonic() - began > limits.wall else None)
                if why:
                    end_step(process)
                    output, _ = process.communicate()
                    break
        except BaseException:       # this run was told to end
            end_step(process)
            raise
        finally:
            RUNNING.discard(process)
        if used is not None:
            used.append(round(busy))
        if why:
            return f"FAIL(timeout: {why})", output
        code = process.returncode
        # bash says 128 + N when a signal N ended the program it ran, and ends by it when it had become that program
        by = -code if code < 0 else code - 128
        return ("PASS" if code == 0 else f"FAIL(signal {by})" if code < 0 or by in FROM_OUTSIDE else f"FAIL({code})"), output


@contextlib.contextmanager
def own_tmp():
    """A step's TMPDIR: a new folder right in /tmp, as on a fresh machine (release_road.short_tmp). The address of a socket holds 107
    characters, and the way to a folder in a run's own can be longer than that; a short link to such a folder is no way out, as some
    checks refuse links. For release_road.clear_tmp the name holds the number of this process, and this process a lock on the folder."""
    folder = tempfile.mkdtemp(prefix=f"{release_road.STEP_TMP}{os.getpid()}-", dir=release_road.short_tmp())
    held = os.open(folder, os.O_RDONLY)     # no program that is started here takes it over
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        os.close(held)


def red_lines(output):
    """What the report keeps of a red step: its lines that begin with FAIL or ERROR, wherever they stand, and its last twelve,
    indented, so that none of them reads as a step's result."""
    lines = output.decode(errors="replace").splitlines()
    named = [line for line in lines[:-12] if re.match(r"\s*(FAIL|ERROR)\b", line)]
    return ["    " + line[:400] for line in named[:12] + lines[-12:]]


def cases(status, output):
    """The cases that a red step names, counted: what stands behind FAIL, FAILED or ERROR at the start of a line, without what differs
    from run to run (the values in brackets, paths, numbers that stand alone). "FAILED 2" is a count and no case. None when it names
    none, or when a limit, a signal or an exception ended it: what it did not come to is not known then."""
    lines = output.decode(errors="replace").splitlines()
    crash = max((n for n, line in enumerate(lines) if line.startswith("Traceback (most recent call last):")), default=len(lines))
    ended = crash == len(lines) or any(re.match(r" {0,2}(\d+ )?(ok\b|pass|fail|ran \d)", line, re.I) for line in lines[crash:])
    found = Counter()
    for line in lines if ended and not unended(status) else []:
        said = re.match(r"\s*(?!FAILED \d+\b)(?:FAIL(?:ED)?|ERROR)\b:?\s+(.+)", line)
        test = said and re.match(r"\w+ \([A-Za-z_]\w*(\.\w+)+\)", said[1])      # unittest: the test and its class
        if test:
            found[test[0]] += 1
        elif said:
            name = re.split(r"(?:^|\s+)[(\[{]|: got\b", said[1])[0]
            name = re.sub(r"(?<![\w.-])\d+(?:[.,]\d+)*(?![\w-])", "#", re.sub(r"(?<![\w.])/[^\s,;:)'\"]+", "<path>", name)).strip()
            found.update([name] if name else [])
    return found or None


def in_order(steps, local=False):
    """STEPS [(job, script)] as lists of their numbers: the steps of a list run one after the other, the lists side by side. A job
    that looks at what its steps did to the checkout (git diff) is one list. In every other job the steps that name $RUNNER_TEMP
    are one, as a later one takes what an earlier one put there, and each other step is a list of its own."""
    jobs, lists = defaultdict(list), []
    for number, (job, _) in enumerate(steps):
        jobs[job].append(number)
    for numbers in sorted(jobs.values(), key=len, reverse=True):      # the job with the most steps takes longest: it begins first
        shared = [n for n in numbers if "RUNNER_TEMP" in steps[n][1]]
        if any("git diff" in steps[n][1] or local and "-m pip " in steps[n][1] for n in numbers):
            shared = numbers
        lists += ([shared] if shared else []) + [[n] for n in numbers if n not in shared]
    return lists


RECORDS = threading.Lock()


def check_out(clone, commit, beside):
    """COMMIT's files in a new clone, HEAD on it. The raw records are most of a checkout and no step writes into one: every checkout has
    them as hard links to one copy in the folder BESIDE, so that eighteen checkouts cost little more than one (written_records)."""
    git(clone, "config", "core.trustctime", "false")      # each new link to a record changes its ctime
    git(clone, "update-ref", "--no-deref", "HEAD", commit)
    records = subprocess.run(["git", "-C", str(clone), "rev-parse", "-q", "--verify", f"{commit}:results/raw"],
                             capture_output=True, text=True)
    if records.returncode:
        git(clone, "reset", "-q", "--hard")
        return
    copy = beside / f"records-{records.stdout.strip()}"
    index = Path(f"{copy}.index")

    def fill():
        # git keeps what it knows of a file (its size and time) in the index: with the first one's it does not read the records again
        if index.exists():
            shutil.copyfile(index, clone / ".git/index")
        git(clone, "read-tree", *(["-m"] if index.exists() else []), "HEAD")
        for folder, _, names in os.walk(copy):
            here = clone / os.path.relpath(folder, copy)
            here.mkdir(parents=True, exist_ok=True)
            for name in names:
                os.link(os.path.join(folder, name), here / name)
        git(clone, "checkout-index", "-q", "--stdin", stdin=git(clone, "ls-files", "--deleted"))
        require(not git(clone, "status", "--porcelain"), f"the checkout in {clone} is not {commit}")
    with RECORDS:
        first = not index.exists()
        if first:
            copy.mkdir()
            git(clone, "read-tree", "HEAD")
            git(clone, "--work-tree", str(copy), "checkout-index", "-q", "--stdin", stdin=git(clone, "ls-files", "results/raw"))
            write_json(Path(f"{copy}.json"), stamps(copy))
            fill()
            shutil.copyfile(clone / ".git/index", index)
    if not first:
        fill()


def stamps(folder):
    """{file: its size and the time it was written}"""
    return {os.path.relpath(path, folder): [info.st_size, info.st_mtime_ns]
            for here, _, names in os.walk(folder) for path in (os.path.join(here, name) for name in names) for info in [os.stat(path)]}


def written_records(beside):
    """The raw records that a step wrote into: they are the same files in every checkout (check_out), so what ran beside it read them."""
    return sorted({name for known in beside.glob("records-*.json") for before, now in [(read_json(known), stamps(known.with_suffix("")))]
                   for name in before.keys() | now.keys() if before.get(name) != now.get(name)})


class Tree:
    """The checks of one tree: the workflow's steps, each with the place it runs in, its result and its output."""

    def __init__(self, name, workflow, temp, root=None, fresh=None, elsewhere=(), local=False):
        self.name, self.temp, self.root, self.fresh = name, Path(temp).resolve(), root, fresh
        self.local = local
        self.elsewhere = elsewhere          # steps whose red says nothing here either, by their titles (needs_powershell)
        self.steps = list(workflow_steps(workflow))
        self.on_a_mac = mac_jobs(workflow) if sys.platform != "darwin" else set()       # jobs whose red steps say nothing here
        self.lists, self.places, self.done = in_order(self.steps, local), {}, {}
        self.said, self.lines = defaultdict(list), defaultdict(list)        # what each run of a step said; what the report adds to it
        self.took = {}      # the seconds of a step's longest run: by the clock, of processor time
        self.limits = STEP_LIMITS       # what its steps may use (run)
        self.groups = {}    # a step of IN_GROUPS: the steps that ran in its place (by_groups)
        self.judged = {}    # a red step of a part: (what counts against the part, what was not red every time, whether it cannot be compared)
        self.ended = threading.Event()      # the run was told to end (run_trees): no step begins any more
        self.known = {}     # main: the cases of a step that is red without the part each time (cases)
        self.whole = set()  # main: the steps of these that named all that is red in them, each time (says_all)
        self.left_out = []  # the steps that are not to run (leave)
        # a Python of the steps' own, as a CI job has one: what a step installs stays in it, and never reaches this computer's. Its pip
        # takes ten seconds to make, so only for steps that use it; a Python without ensurepip (Debian's own package) lends its pip
        own_pip = importlib.util.find_spec("ensurepip") and any("-m pip " in step for _, step in self.steps)
        code, said = command_output([str(Path(sys.executable).resolve()), "-m", "venv", "--system-site-packages",
                                     *([] if own_pip else ["--without-pip"]), str(self.temp / "python")], self.temp)
        require(code == 0, f"no Python environment for the checks: {said.strip()[-300:]}")
        self.bin = self.temp / "python/bin"

    def place(self, job):
        """Where JOB runs: with fresh (the repository, the commit) in a new clone of that commit (its own files, index, config, refs
        and hooks), as CI starts every job from a fresh checkout; else in root."""
        if job in self.places:
            return
        folder = self.temp / f"job-{job}"
        folder.mkdir()
        cwd = self.root
        if self.fresh:
            repository, commit = self.fresh
            cwd = folder / "checkout"
            git(folder, "clone", "-q", "--shared", "--no-checkout", str(repository), str(cwd))
            check_out(cwd, commit, self.temp.parent)
        (folder / "runner").mkdir()
        # what GitHub sets for every step: some code goes another way with it
        self.places[job] = cwd, dict(os.environ, CI="true", GITHUB_ACTIONS="true", RUNNER_TEMP=str(folder / "runner"),
                                     PATH=str(self.bin) + os.pathsep + os.environ.get("PATH", ""))

    def by_groups(self):
        """A step of IN_GROUPS becomes one step for each group that its own file names: they run beside each other, and each may use what
        a step may. When the file does not name them, the step stays whole and says itself what is wrong."""
        steps = []
        for job, step in self.steps:
            names = []
            whole = re.sub(r" --part [0-9]+/[0-9]+$", "", step)
            if whole in IN_GROUPS:
                self.place(job)
                cwd, env = self.places[job]
                try:
                    said = subprocess.run(["bash", "-c", f"{step} --list"], cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                          text=True, timeout=600)
                    names = said.stdout.split() if said.returncode == 0 else []
                except subprocess.TimeoutExpired:
                    pass
            alone = [f"{whole} --group {name}" for name in names]
            if alone and len(set(names)) == len(names) and all(re.fullmatch(r"\w[\w.-]*", name) for name in names):
                self.groups[title(step)] = [title(one) for one in alone]
                steps += [(job, one) for one in alone]
            else:
                steps.append((job, step))
        self.steps, self.lists = steps, in_order(steps)

    def leave(self, titles):
        """The lists that hold a step of TITLES do not run."""
        out = [numbers for numbers in self.lists if titles & {title(self.steps[number][1]) for number in numbers}]
        self.lists = [numbers for numbers in self.lists if numbers not in out]
        self.left_out = [number for numbers in out for number in numbers]

    def near(self, number):
        """What a step used of a limit that it has come close to (NEAR), in words, or ""."""
        clock, busy = self.took[number]
        return "; ".join(f"{used} s {of}, {100 * used / limit:.0f} % of what a check may take" for used, limit, of in (
            (clock, self.limits.wall, "by the clock"), (busy, self.limits.busy, "of processor time")) if used > NEAR * limit)

    def run(self, number, limits, name=""):
        """Run one step, with a temporary folder of its own -> its result, which is also kept in what the step said. A step that a
        signal ended runs again at once, at most AGAIN times: nobody knows what it would have said."""
        job, step = self.steps[number]
        cwd, env = self.places[job]
        self.limits = limits
        for i in range(1 if self.local else 1 + AGAIN):
            began, used = time.monotonic(), []
            if self.name:
                print(f"{self.name}: at work: {title(step)}", flush=True)
            with own_tmp() as own, tempfile.NamedTemporaryFile(dir=self.temp) as summary:
                step_env = dict(env, TMPDIR=own, GITHUB_STEP_SUMMARY=summary.name)
                if self.local:
                    home = Path(own) / "home"
                    home.mkdir()
                    step_env.update(HOME=str(home), USERPROFILE=str(home), TMP=own, TEMP=own,
                                    XDG_CACHE_HOME=str(home / ".cache"), XDG_CONFIG_HOME=str(home / ".config"),
                                    XDG_DATA_HOME=str(home / ".local/share"), XDG_STATE_HOME=str(home / ".local/state"),
                                    PYTHONDONTWRITEBYTECODE="1")
                    for key in ("HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "PIP_CACHE_DIR",
                                "HF_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
                        step_env.pop(key, None)
                    if "RUNNER_TEMP" not in step:
                        step_env["RUNNER_TEMP"] = own
                status, output = run_step(step, cwd, step_env, limits, used)
            took = round(time.monotonic() - began), used[0]
            self.took[number] = max(self.took.get(number, took), took)
            self.said[number].append(status)
            if self.name:       # several trees: what has ended is said at once, the reports come at the end
                print(f"{self.name}: {status} in {took[0]} s ({took[1]} s of processor time): {title(step)}", flush=True)
            if not status.startswith("FAIL(signal") or self.ended.is_set():
                break
            self.lines[number] += [f"ended from outside: {status} {title(step)}", *red_lines(output)]
        return status, output

    def once_more(self, number, limits):
        """Main: a step that is red here and with a part runs again by itself, where it ran, before the part is compared with it. Green
        now, it counts as green here: a busy computer must not hide what the part breaks. Red again, it is red without the part, with
        the cases that two runs name which came to their end."""
        first, runs = self.done[number], [self.done[number]]
        for i in range(AGAIN):
            again = self.run(number, limits, f"-again-{i}")
            self.lines[number] += [f"again: {again[0]} {title(self.steps[number][1])}",
                                   *red_lines(first[1] if again[0] == "PASS" else again[1])]
            if again[0] == "PASS":
                self.done[number] = again
                return
            runs.append(again)
            ended = [cases(*run) for run in runs if not unended(run[0])]
            if len(ended) == 2:
                self.done[number] = again if unended(first[0]) else first
                break
            if again[0].startswith("FAIL(timeout") and unended(first[0]):
                break       # by itself, and cut off all the same: one more run would only take as long again
        self.known[number] = ended[0] & ended[1] if len(ended) == 2 and all(ended) else None
        if self.known[number] and all(says_all(self.steps[number][1], *run) for run in runs if not unended(run[0])):
            self.whole.add(number)

    def run_again(self, number, main, limits):
        """What is red with a part and not on MAIN, a step or, in a step that is red there too, cases that main does not name, runs
        again by itself where it ran, with what the steps before it made there, at most AGAIN times. Only a run with the part that
        is green, or red in no other case than main, takes it off: a case may have another name in every run. When it stays,
        main's step runs once more if it ran only once: for the report alone. -> (whether it counts against the part, what each
        run said, lines for the report)."""
        step, known, lines = title(self.steps[number][1]), main.known.get(number), []
        left = new = cases(*self.done[number]) - known if known else Counter([step])
        for i in range(AGAIN):
            status, output = self.run(number, limits, f"-again-{i}")
            lines += [f"again with it: {status} {step}", *(red_lines(output) if status != "PASS" else [])]
            named = cases(status, output) if known and status != "PASS" else None
            if status == "PASS" or named and not named - known:
                left = Counter()
                break
            left = left & (named - known) or named - known if named else left
            if unended(status):
                break       # by itself, and cut off all the same: one more run would only take as long again
        if left and len(main.said[number]) == 1:
            status, output = main.run(number, limits, "-after")
            lines += [f"again without it: {status} {step}", *(red_lines(output) if status != "PASS" else [])]
        said = {"with it": self.said[number], "without it": list(main.said[number])}
        return bool(left), dict(step=step, **({"cases": sorted((left or new).elements())} if known else {}), **said), lines

    def judge(self, number, main, limits):
        """What a red step says of the part, beside MAIN (the checks of the tree without the part, once_more behind it): what is red
        here alone runs again (run_again)."""
        step, status, output = title(self.steps[number][1]), *self.done[number]
        there = main.done[number][0] if number in main.done and main.steps[number] == self.steps[number] else None
        if status.startswith("FAIL(timeout") and there not in (None, "PASS"):      # the limit hid its cases
            status, output = self.done[number] = self.run(number, limits, "-cut")
            if status == "PASS":
                return
        new, unsteady, untold = [], None, False
        if there is None:
            new = [step]
        elif there != "PASS" and not (main.known[number] and cases(status, output)):
            untold = True
        elif there == "PASS" or cases(status, output) - main.known[number]:
            counts, row, more = self.run_again(number, main, limits)
            self.lines[number] += more
            if counts:
                new = [f"{step}: {case}" for case in row["cases"]] if "cases" in row else [step]
            else:
                unsteady = row
        self.judged[number] = new, unsteady, untold

    def stopped(self):
        """Whether a step that ran speaks against the part."""
        return any(self.judged.get(number, ([], None, False))[0] or unended(status) and not self.judged.get(number, ([], None))[1]
                   for number, (status, _) in self.done.items())

    def report(self, log=None, main=None, ending=()):
        """What the steps said that began, in the workflow's order. With MAIN what counts against the part stands under
        "new_failures", what was not red every time under "unsteady", and a step that is red on main too and whose cases cannot be
        compared under "untold" (judge). One that is red on main itself, with the same cases there or more, and that named them all
        both times, stands under "on_main". A step of a job that CI runs on a Mac and that is red on another computer, without the part
        as with it, stands under "not_here", and so does one that needs PowerShell where there is none: it neither passed nor failed. "groups" has the steps that ran in the place of one of
        IN_GROUPS, "near_limit" what a step used that came close to a limit: that holds nothing yet."""
        lines, failed, unfinished, unsteady, new, untold, on_main, not_here = [], [], [], [], [], [], [], []
        for number in sorted(self.done):
            step, status, output = title(self.steps[number][1]), *self.done[number]
            if (self.steps[number][0] in self.on_a_mac or step in self.elsewhere) and status != "PASS" and not unended(status) and not any(
                    self.judged.get(number, ([], None))[:2]):
                not_here.append(step)
                lines += [f"{NOT_HERE}: {step}", *red_lines(output)]
                continue
            lines.append(f"{status} {step}")
            if status == "PASS":
                lines.extend(self.lines[number])
                if "PASS" != self.said[number][0]:
                    unsteady.append({"step": step, "with it" if main else "without it": self.said[number]})
                continue
            failed.append(step)
            if unended(status):
                unfinished.append(step)
            lines.extend(red_lines(output) + self.lines[number])
            counts, row, apart = self.judged.get(number, ([], None, False))
            new += counts
            unsteady += [row] if row else []
            untold += [step] if apart else []
            if main and number in main.whole and not (counts or row or apart) and says_all(self.steps[number][1], status, output):
                on_main.append({"step": step, "cases": sorted(cases(status, output).elements())})
        took = [[title(self.steps[n][1]), *self.took[n]] for n in sorted(self.took, key=self.took.get, reverse=True)]
        lines += [f"took {seconds} s, {busy} s of processor time: {step}" for step, seconds, busy in took[:3]]
        near = [{"step": title(self.steps[n][1]), "used": used} for n in sorted(self.done) for used in [self.near(n)] if used]
        lines += [f"close to a limit: {row['step']}: {row['used']}" for row in near]
        total, waiting = len(self.done), len(self.steps) - len(self.done) - len(self.left_out)
        if waiting:
            lines.append(f"not begun: {waiting} longer checks, as shorter ones are red")
        left = [title(self.steps[number][1]) for number in self.left_out]
        lines += [f"left out: {step}" for step in left]
        passed = total - len(failed) - len(not_here)
        lines.append(f"checks: {passed} passed, {len(failed)} failed, {f'{len(not_here)} cannot run here, ' if not_here else ''}{total} total")
        text = "\n".join([*lines, *ending]) + "\n"
        print(text, end="", flush=True)
        if log:
            log.write_text(text, encoding="utf-8")
        return dict(passed=passed, failed=len(failed), total=total, log=log.name if log else None, failed_steps=failed,
                    took=took,
                    **({"new_failures": new} if main else {}), **({"not_begun": waiting} if waiting else {}),
                    **{key: rows for key, rows in (("left_out", left), ("unfinished", unfinished), ("unsteady", unsteady), ("untold", untold),
                                               ("on_main", on_main), ("not_here", not_here), ("near_limit", near),
                                               ("groups", self.groups)) if rows})


def title(step):
    first = (step.splitlines() or [''])[0]
    return first if len(first) <= 110 else first[:104] + " (cut)"


def run_trees(trees, limits, at_once=1, wanted=None):
    """Run the checks of all TREES, AT_ONCE steps at a time over all of them, or of each tree only the lists WANTED[its name]. However
    it ends, no step is left running."""
    wanted = wanted or {tree.name: tree.lists for tree in trees}
    ended, waiting = threading.Event(), []
    for tree in trees:
        tree.ended = ended

    def one_after_the_other(tree, numbers):
        for number in numbers:
            if ended.is_set():
                return
            places[tree.name, tree.steps[number][0]].result()
            tree.done[number] = tree.run(number, limits)
    pool = ThreadPoolExecutor(at_once)
    try:
        # the clones stand in the line before every step, so that a step never waits for a clone that waits for a step
        places = {(tree.name, job): pool.submit(tree.place, job) for tree in trees
                  for job in dict.fromkeys(tree.steps[n][0] for numbers in wanted[tree.name] for n in numbers)}
        waiting += places.values()
        for lists in itertools.zip_longest(*(wanted[tree.name] for tree in trees)):
            waiting += [pool.submit(one_after_the_other, tree, numbers)
                        for tree, numbers in zip(trees, lists) if numbers]
        for one in waiting:
            one.result()
    finally:
        ended.set()
        pool.shutdown(wait=False, cancel_futures=True)
        while not all(one.done() for one in waiting):
            for process in list(RUNNING):
                end_step(process)
            time.sleep(0.05)
        ended.clear()


def run_checks(root, workflow, limits, log=None, jobs=1, against=None):
    """Run every workflow step in ROOT, then compare any that failed."""
    require(limits.wall > 0, "step timeout must be positive")
    require(jobs > 0, "--jobs must be positive")
    require(against is None or against.is_dir(), f"{against}: no base checkout directory")
    with tempfile.TemporaryDirectory(prefix="version-trigger-checks-") as temp:
        tree = Tree("", workflow, temp, root=root, local=True)
        if jobs == 1:
            tree.lists = [list(range(len(tree.steps)))]
        run_trees([tree], limits, jobs)
        # As in Tree.report, a step cut short in a Mac job is unfinished even on another computer.
        red = [number for number, (status, _) in sorted(tree.done.items())
               if status != "PASS" and (unended(status) or tree.steps[number][0] not in tree.on_a_mac)]
        if against is None:
            return tree.report(log)
        kinds = {word: [] for word in ("red here only", "red without the change too", "red once, fine alone")}
        if red:
            base_temp = Path(temp) / "base"
            base_temp.mkdir()
            base = Tree("", workflow, base_temp, root=against, local=True)
            for number in red:
                job, step = tree.steps[number]
                again, output = tree.run(number, limits)
                tree.lines[number] += [f"again: {again}", *(red_lines(output) if again != "PASS" else [])]
                if again == "PASS":
                    kinds["red once, fine alone"].append(title(step))
                else:
                    base.place(job)
                    failed = False
                    # Earlier steps can leave packages in the job's Python or files in its shared folder.
                    for earlier, (owner, command) in enumerate(base.steps[:number]):
                        if owner != job or not ("-m pip " in command or "RUNNER_TEMP" in step and "RUNNER_TEMP" in command):
                            continue
                        if earlier not in base.done:
                            base.done[earlier] = base.run(earlier, limits)
                        status, output = base.done[earlier]
                        if status != "PASS":
                            failed = True
                            tree.lines[number] += [f"prerequisite without the change: {status} {title(command)}", *red_lines(output)]
                    if failed:
                        kinds["red here only"].append(title(step))
                        continue
                    status, output = base.done[number] = base.run(number, limits)
                    tree.lines[number] += [f"without the change: {status}", *(red_lines(output) if status != "PASS" else [])]
                    different = status == "PASS" or unended(again) != unended(status)
                    kinds["red here only" if different else "red without the change too"].append(title(step))
        result = tree.report(log, ending=[f"{kind}: {step}" for kind, steps in kinds.items() for step in steps])
        return {**result, "new_failures": kinds["red here only"]}


def last_lengths(out):
    """{step: the seconds it took, in the tree where it was quickest} as the newest request under OUT says that has them, else {}"""
    for path in sorted(out.glob("*/REQUEST.json"), key=lambda path: path.stat().st_mtime, reverse=True):
        found = {}
        try:
            for tree in read_json(path)["checks"].values():
                for step, seconds, _ in tree.get("took", []) if isinstance(tree, dict) else []:
                    found[step] = min(found.get(step, seconds), seconds)
        except ERRORS:
            continue        # a damaged one: a length is a help, and never worth a request
        if found:
            return found
    return {}


def in_waves(tree, lengths):
    """The lists of TREE in two waves: those whose steps took less than SHORT seconds each by LENGTHS, in the order of the workflow, then
    the others, the longest in front, so that none of the long ones begins last. A step without a length counts as the longest."""
    took = [[lengths.get(title(tree.steps[number][1]), float("inf")) for number in numbers] for numbers in tree.lists]
    waves = [[], []]
    for numbers, seconds in zip(tree.lists, took):
        waves[max(seconds) >= SHORT].append((-sum(seconds), numbers))
    return [numbers for _, numbers in waves[0]], [numbers for _, numbers in sorted(waves[1], key=lambda one: one[0])]


def check_trees(scratch, refs, directory, folder, at_once=1, lengths=None, leave=()):
    """Run the checks on every commit of REFS {"base": commit, part: commit, ...} of the repository SCRATCH, AT_ONCE steps at a time ->
    {name: its result}. What the base says tells which failures a part brings ("new_failures") and which were there before. They
    run in two waves (in_waves): first the steps that took less than SHORT seconds by LENGTHS (last_lengths), then the others, one
    without a length among them. A part that is red in the first wave does not begin the second, and without a part main does not either.
    The steps of LEAVE, by their titles, do not run, nor what stands in one list with them (in_order): the report names them."""
    release_road.clear_tmp()
    trees = {}
    for name, ref in refs.items():
        temp = directory / f"checks-{name}"
        temp.mkdir()
        workflow = temp / "workflow.yml"
        workflow.write_bytes(git(scratch, "show", f"{ref}:.github/workflows/data-pipeline.yml"))
        trees[name] = Tree(name, workflow, temp, fresh=(scratch, revision(scratch, ref)), elsewhere=needs_powershell(scratch, ref))
        trees[name].by_groups()
        trees[name].leave(set(leave))
    base, going = trees["base"], [tree for name, tree in trees.items() if name != "base"]
    waves = {name: in_waves(tree, lengths or {}) for name, tree in trees.items()}
    for wave in (0, 1):
        run_trees([base, *going], STEP_LIMITS, at_once, {tree.name: waves[tree.name][wave] for tree in (base, *going)})
        written = written_records(directory)
        require(not written, f"a step of the checks wrote into a raw record, which all checkouts share: {', '.join(written[:3])}")
        # nothing else runs any more: first main's red steps run again, then what is red with a part alone
        red = {tree.name: [n for n in sorted(tree.done) if tree.done[n][0] != "PASS" and n not in tree.judged] for tree in going}
        for number in sorted(base.done):
            if base.done[number][0] != "PASS" and number not in base.known and any(
                    number in red[tree.name] and tree.steps[number] == base.steps[number] for tree in going):
                base.once_more(number, STEP_LIMITS)
        for tree in going:
            for number in red[tree.name]:
                tree.judge(number, base, STEP_LIMITS)
        going = [tree for tree in going if not tree.stopped()]
        if not going:
            break
    return {name: tree.report(folder / f"checks-{name}.txt", main=base if name != "base" else None) for name, tree in trees.items()}


def bump_command(args, folder, request):
    """pin_bump.py as this request calls it: its release, the pin it found, its own copy of the release index."""
    return [sys.executable, "-B", str(Path(args.pin_bump).resolve()), request["version"], "--date", request["date"],
            "--from", request["pinned"], "--ahead", "--index", str(folder / "index.json"), *(["--dry-run"] if args.no_download else [])]


NO_MOVE = dict(patch=None, sha256=None, tree=None, reason=None, report=None)


def prepare_move(args, scratch, folder, request, beside_commit):
    runtime, version = request["runtime"], request["version"]
    move = dict(NO_MOVE)
    if request.get("out_on"):
        move["reason"] = (f"the pin moves only to a release that every platform has: {version} is not out for "
                          + ", ".join(platform for platform in request["litert_platforms"] if platform not in request["out_on"]))
        return move, None
    if runtime != "litert-lm":
        move["reason"] = f"this repository has no pin-move writer for {runtime}; the pin moves by hand (docs/OPERATIONS.md)"
        return move, None
    # it takes the lines beside the pin out again: with the pin moved they would run the pinned release twice
    rc, output = command_output(bump_command(args, folder, request), scratch)
    (folder / "pin-bump.log").write_text(output, encoding="utf-8")
    if rc:
        move["reason"] = f"pin_bump exited {rc}: " + (output.strip().splitlines() or ["nothing said"])[-1]
        move["again"] = True            # it may be written once a program is on record: the next runs try (round_folder)
    elif args.no_download:
        move["reason"] = "dry run: archives not downloaded"
    else:
        report = scratch / "pin-bump-report.md"
        shutil.copyfile(report, folder / report.name)
        report.unlink()
        git(scratch, "add", "-A")
        require(git(scratch, "diff", "--cached", "--name-only"), "pin_bump ended well and changed no file")
        after = commit(scratch, f"Move {runtime} pin to {version}")
        move.update(patch="move.patch", report=report.name, tree=revision(scratch, f"{after}^{{tree}}"),
                    sha256=save_patch(scratch, folder, "move.patch", beside_commit, after))
        return move, after
    return move, None


def release_of(request):
    """What the --upstream file says of the runtime's release besides its version (scripts/release_watch.py --json)."""
    return ((request["upstream"] or {}).get("releases") or {}).get(request["runtime"]) or {}


def record_builds(args, scratch, folder, request, directory):
    """Enter the release's own Android builds in the scratch checkout's android/engine-pins.json, checked, before its lines are
    planned. It only adds: the entries that were there and android_pins stay, read back from the file. A build that cannot be
    had raises (LiteRT-LM: once no line can run without it, prepare_request)."""
    runtime, version = request["runtime"], request["version"]
    path = scratch / PINS
    if runtime not in ("litert-lm", "llama.cpp") or not path.exists() or "android" not in (request.get("out_on") or ["android"]):
        return
    if request.get("on") and not any(name.partition(":")[0] == "android" for name in request["on"]):
        return          # a request for another platform brings nothing for the phones
    data = path.read_bytes()
    before = json.loads(data)
    labels = (version, f"{version}-snapdragon")
    if runtime == "litert-lm":
        # by the function that enters them when the pin moves
        labels = (version, f"{version}-pregpu")
        request["record_rc"], output = command_output([*bump_command(args, folder, request), "--beside"], scratch)
        (folder / "pin-record.log").write_text(output, encoding="utf-8")
        after = read_json(path)
    else:
        after, archives, said = json.loads(data), release_of(request).get("archives") or {}, []
        needed = llama_files(scratch, request.get("on"))
        for flavor in sorted({kind for kind, _ in needed}):
            label = f"{version}-{flavor}" if flavor else version
            name = f"llama-{version}-bin-android-arm64{flavor and '-'}{flavor}.tar.gz"
            sha256 = archives.get(name, {}).get("sha256")
            if label in after[runtime]:
                said.append(f"{label}: entered in {PINS} before")
            elif args.no_download:
                said.append(f"{label}: dry run: its archive was not downloaded")
            elif flavor and not sha256:
                said.append(f"{label}: the release page has no {name} with a SHA-256: the lines on that file wait for it")
            else:
                require(sha256, f"the upstream file names no SHA-256 for {name}: a build is entered only when its archive was compared")
                place = directory / "llama"
                place.mkdir()
                side_build_fetch.fetch_llama(place, version, flavor, sha256=sha256)
                entry = read_json(place / "pins.json")[runtime][label]
                if flavor and "script_settings" not in entry and (flavor, "gpu") in needed:     # a CPU line needs none (build_problem)
                    on_cpu = (flavor, None) in needed
                    said.append(f"{label}: {'' if on_cpu else 'not entered, for '}the release's scripts/snapdragon/run.py does not say in the known "
                                "form how it starts the tools: the GPU lines wait for the pin move")
                    if not on_cpu:
                        shutil.rmtree(place)
                        continue
                # a build beside the tools' own folder says its name in its records
                after[runtime][label] = {"engine_version": label, **entry} if flavor else entry
                shutil.rmtree(place)
                said.append(f"{name}, fetched from the project's release page, SHA-256 {sha256} as GitHub states it")
        request["android_build"] = "; ".join(said)
    # an entry that is there already holds the same files (pin_bump compares them): what it says of them stays as it is
    after[runtime].update({label: before[runtime][label] for label in labels if label in before[runtime]})
    if runtime == "litert-lm":
        request["no_ndk_build"] = [f"{tool} of {label}" for label in labels if label in after[runtime]
                                   for tool in pin_bump.without_ndk_build(after[runtime][label])]
    added = after[runtime].keys() - before[runtime].keys()
    rest = {**after, runtime: {label: entry for label, entry in after[runtime].items() if label not in added}}
    require(added <= set(labels) and rest == before, f"{PINS}: more would change than the added builds of {runtime} {version}")
    path.write_bytes(pin_bump.json_edit(after, data) if added else data)


def record_programs(scratch, runtime, path, mac_version=None):
    """Enter the programs of the release that PATH names, {registry: {label: entry}}, under RUNTIME in the scratch checkout -> the
    registries. It only adds: an entry that is there with other facts stops the request."""
    programs = read_json(path)
    for file, entries in programs.items():
        key = runtime
        if file == MAC_PINS and mac_version and runtime in mac_program.OWN_BUILDS:
            require(list(entries) == [mac_version] and entries[mac_version]["engine_version"] == mac_version,
                    f"the Mac entry is not for {runtime} {mac_version}")
            pin = mac_versions(read_json(scratch / "environment.lock.json"))[runtime]
            require(entries[mac_version]["pinned"]["engine_version"] == pin, "the Mac entry is for another pin")
            key = mac_program.OWN_BUILDS[runtime]
        else:
            require(file in PROGRAM_PINS, f"no registry of programs: {file}")
        data = (scratch / file).read_bytes()
        after = json.loads(data)
        for label, entry in entries.items():
            require(after.setdefault(key, {}).setdefault(label, entry) == entry, f"{file} has another {runtime} {label} already")
        (scratch / file).write_bytes(pin_bump.json_edit(after, data))
    return list(programs)


def llama_files(root, on=None):
    """Which files of a llama.cpp release the phones (those that ON names) need for the lines beside: {("" the plain archive or
    "snapdragon", the line's backend)}, from the llama.cpp lines of their weeks that can take one."""
    schedule, named, needed = read_json(root / pin_watch.SCHEDULE), named_on(root, on).get("android", ()) if on else None, set()
    (whole, forced), pin = phone_tables(schedule), read_json(root / PINS)["android_pins"].get("llama.cpp")
    for key, device in schedule["devices"].items():
        if device["platform"] != "android" or (named is not None and key not in named):
            continue
        for file in dict.fromkeys(entry["cells"] for entry in dashboard_plan.plan_entries(device)):
            for raw in (root / file).read_text(encoding="utf-8").splitlines():
                _, runtime, model, task, opts = parse_line(line) if (line := raw.partition("#")[0].strip()) else (None,) * 4 + ({},)
                if (runtime != "llama.cpp" or opts.keys() & {"manual", "exclude", "anchor", "beside"}
                        or key in (parse_exclude_on(opts["exclude-on"]) if "exclude-on" in opts else ())):
                    continue
                build, beside = phone_builds(runtime, opts, device.get("identifier"), pin, pin) if pin else (None, None)
                if gpu_line(runtime, opts):
                    needed |= {("snapdragon", "gpu")} if file in whole | forced and takes_beside(schedule, key, runtime, model, opts) else set()
                elif (not opts.get("backend") and (file in whole or file in forced and task == FORCED_TASK) and pin and build == beside
                      and build in beside_builds(runtime, None, pin)):
                    needed.add((build[len(pin) + 1:], None))
    return needed


def record_mac_program(root, scratch, request):
    """Enter the Mac program with this release of MLX Swift or llama.cpp that was built in ROOT (scripts/build_mac_beside.py)
    into the scratch checkout's ops/beside-pins.json. Without one no line gets a pair, but for a published llama.cpp program,
    and the reason stands with the lines."""
    path, version, runtime = scratch / MAC_PINS, request["version"], request["runtime"]
    if runtime not in mac_program.OWN_BUILDS or not path.exists():
        return
    whole = [said for folder, said in mac_program.own_builds(version, root) if not bench_setup.damaged(folder, mac_build.FILES)]
    if whole and not mac_program.registered(version, scratch):
        import build_mac_beside     # here: it brings release_watch along, which nothing else of this program needs
        build_mac_beside.register(scratch, whole[0])
        name = "MLX Swift" if runtime == "mlx-swift" else runtime
        request["mac_program"] = (f"built on this Mac from {whole[0]['commit'][:9]} by scripts/build_mac_beside.py, SHA-256 "
                                  f"{whole[0]['program_sha256']}, beside the pinned one with {name} {whole[0]['pinned'][runtime]}")


def nothing_to_run(runtime, platforms):
    """Why no line runs a release beside the pin, in one line: how many lines each reason keeps out."""
    lines = sum(stats["lines"] for stats in platforms.values())
    if not lines:
        return f"no weekly list has a line of {RUNTIMES[runtime]}"
    kinds = defaultdict(int)
    for stats in platforms.values():
        for reason, count in stats["reasons"].items():
            kinds[reason] += count
    return f"0 of {lines} lines can run it beside the pin: " + "; ".join(
        f"{count} {reason}" for reason, count in sorted(kinds.items(), key=lambda kind: -kind[1]))


def not_every_time(row):
    """A step, or cases of one, that was not red every time, in words."""
    said = "; ".join(f"{how} {', '.join(row[how])}" for how in ("with it", "without it") if how in row)
    return f"not red every time: {': '.join([row['step'], *row.get('cases', [])])} ({said})"


UNTOLD = "red on main as well, its cases cannot be told apart"
ON_MAIN = "red on main itself, with no other case here"
NOT_HERE = "cannot run here, CI runs it where it can"


def summary(folder, request, destination):
    runtime, version, pinned = (request[key] for key in ("runtime", "version", "pinned"))
    name = release_of(request).get("release")
    lines = [f"# {runtime} {version}", "", f"Found {version}{f' ({name})' if name else ''}, newer than the pinned {pinned}."]
    if request.get("android_build"):
        lines.append(f"Its Android build: {request['android_build']}.")
    if request.get("no_ndk_build"):
        lines.append(f"{PINS} has no NDK build number for {', '.join(request['no_ndk_build'])}: what compares two releases "
                     "by how they were built cannot place them.")
    if request.get("mac_program"):
        lines.append(f"Its Mac program: {request['mac_program']}.")
    if request["litert_platforms"]:
        lines.append("Release platforms: " + ", ".join(request.get("out_on") or request["litert_platforms"]) + ".")
    if request.get("out_on"):
        lines.append("The other platforms do not have it yet. Their lines, and the pin's move, come in a later round.")
    beside = request["beside"]
    lines.extend(["", f"Queued {beside['twins']} beside twins."])
    for tag, count in beside.get("over", {}).get("lines", {}).items():
        lines.append(f"In their place the {count} lines beside={tag} go out of the {', '.join(beside['over']['platforms'])} lists, in the same patch.")
    if request.get("on"):
        lines.append("Only for: " + ", ".join(request["on"]) + ".")
    for file, count in beside["files"].items():
        lines.append(f"- {file}: {count} twins ({', '.join(beside['devices'][file])})")
    for platform, stats in request["platforms"].items():
        lines.append(f"- {platform}: {stats['lines']} lines, {stats['twins']} twins, {stats['already_queued']} already queued")
        for reason, count in stats["reasons"].items():
            lines.append(f"  - {reason}: {count}")
        lines.extend(f"  - {key} gets no line that runs {build}: the release has no such file yet, or it could not be entered"
                     for key, build in stats.get("without_file", {}).items())
    if request.get("record_rc"):
        lines.append(f"The release's Android builds were not recorded: pin_bump exited {request['record_rc']} (pin-record.log).")
    if beside["phones"]:
        lines.extend(["", "Time of the lines beside on each phone, in a week (scripts/hold_eta.py):"])
    for key, phone in beside["phones"].items():
        runs = ", ".join(f"{tag} +{hold_eta.fmt_span(after - before)}" for tag, (before, after) in phone["runs"].items())
        lines.append(f"- {phone['display']} ({key}): {phone['lines']} lines, +{hold_eta.fmt_span(phone['added_s'])}"
                     + (f" ({runs})" if runs else "") + f"; its week takes {phone['nights'][1]} of {phone['of']} nights, "
                     f"{phone['nights'][0]} without them"
                     + ("; none is left over: a night that is lost, or that lacks the space for a run, costs the last "
                        "runs of its week" if phone["nights"][1] >= phone["of"] else "")
                     + ("" if phone["measured"] else
                     f" (no job log of this phone here: {hold_eta.DEFAULT_LAUNCH_S / 60:g} min a launch)"))
        lines.extend(f"  - left out, {line}" for line in phone["left_out"])
    validator = beside["validator"]
    if validator["rc"] is not None:
        lines.append(f"Cells validator exit code: {validator['rc']}.")
        lines.extend("  " + line for line in validator["output"].splitlines()[-12:] if validator["rc"])
    if beside["device_steps"]:
        lines.extend(["", "On the devices, after the word:"])
        lines.extend(f"- {step}" for step in beside["device_steps"])
    move = request["move"]
    lines.extend(["", f"Beside patch: {beside['patch'] or 'none'}.",
                  f"Move patch: {move['patch'] or move['reason']}.",
                  f"Pin bump report: {move['report'] or 'none'}."])
    for part, result in request["checks"].items():
        if isinstance(result, dict):
            lines.append(f"Checks for {part}: {result['passed']} passed, {result['failed']} failed, "
                         + (f"{len(result['not_here'])} cannot run here, " if "not_here" in result else "") + f"{result['total']} total.")
            lines.extend("- " + line for line in (folder / result["log"]).read_text().splitlines()
                         if line.startswith(("FAIL(", "not begun: ", NOT_HERE)))
            if "new_failures" in result:
                lines.append(f"  Failing here but passing on the base: {len(result['new_failures'])}"
                             + "".join(f"\n  - {step}" for step in result["new_failures"]))
            lines.extend(f"  Not counted, {not_every_time(row)}" for row in result.get("unsteady", []))
            lines.extend(f"  Not compared, {UNTOLD}: {step}" for step in result.get("untold", []))
            lines.extend(f"  Not of this change, {ON_MAIN}: {row['step']}: {', '.join(row['cases'])}" for row in result.get("on_main", []))
        else:
            lines.append(f"Checks for {part}: {result or 'no patch'}.")
    target = shlex.quote(str(destination))
    red = red_checks(request, "move") if move["patch"] else []
    parts = [f"--part {part} ({when})" for part, when in (("beside", "now"), ("move", "at the rollout date")) if request[part]["patch"]]
    # a later look finds this folder and leaves it as it is
    again = runtime == "litert-lm" and not move["patch"]
    goes_on = " The lines beside it do not wait for that." if request["beside"]["patch"] and not red_checks(request, "beside") else ""
    lines.extend(["", *([f"The pin cannot move yet, a check {'; '.join(red)}.{goes_on}"] if red else []),
                  "Nothing here has run on a device or been pushed.",
                  f"A person says go with: ./bench version-trigger approve {target} --by NAME.",
                  f"Then: ./bench version-trigger apply {target} --checkout DIR {', and '.join(parts)}.",
                  *(["For a request with the move of the pin: delete this folder and run the trigger again."] if again else [])])
    (folder / "SUMMARY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def prepare_request(args, root, base, runtime, row, index, upstream, folder, destination, directory, out_on=None, alone=False):
    """Write the request into FOLDER -> None; or, when there is nothing to ask a person for (no line to run beside the pin and
    no pin to move), why. ALONE: the request before this one lacks the pin's move, and this one is to bring nothing else. A build that could not be had raises: no request then, and the next run tries again."""
    scratch = (directory / "checkout").resolve()
    git(root, "clone", "-q", "--shared", "--no-checkout", str(root), str(scratch))
    git(scratch, "checkout", "-q", "--detach", base)
    version, pinned = row["new_version"], row["pinned"]
    request = dict(schema=1, runtime=runtime, version=version, pinned=pinned, base=base, date=args.date,
                   index_sha256=None, upstream=upstream, litert_platforms=row.get("platforms"),
                   state="waiting for a person's word", word="WORD.json", **({"out_on": out_on} if out_on else {}),
                   **({"on": sorted(args.on)} if args.on else {}))
    if runtime == "litert-lm":
        write_json(folder / "index.json", index)
        request["index_sha256"] = digest(folder / "index.json")
    record_builds(args, scratch, folder, request, directory)
    on = named_on(scratch, args.on) if args.on else None
    mac_pairs = "mac" in on if on is not None else args.mac_pairs
    programs = record_programs(scratch, runtime, args.programs, version if mac_pairs else None) if args.programs else []
    if mac_pairs and not args.programs:
        record_mac_program(root, scratch, request)
    (platforms, files, devices, twinned, phones), over = queue_in_place(
        scratch, runtime, version, pinned, args.date, root / "logs/dashboard-job",
        read_json(args.lengths) if args.lengths else None, out_on, over=args.over, on=on, mac_pairs=mac_pairs)
    beside = dict(patch=None, sha256=None, twins=sum(files.values()), files=files, devices=devices, **({"over": over} if over else {}),
                  tree=None, validator=dict(rc=None, output=""), phones=phones,
                  device_steps=device_steps(version, devices, twinned, phones, runtime,
                                            bool(mac_program.registered(version, scratch))))
    beside_commit = base
    if alone and files:
        return "its lines beside the pin are not on main yet, and the move is written on top of them"
    if not files:
        if request.get("record_rc"):
            said = (folder / "pin-record.log").read_text(encoding="utf-8").strip().splitlines()
            raise ValueError(f"its Android builds were not recorded: pin_bump exited {request['record_rc']}: "
                             + (said[-1] if said else "nothing said"))
        git(scratch, "checkout", "-q", "--", ".")    # no line runs the builds that were recorded
    else:
        changed = sorted({*files, *(over or {}).get("files", ())})
        rc, output = command_output([sys.executable, "-B", "scripts/validate_cells.py", *changed], scratch)
        beside["validator"] = dict(rc=rc, output=output)
        git(scratch, "add", "--", *(file for file in (PINS, MAC_PINS) if (scratch / file).exists()), *programs, *changed)
        beside_commit = commit(scratch, f"Queue {runtime} {version} beside twins")
        beside.update(patch="beside.patch", tree=revision(scratch, f"{beside_commit}^{{tree}}"),
                      sha256=save_patch(scratch, folder, "beside.patch", base, beside_commit))
    request.update(platforms=platforms, beside=beside)
    try:
        request["move"], move_commit = prepare_move(args, scratch, folder, request, beside_commit)
    except ERRORS as error:
        if not files:
            raise
        # the pin moves later, on a word of its own: no trouble with it holds back the lines that run beside it
        request["move"], move_commit = NO_MOVE | dict(reason="it could not be made: " + " ".join(str(error).split()), again=True), None
    if not files and not move_commit:
        lacks = request["move"]["reason"] if request["move"].get("again") else ""
        return lacks if alone else (f"the pin's move cannot be written yet ({lacks}), and " if lacks else "") + nothing_to_run(runtime, platforms)
    if args.no_checks:
        request["checks"] = dict(base="skipped", beside="skipped", move="skipped")
    else:
        refs = dict(base=base, **({"beside": beside_commit} if beside_commit != base else {}),
                    **({"move": move_commit} if move_commit else {}))
        request["checks"] = dict(base=None, beside=None, move=None) | check_trees(
            scratch, refs, directory, folder, args.at_once, last_lengths(destination.parent))
    write_json(folder / "REQUEST.json", request)
    summary(folder, request, destination)


def head_files(root, base, directory):
    """The files the scan reads, as they are in BASE (never ROOT's working files or its index)."""
    data = git(root, "archive", "--format=tar", base, "--", *SCAN_PATHS)
    tree = directory / "head"
    tree.mkdir()
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member in archive.getmembers():
            target = (tree / member.name).resolve()
            require(target.is_relative_to(tree) and (member.isfile() or member.isdir()),
                    f"unexpected archive member {member.name!r}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.extractfile(member).read())
    return tree


def own(directory):
    """Mark a work folder as a live run's: an open file in it, locked until this process ends -> the file."""
    held = open(directory / f"{OWNED}.new", "x", encoding="utf-8")
    fcntl.flock(held, fcntl.LOCK_EX)
    os.rename(held.name, directory / OWNED)
    return held


def clear_left(work):
    """Remove what a run that was killed left: each work folder under WORK whose lock nobody holds, and the unfinished request
    folder that it names. Folders without that mark are not ours."""
    for mark in sorted(work.glob(f"{WORK_NAME}*/{OWNED}")):
        with open(mark, encoding="utf-8") as held:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            staging = Path(held.read())
        if staging.name.startswith(REQUEST_NAME):
            shutil.rmtree(staging, ignore_errors=True)
        shutil.rmtree(mark.parent, ignore_errors=True)
        print(f"removed what a stopped run left: {mark.parent}")


def stopped(number, _frame):
    """A run told to end: its folders go, its downloads end, and one line says so."""
    os.write(2, f"failed: the run was ended by a signal ({signal.Signals(number).name}): no request, the next run tries again\n".encode())
    raise SystemExit(2)


def round_folder(out, runtime, version, out_on):
    """(the folder for this round's request, is it there already, the request that lacks its move). The first round of a release has the folder
    <runtime>-<version>. When that one was made before every platform had the release and more of them have it now, the next
    round has <runtime>-<version>-round2: made from what main holds by then, so no line comes twice. A request in which the pin's
    move could not be written yet is followed by one that brings the move alone, as soon as it can be."""
    n, lacks = 1, None
    while True:
        folder = out / f"{runtime}-{version}{f'-round{n}' if n > 1 else ''}"
        if not folder.exists() or not any(folder.iterdir()):
            return folder, False, lacks
        request = read_optional(folder / "REQUEST.json")
        had, again = request.get("out_on"), (request.get("move") or {}).get("again")
        if not again and (not had or (out_on and set(out_on) <= set(had))):
            return folder, True, None
        n, lacks = n + 1, folder if again else None


def run_requests(args, root, base, work, rows, index, upstream):
    """-> how many newer releases got a request, have nothing to run, and failed. One that fails costs the others nothing."""
    candidates = [(runtime, dict(row, new_version=version), out_on) for runtime, row in rows.items()
                  for version, out_on in releases_of(row)
                  if (not args.only or args.only == runtime) and args.release in (None, version)]
    if not candidates:
        return 0, 0, 0
    out = outside(root, args.out)
    written = idle = failed = 0
    for runtime, row, out_on in candidates:
        destination, there, lacks = round_folder(out, runtime, row["new_version"], out_on)
        destination = outside(root, destination)
        if there:
            print(f"already prepared: {destination}")
            continue
        out.mkdir(parents=True, exist_ok=True)
        work.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix=WORK_NAME, dir=work)).resolve()
        held = own(directory)
        try:
            with tempfile.TemporaryDirectory(prefix=REQUEST_NAME, dir=out) as staging:
                folder = Path(staging).resolve()
                held.write(str(folder))
                held.flush()
                nothing = prepare_request(args, root, base, runtime, row, index, upstream, folder, destination, directory, out_on, alone=bool(lacks))
                if not nothing:
                    folder.rename(destination)
            if nothing and lacks:
                print(f"already prepared: {lacks}; the pin's move is not in it yet, the next run tries again: {nothing}")
            elif nothing:
                print(f"nothing to run: {runtime} {row['new_version']}: no request: {nothing}")
                idle += 1
            else:
                print(f"prepared: {destination}")
                written += 1
        except ERRORS as error:
            sys.stdout.flush()      # in a file with both, this line stands after what was said before it
            print(f"failed: {runtime} {row['new_version']}: no request, the next run tries again: "
                  + " ".join(str(error).split()), file=sys.stderr)
            failed += 1
        finally:
            held.close()
            if args.keep_work:
                (directory / OWNED).unlink()
                print(f"kept work: {directory}")
            else:
                shutil.rmtree(directory)
    return written, idle, failed


def verify_patches(folder, request):
    patches = {}
    for part in ("beside", "move"):
        info = request[part]
        name = info["patch"]
        if name is None:
            continue
        require(name == f"{part}.patch", f"invalid patch name: {name}")
        path = folder / name
        require(path.is_file() and digest(path) == info["sha256"], f"patch SHA-256 mismatch: {name}")
        patches[name] = info["sha256"]
    return patches


def red_checks(request, part):
    """What in the checks speaks against applying PART: each check, and each case of a check that is red on main too, that fails with
    it and not without it, each check that did not finish, and checks that are missing. What fails on main too is main's own
    trouble, and what was not red every time with the part (Tree.run_again) its own: both stand in SUMMARY.md."""
    before, checks = request["checks"].get("base"), request["checks"].get(part)
    if checks == "skipped":
        return []       # a request made with --no-checks: apply says so
    if not isinstance(before, dict) or not isinstance(checks, dict) or not checks["total"]:
        return [f"no check of the {part} part ran"]
    unsteady = Counter(row["step"] for row in checks.get("unsteady", []))
    said = [f"fails only with it: {step}" for step in checks["new_failures"]]
    said += [f"did not finish: {step}" for step in (Counter(checks.get("unfinished", [])) - unsteady).elements()]
    if checks["total"] < before["total"]:
        said.append(f"{before['total'] - checks['total']} of {before['total']} checks did not run")
    return said


def approve(args):
    folder = Path(args.folder).resolve()
    request_bytes = (folder / "REQUEST.json").read_bytes()
    request = json.loads(request_bytes)
    patches = verify_patches(folder, request)
    word_path = folder / "WORD.json"
    require(not word_path.exists(), "WORD.json already exists")
    require(args.by.strip(), "approver name must not be empty")
    word = dict(by=args.by, note=args.note, at=datetime.now().astimezone().isoformat(),
                request_sha256=hashlib.sha256(request_bytes).hexdigest(), patches=patches)
    with word_path.open("x", encoding="utf-8") as stream:
        json.dump(word, stream, indent=2)
        stream.write("\n")
    print(f"{args.by} approved {request['runtime']} {request['version']}: {', '.join(patches) or 'no patches'}")
    for part in ("beside", "move"):
        for said in red_checks(request, part) if request[part]["patch"] else []:
            print(f"apply will refuse the {part} part, a check {said}")
        checks = request["checks"].get(part)
        for row in checks.get("unsteady", []) if isinstance(checks, dict) else []:
            print(f"not counted against the {part} part, {not_every_time(row)}")
        for step in checks.get("untold", []) if isinstance(checks, dict) else []:
            print(f"not compared for the {part} part, {UNTOLD}: {step}")
        for row in checks.get("on_main", []) if isinstance(checks, dict) else []:
            print(f"not counted against the {part} part, {ON_MAIN}: {row['step']}: {', '.join(row['cases'])}")
        for step in checks.get("not_here", []) if isinstance(checks, dict) else []:
            print(f"says nothing of the {part} part, {NOT_HERE}: {step}")


def patched_tree(root, base, patches, directory):
    """The tree of BASE with these patches on it, made beside ROOT's files and its index."""
    env = dict(os.environ, GIT_INDEX_FILE=str(Path(directory) / "patched-index"))
    tree = None
    for command in (["read-tree", base], *(["apply", "--cached", str(patch)] for patch in patches), ["write-tree"]):
        result = subprocess.run(["git", "-C", str(root), *command], capture_output=True, text=True, env=env)
        require(result.returncode == 0, result.stderr.strip() or f"git {command[0]} exited {result.returncode}")
        tree = result.stdout.strip()
    return tree


def changed_since(root, before):
    """What HEAD holds otherwise than BEFORE (a commit or a tree), the measured records under results/ aside: a night's
    results move main several times a day and change nothing a request was made from."""
    names = git(root, "diff", "--name-only", "-z", "--no-renames", before, "HEAD", "--", ".", ":(exclude)results")
    return [name for name in names.decode(errors="replace").split("\0") if name]


def apply(args):
    folder = Path(args.folder).resolve()
    request_bytes = (folder / "REQUEST.json").read_bytes()
    request = json.loads(request_bytes)
    word_path = folder / "WORD.json"
    require(word_path.is_file(), "WORD.json is required before applying a patch")
    word = read_json(word_path)
    require(isinstance(word.get("by"), str) and word["by"].strip() and isinstance(word.get("at"), str)
            and word["at"].strip(), "WORD.json must name the person who said go and when")
    require(word["request_sha256"] == hashlib.sha256(request_bytes).hexdigest(),
            "REQUEST.json SHA-256 differs from the approval")
    patches = verify_patches(folder, request)
    require(word["patches"] == patches, "patch SHA-256 differs from the approval")
    part = args.part
    require(request[part]["patch"], f"no {part} patch in this request")
    red = red_checks(request, part)
    if red:
        raise Red(f"the {part} part is not applied, its checks are red\n" + "\n".join(f"- {said}" for said in red)
                  + f"\nsee {folder / f'checks-{part}.txt'}; prepare the request again once that is repaired")
    if request["checks"].get(part) == "skipped":
        print(f"no check ran on the {part} part: the request was made with --no-checks")
    root = checkout(args.checkout)
    if part == "move":      # it was written before the new release had run anywhere
        read = lambda path: (root / path).read_text(encoding="utf-8")
        missing = litert_weekly_pin.missing_programs(read, request["runtime"], request["version"])
        require(not missing, f"the pin does not move to {request['version']} yet: " + "; ".join(missing.values()))
        for said in litert_weekly_pin.without_a_run(read, request["version"]):
            print(said)
    base, names = request["base"], [request[part]["patch"]]
    require(subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", base, "HEAD"], capture_output=True).returncode == 0,
            "HEAD does not come after the request base")
    changed = changed_since(root, base)
    if changed:
        with tempfile.TemporaryDirectory(prefix="version-trigger-apply-") as directory:
            on = [folder / request[p]["patch"] for p in ("beside", "move") if request[p]["patch"]]
            if part == "beside" and request["move"]["patch"] and not changed_since(root, patched_tree(root, base, on, directory)):
                print(f"the pin is on {request['version']} here: no line runs beside it, nothing to stage")
                return
            if part == "move" and request["beside"]["patch"]:
                changed = changed_since(root, patched_tree(root, base, on[:1], directory))
        require(not changed, f"HEAD differs from the request's {'beside tree' if part == 'move' and request['beside']['patch'] else 'base'} "
                f"outside results/ ({', '.join(changed[:3])}): prepare the request again")
    elif part == "move" and request["beside"]["patch"]:
        # without the beside patch before it, both go on as one change: the move takes the lines beside out again
        names = [request["beside"]["patch"], *names]
    # status does not compare files marked assume-unchanged or skip-worktree: refuse those outright
    hidden = [line[2:] for line in git(root, "ls-files", "-v").decode(errors="replace").splitlines()
              if line[:1].islower() or line[:1] == "S"]
    require(not hidden, f"checkout has files git does not compare (assume-unchanged or skip-worktree): {hidden[:3]}")
    require(not git(root, "status", "--porcelain", "--untracked-files=no"), "checkout has tracked changes")
    parts = {name: (folder / name).read_bytes() for name in names}
    for name, data in parts.items():
        require(hashlib.sha256(data).hexdigest() == patches[name], f"patch SHA-256 mismatch: {name}")
    # Both git calls use the same verified bytes even if the request folder changes.
    with tempfile.TemporaryDirectory(prefix="version-trigger-apply-") as directory:
        patch = Path(directory).resolve() / names[-1]
        patch.write_bytes(b"".join(parts.values()))
        git(root, "apply", "--check", "--index", str(patch))
        git(root, "apply", "--index", str(patch))
    if part == "beside":
        for step in request["beside"].get("device_steps", []):
            print(step)
    print("review the staged change, commit it and push it; the next weekly sitting runs the queued lines")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    scanner = sub.add_parser("scan", help="look for releases newer than the pins")
    runner = sub.add_parser("run", help="prepare requests in scratch checkouts")
    for command in (scanner, runner):
        command.add_argument("--root", type=Path, default=ROOT)
        command.add_argument("--index", default=pin_watch.PUBLIC_INDEX)
        command.add_argument("--upstream", type=Path)
    scanner.add_argument("--json", action="store_true")
    runner.add_argument("--out", type=Path, required=True)
    runner.add_argument("--date", default=date.today().isoformat())
    runner.add_argument("--work", type=Path)
    runner.add_argument("--keep-work", action="store_true")
    runner.add_argument("--no-download", action="store_true")
    runner.add_argument("--no-checks", action="store_true")
    runner.add_argument("--at-once", type=int, default=1, metavar="N",
                        help="how many steps of the checks run at the same time, over the two or three trees together (default 1)")
    runner.add_argument("--mac-pairs", action="store_true", help="give the Mac's lines their pairs in a run for all platforms")
    runner.add_argument("--only", choices=RUNTIMES)
    runner.add_argument("--on", action="append", metavar="PLATFORM[:PHONE]",
                        help="lines for this platform alone (android, ios, mac, windows, linux), or for one phone (android:s26); can be repeated")
    runner.add_argument("--programs", type=Path, metavar="JSON", help="{registry: {label: entry}}: the release's programs for "
                        "the Windows and Linux lists, entered with the lines (scripts/release_road.py)")
    runner.add_argument("--over", action="append", default=[], metavar="TAG", help="a release whose lines beside the pin go out of the "
                        "lists in the same patch, on each platform that gets lines of the new one; several times for several")
    runner.add_argument("--release", metavar="TAG", help="only this release (some platforms can have a newer one than all have)")
    runner.add_argument("--pin-bump", type=Path, default=ROOT / "scripts/pin_bump.py")
    runner.add_argument("--lengths", type=Path, metavar="JSON",
                        help="{phone: `hold_eta.py history <phone> --json`} in place of the job logs under the "
                             "checkout's logs/dashboard-job, for a computer that has none")
    checker = sub.add_parser("checks", help="run all the data pipeline steps in a checkout")
    checker.add_argument("checkout", type=Path)
    checker.add_argument("--jobs", type=int, default=1, help="steps to run at once (default: 1)")
    checker.add_argument("--against", type=Path, help="compare steps that fail twice with a base checkout")
    checker.add_argument("--workflow", type=Path)
    checker.add_argument("--log", type=Path)
    checker.add_argument("--step-timeout", type=float, default=STEP_LIMITS.wall,
                         help="seconds by the clock after which a step is ended (it is ended before when it hangs)")
    approver = sub.add_parser("approve", help="record a person's approval of the request")
    approver.add_argument("folder", type=Path)
    approver.add_argument("--by", required=True)
    approver.add_argument("--note", default="")
    applier = sub.add_parser("apply", help="stage one approved patch in a checkout")
    applier.add_argument("folder", type=Path)
    applier.add_argument("--checkout", type=Path, required=True)
    applier.add_argument("--part", choices=("beside", "move"), required=True)
    args = parser.parse_args(argv)
    # Every git call names its repository; an inherited GIT_DIR, GIT_WORK_TREE or GIT_INDEX_FILE would
    # send the scratch checkout's commands (and the checks' steps) into the caller's repository.
    for name in set(LOCAL_GIT_VARIABLES) | set(subprocess.run(
            ["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True).stdout.split()):
        os.environ.pop(name, None)
    try:
        if args.command == "scan":
            # scan reads ROOT's working files: it only reports
            root = checkout(args.root)
            rows, index, upstream = scan(root, args.index, args.upstream)
            print_scan(rows, args.json)
            errors = any("error" in row for row in rows.values())
            if not args.json and (line := not_read_line(rows)):
                print(line)
            return 2 if errors else 10 if any(map(releases_of, rows.values())) else 0
        if args.command == "run":
            # run reads HEAD's files only, so the request's base is exactly what was scanned
            root = checkout(args.root)
            require(date.fromisoformat(args.date).isoformat() == args.date, "date must be YYYY-MM-DD")
            base = revision(root, "HEAD^{commit}")
            # the default is read from the environment without tempfile.gettempdir(), which writes a
            # probe file into the directory it tries before outside() can refuse it
            work = outside(root, args.work or os.environ.get("TMPDIR") or "/tmp")
            work.mkdir(parents=True, exist_ok=True)
            signal.signal(signal.SIGTERM, stopped)
            clear_left(work)
            with tempfile.TemporaryDirectory(prefix="version-trigger-scan-", dir=work) as scan_dir:
                rows, index, upstream = scan(head_files(root, base, Path(scan_dir).resolve()),
                                             args.index, args.upstream)
            print_scan(rows)
            errors = any("error" in row for row in rows.values())
            written, idle, failed = run_requests(args, root, base, work, rows, index, upstream)
            return 2 if errors or failed else 10 if written else NOTHING_TO_RUN if idle else 0
        if args.command == "checks":
            root = args.checkout.resolve()
            result = run_checks(root, (args.workflow or root / ".github/workflows/data-pipeline.yml").resolve(),
                                STEP_LIMITS._replace(wall=args.step_timeout), args.log.resolve() if args.log else None,
                                args.jobs, args.against.resolve() if args.against else None)
            return int(bool(result.get("new_failures", result["failed"])))
        if args.command == "approve":
            approve(args)
        else:
            apply(args)
        return 0
    except Red as error:
        print(f"version-trigger: {error}", file=sys.stderr)
        return RED
    except ERRORS as error:
        print(f"version-trigger: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

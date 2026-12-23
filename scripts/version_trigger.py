#!/usr/bin/env python3
"""Prepare release review requests and apply their approved patches."""

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime
import hashlib
from http.client import HTTPException
import io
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

sys.dont_write_bytecode = True

import dashboard_plan
import hold_eta
import pin_bump
import pin_watch
from release_manifest import read_json, require, write_json
from render_dashboard import arm_of
import side_build_fetch
from validate_cells import BESIDE_TAG, ENDURANCE_TASK, beside_builds, cell_key, parse_exclude_on, parse_line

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
NOTHING_TO_RUN = 11     # run's exit code when every newer release it found has no line to run and no pin to move
WEEK_NIGHTS = 7
# A run with lines beside still ends in its night when it starts this much late: without it a phone that is taken for
# some minutes at the firing's time would lose the pinned lines of the run too.
LATE_START_S = 900
NATIVE_LIST = re.compile(r"(^|/)dashboard-native-v1-android-\w+\.cells$")
WORK_NAME, REQUEST_NAME, OWNED = "version-trigger-", ".request-", "run.lock"      # a run's folders, and the mark in the first
NO_TIME = "no-time-in-the-week"    # exclude-on= reason of a line beside on a phone whose week does not hold it
# What the scan of a run reads, taken from HEAD (pin_watch.report and the competitor pins).
SCAN_PATHS = ("environment.lock.json", "android/engine-pins.json", "ios/BenchmarkApp/scripts/bootstrap.sh",
              "ops", "matrices")
# git rev-parse --local-env-vars, for a git that cannot list them
LOCAL_GIT_VARIABLES = ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
                       "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE",
                       "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
                       "GIT_SHALLOW_FILE", "GIT_COMMON_DIR")
RED = 3     # apply's exit code when the checks do not carry the part
ERRORS = (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError,
          subprocess.SubprocessError)


class Red(Exception):
    """The checks do not carry the part that was asked for."""


def git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    require(result.returncode == 0, result.stderr.decode(errors="replace").strip()
            or f"git {args[0]} exited {result.returncode}")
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


def scan(root, index_source, upstream_path):
    rows = {}
    index = upstream = None
    try:
        index = pin_watch.read_index(index_source)
        report = pin_watch.report(index, root)
        rows["litert-lm"] = dict(pinned=report["platforms"]["android"]["pinned"],
                                 new_version=report["new_version"], platforms=report["platforms"])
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
                print(f"{runtime}: pinned {row['pinned']}, {detail}")


def weekly_files(root):
    schedule = read_json(root / pin_watch.SCHEDULE)
    devices = defaultdict(set)

    def add(file, device):
        path = Path(file)
        require(not path.is_absolute() and ".." not in path.parts,
                f"invalid weekly cells path: {file}")
        require((root / path).resolve() == root / path,
                f"weekly cells path contains a symlink: {file}")
        devices[str(path)].add(device)

    add(schedule["cells"], "(all, page)")
    for key, device in schedule["devices"].items():
        if device["platform"] == "ddp":
            continue
        if device.get("cells"):
            add(device["cells"], key)
        for field in ("parts", "split", "extra_cells"):
            for entry in device.get(field, []):
                add(entry["cells"], key)
                # A Mac part's rungs partition its rows and are what a sitting runs: a twin goes
                # into the rung that holds its pinned line as well (validate_cells --check-rungs).
                for rung in entry.get("rungs", []):
                    add(rung, key)
    anchors = str(Path(schedule["anchors"]))
    return {file: sorted(devices[file]) for file in sorted(devices) if file != anchors}


def executorch_runner_field(opts, model):
    """The ops/beside-pins.json field the Mac runner checks for this line (scripts/executorch_mac.py)."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "android/bench"))
    try:
        from parsers import executorch_runner_for
    finally:
        sys.path.pop(0)
    runner = executorch_runner_for(opts.get("file") or model)
    backend = opts.get("backend", "xnnpack")
    if runner is None:
        return None, None, None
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


def twin_options(platform, runtime, model, task, opts, version, android, beside, lock):
    """(the options the line beside this one has in place of its own, None), or (None, why it gets none)."""
    if "manual" in opts or "exclude" in opts:
        return None, "manual or excluded"
    if opts.get("anchor") == "1":
        return None, "session anchor line"
    if ENDURANCE_TASK.match(task):
        return None, "endurance task"
    if "beside" in opts:
        return None, "already a beside line"
    if platform == "android":
        if runtime not in ("litert-lm", "llama.cpp"):
            return None, "the Android driver takes beside= for litert-lm and llama.cpp lines only"
        builds = android.get(runtime, {})
        pin = android.get("android_pins", {}).get(runtime)
        # the build the pinned line runs and the one the line beside it runs: the release's own, or the GPU
        # build of either release (validate_cells.beside_builds)
        base, label = pin, version
        if "engine-build" in opts:
            named = opts["engine-build"]
            if runtime == "litert-lm" and named == pin:
                return None, f"names the pinned release ({named}): this line gets the new release with the pin move"
            if not isinstance(pin, str) or named not in beside_builds(runtime, opts.get("backend"), pin):
                return None, f"runs a side build ({named})"
            base, label = named, beside_builds(runtime, opts.get("backend"), version)[-1]
        if not isinstance(pin, str) or not isinstance(builds.get(base), dict):
            return None, f"no entry for the pinned Android {runtime} build in android/engine-pins.json to compare with"
        if at_least(runtime, pin, version):
            # the lock can trail the phones' own pin; a twin would measure the pinned build again
            return None, f"Android already runs {pin} (android_pins in android/engine-pins.json)"
        entry = builds.get(label)
        if not isinstance(entry, dict):
            return None, f"no side build {label} in android/engine-pins.json"
        # android/bench/run_cell.py launches a beside line only when the build it observes is this
        # release: its files must be this entry's alone, and the entry must name this release.
        files = build_files(entry)
        if not files or entry.get("engine_version", label) != version:
            return None, f"the {label} entry in android/engine-pins.json does not identify the {version} build"
        # Every hash the pinned build's entry records (each tool a task may launch, the libraries)
        # must be there for the new build too, as a sha256 value.
        missing = sorted(set(build_files(builds[base])) - set(files))
        if missing:
            return None, f"the {label} entry in android/engine-pins.json has no {', '.join(missing)}"
        # The libraries tell releases apart (a release's launchers can be byte-identical to the last
        # one's): another entry with these libraries is the same engine, and another entry that
        # observed_engine could match on this build's files would stamp the records with its label.
        for name, other in builds.items():
            if name == label or not isinstance(other, dict):
                continue
            if "so_files" in files and other.get("so_files") == files["so_files"]:
                return None, f"side build {label} has the same files as {name}: its records would not stamp {label}"
            if stamped_as(entry, other):
                return None, (f"side build {label} holds {name}'s registered files: its records could "
                              f"stamp {name} instead of {label}")
        return {"engine-build": label, "beside": version}, None
    if platform == "mac":
        if runtime != "executorch":
            return None, ("the Mac runner takes beside= for executorch lines only; "
                          "this line gets the new release with the pin move")
        entry = beside.get("executorch", {}).get(version)
        if not isinstance(entry, dict) or entry.get("engine_version", version) != version:
            return None, f"no runners for {version} in ops/beside-pins.json"
        runner, backend, field = executorch_runner_field(opts, model)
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


def twin_of(line, options):
    """LINE with OPTIONS, each in the place of the one it replaces, else at the end."""
    for key, value in options.items():
        line, there = re.subn(rf"(?<!\S){re.escape(key)}=\S+", lambda _: f"{key}={value}", line)
        if not there:
            line += f" {key}={value}"
    return line


def phone_tables(schedule):
    """The phones' lists that take lines beside the pinned ones: the weekly table, whole and in its parts, and the
    lists of the task with forced token counts. In the others (stress, same bits, followed models, NPU, other
    runtimes) the new release comes with the pin move."""
    phones = [device for device in schedule["devices"].values() if device["platform"] == "android"]
    return {schedule["cells"], *(entry["cells"] for phone in phones for entry in phone.get("split", [])),
            *(entry["cells"] for phone in phones for entry in phone.get("extra_cells", [])
              if NATIVE_LIST.search(entry["cells"]))}


def fit_phones(root, twins, logs, given=None):
    """Which phone runs which line beside, by the time its week has: a run takes one more of them, in the order of its
    file, while it still ends in one night (LATE_START_S to spare) and the phone's week in WEEK_NIGHTS (or in the nights it takes without
    them). Each phone has its own nights, so none takes another's; PHONES is the order they are looked at and named.
    twins: {file: {line number: (the line beside, its identity)}}; the lengths are read from the job logs in LOGS, or
    are GIVEN -> {phone: what the request says of it}, {identity: [the phones that leave it out]}, {identity: [the
    phones that run it]}."""
    schedule = read_json(root / pin_watch.SCHEDULE)
    phones, left, kept = {}, defaultdict(list), defaultdict(list)
    keys = [key for key, device in schedule["devices"].items() if device["platform"] == "android"]
    for key in sorted(keys, key=lambda key: PHONES.index(key) if key in PHONES else len(PHONES)):
        want = [f"matrix|{entry['cells']}" for entry in dashboard_plan.plan_entries(schedule["devices"][key])]
        lengths = (hold_eta.history(str(logs), key, want=want) if given is None else
                   given.get(key) or hold_eta.history(os.devnull, key))
        week = hold_eta.PhoneWeek(schedule, key, lengths, root=str(root))
        before = [week.need(run) for run in week.runs]
        needs, most, runs, out = list(before), max(week.nights(before), WEEK_NIGHTS), {}, []
        cells = set()
        for n, run in enumerate(week.runs):
            rows = []
            for number, (line, cell) in sorted(twins.get(run.cells, {}).items()):
                platform, runtime, model, task, opts = parse_line(line)
                if key in (parse_exclude_on(opts["exclude-on"]) if "exclude-on" in opts else ()):
                    continue
                more = [*rows, hold_eta.launch_row(platform, runtime, model, task, opts)]
                need = week.need(run, more)
                fits = hold_eta.night_holds([need + LATE_START_S], week.room) == 1
                if fits and week.nights([*needs[:n], need, *needs[n + 1:]]) <= most:
                    rows, needs[n] = more, need
                    cells.add(cell)
                    kept[cell].append(key)
                else:
                    left[cell].append(key)
                    out.append(f"{run.tag}: {arm_of(platform, runtime, opts)} {model} {task} ("
                               + ("the run would not end in one night" if not fits else
                                  f"the week would take more than {most} nights") + ")")
            if rows:
                runs[run.tag] = [round(before[n]), round(needs[n])]
        if cells or out:
            phones[key] = dict(display=schedule["devices"][key].get("display", key), lines=len(cells), runs=runs,
                               added_s=round(sum(needs) - sum(before)), nights=[week.nights(before), week.nights(needs)],
                               of=WEEK_NIGHTS, measured=bool(lengths.get("rounds")), left_out=out)
    return phones, left, kept


def queue_twins(root, runtime, version, pinned, day, logs, lengths=None):
    require(BESIDE_TAG.fullmatch(version), f"invalid beside tag: {version}")
    devices = weekly_files(root)
    tables = phone_tables(read_json(root / pin_watch.SCHEDULE))
    android = read_optional(root / "android/engine-pins.json")
    beside = read_optional(root / "ops/beside-pins.json")
    lock = read_optional(root / "environment.lock.json")
    platforms, sources, twins = {}, {}, defaultdict(dict)

    def count(platform, reason):
        reasons = platforms[platform]["reasons"]
        reasons[reason] = reasons.get(reason, 0) + 1
    for file in devices:
        raw_lines = (root / file).read_bytes().decode("utf-8").splitlines(keepends=True)
        sources[file] = raw_lines
        lines = [raw.partition("#")[0].strip() for raw in raw_lines]
        # A line that is already in the file, whatever its option order, is not queued again.
        present = {identity(line) for line in lines if line}
        for number, (raw, line) in enumerate(zip(raw_lines, lines)):
            if line.split()[1:2] != [RUNTIMES[runtime]]:
                continue
            platform, _, model, task, opts = parse_line(line)
            stats = platforms.setdefault(platform, dict(lines=0, twins=0, already_queued=0, reasons={}))
            stats["lines"] += 1
            options, reason = twin_options(platform, runtime, model, task, opts, version, android, beside, lock)
            if options and platform == "android" and file not in tables:
                options, reason = None, "a list that gets the new release with the pin move"
            if options:
                twin = twin_of(raw.partition("#")[0].rstrip(), options)
                if identity(twin) in present:
                    reason = "already queued"
                    stats["already_queued"] += 1
                else:
                    twins[file][number] = twin, identity(twin)
            if reason:
                count(platform, reason)
    phones, left, kept = fit_phones(root, twins, logs, lengths) if tables & twins.keys() else ({}, {}, {})
    files, twinned, builds = {}, defaultdict(set), defaultdict(set)
    note = (f"# beside twins ({day}): each line with beside={version} runs the {version} release "
            "in the same set of runs as the pinned line before it (docs/dashboard-cells-v1.md, "
            f'"A newer release beside the pinned row"); the pinned line stays on {pinned}.')
    for file, found in twins.items():
        raw_lines, output, queued = sources[file], [], 0
        for number, raw in enumerate(raw_lines):
            twin, cell = found.get(number, (None, None))
            if twin is None:
                output.append(raw)
                continue
            platform, _, _, _, opts = parse_line(twin)
            if platform == "android" and not kept.get(cell):
                count(platform, "no phone has time for it in its week" if cell in left else "no phone runs the pinned line")
                output.append(raw)
                continue
            if cell in left:
                before = [opts["exclude-on"]] if "exclude-on" in opts else []       # another phone's reason stays its own
                twin = twin_of(twin, {"exclude-on": ";".join([*before, f"{','.join(sorted(set(left[cell])))}:{NO_TIME}"])})
            ending = raw[len(raw.rstrip("\r\n")):]
            separator = ending or ("\r\n" if "\r\n" in raw_lines[0] else "\n")
            if not queued:
                output.append(note + separator)
            output.extend((raw if ending else raw + separator, twin + ending))
            twinned[platform].add(file)
            for key in kept.get(cell, ()):
                builds[key].add(opts["engine-build"])
            queued += 1
            platforms[platform]["twins"] += 1
        if queued:
            (root / file).write_bytes("".join(output).encode("utf-8"))
            files[file] = queued
    for key, phone in phones.items():
        phone["builds"] = sorted(builds[key])
    return platforms, files, devices, twinned, phones


def device_steps(version, devices, twinned, phones):
    """What a person does for each device so that the beside lines can run, and when: the Android phones get their
    builds from the evening step of the weekly job (docs/dashboard-recurring-job-v1.md, section 13)."""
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
                     "\"not run tonight, nothing sent for it: side build\" and why; the file waits for a later night then. "
                     "A phone that has a folder of that name with other files in it keeps it, and the file stays out there "
                     "every night until a person removes the folder, /data/local/tmp/llmbench/engines/<build>; the next "
                     "evening sends the build. That log then says \"never written over\", or only \"its side build is there "
                     "by name\" when the model files are all there; the night's log names what differs. "
                     "A file the phone has already run this week runs there again from Monday")
    macs = sorted({device for file in twinned.get("mac", ()) for device in devices[file]
                   if device != "(all, page)"})
    if macs:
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
# Except these two: run_checks starts every step, after a failed one too, and has a time limit of its own.
APPLIED_ANYWAY = r"\s*(if: \$\{\{ !cancelled\(\) \}\}|timeout-minutes: \d+)\s*"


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


def run_checks(root, workflow, timeout, log=None, temp_parent=None, fresh_from=None):
    """Run the workflow's steps in ROOT. With fresh_from (the repository that holds ROOT's commit), each
    job runs in a new clone of that commit instead (its own files, index, config, refs and hooks), as CI
    starts every job from a fresh checkout."""
    require(timeout > 0, "step timeout must be positive")
    steps = list(workflow_steps(workflow))
    start = revision(root, "HEAD") if fresh_from else None
    passed = failed = 0
    lines, failed_steps, unfinished = [], [], []
    with tempfile.TemporaryDirectory(prefix="version-trigger-checks-", dir=temp_parent) as temp:
        temp = Path(temp).resolve()
        bin_dir = temp / "bin"
        bin_dir.mkdir()
        for name in ("python", "python3"):
            (bin_dir / name).symlink_to(Path(sys.executable).resolve())
        current, cwd = None, root
        for number, (job, step) in enumerate(steps):
            if job != current:
                current = job
                if fresh_from:
                    if cwd != root:
                        shutil.rmtree(cwd)  # one checkout at a time: each holds every raw record
                    cwd = temp / f"job-{number}"
                    git(temp, "clone", "-q", "--shared", "--no-checkout", str(fresh_from), str(cwd))
                    git(cwd, "checkout", "-q", "--detach", start)
                runner_temp = temp / f"runner-{number}"
                runner_temp.mkdir()
                step_temp = temp / f"tmp-{number}"
                step_temp.mkdir()
                env = dict(os.environ, RUNNER_TEMP=str(runner_temp), TMPDIR=str(step_temp),
                           PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
            # A job started in the background (nohup, a host queue) inherits SIGINT ignored, which bash
            # cannot undo and which fails the release tests' interrupt case; CI steps start with the default.
            with subprocess.Popen(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step],
                                  cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  start_new_session=True,
                                  preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL)) as process:
                try:
                    output, _ = process.communicate(timeout=timeout)
                    status = "PASS" if process.returncode == 0 else f"FAIL({process.returncode})"
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    output, _ = process.communicate()
                    status = "FAIL(timeout)"
            passed += status == "PASS"
            failed += status != "PASS"
            title = (step.splitlines() or [''])[0][:110]
            lines.append(f"{status} {title}")
            if status != "PASS":
                failed_steps.append(title)
                if status == "FAIL(timeout)":
                    unfinished.append(title)
                # The step's own output is indented, so none of its lines reads as a step result.
                lines.extend("    " + line[:400] for line in output.decode(errors="replace").splitlines()[-12:])
    total = passed + failed
    lines.append(f"checks: {passed} passed, {failed} failed, {total} total")
    report = "\n".join(lines) + "\n"
    print(report, end="")
    if log:
        log.write_text(report, encoding="utf-8")
    return dict(passed=passed, failed=failed, total=total, log=log.name if log else None,
                failed_steps=failed_steps, **({"unfinished": unfinished} if unfinished else {}))


def check_tree(scratch, ref, directory, folder, part):
    worktree = (directory / f"check-{part}").resolve()
    git(scratch, "worktree", "add", "-q", "--detach", str(worktree), ref)
    try:
        return run_checks(worktree, worktree / ".github/workflows/data-pipeline.yml", 1800,
                          folder / f"checks-{part}.txt", temp_parent=directory, fresh_from=scratch)
    finally:
        git(scratch, "worktree", "remove", "--force", str(worktree))


def bump_command(args, folder, request):
    """pin_bump.py as this request calls it: its release, the pin it found, its own copy of the release index."""
    return [sys.executable, "-B", str(Path(args.pin_bump).resolve()), request["version"], "--date", request["date"],
            "--from", request["pinned"], "--index", str(folder / "index.json"), *(["--dry-run"] if args.no_download else [])]


def prepare_move(args, scratch, folder, request, beside_commit):
    runtime, version = request["runtime"], request["version"]
    move = dict(patch=None, sha256=None, tree=None, reason=None, report=None)
    if runtime != "litert-lm":
        move["reason"] = f"this repository has no pin-move writer for {runtime}; the pin moves by hand (docs/OPERATIONS.md)"
        return move, None
    # it takes the lines beside the pin out again: with the pin moved they would run the pinned release twice
    rc, output = command_output(bump_command(args, folder, request), scratch)
    (folder / "pin-bump.log").write_text(output, encoding="utf-8")
    if rc:
        move["reason"] = f"pin_bump exited {rc}"
    elif args.no_download:
        move["reason"] = "dry run: archives not downloaded"
    else:
        report = scratch / "pin-bump-report.md"
        shutil.copyfile(report, folder / report.name)
        report.unlink()
        git(scratch, "add", "-A")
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
    if runtime not in ("litert-lm", "llama.cpp") or not path.exists():
        return
    data = path.read_bytes()
    before = json.loads(data)
    labels = (version,)
    if runtime == "litert-lm":
        # by the function that enters them when the pin moves
        labels = (version, f"{version}-pregpu")
        request["record_rc"], output = command_output([*bump_command(args, folder, request), "--beside"], scratch)
        (folder / "pin-record.log").write_text(output, encoding="utf-8")
        after = read_json(path)
    else:
        after = json.loads(data)
        if version in after[runtime]:
            request["android_build"] = f"entered in {PINS} before"
        elif args.no_download:
            request["android_build"] = "dry run: its archive was not downloaded"
        else:
            name = f"llama-{version}-bin-android-arm64.tar.gz"
            sha256 = (release_of(request).get("archives") or {}).get(name, {}).get("sha256")
            require(sha256, f"the upstream file names no SHA-256 for {name}: a build is entered only when its archive was compared")
            place = directory / "llama"
            place.mkdir()
            side_build_fetch.fetch_llama(place, version, sha256=sha256)
            after[runtime][version] = read_json(place / "pins.json")[runtime][version]
            shutil.rmtree(place)
            request["android_build"] = f"{name}, fetched from the project's release page, SHA-256 {sha256} as GitHub states it"
    # an entry that is there already holds the same files (pin_bump compares them): what it says of them stays as it is
    after[runtime].update({label: before[runtime][label] for label in labels if label in before[runtime]})
    if runtime == "litert-lm":
        request["no_ndk_build"] = [f"{tool} of {label}" for label in labels if label in after[runtime]
                                   for tool in pin_bump.without_ndk_build(after[runtime][label])]
    added = after[runtime].keys() - before[runtime].keys()
    rest = {**after, runtime: {label: entry for label, entry in after[runtime].items() if label not in added}}
    require(added <= set(labels) and rest == before, f"{PINS}: more would change than the added builds of {runtime} {version}")
    path.write_bytes(pin_bump.json_edit(after, data) if added else data)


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


def summary(folder, request, destination):
    runtime, version, pinned = (request[key] for key in ("runtime", "version", "pinned"))
    name = release_of(request).get("release")
    lines = [f"# {runtime} {version}", "", f"Found {version}{f' ({name})' if name else ''}, newer than the pinned {pinned}."]
    if request.get("android_build"):
        lines.append(f"Its Android build: {request['android_build']}.")
    if request.get("no_ndk_build"):
        lines.append(f"{PINS} has no NDK build number for {', '.join(request['no_ndk_build'])}: what compares two releases "
                     "by how they were built cannot place them.")
    if request["litert_platforms"]:
        lines.append("Release platforms: " + ", ".join(request["litert_platforms"]) + ".")
    beside = request["beside"]
    lines.extend(["", f"Queued {beside['twins']} beside twins."])
    for file, count in beside["files"].items():
        lines.append(f"- {file}: {count} twins ({', '.join(beside['devices'][file])})")
    for platform, stats in request["platforms"].items():
        lines.append(f"- {platform}: {stats['lines']} lines, {stats['twins']} twins, {stats['already_queued']} already queued")
        for reason, count in stats["reasons"].items():
            lines.append(f"  - {reason}: {count}")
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
            lines.append(f"Checks for {part}: {result['passed']} passed, {result['failed']} failed, {result['total']} total.")
            lines.extend("- " + line for line in (folder / result["log"]).read_text().splitlines()
                         if line.startswith("FAIL("))
            if "new_failures" in result:
                lines.append(f"  Failing here but passing on the base: {len(result['new_failures'])}"
                             + "".join(f"\n  - {step}" for step in result["new_failures"]))
        else:
            lines.append(f"Checks for {part}: {result or 'no patch'}.")
    target = shlex.quote(str(destination))
    lines.extend(["", "Nothing here has run on a device or been pushed.",
                  f"A person says go with: ./bench version-trigger approve {target} --by NAME.",
                  f"Then: ./bench version-trigger apply {target} --checkout DIR --part beside (now), "
                  "and --part move (at the rollout date)."])
    (folder / "SUMMARY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def prepare_request(args, root, base, runtime, row, index, upstream, folder, destination, directory):
    """Write the request into FOLDER -> None; or, when there is nothing to ask a person for (no line to run beside the pin and
    no pin to move), why. A build that could not be had raises: no request then, and the next run tries again."""
    scratch = (directory / "checkout").resolve()
    git(root, "clone", "-q", "--shared", "--no-checkout", str(root), str(scratch))
    git(scratch, "checkout", "-q", "--detach", base)
    version, pinned = row["new_version"], row["pinned"]
    request = dict(schema=1, runtime=runtime, version=version, pinned=pinned, base=base, date=args.date,
                   index_sha256=None, upstream=upstream, litert_platforms=row.get("platforms"),
                   state="waiting for a person's word", word="WORD.json")
    if runtime == "litert-lm":
        write_json(folder / "index.json", index)
        request["index_sha256"] = digest(folder / "index.json")
    record_builds(args, scratch, folder, request, directory)
    platforms, files, devices, twinned, phones = queue_twins(
        scratch, runtime, version, pinned, args.date, root / "logs/dashboard-job",
        read_json(args.lengths) if args.lengths else None)
    beside = dict(patch=None, sha256=None, twins=sum(files.values()), files=files, devices=devices,
                  tree=None, validator=dict(rc=None, output=""), phones=phones,
                  device_steps=device_steps(version, devices, twinned, phones))
    beside_commit = base
    if not files:
        if request.get("record_rc"):
            said = (folder / "pin-record.log").read_text(encoding="utf-8").strip().splitlines()
            raise ValueError(f"its Android builds were not recorded: pin_bump exited {request['record_rc']}: "
                             + (said[-1] if said else "nothing said"))
        git(scratch, "checkout", "-q", "--", ".")    # no line runs the builds that were recorded
    else:
        rc, output = command_output([sys.executable, "-B", "scripts/validate_cells.py", *files], scratch)
        beside["validator"] = dict(rc=rc, output=output)
        git(scratch, "add", "--", "android/engine-pins.json", *files)
        beside_commit = commit(scratch, f"Queue {runtime} {version} beside twins")
        beside.update(patch="beside.patch", tree=revision(scratch, f"{beside_commit}^{{tree}}"),
                      sha256=save_patch(scratch, folder, "beside.patch", base, beside_commit))
    request.update(platforms=platforms, beside=beside)
    request["move"], move_commit = prepare_move(args, scratch, folder, request, beside_commit)
    if not files and not move_commit:
        return nothing_to_run(runtime, platforms)
    if args.no_checks:
        request["checks"] = dict(base="skipped", beside="skipped", move="skipped")
    else:
        # The base tree's own result tells which failures the patches bring and which were there before.
        checks = request["checks"] = dict(base=check_tree(scratch, base, directory, folder, "base"),
                                          beside=None, move=None)
        if beside_commit != base:
            checks["beside"] = check_tree(scratch, beside_commit, directory, folder, "beside")
        if move_commit:
            checks["move"] = check_tree(scratch, move_commit, directory, folder, "move")
        for part in ("beside", "move"):
            if checks[part]:
                before = set(checks["base"]["failed_steps"])
                checks[part]["new_failures"] = [step for step in checks[part]["failed_steps"] if step not in before]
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


def run_requests(args, root, base, work, rows, index, upstream):
    """-> how many newer releases got a request, have nothing to run, and failed. One that fails costs the others nothing."""
    candidates = {runtime: row for runtime, row in rows.items()
                  if row.get("new_version") and (not args.only or args.only == runtime)}
    if not candidates:
        return 0, 0, 0
    out = outside(root, args.out)
    written = idle = failed = 0
    for runtime, row in candidates.items():
        destination = outside(root, out / f"{runtime}-{row['new_version']}")
        if destination.exists() and any(destination.iterdir()):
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
                nothing = prepare_request(args, root, base, runtime, row, index, upstream, folder, destination, directory)
                if not nothing:
                    folder.rename(destination)
            if nothing:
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
    """What in the checks speaks against applying PART: each check that fails with it and passed without it, each that did not
    finish, and checks that are missing. A check that fails on main too is main's own trouble, and stands in SUMMARY.md."""
    before, checks = request["checks"].get("base"), request["checks"].get(part)
    if checks == "skipped":
        return []       # a request made with --no-checks: apply says so
    if not isinstance(before, dict) or not isinstance(checks, dict) or not checks["total"]:
        return [f"no check of the {part} part ran"]
    said = [f"fails only with it: {step}" for step in (Counter(checks["failed_steps"]) - Counter(before["failed_steps"])).elements()]
    said += [f"did not finish: {step}" for step in checks.get("unfinished", [])]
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
    runner.add_argument("--only", choices=RUNTIMES)
    runner.add_argument("--pin-bump", type=Path, default=ROOT / "scripts/pin_bump.py")
    runner.add_argument("--lengths", type=Path, metavar="JSON",
                        help="{phone: `hold_eta.py history <phone> --json`} in place of the job logs under the "
                             "checkout's logs/dashboard-job, for a computer that has none")
    checker = sub.add_parser("checks", help="run the data pipeline workflow steps in a checkout; every job "
                             "shares it (run gives each job a fresh checkout of its own trees)")
    checker.add_argument("checkout", type=Path)
    checker.add_argument("--workflow", type=Path)
    checker.add_argument("--log", type=Path)
    checker.add_argument("--step-timeout", type=float, default=1800)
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
            return 2 if errors else 10 if any(row.get("new_version") for row in rows.values()) else 0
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
                                args.step_timeout, args.log.resolve() if args.log else None)
            return int(result["failed"] > 0)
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

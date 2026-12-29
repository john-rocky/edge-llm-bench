"""Records of a DDP session (android/ddp/run_ddp.py): one result.v1 JSON per run (two per run
for a context-prompt cell, iteration 1 cold and 2 warm), built from what the job pulled
(<campaign>/ddp/<session>/<job>/<execution>/artifacts/data/local/tmp/llmbench/ddp-out/, written
by android/ddp/ddp_cell.sh) and the session report, with the keys and rules of
android/bench/run_cell.py main's extended record (run_cell 1405-1563), plus:
  conditions.ddp  the session / job / execution ids and times, the catalog id and schedule key,
                  the unit's ro.build.fingerprint / serialSha256 / ro.product.device, the job's
                  executionTimeout, the execution's resultType, the run's index in the cell;
                  paired cells additionally carry pair (label) and pairSide (a or b), rows in turns turns
                  (label), turnsRow (a, b, c ...), turnsLeg (the launch's place in the job) and afterRow (the row that ran right
                  before it); a pair in turns has pair and pairSide too. On a phone whose clock a lab holds down, a launch on the CPU
                  has clockWaitSeconds and clockBack: how long it waited for the clock, and whether that was back
  conditions.engineCache  what the engine's caches did in the run, read from its raw log (D13):
                  xnnpackWeightCache built / loaded / absent, gpuCache loaded / not-loaded / absent
  device.ddp      catalog id, fingerprint, serialSha256 (scripts/build_summary.py: the device column)
  conditions.engineBuild  a LiteRT-LM build whose name engineVersion does not carry
                  (litert_build_name: v0.19.0-pregpu stamps v0.19.0)
  conditions.backendRegistered, backendOffReason  run_cell's check for those builds and for
                  CPU side builds even when the tag equals engineVersion
  conditions.gpuAccelerator, gpuAcceleratorLine  a LiteRT-LM GPU run's accelerator, prebuilt-dynamic /
                  static-source / unknown, and the engine's line it was read from
                  (parsers.litert_gpu_accelerator, as run_cell)
  provenance      ddpSessionDir, wrapper, wrapperSha256 (+ ddpMissing: what the unit did not give)
A value the unit did not report stays null with its reason in provenance.ddpMissing — never
estimated. The witness is the shas the wrapper read on the unit (provenance.txt) against
android/engine-pins.json: the launched tool's field and every so_files entry. The record id and
conditions.launchID are uuid5s of the session / job / execution / [pair side /] run (/ iteration),
so records
rebuilt from the same pulled output (run_ddp.py --records-only) carry the same ids and file names
(D13; build_summary drops a repeated id).
"""
import datetime
import hashlib
import json
import os
import re
import shutil
import statistics
import string
import sys
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "android", "bench"))
import gpu_memory  # noqa: E402
import parsers  # noqa: E402
import run_cell  # noqa: E402
import scrub  # noqa: E402
import turns  # noqa: E402
import which_unit  # noqa: E402
from bench_common import JAPANESE_TASK, TEXT_KINDS, build_day, plain_arm  # noqa: E402
from device_probe import THERMAL_NAMES  # noqa: E402

HARNESS = "android/ddp/run_ddp.py"
WRAPPER_REL = "android/ddp/ddp_cell.sh"
HARNESS_STAMP = run_cell.HARNESS_STAMP + "+ddp-route-c"
OUTPUT_DIR = f"{run_cell.DEV_DIR}/ddp-out"
PROPS = ("ro.product.model", "ro.product.device", "ro.build.fingerprint", "ro.serialnoSha256",
         "ro.build.version.release", "ro.build.version.security_patch", "ro.soc.model")
# D13: the cache lines of a LiteRT-LM raw log. A CPU run after the first may rebuild the XNNPACK weight
# cache (its file name carries the pushed model's mtime second, which can differ by one between two
# processes), so firstEver (run 1, D10) does not say it
XNNPACK_BUILT = "weight cache build for"
XNNPACK_LOADED = "weight cache loaded from"
GPU_LOADED = "Initialized InferenceContext from serialized data"


def read(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def system_build(fingerprint):
    """{"systemBuild": "<build id>/<incremental>"} out of a unit's ro.build.fingerprint (brand/product/device:version/id/incremental:
    type/keys), as device_probe.device_info names it on an attached phone; {} for a line of another form."""
    m = re.fullmatch(r"[^:]+:[^/:]+/([^/:]+/[^/:]+):[^:]+", fingerprint or "")
    return {"systemBuild": m[1]} if m else {}


def parse_provenance(text, paths=None):
    """ddp_cell.sh's provenance.txt -> {"props": {getprop name: value}, "args": [argv],
    "sha": {device path: sha256}}."""
    props, args, shas = {}, [], {}
    # Older wrappers let sha256sum's errors interrupt a line, even inside a digest or a path. Take out the error with its own
    # newline. An ordinary line break never joins two fragments, and a line put together again counts only for one of `paths`.
    header, marker, sums = text.partition("sha256:\n")
    if not marker:
        header, sums = "", text
    whole = set(sums.splitlines())
    sums = re.sub(r"sha256sum: [^\r\n]+: [^\r\n]+\r?\n", "", sums)
    for line in (header + marker + sums).splitlines():
        if line.startswith("arg: "):
            args.append(line[len("arg: "):])
            continue
        parts = line.split()
        if len(parts) == 2 and run_cell.is_sha256(parts[0]) and (line in whole or paths is None or parts[1] in paths):
            shas[parts[1]] = parts[0]
            continue
        name, sep, value = line.partition(": ")
        if name == "ro.serialno" and value.strip():  # a pull not yet through scrub.hash_serials
            name, value = "ro.serialnoSha256", scrub.serial_sha256(value.strip())
        if sep and name in PROPS:
            props[name] = value.strip()
    return {"props": props, "args": args, "sha": shas}


# two programs of one run with less than AT_ONCE_S seconds between them are one launch (one_start)
AT_ONCE_S, SECOND_LOWER = 5, 15


def parse_state(text):
    """run<i>.state -> {"gate": {key: value}, "start": {...}, "end": {...}}; each phase holds epoch,
    ns, thermal, wakefulness, stay_on and the raw dumpsys battery text."""
    out = {"gate": {}, "start": {}, "end": {}}
    block = None
    for line in text.splitlines():
        if block is not None:
            if line == f"{block}_battery_end":
                block = None
            else:
                out[block]["battery"] = out[block].get("battery", "") + line + "\n"
            continue
        m = re.match(r"^(start|end)_battery_begin$", line)
        if m:
            block = m.group(1)
            out[block]["battery"] = ""
            continue
        key, sep, value = line.partition("=")
        if not sep:
            continue
        phase, _, name = key.partition("_")
        if phase in ("start", "end") and name:
            out[phase][name] = value
        else:
            out["gate"][key] = value
    return out


def battery(text):
    """device_probe.battery's reading of a stored dumpsys battery text; None fields without one."""
    if not text or not text.strip():
        return {"batteryLevel": None, "batteryState": None, "rawStatus": None, "temperatureC": None}
    level = re.search(r"level: (\d+)", text)
    status = re.search(r"status: (\d+)", text)
    plugged = re.search(r"(AC|USB|Wireless) powered: true", text)
    temperature = re.search(r"temperature:\s*(-?\d+)", text)
    return {"batteryLevel": int(level.group(1)) / 100 if level else None,
            "batteryState": "charging" if plugged else "unplugged",
            "rawStatus": int(status.group(1)) if status else None,
            "temperatureC": int(temperature.group(1)) / 10 if temperature else None}


def thermal(line):
    """device_probe.thermal_status's reading of a stored `Thermal Status:` line."""
    m = re.search(r"Thermal Status: (\d+)", line or "")
    raw = int(m.group(1)) if m else None
    return raw, THERMAL_NAMES.get(raw, f"unknown({raw})")


def screen(wake_line, stay_on):
    """device_probe.screen_conditions' form, from the wrapper's reads before the run."""
    m = re.search(r"mWakefulness=(\w+)", wake_line or "")
    if not m:
        value = "unknown (no mWakefulness line in dumpsys power)"
    else:
        value = "on-usb" if m.group(1) == "Awake" else f"off-usb (mWakefulness={m.group(1)})"
    return {"screen": value, "screenSource": "measured",
            "stayOnWhilePluggedIn": (stay_on or "").strip() or None}


def epoch(phase):
    """(seconds since the epoch as a float, its source) of a state phase: date +%s%N when the
    unit printed it, else date +%s."""
    ns = phase.get("ns", "")
    if ns.isdigit() and len(ns) >= 16:
        return int(ns) / 1e9, "ns"
    s = phase.get("epoch", "")
    return (float(s), "s") if s.isdigit() else (None, None)


def witness(binname, shas, pins, engine_dir=None):
    """run_cell.observed_engine's rule on the shas the wrapper read on the unit: the pins tag whose
    entry holds the launched tool's sha in its field (run_cell.pin_key) and, beside it on the
    unit, every so_files entry of that tag; else 'unknown (…)' in observed_engine's wording."""
    if binname.split("/")[0].startswith("executorch-"):
        build_dir, runner = binname.split("/", 1)
        backend = next((b for b in run_cell.EXECUTORCH_BACKENDS if build_dir.endswith("-" + b)), "")
        field = f"{runner}_{backend}_sha256" if backend else f"{runner}_sha256"
        sha = shas.get(f"{run_cell.DEV_DIR}/{binname}")
        if sha is None:
            return f"unknown (on-device {binname} sha not in provenance.txt)", None
        for tag, entry in pins.get("executorch", {}).items():
            if entry.get(field) == sha:
                return tag, sha
        return f"unknown (on-device {binname} sha unmatched in android/engine-pins.json)", sha
    engine, field = run_cell.pin_key(binname)
    dev_path = (run_cell.side_path(engine_dir, run_cell.SIDE_DIRS[engine][0], binname)
                if engine_dir else f"{run_cell.DEV_DIR}/{binname}")
    sha = shas.get(dev_path)
    if sha is None:
        return f"unknown (on-device {binname} sha not in provenance.txt)", None
    misses = []
    for tag, entry in pins.get(engine, {}).items():
        if entry.get(field) == sha:
            libs = entry.get("so_files") or {}
            bad = [name for name in sorted(libs)
                   if shas.get(run_cell.side_path(engine_dir, run_cell.SIDE_DIRS[engine][1], name)
                               if engine_dir else f"{run_cell.DEV_DIR}/{name}") != libs[name]]
            if not bad:
                return pins[engine][tag].get("engine_version", tag), sha
            misses.append(f"on-device {tag} {binname} with lib {', '.join(bad)}")
    if misses:
        return f"unknown ({'; '.join(misses)} unmatched in android/engine-pins.json)", sha
    return f"unknown (on-device {binname} sha unmatched in android/engine-pins.json)", sha


def litert_build_name(job, engine_artifact, pins):
    """conditions.engineBuild of a LiteRT-LM job, or None: the job's build (engineTag, the plan's
    --engine-build or a row's engine-build=) when its pins entry stamps another tag's engine_version
    (v0.19.0-pregpu stamps engineVersion v0.19.0, so without this the record names no build) and
    the witness saw that entry's tool (engine_artifact is its litert_lm_main or advanced_main sha).
    A tag that is its own engineVersion (a flat pin, a main-<sha> label) gives None, so records of
    every older campaign come out the same from run_ddp.py --records-only."""
    if job.get("runtime", "litert-lm") != "litert-lm":
        return None
    tag = job.get("engineTag")
    entry = pins.get("litert-lm", {}).get(tag) or {}
    tool_sha = entry.get(run_cell.pin_key(job["binname"])[1])
    if tool_sha and engine_artifact == tool_sha and entry.get("engine_version", tag) != tag:
        return tag
    return None


def engine_cache(console, backend, log_name):
    """conditions.engineCache of one run from its raw log -> (value, ddpMissing reason or None).
    xnnpackWeightCache: "built" (a 'weight cache build for' line), "loaded" ('weight cache loaded from'
    and no build), "absent" (neither; on a CPU run its reason goes to provenance.ddpMissing). gpuCache:
    on a GPU run "loaded" (an 'Initialized InferenceContext from serialized data' line) or
    "not-loaded", on a CPU run "absent"."""
    if XNNPACK_BUILT in console:
        xnnpack = "built"
    elif XNNPACK_LOADED in console:
        xnnpack = "loaded"
    else:
        xnnpack = "absent"
    gpu = ("loaded" if GPU_LOADED in console else "not-loaded") if backend == "gpu" else "absent"
    missing = None
    if xnnpack == "absent" and backend != "gpu":
        missing = (f"conditions.engineCache.xnnpackWeightCache: {log_name} has neither '{XNNPACK_BUILT}' "
                   f"nor '{XNNPACK_LOADED}'")
    return {"xnnpackWeightCache": xnnpack, "gpuCache": gpu}, missing


def one_start(run, launches):
    """(run_cell.two_launch_run's reads, flags) for two programs of one run that follow each other at once, as the prompt and the reply do
    inside one program: the clock, the heat and the waits at the start are those of the first. What the second one found stays in
    conditions.launches; a flag says when its clock ceiling stood more than SECOND_LOWER percent below the first one's."""
    first, second = (launch["cpuCond"].get("cpuMaxFreqMHz", {}) for launch in launches)
    freq = {name: {**value, **({"start": first[name]["start"]} if "start" in first.get(name, {}) else {})}
            for name, value in run["cpuCond"].get("cpuMaxFreqMHz", {}).items()}
    mine = run_cell.cpu_set(run["cpuCond"].get("cpusAllowedList") or "")
    lower = max((round(100 * (1 - second[name]["start"] / value["start"]), 1) for name, value in first.items()
                 if value.get("start") and second.get(name, {}).get("start")
                 and (not mine or not value.get("cpus") or run_cell.cpu_set(value["cpus"]) & mine)), default=0)
    flags = [f"second-program-clock-{lower:.0f}-percent-lower"] if lower > SECOND_LOWER else []
    return {**run, "thermal": launches[0]["thermal"], "startCapped": launches[0]["startCapped"],
            "cpuCond": {**run["cpuCond"], **({"cpuMaxFreqMHz": freq} if freq else {})}}, flags


def ran_before(gate):
    """What the wrapper says of the time right before a launch in turns: the row that ran then, and the wait for the clock of a phone that
    a lab holds down (--clock_wait): how long, and whether every ceiling was back."""
    return {**({"afterRow": gate["after"] or None} if "after" in gate else {}),
            **({"clockWaitSeconds": int(gate["clock_waited_s"]), "clockBack": gate.get("clock_back") == "1"} if gate.get("clock_waited_s") else {})}


def record_uuid(meta, run, iteration=None):
    """D13: a record's id (with its iteration) or its launch's launchID (without), a uuid5 of
    edge-llm-bench/ddp/<session>/<job>/<execution>/run<i>[/iter<k>]; an execution the report names
    without a job or execution id is named by its pulled directory instead. For pairs, the cell
    side is inserted before run<i> to keep the two sets of IDs distinct."""
    ids = (meta.get("sessionId"), meta.get("jobId"), meta.get("executionId"))
    where = "/".join(ids) if all(ids) else meta["ddpSessionDir"]
    if meta.get("side"):
        where += "/" + meta["side"]
    name = f"edge-llm-bench/ddp/{where}/run{run}" + (f"/iter{iteration}" if iteration else "")
    return str(uuid.uuid5(uuid.NAMESPACE_URL, name))


def _parse_exit(console):
    exit_code = 1
    for line in console.splitlines():
        if line.startswith("EXIT_CODE="):
            try:
                exit_code = int(line.split("=", 1)[1])
            except ValueError:
                pass
    return exit_code


def records_for_execution(job, exec_dir, out_dir, meta):
    """Write the records of one execution of one job. -> ([(record path or None, clean)], notes)."""
    written, notes = [], []
    if "cells" in job:      # a pair, or rows in turns: each has its folder of run files
        pairs = [cell["cell"]["opts"].get("pair") for cell in job["cells"]] if job.get("turns") else []
        for i, (side, cell) in enumerate(zip(string.ascii_lowercase, job["cells"])):
            two = {"pair": pairs[i], "pairSide": "ab"[pairs[:i].count(pairs[i])]} if pairs and pairs[i] else {}
            w, n = records_for_execution({k: v for k, v in cell.items() if k != "cells"}, exec_dir, out_dir,
                                         {**meta, "pairLabel": job.get("pair"), "turnsLabel": job.get("turns"), "pairInTurns": two,
                                          "side": side, "pairLaunchOrder": job.get("pairLaunchOrder")})
            written += w
            notes += n
        return written, notes
    where = f"{job['cellId']} ({meta['jobDisplayName']}, execution {meta['executionId']})"
    ddp_out = os.path.join(exec_dir, "artifacts", OUTPUT_DIR.lstrip("/"))
    prov_path = os.path.join(ddp_out, "provenance.txt")
    if not os.path.isfile(prov_path):
        notes.append(f"{where}: no provenance.txt pulled (result {meta['resultType']}) — no record")
        return [(None, False)] * job["runs"], notes
    paths = {job["modelDevice"]}
    for pushed in job.get("push", []):
        paths.add(pushed["device"])
        paths.update(member["device"] for member in pushed.get("files", []))
    prov = parse_provenance(read(prov_path), paths)
    if meta.get("side"):
        ddp_out = os.path.join(ddp_out, meta["side"])
    missing = []
    props = {}
    for name in PROPS:
        props[name] = prov["props"].get(name) or None
        if props[name] is None:
            missing.append(f"{name}: empty in provenance.txt")
    runtime = job.get("runtime", "litert-lm")
    engine_build = job.get("engineBuild")
    # an executorch build label names its runner dirs (in job["binname"]), not a side build dir
    engine_dir = (f"{run_cell.ENGINES_DIR}/{engine_build}"
                  if engine_build and runtime != "executorch" else None)
    pins = run_cell.load_pins()
    engine_version, engine_artifact = witness(job["binname"], prov["sha"], pins, engine_dir)
    litert_build = litert_build_name(job, engine_artifact, pins)
    phone_unit = which_unit.of_digest(props.get("ro.serialnoSha256"))
    entry = pins.get(runtime, {}).get(job.get("engineTag")) or {}
    if entry.get("engine_version", job.get("engineTag")) != engine_version:
        entry = pins.get(runtime, {}).get(engine_version, {})
    day = build_day(engine_version, entry.get("built"))
    model_sha = prov["sha"].get(job["modelDevice"])
    if model_sha is None:
        missing.append(f"model.sha256: no provenance.txt line for {job['modelDevice']}")
    # model.bytes as on an attached phone (run_cell: the byte count when the hash was read on the
    # phone): the pushed file's size, only when its hash is the one the phone read
    pushed = next((p for p in job.get("push", []) if p.get("kind") == "model"
                   and p.get("device") == job["modelDevice"]), None)
    model_bytes = (pushed["bytes"] if pushed and model_sha and pushed.get("sha256") == model_sha
                   and isinstance(pushed.get("bytes"), int) else None)
    dev = {"modelIdentifier": props["ro.product.model"], "systemName": "Android",
           "systemVersion": props["ro.build.version.release"],
           "securityPatch": props["ro.build.version.security_patch"], **system_build(props["ro.build.fingerprint"]),
           "soc": props["ro.soc.model"], "product": props["ro.product.device"]}
    ddp_device = {"deviceId": job["deviceId"], "buildFingerprint": props["ro.build.fingerprint"],
                  "serialSha256": props["ro.serialnoSha256"]}
    paired = job["paired"]
    two_pass = bool(job.get("twoPass"))  # same-state-rule; a plan saved before it has no such key
    budget = job["maxTokens"] or job["budget"]
    sampler, cmd, binname = job["sampler"], job["command"], job["binname"]
    model_dev = job["modelDevice"]
    stem = job["stem"]
    native = (tuple(int(n) for n in job["task"][len("native-benchmark-"):].split("x"))
              if job["task"].startswith("native-benchmark-") else None)
    # Saved plain-main plans lack the single-turn output marker.
    litert_chat = runtime == "litert-lm" and binname == "litert_lm_advanced_main" and not (paired or native)
    warm = job.get("regime") == "warm" and bool(native)
    two_launch = bool(job.get("twoLaunch")) or (
        runtime == "llama.cpp" and bool(native)
        and os.path.isfile(os.path.join(ddp_out, "run1_p1.log"))
    )
    elapsed_scope = "whole-launch"
    if two_launch:
        elapsed_scope = ("both-launches-and-intervening-pair-launch-and-cooldowns" if meta.get("pairLaunchOrder")
                         else "both-launches-and-the-cooldown-between")
    phase_cmds = ([("prefill", cmd), ("decode", job.get("command2") or cmd)]
                  if two_launch else [(None, cmd)])
    shown_cmd = " ; ".join(f"{job['env']} {c}" for _, c in phase_cmds)
    shown_bare = " ; ".join(c for _, c in phase_cmds)
    et = None
    if runtime == "executorch":
        et = (parsers.executorch_listed(job["listed"], job["file"], job["task"], job.get("recipe")) if job.get("listed") else
              parsers.executorch_inputs(run_cell.EXECUTORCH_MODEL_DIR, job["file"], job["task"], job.get("recipe"), ROOT))
    prompt_text = None
    if engine_dir and not job["task"].startswith("native-benchmark-"):
        with open(os.path.join(ROOT, "prompts", "text", f"{job['task']}.txt"), encoding="utf-8") as fh:
            prompt_text = fh.read()
    # D10: every job starts on a clean unit; as on the attached-phone route, every run until the first
    # clean exit is (or may be finishing) the cache build (litert-lm, or llama.cpp GPU side build)
    cache_built = not turns.first_builds(job)
    for i in range(1, job["runs"] + 1):
        run_missing = list(missing)
        launches, second_flags = [], []
        if two_launch:
            p1_log = os.path.join(ddp_out, f"run{i}_p1.log")
            p2_log = os.path.join(ddp_out, f"run{i}_p2.log")
            if not (os.path.isfile(p1_log) and os.path.isfile(p2_log)):
                skipped = os.path.join(ddp_out, f"run{i}.skipped")
                why = read(skipped).strip() if os.path.isfile(skipped) else "no two-launch run logs pulled"
                notes.append(f"{where} run {i}: {why} — no record")
                written.append((None, False))
                continue
            for phase, suffix, phase_cmd in (("prefill", f"run{i}_p1", phase_cmds[0][1]),
                                             ("decode", f"run{i}_p2", phase_cmds[1][1])):
                p_console = read(os.path.join(ddp_out, f"{suffix}.log"))
                p_state_path = os.path.join(ddp_out, f"{suffix}.state")
                p_st = parse_state(read(p_state_path) if os.path.isfile(p_state_path) else "")
                p_raw, p_thermal_name = thermal(p_st["start"].get("thermal"))
                p_end_status, p_end_name = thermal(p_st["end"].get("thermal"))
                p_batt, p_end_batt = battery(p_st["start"].get("battery")), battery(p_st["end"].get("battery"))
                p_scr = screen(p_st["start"].get("wakefulness"), p_st["start"].get("stay_on"))
                p_start, p_unit = epoch(p_st["start"])
                p_end, _ = epoch(p_st["end"])
                p_elapsed = round(p_end - p_start, 1) if p_start is not None and p_end is not None and p_unit else None
                p_cpu_cond, p_cpu_capped = run_cell.cpu_conditions(p_console, job["mask"])
                launches.append({
                    "phase": phase, "command": phase_cmd, "pauseBefore": 0.0,
                    "startCapped": p_st["gate"].get("cpucap_timed_out") == "1",
                    "gateTimedOut": p_st["gate"].get("thermal_gate_timed_out") == "1",
                    "leg": p_st["gate"].get("leg"), "rest": p_st["gate"].get("rest_before_s"), "gate": p_st["gate"],
                    "thermal": (p_raw, p_thermal_name), "endThermal": (p_end_status, p_end_name),
                    "battery": p_batt, "endBattery": p_end_batt, "screen": p_scr,
                    "started": p_start, "ended": p_end, "elapsed": p_elapsed,
                    "console": p_console, "exitCode": _parse_exit(p_console),
                    "cpuCond": p_cpu_cond, "cpuCapped": p_cpu_capped,
                })
            if launches[0]["ended"] is not None and launches[1]["started"] is not None:
                launches[1]["pauseBefore"] = max(0.0, launches[1]["started"] - launches[0]["ended"])
            t_start = launches[0]["started"]
            if t_start is None:
                if not meta.get("executionStartTime"):
                    notes.append(f"{where} run {i}: no start time in run{i}_p1.state nor in the report — no record")
                    written.append((None, False))
                    continue
                run_missing.append(f"run {i} start time: not in run{i}_p1.state; the execution's startTime stands in")
                t_start = datetime.datetime.fromisoformat(meta["executionStartTime"].replace("Z", "+00:00")).timestamp()
            have_times = (launches[0]["started"] is not None and launches[1]["started"] is not None
                          and launches[1]["elapsed"] is not None)
            run_launches = [dict(l, started=(l["started"] if l["started"] is not None else t_start),
                                 elapsed=(l["elapsed"] if l["elapsed"] is not None else 0.0)) for l in launches]
            run = run_cell.two_launch_run(run_launches)
            at_once = have_times and run_launches[1]["pauseBefore"] < AT_ONCE_S
            if at_once:
                run, second_flags = one_start(run, run_launches)
            console, exit_code, rss_mb = run["console"], run["exitCode"], run["rssMB"]
            elapsed = round(run["elapsed"], 1) if have_times else None
            if elapsed is None:
                run_missing.append(f"elapsedSeconds: run{i}_p1/p2.state missing start / end epoch")
            raw_status, thermal_name = run["thermal"]
            end_status, end_name = launches[-1]["endThermal"]
            batt, end_batt = launches[0]["battery"], launches[-1]["endBattery"]
            if batt["batteryLevel"] is None:
                run_missing.append(f"battery: no dumpsys battery level before run {i}")
            scr = launches[0]["screen"]
            cpu_cond, cpu_capped = run["cpuCond"], run["cpuCapped"]
            start_capped = run["startCapped"]
            gate_timed_out = any(l["gateTimedOut"] for l in (launches[:1] if at_once else launches))
            leg, rested, gate = launches[0]["leg"], launches[0]["rest"], launches[0]["gate"]
            log_path = os.path.join(ddp_out, f"run{i}.log")
        else:
            log_path = os.path.join(ddp_out, f"run{i}.log")
            if not os.path.isfile(log_path):
                skipped = os.path.join(ddp_out, f"run{i}.skipped")
                why = read(skipped).strip() if os.path.isfile(skipped) else "no run log pulled"
                notes.append(f"{where} run {i}: {why} — no record")
                written.append((None, False))
                continue
            console = read(log_path)
            state_path = os.path.join(ddp_out, f"run{i}.state")
            st = parse_state(read(state_path) if os.path.isfile(state_path) else "")
            raw_status, thermal_name = thermal(st["start"].get("thermal"))
            end_status, end_name = thermal(st["end"].get("thermal"))
            batt, end_batt = battery(st["start"].get("battery")), battery(st["end"].get("battery"))
            if batt["batteryLevel"] is None:
                run_missing.append(f"battery: no dumpsys battery level before run {i}")
            scr = screen(st["start"].get("wakefulness"), st["start"].get("stay_on"))
            t_start, unit = epoch(st["start"])
            t_end, _ = epoch(st["end"])
            if t_start is None:
                if not meta.get("executionStartTime"):
                    notes.append(f"{where} run {i}: no start time in run{i}.state nor in the report — no record")
                    written.append((None, False))
                    continue
                run_missing.append(f"run {i} start time: not in run{i}.state; the execution's startTime stands in")
                t_start = datetime.datetime.fromisoformat(meta["executionStartTime"].replace("Z", "+00:00")).timestamp()
            elapsed = round(t_end - t_start, 1) if t_end is not None and unit else None
            if elapsed is None:
                run_missing.append(f"elapsedSeconds: run{i}.state has no start / end epoch")
            rss_kb = [int(x) for x in (line.split()[1] for line in console.splitlines() if line.startswith("VmRSS"))]
            rss_mb = statistics.median(rss_kb) / 1024 if rss_kb else None
            exit_code = _parse_exit(console)
            cpu_cond, cpu_capped = run_cell.cpu_conditions(console, job["mask"])
            start_capped = st["gate"].get("cpucap_timed_out") == "1"
            gate_timed_out = st["gate"].get("thermal_gate_timed_out") == "1"
            leg, rested, gate = st["gate"].get("leg"), st["gate"].get("rest_before_s"), st["gate"]
        cpu_flags = (["cpu-capped"] if cpu_capped else []) + (["cpu-capped-at-start"] if start_capped else []) + second_flags + (
            ["clock-not-back-at-start"] if gate.get("clock_back") == "0" else [])
        cache = None
        if runtime == "litert-lm":
            cache, cache_missing = engine_cache(console, job["backend"], f"run{i}.log")
            if cache_missing:
                run_missing.append(cache_missing)
        launch_id = record_uuid(meta, i)
        et_fields = None
        tests = None
        bench_flags, bench_cond = [], {}
        warm_flags, warm_cond = [], {}
        cold = True
        if two_pass:
            passes, launch_checks = run_cell.two_pass_launch(
                console, runtime, None if job["backend"] == "npu" and runtime == "litert-lm" else job["ctxNote"], budget,
                job["secondPassRest"], mask=job["mask"], count=job.get("passes", 2), et=et)
            iteration_metrics = [one["metrics"] for one in passes]
            if et:
                et_fields = run_cell.executorch_pass_fields(passes, et, budget, job["contextTokens"],
                                                            run_cell.phone_settings.threads(runtime, job["backend"]))
                launch_checks["protocolFlags"] += et_fields["flags"]
            metrics = iteration_metrics[0]
        elif paired or litert_chat:
            iteration_metrics, launch_checks = parsers.context_prompt_results(console, job["contextTokens"], budget)
            iteration_metrics += [{} for _ in range(max(0, (2 if paired else 1) - len(iteration_metrics)))]
            metrics = iteration_metrics[0]
        elif two_launch:
            metrics, bench_flags = run_cell.llama_bench_rates(launches, native)
            tests = [t for launch in launches for t in launch["tests"]]
            bench_cond = {"launches": [{
                "phase": launch["phase"],
                "engineCommand": f"{job['env']} {launch['command']}" if engine_dir else launch["command"],
                # an interleaved pair runs the other arm's launch between this arm's two: the gap is not a
                # cooldown, so it is named for what it is
                **({("gapBeforeSecondsWithOtherArmLaunch" if meta.get("pairLaunchOrder") else "cooldownBeforeSeconds"):
                    round(launch["pauseBefore"], 1)} if idx else {}),
                **({"startedAt": datetime.datetime.fromtimestamp(launch["started"], datetime.timezone.utc)
                    .strftime("%Y-%m-%dT%H:%M:%SZ")} if launch["started"] is not None else {}),
                "elapsedSeconds": launch["elapsed"], "exitCode": launch["exitCode"],
                "thermalRawStatus": launch["thermal"][0], "initialThermalState": launch["thermal"][1],
                **launch["screen"], "batteryLevel": launch["battery"]["batteryLevel"],
                "cpuCappedAtStart": launch["startCapped"], **launch["cpuCond"], "cpuCapped": launch["cpuCapped"],
                "llamaBenchTests": run_cell.llama_bench_tests(launch),
            } for idx, launch in enumerate(launches)]}
            cold = False
            invalid = console.lower().count("invalid decode")
            launch_checks = {"invalidDecodeCount": invalid,
                             "protocolFlags": ["invalid-decode"] if invalid else []}
        elif runtime == "llama.cpp" and job["task"].startswith("native-benchmark-"):
            tests = parsers.parse_llama_bench_json(console)
            metrics = {}
            for t in tests:
                if t["kind"] == "prefill":
                    metrics["promptTokensPerSecond"] = parsers.llama_bench_rate(t)[0]
                    metrics["promptTokenCount"] = t["n_prompt"]
                else:
                    metrics["decodeTokensPerSecond"] = parsers.llama_bench_rate(t)[0]
                    metrics["generatedTokenCount"] = t["n_gen"]
            cold = False
            invalid = console.lower().count("invalid decode")
            launch_checks = {"invalidDecodeCount": invalid,
                             "protocolFlags": ["invalid-decode"] if invalid else []}
        elif runtime == "llama.cpp":
            metrics = parsers.parse_llama_cli(console)
            invalid = console.lower().count("invalid decode")
            launch_checks = {"invalidDecodeCount": invalid,
                             "protocolFlags": ["invalid-decode"] if invalid else []}
        elif et:
            et_fields = run_cell.executorch_fields(console, et, budget, job["contextTokens"],
                                                   run_cell.phone_settings.threads(runtime, job["backend"]), warm)
            metrics = dict(et_fields["metrics"])
            cold = not warm
            invalid = console.lower().count("invalid decode")
            launch_checks = {"invalidDecodeCount": invalid,
                             "protocolFlags": (["invalid-decode"] if invalid else []) + list(et_fields["flags"])}
        elif warm:
            # --regime warm (same parse and schema as android/bench/run_cell.py):
            # advanced_main runs WARM_ITERATIONS iterations in one process; iteration 1
            # is the warmup (kept under conditions.warmupIteration), iteration 2 is the
            # measured record (metrics.coldRun false, metrics.firstEver false,
            # conditions.regime "warm").
            iterations = parsers.parse_litert_iterations(console)
            warm_counts = parsers.litert_native_counts(console, *native)
            warm_flags = list(warm_counts["flags"])
            if len(iterations) != run_cell.WARM_ITERATIONS:
                warm_flags.insert(
                    0, f"benchmark-iteration-count-{len(iterations)}-expected-{run_cell.WARM_ITERATIONS}")
                metrics = {}
            else:
                metrics = dict(iterations[-1])
            warmup = ({k: iterations[0][k] for k in ("promptTokensPerSecond", "decodeTokensPerSecond",
                                                     "promptTokenCount", "generatedTokenCount",
                                                     "firstTokenLatencyMS", "firstStepMS") if k in iterations[0]}
                      if iterations else None)
            warm_cond = {
                "regime": "warm",
                "warmupIteration": warmup,
                "nativeBenchmark": {
                    "iterationsRequested": run_cell.WARM_ITERATIONS,
                    "iterationsParsed": len(iterations),
                    "measuredIteration": (run_cell.WARM_ITERATIONS
                                          if len(iterations) == run_cell.WARM_ITERATIONS else None),
                    "requestedPrefillTokens": native[0],
                    "requestedDecodeTokens": native[1],
                    "prefillTurns": warm_counts["prefillTurns"],
                    "loggedPrefillTokens": warm_counts["prefillTokens"],
                    "decodeTurns": warm_counts["decodeTurns"],
                    "loggedDecodeTokens": warm_counts["decodeTokens"],
                    "countsMatch": not warm_counts["flags"],
                },
            }
            cold = False
            invalid = console.lower().count("invalid decode")
            launch_checks = {"invalidDecodeCount": invalid,
                             "protocolFlags": ["invalid-decode"] if invalid else []}
        else:
            metrics = parsers.parse_litert(console)
            invalid = console.lower().count("invalid decode")
            launch_checks = {"invalidDecodeCount": invalid,
                             "protocolFlags": ["invalid-decode"] if invalid else []}
        side_cond, backend_flags = {}, []
        if litert_build or (runtime == "litert-lm" and job["backend"] == "cpu"):
            ynnpack = {"litert-lm-cpu-ynnpack": True, "litert-lm-cpu-xnnpack": False}.get(plain_arm(job["arm"]))
            side_cond = parsers.litert_backend_conditions(console, job["backend"], ynnpack,
                                                          side=bool(engine_build or litert_build))
            if litert_build:
                side_cond["engineBuild"] = litert_build
            if "backendOffReason" in side_cond:
                backend_flags = ["backend-not-registered"]
        elif engine_build and (runtime == "executorch" or (runtime == "llama.cpp" and not job["backend"])):
            # an ExecuTorch build other than the pinned tag, or a llama.cpp CPU side build: the
            # build (and its command); no device to witness (run_cell's conditions likewise)
            side_cond = {"engineBuild": engine_build}
            if engine_dir:
                side_cond["engineCommand"] = shown_cmd
                if engine_dir.endswith("-snapdragon"):
                    stayed, backend_flags = run_cell.snapdragon_cpu(console, binname, tests)
                    side_cond.update(stayed)
        elif engine_dir and runtime == "llama.cpp":
            device = run_cell.LLAMA_DEVICES[job["backend"]]
            bench = binname == "llama-bench"
            lines = (parsers.llama_bench_device_lines(tests) if bench
                     else parsers.llama_backend_lines(console))
            side_cond = {"engineBuild": engine_build, "ggmlDevice": device, "nGpuLayers": 99,
                         **run_cell.script_conditions(shown_cmd),
                         "flashAttn": "auto (llama-bench default)" if bench else "on",
                         "ubatch": run_cell.SIDE_UBATCH if not bench or job["backend"] == "npu"
                         else "512 (llama-bench default)",
                         "engineCommand": shown_cmd,
                         "backendRegistered": lines}
            if not parsers.llama_backend_registered(lines, device, run_cell.LLAMA_DEVICE_BUFFERS[device],
                                                    binname, tests):
                backend_flags = ["backend-not-registered"]
        # as run_cell: every LiteRT-LM GPU run, flat or side build, names where its GPU accelerator
        # came from, with the engine's line (scripts/session_check.py gpu-accelerator-static)
        if plain_arm(job["arm"]) == "litert-lm-gpu":
            accel_value, accel_line = parsers.litert_gpu_accelerator(console)
            side_cond = dict(side_cond, gpuAccelerator=accel_value, gpuAcceleratorLine=accel_line,
                             gpuPrograms=parsers.litert_gpu_programs(console))
        remarks = []        # flags that only tell something: such a run counts and is clean
        if runtime == "llama.cpp":  # as run_cell: which files the engine took its parts from
            side_cond = dict(side_cond, engineParts=parsers.llama_engine_parts(console))
            part_flags, why = parsers.llama_part_flags(console, exit_code, engine_build if engine_dir else None,
                                                       engine_version, beside=bool(job["cell"]["opts"].get("beside")), lab=True)
            if part_flags:
                notes.append(f"{part_flags[0]}: {why}")
                (launch_checks["protocolFlags"] if exit_code else remarks).extend(part_flags)
        if exit_code != 0:
            launch_checks["protocolFlags"].append(f"engine-exit-{exit_code}")
        drafts = parsers.drafted(console)
        launch_checks["protocolFlags"] += parsers.drafter_flags(drafts, job.get("drafter"))
        stamp_suffix = (run_cell.executorch_stamp(job["backend"]) + (run_cell.TWO_PASS_STAMP if two_pass else "") if et
                        else run_cell.LLAMA_BENCH_STAMP.format(depth=native[0]) if two_launch
                        else run_cell.TWO_PASS_STAMP if two_pass else "")
        if job.get("nativePrompt") == "text":
            stamp_suffix += "+text-prompt"
            if not warm:
                launch_checks["protocolFlags"].extend(parsers.litert_native_counts(console, *native)["flags"])
        metrics.update({"coldRun": cold, "harnessStamp": HARNESS_STAMP + stamp_suffix,
                        "initialThermalState": thermal_name, "finalThermalState": end_name})
        if rss_mb is not None:
            metrics["memoryMedianResidentMB"] = rss_mb
        high_water = [int(line.split()[1]) for line in console.splitlines() if line.startswith("VmHWM:")]
        if high_water:
            metrics["memoryPeakResidentMB"] = max(high_water) / 1024
        if et:
            engine_peak = metrics.get("memoryPeakEngineReportedMB")
            if engine_peak and engine_peak > metrics.get("memoryPeakResidentMB", 0):
                metrics["memoryPeakResidentMB"] = engine_peak
        if warm:
            # the measured iteration runs after iteration 1 in the same process, so whatever
            # the first launch builds (GPU program cache, XNNPACK cache) iteration 1 already built.
            # In a turns= job such a launch does not count all the same, with both its iterations:
            # its row has one launch more, and every launch that counts starts from the same files
            metrics["firstEver"] = bool(meta.get("turnsLabel")) and not cache_built
        elif not cache_built:
            metrics["firstEver"] = True
        if (exit_code == 0 and not cache_built and not launch_checks.get("protocolFlags")
                and not backend_flags and not bench_flags and not warm_flags):
            cache_built = True

        when = datetime.datetime.fromtimestamp(int(t_start), datetime.timezone.utc)
        iso = when.strftime("%Y-%m-%dT%H:%M:%SZ")
        stamp = when.strftime("%Y-%m-%dT%H-%M-%S")
        # one row in two turns= jobs may start in both within the same second
        twin = (f"-{meta['turnsLabel']}" if meta.get("turnsLabel")
                and os.path.exists(os.path.join(out_dir, f"{stem}_{stamp}_run{i}.log")) else "")
        console_name = f"{stem}_{stamp}_run{i}{twin}.log"
        if two_launch and not os.path.isfile(log_path):
            with open(os.path.join(out_dir, console_name), "w", encoding="utf-8") as fh:
                fh.write(console)
        else:
            shutil.copyfile(log_path, os.path.join(out_dir, console_name))
        rec = {
            "schemaVersion": 1,
            "id": record_uuid(meta, i, 1),
            "runtime": job["arm"],
            "engineVersion": engine_version,
            "engineArtifact": engine_artifact,
            "model": {"id": job["modelId"], "quantization": run_cell.guess_quant(model_dev),
                      "file": os.path.basename(model_dev), "sha256": model_sha,
                      **({"bytes": model_bytes} if model_bytes is not None else {})},
            "task": job["task"],
            "timestamp": iso,
            # the serial as its sha256, as on an attached phone
            "device": {**dev, "batteryLevel": batt["batteryLevel"], "batteryState": batt["batteryState"],
                       **({"serialSha256": props["ro.serialnoSha256"]} if props.get("ro.serialnoSha256") else {}),
                       "ddp": ddp_device},
            **({"unit": phone_unit} if phone_unit else {}),
            **({"release_day": day} if day else {}),
            "conditions": {"sampler": sampler, **({"engineSettings": job["engineSettings"]} if "engineSettings" in job else {}),
                           "cpuAffinity": f"taskset {job['mask']}" if job["mask"] else "none",
                           "cpuSetupForm": run_cell.CPU_SETUP_FORM,
                           **({} if two_launch else {"engineCommand": shown_cmd if engine_dir else shown_bare}),  # as run_cell
                           **cpu_cond,
                           "contextTokens": job["ctxNote"],
                           **({"nativePrompt": "text"} if job.get("nativePrompt") == "text" else {}),
                           **({"promptVersion": job["promptVersion"]} if job.get("promptVersion") else {}),
                           **(run_cell.litert_chat_conditions(shown_bare) if job.get("drafter") else {}),
                           **(run_cell.llama_chat_conditions(model_dev, two_pass, bool(job.get("drafter")))
                              if (two_pass or job.get("drafter")) and runtime == "llama.cpp" else
                              {"chatMode": "single-turn template default (-st)"}
                              if runtime == "llama.cpp" and not job["task"].startswith("native-") else {}),
                           "thermalRawStatus": raw_status,
                           "thermalRawStatusFinal": end_status, **run_cell.guessing_conditions(shown_bare),
                           **scr, "elapsedSeconds": elapsed,
                           "exitCode": exit_code,
                           **({"engineCache": cache} if cache is not None else {}),
                           **side_cond, **bench_cond, **warm_cond},
            "metrics": metrics,
            "provenance": {"rawLog": console_name, "harness": HARNESS,
                           "rssBasis": run_cell.RSS_BASIS + (run_cell.SIDE_RSS_NOTE if engine_dir
                                                             else run_cell.LITERT_GPU_RSS_NOTE if plain_arm(job["arm"]) == "litert-lm-gpu"
                                                             else ""),
                           "modelShaSource": "device",
                           "ddpSessionDir": meta["ddpSessionDir"], "wrapper": WRAPPER_REL,
                           "wrapperSha256": job["wrapper"]["sha256"],
                           **({f"{name}Sha256": prov["sha"].get(device) for name, device in
                               (("twoPassScript", f"{run_cell.DEV_DIR}/{run_cell.TWO_PASS_SCRIPT}"),
                                ("request", run_cell.llama_request_path(job["promptDevice"], model_dev, bool(job.get("drafter")))))}
                              if two_pass and runtime == "llama.cpp" else {})},
        }
        gpu_memory.start(job["backend"], read=bool(job.get("gpuMemory")))
        gpu_memory.into_record(rec, console)
        if et:
            rec["model"].update(et_fields["model"], **({"sha256": model_sha} if model_sha else {}))
            rec["conditions"].update(et_fields["conditions"], warm=warm)
            rec["provenance"].update(et_fields["provenance"])
            rec["provenance"]["rssBasis"] += run_cell.EXECUTORCH_RSS_NOTE[et["runner"]]
            rec["outputSample"] = (et_fields["text"] or "")[:200]
        rec["conditions"].update({
            "roundIndex": None, "launchIndex": None,
            "launchID": launch_id,
            "elapsedScope": elapsed_scope,
            "stateAndMemoryScope": "both-launches" if two_launch else "whole-launch",
            "batteryTemperatureInitialC": batt.get("temperatureC"),
            "batteryTemperatureFinalC": end_batt.get("temperatureC"),
            "batteryLevelFinal": end_batt.get("batteryLevel"),
            "thermalGateTimedOut": gate_timed_out,
            "thermalGateTimeoutNonNominal": gate_timed_out and thermal_name != "nominal",
            "initialThermalNonNominal": thermal_name != "nominal",
            "outputTokenBudget": budget,
            "engineCommand": shown_cmd if engine_dir else shown_bare, **launch_checks,
        })
        rec["conditions"]["ddp"] = {
            "sessionId": meta["sessionId"], "jobId": meta["jobId"], "executionId": meta["executionId"],
            "deviceId": job["deviceId"], "deviceKey": job["deviceKey"],
            "buildFingerprint": props["ro.build.fingerprint"], "serialSha256": props["ro.serialnoSha256"],
            "product": props["ro.product.device"],
            "jobStartTime": meta["jobStartTime"], "jobEndTime": meta["jobEndTime"],
            "executionStartTime": meta["executionStartTime"], "executionEndTime": meta["executionEndTime"],
            "executionTimeout": f"{job['executionTimeout']}s", "resultType": meta["resultType"], "runIndex": i}
        if meta.get("pairLabel"):
            rec["conditions"]["ddp"].update(pair=meta["pairLabel"], pairSide=meta["side"])
        elif meta.get("turnsLabel"):
            rec["conditions"]["ddp"].update(turns=meta["turnsLabel"], turnsRow=meta["side"], turnsLeg=leg,
                                            restBeforeSeconds=int(rested) if rested else None, **ran_before(gate), **meta["pairInTurns"])
        if run_missing:
            rec["provenance"]["ddpMissing"] = run_missing
        samples = iteration_metrics if paired else [metrics]
        # Use the tool named by the saved plan, including on --records-only.
        checking = os.environ.get("BENCH_TEXT_CHECK", "1") == "1"
        if two_pass and checking:
            printed_texts = [one["reply"] for one in passes]
        elif paired and checking:
            printed_texts = parsers.context_prompt_texts(console)
        elif litert_chat and checking:
            printed_texts = [parsers.litert_reply(console)]
        elif engine_dir and runtime == "llama.cpp" and binname != "llama-bench" and checking:
            printed_texts = [parsers.llama_cli_reply(console, prompt_text)]
        elif et and checking and not et["native"]:      # a native-benchmark row prints no text
            printed_texts = [et_fields["text"] or ""]
        else:
            printed_texts = None
        any_text_failure = False
        for iteration, sample in enumerate(samples, 1):
            row = {**rec, "id": record_uuid(meta, i, iteration),
                   "metrics": {**metrics, **sample}, "conditions": dict(rec["conditions"]),
                   "provenance": dict(rec["provenance"])}
            if paired:
                row["metrics"] = {k: v for k, v in metrics.items() if k in (
                    "harnessStamp", "initialThermalState", "finalThermalState",
                    "memoryMedianResidentMB", "memoryPeakResidentMB", *gpu_memory.METRICS, "firstEver")}
                row["metrics"].update(sample)
                row["metrics"]["coldRun"] = iteration == 1
                if et:
                    row["conditions"]["warm"] = iteration > 1
                if iteration > 1 and not two_pass and not meta.get("turnsLabel"):     # there, the whole launch does not count
                    row["metrics"].pop("firstEver", None)
            row_cpu_flags = cpu_flags
            if two_pass:
                # as run_cell.main: this launch built the engine's caches, so neither of its passes is a run of the cell;
                # and a record of one pass is judged by the ceilings of that pass
                one = passes[iteration - 1]
                run_cell.apply_pass_conditions(row["conditions"], one["conditions"], metrics.get("firstEver", False))
                row_cpu_flags = run_cell.pass_cpu_flags(one, cpu_flags) + one["flags"]
            row["conditions"]["iterationIndex"] = iteration
            row["conditions"]["regime"] = (("cold" if iteration == 1 else "warm") if paired
                                           else "warm" if warm else "cold-process")
            helper = next((p for p in job.get("push", []) if p.get("kind") == "drafter"), {}) if job.get("drafter") == "on" else {}
            if helper or any(drafts):
                row["conditions"]["drafter"] = {**run_cell.drafter_file_conditions(helper.get("device"), job["modelId"], helper.get("name"), prov["sha"]),
                                                **((drafts[iteration - 1] if iteration <= len(drafts) else None) or {})}
            if printed_texts is not None:
                value = printed_texts[iteration - 1] if iteration <= len(printed_texts) else ""
                verdict = parsers.text_integrity(value, check_topic=job.get("task") not in TEXT_KINDS,
                                                 japanese=job.get("task") == JAPANESE_TASK)
                row["conditions"]["protocolFlags"] = list(row["conditions"].get("protocolFlags", [])) + verdict["flags"]
                row["conditions"]["textCheck"] = verdict
                row["conditions"]["textOutputSHA256"] = hashlib.sha256(value.encode()).hexdigest()
                text_name = f"{stem}_{stamp}_run{i}{twin}_iter{iteration}.decoded.txt"
                with open(os.path.join(out_dir, text_name), "w", encoding="utf-8") as fh:
                    fh.write(value)
                row["provenance"]["decodedText"] = text_name
                any_text_failure |= bool(row["conditions"]["protocolFlags"])
            if row_cpu_flags or backend_flags or bench_flags or warm_flags or remarks:
                row["conditions"]["protocolFlags"] = (list(row["conditions"].get("protocolFlags", []))
                                                      + row_cpu_flags + backend_flags + bench_flags + warm_flags + remarks)
            name = f"{stem}_{stamp}_run{i}{twin}{'_iter' + str(iteration) if paired else ''}.json"
            with open(os.path.join(out_dir, name), "w") as fh:
                json.dump(row, fh, indent=2)
        d = (iteration_metrics[1] if two_pass else metrics).get("decodeTokensPerSecond")
        clean = bool(exit_code == 0 and d and not launch_checks.get("protocolFlags")
                     and not any_text_failure and not backend_flags and not bench_flags
                     and not warm_flags)
        written.append((os.path.join(out_dir, f"{stem}_{stamp}_run{i}"), clean))
        notes.append(f"{where} run {i}/{job['runs']} {'OK' if clean else f'FAIL(exit={exit_code})'} "
                     f"decode={d} thermal={thermal_name}->{end_name}")
        if bench_flags:
            notes.append(f"llama-bench counts {stem}_{stamp}_run{i}: {', '.join(bench_flags)}")
        if warm_flags:
            notes.append(f"warm native counts {stem}_{stamp}_run{i}: {', '.join(warm_flags)}")
        if cpu_capped:
            notes.append(f"cpu-capped {stem}_{stamp}_run{i}: " + "; ".join(cpu_capped)
                         + " — the record stays; cpu-cap-rule says which numbers pool it")
    return written, notes


def execution_dirs(session_id, job_report):
    """-> [(execution report, path of its directory relative to <campaign>/ddp)] from the report's
    output files (gs://<bucket>/automation/sessions/<session>/<job>/<execution>/…), else from the
    job and execution display names."""
    out = []
    for ex in job_report.get("executionReports", []):
        rel = None
        for f in ex.get("outputFiles", []):
            path = (f.get("gcsOutputFile") or {}).get("path", "")
            m = re.search(r"/automation/sessions/(" + re.escape(session_id) + r"/[^/]+/[^/]+)/", path)
            if m:
                rel = m.group(1)
                break
        if rel is None:
            rel = f"{session_id}/{job_report.get('displayName')}/{ex.get('displayName') or 'execution-' + ex.get('id', '')}"
        out.append((ex, rel))
    return out


def write_session(s, session, campaign_dir, out_dir):
    """Records of every job of one finished session (plan s from run_ddp.plan, session = the
    Session resource). -> ([(record stem or None, clean)], notes); FAILURES.txt lines for jobs
    without a clean run per launch."""
    report = session.get("sessionReport", {})
    session_id = session.get("name", "").rsplit("/", 1)[-1]
    by_name = {j["displayName"]: j for j in s["jobs"]}
    written, notes = [], []
    seen = set()
    for jr in report.get("jobReports", []):
        job = by_name.get(jr.get("displayName"))
        if job is None:
            notes.append(f"session {session_id}: job {jr.get('displayName')!r} is not in the plan — skipped")
            continue
        for ex, rel in execution_dirs(session_id, jr):
            seen.add(job["displayName"])
            meta = {"sessionId": session_id, "jobId": jr.get("id"), "jobDisplayName": jr.get("displayName"),
                    "executionId": ex.get("id"), "jobStartTime": jr.get("startTime"), "jobEndTime": jr.get("endTime"),
                    "executionStartTime": ex.get("startTime"), "executionEndTime": ex.get("endTime"),
                    "resultType": (ex.get("result") or {}).get("resultType"), "ddpSessionDir": f"ddp/{rel}"}
            w, n = records_for_execution(job, os.path.join(campaign_dir, "ddp", rel), out_dir, meta)
            written += w
            notes += n
            offset = 0
            for cell in job.get("cells", [job]):
                results = w[offset:offset + cell["runs"]]
                offset += cell["runs"]
                if not all(clean for _, clean in results):
                    with open(os.path.join(out_dir, "FAILURES.txt"), "a") as fh:
                        fh.write(f"{cell['cellId']} ddp={cell['deviceId']} session={session_id} job={jr.get('displayName')} "
                                 f"execution={ex.get('id')} result={meta['resultType']} "
                                 f"clean={sum(1 for _, c in results if c)}/{cell['runs']}\n")
    for name in sorted(set(by_name) - seen):
        notes.append(f"session {session_id}: planned job {name} has no execution in the session's report — no record")
        for cell in by_name[name].get("cells", [by_name[name]]):
            written += [(None, False)] * cell["runs"]
            with open(os.path.join(out_dir, "FAILURES.txt"), "a") as fh:
                fh.write(f"{cell['cellId']} ddp={cell['deviceId']} session={session_id} "
                         f"job={name} no-job-report\n")
    return written, notes

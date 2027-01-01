#!/usr/bin/env python3
"""Android campaign runner — consumes the unified cells grammar
(matrices/README.md) filtered to platform=android and drives run_cell.py.

  CAMPAIGN=<name> python3 android/bench/run_campaign.py matrices/release-regression-litert.cells

Order and discipline (fairness rules as code):
  - anchor=1 cells run FIRST (session-anchor normalization).
  - payload cells run INTERLEAVED PER ROUND across arms (interleave-arms):
    round 1 of every cell, then round 2 of every cell — never one arm's block.
    Every second round runs backwards (round_order), so that no arm always follows the same other arm; a
    first=1 row stays at the head of every round.
  - >=COOLDOWN s between runs; the thermal gate waits for status 0 (nominal)
    up to THERMAL_WAIT s and records the state either way. BENCH_BATTERY_STOP_C
    (off by default) also holds a payload launch until the battery is cool enough.
    A payload launch waits its own row's cooldown= or that of the row that ran just before it, whichever is
    longer (rest_before): a small model after a large one starts as rested as the large one.
  - a llama.cpp row with backend=npu|gpu engine-build=<tag> runs that side build
    from the device's engines dir (run_cell.py --backend --engine-build; arm
    llama.cpp-npu / llama.cpp-gpu); a row without backend= is the CPU arm. A
    litert-lm row with backend=npu engine-build=<tag> runs the LiteRT-LM NPU
    build there the same way (arm litert-lm-npu), and a litert-lm row with
    backend=cpu|gpu engine-build=<tag> a LiteRT-LM build other than the flat pin
    (arm litert-lm-cpu / -gpu). On a cpu side build ynnpack=1 / 0 adds
    --enable_ynnpack=true / false (arm litert-lm-cpu-ynnpack / -xnnpack).
    Omit ynnpack= for the engine default (litert-lm-cpu). Endurance uses
    the flat pinned driver and takes no ynnpack= option.
    regime=warm on a litert-lm cpu / gpu native-benchmark
    row = run_cell.py --regime warm (--num_iterations=2, one record from iteration 2;
    its captures named <stem>__warm, its cell id carrying regime=warm); cold is the default.
  - an executorch row (backend=xnnpack|vulkan|qnn file=<.pte> recipe=<alias>) runs
    the ExecuTorch runner of its model family on an own export staged under
    ET_MODEL_DIR (run_cell.py --recipe; arm executorch-<backend>;
    docs/executorch-arm-v1.md).
  - exclude=/manual= cells are skipped with the reason logged (SKIPPED.txt);
    an exclude-on=<device key>[,<key>…]:<reason> cell is skipped only on the
    devices it names (ops/dashboard-v1/schedule.json key -> serial, matched
    against the serial this driver locks), logged with its key.
  - a payload cell whose model file is not on this host, while nothing is downloaded, is not
    started: one CELL_NO_FILE line in SKIPPED.txt (no_file), no failure;
  - nor is one whose model file is above the size limit this bench sets for the phone
    (models/tracked-models.json): one CELL_TOO_LARGE line (too_large), no failure;
  - a beside=<tag> row (a newer release beside the pinned row) never costs the pinned rows
    their turn: a limit of its own per launch, and a build that hangs or keeps crashing is
    left out of the rest of the run, one CELL_LEFT_OUT line per row in SKIPPED.txt
    (scripts/beside_guard.py has the rules). BENCH_BESIDE_OUT (the dashboard job's word)
    names builds left out from the first round on. BESIDE.txt names each build that ran whole.
  - capture gate (scripts/cell_gate.py; mac/iPhone parity): a flagged cell is
    set aside in raw (*.json.attempt1) and re-runs ONCE as a block after
    GATE_COOLDOWN s or the row's longer cooldown (also between runs); the summary counts both (build_summary.made_again reads the
    ending and the note "gate retry <cell>" in session_provenance.txt); a flagged retry stands
    with a FLAGGED.txt note. SHORT never retries (failed-runs-stay), nor does a row
    that is launched in turns with a newer release, or that release's row (in_turns).
    GATE_RETRY=0 turns the re-runs off and not the look: the verdict of a flagged
    row stands in session_provenance.txt, and its records stay as they were
    measured (judge_only). BENCH_GATE_DEADLINE=<epoch s> (the dashboard
    job's release_by, scripts/dashboard_job.py): a payload cell's block
    re-run expected to end later is not started; its flagged capture is
    quarantined all the same and GATE_DEFERRED.txt names the cell and its
    row, for a later sitting (docs/dashboard-recurring-job-v1.md §11). An
    anchor row's re-run is never deferred. A phone's CPU cell, a text task's
    counted passes and any cold-only cell trip COLLAPSE (50% bar, slowest/median
    or median/fastest), not SPREAD. The clock can vary between launches, and a
    block re-run breaks the alternation between engines. The retry is also judged for LEVEL: its
    median under half the quarantined capture's un-collapsed median (a
    uniformly slow retry can pass every within-capture test) is flagged and kept, never re-run a third time.
    A first capture is judged for LEVEL too, against the cell's last
    sitting on the same phone with the same engine version
    (last_sitting): three equally slow runs pass every other test.
    A text task of LiteRT-LM or llama.cpp makes two passes in one launch and
    writes two records (run_cell.counts_second_pass): the gate judges those of
    the pass that counts, the second (cell_gate.py --basis counted), and the
    quarantine moves both records of every judged launch, so a retry never
    stands beside part of the capture it replaces. Under BENCH_TWO_PASS=0 only a
    context-prompt LiteRT cell does (context-tokens=), and its cold records are
    judged (--basis cold). So are those of an anchor row whose launches end after
    their first pass (run_cell.first_pass_only: a list with other rows).
"""
import atexit
import fcntl
import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from device_probe import NO_ADB, battery_wait, thermal_status, adb, battery  # noqa: E402
from endurance_cell import ENDURANCE_TASK  # noqa: E402
import phone_settings  # noqa: E402
from run_cell import (arm_name, capture_stem, context_prompt, counts_second_pass, engine_command, first_pass_only,  # noqa: E402
                      launch_env, side_model_path, start_dir,
                      ortgenai_dev_dir, ortgenai_folder_stays, remove_ortgenai_folder, llama_bench_two_launch, tool_in_own_folder, DEV_DIR, CPU_MASK,
                      ENGINES_DIR, LLAMA_BENCH_PHASES, PASSES, TOO_WARM, beside_builds, longest_launch, second_pass_rest)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCHEDULE = os.path.join(ROOT, "ops", "dashboard-v1", "schedule.json")
sys.path.append(os.path.join(ROOT, "scripts"))
import run_cell  # noqa: E402
import beside_guard  # noqa: E402  (what a newer release beside the pinned row may cost)
import device_ids  # noqa: E402  (the schedule's ids live on this host: scripts/device_ids.py)
import run_flags  # noqa: E402
import list_copy  # noqa: E402
from bench_common import matches_prompt, prompt_key  # noqa: E402
from held_rows import WITHHELD, group_text, row_group  # noqa: E402
from bench_common import DRAFTER_MODES  # noqa: E402
from validate_cells import parse_exclude_on  # noqa: E402
COOLDOWN = int(os.environ.get("COOLDOWN", "120"))
# With ROUNDS a launch that fills an engine's cache is put aside and nothing takes its place, because a round holds one launch of every row.
# CACHES_FIRST=<seconds> makes one launch for each such cache before round 1, after that rest each, all of them in no number (cache_builders).
CACHES_FIRST = int(os.environ["CACHES_FIRST"]) if os.environ.get("CACHES_FIRST") else None
THERMAL_WAIT = int(os.environ.get("THERMAL_WAIT", "600"))
GATE_COOLDOWN = int(os.environ.get("GATE_COOLDOWN", "180"))
GATE_RETRY = os.environ.get("GATE_RETRY", "1") == "1"
# the time the gate's block re-runs of the payload must end by (epoch seconds; unset = none): the dashboard
# job's release_by less what it does after this runner exits (scripts/dashboard_job.py GATE_RESERVE_S)
GATE_DEADLINE = float(os.environ.get("BENCH_GATE_DEADLINE") or "inf")
# the battery stop, off when unset: a payload launch starts only while the battery is BENCH_BATTERY_RISE_C (what one launch
# of these rows is known to add; a greater rise seen here takes its place) under BENCH_BATTERY_STOP_C
BATTERY_STOP_C = float(os.environ.get("BENCH_BATTERY_STOP_C") or "inf")
BATTERY_WAIT = int(os.environ.get("BENCH_BATTERY_WAIT", "1800"))
BATTERY = {"rise": float(os.environ.get("BENCH_BATTERY_RISE_C") or "0"), "start": None}
LAUNCH_WALL = {}   # cell id -> seconds of each of its one-run launches this session (run_cell_once)
NO_FILE = {}       # id(row) -> the row, for those of this run that lack a model file on this host (no_file)
TOO_LARGE = {}     # id(row) -> the row, for those of this run whose model file is too large for the phone (too_large)
GUARD = None       # beside_guard.Guard of this run: the beside= rows that a sick release takes out of it (main)
SERIAL = os.environ.get("BENCH_ANDROID_SERIAL")
STRICT_SMOKE = os.environ.get("BENCH_STRICT_SMOKE") == "1"


def ynnpack_option(opts):
    return {None: None, "1": True, "0": False}[opts.get("ynnpack")]


def parse_cells(path):
    anchors, payload, skipped = [], [], []
    with open(path) as fh:
        lines = fh.readlines()
    for lineno, raw in enumerate(lines, 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if parts[0] != "android" or len(parts) < 4:
            continue
        cell = {"runtime": parts[1], "model_id": parts[2], "task": parts[3], "opts": {},
                "row": line}   # as written, its comment aside: GATE_DEFERRED.txt names it
        for kv in parts[4:]:
            k, _, v = kv.partition("=")
            cell["opts"][k] = v
        opts = cell["opts"]
        if "ynnpack" in opts and ENDURANCE_TASK.match(cell["task"]):
            raise SystemExit(f"{path}:{lineno}: endurance-chat takes no ynnpack= option")
        if "ynnpack" in opts and not (opts["ynnpack"] in ("1", "0") and cell["runtime"] == "litert-lm"
                                      and opts.get("backend") == "cpu" and opts.get("engine-build")):
            raise SystemExit(f"{path}:{lineno}: ynnpack=1|0 requires litert-lm backend=cpu engine-build=<tag>")
        if "beside" in opts and (opts.get("engine-build") not in beside_builds(cell["runtime"], opts.get("backend"),
                                                                               opts["beside"])
                                 or ENDURANCE_TASK.match(cell["task"])):
            raise SystemExit(f"{path}:{lineno}: beside=<tag> requires engine-build=<tag> (the same label, or "
                             "<tag>-pregpu on a litert-lm backend=gpu row, <tag>-snapdragon on a llama.cpp CPU row) and no endurance task (its driver runs the "
                             "flat pinned build)")
        if opts.get("drafter", "on") not in DRAFTER_MODES:
            raise SystemExit(f"{path}:{lineno}: drafter={opts['drafter']} (want on|off|adaptive)")
        reason = cell["opts"].get("exclude") or ("manual" if cell["opts"].get("manual") else None)
        if reason:
            skipped.append((cell, reason))
        elif cell["opts"].get("anchor"):
            anchors.append(cell)
        else:
            payload.append(cell)
    return anchors, payload, skipped


def exclude_on(cell):
    """exclude-on= of a cell -> {schedule.json device key: reason} (scripts/validate_cells.py parse_exclude_on)."""
    value = cell["opts"].get("exclude-on")
    return parse_exclude_on(value) if value else {}


def name_first_pass_only(anchors, payload):
    """Say in each anchor row of the list whether its launches end after their first pass (run_cell.first_pass_only)."""
    for cell in anchors:
        cell["first_pass_only"] = first_pass_only(cell, anchors + payload)


def skip_on_device(anchors, payload, serial, device_key=None):
    """Take out the cells whose exclude-on= names the device with this serial
    (its schedule.json key), or the key itself when the caller names it
    (device_key: android/ddp/run_ddp.py, whose DDP unit has no serial here).
    -> (anchors, payload, [(cell, key, reason)]). A key
    the schedule does not know stops the driver before any device call: it
    cannot tell which phone the key means (validate_cells.py fails it first)."""
    named = {key for c in anchors + payload for key in exclude_on(c)}
    if not named:
        return anchors, payload, []
    with open(SCHEDULE) as fh:
        devices = device_ids.merge(json.load(fh).get("devices", {}))
    unknown = sorted(named - set(devices))
    if unknown:
        raise SystemExit(f"exclude-on: device key(s) {', '.join(unknown)} not in "
                         f"{os.path.relpath(SCHEDULE, ROOT)} — refusing to guess the device")
    here = ({device_key} if device_key else
            {key for key, dev in devices.items() if serial and dev.get("serial") == serial})
    blank = sorted(k for k in named if devices[k].get("platform") == "android" and not devices[k].get("serial"))
    if serial and not device_key and not here and blank:
        raise SystemExit(f"exclude-on: {device_ids.path()} has no serial for {', '.join(blank)} "
                         "(scripts/device_ids.py), so this driver's phone may be one of them — refusing to guess the device")
    kept, out = ([], []), []
    for group, keep in zip((anchors, payload), kept):
        for c in group:
            hit = sorted(set(exclude_on(c)) & here)
            if hit:
                out.append((c, hit[0], exclude_on(c)[hit[0]]))
            else:
                keep.append(c)
    return kept[0], kept[1], out


def leave_out(cells):
    """BENCH_TOOLS_NOT_THERE (the dashboard job): paths of tools the phone does not have as pinned. -> (the cells that launch
    none of them, [(cell, tool)] of the others): they are left out, and the rest of the file runs."""
    gone = set(os.environ.get("BENCH_TOOLS_NOT_THERE", "").split())
    launched = [(c, tool_in_own_folder(c["runtime"], c["model_id"], c["task"], c["opts"])) for c in cells]
    return [c for c, tool in launched if tool not in gone], [(c, tool) for c, tool in launched if tool in gone]


def low_battery(serial):
    """A weekly run can wait for another night when the battery is running down."""
    power = battery(serial)
    return (power["batteryLevel"] is not None and power["batteryLevel"] < 0.2
            and (power["rawStatus"] in (3, 4) or power["rawStatus"] is None and power["batteryState"] != "charging"))


def wait_nominal(out_dir, *, serial=None, until=None):
    """A weekly campaign can wait until another night if the phone stays hot."""
    t0 = time.time()
    name = "unavailable"
    deadline = float(os.environ.get("BENCH_SESSION_DEADLINE", "inf"))
    if until is not None or os.environ.get("BENCH_WEEK_FILES"):
        deadline = min(deadline, until or deadline, t0 + THERMAL_WAIT)
    if GUARD is not None and GUARD.wait_until is not None:
        deadline = min(deadline, GUARD.wait_until)
    while time.time() - t0 < THERMAL_WAIT and time.time() < deadline:
        raw, name = thermal_status(serial or SERIAL)
        if raw == 0:
            return name
        print(f"thermal gate: status={name} — waiting…")
        time.sleep(min(30, max(0, deadline - time.time())))
    if until is not None or os.environ.get("BENCH_WEEK_FILES"):
        raise SystemExit("the phone is still too hot")
    with open(os.path.join(out_dir, "THERMAL_GATE.txt"), "a") as fh:
        fh.write(f"gate timeout after {THERMAL_WAIT}s at {time.strftime('%F %T')}; ran anyway\n")
    return name


def cool_enough(cell, out_dir, made):
    """Whether the next launch of `cell` may start. A row with battery-max=<C> starts one only with the phone's battery at
    that temperature or less (device_probe.battery_wait: 15 minutes at most), and none that would end past
    BENCH_GATE_DEADLINE (the phone goes back on time), its longest run so far taken as its length (before its first, 5
    minutes, 10 for llama-bench). A row that may not
    start is out of the rest of the session (drop_row). For any other row the battery is not read."""
    limit = cell["opts"].get("battery-max")
    if not limit:
        return True
    first = 600.0 if llama_bench_two_launch(cell["runtime"], cell["task"]) else 300.0      # two launches and the rest between
    need = max(LAUNCH_WALL.get(cell_id(cell, True)) or [first])
    until = GATE_DEADLINE - need
    if GUARD is not None and GUARD.wait_until is not None:
        until = min(until, GUARD.wait_until)
    why = battery_wait(int(limit), SERIAL, until=until)
    if why:
        drop_row(cell, out_dir, why, made)
    return not why


def campaign_time():
    """Seconds since the epoch. Setting the clock back during a run must give it no more time."""
    return max(time.time(), GUARD.epoch + time.monotonic()) if GUARD is not None and GUARD.rows else time.time()


def run_payload_once(cell, out_dir, made):
    """One run of a payload row, `made` of its runs being there: after its look at the battery and the thermal wait -> the
    launch's exit code (TOO_WARM: none was made, and the row is out; 1 also for a launch the battery stop held back)."""
    newer = cell["opts"].get("beside")
    if newer:
        GUARD.wait_until = GUARD.launch_by
    try:
        if not cool_enough(cell, out_dir, made):
            return TOO_WARM
        wait_nominal(out_dir)
        if newer and GUARD.late(campaign_time()):
            return TOO_WARM
        ready = battery_room(cell, out_dir)
        if newer and GUARD.late(campaign_time()):
            return TOO_WARM
        if not ready:
            return 1
    finally:
        if newer:
            GUARD.wait_until = None
    weekly = os.environ.get("BENCH_WEEK_FILES")
    if weekly and low_battery(SERIAL):
        raise SystemExit("the battery is low and not charging")
    rc = run_cell_once(cell, out_dir, 1)
    battery_rise()
    if rc == TOO_WARM:
        drop_row(cell, out_dir, f"battery-over-{cell['opts']['battery-max']}C-between-the-two-launches-of-a-run", made)
    return rc


def drop_row(cell, out_dir, why, made):
    """`cell` runs no more in this session: SKIPPED.txt says why, and how many of its runs were `made`."""
    cell["left_out"] = why + (f"-with-{made}-of-{cell['opts'].get('runs', '3')}-runs-made" if made else "")
    note(out_dir, "SKIPPED.txt", f"CELL_SKIP {cell_id(cell)} reason={cell['left_out']}")


def battery_room(cell, out_dir):
    """Whether a launch of `cell` may start under the battery stop: waits for the battery to cool, up to BATTERY_WAIT s and
    never past GATE_DEADLINE. A launch that does not get there, or whose battery cannot be read, is not made; SKIPPED.txt
    says so."""
    if BATTERY_STOP_C == float("inf"):
        return True
    limit, end = BATTERY_STOP_C - BATTERY["rise"], min(time.time() + BATTERY_WAIT, GATE_DEADLINE)
    if GUARD is not None and GUARD.wait_until is not None:
        end = min(end, GUARD.wait_until)
    while True:
        temp = battery(SERIAL)["temperatureC"]
        if temp is not None and temp <= limit:
            BATTERY["start"] = temp
            return True
        if time.time() >= end:
            break
        print(f"battery stop: {temp} C, a launch starts at {limit:.1f} C or below — waiting…")
        time.sleep(min(30, max(0, end - time.time())))
    note(out_dir, "SKIPPED.txt", f"LAUNCH_SKIP {cell_id(cell)} battery at {temp} C, above {limit:.1f} C (the stop at "
         f"{BATTERY_STOP_C:.1f} C less the {BATTERY['rise']:.1f} C one launch adds)")
    return False


def battery_rise():
    """After a launch under the battery stop: what it added, when that is more than was expected."""
    if BATTERY_STOP_C == float("inf"):
        return
    temp = battery(SERIAL)["temperatureC"]
    if temp is not None and temp - BATTERY["start"] > BATTERY["rise"]:
        BATTERY["rise"] = temp - BATTERY["start"]
        print(f"battery stop: the launch added {BATTERY['rise']:.1f} C (to {temp} C): the next ones need that much room")


def launch_records(out_dir, launch):
    rows = []
    for path in glob.glob(os.path.join(out_dir, "*.json")):
        with open(path) as fh:
            row = json.load(fh)
        if row.get("conditions", {}).get("launchIndex") == launch:
            rows.append(row)
    return rows


def launch_cooldown(cell, round_mode=False):
    """Seconds between the two launches of one llama-bench run (run_cell.py --launch-cooldown, a
    llama.cpp native-benchmark row): the cooldown this runner keeps before the row's own launches —
    COOLDOWN in round mode, else the row's cooldown= or COOLDOWN, as before its payload launch."""
    return COOLDOWN if round_mode else int(cell["opts"].get("cooldown", COOLDOWN))


def block_rest(cell):
    """Seconds between the runs of a block (an anchor row, a gate re-run), and at least before a re-run: what the
    row rests before each launch of its rounds (cooldown=, 300 s for the models of 3B and up), never under
    COOLDOWN. A re-run that rests less starts warmer than the capture it replaces."""
    return max(COOLDOWN, int(cell["opts"].get("cooldown", COOLDOWN)))


def run_cell_once(cell, out_dir, runs, rnd=None, launch=None, gate_timed_out=False, builder=False):
    cmd = [sys.executable, os.path.join(ROOT, "android", "bench", "run_cell.py"),
           "--runtime", cell["runtime"], "--model-id", cell["model_id"],
           "--task", cell["task"], "--runs", str(runs), "--out", out_dir]
    if runs > 1:  # the >=COOLDOWN discipline holds INSIDE a multi-run cell too, at the row's own rest
        cmd += ["--cooldown", str(block_rest(cell))]
    elif rnd is None and (counts_second_pass(cell["runtime"], cell["task"])  # and before the launch that replaces a cache-building one
                          or cell["runtime"] == "litert-lm" and cell["opts"].get("backend") == "cpu"
                          and cell["task"].startswith("native-benchmark-")):
        cmd += ["--cooldown", str(own_rest(cell))]
    if cell.get("first_pass_only"):
        cmd += ["--first-pass-only"]
    if llama_bench_two_launch(cell["runtime"], cell["task"]):  # and between a run's two launches
        cmd += ["--launch-cooldown", str(launch_cooldown(cell, rnd is not None))]
    if cell["opts"].get("anchor") and phone_settings.on_cpu(cell["opts"].get("backend")):
        cmd += ["--clock-wait", str(phone_settings.ANCHOR_CLOCK_WAIT)]
    if cell["opts"].get("backend"):
        cmd += ["--backend", cell["opts"]["backend"]]
    if cell["opts"].get("engine-build"):
        cmd += ["--engine-build", cell["opts"]["engine-build"]]
    limit, rests, before = None, 0, set(cell_records(cell, out_dir))
    if cell["opts"].get("beside"):
        reply_limit = beside_limit(cell, out_dir)
        two_pass = counts_second_pass(cell["runtime"], cell["task"])
        rest = second_pass_rest(cell["runtime"], cell["opts"].get("backend"), cell["opts"]["engine-build"]) if two_pass else 0
        rests = ((PASSES - 1) * rest if two_pass else
                 launch_cooldown(cell) if llama_bench_two_launch(cell["runtime"], cell["task"]) else 0)
        if GUARD is not None and rnd is None and isinstance(GUARD.launch_end, (float, int)):
            replies = PASSES if two_pass else 2 if llama_bench_two_launch(cell["runtime"], cell["task"]) else 1
            seconds = GUARD.launch_end - campaign_time() - rests
            allowed = max(1, int(seconds / replies))
            GUARD.short_limit = allowed < reply_limit
            reply_limit = min(reply_limit, allowed)
        cmd += ["--beside", cell["opts"]["beside"], "--timeout", str(reply_limit)]
        limit = longest_launch(reply_limit, two_pass, rest)
    ynnpack = ynnpack_option(cell["opts"])
    if ynnpack is not None:
        cmd += ["--ynnpack" if ynnpack else "--no-ynnpack"]
    for word in ("drafter", "drafter-file"):
        if cell["opts"].get(word):
            cmd += [f"--{word}", cell["opts"][word]]
    if cell["runtime"] == "executorch" and cell["opts"].get("recipe"):
        cmd += ["--recipe", cell["opts"]["recipe"]]
    if cell["opts"].get("file"):
        cmd += ["--file", cell["opts"]["file"]]
    if cell["opts"].get("revision"):
        cmd += ["--revision", cell["opts"]["revision"]]
    if cell["opts"].get("max-tokens"):
        cmd += ["--max-tokens", cell["opts"]["max-tokens"]]
    if cell["opts"].get("context-tokens"):
        cmd += ["--context-tokens", cell["opts"]["context-tokens"]]
    if cell["opts"].get("battery-max"):
        cmd += ["--battery-max", cell["opts"]["battery-max"]]     # before the second launch of a llama-bench run
    if cell["opts"].get("set"):
        cmd += ["--set", cell["opts"]["set"]]
    if cell["opts"].get("ubatch"):
        cmd += ["--ubatch", cell["opts"]["ubatch"]]
    if cell["opts"].get("native-prompt"):
        cmd += ["--native-prompt", cell["opts"]["native-prompt"]]
    if cell["opts"].get("regime"):
        # regime=warm|cold (scripts/validate_cells.py: warm only on a litert-lm native-benchmark row on
        # cpu / gpu); run_cell.py refuses warm on any other row before a device call
        cmd += ["--regime", cell["opts"]["regime"]]
    if SERIAL:
        cmd += ["--serial", SERIAL]
    if rnd is not None:
        cmd += ["--round-index", str(rnd), "--launch-index", str(launch)]
        if builder:     # in no number, whether it finds the cache or not: it started after another rest than the rows
            cmd.append("--first-ever")
    if gate_timed_out:
        cmd += ["--gate-timed-out"]
    # hold_eta.py counts the launches of the rounds by this line, and a launch before them is none of those
    print(f"\n=== {launch_label(cell)}{' to fill a cache' if builder else ''} ({time.strftime('%H:%M:%S')})")
    t0, start = time.time(), time.monotonic() if GUARD is not None and GUARD.rows else None
    rc = subprocess.call(cmd)
    if rc == TOO_WARM:
        return rc
    if rc and os.environ.get("BENCH_WEEK_FILES") and not cell["opts"].get("beside") and not set(cell_records(cell, out_dir)) - before:
        raise SystemExit("a launch did not finish")
    elapsed = max(time.time() - t0, time.monotonic() - start if start is not None else 0)
    if runs == 1:
        LAUNCH_WALL.setdefault(cell_id(cell, True), []).append(elapsed)
    if rc:
        with open(os.path.join(out_dir, "FAILURES.txt"), "a") as fh:
            # Name the measured arm. A bare runtime can also hold back a successful sibling backend.
            # a newer release's line says which of a model's files it means (scripts/beside_failures.py)
            identity = (cell_id(cell, True) if rnd is not None or cell["opts"].get("beside") or cell["opts"].get("set") else
                        f"{arm_of(cell) if {'backend', 'engine-build', 'drafter', 'native-prompt'} & set(cell['opts']) else cell['runtime']} "
                        f"{cell['model_id']} {cell['task']}")
            fh.write(f"{identity} rc={rc}\n")
    if GUARD is not None and rnd is None:
        beside_after(cell, out_dir, rc, before, limit, max(elapsed - rests, 0))
    return rc


def left_out(cell):
    """Whether this row runs no more in this run: it lacks its model file (no_file), the file is too large for the phone
    (too_large), drop_row took it out, or it is a beside= row of a build that is left out."""
    return id(cell) in NO_FILE or id(cell) in TOO_LARGE or bool(cell.get("left_out")) or GUARD is not None and GUARD.out(cell)


def too_large(cell, out_dir, key):
    """Take a row out of the run when its model file is above the size limit this bench sets for the phone (`key`: its name in the
    schedule; run_cell.over_limit). The weekly lists keep such a row off the phone by exclude-on=, but a repeat has its row from
    the list that ran before, and a list made by hand has none: every list passes here. It is no failure: one CELL_TOO_LARGE
    line in SKIPPED.txt has the row as its list has it and the sizes, and scripts/not_run.py does not ask for it again."""
    if id(cell) in TOO_LARGE:
        return
    why = run_cell.over_limit(cell["model_id"], cell["runtime"], cell["opts"].get("file"), cell["opts"].get("revision"), key,
                              cell["opts"].get("backend"))
    if why:
        TOO_LARGE[id(cell)] = cell
        note(out_dir, "SKIPPED.txt", f"CELL_TOO_LARGE {cell['row']} | {why}")


def no_file(cell, out_dir):
    """Take a row out of the run when its launch would find no model file on this host: while nothing is downloaded (the
    dashboard job's no-send window), and an ExecuTorch export, which is never downloaded, at any time. Asked of
    run_cell.lacks, which looks as the launch does, so a row whose files cannot be told beforehand is tried. It is no failure: one
    CELL_NO_FILE line in SKIPPED.txt has the row as its list has it and the file, and scripts/not_run.py
    keeps the row due."""
    if os.environ.get("BENCH_WEEK_FILES") or id(cell) in NO_FILE or not (cell["runtime"] == "executorch" or run_cell.no_send_window()):
        return
    said = run_cell.lacks(cell["model_id"], cell["runtime"], cell["opts"].get("file"), cell["opts"].get("revision"))
    if said is None:
        return
    NO_FILE[id(cell)] = cell
    note(out_dir, "SKIPPED.txt", f"CELL_NO_FILE {cell['row']} | {said}")


def pinned_row(cell):
    """The row a beside= row stands beside, as far as its records and its cell id tell; any other row's own."""
    return dict(cell, opts={k: v for k, v in cell["opts"].items() if k not in ("beside", "engine-build")})


def beside_limit(cell, out_dir):
    """Seconds a reply of this beside= row may take (beside_guard.launch_limit), from the newest launch of its pinned row in
    this run that ended with 0, whichever of the two the round starts with. A launch of two passes has two replies and a rest
    in its time; a row of any other task has one."""
    for path in reversed(cell_records(pinned_row(cell), out_dir)):
        with open(path) as fh:
            conditions = json.load(fh).get("conditions", {})
        if conditions.get("exitCode") == 0 and conditions.get("elapsedSeconds"):
            # a llama-bench run is two launches: its own time has the rest between them in it
            each = [launch["elapsedSeconds"] for launch in conditions.get("launches") or () if launch.get("elapsedSeconds")]
            took = max(each, default=conditions["elapsedSeconds"])
            if conditions.get("countedPass"):
                took = beside_guard.worked(conditions) / PASSES
            return beside_guard.launch_limit(took, beside_guard.slow_row(cell))
    return beside_guard.launch_limit(None)


def beside_after(cell, out_dir, rc, before, limit, took):
    """Tell GUARD how a launch ended (`before`: the cell's records before it, `took`: its seconds without its rests). An
    engine that is still on the phone after its KILL ends the run here: no launch after it would be measured as the ones
    before it were. DEVICE_LOST.txt in the campaign's folder tells the dashboard job that the phone cannot be used."""
    records = []
    for path in cell_records(cell, out_dir):
        if path not in before:
            with open(path) as fh:
                records.append(json.load(fh))
    GUARD.launched(cell, rc, records, limit, took)
    for line in GUARD.times():      # at once: a run that is cut has said it too
        note(out_dir, "BESIDE.txt", line)
    if rc == beside_guard.ENGINE_STAYS and cell["opts"].get("beside"):
        note(os.path.dirname(out_dir), "DEVICE_LOST.txt", f"{launch_label(cell)} was cut after {limit} s and the phone never showed "
             "its engine gone: no launch after it, restart the phone")
        raise SystemExit(2)


def in_turns(cell):
    """Whether this row and a newer release of it are launched in turns, each beside the other (an anchor row never is: it
    runs as one block). The spread check re-runs neither of the two: all launches of one of them in a block would leave no
    two that stood side by side."""
    return GUARD is not None and not cell["opts"].get("anchor") and GUARD.in_pair(cell)


def launch_label(cell):
    """Launch label with the full arm for an explicit CPU override, runtime[/backend] otherwise; a
    beside= row says its release."""
    opts = cell["opts"]
    runtime, backend = cell["runtime"], opts.get("backend")
    if {"ynnpack", "drafter", "native-prompt"} & opts.keys():
        runtime, backend = arm_of(cell), None
    return beside_guard.launch_label(runtime, backend, cell["model_id"], cell["task"], opts.get("file"), opts.get("beside"))


def arm_of(cell):
    return arm_name(cell["runtime"], cell["opts"].get("backend"), ynnpack_option(cell["opts"]),
                    cell["opts"].get("drafter"), cell["opts"].get("native-prompt"))


def cell_id(cell, round_mode=False):
    legacy = f"{arm_of(cell)} {cell['model_id']} {cell['task']}"
    if cell["opts"].get("regime") == "warm":
        # a warm row is another cell than the cold row of the same model and task (its own captures,
        # run_cell.capture_stem); a cold or unset regime keeps every id it had
        legacy += " regime=warm"
    if cell["opts"].get("beside"):
        # a beside= row is another cell than the pinned row it copies (its own captures, capture_stem)
        legacy += f" beside={cell['opts']['beside']}"
    if cell["opts"].get("set"):
        legacy += f" set={cell['opts']['set']}"
    if not round_mode and (not cell["opts"].get("context-tokens") or cell["task"].startswith(("native-", "endurance-"))):
        return legacy
    return (legacy + " " +
            f"context-tokens={cell['opts'].get('context-tokens', 'default')} "
            f"file={cell['opts'].get('file', 'auto')}")


def cell_records(cell, out_dir):
    """This cell's schema-v1 records, oldest first (names embed the UTC stamp;
    *.json.attempt1 quarantine files fall outside the pattern by suffix)."""
    opts = cell["opts"]
    ctx = int(opts["context-tokens"]) if opts.get("context-tokens") else None
    regime = opts.get("regime", "cold")
    stem = capture_stem(cell["runtime"], opts.get("backend"), cell["model_id"],
                        cell["task"], opts.get("file"), ctx, ynnpack=ynnpack_option(opts),
                        regime=regime, beside=opts.get("beside"), drafter=opts.get("drafter"), settings=opts.get("set"),
                        native_prompt=opts.get("native-prompt"))
    paths = glob.glob(os.path.join(out_dir, stem + "_*.json"))
    if regime != "warm":
        # the cold pattern <stem>_*.json also matches the warm captures <stem>__warm_*.json
        paths = [p for p in paths if not os.path.basename(p)[len(stem):].startswith("__warm_")]
    if not opts.get("beside"):
        # ... and a beside row's captures <stem>__beside<tag>[__warm]_*.json (capture_stem)
        paths = [p for p in paths if not os.path.basename(p)[len(stem):].startswith("__beside")]
    if not opts.get("set"):
        paths = [p for p in paths if not os.path.basename(p)[len(stem):].startswith("__set-")]
    if cell["runtime"] == "litert-lm" and cell["task"].startswith("native-benchmark-"):
        # Older text runs had the default filename. Leave a damaged record to the gate.
        def same_prompt(path):
            try:
                with open(path) as fh:
                    record = json.load(fh)
            except (OSError, ValueError):
                return True
            return not isinstance(record, dict) or matches_prompt(opts, record)
        paths = [path for path in paths if same_prompt(path)]
    return sorted(paths)


def records_per_launch(cell, *, two_pass=None):
    """2 for a launch of two passes (PASSES in a trial) — a text task of LiteRT-LM or llama.cpp, one record per
    pass (run_cell.counts_second_pass and context_prompt decide, as they do for the launch) —
    else 1."""
    opts = cell["opts"]
    ctx = int(opts["context-tokens"]) if opts.get("context-tokens") else None
    if counts_second_pass(cell["runtime"], cell["task"], two_pass=two_pass):
        return 1 if cell.get("first_pass_only") else PASSES
    return 2 if context_prompt(cell["runtime"], cell["task"], ctx) else 1


def note(out_dir, fname, line):
    print(line)
    with open(os.path.join(out_dir, fname), "a") as fh:
        fh.write(line + "\n")


RETRY_VERDICTS = ("HOT", "SPREAD", "DEAD", "COLLAPSE", "LEVEL")


def counted(cell, folder):
    """Does this cell's row of a sitting count? Not in a held sitting (REVIEW.md); where only some rows were held back,
    WITHHELD.txt names them, and their files are still in the folder on this machine."""
    try:
        with open(os.path.join(folder, WITHHELD)) as fh:
            rows = fh.read().splitlines()
    except OSError:
        return not os.path.exists(os.path.join(folder, "REVIEW.md"))
    row = group_text(row_group(arm_of(cell), cell["model_id"], cell["task"], cell["opts"].get("beside", "")))
    return not any(line.startswith(row + ": ") for line in rows)


def last_sitting(cell, out_dir):
    """This cell's records in the newest weekly sitting of an earlier day in which they count, on this phone and with this
    engine version; [] without one. LEVEL's reference beside a quarantined capture: runs that are all slow agree with each
    other and pass every test inside the capture. Another version may be another speed, so it is no reference: a release
    that is slower is no reason to measure again. Neither is an anchor phase or a stopped sitting.
    Rested YNNPACK comparisons neither supply nor use this reference."""
    def ran_on(path):
        try:
            with open(path) as fh:
                rec = json.load(fh)
            if run_flags.wrong_gpu_program(rec):
                return None
            conditions = rec.get("conditions") or {}
            onchip = bool(conditions.get("openclFaGmem")) or (conditions.get("engineSettings") or {}).get("GGML_OPENCL_FA_GMEM") == "1"
            return rec["device"]["modelIdentifier"], (rec.get("model") or {}).get("file"), rec["engineVersion"], onchip
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def ynnpack_comparison(folder):
        try:
            with open(os.path.join(folder, "compare.json")) as fh:
                manifest = json.load(fh)
        except (OSError, ValueError):
            return False
        return isinstance(manifest, dict) and manifest.get("purpose") == "ynnpack-onoff"

    raw, name = os.path.split(os.path.dirname(os.path.abspath(out_dir)))
    mine = cell_records(cell, out_dir)
    current = ran_on(mine[-1]) if mine else None
    if ("-dashboard-v1-" not in name or "-anchor-" in name or not current
            or ynnpack_comparison(os.path.join(raw, name))):
        return []
    phone = name.split("-dashboard-v1-", 1)[1].split("-")[0]
    for camp in sorted(os.listdir(raw), reverse=True):
        if (f"-dashboard-v1-{phone}-" in camp and camp[:10] < name[:10] and "-anchor-" not in camp and "-stopped" not in camp
                and counted(cell, os.path.join(raw, camp)) and not ynnpack_comparison(os.path.join(raw, camp))):
            before = cell_records(cell, os.path.join(raw, camp, os.path.basename(os.path.abspath(out_dir))))
            # Native captures of different files can have the same stem, even within a night.
            same = [(path, on) for path in before if (on := ran_on(path)) and on[:2] == current[:2]]
            if same:
                if same[-1][1] != current:      # a change of engine or attention setting ends the search
                    return []
                return [path for path, on in same if on == current]
    return []


def gate_verdict(cell, out_dir, runs, previous=(), *, two_pass=None):
    cmd = [sys.executable, os.path.join(ROOT, "scripts", "cell_gate.py"),
           "--runs", str(runs)]
    once = cell.get("first_pass_only")
    if counts_second_pass(cell["runtime"], cell["task"], two_pass=two_pass) and not once:
        cmd += ["--basis", "counted"]  # the record of each launch that a number reads (same-state-rule)
    elif once or records_per_launch(cell, two_pass=two_pass) == 2:
        # one cold record per launch is the judged set (Android's headline
        # regime is cold; the warm iteration is information)
        cmd += ["--basis", "cold"]
    if phone_settings.on_cpu(cell["opts"].get("backend")):
        # no re-run for the spread that a phone's clock makes: it would replace launches that alternate with the
        # other engine's by one block that does not. The 5 % is judged where two numbers are put in order
        # (scripts/render_leaderboard.py). A launch at half the level of the others is still re-run
        cmd += ["--no-spread"]
    cmd += cell_records(cell, out_dir)
    previous = list(previous) + last_sitting(cell, out_dir)
    if previous:  # the quarantined capture a retry replaces, and the cell's last sitting -> LEVEL can fire
        cmd += ["--previous"] + list(previous)   # after the positionals (nargs="*")
    r = subprocess.run(cmd, capture_output=True, text=True)
    # a crashed gate must not read as a pass (an empty verdict matched no flag
    # pattern and the capture sailed through — audited 2026-08-27, iPhone runner)
    return r.stdout.strip() or "GATE_ERROR"


def rerun_block_s(cell, runs):
    """Seconds the block re-run of `cell` (one launch of `runs` runs, block_rest between them) is taken
    to need once it starts: `runs` times the cell's longest one-run launch this session, plus the cooldowns
    between its runs. The longest, not the median: a launch that pushed its model or waited for the CPU cap
    counts whole (2026-11-02 Galaxy S26, llama.cpp Qwen3-4B, the launch line to its record: short-chat 28, 60
    and 38 s, long-context 163, 245 and 160 s; their blocks took 4.8 and 11.7 min, where this counts 7.0 and
    16.2)."""
    walls = LAUNCH_WALL.get(cell_id(cell, True)) or [300.0]
    return runs * max(walls) + (runs - 1) * block_rest(cell)


def defer_rerun(cell, out_dir, runs, verdict, quarantined, need_s, deadline):
    """The re-run would end past BENCH_GATE_DEADLINE: not started. The flagged capture stays quarantined (no
    number pools it, spread-rule) and GATE_DEFERRED.txt names the cell and its row as written, for the
    sitting that takes the cell later (scripts/dashboard_job.py, the week's plan)."""
    if not quarantined:
        for f in cell_records(cell, out_dir)[-runs * records_per_launch(cell):]:
            os.rename(f, f + ".attempt1")  # stays in raw for audit, in no number: nothing is made in its place
            quarantined.append(f + ".attempt1")
    end = time.time() + need_s
    why = (f"~{need_s / 60:.0f} min would end {time.strftime('%H:%M:%S', time.localtime(end))}, past the "
           f"deadline {time.strftime('%H:%M:%S', time.localtime(deadline))}")
    print(f"gate: {verdict} — quarantined, re-run deferred: {why} (a later sitting takes the cell)")
    with open(os.path.join(out_dir, "GATE_DEFERRED.txt"), "a") as fh:
        fh.write(f"GATE_DEFERRED {cell_id(cell, True)} verdict={verdict} {why}; {len(quarantined)} records "
                 f"quarantined, not re-run: row={cell.get('row', '')}\n")
    note(out_dir, "session_provenance.txt",
         f"gate deferred {cell_id(cell)} verdict={verdict} ({why}: quarantined, no block re-run)")


def rerun_block(cell, out_dir, runs):
    """The gate's re-run of a cell: one launch command of all its runs, COOLDOWN between them. The runs of a battery-max=
    row are launches of their own, each after its look at the battery."""
    if not cell["opts"].get("battery-max"):
        run_cell_once(cell, out_dir, runs)
        return
    for made in range(runs):
        if made:
            time.sleep(COOLDOWN)
        run_payload_once(cell, out_dir, made)
        if cell.get("left_out"):
            return


# a verdict in words, for the reader of session_provenance.txt; scripts/cell_gate.py has them whole
VERDICT_SAID = {"LEVEL": "below half of its last night", "COLLAPSE": "a launch at less than half of the others",
                "SPREAD": "launches far apart", "HOT": "a start on a warm device", "DEAD": "a run without a number"}


def judge_only(cell, out_dir, runs):
    """What the gate does under GATE_RETRY=0: the list measures its rows in turns, and a block re-run would end that, so nothing
    runs again, no record is put aside and nothing is flagged. The verdict is written down beside the records;
    scripts/session_check.py repeats it as a note."""
    verdict = gate_verdict(cell, out_dir, runs)
    word = verdict.split()[0]
    if word in RETRY_VERDICTS or verdict == "GATE_ERROR":
        why = VERDICT_SAID.get(word, "the gate crashed, the row is not judged")
        note(out_dir, "session_provenance.txt", f"no gate retry {cell_id(cell)} verdict={verdict} ({why}; the re-runs are off for this "
             "list: its records stay as they were measured)")
        print(f"gate off: {cell_id(cell)}: {verdict}, {why}; its records stay")


def apply_gate(cell, out_dir, runs, deadline=None):
    """Judge a completed cell; quarantine + re-run ONCE if flagged (spread-rule
    as code, mac/iPhone parity). The retry is a consecutive block — disclosed
    in session_provenance.txt because it deviates from per-round interleaving.
    A row measured in_turns stands as it is, with a line there that says so.
    With a `deadline` (epoch s, BENCH_GATE_DEADLINE; a payload cell only) a
    re-run expected to end past it is not started (defer_rerun): judged before
    the cooldown, and again after it and the thermal wait."""
    if not GATE_RETRY:
        judge_only(cell, out_dir, runs)
        return
    verdict = gate_verdict(cell, out_dir, runs)
    if verdict == "GATE_ERROR":
        note(out_dir, "FLAGGED.txt", f"GATE_ERROR {cell_id(cell)} (gate crashed; capture unjudged)")
        return
    if verdict.split()[0] not in RETRY_VERDICTS:
        return  # OK, or SHORT — a crash/timeout is never retried (failed-runs-stay)
    if in_turns(cell):
        note(out_dir, "session_provenance.txt", f"no gate retry {cell_id(cell)} verdict={verdict} (measured in turns with "
             "its other release: a block re-run would end that)")
        return
    quarantined = []
    rest = max(GATE_COOLDOWN, block_rest(cell))
    if deadline is not None and deadline != float("inf"):
        need = rest + rerun_block_s(cell, runs)
        if campaign_time() + need > deadline:
            defer_rerun(cell, out_dir, runs, verdict, quarantined, need, deadline)
            return
    print(f"gate: {verdict} — quarantine + cooldown {rest}s, re-run once")
    for f in cell_records(cell, out_dir)[-runs * records_per_launch(cell):]:
        os.rename(f, f + ".attempt1")  # the first launches: the summary counts them with the repeated ones, by the note below
        quarantined.append(f + ".attempt1")
    note(out_dir, "session_provenance.txt",
         f"gate retry {cell_id(cell)} verdict={verdict} (block re-run, not interleaved)")
    time.sleep(rest)
    wait_nominal(out_dir)
    if deadline is not None and deadline != float("inf"):
        need = rerun_block_s(cell, runs)
        if campaign_time() + need > deadline:
            # the cooldown and the thermal wait left too little
            defer_rerun(cell, out_dir, runs, verdict, quarantined, need, deadline)
            return
    rerun_block(cell, out_dir, runs)
    if cell.get("left_out"):
        return      # fewer runs than the row asks for: SKIPPED.txt says why
    retry = gate_verdict(cell, out_dir, runs, previous=quarantined)
    if retry == "GATE_ERROR" or retry.split()[0] in RETRY_VERDICTS:
        note(out_dir, "FLAGGED.txt",
             f"GATE_FAIL {cell_id(cell)} first='{verdict}' retry='{retry}' "
             "(retry kept; ⚠ downstream)")


def gate_ahead(cell, out_dir, runs):
    """After a payload cell's last round its verdict is final (no other cell writes its records): say
    now when the gate will re-run it after the last round, so the dashboard job's release estimate
    counts the re-run from here instead of from gate_plan (scripts/hold_eta.py). Judging only."""
    if not GATE_RETRY or in_turns(cell):
        return
    verdict = gate_verdict(cell, out_dir, runs)
    if verdict != "GATE_ERROR" and verdict.split()[0] in RETRY_VERDICTS:
        print(f"gate ahead: {launch_label(cell)} ({verdict}) — re-run after the last round")


def gate_plan(cells, out_dir):
    """Say, before the first block re-run, which payload cells the gate re-runs: one line naming each
    by its launch label. The dashboard job's release estimate reads it (scripts/hold_eta.py): each
    re-run adds GATE_COOLDOWN and a block of the cell's runs. Without it the re-runs were known one
    at a time: on 2026-10-26 the Galaxy S26's four (09:27-10:22) followed a round 3/3 read as the
    sitting's end. Judging only, nothing moved or written: apply_gate judges each cell again from the
    same records before its own re-run."""
    if not GATE_RETRY or not cells:
        return
    flagged = []
    for cell in cells:
        if in_turns(cell):
            continue
        verdict = gate_verdict(cell, out_dir, int(cell["opts"].get("runs", "3")))
        if verdict != "GATE_ERROR" and verdict.split()[0] in RETRY_VERDICTS:
            flagged.append(launch_label(cell))
    print(f"gate plan: re-run {len(flagged)} of {len(cells)} payload cells "
          f"({GATE_COOLDOWN}s cooldown or the row's longer one, then one block of its runs each)"
          + (": " + " | ".join(flagged) if flagged else ""))


def keep_ortgenai_folders(cells, serial):
    """onnxruntime-genai cells push a GenAI folder (0.5-2.9 GB) to the phone. run_cell.py
    removes it when its invocation ends, which in an interleaved campaign would push it
    again before every run of the cell: the campaign keeps the folders for its whole length
    (BENCH_ORTGENAI_KEEP_MODEL=1 for its run_cell children). The nightly job's campaign removes them
    when it ends; a campaign that a person started leaves them (ortgenai_folder_stays)."""
    dirs = sorted({ortgenai_dev_dir(c["model_id"], c["opts"]["file"]) for c in cells
                   if c["runtime"] == "onnxruntime-genai" and c["opts"].get("file")})
    if not dirs:
        return []
    keep = ortgenai_folder_stays()
    os.environ["BENCH_ORTGENAI_KEEP_MODEL"] = "1"
    if not keep:
        for d in dirs:
            atexit.register(remove_ortgenai_folder, d, serial)
    return dirs


def round_order(payload, rnd):
    """The payload of round rnd in the normal mode: as the list has it, and backwards in every second round, as ROUNDS runs it.
    So no arm always starts on a phone that the same other arm has warmed, and a beside= row stays next to the row it copies.
    first=1 rows run before all others in every round, in the order of the list."""
    first = [c for c in payload if c["opts"].get("first") == "1"]
    rest = [c for c in payload if c["opts"].get("first") != "1"]
    return first + (rest if rnd % 2 else rest[::-1])


def payload_schedule(payload):
    """(round, place in the round, launches of the round, cell) of every payload launch in the normal mode."""
    for rnd in range(1, max((int(c["opts"].get("runs", "3")) for c in payload), default=0) + 1):
        cells = [c for c in round_order(payload, rnd) if rnd <= int(c["opts"].get("runs", "3"))]
        for place, cell in enumerate(cells, 1):
            yield rnd, place, len(cells), cell


def wakefulness_lines(power):
    """The lines of `dumpsys power` that the round's screen state is read from, for power_roundNN.txt."""
    return "".join(line + "\n" for line in power.splitlines() if "mWakefulness=" in line)
def round_place(schedule, rnd, place, of, made):
    """conditions.roundPlace of the launch at `place` of round `rnd` in the list's `schedule` (payload_schedule), the round's
    `made` launches before it: {round, place, of} as they are launched. leftOut, only when there are any: how many of the
    round's rows are not (left_out), so `of` is smaller than in the round's launches before the build went."""
    later = sum(not left_out(c) for r, p, _, c in schedule if r == rnd and p > place)
    here = {"round": rnd, "place": made + 1, "of": made + 1 + later}
    return {**here, "leftOut": of - here["of"]} if of != here["of"] else here


def cache_builders(payload):
    """One row for each engine cache that the text rows of a list fill, as run_cell.py knows them apart: LiteRT-LM's by file, place of
    compute, build and context, llama.cpp's on a GPU by file, build and trial setting. [] without CACHES_FIRST."""
    rows = {}
    for c in payload if CACHES_FIRST is not None else ():
        opts, litert = c["opts"], c["runtime"] == "litert-lm"
        if counts_second_pass(c["runtime"], c["task"]) and (opts.get("backend") != "npu" if litert else opts.get("backend") == "gpu"):
            rows.setdefault((c["runtime"], c["model_id"], *map(opts.get, ("file", "backend", "engine-build")),
                             opts.get("context-tokens") if litert else opts.get("set")) + prompt_key(opts), c)
    return list(rows.values())


def round_schedule(anchors, payload, rounds):
    """One launch/cell/round; reversing the WHOLE order preserves triples. rounds None: the order of the normal mode, each
    anchor row first as one block of its runs (round 0). With rounds, round 0 = the launches of CACHES_FIRST."""
    if rounds is None:
        order = [(0, c) for c in anchors] + [(rnd, c) for rnd, _, _, c in payload_schedule(payload)]
        yield from ((rnd, launch, c) for launch, (rnd, c) in enumerate(order, 1))
        return
    cells = anchors + payload
    launch = 0
    for cell in cache_builders(payload):
        launch += 1
        yield 0, launch, cell
    for rnd in range(1, rounds + 1):
        for cell in (cells if rnd % 2 else list(reversed(cells))):
            launch += 1
            yield rnd, launch, cell


def own_rest(cell):
    """The seconds a row asks for before its launch: its cooldown=, else COOLDOWN."""
    return int(cell["opts"].get("cooldown", COOLDOWN))


def rest_before(cell, neighbour):
    """(seconds to rest before a payload launch, whose they are): the longer of the row's own and `neighbour`, the seconds of the
    launch just before it (0: none). A large model's heat is the same for whichever row comes next."""
    own = own_rest(cell)
    return (own, "own") if own >= neighbour else (neighbour, "neighbour")


def drafter_dev(cell):
    """Where a row's helper model lies on the phone, for a row that runs with one that is a file of its own (llama.cpp)."""
    name = cell["opts"].get("drafter-file") if cell["opts"].get("drafter") == "on" else None
    return f"{DEV_DIR}/models/{cell['model_id'].replace('/', '_')}_{name}" if name else None


def planned_command(cell, own_link=True, bench_phase=None, flat_build=None, phone=None, record=None):
    """Pure command construction: no downloads, probes, locks or device calls. own_link=False
    keeps a LiteRT-LM cpu / gpu side build on the flat model path (the DDP route: one job = one
    lab unit, so no other build's caches sit beside the copy, and the job command carries no
    mkdir / ln for run_cell.side_model_path's link). bench_phase = one launch of a llama-bench
    run (run_cell.LLAMA_BENCH_PHASES); None = engine_command's one-process form. flat_build = the
    release a LiteRT-LM row without engine-build= runs, where that is not the pin (the DDP route's
    --engine-build): its flags follow it. phone = ro.product.model, where it is known: an engine that sets its
    own cores there gets no mask (phone_settings.cpu_mask)."""
    opts = cell["opts"]
    filename = opts.get("file")
    if not filename:
        raise ValueError("dry-run requires explicit file= (no network resolution)")
    filename = os.path.basename(filename) if os.path.isabs(filename) or filename.startswith(("~", "./", "../")) else filename
    model = f"{DEV_DIR}/models/{cell['model_id'].replace('/', '_')}_{filename}"
    if cell["runtime"] == "onnxruntime-genai":  # a GenAI folder, pushed as <repo>_<folder name>/
        model = ortgenai_dev_dir(cell["model_id"], opts["file"])
    prompt = f"{DEV_DIR}/prompts/{cell['task']}.txt"
    with open(os.path.join(ROOT, "prompts", "text", "budgets.tsv")) as fh:
        budgets = dict(line.strip().split("\t") for line in fh)
    ctx = int(opts["context-tokens"]) if opts.get("context-tokens") else None
    limit = int(opts["max-tokens"]) if opts.get("max-tokens") else None
    # engine-build= on an executorch row names its runner dirs, not an {ENGINES_DIR} side build
    engine_dir = (f"{ENGINES_DIR}/{opts['engine-build']}"
                  if opts.get("engine-build") and cell["runtime"] != "executorch" else None)
    if own_link and cell["runtime"] == "litert-lm" and engine_dir and opts.get("backend") in ("cpu", "gpu"):
        model = side_model_path(engine_dir, model)  # the build's own link to the model (run_cell.side_model_path)
    import run_cell
    model = run_cell.prompt_model_path(model, opts.get("native-prompt"))
    plan = run_cell.settings("android", run_cell,
        cell["runtime"], opts.get("backend"), model, cell["task"], prompt,
        int(budgets[cell["task"]]) if cell["task"] in budgets else None, limit, ctx,
        engine_dir=engine_dir, ynnpack=ynnpack_option(opts),
        engine_build=opts.get("engine-build") or flat_build, bench_phase=bench_phase, regime=opts.get("regime", "cold"),
        drafter=opts.get("drafter"), drafter_dev=drafter_dev(cell),
        two_pass=counts_second_pass(cell["runtime"], cell["task"]), ubatch=int(opts["ubatch"]) if opts.get("ubatch") else None,
        native_prompt=opts.get("native-prompt"), settings=opts.get("set"), phone=phone, passes=1 if cell.get("first_pass_only") else None)
    command, binary, sampler, _ = plan.command
    if record is not None:
        record.update(plan.record)
    mask = phone_settings.cpu_mask(cell["runtime"], phone, CPU_MASK)
    affinity = f"taskset {mask} " if mask else ""
    env = launch_env(engine_dir, opts.get("backend"), cell["runtime"], phone, extra=plan.env)
    return f"cd {start_dir(env)} && {env} {affinity}{command}", binary, sampler


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cells_file")
    ap.add_argument("--dry-run", action="store_true", help="print round plan without ANY device/network access")
    ap.add_argument("--week-files", help="the weekly list's checked downloads, by repository and file")
    ap.add_argument("--lock-fd", type=int, help="keep the weekly driver's lock through the campaign")
    args = ap.parse_args()
    if args.week_files:
        os.environ["BENCH_WEEK_FILES"] = args.week_files
    cells_file = args.cells_file
    rounds = int(os.environ["ROUNDS"]) if "ROUNDS" in os.environ else None
    if rounds is not None and rounds < 1:
        ap.error("ROUNDS must be positive")
    anchors, payload, skipped = parse_cells(cells_file)
    if rounds is None and any(c["task"].startswith("long-context-2048-gen256") for c in anchors + payload):
        ap.error("long-context-2048-gen256 requires opt-in ROUNDS=N")
    longest = max((own_rest(c) for c in payload if c["task"].startswith("long-context-2048-gen256")), default=0)
    if longest > COOLDOWN and "COOLDOWN" not in os.environ:
        ap.error(f"with ROUNDS the rest before every launch is COOLDOWN ({COOLDOWN} s), and a row asks for {longest}: name COOLDOWN=")
    if CACHES_FIRST is not None and (rounds is None or os.environ.get("BENCH_SITTING") == "1"):
        ap.error("CACHES_FIRST is for ROUNDS=N without BENCH_SITTING: every other mode makes up for such a launch by itself")
    if args.dry_run:
        # no device call: exclude-on= resolves against the env's serial only
        anchors, payload, skipped_on = skip_on_device(anchors, payload, SERIAL)
        anchors, payload = (phone_settings.on_phone(rows, phone_settings.phone_of(SERIAL)) for rows in (anchors, payload))
        if rounds is None:
            name_first_pass_only(anchors, payload)
        for cell, reason in skipped:
            print(json.dumps({"skip": cell_id(cell), "reason": reason}))
        for cell, key, reason in skipped_on:
            print(json.dumps({"skip": cell_id(cell), "excludeOn": key, "reason": reason}))
        before, phone = 0, phone_settings.phone_of(SERIAL)
        if CPU_MASK is None and phone is None:
            print("no core mask in these commands: the plan does not know the phone; a launch asks it (phone_settings.cpu_mask)", file=sys.stderr)
        for rnd, launch, cell in round_schedule(anchors, payload, rounds):
            if rounds is None and rnd:
                rest, whose = rest_before(cell, before)
            else:  # ROUNDS and the anchor rows: COOLDOWN before every launch but the first
                rest, whose = (COOLDOWN if rounds is None or rnd else CACHES_FIRST) if launch > 1 else 0, None
            before = own_rest(cell)
            command, binary, sampler = planned_command(cell, phone=phone)
            # a llama-bench row's run = two launches (run_cell.LLAMA_BENCH_PHASES): command = the first
            launches = ([{"phase": phase, "command": planned_command(cell, bench_phase=phase, phone=phone)[0]}
                         for phase in LLAMA_BENCH_PHASES]
                        if llama_bench_two_launch(cell["runtime"], cell["task"]) else [])
            print(json.dumps({"round": rnd, "launch": launch, "cell": cell_id(cell, True),
                              "anchor": cell["opts"].get("anchor") == "1",
                              "command": launches[0]["command"] if launches else command,
                              "binary": binary, "sampler": sampler,
                              "cooldownSeconds": rest, **({"cooldownFrom": whose} if whose else {}),
                              "gateAutoRetry": rounds is None and GATE_RETRY,
                              **({"launches": launches, "launchCooldownSeconds": launch_cooldown(cell, rounds is not None)}
                                 if launches else {}),
                              **({"excludeOn": cell["opts"]["exclude-on"]}
                                 if cell["opts"].get("exclude-on") else {})}))
        return 0
    if rounds is not None and any(c["opts"].get("battery-max") for c in anchors + payload):
        ap.error("battery-max= is not read in round mode: run the list without ROUNDS")
    if rounds is not None and not SERIAL:
        ap.error("round mode requires BENCH_ANDROID_SERIAL (explicit device)")
    if os.environ.get("BENCH_TEST_LOCK_DIR") and SERIAL != "FAKESELF":
        ap.error("BENCH_TEST_LOCK_DIR is only for the FAKESELF selftest fixture")
    # One driver per device. Two campaigns interleaving on one phone poison
    # BOTH sets of numbers, and
    # the round-robin runner outlives its last log line, so "looks finished"
    # is not finished. The lock makes the mistake impossible instead of rare.
    # Key the lock on the EFFECTIVE serial, not the raw env: with one device
    # attached, a driver with BENCH_ANDROID_SERIAL set and one without would
    # take different lock files and both drive the same phone. adb resolves
    # the default for us; if it can't (0 or 2+ devices, no env), the run was
    # doomed anyway and the shared 'default' key is the safe fallback.
    lock_key = SERIAL
    if not lock_key:
        r = subprocess.run(["adb", "get-serialno"], capture_output=True, text=True, errors="replace")
        got = r.stdout.strip()
        lock_key = got if r.returncode == 0 and got and got != "unknown" else "default"
    # exclude-on= is per device: the device is the one this driver locks
    if args.week_files:
        skipped_on = []
    else:
        anchors, payload, skipped_on = skip_on_device(anchors, payload, lock_key)
        anchors, payload = (phone_settings.on_phone(rows, phone_settings.phone_of(lock_key)) for rows in (anchors, payload))
    if rounds is None:
        name_first_pass_only(anchors, payload)
    payload, no_tool = leave_out(payload)
    lock_dir = os.environ.get("BENCH_LOCK_DIR") or os.environ.get("BENCH_TEST_LOCK_DIR", "/tmp")
    path = os.path.join(lock_dir, f"edge-llm-bench-android-{lock_key}.lock")
    lock = open(path if args.lock_fd is None else args.lock_fd, "a")
    if not os.path.samestat(os.stat(path), os.fstat(lock.fileno())):
        ap.error("the lock belongs to another phone")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"another campaign is already driving device {lock_key} — "
              "refusing to start (two drivers corrupt both campaigns)", file=sys.stderr)
        return 3
    campaign = os.environ.get("CAMPAIGN", time.strftime("%Y-%m-%d") + "-android-matrix")
    # BENCH_RAW_ROOT: selftest.py redirects captures into its temp dir — a
    # failed selftest must never leak fake rows where build_summary globs
    raw_root = os.environ.get("BENCH_RAW_ROOT") or os.path.join(ROOT, "results", "raw")
    out_dir = os.path.join(raw_root, campaign, "app-path-android")
    if rounds is not None and os.path.isdir(out_dir) and os.listdir(out_dir):
        print("round mode requires a fresh campaign (stored-report-rule)", file=sys.stderr)
        return 2
    os.makedirs(out_dir, exist_ok=True)
    for cell, reason in skipped:
        beside = f" beside={cell['opts']['beside']}" if cell["opts"].get("beside") else ""
        line = (f"CELL_SKIP {arm_of(cell) if {'ynnpack', 'drafter', 'native-prompt'} & set(cell['opts']) else cell['runtime']} {cell['model_id']} "
                f"{cell['task']}{beside} reason={reason}")
        print(line)
        with open(os.path.join(out_dir, "SKIPPED.txt"), "a") as fh:
            fh.write(line + "\n")
    for cell, key, reason in skipped_on:
        line = f"CELL_SKIP {cell_id(cell)} exclude-on={key} reason={reason}"
        print(line)
        with open(os.path.join(out_dir, "SKIPPED.txt"), "a") as fh:
            fh.write(line + "\n")
    key = None if args.week_files else phone_settings.key_of(lock_key)
    for cell in payload:
        too_large(cell, out_dir, key)
    payload = [c for c in payload if not left_out(c)]
    for cell in payload:
        no_file(cell, out_dir)
    payload = [c for c in payload if not left_out(c)]
    for cell, tool in no_tool:  # for a later set of runs of the week, as a deferred re-run (defer_rerun)
        line = (f"GATE_DEFERRED {cell_id(cell, True)} verdict=NO_TOOL {tool[len(DEV_DIR) + 1:]} is not on the phone as "
                f"android/engine-pins.json has it, not run: row={cell.get('row', '')}")
        print(line)
        with open(os.path.join(out_dir, "GATE_DEFERRED.txt"), "a") as fh:
            fh.write(line + "\n")
    global GUARD
    # a newer release says nothing without its pinned row: where that one's tool is not there, it goes with it
    pinned_gone = {cell_id(pinned_row(c), True) for c, _ in no_tool if not c["opts"].get("beside")}
    for cell in [c for c in payload if c["opts"].get("beside")]:
        if cell_id(pinned_row(cell), True) in pinned_gone:
            payload.remove(cell)
            note(out_dir, "SKIPPED.txt", beside_guard.line_of(arm_of(cell), cell, beside_guard.NO_PINNED, launches=0))
    GUARD = beside_guard.Guard(payload, lambda line: note(out_dir, "SKIPPED.txt", line), arm_of,
                               lambda c: cell_id(pinned_row(c), True), os.environ.get(beside_guard.ENV),
                               os.environ.get(beside_guard.USED_ENV))
    payload = [c for c in payload if not left_out(c)]
    if not anchors and not payload:
        print("no android cells in this file")
        return 0

    named = list_copy.lay(os.path.abspath(cells_file), os.path.dirname(out_dir), ROOT, more=True)
    with open(os.path.join(out_dir, "session_provenance.txt"), "a") as fh:
        fh.write(f"session start {time.strftime('%F %T')} cells={named} "
                 f"cooldown={COOLDOWN}s BENCH_TWO_PASS={int(run_cell.TWO_PASS)}\n")
    kept = keep_ortgenai_folders(anchors + payload, SERIAL)
    if kept:
        note(out_dir, "session_provenance.txt", "onnxruntime-genai folders kept on the phone until the campaign "
             f"ends: {', '.join(kept)}")

    if rounds is not None:
        note(out_dir, "session_provenance.txt",
             f"rounds={rounds} alternate=1 gate=off launches-per-cell-per-round=1 "
             "litert-context-iterations=2 llama-regime=cold-process")
        failed = False
        sitting = os.environ.get("BENCH_SITTING") == "1"
        started = float(os.environ.get("BENCH_DRIVER_START_EPOCH", time.time()))
        deadline = float(os.environ.get("BENCH_SESSION_DEADLINE", "inf"))
        per_round = len(anchors) + len(payload)
        timeout_count, current_round, completed_rounds = 0, 0, []
        pending_stop = None
        for rnd, launch, cell in round_schedule(anchors, payload, rounds):
            if sitting and rnd != current_round:
                if pending_stop or time.time() >= deadline or (rnd == 8 and time.time() - started > 135 * 60):
                    note(out_dir, "SITTING_STOP.txt", pending_stop or "driver time budget at round boundary")
                    return 2
                current_round = rnd
                try:
                    power = adb(["shell", "dumpsys", "power"], SERIAL)
                    wake = re.search(r"\bmWakefulness=(\w+)", power)
                    os.environ["BENCH_ROUND_WAKEFULNESS"] = wake.group(1) if wake else "unknown"
                    with open(os.path.join(out_dir, f"power_round{rnd:02d}.txt"), "w") as fh:
                        fh.write(wakefulness_lines(power))
                    note(out_dir, "round_state.jsonl", json.dumps({"round": rnd, "timestamp": time.strftime('%F %T'), "mWakefulness": os.environ["BENCH_ROUND_WAKEFULNESS"]}))
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                    pending_stop = "device-lost-at-round-probe"
                    note(out_dir, "DEVICE_LOST.txt", str(exc))
            if sitting and (pending_stop and pending_stop.startswith("device-lost") or time.time() >= deadline):
                note(out_dir, "UNRUN_CELLS.jsonl", json.dumps({"round": rnd, "launch": launch, "cell": cell_id(cell, True), "reason": pending_stop or "150-minute-cap"}))
                if launch % per_round == 0:
                    note(out_dir, "round_completion.jsonl", json.dumps({"round": rnd, "complete": False, "reason": pending_stop or "150-minute-cap", "completedRounds": completed_rounds}))
                    return 2
                continue
            if launch > 1:
                time.sleep(min(COOLDOWN, max(0, deadline - time.time())) if sitting else COOLDOWN if rnd else CACHES_FIRST)
            try:
                gate_state = wait_nominal(out_dir)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                if not sitting:
                    raise
                pending_stop = "device-lost-at-thermal-gate"
                note(out_dir, "DEVICE_LOST.txt", str(exc))
                note(out_dir, "UNRUN_CELLS.jsonl", json.dumps({"round": rnd, "launch": launch, "cell": cell_id(cell, True), "reason": pending_stop}))
                if launch % per_round == 0:
                    note(out_dir, "round_completion.jsonl", json.dumps({"round": rnd, "complete": False, "reason": pending_stop, "completedRounds": completed_rounds}))
                    return 2
                continue
            if sitting and time.time() >= deadline:
                note(out_dir, "SITTING_STOP.txt", f"150-minute cap before launch {launch}; round {rnd} incomplete")
                return 2
            if STRICT_SMOKE and not sitting and gate_state != "nominal":
                note(out_dir, "SMOKE_STOP.txt", f"thermal gate timed out at {gate_state}; no next launch")
                return 1
            note(out_dir, "launch_order.jsonl", json.dumps(
                {"round": rnd, "launch": launch, "cell": cell_id(cell, True)}))
            rc = run_cell_once(cell, out_dir, 1, rnd, launch, gate_state != "nominal", builder=not rnd)
            failed |= bool(rc)
            if sitting:
                if rc == 5:
                    note(out_dir, "SITTING_STOP.txt", f"PIN MISMATCH before launch {launch}")
                    return 5
                observed = launch_records(out_dir, launch)
                if any(r["conditions"].get("thermalGateTimeoutNonNominal") for r in observed):
                    timeout_count += 1
                flags = {f for r in observed for f in r["conditions"].get("protocolFlags", [])}
                if not observed or flags & {"host-adb-failure", "end-state-unavailable"}:
                    pending_stop = "device-lost-or-cell-failed-before-record"
                elif timeout_count >= 3:
                    pending_stop = "three-non-nominal-launch-starts-after-gate-timeout"
                if launch % per_round == 0:
                    round_rows = [r for n in range(launch - per_round + 1, launch + 1) for r in launch_records(out_dir, n)]
                    expected_rows = sum(records_per_launch(c) for c in anchors + payload)
                    complete = len(round_rows) == expected_rows
                    if complete:
                        completed_rounds.append(rnd)
                    note(out_dir, "round_completion.jsonl", json.dumps({"round": rnd, "complete": complete, "records": len(round_rows), "expectedRecords": expected_rows, "completedRounds": completed_rounds, "gateTimeoutNonNominalStarts": timeout_count, "elapsedDriverSeconds": time.time() - started, "pendingStop": pending_stop}))
                    if pending_stop:
                        note(out_dir, "SITTING_STOP.txt", pending_stop)
                        return 2
            if STRICT_SMOKE and not sitting and rc:
                note(out_dir, "SMOKE_STOP.txt", f"launch {launch} failed; no next launch")
                return 1
            if os.environ.get("BENCH_REVIEW_AFTER_LAUNCH") == "1":
                print(f"REVIEW launch {launch}: inspect stored text; enter CONTINUE or STOP", flush=True)
                if sys.stdin.readline().strip() != "CONTINUE":
                    note(out_dir, "REVIEW_STOP.txt", f"stopped after launch {launch} for text review")
                    return 4
        print(f"\ncampaign dir: {os.path.dirname(out_dir)}")
        return int(failed)

    first = True
    for cell in anchors:  # anchors first, all their runs at once
        if not first:
            time.sleep(COOLDOWN)
        first = False
        wait_nominal(out_dir)
        runs = int(cell["opts"].get("runs", "3"))
        run_cell_once(cell, out_dir, runs)
        # gate anchors immediately: a contended anchor refuses the whole
        # session, so it must not stand while the payload runs
        apply_gate(cell, out_dir, runs)

    # payload: interleave per round, every second round backwards (round_order)
    schedule = list(payload_schedule(payload))
    before = own_rest(anchors[-1]) if anchors else 0
    made = 0        # the launches of this round so far
    GUARD.plan(os.environ.get(beside_guard.END_ENV), payload, launch_label, own_rest)
    retry_by = GATE_DEADLINE if GUARD.end is None else min(GATE_DEADLINE, GUARD.end)
    took = {}
    for i, (rnd, place, of, cell) in enumerate(schedule):
        made = 0 if place == 1 else made
        if rnd == 1:        # the window may have opened since the run began
            no_file(cell, out_dir)
        if GUARD.end is not None and not left_out(cell) and (not made or cell["opts"].get("beside")):
            GUARD.check(campaign_time(), [x for x in schedule[i:] if not left_out(x[3])], before, own_rest, took, not made)
        if not left_out(cell):
            rest, whose = rest_before(cell, before)
            time.sleep(rest)
            os.environ["BENCH_ROUND_PLACE"] = json.dumps(round_place(schedule, rnd, place, of, made))  # conditions.roundPlace
            os.environ["BENCH_REST_BEFORE"] = json.dumps({"seconds": rest, "from": whose})  # conditions.restBeforeLaunch
            rc = run_payload_once(cell, out_dir, rnd - 1)
            if GUARD.end is not None and (times := LAUNCH_WALL.get(cell_id(cell, True))):
                took[id(cell)] = max(times)
            made += rc != TOO_WARM
            # a launch that failed may have stopped before the engine ran, and one the battery stop held back never did: then the
            # heat of the one before it still counts
            before = max(before, own_rest(cell)) if rc else own_rest(cell)
            if rnd == int(cell["opts"].get("runs", "3")) and not left_out(cell):
                gate_ahead(cell, out_dir, rnd)
        if place == of:
            print(f"--- round {rnd}/{schedule[-1][0]} complete (publish every round)")
    for name in ("BENCH_ROUND_PLACE", "BENCH_REST_BEFORE"):  # a block re-run stands in no round and has a rest of its own
        os.environ.pop(name, None)
    payload = [c for c in payload if not left_out(c)]
    gate_plan(payload, out_dir)
    for cell in payload:  # a payload cell is complete only after its last round
        if left_out(cell):
            continue
        # no block re-run under the battery stop: nothing would hold its launches apart
        apply_gate(cell, out_dir, int(cell["opts"].get("runs", "3")),
                   deadline=retry_by if BATTERY_STOP_C == float("inf") else 0.0)
    for line in GUARD.whole():
        note(out_dir, "BESIDE.txt", line)
    print(f"\ncampaign dir: {os.path.dirname(out_dir)}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except FileNotFoundError as e:
        if e.filename != "adb":
            raise
        print(NO_ADB, file=sys.stderr)
        sys.exit(2)
